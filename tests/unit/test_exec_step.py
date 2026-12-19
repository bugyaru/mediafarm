"""exec-шаг: рендеринг шаблонов команд, allowlist, поиск результата, схема пресета."""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from mf_core.config import Settings
from mf_core.errors import ConfigInvalidError
from mf_core.media.execstep import (
    app_command,
    build_ctx,
    check_allowed,
    find_output,
    render_argv,
    render_str,
    split_cmd,
    uses_placeholder,
)
from mf_core.media.proc import run_streaming
from mf_core.schemas import PresetSpec


def _ctx(**over):
    base = {
        "app": "/usr/bin/iconv",
        "in_file": "/w/input.mp4",
        "out_file": "/w/output.mp4",
        "workdir": "/w",
        "url": "https://example.com/v",
        "params": {"name": "my file", "codec": "libx264"},
        "probe": {"duration": 12.5, "width": 1920},
        "input_cmd": ["-ss", "00:01:00"],
        "filters_cmd": ["-vf", "scale=1280:-2"],
        "output_cmd": ["-c:v", "libx264", "-crf", "20"],
    }
    return {**base, **over}


# ------------------------------- рендер argv -------------------------------
def test_template_from_the_task_full_form():
    """app <input_cmd> -i <in_file> <filters_cmd> <output_cmd> <out_file>."""
    tokens = split_cmd("{input_cmd} -i {in_file} {filters_cmd} {output_cmd} {out_file}")
    argv = render_argv(tokens, _ctx())
    assert argv == ["-ss", "00:01:00", "-i", "/w/input.mp4",
                    "-vf", "scale=1280:-2",
                    "-c:v", "libx264", "-crf", "20", "/w/output.mp4"]


def test_full_token_list_expands_to_many_argv():
    argv = render_argv(split_cmd("-i {in_file} {output_cmd} {out_file}"), _ctx())
    assert argv == ["-i", "/w/input.mp4", "-c:v", "libx264", "-crf", "20", "/w/output.mp4"]


def test_embedded_substitution_stays_single_token():
    """Значение с пробелами НЕ разбивает аргумент — shell не используется."""
    argv = render_argv(["/tmp/{params.name}.txt"], _ctx())
    assert argv == ["/tmp/my file.txt"]
    assert len(argv) == 1


def test_unknown_placeholder_is_config_error():
    with pytest.raises(ConfigInvalidError, match="неизвестный плейсхолдер"):
        render_argv(["{nope.x}"], _ctx())
    with pytest.raises(ConfigInvalidError):
        render_str("a{probe.missing}b", _ctx())


def test_split_cmd_string_and_list():
    assert split_cmd('-vf "eq=contrast=1.2:brightness=0.03"') == \
        ["-vf", "eq=contrast=1.2:brightness=0.03"]
    assert split_cmd(["-vf", "scale=1280:-2"]) == ["-vf", "scale=1280:-2"]


def test_uses_placeholder():
    assert uses_placeholder("-i {in_file} {out_file}", "out_file")
    assert not uses_placeholder("-i {in_file} /w/fixed.mp4", "out_file")
    assert uses_placeholder(["-o", "{workdir}/x"], "workdir")


# --------------------------- app / allowlist -------------------------------
def test_app_aliases_use_settings():
    s = Settings(ffmpeg_path="/opt/ffmpeg", ytdlp_path="/opt/yt-dlp")
    assert app_command("ffmpeg", s) == "/opt/ffmpeg"
    assert app_command("yt-dlp", s) == "/opt/yt-dlp"
    assert app_command("iconv", s) == "iconv"          # PATH-b search at execve


def test_check_allowed():
    check_allowed("/usr/bin/iconv", "")                 # пусто = всё можно
    check_allowed("/usr/bin/iconv", "ffmpeg, iconv")
    check_allowed("/usr/local/bin/ffmpeg", "/usr/local/bin/*")
    with pytest.raises(ConfigInvalidError, match="запрещён"):
        check_allowed("python3", "ffmpeg,iconv")


