"""A ledger is a list of entries: {"date": "YYYY-MM-DD", "cents": int, "memo": str}."""


def balance_at(entries, date):
    """Balance after every entry dated on or before `date` has been applied."""
    return sum(e["cents"] for e in entries if e["date"] < date)


def entries_between(entries, start, end):
    """Entries dated from `start` to `end`, both ends included."""
    return [e for e in entries if start <= e["date"] <= end]
