"""STAGE 8 -- Adaptive repair (deterministic; zero extra LLM calls).

Chooses the next attempt's strategy from the failure category and rebuilds
the context accordingly. Re-planning with an LLM is deliberately NOT the
default: each failed attempt already costs a coding call, and tokens are the
scarce resource. The retry's power comes from better *evidence*, not more
LLM hops:

  Format / Compilation / Environment / Timeout
      the context was fine, the edit was not -> keep context, feed the exact
      error back (cheap).
  Logical / Runtime / Regression / TestTampering
      the first location guess was incomplete -> refresh the execution
      evidence from the NEW failures (new traceback frames become suspects),
      widen retrieval by two chunks, and hand the coder the previous patch plus
      the failure of only the tests that matter.

Set PLANNER_MODE=always to also re-plan with the LLM on these categories.

Runnable standalone:
    python -m app.adaptive_repair   (see the orchestrator for the full flow)
"""

from typing import Dict, Optional, Tuple

from app import grounding
from app.models import Evidence, FailureInfo, IssueSpec, RankedContext, RepairPlan, RepoMap, TestResult
from app.planning_agent import create_repair_plan, planner_mode
from app.retrieval import retrieve_context

KEEP_CONTEXT_CATEGORIES = {"Format", "Compilation", "Environment", "Timeout"}


def plan_next_iteration(
    failure: FailureInfo,
    plan: RepairPlan,
    ctx: RankedContext,
    issue: IssueSpec,
    repo_map: RepoMap,
    test_result: Optional[TestResult] = None,
) -> Tuple[RepairPlan, RankedContext, str]:
    """-> (plan, context, strategy description for the UI)"""
    if failure.category in KEEP_CONTEXT_CATEGORIES:
        return plan, ctx, f"{failure.category}: keep context, feed the exact error back to the coder"

    evidence = ctx.evidence
    if evidence is None:
        evidence = Evidence()
    # new evidence: tests that now fail because of / despite the patch
    if test_result is not None and failure.failing_tests:
        if not evidence.targets:
            evidence.targets = [t for t in failure.failing_tests if t in test_result.failure_text][:2]
        evidence = grounding.refresh_evidence(evidence, test_result.failure_text, repo_map, extra_ids=failure.failing_tests)

    new_ctx = retrieve_context(
        issue, repo_map, evidence=evidence if evidence.targets else None,
        top_k=min(9, len(ctx.chunks) + 2), query_override=ctx.query,
    )
    strategy = f"{failure.category}: refreshed execution evidence, widened retrieval to {len(new_ctx.chunks)} chunks"
    new_plan = plan
    if planner_mode() == "always":
        new_plan = create_repair_plan(issue, new_ctx, last_failure=failure.detail)
        strategy += ", re-planned with the LLM"
    elif failure.error_type or failure.offending_symbol:
        new_plan = RepairPlan(
            root_cause_hypothesis=f"{plan.root_cause_hypothesis} (attempt failed with {failure.error_type or failure.category}"
            f"{' in ' + failure.offending_symbol if failure.offending_symbol else ''})",
            steps=plan.steps, test_strategy=plan.test_strategy, confidence=plan.confidence, source=plan.source,
        )
    return new_plan, new_ctx, strategy
