from loan_stats import average_loan_length


def test_average_loan_length_basic():
    assert average_loan_length([3, 4]) == 3.5
