# Развёртывание локальным Docker-стеком

Целевая платформа разработки — macOS/Apple Silicon: **все образы собираются и запускаются под
`linux/amd64` (QEMU-эмуляция)**. Это влияет на время сборки/старта и таймауты (см. раздел 6).

## 1. Предварительные требования

- Docker Desktop (buildx включён), `docker compose` v2;
- установленный builder-контекст, привязанный к локальному docker: `docker buildx use desktop-linux`
  (если `default` смотрит в чужой контекст, сборки «уходят» и `--load` не видит образы);
- `uv` на хосте нужен только для локальной разработки/`uv lock`; в контейнерах всё своё;
- ~20 ГБ свободного места Docker (media-base CUDA-вариант тяжёлый).

## 2. Секреты: `docker/.env` (обязательно)

Compose подставляет секреты из `docker/.env` (проектный env compose; в git не попадает,
`chmod 600`). **Без этих переменных стек не поднимется** — compose использует строгую
интерполяцию `${VAR:?...}`, а настройки UI дополнительно отвергают placeholder-значения
(см. раздел «Стартовые валидаторы» в [Configuration.md](Configuration.md)).

```bash
cd docker && cat > .env <<EOF
MF_UI_SECRET_KEY=$(openssl rand -base64 48 | tr '+/' '-_')
MF_UI_BOOTSTRAP_PASSWORD=$(openssl rand -base64 18 | tr -d '=+/')
MF_UI_INTERNAL_TOKEN=$(openssl rand -base64 24 | tr '+/' '-_')
S3_ACCESS_KEY=mfadmin
S3_SECRET_KEY=$(openssl rand -base64 14 | tr -d '=+/')
# compose интерполирует строго (\${SMB_USER:?…}): значения обязаны быть непустыми;
# без SMB-шар оставьте заглушки
SMB_USER=smbguest
SMB_PASSWORD=smb-placeholder
EOF
chmod 600 .env
```

Значения `S3_*`/`SMB_*` прокидываются в сервисы как `MF_SECRET_OUT_S3_*` /
`MF_SECRET_IN_SMB_*` и используются storage-бэкендами по `secret_ref=env:out_s3` и т.п.
Пароль администратора UI — `MF_UI_BOOTSTRAP_PASSWORD` (применяется только при **пустой** таблице
пользователей; иначе UI генерирует пароль и пишет его в лог: `docker logs mediafarm-ui-1 | grep -i admin`).

Корпоративный единый вход (SSO) включается здесь же — три **опциональные** строки
`MF_UI_OIDC_ISSUER` / `MF_UI_OIDC_CLIENT_ID` / `MF_UI_OIDC_CLIENT_SECRET`
(не заданы — SSO выключен, вход только по паролю). Настройка провайдера, проверка и
диагностика — [OIDC.md](OIDC.md).

> ⚠️ Файл создавайте скриптом/редактором на диске, не «перепечатами из чата»: длинные имена
> переменных в переписке могут быть замаскированы, и в файл попадёт битый `${MF_U...}`.
> После любого правочного скрипта проверяйте: `docker compose -f docker/docker-compose.yml config --quiet`.

## 3. Сборка образов

Конвейер слоёв (порядок обязателен — конечные образы наследуются от базовых,
`FROM ${APP_BASE}` / `${MEDIA_BASE}`):

```mermaid
flowchart LR
    L0[/"uv.lock<br/>зависимости зафиксированы"/]
    subgraph bases ["базовые слои (app-base / media-base)"]
        AB1["app-base:ui-dev"]
        AB2["app-base:watcher-dev"]
        AB3["app-base:worker-dev"]
        MB1["media-base:cpu-dev"]
        MB2["media-base:cuda-dev"]
    end
    subgraph svc ["конечные образы"]
        UI["ui:dev"]
        WA["watcher:dev"]
        WC["worker:dev-cpu"]
        WD["worker:dev-cuda"]
        MG["migrations:dev"]
    end
    L0 --> AB1 & AB2 & AB3 & MB1 & MB2 & MG
    AB1 --> UI
    AB2 --> WA
    AB3 --> WC & WD
    MB1 --> WC
    MB2 --> WD
```

### 3.1 Автоматически

