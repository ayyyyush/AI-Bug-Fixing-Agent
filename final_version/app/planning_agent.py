"""STAGE 5 -- Planning.

Adaptive compute: when execution grounding already pinned the bug (a target
failing test + suspect code from its traceback), a separate LLM planning call
adds little -- the coder gets the failing test, the traceback digest and the
suspect function directly. In that case the plan is BUILT FROM THE EVIDENCE
with zero tokens (`source="grounded"`). Only when evidence is missing/weak
does an LLM call produce root-cause hypothesis + steps + confidence, with the
original one-shot retrieval retry for low confidence.

PLANNER_MODE env: auto (default) | always | never-llm

Runnable standalone:
    python -m app.planning_agent
"""

import json
import os
import re
from typing import Optional

from app.llm_client import call_llm
from app.models import IssueSpec, RankedContext, RepairPlan

CONFIDENCE_THRESHOLD = 0.4

PLANNING_PROMPT_TEMPLATE = """You are the planning stage of an automated bug-repair agent. You do not write code; you produce a short repair plan for a separate coding agent.

Issue:
  Problem:  {problem_statement}
  Expected: {expected_behavior}
  Observed: {observed_behavior}

Retrieved code (most relevant first):
{context_block}
{evidence_block}
Respond with ONLY this JSON object (no markdown fence):
{{"root_cause_hypothesis": "<what is wrong and where, 1-2 sentences>",
  "steps": ["<step>", "..."],
  "test_strategy": "<how to prove the fix, 1 sentence>",
  "confidence": <0.0-1.0: confidence the code above contains the bug>,
  "needs_retrieval_retry": <true only if the code responsible is clearly NOT shown above>,
  "rewritten_query": "<a better search query if needs_retrieval_retry, else empty string>"}}
"""


class PlanParseError(Exception):
    pass


def _parse_json_response(text: str) -> dict:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(json)?\s*\n", "", cleaned)
    cleaned = re.sub(r"\n```\s*$", "", cleaned)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _context_block(ctx: RankedContext, max_chars: int = 5000) -> str:
    if not ctx.chunks:
        return "(no context retrieved)"
    parts, used = [], 0
    for c in ctx.chunks:
        if c.role == "test":
            continue
        rel = os.path.relpath(c.file_path, ctx.repo_root) if ctx.repo_root else c.file_path
        block = f"--- {c.symbol_name} in {rel}:{c.start_line}-{c.end_line} [{', '.join(c.sources)}] ---\n{c.code}"
        if used + len(block) > max_chars:
            break
        parts.append(block)
        used += len(block)
    return "\n\n".join(parts)


def planner_mode() -> str:
    m = os.getenv("PLANNER_MODE", "auto").lower()
    return m if m in ("auto", "always", "never-llm") else "auto"


def grounded_plan(ctx: RankedContext) -> Optional[RepairPlan]:
    ev = ctx.evidence
    if ev is None or not ev.strong:
        return None
    top = ev.suspects[0]
    rel = os.path.relpath(str(top["file"]), ctx.repo_root) if ctx.repo_root else str(top["file"])
    names = ", ".join(t.split("::")[-1] for t in ev.targets)
    steps = [
        f"Read `{top['symbol']}` in {rel} and the failing test(s): {names}.",
        f"Find the specific defect that produces: {ev.error_line or 'the failing assertion'}.",
        "Make the smallest change that fixes it. Do not modify tests or unrelated code.",
    ]
    return RepairPlan(
        root_cause_hypothesis=f"{ev.error_line or 'Target test fails'} -- suspect: {top['symbol']} ({top['why']}).",
        steps=steps,
        test_strategy=f"Target test(s) must pass: {names}; no other test may regress.",
        confidence=min(0.95, 0.5 + ev.confidence / 2),
        source="grounded",
    )


def create_repair_plan(issue_spec: IssueSpec, ranked_context: RankedContext, last_failure: Optional[str] = None) -> RepairPlan:
    mode = planner_mode()
    if mode != "always" and not last_failure:
        plan = grounded_plan(ranked_context)
        if plan is not None:
            return plan
    if mode == "never-llm":
        return RepairPlan(
            root_cause_hypothesis="(no LLM planning)", steps=[], test_strategy="", confidence=0.5, source="grounded"
        )

    ev = ranked_context.evidence
    evidence_block = ""
    if ev and ev.digest:
        evidence_block = f"\nFailing test evidence:\n{ev.digest}\n"
    if last_failure:
        evidence_block += f"\nA previous fix attempt failed:\n{last_failure[:1200]}\n"

    prompt = PLANNING_PROMPT_TEMPLATE.format(
        problem_statement=issue_spec.problem_statement or issue_spec.raw_text,
        expected_behavior=issue_spec.expected_behavior or "(not specified)",
        observed_behavior=issue_spec.observed_behavior or "(not specified)",
        context_block=_context_block(ranked_context),
        evidence_block=evidence_block,
    )
    result = call_llm(prompt, purpose="planning")
    try:
        data = _parse_json_response(result.text)
    except (json.JSONDecodeError, ValueError):
        return RepairPlan(
            root_cause_hypothesis="Could not parse planning response.", steps=[], test_strategy="", confidence=0.0,
            needs_retrieval_retry=True, rewritten_query=issue_spec.problem_statement or issue_spec.raw_text,
        )

    confidence = float(data.get("confidence", 0.5) or 0.0)
    # enforced in code, not trusted from the model's own boolean
    needs_retry = bool(data.get("needs_retrieval_retry", False)) or confidence < CONFIDENCE_THRESHOLD
    return RepairPlan(
        root_cause_hypothesis=str(data.get("root_cause_hypothesis") or "").strip(),
        steps=[str(s) for s in (data.get("steps") or [])],
        test_strategy=str(data.get("test_strategy") or "").strip(),
        confidence=confidence,
        needs_retrieval_retry=needs_retry,
        rewritten_query=(str(data.get("rewritten_query")).strip() or None) if needs_retry else None,
        source="llm",
    )


if __name__ == "__main__":
    from app import sandbox
    from app.grounding import build_evidence
    from app.repo_analyzer import analyze_repo
    from app.retrieval import retrieve_context

    repo = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures", "shop_checkout")
    text = "Checking out with an empty cart crashes with a ZeroDivisionError instead of returning a zero total."
    spec = IssueSpec(raw_text=text, problem_statement=text, expected_behavior="", observed_behavior=text)
    rm = analyze_repo(repo, use_cache=False)
    base = sandbox.run_baseline(repo, "cli")
    ev = build_evidence(spec, base, rm)
    plan = create_repair_plan(spec, retrieve_context(spec, rm, evidence=ev))
    print(plan)
    sandbox.cleanup_workdir(base.workdir)
