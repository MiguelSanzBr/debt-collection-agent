from pathlib import Path

from alembic.config import Config

# shortcut: assume checkout do código-fonte (alembic/ fica na raiz), como bootstrap.ROOT
ROOT = Path(__file__).resolve().parents[3]


def alembic_config(url: str | None = None) -> Config:
    cfg = Config(ROOT / "alembic.ini")
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.attributes["url"] = url  # None: o env.py lê Settings().database_url
    return cfg
