# Конфигурация: переменные окружения `MF_*`

Все настройки читаются классом `Settings` (`packages/mf-core/mf_core/config.py`,
pydantic-settings): **имя env = `MF_` + имя поля в ВЕРХНЕМ регистре** (префикс задан
`env_prefix="MF_"`), значения — строки/CSV/JSON по типу поля. Дефолт, если env не задан,
в таблице ниже; `—` означает «только через env».

Локальный стек берёт переменные из якоря `x-env` в `docker/docker-compose.yml`, секреты —
из `docker/.env` (см. [Deployment-Docker.md](Deployment-Docker.md)). В Kubernetes —
`configmap.yaml`/`secret.yaml` helm-чарта ([Deployment-Kubernetes.md](Deployment-Kubernetes.md)).

<a id="стартовые-валидаторы-секретов"></a>
## ⚠️ Стартовые валидаторы (fail-fast)

При старте процесса настройки проверяются и **сервис не стартует** с внятной ошибкой, если:

| Переменная | Правило |
|---|---|
| `MF_DB_DSN` | только `postgresql+asyncpg://…` или `postgresql://…` |
| `MF_GPU_SLOTS` | ≥ 0 |
| `MF_UI_SECRET_KEY` | непустой; не из block-list'а известные дефолты (`change-me-…` и т.п.); длина ≥ 32 |
| `MF_UI_INTERNAL_TOKEN` | если задан — не из block-list'а и длина ≥ 12; **пусто/не задан → `/internal/v1/*` отвечает 503 (fail-closed)** |
| `MF_UI_BOOTSTRAP_PASSWORD` | если задан — не известный дефолт (`admin-password-123` заблокирован) |

Если `MF_UI_SECRET_KEY` не задать вовсе — UI возьмёт **эфемерный** ключ на процесс: сессии
переживают перезагрузку браузера, но слетают при рестарте контейнера; подписывать ими что-либо
долгоживущее нельзя. Для любого окружения, кроме «поигрался и удалил», задайте постоянный ключ.

## Общие / база

| Переменная | Дефолт | Значение |
|---|---|---|
| `MF_ROLE` | `tool` | режим процесса: `ui` / `watcher` / `worker` / `migrate` / `tool` |
| `MF_DB_DSN` | `postgresql+asyncpg://mf:***@localhost:5432/mf` | DSN PostgreSQL (asyncpg) |
| `MF_DB_POOL_SIZE` | `10` | размер пула соединений |
| `MF_DB_MAX_OVERFLOW` | `20` | всплеск сверх пула |
| `MF_DB_POOL_TIMEOUT_S` | `30` | ожидание свободного конна |
| `MF_DB_ECHO` | `false` | лог SQL-запросов (отладка) |
| `MF_DB_STATEMENT_TIMEOUT_MS` | `30000` | `statement_timeout` на соединение |

## Секреты хранилищ

| Переменная | Дефолт | Значение |
|---|---|---|
| `MF_SECRET_PROVIDER` | `env` | способ разрешения `secret_ref`: `env` (из переменных процесса) / `file` (прочитать файл по пути из ссылки) |
| `MF_SECRET_CACHE_TTL_S` | `60` | TTL кэша разрешённых секретов |

Конкретные креды приходят как `MF_SECRET_<ref>` (пример: `secret_ref=env:in_smb` →
`MF_SECRET_IN_SMB_USERNAME` / `MF_SECRET_IN_SMB_PASSWORD`; S3 —
`MF_SECRET_OUT_S3_ACCESS_KEY`/`_SECRET_KEY`). В docker-стеке они подставляются из
`docker/.env` (`SMB_USER`/`SMB_PASSWORD`/`S3_ACCESS_KEY`/`S3_SECRET_KEY`). Формат ссылок и
все тонкости — [Storages.md](Storages.md). **Значения секретов не отдаются ни одним API.**

## Логи инструментов (job_log)

| Переменная | Дефолт | Значение |
|---|---|---|
| `MF_LOG_STREAM` | `true` | писать построчный вывод ffmpeg/ffprobe/yt-dlp в `job_log` |
| `MF_LOG_FLUSH_INTERVAL_S` | `0.7` | период сброса буфера пачкой |
| `MF_LOG_FLUSH_LINES` | `200` | …или по количеству строк |
| `MF_LOG_MAX_LINES_PER_JOB` | `200000` | потолок строк на задачу (защита БД) |
| `MF_LOG_LINE_MAX_CHARS` | `8000` | обрезка гигантских строк |
| `MF_LOG_PROGRESS_LINES` | `true` | хранить строки прогресса (`stream=progress`) |
| `MF_LOG_REDACT` | `true` | маскировать пароли/токены/cookies в логах |
| `MF_LOG_STORAGE` | — (не задано) | хранилище для выгрузки `*.log` после задачи |
| `MF_LOG_RETENTION_DAYS` | `14` | TTL строк `job_log` (чистит control plane) |

## Приложение (структурные логи)

| Переменная | Дефолт | Значение |
|---|---|---|
| `MF_LOG_LEVEL` | `INFO` | уровень structlog |
| `MF_LOG_FORMAT` | `json` | `json` или `console` (dev) |

