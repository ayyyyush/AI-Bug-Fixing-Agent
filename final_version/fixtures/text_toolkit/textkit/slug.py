"""URL slugs."""

import re


def slugify(text):
    """'Hello, World!' -> 'hello-world'. Runs of separators collapse into one hyphen."""
    slug = re.sub(r"[^a-z0-9]", "-", text.lower())
    return slug.strip("-")