```bash
bash scripts/build_images.sh            # или: make images
# порядок внутри: uv.lock проверен → app-base:{ui,watcher,worker}-dev →
# media-base:{cpu,cuda}-dev → ui/watcher/worker:{dev,dev-cpu,dev-cuda} → migrations
```

Скрипт рассчитывает сборку слоями; при сетевых сбоях (`failed to lookup address ... Try again`)
просто перезапустите — uv-зависимости кэшируются (`--mount=type=cache,target=/root/.cache/uv`).

### 3.2 Вручную (строгая последовательность)

Конечные образы наследуются от промежуточных баз; если баз нет — `manifest unknown` /
`pull access denied`. Сначала `uv lock` (если менялись зависимости).

```bash
# --- App Base: python 3.12 + uv sync --package <svc> ---
docker buildx build --platform linux/amd64 --load -t mediafarm/app-base:ui-dev \
  -f docker/app-base.Dockerfile --build-arg SERVICE=ui .
docker buildx build --platform linux/amd64 --load -t mediafarm/app-base:watcher-dev \
  -f docker/app-base.Dockerfile --build-arg SERVICE=watcher .
docker buildx build --platform linux/amd64 --load -t mediafarm/app-base:worker-dev \
  -f docker/app-base.Dockerfile --build-arg SERVICE=worker .

# --- Media Base: ffmpeg/ffmbc/yt-dlp (тяжёлые) ---
docker buildx build --platform linux/amd64 --load -t mediafarm/media-base:cpu-dev \
  -f docker/media-base.Dockerfile --target cpu --build-arg INSTALL_FFMBC=1 .
docker buildx build --platform linux/amd64 --load -t mediafarm/media-base:cuda-dev \
  -f docker/media-base.Dockerfile --target cuda --build-arg INSTALL_FFMBC=1 .
```

Если скачивание ffmpeg/yt-dlp из GitHub внутри сборки падает (прокси, QEMU-эмуляция,
таймауты сети) — есть **офлайн-вариант**: `docker/media-base.offline.Dockerfile`. Артефакты
скачиваются на хосте в `docker/vendor/` (не в git), сборка только копирует их в слои:

```bash
curl -fL -o docker/vendor/ffmpeg.tar.xz \
  https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz
curl -fL -o docker/vendor/yt-dlp https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp \
  && chmod +x docker/vendor/yt-dlp
docker buildx build --platform linux/amd64 --load -t mediafarm/media-base:cpu-dev \
  -f docker/media-base.offline.Dockerfile --target cpu --build-arg INSTALL_FFMBC=1 .
```

```bash

# --- Конечные сервисы (быстрые: COPY исходников поверх баз) ---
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

## 4. Запуск стека

```bash
docker compose -f docker/docker-compose.yml up -d          # или make compose-up
docker compose -f docker/docker-compose.yml ps             # все — healthy/Up
curl -s http://localhost:8080/healthz                      # → ok
```

### Сервисы и порты

| Сервис | Назначение | Порт на хосте |
|---|---|---|
| `postgres` | PostgreSQL 16 (единственное состояние) | `127.0.0.1:5432` |
| `minio` | S3-совместимые выходы (+ консоль 9001) | `127.0.0.1:9000`, `:9001` |
| `adminer` | веб-консоль БД | `127.0.0.1:8081` |
| `ui` | FastAPI UI/API/WS, control plane | `8080` (наружу) |
| `migrate` | alembic-миграции (init-контейнер, `up` и exit) | — |
| `watcher` | сканер папок | — (метрики 9101 внутри сети) |
| `worker-cpu` | исполнитель задач | — (метрики 9100 внутри сети) |

Биндинг `127.0.0.1:*` на postgres/minio/adminer — сознательный: наружу торчит только UI.
Данные: volume `pgdata`, `minio`, и `docker/data/{in,out,tmp}` ↔ `/data/in`, `/data/out`, `/scratch`
в watcher/workers/ui.

### Переменные окружения сервисов

Все сервисы получают якорь `x-env` из compose: DSN БД, `MF_UI_SECRET_KEY` (нужен UI),
`MF_UI_INTERNAL_TOKEN`, секрет-переменные хранилищ; плюс ролевые (`MF_ROLE`, `MF_KIND`, слоты…).
Полный справочник — [Configuration.md](Configuration.md).

## 5. Обновление кода (per-service цикл)

`docker compose up` **не пересобирает** образы «на всякий случай». Правильный цикл для UI:

```bash
# 1. app-base сервиса (COPY исходников; uv-слой кэшируется)
docker buildx build --platform linux/amd64 --load -t mediafarm/app-base:ui-dev \
  -f docker/app-base.Dockerfile --build-arg SERVICE=ui .
