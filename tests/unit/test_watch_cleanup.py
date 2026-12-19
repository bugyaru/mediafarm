"""Очистка ассетов: приоритет папки над пресетом и инвариант «реестр → файл»."""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "services" / "watcher"))

from watcher.cleanup import resolve_cleanup  # noqa: E402


def spec(reg=False, sto=False):
    return {"cleanup_registry": reg, "cleanup_storage": sto}


def test_defaults_off():
    assert resolve_cleanup({}, {}) == (False, False)


def test_preset_flags_used_when_folder_inherits():
    wf = {"cleanup_registry": None, "cleanup_storage": None}
    assert resolve_cleanup(wf, spec(True, False)) == (True, False)
    assert resolve_cleanup(wf, spec(True, True)) == (True, True)


def test_folder_enables_over_disabled_preset():
    wf = {"cleanup_registry": True, "cleanup_storage": True}
    assert resolve_cleanup(wf, spec(False, False)) == (True, True)


def test_folder_disables_over_enabled_preset():
    wf = {"cleanup_registry": False, "cleanup_storage": False}
    assert resolve_cleanup(wf, spec(True, True)) == (False, False)


def test_storage_never_without_registry():
    # включили только «хранилище» (папка), реестр выключен пресетом — файл не трогаем
    wf = {"cleanup_registry": None, "cleanup_storage": True}
    assert resolve_cleanup(wf, spec(False, False)) == (False, False)
    # папка включила хранилище, реестр включил пресет — работают оба
    wf = {"cleanup_registry": None, "cleanup_storage": True}
    assert resolve_cleanup(wf, spec(True, False)) == (True, True)


def test_missing_spec_is_safe():
    wf = {"cleanup_registry": True}
    assert resolve_cleanup(wf, None) == (True, False)
