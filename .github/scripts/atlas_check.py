"""Check that the MONGO_URI secret reaches MongoDB Atlas, without writing.

    MONGO_URI=... python .github/scripts/atlas_check.py

CI runs this with the repository secret. It pings the server, lists the
collections and reads an estimated count of each one the backend uses, so
an expired password, a removed network rule or an emptied crimes collection
shows up in CI before the next deploy. Those are the only calls it makes,
nothing is inserted, updated or deleted, and the connection string is never
printed. When the secret is not available, as on pull requests from forks,
the check is skipped.
"""
from __future__ import annotations

import os
import sys
from urllib.parse import urlsplit

COLLECTIONS = ("crimes", "users", "incident_reports")


def database_name(uri: str) -> str:
    name = urlsplit(uri).path.lstrip("/").split("/", 1)[0]
    if not name:
        raise ValueError("MONGO_URI has no database name, the backend needs one, for example .../safesteps?retryWrites=true")
    return name


def inspect(client, name: str) -> dict:
    """Return the read only facts the check reports on."""
    client.admin.command("ping")
    db = client[name]
    present = set(db.list_collection_names())
    counts = {c: db[c].estimated_document_count() for c in COLLECTIONS if c in present}
    return {"database": name, "collections": present, "counts": counts}


def problems(facts: dict) -> list[str]:
    found = []
    if facts["counts"].get("crimes", 0) == 0:
        found.append(f"the crimes collection in {facts['database']} is missing or empty, so routes would ignore crime data")
    return found


def main(environ=None, client_factory=None) -> int:
    environ = os.environ if environ is None else environ
    uri = environ.get("MONGO_URI", "").strip()
    if not uri:
        print("MONGO_URI is not available to this run, so the Atlas check is skipped.")
        return 0
    try:
        name = database_name(uri)
    except ValueError as exc:
        print(f"::error::{exc}")
        return 1
    if client_factory is None:
        from pymongo import MongoClient as client_factory
    client = client_factory(uri, serverSelectionTimeoutMS=15_000, appname="safestride-ci-readonly")
    try:
        facts = inspect(client, name)
    except Exception as exc:  # pymongo raises several error types for the same outage
        # The message can echo the host, never the password, so it is safe to print.
        print(f"::error::Could not read from MongoDB Atlas: {type(exc).__name__}: {exc}")
        return 1
    finally:
        client.close()

    for collection in COLLECTIONS:
        count = facts["counts"].get(collection)
        print(f"{collection:<17} {'missing' if count is None else f'about {count} documents'}")
    found = problems(facts)
    for problem in found:
        print(f"::error::{problem}")
    if not found:
        print(f"Connected to {facts['database']} and read every collection the backend uses.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
