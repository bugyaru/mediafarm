from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from mf_core.config import get_settings

_engines: dict[str, AsyncEngine] = {}
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def get_engine(dsn: str | None = None) -> AsyncEngine:
    """Движок по DSN (по умолчанию — из глобальных Settings).

    Кэш по dsn обязателен: воркеры/ватчеры могут конструироваться с
    локальным Settings (тесты, sidecar-режимы) — молчаливый возврат к
    глобальному MF_DB_DSN подключал их к чужой БД.
    """
    s = get_settings()
    key = dsn or s.db_dsn
    eng = _engines.get(key)
    if eng is None:
        eng = _engines[key] = create_async_engine(
            key,
            pool_size=s.db_pool_size,
            max_overflow=s.db_max_overflow,
            pool_timeout=s.db_pool_timeout_s,
            pool_pre_ping=True,
            pool_recycle=1800,
            echo=s.db_echo,
            connect_args={
                "server_settings": {
                    "application_name": f"mediafarm-{s.role}",
                    "statement_timeout": str(s.db_statement_timeout_ms),
                }
            },
        )
    return eng


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    global _sessionmaker
    if _sessionmaker is None:
        _sessionmaker = async_sessionmaker(get_engine(), expire_on_commit=False, autoflush=False)
    return _sessionmaker


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    async with get_sessionmaker()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def ping() -> bool:
    async with get_engine().connect() as conn:
        return bool(await conn.scalar(text("SELECT 1")))


async def dispose() -> None:
    global _sessionmaker
    for eng in _engines.values():
        await eng.dispose()
    _engines.clear()
    _sessionmaker = None