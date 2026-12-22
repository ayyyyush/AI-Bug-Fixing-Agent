from bank.ledger import balance_at, entries_between

ENTRIES = [
    {"date": "2024-01-05", "cents": 10000, "memo": "salary"},
    {"date": "2024-01-20", "cents": -2500, "memo": "rent"},
    {"date": "2024-01-31", "cents": -1000, "memo": "groceries"},
]


def test_balance_before_any_entry_is_zero():
    assert balance_at(ENTRIES, "2024-01-01") == 0


def test_balance_includes_entries_on_the_same_day():
    assert balance_at(ENTRIES, "2024-01-31") == 6500


def test_entries_between_is_inclusive():
    memos = [e["memo"] for e in entries_between(ENTRIES, "2024-01-20", "2024-01-31")]
    assert memos == ["rent", "groceries"]
