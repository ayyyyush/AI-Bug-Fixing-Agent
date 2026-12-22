from textkit.truncate import truncate


def test_truncate_short_text_unchanged():
    assert truncate("hi", 10) == "hi"


def test_truncate_result_never_exceeds_limit():
    out = truncate("abcdefghijklmnopqrstuvwxyz", 10)
    assert len(out) <= 10
    assert out.endswith("...")
