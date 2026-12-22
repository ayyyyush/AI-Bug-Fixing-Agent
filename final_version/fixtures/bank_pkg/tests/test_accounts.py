import pytest

from bank.accounts import Account, InsufficientFunds


def test_deposit_increases_balance():
    acct = Account("ana", 1000)
    assert acct.deposit(250) == 1250


def test_withdraw_within_balance():
    acct = Account("ana", 1000)
    assert acct.withdraw(400) == 600


def test_withdraw_beyond_balance_without_overdraft_fails():
    acct = Account("ana", 1000)
    with pytest.raises(InsufficientFunds):
        acct.withdraw(1001)


def test_withdraw_may_use_agreed_overdraft():
    acct = Account("ben", 1000, overdraft_limit_cents=500)
    assert acct.withdraw(1400) == -400


def test_withdraw_beyond_overdraft_fails():
    acct = Account("ben", 1000, overdraft_limit_cents=500)
    with pytest.raises(InsufficientFunds):
        acct.withdraw(1501)


def test_interest_is_rounded_to_nearest_cent():
    acct = Account("cy", 1999)
    credited = acct.apply_interest(1.5)  # 29.985 cents -> 30
    assert credited == 30
    assert acct.balance_cents == 2029
