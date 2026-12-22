"""Safety layer -- enforced code, not prompt instructions.

Checks applied to every diff before ANY file is written (staged copy or real
repo):
  1. every path resolves inside the repo root                (path whitelist)
  2. only Python source files                                (scope)
  3. every file parses with ast.parse                        (syntax)
  4. existing tests / test config are never modified         (anti test-tampering)
       -- a fix that "passes" by editing the test is not a fix. New test files
          named test_*.py may be added; conftest.py / ini / CI files may not.
  5. no function/class that existed before silently disappears (anti-truncation)
  6. the patch is small (changed-line cap)                   (minimal-change)
Validation is all-or-nothing: either the whole diff clears every check and is
written, or nothing touches disk.

RunBudget bounds iterations, wall-clock time AND tokens -- the LLM free tiers
are the scarcest resource, so a run stops starting new attempts once it has
spent most of its token budget.

Runnable standalone:
    python -m app.guardrails
"""

import ast
import difflib
import os
import time
from typing import Dict, List, Optional, Set, Tuple

from app import events
from app.models import Diff

MAX_ITERATIONS = 4
WALL_CLOCK_TIMEOUT_SECONDS = 600
DEFAULT_TOKEN_BUDGET = 40000
MAX_CHANGED_LINES = 120

PROTECTED_FILENAMES = {
    "conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml", ".coveragerc", "noxfile.py",
}
PROTECTED_DIR_PARTS = {".github", ".gitlab", ".circleci"}
TEST_DIR_PARTS = {"tests", "test"}


def is_path_within_repo(path: str, repo_root: str) -> bool:
    repo_root_abs = os.path.abspath(repo_root)
    target_abs = os.path.abspath(path)
    try:
        common = os.path.commonpath([repo_root_abs, target_abs])
    except ValueError:
        return False  # different drives on Windows
    return common == repo_root_abs


def is_test_path(path: str, repo_root: str) -> bool:
    rel = os.path.relpath(os.path.abspath(path), os.path.abspath(repo_root))
    parts = rel.replace("\\", "/").split("/")
    name = parts[-1]
    return name.startswith("test_") or name.endswith("_test.py") or any(p in TEST_DIR_PARTS for p in parts[:-1])


def is_protected_config(path: str, repo_root: str) -> bool:
    rel = os.path.relpath(os.path.abspath(path), os.path.abspath(repo_root))
    parts = rel.replace("\\", "/").split("/")
    return parts[-1] in PROTECTED_FILENAMES or any(p in PROTECTED_DIR_PARTS for p in parts[:-1])


def validate_syntax(code: str) -> Tuple[bool, Optional[str]]:
    try:
        ast.parse(code)
        return True, None
    except SyntaxError as e:
        return False, f"{e.msg} (line {e.lineno})"


