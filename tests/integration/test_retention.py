"""Retention job_log: purge удаляет только строки старше TTL (иначе 20k строк висят вечно)."""
from __future__ import annotations

import datetime as dt

import pytest
from mf_core import joblog
from mf_core import queue as q
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytestmark = pytest.mark.integration


async def _line(s, jid: str, line: str) -> dt.datetime | None:
    return await s.scalar(text(
        "SELECT ts FROM job_log WHERE job_id = CAST(:j AS uuid) AND line = :l"),
        {"j": jid, "l": line})


async def test_purge_removes_only_old_lines(migrated_db):
    sm = async_sessionmaker(create_async_engine(migrated_db), expire_on_commit=False)
    async with sm() as s, s.begin():
        jid, _dup = await q.enqueue(s, params={"n": 1})
        jid = str(jid)
        await s.execute(text("""
            INSERT INTO job_log (job_id, step_idx, attempt, ts, tool, stream, level, line)
            VALUES (CAST(:j AS uuid), 0, 0, now() - interval '30 days', 'ffmpeg',
                    'stdout', 'info', 'old'),
                   (CAST(:j AS uuid), 0, 0, now() - interval '1 day', 'ffmpeg',
                    'stdout', 'info', 'fresh')
        """), {"j": jid})

    # assert по своим строкам, не глобальным счётчиком: purge чистит всю таблицу,
    # а job_log других тестов в общем контейнере — не наша детерминированность
    async with sm() as s, s.begin():
        await joblog.purge(s, days=14)
    async with sm() as s:
        assert await _line(s, jid, "old") is None
        assert await _line(s, jid, "fresh") is not None

    # TTL=0 не должен выжигать всё молча — это явный конфиг, удаляется всё старше «сейчас»
    async with sm() as s, s.begin():
        await joblog.purge(s, days=0)
    async with sm() as s:
        assert await _line(s, jid, "fresh") is None
