# MediaFarm — операционный runbook

Типовые операции: деплой/обновление, миграции, секреты, пользователи, задачи/очередь,
воркеры, хранилища, бэкапы/восстановление, диагностика инцидентов, ссылки на известные
ловушки. Команды — для docker-compose стека (`docker/docker-compose.yml`); отличия k8s —
[Deployment-Kubernetes.md](Deployment-Kubernetes.md).

## 0. Карта окружения (заполнить под себя)

| Что | Значение по умолчанию |
|---|---|
| UI | http://localhost:8080 |
| секреты compose | `docker/.env` (вне git, 600) |
| БД | контейнер `mediafarm-postgres-1`, user/db `mf` |
| S3 | MinIO `mediafarm-minio-1` (`mfadmin` из `.env`), консоль 9001 |
| данные | volume `pgdata`, `minio`, каталоги `docker/data/{in,out,tmp}` |
| логи контейнеров | `docker compose logs -f [--tail=200] [ui\|watcher\|worker-cpu]` |

## 1. Деплой / обновление

```bash
cd <repo>
git pull
# 1. зависимости (если менялись pyproject)
uv lock
# 2. vendor htmx/alpine (обычно не нужно)
bash scripts/vendor_assets.sh
# 3. образы: app-base + сервисы (слои media-base готовятся заранее — их build в скрипте закомментирован):
TAG=dev bash scripts/build_images.sh
#    или частями (быстрее) — см. раздел 1.1
# 4. поднятие (пересоздаст изменённые сервисы):
docker compose -f docker/docker-compose.yml up -d
# 5. проверка:
docker compose -f docker/docker-compose.yml ps            # все healthy/Up
curl -s localhost:8080/healthz                            # ok
docker exec mediafarm-postgres-1 psql -U mf -d mf -tAc "select version_num from alembic_version"
```

### 1.1 Частая пересборка одного сервиса (dev-цикл)

```bash
S=ui   # ui | watcher | worker
docker buildx use desktop-linux
docker buildx build --platform linux/amd64 --load \
  -t mediafarm/app-base:${S}-dev -f docker/app-base.Dockerfile --build-arg SERVICE=${S} .
if [ "$S" = worker ]; then
  docker buildx build --platform linux/amd64 --load -t mediafarm/worker:dev-cpu \
    -f docker/worker.Dockerfile --build-arg APP_BASE=mediafarm/app-base:worker-dev \
    --build-arg MEDIA_BASE=mediafarm/media-base:cpu-dev .
  SVC=worker-cpu
else
  docker buildx build --platform linux/amd64 --load -t mediafarm/${S}:dev \
    -f docker/${S}.Dockerfile --build-arg APP_BASE=mediafarm/app-base:${S}-dev .
  SVC=${S}
fi
docker compose -f docker/docker-compose.yml up -d --force-recreate ${SVC}
# proof-of-deploy — убедись, что новый код в контейнере:
docker exec mediafarm-${SVC}-1 grep -c "<маркер правки>" /app/services/${S}/... && echo OK
```

⚠ Если правки в `packages/mf-core` — пересобирать нужно app-base **всех** сервисов
(UI, watcher, worker) и контейнер `migrations` при изменении моделей.

## 2. Миграции БД (Alembic)

```bash
# применяются контейнером migrate автоматически при `up -d` (depends_on ... completed).
# вручную:
docker compose -f docker/docker-compose.yml up -d migrate
docker logs mediafarm-migrate-1 --tail=20
# текущая версия:
docker exec mediafarm-postgres-1 psql -U mf -d mf -tAc "select version_num from alembic_version"
# новая миграция (dev):
.venv/bin/alembic -c alembic.ini revision --autogenerate -m "описание"   # в каталоге migrations/
```

При откате версии приложения — даунгрейдить схему нельзя «автоматом»: проверь
`alembic history`. ⚠ Цепочка свёрнута к единственной ревизии `0001`: `alembic downgrade -1` удалит ВСЮ схему (downgrade = DROP всех таблиц) — для отката используйте старый образ приложения, совместимый с `0001`, а не downgrade.

## 3. Секреты и конфигурация

Все `MF_*` — [Configuration.md](Configuration.md). Локально — `docker/.env`
(`chmod 600`, gitignored). После изменения:

```bash
docker compose -f docker/docker-compose.yml up -d        # пересоздаст изменённые сервисы
# или целиком: docker compose ... up -d --force-recreate
```

### 3.1 Ротация секретов UI

