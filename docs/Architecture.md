# Архитектура MediaFarm

## 1. Общая схема

```mermaid
flowchart LR
    OP["Оператор (браузер)"] -->|"HTTP / WS :8080"| UI
    AUTO["Автоматизация"] -->|"REST /api/v1"| UI

    UI["UI (FastAPI)<br/>control plane:<br/>leader · reaper ·<br/>schedules · retention"]
    UI <-->|"LISTEN / NOTIFY"| PG[("PostgreSQL 16<br/>13 таблиц —<br/>единственное состояние")]

    WATCH["Watcher<br/>inotify + poll<br/>стабильность · archive"]
    WATCH -->|"ассеты · авто-задачи"| PG
    WATCH -->|"скан"| FIN[("Входы<br/>local · NFS · SMB ·<br/>S3/MinIO · FTP")]

    W1["Worker CPU<br/>ffmpeg · ffmbc · yt-dlp"]
    W2["Worker CUDA (NVENC)"]
    W1 -->|"claim / heartbeat<br/>(lease, SKIP LOCKED)"| PG
    W2 --> PG
    W1 -.->|"events · artifacts · storages<br/>(/internal/v1, Bearer)"| UI
    W2 -.-> UI
    W1 -->|"publish"| FOUT[("Выходы<br/>S3 · local · …<br/>только данные")]
    W2 --> FOUT
    AUTO -.->|"UI /api/docs"| UI
```

Принципы:

- **PostgreSQL — единственный источник истины.** Очередь, реестры, аудит, прогресс, логи.
  Никакого второго хранилища состояния; файловые бэкенды передают только данные.
- **Горизонтальное масштабирование без consensus-протоколов**: конкурентный `claim` через
  `SELECT … FOR UPDATE SKIP LOCKED`; одиночность control plane — через advisory lock.
- **События для UI** — `LISTEN/NOTIFY` (PgEventBus) + WebSocket, плюс интервальный refresh
  дашборда (5 с) как fallback.
- **Идемпотентность постановки**: дедупликация по ключу (вход+пресет+слот), повторный
  `enqueue` не порождает дублей («уже в очереди»).

## 2. Компоненты

### 2.1 `packages/mf-core` — общая библиотека

| Модуль | Ответственность |
|---|---|
| `config.py` | все настройки `MF_*` (pydantic-settings) + стартовые валидаторы секретов |
| `models.py` | 13 SQLAlchemy-таблиц (см. §3) |
| `queue.py` | очередь задач: claim / heartbeat / release / re-enqueue / stats |
| `storage/` | бэкенды `local · nfs · smb · s3 · ftp`, `StorageRegistry`, шаблонизатор путей, защита от траверсала → [Storages.md](Storages.md) |
| `media/` | `presets.py` (валидация спеков, BUILTIN_PRESETS, overrides), `specs` (video/audio/scale), `probe.py`, `args` (построение команд), `hwaccel` |
| `secrets.py` | SecretResolver: `env:`/`file:` ссылки на креды хранилищ |
| `parsers.py` | извлечение метаданных из имени файла (`parser_id`/`parser_opts` папки) |
| `errors.py` | классификация сбоев (`classify` → `error.class`: user/infra/timeout…), `exp_backoff` |
| `telemetry.py` | structlog (json/console), Prometheus-метрики |

### 2.2 UI (`services/ui`) — веб + control plane

- **Страницы** (`routes/pages.py`, Jinja+htmx+Alpine): дашборд, `/jobs`, `/assets`,
  `/storages`, `/folders`, `/presets`, `/schedules`, `/workers`, `/users` → справочник в [UI.md](UI.md).
- **REST API** (`routes/api.py`, `/api/v1/...`) и **internal API** (`routes/internal.py`,
  `/internal/v1/...` — контракт воркеров, Bearer `MF_UI_INTERNAL_TOKEN`) → [API.md](API.md).
- **WebSocket**: `/ws/jobs` (обновления строк очереди) и `/ws/jobs/{id}/logs` (живые логи),
  лимиты клиентов `MF_UI_WS_MAX_CLIENTS` / `MF_UI_LOG_WS_CLIENTS`.
