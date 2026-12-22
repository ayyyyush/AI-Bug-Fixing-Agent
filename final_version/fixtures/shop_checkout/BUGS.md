# BUGS.md — answer key for `sample_repo/`

Five seeded bugs, five distinct failure types, one failing pytest test per bug.
Running `python -m pytest sample_repo/ -v` from `resume_version/` should show
exactly **5 failed, 5 passed**.

This file is for the person running the demo, not for the agent — don't paste
this file's contents into the agent as the bug description; use the shorter
"bug description to feed the agent" line for that.

---

## Bug 1 — ZeroDivisionError

- **File**: `checkout.py`, function `calculate_average_item_price`
- **What's wrong**: `total / len(cart)` divides by the cart length with no
  guard for an empty cart. `checkout()` calls this unconditionally, so
  checking out an empty cart crashes the whole flow, not just this helper.
- **Failing test**: `test_checkout.py::test_checkout_empty_cart_does_not_crash`
- **Bug description to feed the agent**:
  > Checking out with an empty cart crashes with a ZeroDivisionError instead
  > of returning a zero total.
- **Correct fix**: guard the empty case before dividing, e.g.:
  ```python
  def calculate_average_item_price(cart, prices):
      if not cart:
          return 0.0
      total = cart_total(cart, prices)
      return total / len(cart)
  ```

---

## Bug 2 — Off-by-one

- **File**: `discounts.py`, function `get_discount_rate`
- **What's wrong**: `for i in range(len(DISCOUNT_TIERS) - 1)` stops one
  iteration short, so the loop never evaluates the last (highest) tier. A
  spend of 150 should qualify for the top 20% tier but only ever reaches the
  10% tier.
- **Failing test**: `test_discounts.py::test_get_discount_rate_top_tier`
  (`test_get_discount_rate_mid_tier` still passes — the bug only ever hides
  the *last* tier, which is what makes this bug realistic: it looks correct
  under casual testing of mid-range values.)
- **Bug description to feed the agent**:
  > A customer who spends $150 only gets a 10% discount instead of the 20%
  > top-tier discount they should qualify for.
- **Correct fix**: iterate over the full range:
  ```python
  for i in range(len(DISCOUNT_TIERS)):
  ```

---

## Bug 3 — Wrong comparison operator

- **File**: `inventory.py`, function `has_sufficient_stock`
- **What's wrong**: `return stock > quantity` excludes the case where stock
  exactly equals the requested quantity. Buying exactly the last units in
  stock is incorrectly reported as insufficient stock.
- **Failing test**: `test_inventory.py::test_has_sufficient_stock_exact_match`
- **Bug description to feed the agent**:
  > A customer trying to buy exactly the number of units left in stock gets
  > told there isn't enough stock, even though there's exactly enough.
- **Correct fix**: use `>=` instead of `>`:
  ```python
  return stock >= quantity
  ```

---

## Bug 4 — Mutable default argument

- **File**: `cart.py`, function `add_item`
- **What's wrong**: `def add_item(cart, product_id, quantity=1, seen=[])` —
  the default list is created once, at function-definition time, and reused
  across every call that doesn't pass its own `seen`. Product IDs "seen" in
  one customer's cart leak into every other cart built afterward.
- **Failing test**: `test_cart.py::test_add_item_seen_list_not_shared_across_carts`
- **Bug description to feed the agent**:
  > When building a fresh cart, it already shows product IDs left over from
  > a completely different, earlier cart.
- **Correct fix**: default to `None` and create a new list inside the function:
  ```python
  def add_item(cart, product_id, quantity=1, seen=None):
      if seen is None:
          seen = []
      ...
  ```

---

## Bug 5 — KeyError on missing dict key

- **File**: `inventory.py`, function `get_stock_level`
- **What's wrong**: `inventory[product_id]` indexes the dict directly, so
  looking up a product that was never stocked raises `KeyError` instead of
  reporting zero stock.
- **Failing test**: `test_inventory.py::test_get_stock_level_missing_product_returns_zero`
- **Bug description to feed the agent**:
  > Looking up the stock level for a product that isn't in inventory crashes
  > with a KeyError instead of reporting 0 in stock.
- **Correct fix**: use `.get()` with a default:
  ```python
  return inventory.get(product_id, 0)
  ```

---

## Quick reference table

| # | Type | File | Function | Failing test |
|---|------|------|----------|---------------|
| 1 | ZeroDivisionError | `checkout.py` | `calculate_average_item_price` | `test_checkout_empty_cart_does_not_crash` |
| 2 | Off-by-one | `discounts.py` | `get_discount_rate` | `test_get_discount_rate_top_tier` |
| 3 | Wrong comparison operator | `inventory.py` | `has_sufficient_stock` | `test_has_sufficient_stock_exact_match` |
| 4 | Mutable default argument | `cart.py` | `add_item` | `test_add_item_seen_list_not_shared_across_carts` |
| 5 | KeyError | `inventory.py` | `get_stock_level` | `test_get_stock_level_missing_product_returns_zero` |

See `DEMO.md` at the project root for which of these to run live and in what order.

**Caution if you demo bug 3 or bug 5 yourself (outside `demo.py`)**: they
both live in `inventory.py`. `run_tests()` checks the whole suite, so
fixing just one of them while the other's bug is still in the same file
will still leave that file's other test red — the run will report
"failed" even for a correct patch, the same nuance covered in
`library_repo/BUGS.md`. `demo.py` doesn't currently demo either of these
two, so this doesn't come up in the scripted demo, but it will if you
target bug 3 or bug 5 directly by hand — pre-fix the other one in
`inventory.py` first for a clean single-bug run.
