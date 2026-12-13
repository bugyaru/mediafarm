"""Exec-шаг: запуск произвольных команд из шаблона с плейсхолдерами.

`cmd` — строка (парсится shlex.split) или список токенов. Бинарь — `step.app`
(алиас ffmpeg/ffprobe/ffmbc/yt-dlp или имя/путь из PATH); если app не задан,
первый токен `cmd` считается бинарём.

Плейсхолдеры (см. build_ctx): {in_file} {out_file} {workdir} {app} {url}
{input_cmd} {filters_cmd} {output_cmd} {params.*} {probe.*} {meta.*} {asset.stem}
{yyyy} {mm} {dd} {date} {ts} {job.id} {preset.name}

Правила подстановки (без shell — argv уходит прямо в execve):
* токен-заглушка целиком ("{input_cmd}") раскрывается в список аргументов;
* вложенная заглушка ("/tmp/{params.name}.txt") подставляет str(значение)
  внутри одного токена — пробелы в значении НЕ разбивают аргумент;
* неизвестный токен — ConfigInvalidError (ошибка пресета, а не гонка во time).
"""
from __future__ import annotations

import datetime as dt
import fnmatch
import os
import re
import shlex
from pathlib import Path
from typing import Any

from mf_core.config import Settings
from mf_core.errors import ConfigInvalidError
from mf_core.storage.template import build_context

_FULL_TOKEN = re.compile(r"^\{([a-zA-Z0-9_.]+)\}$")
_ANY_TOKEN = re.compile("\\{([a-zA-Z0-9_.]+)\\}")

# алиас бинарей → атрибут Settings (путь настраивается через MF_FFMPEG_PATH и т.п.)
APP_ALIASES: dict[str, str] = {
    "ffmpeg": "ffmpeg_path",
    "ffprobe": "ffprobe_path",
    "ffmbc": "ffmbc_path",
    "yt-dlp": "ytdlp_path",
    "ytdlp": "ytdlp_path",
}
MEDIA_TOOLS = ("ffmpeg", "ffmbc")  # для этих бинарей включаем парсер прогресса


def app_command(app: str, s: Settings) -> str:
    """Алиас → путь из настроек; имя/путь → как есть (поиск в PATH у execve)."""
    if not app:
        raise ConfigInvalidError("exec: не задан app и бинарь не выведен из cmd")
    attr = APP_ALIASES.get(app.lower())
    return getattr(s, attr) if attr else app


def check_allowed(binary: str, allowlist: str) -> None:
    """exec_bin_allowlist: csv из glob-паттернов по basename и полному пути.
    Пусто = разрешено всё (presets — доверенный ввод оператора)."""
    allowlist = (allowlist or "").strip()
    if not allowlist:
        return
    base = os.path.basename(binary)
    patterns = [p.strip() for p in allowlist.split(",") if p.strip()]
    for p in patterns:
        if fnmatch.fnmatch(base, p) or fnmatch.fnmatch(binary, p):
            return
    raise ConfigInvalidError(
        f"exec: бинарь {binary!r} запрещён (MF_EXEC_BIN_ALLOWLIST={allowlist!r})")


def split_cmd(cmd: str | list[str]) -> list[str]:
    if isinstance(cmd, list):
        return [str(t) for t in cmd]
    try:
        return shlex.split(cmd)
    except ValueError as e:
        raise ConfigInvalidError(f"exec: cmd не разбирается как shell-строка: {e}") from e


def resolve(name: str, ctx: dict[str, Any]) -> Any:
    cur: Any = ctx
    for part in name.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise ConfigInvalidError(f"exec: неизвестный плейсхолдер {{{name}}}")
    return cur


def uses_placeholder(cmd: str | list[str], name: str) -> bool:
    tok = "{" + name + "}"
    return any(t == tok or tok in t for t in split_cmd(cmd))


def render_str(value: str, ctx: dict[str, Any]) -> str:
    """Подстановка плейсхолдеров в одну строку (значения env и т.п.)."""
    return _ANY_TOKEN.sub(lambda mm: str(resolve(mm.group(1), ctx)), value)


def render_argv(tokens: list[str], ctx: dict[str, Any]) -> list[str]:
    argv: list[str] = []
    for tok in tokens:
        m = _FULL_TOKEN.match(tok)
        if m:
            v = resolve(m.group(1), ctx)
            if isinstance(v, (list, tuple)):
                argv += [str(x) for x in v]
            elif v is None:
                pass                                   # {input_cmd} пустой → токен исчезает
            else:
                argv.append(str(v))
        else:
            argv.append(_ANY_TOKEN.sub(lambda mm: str(resolve(mm.group(1), ctx)), tok))
    if not argv:
        raise ConfigInvalidError("exec: команда пуста после подстановки")
    return argv


def build_ctx(*, step: Any, settings: Settings, binary: str, in_file: str | None,
              out_file: Path, workdir: Path, url: str | None, params: dict[str, Any],
              probe: dict[str, Any] | None, meta: dict[str, Any] | None,
              preset_name: str, job_id: str,
              now: dt.datetime | None = None) -> dict[str, Any]:
    """Словарь плейсхолдеров для render_argv."""
    ctx = build_context(asset_uri=in_file or url or "", asset_meta=meta,
                        preset_name=preset_name, job_id=job_id, now=now)
    ctx.update({
        "app": binary,
        "app_dir": str(Path(binary).parent),
        "in_file": in_file or "",
        "out_file": str(out_file),
        "workdir": str(workdir),
        "url": url or in_file or "",
        "input_ext": (Path(in_file).suffix if in_file else ""),
        "params": {str(k): v for k, v in (params or {}).items()},
        "probe": probe or {},
        "input_cmd": list(getattr(step, "input_cmd", None) or []),
        "filters_cmd": list(getattr(step, "filters_cmd", None) or []),
        "output_cmd": list(getattr(step, "output_cmd", None) or []),
    })
    return ctx


def find_output(*, workdir: Path, out_file: Path, stdout_file: str | None,
                used_out_file: bool, out_glob: str | None, started_wall: float) -> Path | None:
    """Что считать результатом шага: stdout-файл → явный {out_file} → самый
    свежий/крупный файл по out_glob → ничего."""
    if stdout_file:
        p = workdir / stdout_file
        return p if p.exists() else None
    if used_out_file:
        return out_file if out_file.exists() else None
    if out_glob:
        cands = [p for p in workdir.glob(out_glob)
                 if p.is_file() and p.stat().st_mtime >= started_wall - 1.0]
        if cands:
            return max(cands, key=lambda p: (p.stat().st_mtime, p.stat().st_size))
    return None
