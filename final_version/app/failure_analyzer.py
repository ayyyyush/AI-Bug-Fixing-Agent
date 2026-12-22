"""STAGE 7 -- Failure analyzer (deterministic; no LLM call).

Classifies WHY an attempt failed so Stage 8 can react appropriately, and builds
the compact failure feedback for the next attempt. Two fixes over the first
version:
  * it looks only at the tests that matter (unfixed targets + newly failing
    tests), not the whole pytest output -- pre-existing unrelated failures no
    longer pollute either the classification or the feedback sent to the model;
  * it uses the structured verifier verdict (`reason`) rather than guessing from
    stdout, and no longer spends an LLM call on ambiguous output.

Categories: Timeout, Environment, Compilation, TestTampering, Regression,
Runtime (target raises an exception), Logical (assertion still fails),
Unverified (nothing to compare against).

Runnable standalone:
    python -m app.failure_analyzer
"""

import re
from typing import Dict, List, Optional

from app import testresults
from app.models import FailureInfo, RegressionResult, TestResult


def _focus_ids(result: RegressionResult) -> List[str]:
    return list(dict.fromkeys(result.targets_unfixed + result.new_failures))


def analyze_failure(test_result: TestResult, evaluation: RegressionResult) -> FailureInfo:
    focus = _focus_ids(evaluation)
    focus_text = "\n".join(test_result.failure_text.get(t, "") for t in focus)
    blob = focus_text or test_result.output[-1500:]
    reason = evaluation.reason

    if test_result.status == "timeout":
        category = "Timeout"
    elif test_result.status in ("infra_error", "rejected"):
        if re.search(r"\b(SyntaxError|IndentationError)\b", test_result.output):
            category = "Compilation"
        elif re.search(r"\b(ModuleNotFoundError|ImportError)\b", test_result.output):
            category = "Environment"
        elif test_result.status == "rejected":
            category = "Compilation"  # guardrails refused the patch before it ran
        else:
            category = "Environment"
    elif reason == "tests_missing_or_skipped":
        category = "TestTampering"
    elif re.search(r"\b(SyntaxError|IndentationError)\b", blob):
        category = "Compilation"
    elif re.search(r"\b(ModuleNotFoundError|ImportError)\b", blob):
        category = "Environment"
    elif reason == "regression":
        category = "Regression"
    elif testresults.error_type(blob) and testresults.error_type(blob) != "AssertionError":
        category = "Runtime"
    elif reason == "target_not_fixed":
        category = "Logical"
    else:
        category = "Logical"

    if category == "Regression" and evaluation.new_failures:
        detail_ids = evaluation.new_failures
    else:
        detail_ids = focus
    if test_result.status in ("timeout", "infra_error", "rejected") or category == "TestTampering":
        if category == "TestTampering":
            detail = "These previously-passing tests are now missing or skipped: " + ", ".join(evaluation.lost_tests[:6])
        else:
            detail = test_result.output[-900:]
    else:
        detail = testresults.failure_digest(test_result.failure_text, detail_ids, per_test=550, total=1300) or test_result.output[-900:]

    frames = []
    for t in detail_ids:
        frames.extend(testresults.extract_frames(test_result.failure_text.get(t, "")))
    offending = frames[-1][2] if frames else None

    return FailureInfo(
        category=category,
        failing_tests=focus,
        error_type=testresults.error_type(blob),
        offending_symbol=offending,
        detail=detail,
        classified_by="rules",
    )


if __name__ == "__main__":
    import os

    from app import sandbox
    from app.regression import evaluate_against_baseline

    repo = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures", "shop_checkout")
    base = sandbox.run_baseline(repo, run_id="cli-demo")
    target = [t for t, o in base.test_outcomes.items() if o == "FAILED"][:1]
    ev = evaluate_against_baseline(base, base.test_outcomes, targets=target)
    info = analyze_failure(base, ev)
    print(info.category, info.error_type, info.offending_symbol)
    print(info.detail)
    sandbox.cleanup_workdir(base.workdir)
