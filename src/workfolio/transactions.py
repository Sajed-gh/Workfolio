"""SQLite write transactions that do not commit an enclosing operation."""
from contextlib import contextmanager


@contextmanager
def transaction(conn):
    if conn.in_transaction:
        yield
    else:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            yield