```bash
cd docker && cp .env .env.bak
# 1) подпись сессий + internal-токен (смена ключа = разлогин всех сессий!)
{ echo "MF_UI_SECRET_KEY=$(openssl rand -base64 48 | tr '+/' '-_')"; \
  echo "MF_UI_INTERNAL_TOKEN=$(openssl rand -base64 24 | tr '+/' '-_')"; } > .env.new \
  && grep -v '^MF_UI_SECRET_KEY=\|^MF_UI_INTERNAL_TOKEN=' .env >> .env.new && mv .env.new .env
docker compose -f docker/docker-compose.yml up -d --force-recreate
docker compose ... ps   # worker'ы должны вернуть online в течение heartbeat_s (5 с)
```

- Placeholder-значения (`change-me…`, `internal-dev-token`, `admin-password-123`) **заблокированы
  валидатором** — сервис не стартует (fail-fast).
- Смена `MF_UI_INTERNAL_TOKEN` без рестарта worker'ов = 401 у worker→UI вызовов; рестарт
  пересоздаёт обоих — ок.
- Утечка хоста = ротация всех значений + проверка БД/задач; секреты, бывшие в коммитах, — «сгорели».

## 4. Пользователи и доступ

- Роли и что кому можно — [Security.md](Security.md) раздел 1.
- Смена пароля admin — через UI `/users`: создайте временного админа → войдите им → удалите/
  переименуйте старого. (Формы «сменить пароль» в UI нет — хэш аргон2 ставится только при создании.)
- **Пароль потерян** (есть доступ к хосту/контейнеру):

```bash
NEWPW=$(openssl rand -base64 18 | tr -d '=+/')
HASH=$(docker exec -e P="$NEWPW" mediafarm-ui-1 \
  python -c "from argon2 import PasswordHasher; import os; print(PasswordHasher().hash(os.environ['P']))")
docker exec mediafarm-postgres-1 psql -U mf -d mf -c \
  "UPDATE app_user SET password_hash='$HASH' WHERE username='admin' RETURNING username"
echo "new admin password: $NEWPW"   # сохранить в менеджер секретов
```

(при `is_active=false` сбрось в true; аналогично — смена пароля «навсегда» = удалить юзера и
создать заново с паролем.)

## 5. Очередь задач: диагностика и вмешательство

```bash
# сводка:
curl -s localhost:8080/api/v1/stats -b jar | jq .   # или docker logs mediafarm-ui-1 | grep leader
# глазами: /jobs?state=queued|running|failed, /workers, страница задачи + live-логи

# зависело running (lease): reaper сам вернёт в queued через ≤ lease_s+reaper_interval_s
# (state job.error.code='lease_expired'). Если worker жив, но задачу «не отпускает» — проверь
# MF_STALL_TIMEOUT_S и процесс ffmpeg внутри контейнера.

# пере-запуск зависшей/зацикленной очереди (admin-хак через UI: cancel; SQL — крайний случай):
docker exec mediafarm-postgres-1 psql -U mf -d mf -c \
 "UPDATE job SET state='failed', error=jsonb_build_object('class','infra','code','manual_stop','message','operator stop','retryable',false), lease_expires_at=NULL, updated_at=now()
  WHERE id='<uuid>' AND state IN ('running','queued') RETURNING id"

# массовый retry failed после починки причины: UI ← страница failed → «Повторить» (per-job),
# либо SQL (аккуратно, идемпотентно по attempts):
"UPDATE job SET state='queued', priority=200, updated_at=now() WHERE state='failed' AND error->>'class' IN ('config_invalid','source_invalid')"
```

## 6. Воркеры

- `/workers` — online/draining/offline + heartbeat; actions: **Drain** (перед обслуживанием —
  доделывает текущие, новых не берёт), **Удалить офлайн-записи** (чистит пересозданные
  контейнеры/призрачные id).
- Плановое обновление образа: Drain → подождать `docker compose ps` (worker idle) → пересборка/
  `up -d --force-recreate worker-cpu`. Не-drained kill: lease истечёт (~60 с), задача уйдёт в
  повтор автоматически.
- GPU: `nvidia-smi` внутри контейнера; в логе старта worker'а — определённые caps (NVENC);
  при `gpuSlots>0` но отсутствии NVENC в транскоде — fallback_to_cpu срабатывает по спеку.

## 7. Хранилища и папки

- Кнопка **Тест** — самый быстрый диагноз (latency, ошибка, подсказка). Ручной вариант:
  UI `/storages` → правка `secret_ref`/`base_uri` → Тест → готово.
