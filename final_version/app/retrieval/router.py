"""Retrieval router -- deterministic, ZERO LLM calls.

The first final_version spent an LLM call on every retrieval just to label the
issue as stack_trace / behavioral / refactor, and (despite its docstring)
repeated it on every adaptive-repair retrieval. The label only picks which
cheap local retrievers run, so a regex classifier loses nothing and saves
tokens on every run.

Runnable standalone:
    python -m app.retrieval.router "<issue text>"
"""

import re

from app.models import IssueSpec

ROUTES = {
    "stack_trace": ["semantic", "lexical", "structural"],
    "behavioral": ["semantic", "lexical", "structural", "dependency", "test_aware"],
    "refactor": ["semantic", "structural", "dependency", "test_aware"],
    "unknown": ["semantic", "lexical", "structural", "dependency", "test_aware"],
}

_STACK_TRACE_HINTS = re.compile(
    r"(traceback|\b\w+(Error|Exception)\b|\bcrash(es|ed)?\b|\braise[sd]?\b|\bthrows?\b|File \".*\", line \d+)", re.IGNORECASE
)
_REFACTOR_HINTS = re.compile(r"\b(refactor|rename|clean ?up|restructure|simplify|extract)\b", re.IGNORECASE)


def classify_issue(issue_spec: IssueSpec) -> str:
    text = f"{issue_spec.raw_text} {issue_spec.problem_statement} {issue_spec.observed_behavior}"
    if _REFACTOR_HINTS.search(text):
        return "refactor"
    if _STACK_TRACE_HINTS.search(text):
        return "stack_trace"
    return "behavioral"


def active_retrievers(issue_type: str):
    return list(ROUTES.get(issue_type, ROUTES["unknown"]))


if __name__ == "__main__":
    import sys

    text = sys.argv[1] if len(sys.argv) > 1 else "The app crashes with a KeyError when I look up a missing product."
    spec = IssueSpec(raw_text=text, problem_statement=text, expected_behavior="", observed_behavior=text)
    t = classify_issue(spec)
    print(t, active_retrievers(t))