## Worker (исполнитель)

| Переменная | Дефолт | Значение |
|---|---|---|
| `MF_WORKER_ID` | hostname | id воркера в таблице `worker` |
| `MF_KIND` | `cpu` | `cpu` / `cuda` |
| `MF_CPU_SLOTS` | `4` | параллельные задачи по CPU |
| `MF_GPU_SLOTS` | `0` | GPU-слоты (для CUDA — старт с 6 на L40) |
| `MF_NVENC_SESSION_LIMIT` | `0` | лимит одновременных NVENC-сессий (0 = без лимита/professional-GPU) |
| `MF_GPU_MIN_FREE_MEM_MB` | `2000` | не брать GPU-задачу, если свободно меньше |
| `MF_GPU_MAX_MEM_FRACTION` | `0.9` | целевая доля памяти GPU |
| `MF_LEASE_S` | `60` | аренда задачи; heartbeat продлевает; reaper возвращает просроченные |
| `MF_HEARTBEAT_S` | `5` | период heartbeat/прогресса |
| `MF_IDLE_POLL_S` | `1.0` | пауза цикла «нет свободных слотов/задач» |
| `MF_PROGRESS_THROTTLE_S` | `2.0` | как часто отправлять прогресс |
| `MF_STALL_TIMEOUT_S` | `120` | зависание процесса ffmpeg → kill + infra-ошибка |
| `MF_ON_SIGTERM` | `drain` | поведение при остановке: `drain` (доделать текущие) / `requeue` |
| `MF_DRAIN_TIMEOUT_S` | `1700` | сколько ждём доделку при drain |
| `MF_SCRATCH` | `/scratch` | рабочий каталог (volume/tmpfs) |
| `MF_SCRATCH_MIN_FREE_GB` | `10` | отказ брать задачи при нехватке места |
| `MF_METRICS_PORT` | `9100` | Prometheus (watcher в стеке — 9101) |
| `MF_MAX_ATTEMPTS` | `3` | автоповторы упавшей задачи (если не задано в задаче) |

## Медиа-инструменты / шаг `exec` / egress

| Переменная | Дефолт | Значение |
|---|---|---|
| `MF_FFMPEG_PATH` | `/usr/local/bin/ffmpeg` | бинарь ffmpeg |
| `MF_FFPROBE_PATH` | `/usr/local/bin/ffprobe` | бинарь ffprobe |
| `MF_FFMBC_PATH` / `MF_FFMBC_ENABLED` | `/usr/local/bin/ffmbc` / `true` | вещательный ffmbc |
| `MF_YTDLP_PATH` / `MF_YTDLP_TIMEOUT_S` / `MF_YTDLP_VERBOSE` | `/usr/local/bin/yt-dlp` / `60` / `false` | захват стримов |
| `MF_PROBE_TIMEOUT_S` / `MF_PROBE_ANALYZE_S` | `60` / `10` | ffprobe `-analyzeduration` и ко |
| `MF_FFMPEG_STOP_GRACE_S` | `10` | grace-остановка (SIGINT → SIGKILL) при cancel |
| `MF_MEDIA_THREADS` | `0` | `-threads` (0 = авто) |
| `MF_MEDIA_LOGLEVEL` | `info` | `-loglevel` ffmpeg/ffprobe (`quiet…debug`) |
| `MF_EXEC_BIN_ALLOWLIST` | `""` | **шаг `exec`**: CSV glob по basename/полному пути (`ffmpeg,ffprobe,yt-dlp`). Пусто = разрешено всё — для прод-воркеров задайте обязательно |
| `MF_EGRESS_ALLOW_DOMAINS` | `[]` | исходящие домены для `fetch`/`capture` (CSV; `example.com` покрывает поддомены). Пусто = все |
| `MF_EGRESS_BLOCK_PRIVATE_IP` | `true` | блокировать адреса приватных сетей (SSRF-защита) |

## Хранилища (клиентские параметры)

| Переменная | Дефолт | Значение |
|---|---|---|
| `MF_STORAGE_CHUNK_MB` | `8` | размер чанка потоковых операций |
| `MF_STORAGE_S3_MULTIPART_MB` / `MF_STORAGE_S3_CONCURRENCY` | `64` / `8` | multipart S3 |
| `MF_STORAGE_FTP_MAX_SESSIONS` | `4` | пул сессий FTP |
| `MF_STORAGE_SMB_TIMEOUT_S` | `30` | таймаут SMB-операций |
| `MF_STORAGE_LOCAL_ALLOW_PATHS` | `[]` | список «разрешённых корней» для local/nfs (усиление траверсал-защиты; пусто = политика по `..`-санитизации) |
| `MF_STORAGE_TMP_SUFFIX` | `.part` | суффикс недописанных файлов |

## Watcher

