"""Borrowing and lending workflow."""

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
    return loan_log[-1]  # BUG: IndexError when loan_log is empty
