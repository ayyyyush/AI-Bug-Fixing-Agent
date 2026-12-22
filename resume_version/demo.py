"""Narratable, single-command demo: resolves bugs from two structurally
different sample repos end-to-end, printing a human-readable trace of each
stage, to show the pipeline isn't hardcoded to one codebase's shape.

Run with:
    python demo.py

Operates on disposable copies of sample_repo/ and library_repo/ under
demo_workspace_<name>/, so the checked-in fixtures (and their answer keys
in <repo>/BUGS.md) never change no matter how many times you rehearse.
Re-run this as many times as you like.

IMPORTANT — why each demo bug isolates the OTHER seeded bugs before running:
agent/tools.py::run_tests() (unchanged, by design) runs the target repo's
*entire* pytest suite, not just the test for the bug being fixed — that's
the correct general-purpose behavior for a real "did my patch cause a
regression" check. Both sample repos seed multiple independent bugs across
several files, so if all of a repo's bugs were left in place while demoing
just one of them, a perfectly correct patch would still make the *overall*
suite fail (because the other unrelated tests are still red), and the
ReAct loop would report "failed" even though it did its job. To keep each
demo bug self-contained, this script resets every module file in that
repo's workspace to its known-correct form EXCEPT the one file holding the
bug being demoed, so the only failing test(s) the agent ever sees are the
ones for that bug.
"""

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent.loop import resolve_issue

ROOT = os.path.dirname(os.path.abspath(__file__))


# ---------------------------------------------------------------------------
# Repo 1: sample_repo/ — e-commerce checkout. See sample_repo/BUGS.md.
# ---------------------------------------------------------------------------

SAMPLE_REPO_FIXED_SOURCES = {
    "cart.py": '''"""Shopping cart utilities."""


def add_item(cart, product_id, quantity=1, seen=None):
    if seen is None:
        seen = []
    if product_id not in seen:
        seen.append(product_id)
    cart.append({"product_id": product_id, "quantity": quantity})
    return seen


def cart_total(cart, prices):
    return sum(prices[item["product_id"]] * item["quantity"] for item in cart)
''',
    "checkout.py": '''"""Checkout flow: ties cart, inventory, and discounts together."""

from cart import cart_total
from discounts import get_discount_rate
from inventory import has_sufficient_stock


def calculate_average_item_price(cart, prices):
    if not cart:
        return 0.0
    total = cart_total(cart, prices)
    return total / len(cart)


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
''',
    "discounts.py": '''"""Spend-based discount tiers."""

DISCOUNT_TIERS = [(10, 0.05), (50, 0.10), (100, 0.20)]  # (min_spend, discount_rate)


def get_discount_rate(total_spend):
    rate = 0.0
    for i in range(len(DISCOUNT_TIERS)):
        min_spend, tier_rate = DISCOUNT_TIERS[i]
        if total_spend >= min_spend:
            rate = tier_rate
    return rate
''',
    "inventory.py": '''"""Inventory stock lookups."""


def get_stock_level(inventory, product_id):
    return inventory.get(product_id, 0)


def has_sufficient_stock(inventory, product_id, quantity):
    stock = inventory.get(product_id, 0)
    return stock >= quantity
''',
}

SAMPLE_REPO_BUGS = [
    {
        "label": "Bug 1 (ZeroDivisionError) - usually fixed on the first attempt",
        "bug_description": (
            "Checking out with an empty cart crashes with a ZeroDivisionError "
            "instead of returning a zero total."
        ),
        "buggy_file": "checkout.py",
    },
    {
        "label": "Bug 4 (mutable default argument) - a classic Python gotcha",
        "bug_description": (
            "When building a fresh cart, it already shows product IDs left "
            "over from a completely different, earlier cart."
        ),
        "buggy_file": "cart.py",
    },
]


# ---------------------------------------------------------------------------
# Repo 2: library_repo/ — book lending system. See library_repo/BUGS.md.
# Structurally different domain, different file layout, different bug types
# (a logic/boolean-operator bug and an IndexError, vs. repo 1's
# ZeroDivisionError/off-by-one/comparison-operator/mutable-default/KeyError)
# — this is what actually demonstrates the pipeline generalizes across repos,
# rather than being tuned to one fixture's shape.
# ---------------------------------------------------------------------------

LIBRARY_REPO_FIXED_SOURCES = {
    "catalog.py": '''"""Book catalog: what's in the library and how many copies are available."""


def add_book(catalog, isbn, title, copies=1):
    catalog[isbn] = {"title": title, "available": copies}


def is_available(catalog, isbn):
    book = catalog.get(isbn)
    return book is not None and book["available"] > 0


def take_copy(catalog, isbn):
    catalog[isbn]["available"] -= 1


def return_copy(catalog, isbn):
    catalog[isbn]["available"] += 1
''',
    "members.py": '''"""Library member borrowing eligibility."""


def can_borrow(member):
    return member["active"] and member["fines_owed"] == 0
''',
    "lending.py": '''"""Borrowing and lending workflow."""

from members import can_borrow


def borrow_book(catalog, member, isbn, loan_log):
    if not can_borrow(member):
        raise ValueError("Member is not eligible to borrow")
    book = catalog[isbn]
    if book["available"] <= 0:
        raise ValueError("No copies available")
    book["available"] -= 1
    loan_log.append(isbn)


def most_recent_loan(loan_log):
    if not loan_log:
        return None
    return loan_log[-1]
''',
    "loan_stats.py": '''"""Loan statistics."""


def average_loan_length(loan_days):
    total = sum(loan_days)
    return total / len(loan_days)
''',
}