- **Control plane** (`scheduler.py`): только лидер (advisory lock `MF_UI_LEADER_LOCK_KEY`):
  - `reaper` каждые `MF_UI_REAPER_INTERVAL_S` (10 с) — возврат задач с истёкшим lease
    (`error.class=infra, code=lease_expired`, repeat → `queued` с `run_after` backoff или `failed`);
  - `_sync_schedules` каждые `MF_UI_SCHEDULE_SYNC_S` (15 с) — APScheduler-cron jobs из таблицы
    `schedule` (шаблон задачи: фиксированный вход или `asset_query`-выборка, идемпотентность на слот);
  - `retention` ежедневно в 03:00 — чистка старых `job_log`/событий (`MF_LOG_RETENTION_DAYS=14`,
    `MF_UI_RETENTION_DAYS=90`).
- **PgEventBus** (`bus.py`): `LISTEN job_events/job_logs`, раздача в WS с coalescing.
- **Безопасность**: сессионная cookie (signed, HttpOnly, SameSite=Lax, TTL 24ч), CSRF-HMAC
  (`X-CSRF-Token`), RBAC viewer/operator/admin, audit-лог действий, OIDC — → [Security.md](Security.md).

### 2.3 Watcher (`services/watcher`)

Обходит включённые `watch_folder` и наполняет таблицу `asset` (+ авто-постановка задач при
заданном `preset_id`).

- **Триггеры**: inotify (`MF_WATCHER_INOTIFY`, мгновенно) + поллинг `MF_WATCHER_POLL_S` (30 с);
  принудительный проход — кнопка Scan now (`scan_requested_at`).
- **Адгизия**: на каждую папку — advisory lock (`MF_WATCHER_LOCK_BASE` + hash), чтобы при
  репликах (в helm — 2) не сканировать дважды; `lock_retry_s`, `error_backoff_s` — паузы.
- **Зрелость файла**: `stability_s` (mtime не менялся N с) **или** `ready_marker` (например
  `.ready`); TTL наблюдений `watcher_stability_ttl_s`; лимиты `max_entries`/`max_backlog`.
- include/exclude glob'ы → `parsers` (имя → метаданные) → запись `asset`
  (state `new`; дубль по uri игнорируется) → при `preset_id` — `enqueue` по шаблону папки.
- **Archiver**: после обработки — `none` / `mark` (метка) / `move` (перенос в `archive_path`),
  проход каждые `MF_WATCHER_ARCHIVE_INTERVAL_S`.
- Метрики Prometheus :9101; лог-структура json.

### 2.4 Worker (`services/worker`)

Исполнитель. Регистрация `worker` (id=hostname, kind cpu/cuda, слоты), heartbeat раз в
`MF_HEARTBEAT_S`; состояние онлайн-офлайн определяет reaper по молчанию heartbeat.

- **Цикл**: свободен слот (CPU/GPU-семафоры `MF_CPU_SLOTS`/`MF_GPU_SLOTS`; для CUDA дополнительно
  лимит NVENC-сессий `MF_NVENC_SESSION_LIMIT` и свободная память `MF_GPU_MIN_FREE_MEM_MB`) →
  `claim` (SKIP LOCKED, `gpu_free`, lease `MF_LEASE_S=60`) → pipeline → `release/heartbeat`;
  `idle_poll_s` — пауза пустого цикла; при стопе — graceful cancel и `on_sigterm=drain`
  (доделка текущих, `drain_timeout_s≈1700`).
- **Pipeline** (`pipeline.py` + `steps.py`, реестр шагов): `acquire` (вход в scratch, resume),
  `probe` (ffprobe + idet), `transcode` (args из spec; движок nvenc/ cpu; `fallback_to_cpu`),
  `capture` (yt-dlp live), `thumbnail`, `verify` (checks из спека), `exec` (шаблон argv, без shell;
  allowlist `MF_EXEC_BIN_ALLOWLIST`), `publish` (артефакты в out-хранилище по шаблону пути),
  `notify`. Прогресс — weighted по шагам + парсинг ffmpeg `frame=/time=`, throttled `progress_throttle_s`,
  heartbeat продлевает lease; `stall_timeout_s` — зависший процесс убивается.
  Подробности — [advanced/Pipeline.md](advanced/Pipeline.md).
- **Логи инструментов** (`logsink.py`): построчно в `job_log` батчами (`MF_LOG_FLUSH_INTERVAL_S=0.7`,
  `MF_LOG_FLUSH_LINES=200`), потолок `MF_LOG_MAX_LINES_PER_JOB`, обрезка строк, NOTIFY → live-вьювер UI.
- **Egress** (`egress.py`): исходящие URL (fetch/capture) проходят `MF_EGRESS_ALLOW_DOMAINS`
  (csv-домены) и блокировку частных IP (`MF_EGRESS_BLOCK_PRIVATE_IP=true` — SSRF-защита).
