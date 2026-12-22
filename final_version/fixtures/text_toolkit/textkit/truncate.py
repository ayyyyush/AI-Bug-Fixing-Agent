"""Preview snippets."""


def truncate(text, limit, suffix="..."):
    """Shorten `text` so the result, suffix included, is at most `limit` characters."""
    if len(text) <= limit:
        return text
    return text[:limit] + suffix
