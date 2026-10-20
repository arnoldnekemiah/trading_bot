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
