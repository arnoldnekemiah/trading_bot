"""The Alembic migrations must build the schema the models expect (the tests otherwise use create_all)."""

from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from db.models import Base

ROOT = Path(__file__).resolve().parents[1]


def test_alembic_upgrade_head_on_sqlite(tmp_path):
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "db" / "migrations"))
    url = f"sqlite:///{tmp_path / 'migrated.sqlite'}"
    cfg.attributes["url"] = url
    command.upgrade(cfg, "head")
    insp = sa.inspect(sa.create_engine(url))
    assert set(Base.metadata.tables) <= set(insp.get_table_names())
    for table in Base.metadata.tables.values():  # every model column exists after the migrations
        migrated = {c["name"] for c in insp.get_columns(table.name)}
        assert {c.name for c in table.columns} <= migrated, table.name
    assert "risk_config_version" in {c["name"] for c in insp.get_columns("trades")}


def test_multi_account_migration_assigns_existing_rows_to_the_owner(tmp_path):
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "db" / "migrations"))
    url = f"sqlite:///{tmp_path / 'm.sqlite'}"
    cfg.attributes["url"] = url
    command.upgrade(cfg, "0002")
    eng = sa.create_engine(url)
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO audit_log (time, actor, source, action) "
                          "VALUES ('2026-10-20 10:00:00', 'owner', 'test', 'ping')"))
        c.execute(sa.text("INSERT INTO mode_changes (time, from_mode, to_mode, actor, source) "
                          "VALUES ('2026-10-20 10:00:00', 'off', 'watch', 'owner', 'test')"))
    command.upgrade(cfg, "head")
    with eng.connect() as c:
        assert c.execute(sa.text("SELECT id, label, status FROM accounts")).all() == [(1, "owner", "active")]
        assert c.execute(sa.text("SELECT account_id FROM audit_log")).scalar_one() == 1
        assert c.execute(sa.text("SELECT account_id FROM mode_changes")).scalar_one() == 1
    command.downgrade(cfg, "0002")
    assert "accounts" not in sa.inspect(sa.create_engine(url)).get_table_names()
