from checkout import calculate_average_item_price, checkout


def test_calculate_average_item_price_basic():
    cart = [{"product_id": "sku-1", "quantity": 2}]
    prices = {"sku-1": 10.0}
    assert calculate_average_item_price(cart, prices) == 20.0


def test_checkout_empty_cart_does_not_crash():
    result = checkout([], {}, {})
    assert result == {"total": 0.0, "average_item_price": 0.0, "item_count": 0}
