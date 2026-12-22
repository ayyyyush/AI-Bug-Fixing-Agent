from textkit.validators import is_palindrome


def test_plain_palindrome():
    assert is_palindrome("level") is True


def test_phrase_palindrome_ignores_case_and_punctuation():
    assert is_palindrome("A man, a plan, a canal: Panama") is True


def test_non_palindrome():
    assert is_palindrome("hello") is False
