"""Reservations of books that are lent out."""

import events

RESERVATIONS = {}


@events.on("reader_added")
def start_empty_list(reader_id):
    RESERVATIONS[reader_id] = []


@events.on("reader_deleted")
def delete_reservations(reader_id):
    RESERVATIONS.pop(reader_id, None)


def reserve_book(reader_id, book_id):
    RESERVATIONS[reader_id].append(book_id)
