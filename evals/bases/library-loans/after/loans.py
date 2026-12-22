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


@events.on("reader_deleted")
def delete_loan_history(reader_id):
    LOANS.pop(reader_id, None)


def lend_book(reader_id, book_id, today):
    held_books = [loan for loan in LOANS[reader_id] if not loan["is_returned"]]
    if len(held_books) >= 5:
        raise LoanError("a reader can hold at most 5 books")
    loan = {"book_id": book_id, "due": today + LOAN_PERIOD, "is_returned": False}
    LOANS[reader_id].append(loan)
    return loan


def renew_loan(loan):
    if loan.get("is_renewed"):
        raise LoanError("a loan can be renewed only once")
    loan["due"] += timedelta(days=14)
    loan["is_renewed"] = True


def return_book(loan):
    loan["is_returned"] = True


def export_overdue_loans(today):
    rows = ["reader_id,book_id,due"]
    for reader_id, loans in LOANS.items():
        for loan in loans:
            if loan["due"] < today and not loan["is_returned"]:
                rows.append(f"{reader_id},{loan['book_id']},{loan['due']}")
    return "\n".join(rows)
