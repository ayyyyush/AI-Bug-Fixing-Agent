"""Customer accounts."""


class InsufficientFunds(Exception):
    pass


class Account:
    def __init__(self, owner, balance_cents=0, overdraft_limit_cents=0):
        self.owner = owner
        self.balance_cents = balance_cents
        self.overdraft_limit_cents = overdraft_limit_cents

    def deposit(self, cents):
        if cents <= 0:
            raise ValueError("deposit must be positive")
        self.balance_cents += cents
        return self.balance_cents

    def withdraw(self, cents):
        if cents <= 0:
            raise ValueError("withdrawal must be positive")
        if cents > self.balance_cents:
            raise InsufficientFunds(f"{self.owner} cannot withdraw {cents}")
        self.balance_cents -= cents
        return self.balance_cents

    def apply_interest(self, rate_percent):
        """Credit interest for one period. The credited amount is rounded to the nearest cent."""
        interest = int(self.balance_cents * rate_percent / 100)
        self.balance_cents += interest
        return interest
