from textkit.durations import parse_duration


def test_parse_single_unit():
    assert parse_duration("45s") == 45


def test_parse_combined_units():
    assert parse_duration("1h30m") == 5400
