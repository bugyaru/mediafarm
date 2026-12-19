"""ffmbc legacy: эталонная строка запуска, формы опций, проба, прогресс из stderr."""
from __future__ import annotations

import asyncio
import sys
import textwrap

import pytest
from mf_core.config import Settings
from mf_core.errors import ConfigInvalidError
from mf_core.media.ffmbc import (
    FfmbcCaps,
    build_ffmbc_generic,
    build_imx,
    global_args,
    loglevel_args,
    probe_caps,
    reset_cache,
)
from mf_core.media.probe import MediaInfo
from mf_core.media.proc import iter_lines
from mf_core.media.progress import StatsParser
from mf_core.schemas import StepSpec

AUDIO = MediaInfo.from_json("in.mxf", {"format": {"duration": "10"}, "streams": [
    {"index": 0, "codec_type": "video", "codec_name": "mpeg2video", "width": 720, "height": 608},
    {"index": 1, "codec_type": "audio", "codec_name": "pcm_s16le", "channels": 2}]})
NOAUDIO = MediaInfo.from_json("in.mxf", {"format": {}, "streams": [
    {"index": 0, "codec_type": "video", "codec_name": "mpeg2video", "width": 720, "height": 608}]})
STEP = StepSpec.model_validate({"id": "transcode", "engine": "ffmbc", "container": "mxf",
                                "video": {"codec": "mpeg2video"}})
MODERN = FfmbcCaps(hide_banner=True, nostdin=True, nostats=True, progress=True,
                   loglevel="loglevel+", vbitrate="-b:v", abitrate="-b:a", field_order="-top",
                   version="FFmbc 0.8", probed=True)
FORBIDDEN = ("-hide_banner", "-nostdin", "-nostats", "-progress", "-c:v", "-c:a",
             "level+info", "-b:v", "-b:a", "-profile:v", "-profile", "-top", "-map", "-loglevel")

# Проверенная вручную рабочая строка на ffmbc git-2020-07-19-9b215d9 (PAL IMX50, стерео).
REFERENCE = ["/usr/local/bin/ffmbc", "-v", "2", "-y", "-i", "/scratch/jobs/J/input.MOV", "-vcodec", "mpeg2video", "-pix_fmt", "yuv422p", "-intra", "-flags", "+ildct+ilme", "-tff", "-s", "720x608", "-r", "25", "-aspect", "4:3", "-b", "50M", "-minrate", "50M", "-maxrate", "50M", "-bufsize", "2000k", "-g", "1", "-qmin", "1", "-qmax", "12", "-lmin", "0", "-lmax", "0", "-acodec", "pcm_s16le", "-ar", "48000", "-ac", "2", "-f", "mxf", "/scratch/jobs/J/output.mxf"]


def test_imx_matches_verified_invocation():
    cmd = build_imx(STEP, AUDIO, src="/scratch/jobs/J/input.MOV",
                    dst="/scratch/jobs/J/output.mxf", settings=Settings())
    assert cmd == REFERENCE


def test_legacy_defaults_use_plain_option_forms():
    caps = FfmbcCaps()
    assert global_args(Settings(), caps) == ["-v", "2", "-y"]
    cmd = build_imx(STEP, AUDIO, src="in.mxf", dst="out.mxf", caps=caps)
    for bad in FORBIDDEN:
        assert bad not in cmd
    assert "-b" in cmd and "-tff" in cmd


def test_numeric_v_is_verbosity_not_av_log():
    caps = FfmbcCaps()                       # loglevel="v_num"
    assert loglevel_args(Settings(media_loglevel="info"), caps) == ["-v", "2"]
    assert loglevel_args(Settings(media_loglevel="debug"), caps) == ["-v", "4"]
    # без -progress «тихие» уровни поднимаются: иначе не будет stderr-статистики
    assert loglevel_args(Settings(media_loglevel="error"), caps) == ["-v", "2"]
    assert loglevel_args(Settings(media_loglevel="error"), FfmbcCaps(progress=True)) == ["-v", "0"]


