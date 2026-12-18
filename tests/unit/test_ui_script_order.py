"""Регресс: Alpine стартует сразу после загрузки (defer + readyState=interactive →
queueMicrotask(start)), поэтому любые скрипты, определяющие x-data-функции, обязаны
стоять в <head> ДО vendored alpine. Иначе начальные Alpine-компоненты страниц
гидрируются с ReferenceError и остаются «мёртвыми» (symptom: конструктор пресетов
не открывался до клика через htmx-swap)."""
from pathlib import Path

TPL = Path(__file__).resolve().parents[2] / "services" / "ui" / "ui" / "templates"
STATIC = Path(__file__).resolve().parents[2] / "services" / "ui" / "ui" / "static"


def test_block_head_before_vendor_alpine_in_base():
    base = TPL.joinpath("base.html").read_text(encoding="utf-8")
    head_pos = base.index("{% block head %}")
    alpine_pos = base.index("alpine.min.js")
    assert head_pos < alpine_pos, (
        "block head должен рендериться до vendored Alpine: скрипты из block head "
        "(x-data-функции) обязаны выполняться раньше авто-старта Alpine"
    )


def test_presets_page_declares_builder_script_via_head_block():
    presets = TPL.joinpath("presets.html").read_text(encoding="utf-8")
    assert "preset-builder.js" in presets
    head_block = presets.split("{% block head %}", 1)[1].split("{% endblock %}", 1)[0]
    assert "preset-builder.js" in head_block, "конструктор грузится через block head (до Alpine)"


def test_builder_partial_and_assets_present():
    assert TPL.joinpath("_preset_builder.html").exists()
    assert STATIC.joinpath("preset-builder.js").exists()
    assert STATIC.joinpath("preset-builder.css").exists()
    js = STATIC.joinpath("preset-builder.js").read_text(encoding="utf-8")
    assert "function presetBuilder" in js
