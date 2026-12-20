"""SQLite backup/restore must be WAL-consistent and sizes must come from dbstat."""

import asyncio
import sqlite3

from db_storage_manager.db.base import ConnectionConfig
from db_storage_manager.db.sqlite import SQLiteConnection


def _make_wal_db(path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute("CREATE TABLE small (id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("CREATE TABLE big (id INTEGER PRIMARY KEY, payload TEXT)")
    conn.execute("CREATE INDEX big_payload ON big(payload)")
    conn.execute("INSERT INTO small (v) VALUES ('a')")
    conn.executemany(
        "INSERT INTO big (payload) VALUES (?)", [("x" * 500,) for _ in range(400)]
    )
    conn.commit()
    return conn


def _config(path):
    return ConnectionConfig(id="t", name="t", type="sqlite", database=str(path))


def test_backup_includes_uncheckpointed_wal_pages(tmp_path):
    db = tmp_path / "live.db"
    writer = _make_wal_db(db)
    assert (tmp_path / "live.db-wal").stat().st_size > 0

    async def run():
        c = SQLiteConnection(_config(db))
        await c.connect()
        result = await c.create_backup(str(tmp_path / "out" / "snap.db"))
        await c.disconnect()
        return result

    result = asyncio.run(run())
    writer.close()

    snap = sqlite3.connect(result["path"])
    assert snap.execute("SELECT COUNT(*) FROM big").fetchone()[0] == 400
    assert snap.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    snap.close()


def test_restore_replaces_live_wal_database(tmp_path):
    db = tmp_path / "live.db"
    writer = _make_wal_db(db)

    async def run():
        c = SQLiteConnection(_config(db))
        await c.connect()
        await c.create_backup(str(tmp_path / "snap.db"))
        writer.execute("DELETE FROM big")
        writer.commit()
        await c.restore_backup(str(tmp_path / "snap.db"))
        result = await c.execute_query("SELECT COUNT(*) AS n FROM big")
        await c.disconnect()
        return result

    result = asyncio.run(run())
    assert result["rows"][0]["n"] == 400
    assert writer.execute("SELECT COUNT(*) FROM big").fetchone()[0] == 400
    writer.close()


def test_analyze_storage_uses_page_sizes(tmp_path):
    db = tmp_path / "live.db"
    _make_wal_db(db).close()

    async def run():
        c = SQLiteConnection(_config(db))
        await c.connect()
        result = await c.analyze_storage()
        await c.disconnect()
        return result

    analysis = asyncio.run(run())
    sizes = {t["name"]: t for t in analysis["tables"]}
    assert sizes["big"]["size"] > sizes["small"]["size"]
    assert sizes["big"]["indexSize"] > 0
    assert analysis["largestTable"]["name"] == "big"
    assert {i["name"]: i["size"] for i in analysis["indexes"]}["big_payload"] > 0
