from inventory import get_stock_level, has_sufficient_stock


def test_get_stock_level_known_product():
    assert get_stock_level({"sku-1": 5}, "sku-1") == 5


def test_get_stock_level_missing_product_returns_zero():
    assert get_stock_level({"sku-1": 5}, "sku-unknown") == 0


def test_has_sufficient_stock_exact_match():
    assert has_sufficient_stock({"sku-1": 5}, "sku-1", 5) is True


def test_has_sufficient_stock_insufficient():
    assert has_sufficient_stock({"sku-1": 5}, "sku-1", 6) is False
