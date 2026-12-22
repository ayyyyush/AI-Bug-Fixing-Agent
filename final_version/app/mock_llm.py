"""Scripted offline LLM ("mock" provider).

Lets the whole pipeline -- retrieval, grounding, patch application, sandbox,
verifier, retry logic, git, the UI -- be exercised end to end with ZERO tokens
and fully deterministic. It is an answer-key replay, not an AI: it recognises a
catalog scenario by its issue text inside the coding prompt and answers with the
scenario's scripted edit blocks. Custom issues it does not know get an
explicit "cannot fix" answer, so a mock run can never be mistaken for real
capability. Some scenarios script a WRONG first attempt (or an unmatchable
SEARCH block) so the retry, diagnosis and adaptive-repair paths run for real:
the second answer is given only when the prompt contains the previous-attempt
block that a genuine retry would send.
"""

import json
import re
from typing import Any, Dict, Optional

from app import scenarios

PREVIOUS_MARKER = "PREVIOUS ATTEMPT"


def _block(file: str, search: str, replace: str) -> str:
    return f"FILE: {file}\n<<<<<<< SEARCH\n{search}\n=======\n{replace}\n>>>>>>> REPLACE\n"


def _find_scenario(prompt: str) -> Optional[Dict[str, Any]]:
    flat = re.sub(r"\s+", " ", prompt)
    best = None
    for s in scenarios.load_catalog()["scenarios"]:
        if re.sub(r"\s+", " ", s["issue_text"]) in flat:
            if best is None or len(s["issue_text"]) > len(best["issue_text"]):
                best = s
    return best


def complete(prompt: str) -> str:
    if "issue-understanding stage" in prompt:
        m = re.search(r"Issue text:\n(.*?)\n\nExtract", prompt, re.DOTALL)
        text = (m.group(1) if m else "").strip()
        first = re.split(r"(?<=[.!?])\s", text)[0]
        return json.dumps(
            {
                "problem_statement": first,
                "expected_behavior": "The behavior described as correct in the issue.",
                "observed_behavior": text,
                "constraints": [],
                "acceptance_criteria": ["The failing test for this behavior passes."],
            }
        )

    if "planning stage" in prompt:
        return json.dumps(
            {
                "root_cause_hypothesis": "The retrieved function does not handle the case described in the issue.",
                "steps": ["Inspect the retrieved function", "Apply the smallest fix"],
                "test_strategy": "Run the failing test.",
                "confidence": 0.9,
                "needs_retrieval_retry": False,
                "rewritten_query": "",
            }
        )

    if "coding stage" in prompt:
        s = _find_scenario(prompt)
        if s is None:
            return "SUMMARY: The offline mock model only knows the catalog scenarios; use a real provider for custom issues.\n"
        mock = s["mock"]
        retry = PREVIOUS_MARKER in prompt
        if not retry and mock.get("bad_search"):
            b = mock["bad_search"]
            return f"SUMMARY: {s['title']} (first try).\n\n" + _block(b["file"], b["search"], b["replace"])
        if not retry and mock.get("wrong"):
            b = mock["wrong"]
            return f"SUMMARY: Adjusted a threshold (first try).\n\n" + _block(b["file"], b["search"], b["replace"])
        body = "\n".join(_block(b["file"], b["search"], b["replace"]) for b in mock["edits"])
        return f"SUMMARY: {s['answer_key']['explanation']}\n\n" + body

    return "(mock) unrecognised prompt"
