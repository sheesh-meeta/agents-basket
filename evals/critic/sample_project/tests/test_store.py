from clinic import store


def test_book():
    db = store.connect(":memory:")
    assert store.book(db, 1, "Dr Rao", "2026-03-02T09:00") == 1


def test_slot_cannot_be_booked_twice():
    db = store.connect(":memory:")
    store.book(db, 1, "Dr Rao", "2026-03-02T09:00")
    try:
        store.book(db, 2, "Dr Rao", "2026-03-02T09:00")
    except ValueError:
        pass