# ------------------------------ build_ctx ----------------------------------
def test_build_ctx_tokens(tmp_path: Path):
    class Step:
        input_cmd = ["-y"]
        filters_cmd: list[str] = []
        output_cmd: list[str] = []

    ctx = build_ctx(step=Step(), settings=Settings(), binary="/usr/bin/ffmpeg",
                    in_file="/w/movie.mkv", out_file=tmp_path / "o.mp4",
                    workdir=tmp_path, url=None, params={"x": 1},
                    probe={"duration": 5.0}, meta={"title": "T"},
                    preset_name="p", job_id="j1")
    argv = render_argv(split_cmd("{input_cmd} -i {in_file} {probe.duration} "
                                 "{meta.title} {params.x} {app} {workdir} {out_file} "
                                 "{yyyy}"), ctx)
    assert argv[:2] == ["-y", "-i"]
    assert argv[2] == "/w/movie.mkv"
    assert argv[3] == "5.0" and argv[4] == "T" and argv[5] == "1"
    assert len(argv) == 10 and argv[9].isdigit() and len(argv[9]) == 4   # {yyyy}
    assert argv[8] == str(tmp_path / "o.mp4")
    assert argv[6] == "/usr/bin/ffmpeg" and argv[7] == str(tmp_path)


# ------------------------------ find_output --------------------------------
def test_find_output_prefers_stdout_then_out_file_then_glob(tmp_path: Path):
    started = time.time()
    (tmp_path / "out.mp4").write_bytes(b"x" * 10)
    (tmp_path / "meta.json").write_text("{}")
    (tmp_path / "old.log").touch()                    # создан до старта
    import os
    os.utime(tmp_path / "old.log", (started - 100, started - 100))

    p = find_output(workdir=tmp_path, out_file=tmp_path / "out.mp4",
                    stdout_file=None, used_out_file=True, out_glob=None,
                    started_wall=started)
    assert p == tmp_path / "out.mp4"
    p = find_output(workdir=tmp_path, out_file=tmp_path / "out.mp4",
                    stdout_file=None, used_out_file=False, out_glob="*.json",
                    started_wall=started)
    assert p == tmp_path / "meta.json"
    p = find_output(workdir=tmp_path, out_file=tmp_path / "nope.mp4",
                    stdout_file=None, used_out_file=True, out_glob=None,
                    started_wall=started)
    assert p is None


# -------------------------------- схема ------------------------------------
def _spec(steps, **over):
    return PresetSpec.model_validate({"name": "t", "steps": steps, **over})


def test_preset_accepts_exec_steps_chain():
    spec = _spec([
        {"id": "acquire"},
        {"id": "exec:cut", "app": "ffmpeg",
         "cmd": "{input_cmd} -i {in_file} {filters_cmd} {output_cmd} {out_file}",
         "input_cmd": ["-ss", "00:01:00"], "output_cmd": ["-c", "copy"],
         "out_ext": "mp4"},
        {"id": "exec:conv", "app": "iconv",
         "cmd": "-f CP1251 -t UTF-8 {in_file}", "stdout_file": "conv.txt"},
        {"id": "publish", "storage": "s3", "path": "{yyyy}/{asset.stem}"},
    ])
    assert [s.id for s in spec.steps][-1] == "publish"
    assert spec.steps[1].cmd.startswith("{input_cmd}")


def test_preset_exec_validation_errors():
    with pytest.raises(Exception, match="cmd"):
        _spec([{"id": "exec", "app": "ffmpeg"}])                    # нет cmd
    with pytest.raises(Exception, match="суффикс"):
        _spec([{"id": "transcode:hd", "video": {}}])                # суффикс не у exec
    with pytest.raises(Exception, match="неизвестный шаг"):
        _spec([{"id": "exec rm -rf", "cmd": "x"}])
    with pytest.raises(Exception, match="имя файла"):
        _spec([{"id": "exec:a", "cmd": "x", "out_name": "../evil"}])


