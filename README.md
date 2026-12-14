# MediaFarm

Медиа-ферма: наблюдает за входящими хранилищами (SMB / NFS / S3 / FTP / локальные каталоги),
строит задачи (транскод, захват потока, probe) и раздаёт их GPU/CPU-воркерам с ffmpeg/ffmbc/yt-dlp.
Управление — веб-UI (FastAPI + Jinja + htmx/Alpine), REST API и живые логи через WebSocket.

## Архитектура (в двух абзацах)

PostgreSQL — единственное состояние системы: очередь задач (`FOR UPDATE SKIP LOCKED` + аренда (lease)
+ reaper), реестр ассетов, хранилища/секреты, пресеты, расписания, воркеры, логи, аудит.
**UI** — control plane: выбирает лидирующую реплику через advisory lock, крутит APScheduler
(reaper / синхронизация расписаний / retention), раздаёт UI/API/WS и использует LISTEN/NOTIFY для
живой доставки событий. **Watcher** сканирует папки (inotify + поллинг, критерии «зрелости» файлов)
и создаёт ассеты + авто-задачи. **Worker** забирает задачи (lease, heartbeat, прогресс), исполняет
pipeline шагов пресета (`acquire → probe → transcode/capture/exec → verify → publish → …`) и
стримит построчные логи инструментов в БД.

Подробно: [docs/Architecture.md](docs/Architecture.md)

## Быстрый старт (локально, Docker)

```bash
# 1. секреты стека (файл вне git)
cat > docker/.env <<EOF
MF_UI_SECRET_KEY=$(openssl rand -base64 48 | tr '+/' '-_')
MF_UI_BOOTSTRAP_PASSWORD=$(openssl rand -base64 18 | tr -d '=+/')
MF_UI_INTERNAL_TOKEN=$(openssl rand -base64 24 | tr '+/' '-_')
S3_ACCESS_KEY=mfadmin
S3_SECRET_KEY=$(openssl rand -base64 14 | tr -d '=+/')
# compose использует строгую подстановку \${SMB_USER:?…} — значения обязаны быть непустыми;
# без SMB-шар можно оставить заглушки
SMB_USER=smbguest
SMB_PASSWORD=smb-placeholder
EOF
chmod 600 docker/.env

# 2. подъём: compose ссылается на публичные образы ghcr.io/bugyaru/*:latest;
#    локальная пересборка — bash scripts/build_images.sh (или `make compose-up`)
docker compose -f docker/docker-compose.yml pull
docker compose -f docker/docker-compose.yml up -d
```

Открыть **http://localhost:8080** — логин `admin`, пароль из `docker/.env`
(`MF_UI_BOOTSTRAP_PASSWORD`). Пошагово и со всеми нюансами (пересборка, QEMU-ловушки, бэкапы):
[docs/Deployment-Docker.md](docs/Deployment-Docker.md).

## Доступные команды (`make`)

| Цель | Что делает |
|---|---|
| `make images` | собрать app-base и образы сервисов (linux/amd64; слои media-base готовятся отдельно — см. комментарии в `scripts/build_images.sh`) |
| `make compose-up` / `compose-down` / `compose-logs` | цикл локального стека |
| `make e2e` | полный сквозной тест на чистом стеке (`scripts/e2e_compose.sh`) |
| `make vendor` | переобновить vendored htmx/Alpine в `services/ui/ui/static/vendor/` |
| `make helm-lint` / `helm-template` | проверка чарта Kubernetes (`deploy/helm/mediafarm`) |

## Документация

| Документ | Для кого / о чём |
|---|---|
| [docs/README.md](docs/README.md) | **индекс документации**, порядок чтения |
| [docs/UI.md](docs/UI.md) | пользователь веб-интерфейса: все страницы, фильтры, сценарии |
| [docs/Architecture.md](docs/Architecture.md) | как устроены сервисы, очередь, жизненный цикл задачи |
| [docs/Configuration.md](docs/Configuration.md) | все переменные окружения `MF_*`, секреты, валидаторы |
| [docs/Deployment-Docker.md](docs/Deployment-Docker.md) | локальный docker-стек: сборка, обновление, диагностика |
| [docs/Deployment-Kubernetes.md](docs/Deployment-Kubernetes.md) | helm-чарт: values, секреты, KEDA, GPU |
| [docs/Security.md](docs/Security.md) | роли, сессии/CSRF, секреты, allowlists, чек-лист |
| [docs/API.md](docs/API.md) | REST API + WebSocket: аутентификация и все эндпоинты |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | эксплуатация: ротация секретов, миграции, бэкапы, инциденты |
| [docs/Development.md](docs/Development.md) | разработка: окружение, тесты, пересборка образов |
| [docs/Storages.md](docs/Storages.md) | подсистема хранилищ: типы, шаблоны путей, траверсал-защита |
| [docs/Presets.md](docs/Presets.md) | справочник пресетов и pipeline-шагов (включая `exec`) |
| [docs/Folders.md](docs/Folders.md) | папки наблюдения: фильтры, «зрелость» файлов, переводчики манифестов, архив |
| [docs/advanced/Pipeline.md](docs/advanced/Pipeline.md) | внутренности выполнения pipeline в воркере |

## Структура репозитория

```
packages/mf-core/     общая библиотека: config, models (13 ORM-классов; в схеме 14 таблиц —
                      job_log создаётся только миграцией), queue, storage-бэкенды,
                      parsers, media (presets/specs/probe), errors
services/ui/          FastAPI: страницы (/), REST (/api/v1), internal API, WS, control plane
services/watcher/     сканеры папок, стабильность файлов, авто-задачи, архивирование
services/worker/      исполнение задач: слоты CPU/GPU, lease/heartbeat, шаги, egress, scratch
migrations/           alembic-миграции (запускаются контейнером `migrate`)
docker/               Dockerfile'ы + docker-compose.yml (+ dev-override compose.dev.yml)
deploy/helm/          helm-чарт Kubernetes (UI/watcher/workers, KEDA, мониторинг)
scripts/              build_images.sh, publish_ghcr.sh, e2e_compose.sh, vendor_assets.sh
docs/                 документация (индекс — docs/README.md)
tests/                unit / integration / golden (ffmpeg-команды)
```

## Технологии

Python 3.12 · FastAPI + SQLAlchemy(async)+asyncpg · PostgreSQL 16 · htmx + Alpine.js (vendored) ·
Jinja · APScheduler · Prometheus-метрики · MinIO (S3) · ffmpeg/ffmbc/yt-dlp · Docker/compose · Helm/KEDA.
