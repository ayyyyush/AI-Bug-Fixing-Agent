"""Library member borrowing eligibility."""


def can_borrow(member):
    return member["active"] or member["fines_owed"] == 0  # BUG: wrong boolean operator, should be 'and'
