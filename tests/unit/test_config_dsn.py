"""Контракт DSN-свойств Settings: sync_dsn — для SQLAlchemy, libpq_dsn — для libpq/psycopg."""
from mf_core.config import Settings


def _s(dsn: str) -> Settings:
    return Settings.model_construct(db_dsn=dsn)


def test_sync_dsn_keeps_sqlalchemy_driver():
    assert _s("postgresql+asyncpg://u:p@h:1/d").sync_dsn == "postgresql+psycopg://u:p@h:1/d"


def test_libpq_dsn_has_no_driver_suffix():
    for dsn in ("postgresql+asyncpg://u:p@h:1/d", "postgresql+psycopg://u:p@h:1/d"):
        out = _s(dsn).libpq_dsn
        assert out == "postgresql://u:p@h:1/d"
        assert "+psycopg" not in out and "+asyncpg" not in out


def test_libpq_dsn_plain_passthrough():
    assert _s("postgresql://u:p@h:1/d").libpq_dsn == "postgresql://u:p@h:1/d"