LIBRARY_REPO_BUGS = [
    {
        "label": "Bug L1 (wrong boolean operator) - logic bug, different flavor from repo 1",
        "bug_description": (
            "An active member who still owes fines is allowed to borrow "
            "another book, even though members with unpaid fines shouldn't "
            "be able to."
        ),
        "buggy_file": "members.py",
    },
    {
        "label": "Bug L2 (IndexError) - a different exception type than anything in sample_repo",
        "bug_description": (
            "Looking up a member's most recent loan crashes with an "
            "IndexError when that member has never borrowed anything, "
            "instead of returning nothing."
        ),
        "buggy_file": "lending.py",
    },
]


REPO_DEMOS = [
    {
        "name": "sample_repo (e-commerce checkout)",
        "sample_dir": os.path.join(ROOT, "sample_repo"),
        "workspace_dir": os.path.join(ROOT, "demo_workspace_sample_repo"),
        "fixed_sources": SAMPLE_REPO_FIXED_SOURCES,
        "bugs": SAMPLE_REPO_BUGS,
    },
    {
        "name": "library_repo (book lending)",
        "sample_dir": os.path.join(ROOT, "library_repo"),
        "workspace_dir": os.path.join(ROOT, "demo_workspace_library_repo"),
        "fixed_sources": LIBRARY_REPO_FIXED_SOURCES,
        "bugs": LIBRARY_REPO_BUGS,
    },
]


def _fresh_workspace(sample_dir, workspace_dir):
    if os.path.exists(workspace_dir):
        shutil.rmtree(workspace_dir)
    shutil.copytree(sample_dir, workspace_dir)


def _isolate_bug(sample_dir, workspace_dir, fixed_sources, buggy_file):
    """Reset every module file in this repo's workspace to its known-correct
    form, except `buggy_file`, which is restored from the original seeded
    source. See the module docstring for why this matters."""
    for filename, fixed_code in fixed_sources.items():
        dest = os.path.join(workspace_dir, filename)
        if filename == buggy_file:
            shutil.copy(os.path.join(sample_dir, filename), dest)
        else:
            with open(dest, "w", encoding="utf-8") as f:
                f.write(fixed_code)


def _print_header(text):
    print("\n" + "=" * 72)
    print(text)
    print("=" * 72)


def _narrate_history(history):
    for event in history:
        step = event.get("step")
        if step == "thought":
            print(f"  [THOUGHT]     {event['detail']}")
        elif step == "action":
            tool = event.get("tool")
            inp = event.get("input", {})
            if tool == "retrieve_context":
                print(f"  [ACTION]      retrieve_context(query={inp.get('query')!r}, top_k={inp.get('top_k')})")
            elif tool == "read_file":
                names = ", ".join(os.path.basename(p) for p in inp.get("paths", []))
                print(f"  [ACTION]      read_file(...) -> {names}")
            elif tool == "write_patch":
                print(f"  [ACTION]      write_patch({os.path.basename(inp.get('path', ''))})")
                print(f"                plan: {inp.get('plan')}")
            elif tool == "run_tests":
                print("  [ACTION]      run_tests(...)")
            else:
                print(f"  [ACTION]      {tool}({inp})")
        elif step == "observation":
            detail = event.get("detail", "")
            chunks = event.get("chunks")
            if chunks:
                print(f"  [OBSERVATION] {detail}  hits: {chunks}")
            else:
                print(f"  [OBSERVATION] {detail}")
        elif "attempt" in event and "status" in event:
            extra = ""
            if event.get("provider"):
                extra = f" (provider={event['provider']}, model={event['model']})"
            print(f"  ---- attempt {event['attempt']} result: {event['status']}{extra} ----")


def run_demo_bug(repo, bug):
    _print_header(bug["label"])
    print(f'Bug description fed to the agent:\n  "{bug["bug_description"]}"\n')

    _isolate_bug(repo["sample_dir"], repo["workspace_dir"], repo["fixed_sources"], bug["buggy_file"])
    result = resolve_issue(repo["workspace_dir"], bug["bug_description"], max_retries=2)

    _narrate_history(result["history"])

    print()
    if result["status"] == "success":
        patched_file = os.path.basename(result["final_patch"]["file"])
        print(f"RESULT: SUCCESS after {result['attempts']} attempt(s). Patched file: {patched_file}")
    else:
        print(f"RESULT: FAILED after {result['attempts']} attempt(s).")
    print(f"Full report saved to: {result['report_path']}")
    return result


def run_repo_demo(repo):
    _print_header(f"REPO: {repo['name']}")
    print(f"Setting up a disposable copy at:\n  {repo['workspace_dir']}")
    _fresh_workspace(repo["sample_dir"], repo["workspace_dir"])

    for bug in repo["bugs"]:
        run_demo_bug(repo, bug)


def main():
    print("Adaptive Repo-Aware AI Agent -- live demo")
    print(f"Running against {len(REPO_DEMOS)} structurally different repos "
          f"to show the pipeline isn't tuned to one codebase's shape.")

    for repo in REPO_DEMOS:
        run_repo_demo(repo)

    print("\nDemo complete. Neither sample_repo/ nor library_repo/ was ever")
    print("modified -- inspect the patched files under demo_workspace_*/,")
    print("or the JSON reports under reports/.")


if __name__ == "__main__":
    main()
