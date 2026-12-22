from catalog import add_book, is_available, take_copy


def test_add_and_check_availability():
    catalog = {}
    add_book(catalog, "978-1", "Dune", copies=2)
    assert is_available(catalog, "978-1") is True


def test_take_copy_reduces_availability():
    catalog = {}
    add_book(catalog, "978-1", "Dune", copies=1)
    take_copy(catalog, "978-1")
    assert is_available(catalog, "978-1") is False
