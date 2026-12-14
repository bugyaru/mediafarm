"""Единая таблица прав ui.permissions.PERMS — единственный источник истины для
guard'ов роутов (require_perm) и отрисовки (can() в шаблонах).
Тесты страхуют от «забытой» кнопки: любое can('x')/require_perm('x') обязан быть
в PERMS, а семантика viewer/operator/admin — неизменной."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from ui.permissions import PERMS, ROLE_RANK, has_perm

UI = Path(__file__).resolve().parents[2] / "services" / "ui" / "ui"


class _U:
    def __init__(self, role):
        self.role, self.is_active = role, True


@pytest.mark.parametrize("role", sorted(ROLE_RANK))
def test_perms_values_are_roles(role):
    assert PERMS and all(p in ROLE_RANK for p in PERMS.values())


def test_role_matrix():
    # viewer — только чтение страниц
    for perm, need in PERMS.items():
        for role in ROLE_RANK:
            assert has_perm(_U(role), perm) == (ROLE_RANK[role] >= ROLE_RANK[need]), (perm, role)
    assert has_perm(None, "page.jobs") is False
    u = _U("admin"); u.is_active = False
    assert has_perm(u, "page.jobs") is False          # деактивированный — никто
    assert has_perm(_U("ghost"), "page.jobs") is False  # неизвестная роль


def test_pages_and_buttons_visible_only_with_perm():
    # точечная семантика, обратная к «страницы и кнопки — только разрешённые»
    viewer, op, admin = _U("viewer"), _U("operator"), _U("admin")
    for deny in ("user.manage", "worker.remove", "folder.delete", "preset.delete",
                 "schedule.delete", "storage.delete", "preset.seed"):
        assert not has_perm(op, deny) and has_perm(admin, deny), deny
    for op_only in ("job.create", "folder.manage", "preset.manage", "asset.enqueue",
                    "asset.delete", "storage.manage", "worker.drain"):
        assert not has_perm(viewer, op_only) and has_perm(op, op_only), op_only
    for pages in ("page.jobs", "page.assets", "page.workers"):
        assert has_perm(viewer, pages)
    assert not has_perm(viewer, "page.users") and has_perm(admin, "page.users")


def test_all_template_can_calls_are_known_perms():
    used: set[str] = set()
    for f in (UI / "templates").rglob("*.html"):
        used |= set(re.findall(r"\bcan\(\s*'([\w.]+)'", f.read_text()))
    unknown = used - set(PERMS)
    assert not unknown, f"шаблоны зовут can() для прав вне PERMS: {sorted(unknown)}"
    assert used, "не найдено ни одного can() — возможно, сломался паттерн сканера"


def test_all_route_require_perm_are_known_perms():
    used: set[str] = set()
    for f in (UI / "routes").rglob("*.py"):
        used |= set(re.findall(r'require_perm\("([\w.]+)"\)', f.read_text()))
    unknown = used - set(PERMS)
    assert not unknown, f"роуты guards с правами вне PERMS: {sorted(unknown)}"
    # nav-страницы защищены своим page.*, а админ-страница /users — правом user.manage
    assert {"page.jobs", "page.assets", "user.manage"} <= used
