from textkit.slug import slugify


def test_slugify_simple():
    assert slugify("Hello World") == "hello-world"


def test_slugify_collapses_separator_runs():
    assert slugify("Hello,  World!!") == "hello-world"
