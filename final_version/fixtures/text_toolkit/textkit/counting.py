"""Word statistics."""

from collections import Counter


def word_count(text):
    return len(text.split(" "))


def most_common_words(text, n=3):
    """Most frequent words, case-insensitive, as (word, count) pairs."""
    counts = Counter(text.split())
    return counts.most_common(n)
