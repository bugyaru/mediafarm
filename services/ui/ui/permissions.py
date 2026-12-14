"""Единая таблица прав MediaFarm UI.

Один источник истины и для серверных guard'ов (require_perm), и для отрисовки
(nav-ссылки и кнопки в шаблонах через can('<perm>')). Кнопка/страница, которой
нет в PERMS, не может быть «забыта» — тест проверяет покрытие шаблонов.

role-иерархия: viewer(0) < operator(1) < admin(2).
"""
from __future__ import annotations

ROLE_RANK = {"viewer": 0, "operator": 1, "admin": 2}

# perm -> минимальная роль
PERMS: dict[str, str] = {
    # страницы (вид nav-ссылки + доступ к GET-роуту)
    "page.dashboard":        "viewer",
    "page.jobs":             "viewer",
    "page.assets":           "viewer",
    "page.workers":          "viewer",
    "page.storages":         "viewer",
    "page.folders":          "viewer",
    "page.presets":          "viewer",
    "page.schedules":        "viewer",
    "page.users":            "admin",
    # задачи
    "job.create":            "operator",
    "job.cancel":            "operator",
    "job.retry":             "operator",
    # ассеты
    "asset.enqueue":         "operator",   # bulk «→ В задачи» / «Только probe»
    "asset.delete":          "operator",   # bulk «Удалить выбранные» (реестр, не файлы)
    # хранилища
    "storage.manage":        "operator",   # create/edit/toggle/test
    "storage.delete":        "admin",
    # конфигурация pipeline
    "folder.manage":         "operator",
    "folder.delete":         "admin",
    "preset.manage":         "operator",
    "preset.seed":           "admin",
    "preset.delete":         "admin",
    "schedule.manage":       "operator",
    "schedule.delete":       "admin",
    # воркеры
    "worker.drain":          "operator",
    "worker.remove":         "admin",
    # пользователи
    "user.manage":           "admin",
}


def has_perm(user, perm: str) -> bool:
    """Есть ли у пользователя право (user — AppUser|None; неактивный = нет)."""
    if user is None or not getattr(user, "is_active", False) or perm not in PERMS:
        return False
    return ROLE_RANK.get(user.role, -1) >= ROLE_RANK[PERMS[perm]]