def test_publish_now_ok_with_only_exec_steps():
    spec = _spec([
        {"id": "acquire"},
        {"id": "exec", "cmd": "gzip -c {in_file} > /dev/null; true"},
        {"id": "publish", "storage": "s", "path": "p"},
    ])
    assert len(spec.steps) == 3


# ---------------------------- раннер (proc.py) ------------------------------
async def test_run_streaming_stdout_file_and_env(tmp_path):
    out = tmp_path / "res.txt"
    seen: list[tuple[str, str]] = []
    res = await run_streaming(
        ["sh", "-c", 'printf "%s\\n" "$GREETING" >&2; echo hello-stdout'],
        stdout_file=str(out), on_log=lambda s_, l_: seen.append((s_, l_)), env={"GREETING": "hi"})
    assert res.returncode == 0
    assert out.read_text() == "hello-stdout\n"       # stdout — бинарно в файл
    assert ("stderr", "hi") in seen                  # env дошёл до процесса, stderr — в лог


# ------------------------- хендлер целиком (e2e-lite) -----------------------
class _FakeCtx:
    """Минимальный duck-type JobContext без БД (handler трогает только поле/методы)."""
    def __init__(self, workdir, step, **over):
        import asyncio as _a
        from types import SimpleNamespace

        from mf_core.schemas import PresetSpec
        self.workdir, self.s = workdir, Settings()
        self.spec = PresetSpec(name="t", steps=[step])
        self.job = SimpleNamespace(params=over.get("params", {}), id="j-1")
        self.input = over.get("input")
        self.info, self.yt_info, self.metrics, self.outputs = None, {}, {}, {}
        self.cancel = _a.Event()
        self.cmdlines: list = []
    def check_cancel(self): pass
    def log(self, *a, **k): pass
    def log_cb(self, tool): return None
    async def set_cmdline(self, cmd): self.cmdlines.append(cmd)
    def on_progress(self, p): pass


async def test_exec_handler_iconv(tmp_path):
    import shutil
    if shutil.which("iconv") is None:
        pytest.skip("iconv нет в системе")
    from mf_core.schemas import StepSpec
    from worker.steps import exec_cmd

    src = tmp_path / "cp1251.txt"
    src.write_bytes("Привет, мир".encode("cp1251"))
    step = StepSpec(id="exec:conv", app="iconv",
                    cmd="-f CP1251 -t UTF-8 {in_file}", stdout_file="out.txt")
    ctx = _FakeCtx(tmp_path / "wd", step, input=str(src))
    (tmp_path / "wd").mkdir()

    res = await exec_cmd(step, ctx)
    assert res["tool"] == "iconv" and res["rc"] == 0
    assert Path(res["path"]).read_text(encoding="utf-8") == "Привет, мир"
    assert ctx.cmdlines and ctx.cmdlines[0][0].endswith("iconv")


async def test_exec_handler_nonzero_rc_and_missing_output(tmp_path):
    from mf_core.errors import ExecFailedError
    from mf_core.schemas import StepSpec
    from worker.steps import exec_cmd

    step = StepSpec(id="exec:f", cmd="false")
    ctx = _FakeCtx(tmp_path, step)
    (tmp_path / "wd").mkdir(exist_ok=True)
    with pytest.raises(ExecFailedError):
        await exec_cmd(step, ctx)

    # rc=0, но обещанного {out_file} нет → тоже ошибка, а не пустой publish
    step2 = StepSpec(id="exec:g", cmd="true {out_file}")
    ctx2 = _FakeCtx(tmp_path, step2)
    with pytest.raises(ExecFailedError, match="не создала"):
        await exec_cmd(step2, ctx2)
