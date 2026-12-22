from bank.money import format_money, split_evenly


def test_format_money_positive():
    assert format_money(1234) == "$12.34"


def test_format_money_negative_shows_sign_before_dollar():
    assert format_money(-500) == "-$5.00"


def test_split_evenly_exact():
    assert split_evenly(90, 3) == [30, 30, 30]


def test_split_evenly_keeps_every_cent():
    shares = split_evenly(100, 3)
    assert sum(shares) == 100
    assert max(shares) - min(shares) <= 1
