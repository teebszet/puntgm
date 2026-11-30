"""Store manager-name column: in-place migration, roundtrip, and upsert safety.

The scoreboard's manager column (Tim's 2026-11-30 spec) reads
``teams.manager_name``. Deployed snapshots predate the column, so ``Store`` must
add it to an existing database without touching the rows, and a league re-create
must not wipe a stored manager.
"""

from __future__ import annotations

import sqlite3

from fantasy_gm.data.store import Store


def test_old_databases_migrate_in_place(tmp_path):
    db = tmp_path / "old.sqlite"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE teams (league_id TEXT NOT NULL, team_id TEXT NOT NULL, "
        "team_name TEXT NOT NULL, PRIMARY KEY (league_id, team_id))")
    conn.execute("INSERT INTO teams VALUES ('L1', 'T1', 'Alpha')")
    conn.commit()
    conn.close()

    store = Store(str(db))
    cols = {r[1] for r in store.conn.execute("PRAGMA table_info(teams)")}
    assert "manager_name" in cols
    assert store.team_managers("L1") == {"T1": None}


def test_readonly_snapshot_reads_as_unnamed(tmp_path):
    """A deployed snapshot predating the column is READ-ONLY on Vercel: the
    in-place migration cannot write, so manager reads fall back to unnamed
    instead of crashing every tools endpoint (blast-radius guard, 2026-11-30)."""
    db = tmp_path / "snap.sqlite"
    store = Store(str(db))
    store.add_team("L1", "T1", "Alpha")
    store.close()
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE teams DROP COLUMN manager_name")
    conn.commit()
    conn.close()
    db.chmod(0o444)

    ro = Store(str(db))
    assert ro.team_managers("L1") == {}
    ro.close()


def test_set_and_read_managers(fx):
    teams = [r["team_id"] for r in fx.store.conn.execute(
        "SELECT team_id FROM teams WHERE league_id=? LIMIT 2", (fx.league_id,))]
    stored = fx.store.set_team_managers(fx.league_id, {teams[0]: "Ada"})
    assert stored == 1
    assert fx.store.team_managers(fx.league_id)[teams[0]] == "Ada"


def test_set_team_managers_skips_unknown_teams(fx, capsys):
    assert fx.store.set_team_managers(fx.league_id, {"nope": "X"}) == 0
    assert "nope" in capsys.readouterr().out


def test_add_team_preserves_manager(fx):
    teams = [r["team_id"] for r in fx.store.conn.execute(
        "SELECT team_id FROM teams WHERE league_id=? LIMIT 1", (fx.league_id,))]
    tid = teams[0]
    fx.store.set_team_managers(fx.league_id, {tid: "Ada"})
    fx.store.add_team(fx.league_id, tid, "Renamed")
    rows = fx.store.conn.execute(
        "SELECT team_name, manager_name FROM teams WHERE league_id=? AND team_id=?",
        (fx.league_id, tid)).fetchall()
    assert rows[0]["team_name"] == "Renamed"
    assert rows[0]["manager_name"] == "Ada"
