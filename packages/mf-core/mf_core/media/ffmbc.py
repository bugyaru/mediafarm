"""IMX / D-10 MXF OP1a и legacy-совместимый запуск ffmbc.

ffmbc — форк FFmpeg 0.7/0.8-эры (bcoudurier/FFmbc, ветка ffmbc). На сборке
git-2020-07-19-9b215d9 проверено вручную:
  * нет -hide_banner, -stdin/-nostdin, -stats/-nostats, -progress;
  * нет единого -c:v/-c:a и спецификаторов потоков у AVOption (-b:v, -profile:v, -b:a)
    и у -map (0:v:0) — «Unrecognized option 'b:v'», причём сборка лишь предупреждает
    и продолжает, молча теряя битрейт;
  * -top устарел («use -tff or -bff»);
  * -v — это СТАРЫЙ verbosity (число −10…10), а не loglevel:
        -v info → «Expected number for v but found: info»
        -v 32   → «The value for v was 32 which is not within -10.000000 - 10.000000»
    рабочее значение — -v 2.

Поэтому probe_caps проверяет и код возврата, и текст вывода, и подбирает рабочую
форму каждой опции: -b:v → -b, -b:a → -ab, -tff → -top 1,
-loglevel level+X → -loglevel X → -v X → -v N → не передавать вовсе.

-map не передаём (ffmbc сам берёт лучшее видео + лучшее аудио; нужен конкретный
трек — legacy-форма «-map 0:1» через extra_out). profile не передаём: 4:2:2 следует
из -pix_fmt yuv422p, а проба с -version не гарантирует применение AVOption.

Прогресс при отсутствии -progress снимается со stderr-статистики
(StatsParser в mf_core.media.progress), поэтому verbosity не опускаем ниже 2.

Эталонная проверенная строка (tests/unit/test_ffmbc.py):
  ffmbc -v 2 -y -i in.MOV -vcodec mpeg2video -pix_fmt yuv422p -intra
        -flags +ildct+ilme -tff -s 720x608 -r 25 -aspect 4:3
        -b 50M -minrate 50M -maxrate 50M -bufsize 2000k -g 1 -qmin 1 -qmax 12
        -lmin 0 -lmax 0 -acodec pcm_s16le -ar 48000 -ac 2 -f mxf out.mxf
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from dataclasses import dataclass
from typing import Any

from mf_core.config import Settings, get_settings
from mf_core.errors import ConfigInvalidError
from mf_core.media.probe import MediaInfo
from mf_core.schemas import StepSpec
from mf_core.telemetry import get_logger

log = get_logger("mf.ffmbc")

STANDARDS = {
    "pal": {"size": "720x608", "rate": "25", "bufsize": "2000k"},
    "ntsc": {"size": "720x512", "rate": "30000/1001", "bufsize": "1668k"},
}
VALID_BITRATES = (30, 40, 50)

# Маркеры отказа: часть сборок только предупреждает и возвращает 0,
# поэтому одного returncode для пробы недостаточно.
_REJECT = (
    "unrecognized option", "failed to set value", "invalid loglevel", "missing argument",
    "error parsing option", "invalid argument", "option not found", "unable to find",
    "expected number for", "which is not within", "expected int", "invalid value",
)


@dataclass(frozen=True, slots=True)
class FfmbcCaps:
    """Что реально понимает установленный ffmbc. Дефолты — проверенный legacy-набор."""
    hide_banner: bool = False
    nostdin: bool = False
    nostats: bool = False
    progress: bool = False
    loglevel: str = "v_num"       # loglevel+ | loglevel | v_name | v_num | "" (не передавать)
    vbitrate: str = "-b"          # рабочая форма флага битрейта видео ("" = не поддерживается)
    abitrate: str = "-ab"         # ... аудио
    field_order: str = "-tff"     # "-tff" | "-top" | ""
    version: str = ""
    probed: bool = False

    def summary(self) -> str:
        return (f"hide_banner={'да' if self.hide_banner else 'нет'} "
                f"nostdin={'да' if self.nostdin else 'нет'} "
                f"progress={'да' if self.progress else 'нет → прогресс из stderr'} "
                f"лог={self.loglevel or 'дефолт бинарника'} "
                f"битрейт={self.vbitrate or '—'}/{self.abitrate or '—'} "
                f"поле={self.field_order or '—'}")

    def as_dict(self) -> dict:
        return {"hide_banner": self.hide_banner, "nostdin": self.nostdin,
                "nostats": self.nostats, "progress": self.progress, "loglevel": self.loglevel,
                "vbitrate": self.vbitrate, "abitrate": self.abitrate,
                "field_order": self.field_order, "version": self.version, "probed": self.probed}


# Пробник: неподдержанный флаг либо съедает "-version", либо печатает маркер отказа.
_PROBES: dict[str, list[str]] = {
    "hide_banner": ["-hide_banner"],
    "nostdin": ["-nostdin"],
    "nostats": ["-nostats"],
    "progress": ["-progress", "pipe:1"],
}
# Формы опций по убыванию «современности»: берём первую, которую бинарник принял.
_FORMS: dict[str, list[list[str]]] = {
    "vbitrate": [["-b:v", "1M"], ["-b", "1M"]],
    "abitrate": [["-b:a", "1M"], ["-ab", "1M"]],
    "field_order": [["-tff"], ["-top", "1"]],
}
_LOGLEVEL_FORMS: list[tuple[str, list[str]]] = [
    ("loglevel+", ["-loglevel", "level+info"]),
    ("loglevel", ["-loglevel", "info"]),
    ("v_name", ["-v", "info"]),
    ("v_num", ["-v", "2"]),
]
_CAPS: dict[str, FfmbcCaps] = {}
_LOCK = asyncio.Lock()


def reset_cache() -> None:
    _CAPS.clear()


def caps_for(settings: Settings | None = None) -> FfmbcCaps:
    """Синхронный доступ к результату пробы (её делает worker.caps.detect при старте)."""
    s = settings or get_settings()
    return _CAPS.get(s.ffmbc_path, FfmbcCaps())


async def _run(binary: str, args: list[str], timeout: float = 8.0) -> tuple[int, str]:
    try:
        p = await asyncio.create_subprocess_exec(
            binary, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL, start_new_session=True,
        )
    except OSError as e:
        return 127, str(e)
    try:
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
        with contextlib.suppress(Exception):
            await p.wait()
        return 124, ""
    return p.returncode or 0, out.decode("utf-8", "replace")


async def probe_caps(settings: Settings | None = None, *, force: bool = False) -> FfmbcCaps:
    s = settings or get_settings()
    binary = s.ffmbc_path
    async with _LOCK:
        if not force and binary in _CAPS:
            return _CAPS[binary]

        async def ok(args: list[str]) -> bool:
            rc, out = await _run(binary, [*args, "-version"])
            low = out.lower()
            return rc == 0 and not any(marker in low for marker in _REJECT)

        async def pick(forms: list[list[str]]) -> str:
            for form in forms:
                if await ok(form):
                    return form[0]
            return ""

        async def pick_loglevel() -> str:
            for name, args in _LOGLEVEL_FORMS:
                if await ok(args):
                    return name
            return ""

        flags, forms, log_form, ver = await asyncio.gather(
            asyncio.gather(*(ok(a) for a in _PROBES.values())),
            asyncio.gather(*(pick(f) for f in _FORMS.values())),
            pick_loglevel(),
            _run(binary, ["-version"]),
        )
        rc, out = ver
        if rc != 0:
            # бинарник недоступен/не запускается — оставляем безопасные legacy-дефолты,
            # реальная причина всплывёт при запуске задачи (rc=127 / FileNotFoundError)
            caps = FfmbcCaps()
        else:
            kw: dict[str, Any] = {}
            kw.update(zip(_PROBES.keys(), flags, strict=True))
            kw.update(zip(_FORMS.keys(), forms, strict=True))
            caps = FfmbcCaps(
                **kw,
                loglevel=log_form,
                version=(out.splitlines() or [""])[0][:120], probed=True,
            )
        _CAPS[binary] = caps
        # as_dict() уже содержит version/probed — не дублировать их отдельными kwargs.
        log.info("ffmbc_caps", binary=binary, **caps.as_dict())
        return caps


_QUIET_LEVELS = ("quiet", "panic", "fatal", "error", "warning")
# Шкала старого -v (verbosity, −10…10), а не av_log. 2 — проверенное рабочее значение.
_V_NUM = {"quiet": -1, "panic": -1, "fatal": 0, "error": 0, "warning": 1,
          "info": 2, "verbose": 3, "debug": 4}


def loglevel_args(s: Settings, caps: FfmbcCaps) -> list[str]:
    """Флаг уровня лога в той форме, которую понимает бинарник.

    Без -progress прогресс считается из stderr-статистики, поэтому «тихие» уровни
    поднимаем до info — иначе в деталях задачи не будет ни лога, ни прогресса.
    """
    level = s.media_loglevel
    if not caps.progress and level in _QUIET_LEVELS:
        level = "info"
    form = caps.loglevel
    if form == "loglevel+":
        return ["-loglevel", f"level+{level}"]
    if form == "loglevel":
        return ["-loglevel", level]
    if form == "v_name":
        return ["-v", level]
    if form == "v_num":
        n = _V_NUM.get(level, 2)
        if not caps.progress:
            n = max(n, 2)
        return ["-v", str(max(-10, min(10, n)))]
    return []                      # ничего не принято — пусть работает дефолт бинарника


def global_args(s: Settings, caps: FfmbcCaps) -> list[str]:
    out: list[str] = []
    if caps.hide_banner:
        out.append("-hide_banner")
    if caps.nostdin:
        out.append("-nostdin")
    out += loglevel_args(s, caps)
    if caps.progress:
        out += ["-progress", "pipe:1"]
        if caps.nostats:
            out.append("-nostats")
    out.append("-y")
    return out


def field_order_args(caps: FfmbcCaps) -> list[str]:
    """-tff не только задаёт TFF, но и включает interlaced — то, что нужно IMX."""
    if caps.field_order == "-tff":
        return ["-tff"]
    if caps.field_order == "-top":
        return ["-top", "1"]
    return []


def input_args(uri: str, s: Settings) -> list[str]:
    """Legacy-безопасные входные опции: без -reconnect*/-rw_timeout/-latency (их нет в ffmbc)."""
    if "://" not in uri:
        return []
    out = ["-analyzeduration", str(s.probe_analyze_s * 1_000_000),
           "-probesize", str(s.probe_analyze_s * 1_000_000)]
    if uri.split("://", 1)[0].lower() in ("rtsp", "rtsps"):
        out += ["-rtsp_transport", "tcp"]
    return out


def build_imx(
        step: StepSpec, info: MediaInfo, *, src: str, dst: str, engine: str = "ffmbc",
        standard: str = "pal", bitrate_mbps: int = 50, audio_channels: int = 2,
        settings: Settings | None = None, caps: FfmbcCaps | None = None,
) -> list[str]:
    s = settings or get_settings()
    if engine == "ffmbc" and not s.ffmbc_enabled:
        raise ConfigInvalidError("ffmbc выключен (MF_FFMBC_ENABLED=false)")
    if engine not in ("ffmbc", "ffmpeg"):
        raise ConfigInvalidError(f"IMX: неподдерживаемый engine {engine!r}")
    if bitrate_mbps not in VALID_BITRATES:
        raise ConfigInvalidError(f"D-10: битрейт {bitrate_mbps} не из {VALID_BITRATES}")
    if standard not in STANDARDS:
        raise ConfigInvalidError(f"неизвестный стандарт {standard!r}")
    if audio_channels not in (2, 4, 8):
        raise ConfigInvalidError("D-10: допустимо 2/4/8 аудиоканалов")

    std = STANDARDS[standard]
    br = f"{bitrate_mbps}M"
    if engine == "ffmbc":
        caps = caps or caps_for(s)
        if not caps.vbitrate:
            raise ConfigInvalidError(
                "ffmbc не принимает ни -b:v, ни -b — битрейт D-10 не задать; "
                "используйте engine=ffmpeg (mxf_d10) или -target imx50")
        cmd = [s.ffmbc_path, *global_args(s, caps)]
        cmd += input_args(src, s)
        vflag, aflag, vbr = "-vcodec", "-acodec", caps.vbitrate
        prof: list[str] = []          # profile не задаём: 4:2:2 следует из pix_fmt
        maps: list[str] = []          # -map не задаём: ffmbc сам берёт best video + best audio
        order = field_order_args(caps)
        muxer = "mxf"
    else:
        from mf_core.media.args import input_resilience
        from mf_core.media.ffmpeg import global_args as ffmpeg_global_args
        cmd = [s.ffmpeg_path, *ffmpeg_global_args(s), "-nostdin"]
        cmd += input_resilience(src, s)
        vflag, aflag, vbr = "-c:v", "-c:a", "-b:v"
        prof = ["-profile:v", "0"]
        maps = ["-map", "0:v:0"] + (["-map", "0:a:0"] if info.has_audio else [])
        order, muxer = ["-top", "1"], "mxf_d10"

    cmd += [*list(step.extra_in), "-i", src, *maps]
    cmd += [vflag, "mpeg2video", "-pix_fmt", "yuv422p", *prof,
            "-intra", "-flags", "+ildct+ilme", *order,
            "-s", std["size"], "-r", std["rate"], "-aspect", "4:3",
            vbr, br, "-minrate", br, "-maxrate", br, "-bufsize", std["bufsize"],
            "-g", "1", "-qmin", "1", "-qmax", "12", "-lmin", "0", "-lmax", "0"]
    if info.has_audio:
        cmd += [aflag, "pcm_s16le", "-ar", "48000", "-ac", str(audio_channels)]
    else:
        cmd += ["-an"]
    cmd += ["-f", muxer, *list(step.extra_out), dst]
    return cmd


def build_ffmbc_generic(
        step: StepSpec, info: MediaInfo, *, src: str, dst: str,
        settings: Settings | None = None, caps: FfmbcCaps | None = None,
) -> list[str]:
    """Не-IMX пресеты на ffmbc (legacy broadcast). GPU не используется никогда.

    Потоки не маппим (нет поддержки 0:v:0). Нужен конкретный трек — добавьте
    legacy-форму через extra_out: ["-map", "0:1"].
    """
    from mf_core.media.args import container_args

    s = settings or get_settings()
    if not s.ffmbc_enabled:
        raise ConfigInvalidError("ffmbc выключен")
    caps = caps or caps_for(s)
    v = step.video
    cmd = [s.ffmbc_path, *global_args(s, caps)]
    cmd += input_args(src, s) + list(step.extra_in) + ["-i", src]
    if v and v.copy:
        cmd += ["-vcodec", "copy"]
    else:
        cmd += ["-vcodec", (v.codec if v else "mpeg2video"),
                "-pix_fmt", (v.pix_fmt if v else "yuv422p")]
        if v and v.bitrate and caps.vbitrate:
            cmd += [caps.vbitrate, v.bitrate]
        if v and v.gop:
            cmd += ["-g", str(v.gop)]

    audio = step.audio[0] if step.audio else None
    if not info.has_audio:
        cmd += ["-an"]
    elif audio is None or audio.copy:
        cmd += ["-acodec", "copy"]
    else:
        cmd += ["-acodec", audio.codec]
        if audio.bitrate and caps.abitrate:
            cmd += [caps.abitrate, audio.bitrate]
        if audio.channels:
            cmd += ["-ac", str(audio.channels)]
        if audio.sample_rate:
            cmd += ["-ar", str(audio.sample_rate)]
    cmd += container_args(step.container, dst) + list(step.extra_out) + [dst]
    return cmd