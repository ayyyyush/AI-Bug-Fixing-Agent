"""ORCHESTRATOR -- the live, execution-grounded repair pipeline.

    workspace -> 1 issue -> 2 analyze -> 3 baseline -> 4 ground -> 5 retrieve -> 6 plan
              -> loop: 7 code -> 8 verify -> (9 regress | diagnose -> repair) -> 10 promote
              -> 11 git -> 12 report

Every stage emits events (app/events.py) that the API streams to the browser;
the same events are saved in the run's JSON so a past run can be replayed.

Design decisions worth knowing:
  * The real repo is never written until a patch is VERIFIED (target tests flip
    to passing, nothing regresses, no tests vanish). In workspace mode (default
    for UI/API runs) "real repo" is a disposable copy of a fixture.
  * Tokens are the scarce resource: execution grounding replaces the router and
    usually the planner LLM call, edits are search/replace (tiny outputs), retries
    reuse evidence instead of re-planning, and RunBudget stops a run before it
    exhausts its token budget.
  * A failed run leaves the repository untouched and still returns every attempt's
    diff and verdict, so a human can see what was tried.

Runnable standalone:
    python -m app.orchestrator <repo_path> "<issue text>" [max_iterations]
"""

import dataclasses
import json
import os
import time
import uuid
from typing import Any, Dict, List, Optional

from app import events, git_integration, guardrails, regression, sandbox, scenarios
from app.adaptive_repair import plan_next_iteration
from app.coding_agent import PatchParseError, generate_patch
from app.failure_analyzer import analyze_failure
from app.grounding import build_evidence
from app.issue_understanding import parse_issue
from app.llm_client import configured_providers, current_mode
from app.models import (
    Diff, Evidence, FailureInfo, GitResult, IssueSpec, IterationLog, RankedContext, RegressionResult, RepairPlan,
    RepoMap, RunReport, TestResult,
)
from app.planning_agent import create_repair_plan
from app.repo_analyzer import analyze_repo
from app.report import build_report
from app.retrieval import retrieve_context
from app.retrieval.semantic import embedder_name as semantic_embedder_name

FINAL_VERSION_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORTS_DIR = os.path.join(FINAL_VERSION_ROOT, "data", "runs")


def _rel(path: str, root: str) -> str:
    try:
        return os.path.relpath(path, root).replace("\\", "/")
    except ValueError:
        return path


def _chunk_view(c, root: str) -> Dict[str, Any]:
    return {
        "file": _rel(c.file_path, root), "symbol": c.symbol_name, "kind": c.symbol_type,
        "lines": f"{c.start_line}-{c.end_line}", "score": c.score, "role": c.role,
        "sources": c.sources, "ranks": c.ranks, "reason": c.reason,
    }


def _short(test_id: str) -> str:
    return test_id.split("::")[-1]


class _State:
    def __init__(self, run_id: str, repo_path: str, issue_text: str, mode: str, source_repo: str, scenario_id: Optional[str]):
        self.run_id, self.repo_path, self.issue_text = run_id, repo_path, issue_text
        self.mode, self.source_repo, self.scenario_id = mode, source_repo, scenario_id
        self.status = "failed"
        self.verdict = "failed"
        self.failure_reason: Optional[str] = None
        self.iterations = 0
        self.max_iterations = 0
        self.token_budget = 0
        self.final_diff: Optional[Diff] = None
        self.final_test: Optional[TestResult] = None
        self.final_regression: Optional[RegressionResult] = None
        self.git_result: Optional[GitResult] = None
        self.attempts: List[Dict[str, Any]] = []
        self.run_log: List[IterationLog] = []
        self.targets: List[str] = []
        self.sandbox_kind = "local"
        self.workdirs: List[str] = []

    def log(self, stage: str, iteration: int, **detail: Any) -> None:
        self.run_log.append(IterationLog(iteration=iteration, stage=stage, detail=detail))


