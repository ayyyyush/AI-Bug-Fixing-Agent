from bank.statements import build_statement

ENTRIES = [
    {"date": "2024-01-05", "cents": 10000, "memo": "salary"},
    {"date": "2024-01-20", "cents": -2500, "memo": "rent"},
    {"date": "2024-01-31", "cents": -1000, "memo": "groceries"},
]


def test_statement_opening_balance():
    assert build_statement(ENTRIES, "2024-01-20", "2024-01-31")["opening"] == "$100.00"


def test_statement_closing_balance_counts_last_day():
    assert build_statement(ENTRIES, "2024-01-01", "2024-01-31")["closing"] == "$65.00"
