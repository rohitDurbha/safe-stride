"""Load backend/crime_rate.csv into a throwaway MongoDB for tests.

    python seed_crimes.py mongodb://localhost:27017/safestride_e2e

The end to end tests in CI run against a MongoDB service container that
starts empty, so this fills its ``crimes`` collection with the same columns
the Atlas collection holds. It replaces whatever is already there, which is
why it refuses every host except the local machine and never writes to
MongoDB Atlas, even when the Atlas connection string is passed by mistake.
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path
from urllib.parse import urlsplit

CSV_PATH = Path(__file__).resolve().parent / "crime_rate.csv"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class UnsafeTarget(ValueError):
    """Raised when the connection string points anywhere but this machine."""


def check_local_uri(uri: str) -> str:
    """Return the database name in ``uri`` when every host is local.

    ``mongodb+srv`` addresses are always remote (Atlas uses them), so they
    are refused outright, as is any string without a database name, because
    seeding the default ``test`` database by accident helps nobody.
    """
    parts = urlsplit(uri)
    if parts.scheme != "mongodb":
        raise UnsafeTarget(f"Only plain mongodb:// addresses on this machine can be seeded, got {parts.scheme or 'no'} scheme")
    hosts = parts.netloc.rsplit("@", 1)[-1]
    for host in hosts.split(","):
        name = host.strip()
        if name.startswith("["):
            name = name[1:].split("]", 1)[0]
        else:
            name = name.rsplit(":", 1)[0] if name.count(":") == 1 else name
        if name.lower() not in LOCAL_HOSTS:
            raise UnsafeTarget(f"Refusing to seed {name or 'an empty host'}, only {', '.join(sorted(LOCAL_HOSTS))} are allowed")
    database = parts.path.lstrip("/").split("/", 1)[0]
    if not database:
        raise UnsafeTarget("The connection string needs a database name, for example mongodb://localhost:27017/safestride_e2e")
    return database


def read_crimes(path: Path = CSV_PATH) -> list[dict]:
    """Read the CSV as the Atlas collection stores it, every value a string."""
    with open(path, newline="", encoding="utf-8") as fh:
        return [dict(row) for row in csv.DictReader(fh)]


def seed(db, rows: list[dict]) -> int:
    """Replace the crimes collection with ``rows`` and return how many went in."""
    db.crimes.drop()
    if rows:
        db.crimes.insert_many([dict(row) for row in rows])
    return db.crimes.count_documents({})


def main(argv=None, client_factory=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("Usage: python seed_crimes.py mongodb://localhost:27017/<database>", file=sys.stderr)
        return 2
    uri = argv[0]
    try:
        database = check_local_uri(uri)
    except UnsafeTarget as exc:
        print(exc, file=sys.stderr)
        return 1
    if client_factory is None:
        from pymongo import MongoClient as client_factory
    client = client_factory(uri, serverSelectionTimeoutMS=10_000)
    try:
        count = seed(client[database], read_crimes())
    finally:
        client.close()
    print(f"Seeded {count} crimes into {database}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
