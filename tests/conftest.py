from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("MF_", "MF_SECRET_")) and k != "MF_UPDATE_GOLDEN":
            monkeypatch.delenv(k, raising=False)
    from mf_core.config import reset_settings_cache
    from mf_core.secrets import clear_cache
    reset_settings_cache()
    clear_cache()
    yield
    reset_settings_cache()
    clear_cache()


def _docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


@pytest.fixture(scope="session")
def pg_dsn() -> str:
    if not _docker_available():
        pytest.skip("Docker недоступен — интеграционные тесты пропущены")
    tc = pytest.importorskip("testcontainers.postgres")
    with tc.PostgresContainer("postgres:16-alpine") as pg:
        yield pg.get_connection_url(driver="asyncpg")


def _swap_db(dsn: str, name: str) -> str:
    base, _, _tail = dsn.rpartition("/")
    return f"{base}/{name}"


@pytest.fixture(scope="session")
def _migrated_template(pg_dsn: str) -> str:
    """Одна база-шаблон с накатанной alembic-схемой; дальше только клонируется."""
    tmpl = "mf_tmpl"
    dsn = _swap_db(pg_dsn, tmpl)

    async def _create() -> None:
        eng = create_async_engine(_swap_db(pg_dsn, "test"), isolation_level="AUTOCOMMIT")
        try:
            async with eng.connect() as conn:
                if not await conn.scalar(text(
                        "SELECT 1 FROM pg_database WHERE datname = 'mf_tmpl'")):
                    await conn.execute(text(f'CREATE DATABASE "{tmpl}"'))
        finally:
            await eng.dispose()

    import anyio
    anyio.run(_create)
    env = {**os.environ, "MF_DB_DSN": dsn, "MF_LOG_LEVEL": "WARNING"}
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=REPO_ROOT, env=env, check=True, capture_output=True,
    )
    return dsn


@pytest.fixture
def migrated_db(_migrated_template: str) -> str:
    """Изолированная копия схемы на каждый тест.

    Общая база на сессию означала взаимные кражи задач: живой Worker из одного
    модуля claim-ил queued-строки другого (проявлялось как flaky-таймауты и
    «нет дублей» с чужими job-ами). CREATE DATABASE TEMPLATE — доли секунды,
    дешевле повторного alembic upgrade.
    """
    name = f"mft_{uuid.uuid4().hex[:12]}"
    dsn = _swap_db(_migrated_template, name)
    import anyio

    async def _admin(fn) -> None:
        eng = create_async_engine(_swap_db(_migrated_template, "test"),
                                  isolation_level="AUTOCOMMIT")
        try:
            async with eng.connect() as conn:
                await fn(conn)
        finally:
            await eng.dispose()

    async def _create(eng) -> None:
        await eng.execute(text(f'CREATE DATABASE "{name}" TEMPLATE mf_tmpl'))

    async def _drop(eng) -> None:
        await eng.execute(text(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = :n AND pid <> pg_backend_pid()"), {"n": name})
        await eng.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))

    anyio.run(_admin, _create)
    try:
        yield dsn
    finally:
        anyio.run(_admin, _drop)
