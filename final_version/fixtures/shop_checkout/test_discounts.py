from discounts import get_discount_rate


def test_get_discount_rate_mid_tier():
    assert get_discount_rate(60) == 0.10


def test_get_discount_rate_top_tier():
    assert get_discount_rate(150) == 0.20
