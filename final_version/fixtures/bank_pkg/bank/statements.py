"""Monthly statements built from a ledger."""

from bank.ledger import balance_at, entries_between
from bank.money import format_money


def build_statement(entries, start, end):
    opening = sum(e["cents"] for e in entries if e["date"] < start)
    closing = balance_at(entries, end)
    lines = [
        {"date": e["date"], "memo": e["memo"], "amount": format_money(e["cents"])}
        for e in entries_between(entries, start, end)
    ]
    return {"opening": format_money(opening), "closing": format_money(closing), "lines": lines}
