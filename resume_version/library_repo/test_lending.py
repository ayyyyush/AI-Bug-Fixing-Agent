from lending import most_recent_loan


def test_most_recent_loan_no_history_returns_none():
    assert most_recent_loan([]) is None


def test_most_recent_loan_returns_last():
    assert most_recent_loan(["978-1", "978-2"]) == "978-2"
