"""Очистка обработанных ассетов.

Правила (задание пользователя):
- «удаление из реестра» — только если по ассету есть успешно выполненная задача;
- «удаление из хранилища» — только если уже произошло удаление из реестра;
- чекбоксы папки имеют приоритет над чекбоксами пресета; NULL в папке = наследовать.

Кандидат берётся последним успешной задачей этого ассета: её снапшот `spec`
содержит флаги пресета на момент запуска (менять «исторический» пресет задним
числом неэффективно — решение принимается по факту запуска).
"""
from __future__ import annotations

import json

from sqlalchemy import text

from mf_core.config import Settings
from mf_core.errors import ConfigInvalidError
from mf_core.storage import StorageRegistry
from mf_core.telemetry import get_logger

log = get_logger("mf.cleanup")

# ассеты: есть succeeded-задача, нет незавершённых (queued/running/retry_scheduled)
SELECT_CANDIDATES = text("""
SELECT a.id, a.uri, j.spec
FROM asset a
JOIN LATERAL (
    SELECT spec FROM job
    WHERE job.asset_id = a.id AND job.state = 'succeeded'
    ORDER BY finished_at DESC NULLS LAST LIMIT 1
) j ON true
WHERE a.watch_folder_id = :wf
  AND NOT EXISTS (
      SELECT 1 FROM job q WHERE q.asset_id = a.id
        AND q.state IN ('queued', 'running', 'retry_scheduled')
  )
ORDER BY a.updated_at
LIMIT :limit
""")

DELETE_ASSET = text("DELETE FROM asset WHERE id = :i")  # job.asset_id -> SET NULL (FK)


def resolve_cleanup(wf: dict, spec: dict | None) -> tuple[bool, bool]:
    """(registry, storage) с приоритетом чекбоксов папки над пресетом.
    Хранилище удаляется только вместе с реестром — требование инварианта."""
    def pick(folder_val, key: str) -> bool:
        if folder_val is None:
            return bool((spec or {}).get(key, False))
        return bool(folder_val)

    registry = pick(wf.get("cleanup_registry"), "cleanup_registry")
    storage = registry and pick(wf.get("cleanup_storage"), "cleanup_storage")
    return registry, storage


def _spec_of(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}


async def cleanup_pass(wf: dict, registry: StorageRegistry, sf, settings: Settings,
                       limit: int = 50) -> int:
    """Один проход по ассетам папки. Возвращает число удалённых записей реестра."""
    # быстрый выход: если папка явно выключила обе опции, не дёргаем БД
    if wf.get("cleanup_registry") is False and wf.get("cleanup_storage") in (False, None):
        return 0

    async with sf() as sess:
        rows = (await sess.execute(
            SELECT_CANDIDATES, {"wf": wf["id"], "limit": limit}
        )).mappings().all()
    if not rows:
        return 0

    removed = 0
    for row in rows:
        spec = _spec_of(row["spec"])
        do_registry, do_storage = resolve_cleanup(wf, spec)
        if not do_registry:
            continue
        async with sf() as sess, sess.begin():
            res = await sess.execute(DELETE_ASSET, {"i": row["id"]})
        if not (res.rowcount or 0):
            continue  # гонка: запись уже удалена — не трогаем файл
        removed += 1
        log.info("asset_registry_removed", folder=wf["name"], uri=row["uri"])
        if not do_storage:
            continue
        # удаление из хранилища — только после состоявшегося удаления из реестра
        try:
            be, rel = registry.resolve(row["uri"])
        except ConfigInvalidError as e:
            log.warning("asset_file_unresolved", uri=row["uri"], error=str(e))
            continue
        if be.row.read_only:
            log.warning("asset_file_readonly_storage", uri=row["uri"],
                        storage=be.row.name)
            continue
        try:
            await be.delete(rel)
            log.info("asset_file_removed", uri=row["uri"], storage=be.row.name)
        except Exception as e:  # noqa: BLE001
            # запись реестра уже удалена — файл остаётся «сиротой», чинится руками
            log.warning("asset_file_delete_failed", uri=row["uri"], error=str(e))
    if removed:
        log.info("cleanup_pass_done", folder=wf["name"], removed=removed)
    return removed
