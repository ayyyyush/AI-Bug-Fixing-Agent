"""Safety layer enforced on every write and every retry loop.

Runnable standalone:
    python -m agent.guardrails
"""

import ast
import os
import time
from typing import Optional, Tuple

MAX_RETRIES = 3
WALL_CLOCK_TIMEOUT_SECONDS = 300


def is_path_within_repo(path: str, repo_root: str) -> bool:
    """True only if `path` resolves inside `repo_root` — never any path outside it."""
    repo_root_abs = os.path.abspath(repo_root)
    target_abs = os.path.abspath(path)
    try:
        common = os.path.commonpath([repo_root_abs, target_abs])
    except ValueError:
        # Different drives on Windows, or otherwise incomparable paths.
        return False
    return common == repo_root_abs


def validate_syntax(code: str) -> Tuple[bool, Optional[str]]:
    """Every LLM-generated patch must parse as valid Python before it is ever written."""
    try:
        ast.parse(code)
        return True, None
    except SyntaxError as e:
        return False, str(e)


def validate_and_write_patch(path: str, new_code: str, repo_root: str) -> Tuple[bool, str]:
    """The ONLY sanctioned way to write an LLM-generated patch to disk.

    Enforces, in order:
      1. Path whitelisting — target must resolve inside repo_root.
      2. AST-valid syntax — rejected patches are never written and are
         treated as a failed attempt so the caller can retry with the error
         fed back into the next LLM call.
    """
    if not is_path_within_repo(path, repo_root):
        return False, f"Guardrail rejected write: '{path}' is outside the whitelisted repo root '{repo_root}'"

    ok, error = validate_syntax(new_code)
    if not ok:
        return False, f"Guardrail rejected patch: invalid Python syntax — {error}"

    with open(path, "w", encoding="utf-8") as f:
        f.write(new_code)
    return True, f"Patch written to {path}"


class RunBudget:
    """Tracks retry count and wall-clock timeout for a single resolve_issue run.

    The MAX_RETRIES cap is enforced here regardless of what a caller requests,
    so the hard retry cap is a real invariant, not just a default argument.
    """

    def __init__(self, max_retries: int = MAX_RETRIES, timeout_seconds: int = WALL_CLOCK_TIMEOUT_SECONDS):
        self.max_retries = min(max_retries, MAX_RETRIES)
        self.timeout_seconds = timeout_seconds
        self.attempts = 0
        self._start_time = time.monotonic()

    def can_retry(self) -> bool:
        if self.attempts >= self.max_retries:
            return False
        if (time.monotonic() - self._start_time) >= self.timeout_seconds:
            return False
        return True

    def record_attempt(self) -> None:
        self.attempts += 1

    def time_remaining(self) -> float:
        return max(0.0, self.timeout_seconds - (time.monotonic() - self._start_time))


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        ok, msg = validate_and_write_patch(os.path.join(tmp, "good.py"), "def foo():\n    return 1\n", tmp)
        print(f"[valid syntax, in-repo]      ok={ok}  msg={msg}")

        ok, msg = validate_and_write_patch(os.path.join(tmp, "bad.py"), "def foo(:\n    pass", tmp)
        print(f"[invalid syntax]             ok={ok}  msg={msg}")

        outside = os.path.join(os.path.dirname(tmp), "escape.py")
        ok, msg = validate_and_write_patch(outside, "x = 1\n", tmp)
        print(f"[path outside repo]          ok={ok}  msg={msg}")

        budget = RunBudget(max_retries=3, timeout_seconds=60)
        while budget.can_retry():
            budget.record_attempt()
            print(f"attempt {budget.attempts} allowed")
        print("retry cap reached:", not budget.can_retry())
