"""Loans of books to readers."""

from datetime import timedelta

import events

LOAN_PERIOD = timedelta(days=14)
LOANS = {}


class LoanError(Exception):
    """The reader cannot do this with the loan."""


@events.on("reader_added")
def start_loan_history(reader_id):
    LOANS[reader_id] = []


def lend_book(reader_id, book_id, today):
    loan = {"book_id": book_id, "due": today + LOAN_PERIOD, "is_returned": False}
    LOANS[reader_id].append(loan)
    return loan


def return_book(loan):
    loan["is_returned"] = True
