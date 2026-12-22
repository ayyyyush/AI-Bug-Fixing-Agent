"""Inventory stock lookups."""


def get_stock_level(inventory, product_id):
    return inventory[product_id]  # BUG: KeyError when product_id is missing


def has_sufficient_stock(inventory, product_id, quantity):
    stock = inventory.get(product_id, 0)
    return stock > quantity  # BUG: wrong comparison operator, should be >=
