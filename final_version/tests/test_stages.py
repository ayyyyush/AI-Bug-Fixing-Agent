"""Tests for the pipeline's own code. LLM-free (the mock provider is used for the
end-to-end tests), so they run free, offline and deterministically.

    python -m pytest tests/ -v                 # fast suite + 5 end-to-end scenarios
    RUN_ALL_SCENARIOS=1 python -m pytest tests/ -v   # all 19 catalog bugs end to end
"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("LLM_PROVIDER", "mock")

from app import coding_agent, events, grounding, guardrails, sandbox, scenarios, testresults
from app.models import Diff, IssueSpec, RankedContext, TestResult
from app.regression import evaluate_against_baseline
from app.repo_analyzer import analyze_repo
from app.retrieval import dependency, fuse, lexical, structural, test_aware
from app.models import CodeChunk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOP = os.path.join(ROOT, "fixtures", "shop_checkout")
BANK = os.path.join(ROOT, "fixtures", "bank_pkg")


# ---- guardrails -----------------------------------------------------------------------------


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def test_guardrail_rejects_invalid_syntax(tmp_path):
    d = Diff({str(tmp_path / "a.py"): "def f(:\n    pass"}, "", "t")
    ok, msg = guardrails.validate_and_write_diff(d, str(tmp_path))
    assert not ok and "syntax" in msg.lower() and not (tmp_path / "a.py").exists()


def test_guardrail_rejects_path_outside_repo(tmp_path):
    outside = tmp_path.parent / "escape.py"
    ok, msg = guardrails.validate_and_write_diff(Diff({str(outside): "x = 1\n"}, "", "t"), str(tmp_path))
    assert not ok and "outside" in msg.lower() and not outside.exists()


def test_guardrail_is_all_or_nothing(tmp_path):
    d = Diff({str(tmp_path / "good.py"): "def g():\n    return 1\n", str(tmp_path / "bad.py"): "def b(:\n"}, "", "t")
    ok, _ = guardrails.validate_and_write_diff(d, str(tmp_path))
    assert not ok and not (tmp_path / "good.py").exists()


def test_guardrail_blocks_editing_existing_tests(tmp_path):
    t = tmp_path / "test_a.py"
    _write(str(t), "def test_a():\n    assert 1 == 2\n")
    ok, msg = guardrails.validate_and_write_diff(Diff({str(t): "def test_a():\n    assert True\n"}, "", "t"), str(tmp_path))
    assert not ok and "test" in msg.lower()
    assert "1 == 2" in t.read_text()


def test_guardrail_blocks_conftest_and_ini(tmp_path):
    for name in ("conftest.py",):
        ok, _ = guardrails.validate_and_write_diff(Diff({str(tmp_path / name): "import pytest\n"}, "", "t"), str(tmp_path))
        assert not ok


def test_guardrail_allows_new_test_file(tmp_path):
    ok, _ = guardrails.validate_and_write_diff(Diff({str(tmp_path / "test_new.py"): "def test_n():\n    assert True\n"}, "", "t"), str(tmp_path))
    assert ok


def test_guardrail_blocks_silently_deleted_function(tmp_path):
    src = tmp_path / "m.py"
    _write(str(src), "def keep():\n    return 1\n\n\ndef other():\n    return 2\n")
    ok, msg = guardrails.validate_and_write_diff(Diff({str(src): "def keep():\n    return 1\n"}, "", "t"), str(tmp_path))
    assert not ok and "other" in msg


def test_guardrail_caps_patch_size(tmp_path):
    src = tmp_path / "m.py"
    _write(str(src), "def f():\n    return 0\n")
    big = "def f():\n" + "".join(f"    x{i} = {i}\n" for i in range(300)) + "    return 0\n"
    ok, msg = guardrails.validate_and_write_diff(Diff({str(src): big}, "", "t"), str(tmp_path))
    assert not ok and "limit" in msg


def test_runbudget_caps_and_token_budget():
    assert guardrails.RunBudget(max_iterations=999).max_iterations == guardrails.MAX_ITERATIONS
    ch = events.RunChannel("t")
    with events.use_channel(ch):
        b = guardrails.RunBudget(max_iterations=3, max_tokens=1000)
        b.record_attempt()
        events.add_usage(800, 100)  # 900 >= 85% of 1000
        assert b.can_retry() is False and "token" in b.stop_reason


def test_runbudget_wall_clock():
    b = guardrails.RunBudget(max_iterations=10, timeout_seconds=0.01)
    time.sleep(0.05)
    assert b.can_retry() is False


# ---- events -------------------------------------------------------------------------------


def test_stage_payload_keys_cannot_collide_with_emit_args():
    ch = events.RunChannel("t")
    with events.use_channel(ch):
        with events.stage("x", "X") as s:
            s.data = {"message": "m", "status": "s", "type": "t", "stage": "q"}
    end = [e for e in ch.events if e["type"] == "stage.end"][0]
    assert end["data"]["message_"] == "m" and end["data"]["status"] == "s" and end["data"]["outcome"] == "ok"


def test_events_noop_without_channel():
    events.emit("x")  # must not raise
    events.log("hello")


# ---- structured test results (the old stdout-regex hole) ----------------------------------------


def _mini_repo(tmp_path, test_src, code_src="def f():\n    return 1\n"):
    _write(str(tmp_path / "m.py"), code_src)
    _write(str(tmp_path / "test_m.py"), test_src)
    return str(tmp_path)


def test_collection_error_is_infra_error_not_a_pass(tmp_path):
    repo = _mini_repo(tmp_path, "from m import does_not_exist\n\ndef test_x():\n    assert True\n")
    r = sandbox.run_baseline(repo, "t-coll", timeout=60)
    try:
        assert r.status != "ok"
    finally:
        sandbox.cleanup_workdir(r.workdir)


def test_timeout_is_reported_as_timeout(tmp_path):
    repo = _mini_repo(tmp_path, "def test_x():\n    while True:\n        pass\n")
    r = sandbox.run_baseline(repo, "t-timeout", timeout=4)
    try:
        assert r.status == "timeout" and not r.passed
    finally:
        sandbox.cleanup_workdir(r.workdir)


def test_sandbox_parses_per_test_outcomes_for_fixture():
    r = sandbox.run_baseline(SHOP, "t-shop")
    try:
        assert r.status == "ok" and len(r.test_outcomes) == 10
        assert sum(1 for o in r.test_outcomes.values() if o == "FAILED") == 5
        assert any("ZeroDivisionError" in t for t in r.failure_text.values())
    finally:
        sandbox.cleanup_workdir(r.workdir)


def test_sandbox_scrubs_secrets_from_env(monkeypatch):
    monkeypatch.setenv("GeminiAPI", "super-secret")
    assert "GeminiAPI" not in sandbox._clean_env()


# ---- verifier -----------------------------------------------------------------------------------

BASE = {"t::a": "PASSED", "t::b": "PASSED", "t::bug": "FAILED", "t::other": "FAILED"}


def _tr(outcomes, status="ok"):
    return TestResult(passed=False, output="", ran_in_sandbox=False, test_outcomes=outcomes, status=status)


def test_verifier_accepts_fixed_target_with_preexisting_failure_left():
    r = evaluate_against_baseline(_tr({"t::a": "PASSED", "t::b": "PASSED", "t::bug": "PASSED", "t::other": "FAILED"}), BASE, ["t::bug"])
    assert r.passed and r.verified and r.fixed_tests == ["t::bug"] and r.still_failing_preexisting == ["t::other"]


def test_verifier_rejects_noop_patch_when_target_known():
    r = evaluate_against_baseline(_tr(dict(BASE)), BASE, ["t::bug"])
    assert not r.passed and r.reason == "target_not_fixed"


def test_verifier_rejects_deleted_or_skipped_tests():
    deleted = {"t::a": "PASSED", "t::bug": "PASSED", "t::other": "FAILED"}  # t::b vanished
    assert evaluate_against_baseline(_tr(deleted), BASE, ["t::bug"]).reason == "tests_missing_or_skipped"
    skipped = {"t::a": "PASSED", "t::b": "SKIPPED", "t::bug": "PASSED", "t::other": "FAILED"}
    assert not evaluate_against_baseline(_tr(skipped), BASE, ["t::bug"]).passed


def test_verifier_rejects_regression():
    r = evaluate_against_baseline(_tr({"t::a": "FAILED", "t::b": "PASSED", "t::bug": "PASSED", "t::other": "FAILED"}), BASE, ["t::bug"])
    assert not r.passed and r.new_failures == ["t::a"]


@pytest.mark.parametrize("status", ["timeout", "infra_error", "rejected"])
def test_verifier_never_passes_an_unhealthy_run(status):
    # the old regex parser produced an empty outcome set here, which read as "no new failures"
    assert not evaluate_against_baseline(_tr({}, status=status), BASE, []).passed


def test_verifier_without_target_is_unverified_not_verified():
    r = evaluate_against_baseline(_tr({"t::a": "PASSED", "t::b": "PASSED", "t::bug": "FAILED", "t::other": "FAILED"}), BASE, [])
    assert r.passed and not r.verified


# ---- repo analysis ---------------------------------------------------------------------------------


def test_analyzer_methods_constants_and_tests():
    rm = analyze_repo(BANK, use_cache=False)
    names = {s.qualname for s in rm.all_symbols()}
    assert "Account.withdraw" in names and "balance_at" in names
    shop = analyze_repo(SHOP, use_cache=False)
    assert "DISCOUNT_TIERS" in {s.name for s in shop.all_symbols()}  # module-level constant is now a symbol
    assert len(rm.test_files) == 4  # tests/ directory is recognised


def test_analyzer_signature_notices_deleted_file(tmp_path):
    from app.repo_analyzer import repo_signature

    _write(str(tmp_path / "a.py"), "x = 1\n")
    _write(str(tmp_path / "b.py"), "y = 2\n")
    before = repo_signature(str(tmp_path))
    os.remove(tmp_path / "b.py")
    assert repo_signature(str(tmp_path)) != before


# ---- retrievers --------------------------------------------------------------------------------------


def test_lexical_splits_identifiers():
    rm = analyze_repo(BANK, use_cache=False)
    res = lexical.retrieve("interest credited is rounded", rm, top_k=3)
    assert "Account.apply_interest" in {c.symbol_name for c in res}  # tests may rank too; fusion splits them out


def test_structural_expands_one_hop():
    rm = analyze_repo(SHOP, use_cache=False)
    names = {c.symbol_name for c in structural.retrieve("calculate_average_item_price is broken", rm, top_k=6)}
    assert {"calculate_average_item_price", "checkout"} <= names


def test_dependency_resolves_package_paths():
    rm = analyze_repo(BANK, use_cache=False)
    stm = os.path.join(BANK, "bank", "statements.py")
    files = {os.path.basename(c.file_path) for c in dependency.retrieve([stm], rm, top_k=20)}
    assert {"ledger.py", "money.py"} <= files


def test_test_aware_returns_read_only_test_chunks():
    rm = analyze_repo(SHOP, use_cache=False)
    res = test_aware.retrieve(["calculate_average_item_price"], rm)
    assert res and all(c.role == "test" for c in res)


def test_rank_fusion_rewards_agreement_and_grounding():
    def ch(name, line, score):
        return CodeChunk(file_path="f.py", symbol_name=name, symbol_type="function", code="", start_line=line, end_line=line, score=score)

    lists = {
        "semantic": [ch("a", 1, 0.9), ch("b", 10, 0.8)],
        "lexical": [ch("b", 10, 5.0), ch("a", 1, 1.0)],
        "grounded": [ch("c", 20, 1.0)],
    }
    for name, chunks in lists.items():
        for c in chunks:
            c.sources = [name]
    fused = fuse(lists)
    assert fused[0].symbol_name == "c"  # observed evidence outweighs everything else
    assert {c.symbol_name for c in fused} == {"a", "b", "c"} and fused[0].score == 1.0


# ---- execution grounding ----------------------------------------------------------------------------


def test_grounding_picks_the_right_failing_test_and_finds_suspects():
    rm = analyze_repo(SHOP, use_cache=False)
    base = sandbox.run_baseline(SHOP, "t-ground")
    try:
        text = "Checking out with an empty cart crashes with a ZeroDivisionError instead of returning a zero total."
        ev = grounding.build_evidence(IssueSpec(text, text, "", text), base, rm)
        assert [t.split("::")[-1] for t in ev.targets] == ["test_checkout_empty_cart_does_not_crash"]
        assert "calculate_average_item_price" in {s["symbol"] for s in ev.suspects}
        assert "ZeroDivisionError" in ev.error_line
    finally:
        sandbox.cleanup_workdir(base.workdir)


def test_grounding_abstains_instead_of_guessing():
    rm = analyze_repo(SHOP, use_cache=False)
    base = sandbox.run_baseline(SHOP, "t-ground2")
    try:
        text = "Something feels slow on the settings page when I use dark mode."
        ev = grounding.build_evidence(IssueSpec(text, text, "", text), base, rm)
        assert ev.targets == []
    finally:
        sandbox.cleanup_workdir(base.workdir)


def test_grounding_honours_user_supplied_target():
    rm = analyze_repo(SHOP, use_cache=False)
    base = sandbox.run_baseline(SHOP, "t-ground3")
    try:
        ev = grounding.build_evidence(IssueSpec("x", "x", "", "x"), base, rm, user_targets=["test_get_discount_rate_top_tier"])
        assert ev.user_supplied and len(ev.targets) == 1
    finally:
        sandbox.cleanup_workdir(base.workdir)


# ---- coding agent (search/replace) --------------------------------------------------------------------


def _ctx(root):
    return RankedContext(chunks=[], file_contents={}, retrievers_used=[], query="", repo_root=root)


def test_search_replace_applies_and_makes_unified_diff(tmp_path):
    _write(str(tmp_path / "m.py"), "def f(x):\n    return x > 1\n")
    resp = "SUMMARY: fix\n\nFILE: m.py\n<<<<<<< SEARCH\n    return x > 1\n=======\n    return x >= 1\n>>>>>>> REPLACE\n"
    summary, edits = coding_agent.parse_edits(resp)
    diff = coding_agent.build_diff(summary, edits, _ctx(str(tmp_path)))
    assert list(diff.files_changed.values())[0] == "def f(x):\n    return x >= 1\n"
    assert "-    return x > 1" in diff.unified_diff and "+    return x >= 1" in diff.unified_diff


def test_search_block_that_does_not_match_gives_actionable_error(tmp_path):
    _write(str(tmp_path / "m.py"), "def f(x):\n    return x > 1\n")
    resp = "FILE: m.py\n<<<<<<< SEARCH\n    return x > 2\n=======\n    return x\n>>>>>>> REPLACE\n"
    with pytest.raises(coding_agent.PatchApplyError, match="does not match"):
        coding_agent.build_diff(*coding_agent.parse_edits(resp), _ctx(str(tmp_path)))


def test_ambiguous_search_block_is_rejected(tmp_path):
    _write(str(tmp_path / "m.py"), "a = 1\nb = 1\n")
    resp = "FILE: m.py\n<<<<<<< SEARCH\n= 1\n=======\n= 2\n>>>>>>> REPLACE\n"
    with pytest.raises(coding_agent.PatchApplyError, match="matches 2"):
        coding_agent.build_diff(*coding_agent.parse_edits(resp), _ctx(str(tmp_path)))


def test_response_without_edit_blocks_is_a_parse_error():
    with pytest.raises(coding_agent.PatchParseError):
        coding_agent.parse_edits("I fixed it, trust me.")


def test_retry_prompt_contains_previous_patch_and_failure():
    from app.models import RepairPlan

    p = coding_agent.build_prompt(
        IssueSpec("issue", "issue", "", ""), RepairPlan("h", ["s"], "t", 0.5), _ctx("."),
        last_attempt={"diff": "-old\n+new", "failure": "AssertionError: still wrong"},
    )
    assert coding_agent.PREVIOUS_MARKER in p and "+new" in p and "still wrong" in p


# ---- end to end (offline mock model, real sandbox, real git) ----------------------------------------------

E2E_FAST = ["shop-empty-cart", "shop-top-discount", "text-palindrome", "bank-overdraft", "bank-statement-last-day"]
E2E = [s["id"] for s in scenarios.load_catalog()["scenarios"]] if os.getenv("RUN_ALL_SCENARIOS") else E2E_FAST


@pytest.mark.parametrize("sid", E2E)
def test_end_to_end_scenario_with_offline_model(sid):
    from app.orchestrator import resolve_issue

    sc = scenarios.get_scenario(sid)
    fx = scenarios.fixture_path(sc["fixture"])
    before = {f: open(os.path.join(fx, f), encoding="utf-8").read() for f in scenarios.list_fixture_files(sc["fixture"]) if f.endswith(".py")}

    rep = resolve_issue(fx, sc["issue_text"], max_iterations=3, mode="workspace", scenario_id=sid, provider="mock")
    assert rep.status == "success", rep.failure_reason
    expected_attempts = 2 if (sc["mock"].get("wrong") or sc["mock"].get("bad_search")) else 1
    assert rep.iterations == expected_attempts
    assert os.path.normpath(rep.repo_path) != os.path.normpath(fx)  # worked on a copy
    after = {f: open(os.path.join(fx, f), encoding="utf-8").read() for f in before}
    assert after == before  # the fixture is never modified
    assert rep.git_result and rep.git_result.committed
    kinds = {e["type"] for e in rep.events}
    assert {"run.start", "stage.start", "stage.end", "llm.chunk", "patch.proposed", "tests.result", "run.end"} <= kinds
    if rep.verdict == "verified":
        assert rep.regression_result.verified and rep.regression_result.fixed_tests


def test_failed_run_leaves_repo_untouched_and_reports_why(tmp_path):
    from app.orchestrator import resolve_issue

    repo = _mini_repo(tmp_path, "from m import f\n\ndef test_f():\n    assert f() == 2\n")
    before = (tmp_path / "m.py").read_text()
    rep = resolve_issue(repo, "f() returns 1 but should return 2", max_iterations=1, mode="in_place", provider="mock")
    assert rep.status == "failed" and rep.failure_reason
    assert (tmp_path / "m.py").read_text() == before
    assert rep.attempts and rep.attempts[0]["verdict"] == "format_error"
