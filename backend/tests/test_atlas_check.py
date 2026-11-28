import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "atlas_check.py"
spec = importlib.util.spec_from_file_location("atlas_check", SCRIPT)
atlas_check = importlib.util.module_from_spec(spec)
sys.modules["atlas_check"] = atlas_check
spec.loader.exec_module(atlas_check)

URI = "mongodb+srv://user:s3cret-pass@cluster0.abcde.mongodb.net/safesteps?retryWrites=true"
READS = {"command", "list_collection_names", "estimated_document_count", "close"}


class Recorder:
    """A fake client that records every method called on any part of it."""

    def __init__(self, calls, counts, fail=None, path="client"):
        self._calls, self._counts, self._fail, self._path = calls, counts, fail, path

    def __getattr__(self, name):
        if name in READS or name.startswith(("insert", "update", "delete", "drop", "replace", "create", "bulk")):
            def method(*args, **kwargs):
                self._calls.append(name)
                if self._fail and name != "close":
                    raise self._fail
                if name == "list_collection_names":
                    return list(self._counts)
                if name == "estimated_document_count":
                    return self._counts[self._path.rsplit(".", 1)[-1]]
                return {"ok": 1}
            return method
        return Recorder(self._calls, self._counts, self._fail, f"{self._path}.{name}")

    def __getitem__(self, name):
        return self.__getattr__(name)


def run(counts, fail=None, environ=None):
    calls = []
    code = atlas_check.main(
        {"MONGO_URI": URI} if environ is None else environ,
        client_factory=lambda *_a, **_k: Recorder(calls, counts, fail),
    )
    return code, calls


def test_reads_every_collection_and_writes_nothing(capsys):
    code, calls = run({"crimes": 10685, "users": 4, "incident_reports": 2})
    out = capsys.readouterr().out
    assert code == 0
    assert set(calls) <= READS
    assert calls[-1] == "close"
    assert "about 10685 documents" in out
    assert "s3cret-pass" not in out


def test_an_empty_crimes_collection_fails(capsys):
    code, _ = run({"crimes": 0, "users": 1})
    out = capsys.readouterr().out
    assert code == 1
    assert "::error::the crimes collection in safesteps" in out
    assert "incident_reports  missing" in out


def test_a_connection_failure_fails_without_printing_the_password(capsys):
    code, calls = run({}, fail=TimeoutError("cluster0.abcde.mongodb.net:27017 timed out"))
    out = capsys.readouterr().out
    assert code == 1
    assert "Could not read from MongoDB Atlas: TimeoutError" in out
    assert "s3cret-pass" not in out
    assert calls[-1] == "close"


def test_skips_when_the_secret_is_missing(capsys):
    code, calls = run({}, environ={"MONGO_URI": " "})
    assert code == 0
    assert calls == []
    assert "skipped" in capsys.readouterr().out


@pytest.mark.parametrize("uri", ["mongodb+srv://u:p@cluster0.x.mongodb.net/", "mongodb+srv://u:p@cluster0.x.mongodb.net"])
def test_a_uri_without_a_database_fails_before_connecting(uri, capsys):
    code, calls = run({}, environ={"MONGO_URI": uri})
    assert code == 1
    assert calls == []
    assert "no database name" in capsys.readouterr().out
