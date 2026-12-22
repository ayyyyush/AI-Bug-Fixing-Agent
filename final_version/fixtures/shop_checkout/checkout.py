"""Checkout flow: ties cart, inventory, and discounts together."""

from cart import cart_total
from discounts import get_discount_rate
from inventory import has_sufficient_stock


def calculate_average_item_price(cart, prices):
    total = cart_total(cart, prices)
    return total / len(cart)  # BUG: ZeroDivisionError when cart is empty


def checkout(cart, prices, inventory):
    for item in cart:
        if not has_sufficient_stock(inventory, item["product_id"], item["quantity"]):
            raise ValueError(f"Insufficient stock for {item['product_id']}")

    total = cart_total(cart, prices)
    rate = get_discount_rate(total)
    return {
        "total": total * (1 - rate),
        "average_item_price": calculate_average_item_price(cart, prices),
        "item_count": len(cart),
    }
