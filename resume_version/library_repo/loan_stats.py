"""Loan statistics."""


def average_loan_length(loan_days):
    total = sum(loan_days)
    return total // len(loan_days)  # BUG: integer division truncates the average
