"""Short-lived SQLite transactions that release their file descriptors on exit."""
from contextlib import closing, contextmanager
import sqlite3


@contextmanager
def connection(*args, **kwargs):
    with closing(sqlite3.connect(*args, **kwargs)) as db, db:
        yield db