- Файлы «не появляются» в `/assets`: чек-лист — папка `enabled`; include/exclude glob;
  stability_s/ready_marker (файл «дозревает» `MF_WATCHER_STABILITY_TTL_S`); лимит
  `max_entries`/backlog; права на чтение (секрет); второй watcher-узел держит lock
  (`lock_retry_s`); ошибки — в логе watcher'а.
- `publish` в S3: `options.endpoint` (для MinIO — `http://minio:9000` внутри docker-сети!),
  `verify_tls:false`, секреты `env:out_s3`.
- Архивирование (`archive_mode`) — смотри период `MF_WATCHER_ARCHIVE_INTERVAL_S` и права на
  move в `archive_path`.

## 8. Бэкап и восстановление

```bash
# PostgreSQL (логический, простой вариант для локального стека):
docker exec mediafarm-postgres-1 pg_dump -U mf -Fc -f /tmp/mf.dump && \
docker cp mediafarm-postgres-1:/tmp/mf.dump ./backup/mf-$(date +%F).dump
# физический: остановить стек и бэкапнуть volume `pgdata`.
# восстановление:
docker cp ./backup/mf-YYYY-MM-DD.dump mediafarm-postgres-1:/tmp/mf.dump
docker exec mediafarm-postgres-1 pg_restore -U mf -d mf --clean --if-exists /tmp/mf.dump

# MinIO (mc с хоста):
mc mirror --overwrite local/minio ./backup/minio-$(date +%F)     # или volume minio
# входные каталоги ./docker/data/in — это хост-каталоги: бэкап по своему регламенту.
```

Регулярность: минимум раз в сутки dump + объект-сторедж, если данные не ре-генерируемы.
Миграции применяются до замены образов приложений (container `migrate` ждёт `depends_on`).

## 9. Диагностика типовых инцидентов

| Симптом | Первые шаги |
|---|---|
| UI 502/500 после обновления | `docker logs mediafarm-ui-1` — тексты валидаторов секретов; применить раздел 3.1 |
| «unhealthy» worker-cpu в `ps`, но всё работает | ложный cold-start healthcheck под QEMU на Mac — таймаут в compose (25 с) уже задан; пересоздать: `up -d --force-recreate worker-cpu`; проверить `docker inspect -f '{{.Config.Healthcheck.Timeout}}' mediafarm-worker-cpu-1` |
| задачи горят `queued` вечно | воркеры offline? (heartbeat_s=5, reaper вернёт lease); свободны слоты; scratch min free; `docker logs mediafarm-worker-cpu-1` |
| много `failed` после правки пресета | страница задачи → error.class/code → логи шага; retry после фикса (раздел 5) |
| ассеты «пропадают»/не создаются | раздел 7, чек-лист папок; unique uri (повторный скан — не дубль, а «уже есть») |
| UI тормозит список /assets | фильтры (`state`, `q`, даты) + лимит 200; bulk-выборки через фильтры |
| API отдаёт 403 CSRF | заголовок `X-CSRF-Token` из `<body hx-headers>` актуальной страницы (API.md, раздел 1) |
| worker'ы 401 на /internal | токен в `.env` ≠ в контейнерах worker'ов: `up -d --force-recreate` |
| БД «не пускает» после рестарта | `docker logs mediafarm-postgres-1`; volume `pgdata` на месте; не поднимай два стека на одном порту 5432 |

## 10. Известные тестовые грабли (dev)

- `pytest tests/unit` — текущий baseline: **7 failures / 129 passed** (предсуществующие:
  `test_hwaccel::test_parsers`, `test_media_args::{test_fit_modes,test_golden_cuda_command}`,
  `test_presets::{test_ffmbc_builtin_has_no_gpu,test_overrides_merge_deep}`,
  `test_storage_local::{test_list_stat_recursive,test_download_resume}`) — не считаются регрессом,
  пока список не меняется.
- Интеграционные тесты требуют docker-стека (`migrated_db` fixture) и/или образов (`docker info`).
- `make e2e` — полный прогон на чистом стеке (поднимает/роняет volumes!).
- Playwright в этом окружении: chromium не ставится на macOS 13 arm64 — используй
  `channel="chrome"` (системный Chrome).
- Правки, влияющие на схему (`models.py`) — обязательна alembic-миграция, иначе migrate упадёт.

## 11. Эскалация / референсы

[Architecture.md](Architecture.md) · [Configuration.md](Configuration.md) ·
[API.md](API.md) · [Security.md](Security.md) · [Storages.md](Storages.md) ·
[Presets.md](Presets.md) · [Deployment-Docker.md](Deployment-Docker.md) ·
[Deployment-Kubernetes.md](Deployment-Kubernetes.md) · [UI.md](UI.md)
