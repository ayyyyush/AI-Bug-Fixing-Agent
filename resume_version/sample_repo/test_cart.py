from cart import add_item, cart_total


def test_cart_total_basic():
    cart = [{"product_id": "sku-1", "quantity": 2}, {"product_id": "sku-2", "quantity": 1}]
    prices = {"sku-1": 10.0, "sku-2": 5.0}
    assert cart_total(cart, prices) == 25.0


def test_add_item_seen_list_not_shared_across_carts():
    cart1 = []
    add_item(cart1, "sku-1")

    cart2 = []
    seen2 = add_item(cart2, "sku-2")

    assert seen2 == ["sku-2"]
