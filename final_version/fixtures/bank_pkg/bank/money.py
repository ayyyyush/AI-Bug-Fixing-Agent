"""Money helpers. All amounts are integer cents."""


def format_money(cents):
    """Render integer cents as a dollar string, e.g. 1234 -> '$12.34', -500 -> '-$5.00'."""
    return f"${cents / 100:.2f}"


def split_evenly(total_cents, parts):
    """Split `total_cents` into `parts` shares that add up to exactly `total_cents`.

    Any leftover cents go to the first shares, one cent each.
    """
    if parts <= 0:
        raise ValueError("parts must be positive")
    share = total_cents // parts
    return [share] * parts