# 2. конечный образ
docker buildx build --platform linux/amd64 --load -t mediafarm/ui:dev \
  -f docker/ui.Dockerfile --build-arg APP_BASE=mediafarm/app-base:ui-dev .
# 3. пересоздать контейнер (важно: без --force-recreate compose может не перезапустить)
docker compose -f docker/docker-compose.yml up -d --force-recreate ui
# 4. proof-of-deploy: проверить, что новый код реально в контейнере
docker exec mediafarm-ui-1 grep -c "уникальная-строка-правки" /app/services/ui/ui/routes/pages.py
```

Для worker/watcher достаточно пересобрать их app-base + конечный образ (media-base не трогать —
он тяжёлый и меняется редко).

## 6. Известные ловушки локального стека

1. **Ложный `unhealthy` worker-cpu на Apple Silicon.** Холодный старт `python -m worker.healthcheck`
   под QEMU занимает ~6.5 с, тогда как в образе зашит `timeout: 5s`. В compose это уже переопределено
   (`timeout: 25s, start_period: 20s`). Если healthcheck-диф появился в compose, но контейнер не
   обновился — `up -d` его не пересоздаёт (healthcheck не считается «изменением»), нужен
   `--force-recreate`; проверяйте результат: `docker inspect -f '{{.Config.Healthcheck.Timeout}}' mediafarm-worker-cpu-1`.
2. **Override-файл не подхватывается**, если compose запускается с явным `-f docker/docker-compose.yml`
   (явные `-f` отключают автоподхват `docker-compose.override.yml`). Правки — в основной файл или
   подхватывайте явно: `-f docker/docker-compose.yml -f docker/compose.dev.yml`
   (dev-override включает, например, adminer без localhost-биндинга).
3. **Flow-аргументы с `:`** в YAML требуют кавычек: `args: {APP_BASE: "mediafarm/app-base:ui-dev"}` —
   иначе парсер compose ругается на unquoted colon.
4. **`uv sync` при пересборке app-base** при проблемах с сетью ретрайте: кэш смонтирован
   (`--mount=type=cache,target=/root/.cache/uv`), второй заход быстрый.
5. **Старый образ «как будто» задеплоен**: сверяйте не время контейнера, а содержимое —
   `docker exec mediafarm-ui-1 grep -n "…" /app/...` (proof-of-deploy, см. раздел 5).
6. **Миграции не применились после правки моделей**: контейнер `migrate` разовый;
   пересоберите `mediafarm/migrations:dev` и `docker compose up -d migrate` (или `--force-recreate`).

## 7. Сквозная проверка (e2e)

```bash
make e2e            # scripts/e2e_compose.sh: чистый стек (down -v), генерирует тестовый mkv
                    # внутри worker, через API создаёт хранилища/пресеты/задачу, ждёт succeeded,
                    # в конце logs+down -v. Нужен python с httpx на хосте (или .venv проекта).
```

Ручной минимум: `/healthz` → `ok`; логин в UI → дашборд; `GET /readyz` → `{"ready":true,...}`;
создать probe-задачу через UI/API (пример в [API.md](API.md)) и увидеть `succeeded`.

## 8. Остановка, чистка, пересоздание

```bash
docker compose -f docker/docker-compose.yml stop
docker compose -f docker/docker-compose.yml down              # контейнеры стереть, volumes останутся
docker compose -f docker/docker-compose.yml down -v           # ⚠ вместе с БД и minio-данными
docker image prune -f                                          # висячие слои после сборок
# полная пересборка «с нуля»: down -v → bash scripts/build_images.sh → up -d
```

## 9. Куда дальше

- Переменные окружения — [Configuration.md](Configuration.md)
- Секреты/роль админа/ротация — [Security.md](Security.md), [RUNBOOK.md](RUNBOOK.md)
- Продакшен в Kubernetes — [Deployment-Kubernetes.md](Deployment-Kubernetes.md)
- Как всё работает — [Architecture.md](Architecture.md)
