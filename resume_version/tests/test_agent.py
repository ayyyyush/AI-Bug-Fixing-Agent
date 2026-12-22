"""Tests for the agent's own code (guardrails, retriever) — not the sample_repo bugs."""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import retriever
from agent.guardrails import RunBudget, is_path_within_repo, validate_and_write_patch

SAMPLE_REPO = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sample_repo")


def test_guardrail_rejects_invalid_syntax(tmp_path):
    target = tmp_path / "broken.py"
    ok, msg = validate_and_write_patch(str(target), "def foo(:\n    pass", str(tmp_path))
    assert ok is False
    assert "syntax" in msg.lower()
    assert not target.exists()


def test_guardrail_accepts_valid_syntax_within_repo(tmp_path):
    target = tmp_path / "ok.py"
    ok, msg = validate_and_write_patch(str(target), "def foo():\n    return 1\n", str(tmp_path))
    assert ok is True
    assert target.exists()


def test_guardrail_rejects_path_outside_repo(tmp_path):
    outside = tmp_path.parent / "escape_attempt.py"
    ok, msg = validate_and_write_patch(str(outside), "x = 1\n", str(tmp_path))
    assert ok is False
    assert "outside" in msg.lower()
    assert not outside.exists()


def test_is_path_within_repo(tmp_path):
    inside = tmp_path / "inside.py"
    inside.write_text("x = 1", encoding="utf-8")
    outside = tmp_path.parent / "sibling_outside.py"

    assert is_path_within_repo(str(inside), str(tmp_path)) is True
    assert is_path_within_repo(str(outside), str(tmp_path)) is False


def test_retry_cap_is_enforced():
    budget = RunBudget(max_retries=3, timeout_seconds=300)
    for _ in range(3):
        assert budget.can_retry()
        budget.record_attempt()
    assert budget.can_retry() is False


def test_retry_cap_never_exceeds_guardrail_max_even_if_caller_asks_for_more():
    budget = RunBudget(max_retries=999, timeout_seconds=300)
    assert budget.max_retries == 3  # MAX_RETRIES hard cap from guardrails.py


def test_wall_clock_timeout_enforced():
    budget = RunBudget(max_retries=10, timeout_seconds=0.01)
    time.sleep(0.05)
    assert budget.can_retry() is False


def test_retriever_ranks_by_relevance():
    retriever.index_repo(SAMPLE_REPO)
    results = retriever.retrieve_context(
        "division by zero when computing the average item price of an empty cart", top_k=3
    )
    assert len(results) > 0
    top_symbols = [r["symbol_name"] for r in results]
    assert "calculate_average_item_price" in top_symbols
    # The closest match (lowest distance) should be first.
    distances = [r["distance"] for r in results]
    assert distances == sorted(distances)
