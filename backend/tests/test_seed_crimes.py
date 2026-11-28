import mongomock
import pytest

import seed_crimes
from routing import crimes_from_records
from seed_crimes import UnsafeTarget, check_local_uri, read_crimes, seed


@pytest.mark.parametrize(
    "uri, database",
    [
        ("mongodb://localhost:27017/safestride_e2e", "safestride_e2e"),
        ("mongodb://127.0.0.1/e2e?retryWrites=false", "e2e"),
        ("mongodb://user:pw@localhost:27017/e2e", "e2e"),
        ("mongodb://[::1]:27017/e2e", "e2e"),
        ("mongodb://localhost:27017,127.0.0.1:27018/e2e", "e2e"),
    ],
)
def test_local_addresses_are_allowed(uri, database):
    assert check_local_uri(uri) == database


@pytest.mark.parametrize(
    "uri, reason",
    [
        ("mongodb+srv://u:p@cluster0.abcde.mongodb.net/safesteps", "scheme"),
        ("mongodb://u:p@cluster0-shard-00-00.abcde.mongodb.net:27017/safesteps", "Refusing"),
        ("mongodb://localhost:27017,db.example.com:27017/e2e", "db.example.com"),
        ("mongodb://localhost:27017/", "database name"),
        ("mongodb://localhost:27017", "database name"),
        ("", "scheme"),
    ],
)
def test_atlas_and_other_remote_addresses_are_refused(uri, reason):
    with pytest.raises(UnsafeTarget, match=reason):
        check_local_uri(uri)


def test_the_csv_rows_feed_the_router():
    rows = read_crimes()
    assert len(rows) > 10_000
    assert set(rows[0]) >= {"CRIMETYPE", "DATETIME", "Location"}
    assert all(isinstance(v, str) for v in rows[0].values())

    lons, lats, types, times = crimes_from_records(rows, [])
    # Almost every row has a usable point and timestamp.
    assert len(lons) > 0.95 * len(rows)
    assert sum(t is not None for t in times) > 0.95 * len(times)


def test_seed_replaces_the_collection():
    db = mongomock.MongoClient()["e2e"]
    db.crimes.insert_one({"CRIMETYPE": "stale"})
    rows = [{"CRIMETYPE": "ROBBERY", "Location": "POINT (-122.27 37.80)"}] * 3

    assert seed(db, rows) == 3
    assert db.crimes.count_documents({"CRIMETYPE": "stale"}) == 0


def test_main_refuses_atlas_before_connecting(capsys):
    def no_connection(*_args, **_kwargs):
        raise AssertionError("must not connect to a remote database")

    code = seed_crimes.main(["mongodb+srv://u:p@cluster0.abcde.mongodb.net/safesteps"], client_factory=no_connection)
    assert code == 1
    assert "mongodb://" in capsys.readouterr().err


def test_main_seeds_a_local_database(monkeypatch, capsys):
    client = mongomock.MongoClient()
    monkeypatch.setattr(seed_crimes, "read_crimes", lambda: [{"CRIMETYPE": "BURGLARY"}] * 2)

    code = seed_crimes.main(["mongodb://localhost:27017/e2e"], client_factory=lambda *_a, **_k: client)
    assert code == 0
    assert client["e2e"].crimes.count_documents({}) == 2
    assert "Seeded 2 crimes into e2e" in capsys.readouterr().out