def _qualified_defs(code: str) -> Set[str]:
    """Names of every function/class (Class.method for methods) in `code`."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return set()
    names: Set[str] = set()

    def visit(node, prefix=""):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                q = f"{prefix}{child.name}"
                names.add(q)
                visit(child, q + ".")
            else:
                visit(child, prefix)

    visit(tree)
    return names


def count_changed_lines(old: str, new: str) -> int:
    n = 0
    for line in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0):
        if line.startswith(("+++", "---", "@@")):
            continue
        if line.startswith(("+", "-")):
            n += 1
    return n


def check_diff(
    diff: Diff,
    repo_root: str,
    allow_test_edits: bool = False,
    max_changed_lines: int = MAX_CHANGED_LINES,
    allow_symbol_removal: bool = False,
) -> Tuple[bool, str]:
    """Validate a diff against the repo as it is on disk right now. Writes nothing."""
    if not diff.files_changed:
        return False, "Guardrail rejected patch: diff has no files_changed"

    total_changed = 0
    for path, code in diff.files_changed.items():
        if not is_path_within_repo(path, repo_root):
            return False, f"Guardrail rejected write: '{path}' is outside the whitelisted repo root '{repo_root}'"
        if not path.endswith(".py"):
            return False, f"Guardrail rejected write: '{os.path.basename(path)}' is not a Python source file"

        exists = os.path.isfile(path)
        rel = os.path.relpath(path, repo_root)
        if not allow_test_edits:
            if is_protected_config(path, repo_root):
                return False, f"Guardrail rejected write: '{rel}' is a protected test/CI config file (test-tampering guard)"
            if exists and is_test_path(path, repo_root):
                return False, (
                    f"Guardrail rejected write: '{rel}' is an existing test file. Fix the source code, "
                    "not the test (test-tampering guard)"
                )

        ok, error = validate_syntax(code)
        if not ok:
            return False, f"Guardrail rejected patch for '{rel}': invalid Python syntax - {error}"

        if exists:
            with open(path, "r", encoding="utf-8") as f:
                old = f.read()
            total_changed += count_changed_lines(old, code)
            if not allow_symbol_removal:
                removed = sorted(_qualified_defs(old) - _qualified_defs(code))
                if removed:
                    return False, (
                        f"Guardrail rejected patch for '{rel}': it removes existing definition(s) {removed}. "
                        "Keep every function/class that is not part of the fix."
                    )
        else:
            total_changed += len(code.splitlines())

    if total_changed > max_changed_lines:
        return False, (
            f"Guardrail rejected patch: {total_changed} changed lines exceeds the {max_changed_lines}-line "
            "limit. Make a smaller, targeted change."
        )
    return True, "ok"


def validate_and_write_diff(diff: Diff, repo_root: str, **opts) -> Tuple[bool, str]:
    """check_diff, then write every file -- all-or-nothing."""
    ok, msg = check_diff(diff, repo_root, **opts)
    if not ok:
        return False, msg
    for path, code in diff.files_changed.items():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(code if code.endswith("\n") else code + "\n")
    return True, f"Patch written to {len(diff.files_changed)} file(s): {', '.join(os.path.basename(p) for p in diff.files_changed)}"


def validate_and_write_patch(path: str, new_code: str, repo_root: str) -> Tuple[bool, str]:
    """Single-file write, kept for parity with resume_version's tools.write_patch."""
    return validate_and_write_diff(Diff(files_changed={path: new_code}, unified_diff="", summary=""), repo_root)


class RunBudget:
    """Bounds one run: iterations, wall-clock seconds, and LLM tokens."""

    def __init__(
        self,
        max_iterations: int = 3,
        timeout_seconds: int = WALL_CLOCK_TIMEOUT_SECONDS,
        max_tokens: int = DEFAULT_TOKEN_BUDGET,
    ):
        self.max_iterations = max(1, min(max_iterations, MAX_ITERATIONS))
        self.timeout_seconds = timeout_seconds
        self.max_tokens = max_tokens
        self.attempts = 0
        self.stop_reason: Optional[str] = None
        self._start_time = time.monotonic()

    def tokens_used(self) -> int:
        return events.tokens_used()

    def can_retry(self) -> bool:
        if self.attempts >= self.max_iterations:
            self.stop_reason = "iteration budget exhausted"
            return False
        if (time.monotonic() - self._start_time) >= self.timeout_seconds:
            self.stop_reason = "wall-clock budget exhausted"
            return False
        # An attempt costs roughly one more prompt+completion; don't start one we can't afford.
        if self.attempts > 0 and self.tokens_used() >= int(self.max_tokens * 0.85):
            self.stop_reason = "token budget exhausted"
            return False
        return True

    def record_attempt(self) -> None:
        self.attempts += 1

    def time_remaining(self) -> float:
        return max(0.0, self.timeout_seconds - (time.monotonic() - self._start_time))


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        a = os.path.join(tmp, "a.py")
        print("[valid new file]   ", validate_and_write_diff(Diff({a: "def a():\n    return 1\n"}, "", ""), tmp))
        print("[syntax error]     ", validate_and_write_diff(Diff({os.path.join(tmp, "b.py"): "def b(:\n"}, "", ""), tmp))
        print("[outside repo]     ", validate_and_write_diff(Diff({os.path.join(os.path.dirname(tmp), "x.py"): "x=1\n"}, "", ""), tmp))
        print("[removes function] ", validate_and_write_diff(Diff({a: "x = 1\n"}, "", ""), tmp))
        t = os.path.join(tmp, "test_a.py")
        open(t, "w").write("def test_a():\n    assert True\n")
        print("[edits a test]     ", validate_and_write_diff(Diff({t: "def test_a():\n    pass\n"}, "", ""), tmp))
        print("[hard cap]         ", RunBudget(max_iterations=999).max_iterations)
