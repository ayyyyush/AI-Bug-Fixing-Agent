"""Duration parsing for countdown timers."""

import re

UNIT_SECONDS = {"h": 3600, "m": 60, "s": 1}


def parse_duration(text):
    """Parse strings like '1h30m', '45s' or '2h5m10s' into total seconds."""
    match = re.match(r"(\d+)([hms])", text)
    if not match:
        raise ValueError(f"bad duration: {text!r}")
    return int(match.group(1)) * UNIT_SECONDS[match.group(2)]
