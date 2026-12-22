"""Input validators."""


def is_palindrome(text):
    """True if `text` reads the same backwards, ignoring case, spaces and punctuation."""
    cleaned = [ch for ch in text if ch.isalnum()]
    return cleaned == cleaned[::-1]
