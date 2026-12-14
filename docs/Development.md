# Разработка MediaFarm

## 1. Окружение

Требования: **Python 3.12**, [uv](https://docs.astral.sh/uv/), Docker Desktop (buildx, compose v2),
`make` (опционально). На Apple Silicon вся сборка образов идёт под `linux/amd64` (QEMU) — закладывай
минуты на cold-этапы.

```bash
git clone <repo> && cd mediafarm
uv sync                    # workspace: mf-core + services (ui|watcher|worker) с dev-группами
uv run pytest tests/unit -q
# линты/типы (конфиг в pyproject.toml):
uv run ruff check .
uv run mypy packages services 2>/dev/null || true   # строгость — по pyproject [tool.mypy]
```

Локальный запуск сервиса без Docker (нужны внешние Postgres/MinIO и `MF_*` в окружении):

```bash
export $(grep -v '^#' docker/.env | xargs)   # секреты/пароли из .env
export MF_DB_DSN=postgresql+asyncpg://mf:***@localhost:5432/mf
uv run python -m ui        # services/ui/ui/__main__.py (uvicorn, MF_UI_HOST/PORT)
uv run python -m watcher
MF_ROLE=worker uv run python -m worker
```

## 2. Структура репозитория

```
packages/mf-core/       общая библиотека (settings, models, queue, storage, media, parsers, secrets, telemetry, errors)
  mf_core/config.py     ВСЕ env-настройки (префикс MF_) + валидаторы секретов
  mf_core/models.py     13 SQLAlchemy-таблиц (см. Architecture.md раздел 3)
  mf_core/queue.py      SQL очереди: claim/heartbeat/release/reaper/stats
  mf_core/storage/      бэкенды local|nfs|smb|s3|ftp, registry, шаблоны путей
  mf_core/media/        presets/specs (валидация), args построения, probe, hwaccel, ffmbc
services/ui/            FastAPI: pages/api/internal/ws routers, scheduler (control plane),
                        security (sessions/CSRF), templates/ + static/ (vendored htmx/alpine)
services/watcher/       scanner, stability, emitter, notify, archiver, metrics
services/worker/        main (claim loop), pipeline, steps (acquire…exec…), slots, caps, egress,
                        scratch, logsink, healthcheck, drain
migrations/             alembic (env.py + versions/), конфиг alembic.ini в корне
docker/                 Dockerfile'ы (app-base→media-base→services, migrations) + compose + .env
deploy/helm/mediafarm/  чарт K8s (values.yaml, templates)
scripts/                build_images.sh · vendor_assets.sh · e2e_compose.sh
tests/                  unit · integration (docker/БД) · golden (эталонные ffmpeg-команды)
docs/                   документация (индекс — docs/README.md)
Makefile                images / compose-up|down|logs / e2e / vendor / helm-lint|template
pyproject.toml          uv-workspace, dev-зависимости, [tool.pytest|ruff|mypy]
```

## 3. Рабочий цикл изменений

1. **Ветка** от `main`; коммиты на русском, императивом (`fix: …`, `docs: …`, `feat: …`).
2. Правка моделей (`mf_core/models.py`) ⇒ **новая alembic-миграция**:
   `alembic -c alembic.ini revision --autogenerate -m "что"` (в dev — через контейнер миграций).
   История свёрнута в один `0001_initial` (до релиза); дальше — инкрементальные ревизии от него.
   Если снова нужно свернуть (dev-БД допускают): заменить chain одним файлом конечного состояния
   и на существующих БД выполнить `alembic stamp head`, схему сверить `pg_dump --schema-only`
   со свежепрогнанной.
3. Правка настроек ⇒ обнови [docs/Configuration.md](Configuration.md) (таблица MF_*).
4. Тесты: `pytest tests/unit` (baseline 7F/122P — см. RUNBOOK раздел 10, не добавляй новых падений);
   интеграция требует docker-стека; для медиа-логики есть golden-тесты ffmpeg-строк.
5. UI-фичи проверяй в браузере + Playwright (chromium недоступен на macOS13/arm64 →
   `launch(channel="chrome")`).
6. Не забудь `docker compose ... up -d --force-recreate <svc>` после пересборки образа и
   **proof-of-deploy** (grep маркера в контейнере).

## 4. Сборка образов вручную (конвейер)

```bash
uv lock                       # 0) зафиксировать зависимости
docker buildx use desktop-linux   # builder должен смотреть в локальный docker
# 1) app-base (python 3.12 + uv sync --package <svc>; кэш uv через --mount=type=cache)
docker buildx build --platform linux/amd64 --load -t mediafarm/app-base:ui-dev \
  -f docker/app-base.Dockerfile --build-arg SERVICE=ui .
docker buildx build --platform linux/amd64 --load -t mediafarm/app-base:watcher-dev \
  -f docker/app-base.Dockerfile --build-arg SERVICE=watcher .
docker buildx build --platform linux/amd64 --load -t mediafarm/app-base:worker-dev \
  -f docker/app-base.Dockerfile --build-arg SERVICE=worker .
# 2) media-base (ffmpeg/ffmbc/yt-dlp; редкая пересборка)
docker buildx build --platform linux/amd64 --load -t mediafarm/media-base:cpu-dev \
  -f docker/media-base.Dockerfile --target cpu --build-arg INSTALL_FFMBC=1 .
docker buildx build --platform linux/amd64 --load -t mediafarm/media-base:cuda-dev \
  -f docker/media-base.Dockerfile --target cuda --build-arg INSTALL_FFMBC=1 .
# 3) сервисы + миграции
docker buildx build --platform linux/amd64 --load -t mediafarm/ui:dev \
  -f docker/ui.Dockerfile --build-arg APP_BASE=mediafarm/app-base:ui-dev .
docker buildx build --platform linux/amd64 --load -t mediafarm/watcher:dev \
  -f docker/watcher.Dockerfile --build-arg APP_BASE=mediafarm/app-base:watcher-dev .
docker buildx build --platform linux/amd64 --load -t mediafarm/worker:dev-cpu \
  -f docker/worker.Dockerfile --build-arg APP_BASE=mediafarm/app-base:worker-dev \
  --build-arg MEDIA_BASE=mediafarm/media-base:cpu-dev .
docker buildx build --platform linux/amd64 --load -t mediafarm/worker:dev-cuda \
  -f docker/worker.Dockerfile --build-arg APP_BASE=mediafarm/app-base:worker-dev \
  --build-arg MEDIA_BASE=mediafarm/media-base:cuda-dev .
docker buildx build --platform linux/amd64 --load -t mediafarm/migrations:dev \
  -f docker/migrations.Dockerfile .
```

Одним махом: `bash scripts/build_images.sh` (или `make images`). Типовые сбои (DNS uv, «старый
образ», QEMU-таймауты) — [Deployment-Docker.md](Deployment-Docker.md) раздел 6.

## 5. Тесты

```bash
uv run pytest tests/unit -q                       # быстрые, без docker (кроме docker-гейтов)
uv run pytest tests/integration -q                # нужен docker (fixtures проверяют docker info)
uv run pytest tests/unit/test_presets.py -k exec  # шаг exec + allowlist
make e2e                                          # полный сквозной сценарий на чистом стеке
```

Принято: новые фичи UI прикрывать http-тестом против реального стека (см. integration), либо
Playwright-скриптом вручную (channel=chrome). Golden (tests/golden) — эталонные argv ffmpeg для
спеков; меняй осознанно.

## 6. Соглашения

- **Секреты никогда не печатаем в чат/логи/коммиты**; конфиг-примеры в доках — только
  placeholder'ы, которые сам валидатор блокирует (намеренно: «скопируй и работай» = дыра).
- Коммит-сообщения и доки — на русском; код/идентификаторы — на английском.
- Изменения в очередных SQL/моделях — ревью на совместимость со SKIP LOCKED/lease (docs/Architecture.md).
- Любые правки compose/секретов — проверять `docker compose -f docker/docker-compose.yml config --quiet`
  после автоматических правок (редакторы чата/инструменты могут резать `${VAR:?}`).
- `docs/PRESETSx.md` — личный черновик, в git не коммитить.

## 7. Релизный чек-лист (docker-образы → прод)

1. `uv lock` закоммичен (иначе сборки с `uv sync --frozen` отваливаются на mismatch);
2. образы собраны и запушены в registry (`image.registry`/`tag` для helm);
3. миграции применятся на старте (Job migrate / контейнер) — проверь `alembic history` на откат;
4. секреты прод-окружения новые (не из compose-примеров) — валидаторы их и так не пропустят;
5. smoke: `/healthz`, `/readyz`, логин, создать probe-задачу → succeeded.

## 8. Куда смотреть

[docs/README.md](README.md) — индекс · [Architecture.md](Architecture.md) ·
[Configuration.md](Configuration.md) · [Deployment-Docker.md](Deployment-Docker.md) ·
[API.md](API.md) · [Security.md](Security.md) · [RUNBOOK.md](RUNBOOK.md)
