"""Alembic migrations must actually run.

Regression tests for two real bugs:

* commit ``d95ceda`` left ``alembic/env.py`` as a no-op fragment, so
  ``alembic upgrade head`` exited 0 without creating anything - the bot would
  have started without the ``gift_codes`` table and crashed on redemption;
* a database whose initial schema exists but has no ``alembic_version`` row
  (created while env.py was broken) must not be taken down by replaying the
  initial migration.
"""

from __future__ import annotations

import pathlib
import sqlite3

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _alembic_config(db_file: pathlib.Path, monkeypatch):
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    # env.py reads this first, so the frozen settings object stays untouched.
    cfg.attributes["database_url"] = f"sqlite:///{db_file.as_posix()}"
    return cfg


def _tables(db_file: pathlib.Path) -> set[str]:
    conn = sqlite3.connect(str(db_file))
    try:
        return {
            row[0]
            for row in conn.execute("select name from sqlite_master where type='table'")
        }
    finally:
        conn.close()


def _version(db_file: pathlib.Path) -> str | None:
    conn = sqlite3.connect(str(db_file))
    try:
        row = conn.execute("select version_num from alembic_version").fetchone()
        return row[0] if row else None
    finally:
        conn.close()


@pytest.mark.parametrize("rev", ["5a15445678df", None])
def test_upgrade_head_creates_every_table(tmp_path, monkeypatch, rev) -> None:
    from alembic import command

    db_file = tmp_path / "fresh.db"
    cfg = _alembic_config(db_file, monkeypatch)

    if rev is not None:
        command.upgrade(cfg, rev)  # a database sitting on the initial schema
        assert _version(db_file) == rev

    command.upgrade(cfg, "head")

    tables = _tables(db_file)
    assert {"users", "wallets", "orders", "gift_codes", "alembic_version"} <= tables, tables
    assert _version(db_file) == "b7c31d92af10"


def test_baseline_is_stamped_when_alembic_version_is_missing(
    tmp_path, monkeypatch
) -> None:
    """Schema exists, version row does not -> the guard stamps the baseline."""
    from alembic import command

    db_file = tmp_path / "orphan.db"
    cfg = _alembic_config(db_file, monkeypatch)

    command.upgrade(cfg, "5a15445678df")
    conn = sqlite3.connect(str(db_file))
    conn.execute("delete from alembic_version")
    conn.commit()
    conn.close()
    assert _version(db_file) is None

    # Must not raise "relation users already exists".
    command.upgrade(cfg, "head")

    assert _version(db_file) == "b7c31d92af10"
    assert "gift_codes" in _tables(db_file)


def test_upgrade_is_idempotent(tmp_path, monkeypatch) -> None:
    from alembic import command

    db_file = tmp_path / "twice.db"
    cfg = _alembic_config(db_file, monkeypatch)

    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")  # second run is a no-op

    assert _version(db_file) == "b7c31d92af10"
