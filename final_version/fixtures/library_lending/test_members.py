from members import can_borrow


def test_can_borrow_allows_active_member_with_no_fines():
    assert can_borrow({"active": True, "fines_owed": 0}) is True


def test_can_borrow_denies_active_member_with_unpaid_fines():
    assert can_borrow({"active": True, "fines_owed": 5}) is False
