"""Explicit, named tools the ReAct orchestration loop invokes by name.

Runnable standalone:
    python -m agent.tools
"""

import os
import subprocess
import sys
from typing import Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import retriever
from agent.guardrails import validate_and_write_patch

TEST_TIMEOUT_SECONDS = 60


def retrieve_context(query: str, top_k: int = 3):
    """Wraps the retriever module: embed `query` and return the top-k code chunks."""
    return retriever.retrieve_context(query, top_k=top_k)


def read_file(path: str) -> str:
    """Read a file's current contents."""
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def write_patch(path: str, new_code: str, repo_root: str) -> Tuple[bool, str]:
    """Write a patch to disk — ONLY by calling through guardrails. Never writes directly."""
    return validate_and_write_patch(path, new_code, repo_root)


def run_tests(repo_path: str, timeout: int = TEST_TIMEOUT_SECONDS) -> Tuple[bool, str]:
    """Run pytest against repo_path via subprocess. Returns (passed, combined_output)."""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", str(repo_path), "-v"],
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
        output = result.stdout + "\n" + result.stderr
        return result.returncode == 0, output
    except subprocess.TimeoutExpired as e:
        return False, f"Test run timed out after {timeout}s: {e}"


TOOLS = {
    "retrieve_context": retrieve_context,
    "read_file": read_file,
    "write_patch": write_patch,
    "run_tests": run_tests,
}


if __name__ == "__main__":
    sample_repo = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sample_repo")
    retriever.index_repo(sample_repo)

    print("-- retrieve_context --")
    for chunk in TOOLS["retrieve_context"]("cart total is wrong when the cart is empty", 2):
        print(f"  {chunk['symbol_name']} in {chunk['file_path']}")

    print("\n-- read_file --")
    checkout_path = os.path.join(sample_repo, "checkout.py")
    print(f"  read {len(TOOLS['read_file'](checkout_path))} chars from {checkout_path}")

    print("\n-- run_tests (expected to fail: sample_repo has 2 seeded bugs) --")
    passed, output = TOOLS["run_tests"](sample_repo)
    print(f"  passed={passed}")
    print(output[-800:])
