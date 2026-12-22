"""STAGE 9 -- Verifier (regression + target check).

The first final_version judged success as "no NEW failures". That accepted:
  * a no-op / irrelevant patch (nothing needs to be fixed to have no new failures),
  * a patch that deletes or skips the failing test (it vanishes, so it can't "fail"),
  * a collection error or timeout (no outcomes parsed -> no failures -> "passed").

A run now passes only if ALL of these hold:
  1. the test run itself was healthy (status ok -- not timeout / collection error / crash)
  2. no test outside the baseline-failing set fails now                (no regressions)
  3. no baseline-PASSING test disappeared or got skipped               (no tampering)
  4. every TARGET test (the failing tests the issue is about) now passes (it's actually fixed)

If no target test could be identified (e.g. the issue describes behavior the
suite doesn't cover) the run can still pass checks 1-3, but is reported as
`verified=False` -- "no regressions, fix NOT proven by a test" -- never as a
verified fix.

Runnable standalone:
    python -m app.regression
"""

from typing import Dict, List, Optional

from app import sandbox
from app.models import Diff, RegressionResult, TestResult

FAIL_STATES = ("FAILED", "ERROR")


def baseline_failing(baseline_outcomes: Dict[str, str]) -> List[str]:
    return sorted(t for t, o in baseline_outcomes.items() if o in FAIL_STATES)


def evaluate_against_baseline(
    test_result: TestResult,
    baseline_outcomes: Dict[str, str],
    targets: Optional[List[str]] = None,
) -> RegressionResult:
    """Pure comparison, no test execution."""
    targets = list(targets or [])
    base_failing = set(baseline_failing(baseline_outcomes))
    base_passing = {t for t, o in baseline_outcomes.items() if o == "PASSED"}
    now = test_result.test_outcomes
    now_failing = {t for t, o in now.items() if o in FAIL_STATES}

    new_failures = sorted(now_failing - base_failing)
    still_failing = sorted(now_failing & base_failing)
    lost = sorted(t for t in base_passing if now.get(t) != "PASSED" and t not in now_failing)
    fixed = sorted(t for t in base_failing if now.get(t) == "PASSED")
    targets_unfixed = sorted(t for t in targets if now.get(t) != "PASSED")

    if test_result.status != "ok":
        passed, verified, reason = False, False, f"execution_error:{test_result.status}"
    elif new_failures:
        passed, verified, reason = False, False, "regression"
    elif lost:
        passed, verified, reason = False, False, "tests_missing_or_skipped"
    elif targets and targets_unfixed:
        passed, verified, reason = False, False, "target_not_fixed"
    elif targets:
        passed, verified, reason = True, True, "targets_fixed"
    else:
        passed, verified, reason = True, False, "no_regressions_no_target"

    return RegressionResult(
        passed=passed,
        baseline_failures=sorted(base_failing),
        new_failures=new_failures,
        still_failing_preexisting=still_failing,
        output=test_result.output[-3000:],
        verified=verified,
        reason=reason,
        fixed_tests=fixed,
        lost_tests=lost,
        targets=targets,
        targets_unfixed=targets_unfixed,
        run_status=test_result.status,
    )


def run_regression(
    repo_path: str,
    diff: Diff,
    baseline_outcomes: Dict[str, str],
    targets: List[str],
    run_id: str,
    iteration: int,
    previous: Optional[RegressionResult] = None,
    timeout: Optional[int] = None,
) -> RegressionResult:
    """Confirmation run on a FRESH staged copy. Besides re-checking the verdict, it
    compares against the first run's pass/fail sets to catch flaky tests."""
    kwargs = {} if timeout is None else {"timeout": timeout}
    test_result = sandbox.run_in_sandbox(repo_path, diff, run_id=run_id, iteration=iteration, **kwargs)
    result = evaluate_against_baseline(test_result, baseline_outcomes, targets)
    sandbox.cleanup_workdir(test_result.workdir)
    if previous is not None and result.passed:
        flaky = sorted(set(previous.still_failing_preexisting) ^ set(result.still_failing_preexisting))
        if flaky:
            result.output += f"\n[verifier] note: results differ between runs for {flaky} (possible flaky tests)."
    return result


if __name__ == "__main__":
    import os

    repo = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures", "shop_checkout")
    base = sandbox.run_baseline(repo, run_id="cli-demo")
    print("baseline failing:", baseline_failing(base.test_outcomes))
    print("no-op verdict:", evaluate_against_baseline(base, base.test_outcomes, targets=[]).reason)
    sandbox.cleanup_workdir(base.workdir)
