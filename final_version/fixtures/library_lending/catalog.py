"""Book catalog: what's in the library and how many copies are available."""


def add_book(catalog, isbn, title, copies=1):
    catalog[isbn] = {"title": title, "available": copies}


def is_available(catalog, isbn):
    book = catalog.get(isbn)
    return book is not None and book["available"] > 0


def take_copy(catalog, isbn):
    catalog[isbn]["available"] -= 1


def return_copy(catalog, isbn):
    catalog[isbn]["available"] += 1