| Переменная | Дефолт | Значение |
|---|---|---|
| `MF_WATCHER_POLL_S` | `30` | период полного прохода папок |
| `MF_WATCHER_INOTIFY` | `true` | использовать inotify (мс-реакция) |
| `MF_WATCHER_REFRESH_S` | `15` | перечитать список `enabled` папок/хранилищ |
| `MF_WATCHER_MAX_ENTRIES` | `5000` | максимум записей за один проход папки |
| `MF_WATCHER_MAX_BACKLOG` | `5000` | лимит необработанных событий в очереди сканера |
| `MF_WATCHER_LOCK_BASE` | `727100` | база advisory-lock'ов «одна папка — один сканер» |
| `MF_WATCHER_LOCK_RETRY_S` | `20` | пауза, если папку сканирует другой экземпляр |
| `MF_WATCHER_ERROR_BACKOFF_S` | `30` | пауза после ошибки прохода |
| `MF_WATCHER_STABILITY_TTL_S` | `3600` | TTL наблюдений «файл дозревает» |
| `MF_WATCHER_ARCHIVE_INTERVAL_S` | `60` | период прохода archiver (`mark`/`move`) |

## UI (веб + control plane)

| Переменная | Дефолт | Значение |
|---|---|---|
| `MF_UI_HOST` / `MF_UI_PORT` | `0.0.0.0` / `8080` | bind uvicorn |
| `MF_UI_BASE_URL` | `http://localhost:8080` | публичный адрес: OIDC-редиректы, `https_only`-флаг cookie (https:// → `Secure`) |
| `MF_UI_SECRET_KEY` | — | **подпись сессий и CSRF**; ≥32 символов, block-list дефолтов; без env — эфемерный |
| `MF_UI_SESSION_COOKIE` | `mf_session` | имя cookie |
| `MF_UI_SESSION_TTL_S` | `86400` | срок жизни сессии (подписанное значение) |
| `MF_UI_INTERNAL_TOKEN` | — | Bearer для `/internal/v1/*` (контракт воркеров); пусто → internal API 503 |
| `MF_UI_BOOTSTRAP_USER` / `MF_UI_BOOTSTRAP_PASSWORD` | `admin` / — | первичный админ (только при пустой таблице users; без пароля — генерация в лог) |
| `MF_UI_OIDC_ISSUER` / `_CLIENT_ID` / `_CLIENT_SECRET` | — | OIDC/SSO; кнопка появляется при issuer+client_id; новые пользователи — роль `viewer`; подробное руководство — [OIDC.md](OIDC.md) |
| `MF_UI_LEADER_LOCK_KEY` | `727001` | advisory lock control plane (лидер — одна реплика UI) |
| `MF_UI_REAPER_INTERVAL_S` | `10` | период реapers'а просроченных lease |
| `MF_UI_RETENTION_INTERVAL_S` | `21600` | период cleanup-прохода (6 ч; первый — сразу после выбора лидера) |
| `MF_UI_LOGIN_RATE_IP_MAX` / `_IP_WINDOW_S` | `10` / `60` | лимит попыток входа с одного IP (скользящее окно; `0` — выключено) |
| `MF_UI_LOGIN_RATE_USER_MAX` / `_USER_WINDOW_S` | `5` / `300` | лимит попыток на одно имя пользователя |
| `MF_UI_SCHEDULE_SYNC_S` | `15` | подхват таблицы `schedule` |
| `MF_UI_RETENTION_DAYS` | `90` | TTL задач/событий (cleanup-проход control plane'а) |
| `MF_UI_WS_MAX_CLIENTS` | `200` | одновременно `/ws/jobs` |
| `MF_UI_LOG_PAGE_SIZE` | `500` | строк лога на кадр live-view |
| `MF_UI_LOG_MAX_PAGE` | `5000` | максимум строк за REST-запрос |
| `MF_UI_LOG_WS_CLIENTS` | `100` | одновременных live-«хвостов» логов |

## Где что лежит в локальном стеке

- `docker/docker-compose.yml` — якорь `x-env`: общие для всех сервисов (`MF_DB_DSN`,
  `MF_LOG_FORMAT`, `MF_SECRET_PROVIDER`, подписанные значениями `MF_UI_SECRET_KEY`,
  `MF_UI_INTERNAL_TOKEN`, `MF_UI_BOOTSTRAP_PASSWORD`, секреты хранилищ из `docker/.env`);
  ролевые оверрайд-блоки (`MF_ROLE=watcher`, `MF_KIND=cpu`, `MF_CPU_SLOTS=4`, слоты/GPU,
  пути бинарей…) — на сервисы.
- Контейнеры читают конфигурацию только из env (файлов нет). После изменения
  `docker/.env`/compose — `docker compose up -d` (пересоздаст изменённые сервисы).
- Полный путь секрета: `docker/.env` → compose `${VAR}` → `MF_SECRET_<REF>` внутри контейнера
  → SecretResolver по `secret_ref` из строки `storage`.

## Связанные документы

- [Security.md](Security.md) — модель угроз и требования к секретам
- [Deployment-Docker.md](Deployment-Docker.md) / [Deployment-Kubernetes.md](Deployment-Kubernetes.md) — где задавать в вашем окружении
- [Presets.md](Presets.md) — шаг `exec` и `MF_EXEC_BIN_ALLOWLIST`