- **Scratch** (`scratch.py`): `MF_SCRATCH` (tmpfs/volume), отказ при свободном < `MF_SCRATCH_MIN_FREE_GB`,
  `.part`-суффикс, подчистка.
- **Healthcheck** (`healthcheck.py`) — compose/к8s probe; **caps** (`caps.py`) — детект NVENC/GPU
  стартом (`hwaccel`-зонд), `gpu_max_mem_fraction`.
- Внутренний контракт с UI: `GET /internal/v1/jobs/{id}`, `POST .../events`, `.../artifacts`,
  `GET /internal/v1/storages` — заголовок `Authorization: Bearer MF_UI_INTERNAL_TOKEN`.
  Секреты при этом не покидают UI: воркер получает *замонтированные* конфиги? — нет: воркер читает
  `secret_ref` локально через тот же SecretResolver из тех же env-переменных (compose даёт всем один
  `x-env`), internal API секреты не отдаёт никогда (см. Security.md).

## 3. Модель данных (PostgreSQL, 13 таблиц)

| Таблица | Содержимое (ключевые поля) |
|---|---|
| `storage` | имя, kind (local/nfs/smb/s3/ftp), `base_uri`, `mount_path`, `options` json, `secret_ref`, `read_only`, `enabled` |
| `watch_folder` | storage_id, `path`, recursive, include/exclude, poll/stability, ready_marker, parser, `preset_id`, `job_template`, `archive_mode/path`, concurrency_key/max, enabled, `scan_requested_at` |
| `asset` | `uri` (ун.), watch_folder_id, kind, size, mtime, `state`: new→planned→processing→done / failed / broken / skipped, meta json, discovered_at |
| `job` | kind (transcode/capture/fetch/probe), `state` (queued/running/succeeded/failed/cancelled/retry_scheduled), priority 0–1000, asset_id/url/input_uri, `preset_id+version`, snapshot `spec` json, params, attempts/max_attempts, `run_after`, `lease_expires_at`, worker_id, progress json, error json `{class,code,message,retryable}`, timestamps |
| `job_step` | job_id, idx, id(name), status, started/finished, log_uri (в хранилище), out json (аргументы/результат шага) |
| `job_event` | job_id, ts, type, level, message, data json — аудиторная лента задачи |
| `job_log` | job_id, step, tool, stream(stdout/stderr), ts, line — построчный вывод инструментов (retention `MF_LOG_RETENTION_DAYS`) |
| `artifact` | job_id, storage_id, uri, role (output/thumbnail/…), size, checksum, probe json |
| `worker` | id(hostname), kind, version, host, state (online/draining/offline), cpu/gpu slots+used, `last_seen` heartbeat, meta (caps) |
| `schedule` | name, cron, timezone, enabled, `job_template` json, misfire_grace_s |
| `app_user` | username (ун.), role (viewer/operator/admin), `password_hash` (argon2; NULL = OIDC-only), external_id (OIDC sub), is_active, last_login_at |
| `audit_log` | ts, actor, action (`login`, `job_create`, `storage_delete`,…), target_type/id, data json, ip |
| `app_setting` | ключ-значение внутренних настроек runtime |

Состояния задачи:

```mermaid
stateDiagram-v2
    [*] --> queued: enqueue (dedup)
    queued --> running: claim (SKIP LOCKED, lease=60s)
    running --> succeeded: publish ok
    running --> failed: attempts ≥ max
    running --> retry_scheduled: сбой infra/timeout,<br/>остались попытки
    running --> failed: сбой user/non-retryable
    retry_scheduled --> queued: reaper · пауза<br/>exp_backoff
    running --> retry_scheduled: lease истёк (reaper,<br/>code=lease_expired)
    queued --> cancelled: cancel
    running --> cancelled: cancel_requested<br/>(graceful stop)
    failed --> queued: retry (operator)
    cancelled --> queued: retry (operator)
    succeeded --> [*]
```

## 4. Ключевые сценарии (секвенции)

### 4.1 «Файл упал в шару → готовый прокси»

```mermaid
sequenceDiagram
    autonumber
    participant FIN as Вход (шара)
    participant W as Watcher
    participant DB as PostgreSQL
    participant K as Worker
    participant FOUT as Выход (S3)
    FIN-->>W: inotify / poll
    W->>W: стабильность · include-glob · parser
    W->>DB: INSERT asset(new) · enqueue job(queued, dedup) · NOTIFY
    K->>DB: claim (SKIP LOCKED, lease=60s) → running
    loop pipeline шагов
        K->>FIN: acquire → scratch
        K->>K: probe → transcode (heartbeat · progress)
        K->>DB: job_log батчами + NOTIFY (live в UI)
        K->>FOUT: verify → publish · artifacts
    end
    K->>DB: succeeded · lease=NULL · NOTIFY
    W->>FIN: archiver move → processed/ (mode=move)
```