def _pipeline(st: _State, max_iterations: int, targets: Optional[List[str]], max_tokens: int) -> None:
    root = st.repo_path

    # ---- 1 issue ---------------------------------------------------------
    with events.stage("issue", "Issue understanding") as s:
        spec = parse_issue(st.issue_text)
        s.summary = spec.problem_statement
        s.data = {
            "problem_statement": spec.problem_statement, "expected_behavior": spec.expected_behavior,
            "observed_behavior": spec.observed_behavior, "acceptance_criteria": spec.acceptance_criteria,
        }
    st.log("issue_understanding", 0, problem_statement=spec.problem_statement)
    events.check_cancel()

    # ---- 2 analyze -------------------------------------------------------
    with events.stage("analyze", "Repository analysis") as s:
        repo_map = analyze_repo(root, use_cache=(st.mode == "in_place"))
        symbols = repo_map.all_symbols()
        s.summary = f"{len(repo_map.files)} files, {len(symbols)} symbols, {len(repo_map.test_files)} test files"
        s.data = {
            "files": [
                {"path": _rel(f.path, root), "is_test": f.is_test, "symbols": [x.qualname or x.name for x in f.symbols]}
                for f in repo_map.files
            ],
            "build_system": repo_map.build_system,
        }
    st.log("repo_analyzer", 0, files=len(repo_map.files))
    events.check_cancel()

    # ---- 3 baseline ------------------------------------------------------
    with events.stage("baseline", "Baseline test run (before any patch)") as s:
        baseline = sandbox.run_baseline(root, st.run_id)
        sandbox.cleanup_workdir(baseline.workdir)
        st.sandbox_kind = baseline.sandbox
        outcomes = baseline.test_outcomes
        failing = regression.baseline_failing(outcomes)
        s.data = {
            "status": baseline.status, "sandbox": baseline.sandbox, "total": len(outcomes),
            "passed": sum(1 for o in outcomes.values() if o == "PASSED"), "failing": failing,
            "seconds": round(baseline.duration_seconds, 2), "outcomes": outcomes,
        }
        if baseline.status != "ok":
            s.status = "error"
            s.summary = f"The test suite could not run on the unmodified repo ({baseline.status})"
            s.data["output_tail"] = baseline.output[-1500:]
        else:
            s.summary = f"{len(outcomes)} tests: {len(outcomes) - len(failing)} pass, {len(failing)} fail before any change"
    st.log("baseline", 0, failing=failing, status=baseline.status)
    if baseline.status != "ok":
        st.failure_reason = f"baseline_unrunnable: {baseline.status}"
        return
    events.check_cancel()

    # ---- 4 ground --------------------------------------------------------
    with events.stage("ground", "Execution grounding (which failing test is this issue about?)") as s:
        evidence = build_evidence(spec, baseline, repo_map, targets)
        st.targets = list(evidence.targets)
        s.data = {
            "targets": evidence.targets, "confidence": evidence.confidence, "scores": evidence.selection_scores,
            "user_supplied": evidence.user_supplied, "error_line": evidence.error_line,
            "suspects": [
                {"file": _rel(str(x["file"]), root), "symbol": x["symbol"], "why": x["why"], "weight": x["weight"]}
                for x in evidence.suspects
            ],
            "digest": evidence.digest,
        }
        if evidence.targets:
            names = ", ".join(_short(t) for t in evidence.targets)
            s.summary = f"Target test(s): {names} (confidence {evidence.confidence:.2f}). Verifier will require them to pass."
        elif failing:
            s.summary = "No failing test clearly matches this issue -- the fix can only be reported as UNVERIFIED."
        else:
            s.summary = "The suite is green, so no test can prove the fix -- result will be UNVERIFIED."
    st.log("grounding", 0, targets=evidence.targets, confidence=evidence.confidence)
    events.check_cancel()

    # ---- 5 retrieve ------------------------------------------------------
    with events.stage("retrieve", "Hybrid retrieval + rank fusion") as s:
        ctx = retrieve_context(spec, repo_map, evidence=evidence)
        s.summary = f"{len([c for c in ctx.chunks if c.role != 'test'])} source chunks + {len([c for c in ctx.chunks if c.role == 'test'])} test chunks from {', '.join(ctx.retrievers_used)}"
        s.data = {
            "issue_type": spec.issue_type, "retrievers": ctx.retrievers_used,
            "chunks": [_chunk_view(c, root) for c in ctx.chunks], "prompt_chars": ctx.prompt_chars,
            "embedder": semantic_embedder_name(),
            "context_files": [_rel(p, root) for p in ctx.views],
        }
    st.log("retrieval", 0, chunks=[c.symbol_name for c in ctx.chunks])
    events.check_cancel()

    # ---- 6 plan ----------------------------------------------------------
    with events.stage("plan", "Repair plan") as s:
        plan = create_repair_plan(spec, ctx)
        if plan.needs_retrieval_retry and plan.rewritten_query:
            events.log(f"Planner confidence {plan.confidence:.2f} is low -- one retrieval retry with a rewritten query", level="warn", stage="plan")
            ctx = retrieve_context(spec, repo_map, evidence=evidence, query_override=plan.rewritten_query)
            plan = create_repair_plan(spec, ctx)
        s.summary = (
            "Built from execution evidence (0 tokens)" if plan.source == "grounded" else f"LLM plan, confidence {plan.confidence:.2f}"
        )
        s.data = {
            "source": plan.source, "root_cause_hypothesis": plan.root_cause_hypothesis, "steps": plan.steps,
            "test_strategy": plan.test_strategy, "confidence": plan.confidence,
        }
    st.log("planning", 0, source=plan.source, confidence=plan.confidence)
    events.check_cancel()

    # ---- repair loop -----------------------------------------------------
    budget = guardrails.RunBudget(max_iterations=max_iterations, max_tokens=max_tokens)
    st.max_iterations = budget.max_iterations
    last_attempt: Optional[Dict[str, str]] = None
    baseline_outcomes = dict(outcomes)
    prev_eval: Optional[RegressionResult] = None

    while budget.can_retry():
        events.check_cancel()
        budget.record_attempt()
        it = budget.attempts
        st.iterations = it
        events.emit(
            "iteration.start", message=f"Attempt {it} of {budget.max_iterations}", iteration=it,
            tokens_used=budget.tokens_used(), token_budget=budget.max_tokens, retry=last_attempt is not None,
        )
        attempt: Dict[str, Any] = {"iteration": it, "summary": "", "files": [], "unified_diff": "", "verdict": None}
        st.attempts.append(attempt)

        # ---- 7 code ----
        try:
            with events.stage("code", f"Coding agent -- attempt {it}", iteration=it) as s:
                diff = generate_patch(spec, plan, ctx, last_attempt, attempt=it)
                s.summary = diff.summary
                s.data = {"files": [_rel(p, root) for p in diff.files_changed], "edits": diff.edits}
            attempt.update(
                summary=diff.summary, files=[_rel(p, root) for p in diff.files_changed], unified_diff=diff.unified_diff
            )
            events.emit(
                "patch.proposed", stage="code", message=diff.summary, iteration=it,
                files=attempt["files"], unified_diff=diff.unified_diff, edits=diff.edits,
            )
        except PatchParseError as e:
            attempt.update(verdict="format_error", error=str(e))
            failure = FailureInfo(category="Format", failing_tests=[], error_type="PatchError", offending_symbol=None, detail=str(e))
            with events.stage("diagnose", "Failure analysis", iteration=it) as s:
                s.summary = "Format: the edit could not be applied"
                s.data = {"category": "Format", "detail": str(e)[:600]}
            last_attempt = {"diff": "", "failure": str(e)}
            attempt["category"] = "Format"
            st.log("coding_error", it, error=str(e))
            continue
        except RuntimeError as e:  # every LLM provider failed -- retrying burns nothing useful
            attempt.update(verdict="llm_unavailable", error=str(e))
            st.failure_reason = f"llm_unavailable: {str(e)[:200]}"
            return

        st.log("coding", it, files_changed=attempt["files"], summary=diff.summary)

        # ---- 8 verify ----
        with events.stage("verify", f"Sandbox tests + verifier -- attempt {it}", iteration=it) as s:
            only_new_files = all(not os.path.isfile(p) for p in diff.files_changed)
            test_result = sandbox.run_in_sandbox(root, diff, run_id=st.run_id, iteration=it)
            st.workdirs.append(test_result.workdir or "")
            evaluation = regression.evaluate_against_baseline(test_result, baseline_outcomes, st.targets)
            if evaluation.passed and not st.targets and only_new_files:
                evaluation.passed, evaluation.verified, evaluation.reason = False, False, "no_source_change"
            s.summary = _verdict_text(evaluation)
            s.status = "ok" if evaluation.passed else "failed"
            s.data = _eval_payload(evaluation, test_result)
        events.emit("tests.result", stage="verify", message=evaluation.reason, iteration=it, **_eval_payload(evaluation, test_result))
        attempt.update(
            verdict=evaluation.reason, passed=evaluation.passed, new_failures=evaluation.new_failures,
            fixed_tests=evaluation.fixed_tests, targets_unfixed=evaluation.targets_unfixed,
        )
        st.log("sandbox", it, passed=evaluation.passed, reason=evaluation.reason)

        if evaluation.passed:
            # ---- 9 regress (confirmation on a fresh copy) ----
            with events.stage("regress", "Confirmation run on a fresh copy", iteration=it) as s:
                confirm = regression.run_regression(
                    root, diff, baseline_outcomes, st.targets, st.run_id, iteration=100 + it, previous=evaluation
                )
                s.summary = _verdict_text(confirm)
                s.status = "ok" if confirm.passed else "failed"
                s.data = {"reason": confirm.reason, "verified": confirm.verified, "new_failures": confirm.new_failures}
            st.log("regression", it, passed=confirm.passed)
            if confirm.passed:
                events.check_cancel()  # last chance to stop before the real repo is written
                # ---- 10 promote ----
                with events.stage("promote", "Apply verified patch to the repository", iteration=it) as s:
                    ok, msg = guardrails.validate_and_write_diff(diff, root)
                    s.summary = msg
                    s.status = "ok" if ok else "error"
                if ok:
                    st.status = "success"
                    st.verdict = "verified" if confirm.verified else "unverified"
                    st.final_diff, st.final_test, st.final_regression = diff, test_result, confirm
                    attempt["verdict"] = "accepted"
                    break
                last_attempt = {"diff": diff.unified_diff, "failure": msg}
                continue
            evaluation = confirm  # the confirmation disagreed: treat like any other failure

        # ---- diagnose + repair ----
        with events.stage("diagnose", "Failure analysis", iteration=it) as s:
            failure = analyze_failure(test_result, evaluation)
            s.summary = f"{failure.category}: {failure.error_type or evaluation.reason}"
            s.data = {
                "category": failure.category, "error_type": failure.error_type, "offending_symbol": failure.offending_symbol,
                "failing_tests": failure.failing_tests, "detail": failure.detail,
            }
        attempt["category"] = failure.category
        st.log("failure_analysis", it, category=failure.category)
        last_attempt = {"diff": diff.unified_diff, "failure": failure.detail}
        if budget.attempts < budget.max_iterations and budget.tokens_used() < int(budget.max_tokens * 0.85):
            with events.stage("repair", "Adaptive repair", iteration=it) as s:
                plan, ctx, strategy = plan_next_iteration(failure, plan, ctx, spec, repo_map, test_result)
                attempt["strategy"] = strategy
                s.summary = strategy
                s.data = {"chunks": [_chunk_view(c, root) for c in ctx.chunks], "strategy": strategy}
        sandbox.cleanup_workdir(test_result.workdir)

    if st.status != "success":
        st.failure_reason = st.failure_reason or budget.stop_reason or "no verified fix within budget"
        if st.attempts and not st.failure_reason.startswith("llm"):
            st.failure_reason = f"{st.failure_reason} (last verdict: {st.attempts[-1].get('verdict')})"
        return

    # ---- 11 git ----------------------------------------------------------
    with events.stage("git", "Branch + commit") as s:
        st.git_result = git_integration.generate_pr(root, st.final_diff, spec, st.final_diff.summary, verified=(st.verdict == "verified"))
        s.summary = st.git_result.message
        s.data = {k: v for k, v in dataclasses.asdict(st.git_result).items() if k != "message"}
    st.log("git_integration", st.iterations, **{k: v for k, v in dataclasses.asdict(st.git_result).items() if k != "message"})


