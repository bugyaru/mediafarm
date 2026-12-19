"""Запуск ffmpeg/ffmbc: прогресс, watchdog, мягкая отмена ('q' → SIGTERM → SIGKILL).

Два источника прогресса:
  * stdout: -progress pipe:1 (современный ffmpeg);
  * stderr: строка статистики frame=… time=… bitrate=… (legacy ffmbc, где -progress нет).
progress_from="auto" включает оба — что реально печатает инструмент, то и работает.

on_progress — агрегированный прогресс (для job.progress).
on_log      — сырые строки stdout/stderr (для полного лога задачи в UI).
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import os
import re
import signal
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, cast

from mf_core.config import Settings, get_settings
from mf_core.errors import CancelledByUser, StallError, classify_ffmpeg
from mf_core.media.proc import iter_lines
from mf_core.telemetry import FFMPEG_SPEED, get_logger

log = get_logger("mf.media")
ProgressCB = Callable[[dict[str, Any]], Awaitable[None] | None]
LogCB = Callable[[str, str], None]

def _f(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

def _speed(v: str | None) -> float | None:
    if not v:
        return None
    return _f(v.strip().rstrip("x"))

@dataclass(slots=True)
class ProgressParser:
    """ffmpeg отдаёт out_time_us И out_time_ms — оба в микросекундах (историческая особенность)."""
    duration_s: float | None = None
    state: dict[str, str] = field(default_factory=dict)

    def feed(self, line: str) -> dict[str, Any] | None:
        k, _, v = line.strip().partition("=")
        if not k:
            return None
        self.state[k] = v
        if k != "progress":
            return None
        us = _f(self.state.get("out_time_us")) or _f(self.state.get("out_time_ms")) or 0.0
        cur = us / 1_000_000
        speed = _speed(self.state.get("speed"))
        pct = None
        eta = None
        if self.duration_s and self.duration_s > 0:
            pct = round(min(100.0, cur / self.duration_s * 100), 2)
            if speed and speed > 0:
                eta = round(max(0.0, (self.duration_s - cur) / speed), 1)
        return {
            "pct": pct, "out_time_s": round(cur, 3), "fps": _f(self.state.get("fps")),
            "speed": speed, "bitrate": self.state.get("bitrate"),
            "frame": int(_f(self.state.get("frame")) or 0),
            "total_size": int(_f(self.state.get("total_size")) or 0),
            "dup_frames": int(_f(self.state.get("dup_frames")) or 0),
            "drop_frames": int(_f(self.state.get("drop_frames")) or 0),
            "eta_s": eta, "done": v == "end",
        }

_FIELD = re.compile(r"([A-Za-z_]+)=\s*(\S+)")
_HMS = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{1,2}(?:\.\d+)?)$")
_SIZE = re.compile(r"^(-?\d+)([kKmM]?)B$")

def _secs(v: str | None) -> float | None:
    if not v or v in ("N/A", "-"):
        return None
    if m := _HMS.match(v):
        return float(m.group(1) or 0) * 3600 + float(m.group(2)) * 60 + float(m.group(3))
    return _f(v)

def _kbytes(v: str | None) -> int:
    m = _SIZE.match(v or "")
    if not m:
        return 0
    return int(m.group(1)) * {"": 1, "k": 1024, "K": 1024, "m": 1024**2, "M": 1024**2}[m.group(2)]

@dataclass(slots=True)
class StatsParser:
    """stderr-статистика legacy ffmpeg/ffmbc.

    Пример ffmbc 0.7:
      frame=  239 fps= 25 q=3.0 size=   72409kB time=00:00:09.52 bitrate=62307.8kbits/s eta=00:00:10.51
    speed= в старых сборках нет — считаем его сами по приращению time= и wall-clock.
    """
    duration_s: float | None = None
    prev_time: float | None = None
    prev_wall: float | None = None

    @staticmethod
    def looks_like(line: str) -> bool:
        return "frame=" in line and "time=" in line

    def feed(self, line: str) -> dict[str, Any] | None:
        if not self.looks_like(line):
            return None
        f = dict(_FIELD.findall(line))
        cur = _secs(f.get("time"))
        if cur is None:
            return None
        now = time.monotonic()
        speed = _speed(f.get("speed"))
        if speed is None and self.prev_time is not None and self.prev_wall is not None:
            dt_ = now - self.prev_wall
            if dt_ > 0.05 and cur > self.prev_time:
                speed = round((cur - self.prev_time) / dt_, 3)
        self.prev_time, self.prev_wall = cur, now
        eta = _secs(f.get("eta"))
        pct = None
        if self.duration_s and self.duration_s > 0:
            pct = round(min(100.0, cur / self.duration_s * 100), 2)
            if eta is None and speed and speed > 0:
                eta = round(max(0.0, (self.duration_s - cur) / speed), 1)
        return {
            "pct": pct, "out_time_s": round(cur, 3), "fps": _f(f.get("fps")), "speed": speed,
            "bitrate": f.get("bitrate"), "frame": int(_f(f.get("frame")) or 0),
            "total_size": _kbytes(f.get("Lsize") or f.get("size")),
            "dup_frames": int(_f(f.get("dup")) or 0),
            "drop_frames": int(_f(f.get("drop")) or 0),
            "eta_s": eta, "done": "Lsize" in f,
        }

@dataclass(slots=True)
class RunResult:
    returncode: int
    elapsed_s: float
    stats: dict[str, Any]
    stderr_tail: list[str]
    avg_speed: float | None = None
    cancelled: bool = False

def _signal_group(proc: asyncio.subprocess.Process, sig: int) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), sig)
    except (ProcessLookupError, PermissionError):
        with contextlib.suppress(ProcessLookupError):
            proc.send_signal(sig)

async def _graceful_stop(proc: asyncio.subprocess.Process, grace_s: int, stdin_q: bool) -> None:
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

async def run_media(
        cmd: list[str], *, duration_s: float | None = None,
        on_progress: ProgressCB | None = None, on_log: LogCB | None = None,
        cancel: asyncio.Event | None = None, stall_timeout_s: int | None = None,
        stdin_q: bool = False, settings: Settings | None = None, engine: str = "ffmpeg",
        codec: str = "unknown", progress_interval_s: float = 1.0, log_file: str | None = None,
        progress_from: str = "auto",
) -> RunResult:
    s = settings or get_settings()
    stall = stall_timeout_s or s.stall_timeout_s
    parser = ProgressParser(duration_s)
    stats = StatsParser(duration_s)
    use_stdout = progress_from in ("stdout", "auto")
    use_stderr = progress_from in ("stderr", "auto")
    tail: deque[str] = deque(maxlen=200)
    started = time.monotonic()
    last_tick = started
    last_emit = 0.0
    last_snap: dict[str, Any] = {}
    speeds: list[float] = []
    written = 0
    # cast: type checker не резолвит перегрузки open() сквозь to_thread
    fh = cast("io.TextIOWrapper | None",
              await asyncio.to_thread(open, log_file, "w", encoding="utf-8")) if log_file else None

    def emit_log(stream: str, line: str) -> None:
        if on_log is None:
            return
        try:
            on_log(stream, line)
        except Exception as e:
            log.warning("log_sink_failed", error=str(e))

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE if stdin_q else asyncio.subprocess.DEVNULL,
        start_new_session=True, limit=1 << 20,
    )
    log.info("media_start", engine=engine, pid=proc.pid, duration_s=duration_s)

    async def emit(snap: dict[str, Any], force: bool = False) -> None:
        nonlocal last_emit, last_snap
        last_snap = snap
        if snap.get("speed"):
            speeds.append(snap["speed"])
        if on_progress is None:
            return
        now = time.monotonic()
        if not force and now - last_emit < progress_interval_s:
            return
        last_emit = now
        res = on_progress(snap)
        if asyncio.iscoroutine(res):
            await res

    async def read_stdout() -> None:
        nonlocal last_tick
        assert proc.stdout is not None
        async for line in iter_lines(proc.stdout):
            emit_log("stdout", line)
            if not use_stdout:
                continue
            snap = parser.feed(line)
            if snap is None:
                continue
            last_tick = time.monotonic()
            await emit(snap, force=snap["done"])

    async def read_stderr() -> None:
        nonlocal last_tick, written
        assert proc.stderr is not None
        async for line in iter_lines(proc.stderr):
            last_tick = time.monotonic()
            snap = stats.feed(line) if use_stderr else None
            if snap is None:
                tail.append(line)          # статистику в «хвост ошибки» не тащим
            emit_log("stderr", line)
            if fh:
                fh.write(line + "\n")
                written += 1
                if written % 64 == 0:
                    fh.flush()
            if snap is not None:
                await emit(snap, force=snap["done"])

    async def watchdog() -> None:
        while proc.returncode is None:
            await asyncio.sleep(1.0)
            if cancel is not None and cancel.is_set():
                await _graceful_stop(proc, s.ffmpeg_stop_grace_s, stdin_q)
                raise CancelledByUser("остановлено пользователем/воркером")
            idle = time.monotonic() - last_tick
            if idle > stall:
                _signal_group(proc, signal.SIGKILL)
                raise StallError(f"нет прогресса {idle:.0f} c", tail=list(tail)[-40:])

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
            await _graceful_stop(proc, 2, stdin_q)
        if fh:
            fh.flush()
            fh.close()

    rc = proc.returncode or 0
    elapsed = time.monotonic() - started
    avg = round(sum(speeds) / len(speeds), 3) if speeds else None
    if rc != 0:
        raise classify_ffmpeg(rc, list(tail))
    if avg:
        FFMPEG_SPEED.labels(engine, codec).observe(avg)
    log.info("media_done", engine=engine, rc=rc, elapsed_s=round(elapsed, 2), avg_speed=avg)
    return RunResult(rc, round(elapsed, 2), last_snap, list(tail)[-60:], avg)