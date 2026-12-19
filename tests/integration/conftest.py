"""Общие фикстуры интеграционных тестов."""
from __future__ import annotations

import shutil

import pytest
from mf_core.config import get_settings, reset_settings_cache


@pytest.fixture(autouse=True)
def _binaries_from_path(monkeypatch):
    """Дефолты /usr/local/bin/{ffmpeg,ffprobe} — пути образа воркера; на хосте
    (macOS/CI без контейнера) их может не быть — берём бинарники из PATH.
    В проде env задаётся compose'ом, поведение не меняется."""
    changed = False
    for var, attr, exe in (("MF_FFMPEG_PATH", "ffmpeg_path", "ffmpeg"),
                           ("MF_FFPROBE_PATH", "ffprobe_path", "ffprobe")):
        if not shutil.which(getattr(get_settings(), attr)):
            w = shutil.which(exe)
            if w:
                monkeypatch.setenv(var, w)
                changed = True
    if changed:
        reset_settings_cache()
    yield
    if changed:
        reset_settings_cache()
