"""Tests for the database copies, using stand-ins for the database and blob storage."""

import gzip
import json
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

import dbbackup

NOW = datetime(2026, 12, 27, 4, 0, 0, tzinfo=timezone.utc)
FOLDER = "2026-12-27T040000Z"


class FakeContainer:
    """Blob container holding {name: bytes}, in upload order."""

    def __init__(self, names=(), fail_on=None):
        self.blobs = {name: b"" for name in names}
        self.fail_on = fail_on

    def list_blob_names(self):
        return iter(self.blobs)

    def upload_blob(self, name, data):
        if name == self.fail_on:
            raise OSError("upload failed")
        assert name not in self.blobs
        self.blobs[name] = data.encode() if isinstance(data, str) else data.read()


class FakeDatabase:
    """Connection and cursor in one. `tables` maps each name to its list of CSV rows."""

    def __init__(self, tables, lose_rows=0):
        self.tables = tables
        self.lose_rows = lose_rows      # rows to drop from every export
        self.rowcount = -1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def transaction(self):
        return self

    def cursor(self):
        return self

    def execute(self, query):
        if query is dbbackup._TABLES_SQL:
            self.result = [(name,) for name in self.tables]
        else:
            self.result = [(len(self.tables[self._table_in(query)]),)]
        return self

    def fetchall(self):
        return self.result

    def fetchone(self):
        return self.result[0]

    @contextmanager
    def copy(self, query):
        rows = self.tables[self._table_in(query)]
        rows = rows[:len(rows) - self.lose_rows]
        yield [b"header\n"] + [row.encode() + b"\n" for row in rows]
        self.rowcount = len(rows)

    def _table_in(self, query):
        text = query.as_string(None)
        return next(name for name in self.tables if f'"public"."{name}"' in text)


@pytest.mark.parametrize("newest, due", [
    (None, True),
    (datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc), False),     # 6 days
    (datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc), True),      # exactly 7
    (datetime(2026, 12, 20, 23, 59, tzinfo=timezone.utc), True),    # 7 by date, under 7 by time
    (datetime(2026, 11, 1, 4, 0, tzinfo=timezone.utc), True),
])
def test_copy_is_due(newest, due):
    assert dbbackup.copy_is_due(newest, NOW, 7) is due


def test_copy_is_due_follows_the_interval():
    yesterday = datetime(2026, 12, 26, 4, 0, tzinfo=timezone.utc)
    assert dbbackup.copy_is_due(yesterday, NOW, 1)
    assert not dbbackup.copy_is_due(yesterday, NOW, 2)


def test_newest_complete_copy_ignores_copies_without_a_manifest():
    container = FakeContainer([
        "2026-12-13T040000Z/manifest.json",
        "2026-12-20T040001Z/manifest.json",
        "2026-12-27T040000Z/usage_metrics.csv.gz",      # incomplete
    ])
    assert dbbackup.newest_complete_copy(container) == datetime(
        2026, 12, 20, 4, 0, 1, tzinfo=timezone.utc)


def test_newest_complete_copy_when_there_are_none():
    assert dbbackup.newest_complete_copy(FakeContainer()) is None


def test_take_copy_writes_every_table_then_the_manifest():
    container = FakeContainer()
    folder, counts = dbbackup.take_copy(
        FakeDatabase({"empty": [], "usage_metrics": ["a", "b"]}), container, NOW)

    assert folder == FOLDER
    assert counts == {"empty": 0, "usage_metrics": 2}
    assert list(container.blobs) == [
        f"{FOLDER}/empty.csv.gz", f"{FOLDER}/usage_metrics.csv.gz", f"{FOLDER}/manifest.json"]
    assert gzip.decompress(container.blobs[f"{FOLDER}/usage_metrics.csv.gz"]) == b"header\na\nb\n"
    assert json.loads(container.blobs[f"{FOLDER}/manifest.json"])["tables"] == counts
    assert dbbackup.newest_complete_copy(container) == NOW


def test_take_copy_fails_if_rows_are_missing():
    container = FakeContainer()
    with pytest.raises(RuntimeError, match="exported 1 rows, expected 2"):
        dbbackup.take_copy(FakeDatabase({"t": ["a", "b"]}, lose_rows=1), container, NOW)
    assert dbbackup.newest_complete_copy(container) is None


def test_take_copy_leaves_no_manifest_if_an_upload_fails():
    container = FakeContainer(fail_on=f"{FOLDER}/b.csv.gz")
    with pytest.raises(OSError):
        dbbackup.take_copy(FakeDatabase({"a": ["1"], "b": ["2"]}), container, NOW)
    assert list(container.blobs) == [f"{FOLDER}/a.csv.gz"]


def test_take_copy_fails_if_there_are_no_tables():
    with pytest.raises(RuntimeError, match="no tables"):
        dbbackup.take_copy(FakeDatabase({}), FakeContainer(), NOW)


def test_ensure_recent_copy_takes_one_when_due():
    container = FakeContainer(["2026-12-20T040000Z/manifest.json"])
    result = dbbackup.ensure_recent_copy(lambda: FakeDatabase({"t": ["a"]}), container, NOW, 7)
    assert result == (NOW, True)
    assert f"{FOLDER}/manifest.json" in container.blobs


def test_ensure_recent_copy_does_not_touch_the_database_when_not_due():
    def connect():
        raise AssertionError("should not connect")
    container = FakeContainer(["2026-12-24T040000Z/manifest.json"])
    newest = datetime(2026, 12, 24, 4, 0, tzinfo=timezone.utc)
    assert dbbackup.ensure_recent_copy(connect, container, NOW, 7) == (newest, False)