def _verdict_text(r: RegressionResult) -> str:
    if r.passed and r.verified:
        return f"VERIFIED: target test(s) now pass; fixed {len(r.fixed_tests)} test(s); no regressions"
    if r.passed:
        return "No regressions, but no target test proves the fix (UNVERIFIED)"
    return {
        "regression": f"REJECTED: broke {len(r.new_failures)} previously passing test(s)",
        "tests_missing_or_skipped": "REJECTED: previously passing tests disappeared or were skipped",
        "target_not_fixed": f"REJECTED: target test(s) still failing ({len(r.targets_unfixed)})",
        "no_source_change": "REJECTED: patch only adds new files, no existing source was fixed",
    }.get(r.reason, f"REJECTED: {r.reason}")


def _eval_payload(ev: RegressionResult, tr: TestResult) -> Dict[str, Any]:
    outcomes = tr.test_outcomes
    return {
        "passed": ev.passed, "verified": ev.verified, "reason": ev.reason, "run_status": tr.status, "sandbox": tr.sandbox,
        "total": len(outcomes), "n_passed": sum(1 for o in outcomes.values() if o == "PASSED"),
        "targets": ev.targets, "targets_unfixed": ev.targets_unfixed, "new_failures": ev.new_failures,
        "fixed_tests": ev.fixed_tests, "lost_tests": ev.lost_tests, "still_failing": ev.still_failing_preexisting,
        "outcomes": outcomes, "seconds": round(tr.duration_seconds, 2), "output_tail": tr.output[-1200:] if not ev.passed else "",
    }


