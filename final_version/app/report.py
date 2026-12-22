"""STAGE 12 -- Output & report.

Assembles the run's final deliverable. The summary states plainly whether the
fix is VERIFIED (a target test went from failing to passing, nothing regressed),
UNVERIFIED (no regressions but no test proves it) or FAILED -- and why.

Runnable standalone:
    python -m app.report
"""

import os
from typing import Any, Dict, List, Optional

from app.models import Diff, GitResult, IterationLog, RegressionResult, RunReport, TestResult


def _build_summary(
    status: str,
    verdict: str,
    iterations: int,
    final_diff: Optional[Diff],
    regression_result: Optional[RegressionResult],
    git_result: Optional[GitResult],
    failure_reason: Optional[str],
    repo_root: str,
) -> str:
    lines: List[str] = []
    if status == "success":
        label = "VERIFIED fix" if verdict == "verified" else "UNVERIFIED fix (no test proves it)"
        lines.append(f"{label} in {iterations} iteration(s).")
        if final_diff:
            files = ", ".join(os.path.relpath(p, repo_root) for p in final_diff.files_changed)
            lines.append(f"Changed {len(final_diff.files_changed)} file(s): {files}.")
            if final_diff.summary:
                lines.append(final_diff.summary.rstrip(".") + ".")
        if regression_result:
            if regression_result.fixed_tests:
                lines.append(f"Tests now passing that failed before: {len(regression_result.fixed_tests)}.")
            if regression_result.still_failing_preexisting:
                lines.append(
                    f"{len(regression_result.still_failing_preexisting)} unrelated pre-existing failure(s) remain, none introduced by this fix."
                )
        if git_result and git_result.message:
            lines.append(git_result.message)
    else:
        lines.append(f"Could not resolve the issue ({failure_reason or 'unknown reason'}) after {iterations} iteration(s). The repository was not modified.")
    return " ".join(lines)


def build_report(
    run_id: str,
    repo_path: str,
    issue_text: str,
    status: str,
    iterations: int,
    max_iterations: int,
    final_diff: Optional[Diff],
    test_result: Optional[TestResult],
    regression_result: Optional[RegressionResult],
    git_result: Optional[GitResult],
    elapsed_seconds: float,
    token_usage: Dict[str, int],
    run_log: List[IterationLog],
    verdict: str = "failed",
    failure_reason: Optional[str] = None,
    targets: Optional[List[str]] = None,
    attempts: Optional[List[Dict[str, Any]]] = None,
    **extra: Any,
) -> RunReport:
    summary = _build_summary(status, verdict, iterations, final_diff, regression_result, git_result, failure_reason, repo_path)
    return RunReport(
        run_id=run_id, repo_path=repo_path, issue_text=issue_text, status=status, iterations=iterations,
        max_iterations=max_iterations, final_diff=final_diff, test_result=test_result,
        regression_result=regression_result, git_result=git_result, summary=summary,
        elapsed_seconds=elapsed_seconds, token_usage=token_usage, run_log=run_log, verdict=verdict,
        failure_reason=failure_reason, targets=targets or [], attempts=attempts or [], **extra,
    )


if __name__ == "__main__":
    r = build_report(
        "demo", "/repo", "demo issue", "success", 1, 3, Diff({"/repo/a.py": "x"}, "", "Guarded the empty case."),
        None, RegressionResult(True, ["t1"], [], [], "", verified=True, fixed_tests=["t1"]), GitResult(message="Committed."),
        1.0, {"input_tokens": 1, "output_tokens": 1, "calls": 1}, [], verdict="verified",
    )
    print(r.summary)