def test_named_loglevel_forms():
    assert loglevel_args(Settings(), FfmbcCaps(loglevel="loglevel")) == ["-loglevel", "info"]
    assert loglevel_args(Settings(), FfmbcCaps(loglevel="loglevel+")) == [
        "-loglevel", "level+info"]
    assert loglevel_args(Settings(), FfmbcCaps(loglevel="v_name")) == ["-v", "info"]
    assert loglevel_args(Settings(), FfmbcCaps(loglevel="")) == []


def test_modern_caps_use_full_flags():
    assert global_args(Settings(media_loglevel="warning"), MODERN) == [
        "-hide_banner", "-nostdin", "-loglevel", "level+warning",
        "-progress", "pipe:1", "-nostats", "-y"]
    cmd = build_imx(STEP, AUDIO, src="i", dst="o", caps=MODERN)
    assert "-b:v" in cmd and "-top" in cmd and "-tff" not in cmd
    assert "-map" not in cmd          # -map не используем ни в каком режиме ffmbc


def test_imx_keeps_d10_tokens():
    cmd = build_imx(STEP, AUDIO, src="in.mxf", dst="out.mxf", standard="pal", bitrate_mbps=50)
    assert cmd[0].endswith("ffmbc")
    for token in ("720x608", "25", "yuv422p", "+ildct+ilme", "50M", "pcm_s16le", "mxf"):
        assert token in cmd
    assert cmd[cmd.index("-minrate") + 1] == "50M"


def test_imx_without_audio_uses_an():
    cmd = build_imx(STEP, NOAUDIO, src="in.mxf", dst="out.mxf")
    assert "-an" in cmd and "pcm_s16le" not in cmd


def test_imx_without_bitrate_flag_fails_loudly():
    # молча кодировать с дефолтным битрейтом нельзя — это брак D-10
    with pytest.raises(ConfigInvalidError):
        build_imx(STEP, AUDIO, src="i", dst="o", caps=FfmbcCaps(vbitrate=""))


def test_imx_on_ffmpeg_keeps_modern_flags():
    cmd = build_imx(STEP, AUDIO, src="i", dst="o", engine="ffmpeg", standard="ntsc",
                    bitrate_mbps=30)
    assert "720x512" in cmd and "mxf_d10" in cmd
    assert "-c:v" in cmd and "-b:v" in cmd and "-profile:v" in cmd
    assert "-map" in cmd and "0:v:0" in cmd and "0:a:0" in cmd


def test_imx_rejects_bad_bitrate():
    with pytest.raises(ConfigInvalidError):
        build_imx(STEP, AUDIO, src="i", dst="o", bitrate_mbps=25)


def test_generic_ffmbc_uses_resolved_flags():
    step = StepSpec.model_validate({"id": "transcode", "engine": "ffmbc", "container": "mxf",
                                    "video": {"codec": "mpeg2video", "bitrate": "50M"},
                                    "audio": [{"codec": "pcm_s16le", "bitrate": "1536k",
                                               "channels": 2, "sample_rate": 48000}]})
    cmd = build_ffmbc_generic(step, AUDIO, src="in.mxf", dst="out.mxf")
    assert "-vcodec" in cmd and "-acodec" in cmd
    assert "-b" in cmd and "-ab" in cmd
    for bad in FORBIDDEN:
        assert bad not in cmd


def test_generic_ffmbc_without_audio():
    cmd = build_ffmbc_generic(STEP, NOAUDIO, src="in.mxf", dst="out.mxf")
    assert "-an" in cmd and "-acodec" not in cmd


FFMBC_LINE = ("frame=  239 fps= 25 q=3.0 size=   72409kB time=00:00:09.52 "
              "bitrate=62307.8kbits/s eta=00:00:10.51")

def test_stats_parser_ffmbc_line():
    snap = StatsParser(duration_s=20.0).feed(FFMBC_LINE)
    assert snap["out_time_s"] == 9.52 and snap["pct"] == 47.6
    assert snap["frame"] == 239 and snap["fps"] == 25.0
    assert snap["eta_s"] == 10.51 and snap["total_size"] == 72409 * 1024
    assert snap["done"] is False