def resolve_issue(
    repo_path: str,
    issue_text: str,
    max_iterations: int = 3,
    *,
    mode: str = "in_place",
    targets: Optional[List[str]] = None,
    max_tokens: int = guardrails.DEFAULT_TOKEN_BUDGET,
    run_id: Optional[str] = None,
    channel: Optional[events.RunChannel] = None,
    scenario_id: Optional[str] = None,
    provider: Optional[str] = None,
) -> RunReport:
    run_id = run_id or uuid.uuid4().hex[:12]
    ch = channel or events.RunChannel(run_id)
    if provider:
        ch.meta["provider"] = provider
    source_repo = os.path.abspath(repo_path)
    t0 = time.time()
    st = _State(run_id, source_repo, issue_text, mode, source_repo, scenario_id)
    st.token_budget = max_tokens
    st.max_iterations = max(1, min(max_iterations, guardrails.MAX_ITERATIONS))

    with events.use_channel(ch):
        ch.status = "running"
        events.reset_usage()
        events.emit(
            "run.start", message="Run started", run_id=run_id, repo=os.path.basename(source_repo), issue_text=issue_text,
            mode=mode, scenario_id=scenario_id, max_iterations=st.max_iterations, token_budget=max_tokens,
            provider=current_mode(), providers=configured_providers(), sandbox_mode=sandbox.sandbox_mode(),
        )
        try:
            if mode == "workspace":
                with events.stage("workspace", "Create disposable workspace copy") as s:
                    st.repo_path = scenarios.make_workspace(source_repo, run_id)
                    s.summary = f"Working on a copy of '{os.path.basename(source_repo)}'; the original is never touched"
            _pipeline(st, max_iterations, targets, max_tokens)
        except events.RunCancelled:
            st.status, st.verdict, st.failure_reason = "cancelled", "failed", "cancelled by user"
            events.emit("log", message="Run cancelled.", level="warn")
        except Exception as e:  # a bug in the pipeline must surface in the UI, not vanish
            st.status, st.verdict, st.failure_reason = "failed", "failed", f"internal error: {type(e).__name__}: {e}"
            events.emit("log", message=st.failure_reason, level="error")
        finally:
            for w in st.workdirs:
                sandbox.cleanup_workdir(w)

        elapsed = round(time.time() - t0, 2)
        report = build_report(
            run_id=run_id, repo_path=st.repo_path, issue_text=issue_text,
            status="success" if st.status == "success" else "failed", iterations=st.iterations,
            max_iterations=st.max_iterations, final_diff=st.final_diff, test_result=st.final_test,
            regression_result=st.final_regression, git_result=st.git_result, elapsed_seconds=elapsed,
            token_usage=events.get_usage(), run_log=st.run_log, verdict=st.verdict, failure_reason=st.failure_reason,
            targets=st.targets, attempts=st.attempts, mode=mode, source_repo=source_repo, scenario_id=scenario_id,
            token_budget=max_tokens, sandbox=st.sandbox_kind, provider=current_mode(),
        )
        if st.final_test is not None:
            st.final_test.output = st.final_test.output[-2000:]
        events.emit(
            "run.end", message=report.summary, status=report.status, verdict=report.verdict,
            failure_reason=report.failure_reason, iterations=report.iterations, elapsed=elapsed,
            tokens=events.get_usage(), unified_diff=(st.final_diff.unified_diff if st.final_diff else ""),
            git=dataclasses.asdict(st.git_result) if st.git_result else None, summary=report.summary,
        )
        report.events = list(ch.events)

        os.makedirs(REPORTS_DIR, exist_ok=True)
        report_path = os.path.join(REPORTS_DIR, f"{run_id}.json")
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(dataclasses.asdict(report), f, default=str)
        report.report_path = report_path
        ch.finish("cancelled" if st.status == "cancelled" else report.status)
    return report


