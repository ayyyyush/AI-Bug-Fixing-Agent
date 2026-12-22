"""STAGE 1 -- Issue Understanding.

resume_version treats the whole `bug_description` string as an opaque query
string handed straight to embedding + the patch prompt. This stage turns it
into a structured IssueSpec first, via one LLM call, so later stages (the
retrieval router, the planner, the git commit message) can each use the
specific field they need instead of re-parsing the raw sentence themselves.

Runnable standalone:
    python -m app.issue_understanding "<issue text>"
"""

import json
import re

from app.llm_client import call_llm
from app.models import IssueSpec

ISSUE_PROMPT_TEMPLATE = """You are the issue-understanding stage of an automated bug-repair agent.

Issue text:
{issue_text}

Extract the following fields as EXACT JSON, with no markdown code fence and no commentary outside the JSON object:
{{
  "problem_statement": "<one sentence: what is broken>",
  "expected_behavior": "<what should happen instead>",
  "observed_behavior": "<what actually happens, including any error type/message mentioned>",
  "constraints": ["<any explicit constraint, e.g. 'must not change the public API'>"],
  "acceptance_criteria": ["<concrete, testable criterion that would prove the bug is fixed>"]
}}

If a field isn't explicit, infer the most reasonable value. Keep every field to one short sentence.
"""


def _parse_json_response(text: str) -> dict:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(json)?\s*\n", "", cleaned)
    cleaned = re.sub(r"\n```\s*$", "", cleaned)
    return json.loads(cleaned)


def parse_issue(issue_text: str) -> IssueSpec:
    """One LLM call that extracts a structured IssueSpec from raw issue text."""
    prompt = ISSUE_PROMPT_TEMPLATE.format(issue_text=issue_text)
    result = call_llm(prompt, purpose="issue understanding")

    try:
        data = _parse_json_response(result.text)
    except (json.JSONDecodeError, ValueError):
        # A malformed LLM response degrades to a minimal spec built straight
        # from the raw text, rather than crashing the whole run at stage 1.
        data = {
            "problem_statement": issue_text.strip().splitlines()[0][:200],
            "expected_behavior": "",
            "observed_behavior": issue_text.strip(),
            "constraints": [],
            "acceptance_criteria": [],
        }

    return IssueSpec(
        raw_text=issue_text,
        problem_statement=str(data.get("problem_statement") or "").strip(),
        expected_behavior=str(data.get("expected_behavior") or "").strip(),
        observed_behavior=str(data.get("observed_behavior") or "").strip(),
        constraints=list(data.get("constraints") or []),
        acceptance_criteria=list(data.get("acceptance_criteria") or []),
    )


if __name__ == "__main__":
    import sys

    text = (
        sys.argv[1]
        if len(sys.argv) > 1
        else "Checking out with an empty cart crashes with a ZeroDivisionError instead of returning a zero total."
    )
    spec = parse_issue(text)
    print(f"problem_statement:   {spec.problem_statement}")
    print(f"expected_behavior:   {spec.expected_behavior}")
    print(f"observed_behavior:   {spec.observed_behavior}")
    print(f"constraints:         {spec.constraints}")
    print(f"acceptance_criteria: {spec.acceptance_criteria}")
    print(f"slug:                {spec.slug()}")