Детали по шагам:

1. Watcher: inotify/poll → стабильность (`stability_s`) → include-glob → parser → `INSERT asset`
   (state new) → есть `preset_id`? → `enqueue` (dedup по asset+presets) → NOTIFY.
2. UI control plane / API: задача в `queued`.
3. Worker: свободен слот → `claim` (SKIP LOCKED, lease 60с) → state `running`, `worker_id`.
4. Pipeline: acquire (scratch) → probe → transcode (heartbeat+progress каждые ~с, строки логов →
   `job_log`+NOTIFY) → verify checks → publish (s3/out-хранилище по шаблону пути) → artifacts.
5. Worker: успех → state `succeeded`, lease=NULL, NOTIFY; asset → `done`.
6. Watcher-archiver (mode=move) переносит оригинал в `archive_path`.

### 4.2 «Воркер умер посреди задачи»

```mermaid
sequenceDiagram
    autonumber
    participant K as Worker (умер)
    participant DB as PostgreSQL
    participant R as Control plane (reaper, 10s)
    participant K2 as Другой worker
    K--xK: heartbeat прекращён
    R->>DB: SELECT running WHERE lease_expires_at < now()
    R->>DB: attempts+1 · error={class:infra, code:lease_expired}
    alt остались попытки
        R->>DB: state=queued · run_after=now+backoff
        K2->>DB: claim → pipeline сначала
    else попытки кончились
        R->>DB: state=failed
    end
```

lease перестаёт продлеваться → reaper (каждые 10 с) находит `running` с `lease_expires_at<now()` →
`attempts+1`; если `< max_attempts` — задача снова `queued` с `error={class:infra, code:lease_expired}`
и `run_after`-паузой (экспоненциальный backoff), иначе `failed`. Офлайн-воркер чистится кнопкой UI
или reaper-логикой heartbeat.

### 4.3 «Оператор кликнул строку в /jobs»

```mermaid
sequenceDiagram
    autonumber
    participant B as Браузер (htmx/WS)
    participant UI as FastAPI
    participant DB as PostgreSQL
    B->>UI: GET /jobs/{id}  (X-CSRF-Token в hx-headers)
    UI->>DB: SELECT job+steps+events
    UI-->>B: partial _job_row / дровер
    Note over B,UI: живые обновления
    DB-->>UI: NOTIFY job_events
    UI-->>B: WS /ws/jobs?state= (coalescing → swap строки)
    DB-->>UI: NOTIFY job_logs
    UI-->>B: WS /ws/jobs/{id}/logs (пачки по 500, курсор)
```

Хронология: htmx `GET /jobs/{id}` (в `hx-headers` лежит CSRF) → partial `_job_row`/дровер;
live-обновления — `WS /ws/jobs?state=` (NOTIFY job_events → coalescing → swap строки); логи —
`WS /ws/jobs/{id}/logs` (NOTIFY job_logs → курсорные пачки `job_log` по 500).

## 5. Наблюдаемость

- Prometheus: UI `/metrics`; worker :9100, watcher :9101 (`MF_METRICS_PORT`) — метрики очередей,
  слотов, сканов, длительностей шагов.
- Логи: structlog JSON (`MF_LOG_FORMAT`), уровни `MF_LOG_LEVEL`; построчные логи инструментов —
  в UI (live) и `…/logs/raw`.
- Здоровье: `/healthz` (процесс), `/readyz` (БД+bus), worker-healthcheck (compose/k8s probes).
- Аудит: `audit_log` + `GET /api/v1/audit` (admin).

## 6. Безопасность (обзорно)

Сессии/CSRF/RBAC — Security.md; секреты никогда не отдаются API; internal-токен для воркеров;
exec/egress allowlists на воркере; траверсал-защита local/nfs (`Storages.md`); привязка
админ-панели пользователей к роли admin.

## 7. Дальше

- [Configuration.md](Configuration.md) — все `MF_*`-переменные
- [Deployment-Docker.md](Deployment-Docker.md) / [Deployment-Kubernetes.md](Deployment-Kubernetes.md)
- [API.md](API.md), [Security.md](Security.md), [RUNBOOK.md](RUNBOOK.md)
- [Storages.md](Storages.md), [Presets.md](Presets.md), [advanced/Pipeline.md](advanced/Pipeline.md)
