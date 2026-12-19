"""Retention job_log: purge удаляет только строки старше TTL (иначе 20k строк висят вечно)."""
from __future__ import annotations

import pytest
from mf_core import joblog
from mf_core import queue as q
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytestmark = pytest.mark.integration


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

    async with sm() as s, s.begin():
        assert await joblog.purge(s, days=14) == 1
    async with sm() as s:
        left = (await s.execute(
            text("SELECT line FROM job_log WHERE job_id = CAST(:j AS uuid)"), {"j": jid}
        )).scalars().all()
        assert left == ["fresh"]

    # TTL=0 не должен выжигать всё молча — это явный конфиг, удаляется всё старше «сейчас»
    async with sm() as s, s.begin():
        assert await joblog.purge(s, days=0) == 1
