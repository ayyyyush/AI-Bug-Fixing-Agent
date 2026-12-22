"""Shopping cart utilities."""


def add_item(cart, product_id, quantity=1, seen=[]):  # BUG: mutable default argument
    if product_id not in seen:
        seen.append(product_id)
    cart.append({"product_id": product_id, "quantity": quantity})
    return seen


def cart_total(cart, prices):
    return sum(prices[item["product_id"]] * item["quantity"] for item in cart)
