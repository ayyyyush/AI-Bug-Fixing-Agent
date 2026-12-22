"""Tiny shared text helpers (identifier-aware tokenizer used by retrieval + grounding)."""

import re
from typing import List

STOPWORDS = set(
    "the a an and or of to in on at for with from by is are was were be been being it its this that these those "
    "when then than but not no nor so if as into out up down over under again also only just can could should would "
    "will shall may might must do does did done have has had get gets got set sets use used using one two our their "
    "they them there here what which who whom how why where while after before about because instead even still "
    "very more most some any each every both few other such own same too off per via".split()
)
_SUFFIXES = ("ing", "edly", "ed", "es", "s", "ly")


def split_identifier(text: str) -> str:
    """'get_discount_rate' / 'getDiscountRate' -> 'get discount rate'."""
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text or "")
    return text.replace("_", " ").replace(".", " ")


def stem(word: str) -> str:
    for suf in _SUFFIXES:
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            return word[: -len(suf)]
    return word


def tokenize(text: str, keep_stopwords: bool = False) -> List[str]:
    """Identifier-aware, lowercased, lightly stemmed tokens (len >= 3, stopwords dropped)."""
    out: List[str] = []
    for w in re.findall(r"[A-Za-z][A-Za-z0-9]*", split_identifier(text)):
        w = w.lower()
        if len(w) >= 3 and (keep_stopwords or w not in STOPWORDS):
            out.append(stem(w))
    return out
