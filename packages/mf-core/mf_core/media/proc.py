"""Универсальный запуск внешнего процесса: построчный stdout/stderr, watchdog, отмена.

Используется yt-dlp и другими не-ffmpeg инструментами. run_media останется
ffmpeg-специфичным; общий рефакторинг.

on_line — «умный» колбэк разбора (прогресс, пути файлов), только stdout.
on_log  — «сырой» колбэк (stream, line) для ПОЛНОГО лога: получает и stdout, и stderr.
"""
from __future__ import annotations

import asyncio
import codecs
import contextlib
import io
import os
import re
import signal
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import cast

from mf_core.config import Settings, get_settings
from mf_core.errors import CancelledByUser, StallError
from mf_core.telemetry import get_logger

log = get_logger("mf.proc")
LineCB = Callable[[str], Awaitable[None] | None]
LogCB = Callable[[str, str], None]

_EOL = re.compile(r"[\r\n]+")
_MAX_LINE = 1 << 20


async def iter_lines(stream: asyncio.StreamReader, *, chunk: int = 65536) -> AsyncIterator[str]:
    """Строки и по \n, и по \r.

    ffmpeg/ffmbc обновляют строку статистики через \r (без \n), yt-dlp без --newline
    тоже. Обычный `async for line in stream` ждёт \n и копит всё в одну строку —
    лог в UI не появлялся бы до самого конца процесса.
    """
    dec = codecs.getincrementaldecoder("utf-8")("replace")
    buf = ""
    while True:
        data = await stream.read(chunk)
        if not data:
            buf += dec.decode(b"", final=True)
            if buf.strip():
                yield buf
            return
        buf += dec.decode(data)
        parts = _EOL.split(buf)
        buf = parts.pop()
        for part in parts:
            if part:
                yield part
        if len(buf) > _MAX_LINE:      # защита от вывода без переводов строк
            yield buf
            buf = ""


@dataclass(slots=True)
class ProcResult:
    returncode: int
    elapsed_s: float
    lines: int
    stderr_tail: list[str]

def _signal_group(proc: asyncio.subprocess.Process, sig: int) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), sig)
    except (ProcessLookupError, PermissionError):
        with contextlib.suppress(ProcessLookupError):
            proc.send_signal(sig)

async def _stop(proc: asyncio.subprocess.Process, grace_s: int, stdin_q: bool) -> None:
    if proc.returncode is not None:
        return
    if stdin_q and proc.stdin is not None and not proc.stdin.is_closing():
        with contextlib.suppress(Exception):
            proc.stdin.write(b"q")
            await proc.stdin.drain()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), grace_s)
            return
    _signal_group(proc, signal.SIGTERM)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), 5)
        return
    _signal_group(proc, signal.SIGKILL)
    with contextlib.suppress(Exception):
        await proc.wait()

async def run_streaming(
        cmd: list[str], *, on_line: LineCB | None = None, on_log: LogCB | None = None,
        cancel: asyncio.Event | None = None, stall_timeout_s: int | None = None,
        stdin_q: bool = False, settings: Settings | None = None, log_file: str | None = None,
        env: dict[str, str] | None = None, stdout_file: str | None = None,
) -> ProcResult:
    """stdout_file: писать stdout бинаря в файл (для шагов exec вроде iconv) —
    в этом случае on_line/прогресс по stdout недоступны, stderr пишется в лог."""
    s = settings or get_settings()
    stall = stall_timeout_s or s.stall_timeout_s
    tail: deque[str] = deque(maxlen=200)
    started = last_tick = time.monotonic()
    count = 0
    written = 0
    # cast: type checker не резолвит перегрузки open() сквозь to_thread
    fh = cast("io.TextIOWrapper | None",
              await asyncio.to_thread(open, log_file, "w", encoding="utf-8")) if log_file else None
    out_fh = cast("io.BufferedWriter | None",
                  await asyncio.to_thread(open, stdout_file, "wb")) if stdout_file else None

    def emit(stream: str, line: str) -> None:
        nonlocal written
        if on_log is not None:
            try:
                on_log(stream, line)
            except Exception as e:
                log.warning("log_sink_failed", error=str(e))
        if fh:
            fh.write(line + "\n")
            written += 1
            if written % 64 == 0:
                fh.flush()

    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=out_fh if out_fh is not None else asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE if stdin_q else asyncio.subprocess.DEVNULL,
        env={**os.environ, **env} if env else None,
        start_new_session=True, limit=1 << 20,
    )

    async def read_stdout() -> None:
        nonlocal last_tick, count
        if out_fh is not None:          # stdout уходит в файл, не в лог
            return
        assert proc.stdout is not None
        async for line in iter_lines(proc.stdout):
            last_tick = time.monotonic()
            count += 1
            emit("stdout", line)
            if on_line is not None:
                res = on_line(line)
                if asyncio.iscoroutine(res):
                    await res

    async def read_stderr() -> None:
        nonlocal last_tick
        assert proc.stderr is not None
        async for line in iter_lines(proc.stderr):
            last_tick = time.monotonic()
            tail.append(line)
            emit("stderr", line)

    async def watchdog() -> None:
        while proc.returncode is None:
            await asyncio.sleep(1.0)
            if cancel is not None and cancel.is_set():
                await _stop(proc, s.ffmpeg_stop_grace_s, stdin_q)
                raise CancelledByUser("процесс остановлен")
            idle = time.monotonic() - last_tick
            if idle > stall:
                _signal_group(proc, signal.SIGKILL)
                raise StallError(f"нет вывода {idle:.0f} c", tail=list(tail)[-40:])

    try:
        try:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(read_stdout())
                tg.create_task(read_stderr())
                tg.create_task(watchdog())
        except* CancelledByUser as eg:
            raise eg.exceptions[0] from None
        except* StallError as eg:
            raise eg.exceptions[0] from None
    finally:
        if proc.returncode is None:
            await _stop(proc, 2, stdin_q)
        if fh:
            fh.flush()
            fh.close()
        if out_fh:
            out_fh.close()

    return ProcResult(proc.returncode or 0, round(time.monotonic() - started, 2),
                      count, list(tail)[-60:])