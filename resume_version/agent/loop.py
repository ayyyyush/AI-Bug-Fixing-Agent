"""Top-level entry point: index the repo, run the ReAct loop, write a JSON report.

Runnable standalone:
    python -m agent.loop [repo_path] ["bug description"]
"""

import json
import os
import sys
import time
import uuid
from typing import Any, Dict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import retriever
from agent.guardrails import WALL_CLOCK_TIMEOUT_SECONDS, RunBudget
from agent.planner_agent import run_react_loop

RESUME_VERSION_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORTS_DIR = os.path.join(RESUME_VERSION_ROOT, "reports")


def resolve_issue(repo_path: str, bug_description: str, max_retries: int = 2) -> Dict[str, Any]:
    """Run the full pipeline and persist a JSON report to reports/{run_id}.json."""
    run_id = uuid.uuid4().hex[:12]
    start_time = time.time()

    os.makedirs(REPORTS_DIR, exist_ok=True)

    # Idempotent and cheap for a small demo repo; keeps the index in sync with
    # whatever state the target repo is in right before this run.
    retriever.index_repo(repo_path)

    budget = RunBudget(max_retries=max_retries, timeout_seconds=WALL_CLOCK_TIMEOUT_SECONDS)
    result = run_react_loop(repo_path, bug_description, budget)

    report = {
        "run_id": run_id,
        "repo_path": os.path.abspath(repo_path),
        "bug_description": bug_description,
        "status": result["status"],
        "attempts": result["attempts"],
        "max_retries": budget.max_retries,
        "final_patch": result["final_patch"],
        "history": result["history"],
        "elapsed_seconds": round(time.time() - start_time, 2),
    }

    report_path = os.path.join(REPORTS_DIR, f"{run_id}.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    report["report_path"] = report_path
    return report


if __name__ == "__main__":
    repo = sys.argv[1] if len(sys.argv) > 1 else os.path.join(RESUME_VERSION_ROOT, "sample_repo")
    bug = (
        sys.argv[2]
        if len(sys.argv) > 2
        else "calculate_average_price crashes with a ZeroDivisionError when the cart is empty"
    )

    result = resolve_issue(repo, bug)
    summary = {k: v for k, v in result.items() if k != "history"}
    print(json.dumps(summary, indent=2))
    print(f"\nFull report written to: {result['report_path']}")