def test_stats_parser_plain_seconds_speed_and_final():
    p = StatsParser(duration_s=10.0)
    assert p.feed("frame= 50 fps=25 size=100kB time=5.00 bitrate=100kbits/s speed=2.5x")["pct"] == 50.0
    last = p.feed("frame= 100 fps=25 Lsize=200kB time=10.00 bitrate=100kbits/s")
    assert last["done"] is True and last["pct"] == 100.0
    assert p.feed("[info] Output #0, mxf") is None


async def test_iter_lines_splits_carriage_returns():
    code = ("import sys\n"
            "for i in range(3):\n"
            "    sys.stderr.write(f'frame={i} time=00:00:0{i}.00\\r'); sys.stderr.flush()\n"
            "sys.stderr.write('done\\n')\n")
    p = await asyncio.create_subprocess_exec(sys.executable, "-u", "-c", code,
                                             stderr=asyncio.subprocess.PIPE)
    lines = [ln async for ln in iter_lines(p.stderr)]
    await p.wait()
    assert len(lines) == 4 and lines[0].startswith("frame=0") and lines[-1] == "done"


LEGACY_FFMBC = """\
#!/usr/bin/env python3
# Эмуляция ffmbc git-2020-07-19-9b215d9: -v = verbosity (-10..10), -loglevel нет,
# спецификаторы потоков не поддерживаются, неизвестная опция лишь предупреждает (rc=0).
import sys
ARG = {"i", "f", "map", "vcodec", "acodec", "s", "r", "aspect", "pix_fmt", "ar", "ac",
       "b", "ab", "analyzeduration", "probesize"}
BOOL = {"y", "intra", "tff", "bff", "an", "vn"}
AV = {"minrate", "maxrate", "bufsize", "g", "qmin", "qmax", "lmin", "lmax", "flags"}
argv = sys.argv[1:]; i = 0
while i < len(argv):
    a = argv[i]
    if not a.startswith("-"):
        i += 1; continue
    opt = a[1:]; i += 1
    if opt == "version":
        print("FFmbc version git-2020-07-19-fake"); sys.exit(0)
    if opt in BOOL:
        continue
    if opt == "top":
        print("Option is deprecated, use -tff or -bff")
        if i < len(argv) and not argv[i].startswith("-"):
            i += 1
        continue
    if i >= len(argv):
        print(f"Missing argument for option '{opt}'"); sys.exit(1)
    val = argv[i]; i += 1
    if opt == "v":
        try:
            n = int(val)
        except ValueError:
            print(f"Expected number for v but found: {val}"); sys.exit(1)
        if not -10 <= n <= 10:
            print(f"The value for v was {n} which is not within -10.000000 - 10.000000")
            sys.exit(1)
        continue
    if opt in ARG:
        continue
    if ":" in opt:
        print(f"Unrecognized option '{opt}'"); continue
    if opt in AV:
        continue
    print(f"Unrecognized option '{opt}'")
sys.exit(0)
"""


async def test_probe_resolves_numeric_verbosity_and_legacy_forms(tmp_path):
    fake = tmp_path / "ffmbc"
    fake.write_text(textwrap.dedent(LEGACY_FFMBC))
    fake.chmod(0o755)
    reset_cache()
    caps = await probe_caps(Settings(ffmbc_path=str(fake)))
    assert caps.probed is True and caps.version.startswith("FFmbc")
    assert not (caps.hide_banner or caps.nostdin or caps.nostats or caps.progress)
    assert caps.loglevel == "v_num"
    assert (caps.vbitrate, caps.abitrate, caps.field_order) == ("-b", "-ab", "-tff")
    cmd = build_imx(STEP, AUDIO, src="in.MOV", dst="out.mxf", caps=caps,
                    settings=Settings(ffmbc_path=str(fake)))
    assert cmd[:4] == [str(fake), "-v", "2", "-y"]
    for bad in FORBIDDEN:
        assert bad not in cmd
    reset_cache()


async def test_probe_missing_binary_is_conservative(tmp_path):
    reset_cache()
    caps = await probe_caps(Settings(ffmbc_path=str(tmp_path / "nope")))
    assert caps.probed is False
    assert caps.vbitrate == "-b" and caps.field_order == "-tff" and caps.loglevel == "v_num"
    assert global_args(Settings(), caps) == ["-v", "2", "-y"]
    reset_cache()