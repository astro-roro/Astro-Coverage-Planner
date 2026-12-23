"""The copy a push takes first is a complete, readable database."""
from __future__ import annotations

import os
import sqlite3
import stat

import pytest

from nina_ts_sync import db
from .make_db import make_db


def _names(path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return [r[0] for r in conn.execute("SELECT name FROM project ORDER BY name")]
    finally:
        conn.close()


def _add(conn, name: str) -> None:
    conn.execute("INSERT INTO project (profileId, name) VALUES ('p', ?)", (name,))


def test_the_backup_has_commits_still_in_the_wal_file(tmp_path):
    """Rejects copying the main file alone, which misses them."""
    path = make_db(28, tmp_path / "schedulerdb.sqlite")
    nina = sqlite3.connect(path, isolation_level=None)
    try:
        assert nina.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal"
        nina.execute("PRAGMA wal_autocheckpoint = 0")
        _add(nina, "Shot tonight")
        with db.write_transaction(path) as (conn, backup):
            _add(conn, "Pushed")
    finally:
        nina.close()
    assert _names(backup) == ["Shot tonight"]
    assert _names(path) == ["Pushed", "Shot tonight"]


def test_nothing_else_can_write_while_the_backup_is_taken(tmp_path, monkeypatch):
    """Rejects taking the copy before the write lock."""
    path = make_db(28, tmp_path / "schedulerdb.sqlite")
    real, refused = db.backup_db, []

    def backup_while_nina_writes(*args, **kwargs):
        nina = sqlite3.connect(path, timeout=0, isolation_level=None)
        try:
            _add(nina, "Half way")
        except sqlite3.OperationalError as exc:
            refused.append(str(exc))
        finally:
            nina.close()
        return real(*args, **kwargs)

    monkeypatch.setattr(db, "backup_db", backup_while_nina_writes)
    with db.write_transaction(path) as (_, backup):
        pass
    assert refused == ["database is locked"]
    assert _names(backup) == []


def test_a_push_that_cannot_get_the_lock_leaves_no_backup(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DEFAULT_BUSY_TIMEOUT_MS", 1)
    path = make_db(28, tmp_path / "schedulerdb.sqlite")
    nina = sqlite3.connect(path, isolation_level=None)
    try:
        nina.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError):
            with db.write_transaction(path):
                pass
    finally:
        nina.close()
    assert list(tmp_path.glob("*acpsync*")) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_the_backup_is_no_more_readable_than_the_database(tmp_path):
    path = make_db(28, tmp_path / "schedulerdb.sqlite")
    path.chmod(0o600)
    with db.write_transaction(path) as (_, backup):
        pass
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