if __name__ == "__main__":
    import sys

    repo = sys.argv[1] if len(sys.argv) > 1 else os.path.join(FINAL_VERSION_ROOT, "fixtures", "shop_checkout")
    issue = sys.argv[2] if len(sys.argv) > 2 else "Checking out with an empty cart crashes with a ZeroDivisionError instead of returning a zero total."
    max_iter = int(sys.argv[3]) if len(sys.argv) > 3 else 3

    # events print to the console when run from the CLI
    ch = events.RunChannel("cli")
    import threading

    def _printer():
        seen = 0
        while True:
            new, done = ch.wait_for(seen, 1.0)
            for ev in new:
                if ev["type"] in ("stage.start", "stage.end", "log", "patch.proposed", "tests.result", "run.end"):
                    print(f"[{ev['t']:7.2f}s] {ev['type']:14s} {ev['stage'] or '':9s} {ev['message'][:110]}")
            seen += len(new)
            if done:
                return

    th = threading.Thread(target=_printer, daemon=True)
    th.start()
    rep = resolve_issue(repo, issue, max_iterations=max_iter, mode="workspace", channel=ch)
    th.join(timeout=3)
    print(f"\nstatus: {rep.status} ({rep.verdict})  iterations: {rep.iterations}/{rep.max_iterations}  tokens: {rep.token_usage}")
    print(f"summary: {rep.summary}")
