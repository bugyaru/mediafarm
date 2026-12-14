# REST API и WebSocket

База: `http://<ui-host>:8080` (`MF_UI_BASE_URL`). Межсервисный контур UI↔Worker
(`/internal/v1/*`) задокументирован в конце — пользователям он не нужен.

- Интерактивная документация: **`GET /api/docs`** (Swagger UI), OpenAPI: `GET /api/openapi.json`.
- Формат тел — JSON (кроме скачивания логов). Даты — ISO 8601 UTC.
- Ошибки: `{"detail": "…"}`; HTML-клиент (браузер UI) получает redirect с flash-плашкой.
  401 — нет/протухла сессия; 403 — роль/CSRF; 404/409/422 — семантика в описаниях.

## 1. Аутентификация клиентов

Сессия — cookie `mf_session`, выдаваемая общим для UI и API логином:

```bash
BASE=http://localhost:8080
curl -sc jar -o /dev/null -X POST $BASE/login \
     -d "username=admin" -d "password=<из docker/.env>"
```

**CSRF**: любой unsafe-метод с cookie требует заголовок `X-CSRF-Token`. Его значения нет в
JSON-ответах — берите из HTML любой страницы UI (атрибут `<body hx-headers=…>`):

```bash
TOK=$(curl -sb jar $BASE/jobs | grep -o '"X-CSRF-Token": "[^"]*"' | head -1 | sed 's/.*: "//;s/"//')
```

Читалки (GET) работают без токена. Пример полного цикла — раздел 4.

### Матрица методов/охран

| Маршрут | Метод | Роль | CSRF |
|---|---|---|---|
| `/api/v1/**` GET | GET | viewer+ | нет |
| `/api/v1/**` POST/PATCH/DELETE | unsafe | как указано в таблице ниже | **да** |
| `/login`, `/logout` | POST | — | исключение |
| `/internal/v1/**` | любые | Bearer `MF_UI_INTERNAL_TOKEN` | n/a |
| `/api/docs`, `/api/openapi.json`, `/healthz`, `/readyz`, `/metrics` | GET | без аутентификации | n/a |

## 2. Эндпоинты

### 2.1 Сводка/статистика

| Метод/путь | Роль | Описание |
|---|---|---|
| `GET /api/v1/stats` | viewer | `{queue: [{state, n}…], workers: [{id,kind,state,cpu:[used,slots],gpu:[…],heartbeat_at}], totals:{assets,presets,folders}}` — то, чем наполняется дашборд |
| `GET /readyz` / `GET /healthz` / `GET /metrics` | — | liveness/ready (ready: БД+bus; 503 если нет)/Prometheus |

### 2.2 Задачи

| Метод/путь | Роль | Описание |
|---|---|---|
| `GET /api/v1/jobs?state=&limit=&offset=` | viewer | список (по created_at desc) |
| `GET /api/v1/jobs/{id}` | viewer | `{job, steps[], events[], artifacts[]}` |
| `POST /api/v1/jobs` | operator | создать (payload ниже) → `{"id","created","output"}`; дубль → `created:false` |
| `POST /api/v1/jobs/{id}/cancel` | operator | `queued` → `{"state":"cancelled"}`; для `running` — ставит `cancel_requested` и возвращает `{"state":"running"}` (остановится на heartbeat); finished → 409 |
| `POST /api/v1/jobs/{id}/retry` | operator | только `failed`/`cancelled` → `{"state":"queued"}`, иначе 409 |
| `PATCH /api/v1/jobs/{id}` | operator | `{"priority": 0..1000, "max_attempts": 1..}` |

Payload `POST /api/v1/jobs` (JobCreate):

```jsonc
{
  "kind": "transcode",            // transcode | capture | fetch | probe
  // источник — хотя бы один (приоритет url > input_uri > asset_id):
  "asset_id": "uuid",             // из /api/v1/... реестра ассетов (GET /assets в UI-роутере)
  "url": "https://…",             // веб-вход (capture/fetch)
  "input_uri": "smb://…",         // URI хранилища
  // пресет — ровно один:
  "preset_id": "uuid",
  "preset_name": "proxy_1080p_cpu",
  "priority": 100,                // 0..1000 (меньше = раньше? нет: больше приоритет)
  "params": {"bitrate_kbps": 6000},
  "max_attempts": 3,
  "run_after": "2026-12-14T02:00:00+00:00"  // отложенный старт
}
```

Ответ `201`: `{"id":"<uuid>","created":true,"output":"file:///data/out/incoming/x.mkv"}`;
при дедупликации активной задачи — `created:false` (или 200-ответ UI-form «уже в очереди»).

### 2.3 Логи задач

| Метод/путь | Роль | Описание |
|---|---|---|
| `GET /api/v1/jobs/{id}/logs?after=&before=&limit=&tail=1&step=&tool=&stream=&q=` | viewer | построчный вывод инструментов (`job_log`): курсоры `after`/`before` по id строки, `limit` (default `MF_UI_LOG_PAGE_SIZE`=500, max 5000), `tail=1` — хвост без курсоров; фильтры `step`/`tool`/`stream(stdout\|stderr)`/`q` (подстрока) |
| `GET /api/v1/jobs/{id}/logs/summary` | viewer | `{job_id, groups:[{step_idx, tool, lines, errors, warnings, first_id, last_id, first_ts, last_ts}], total:{lines, last_id, errors}}` |
| `GET /api/v1/jobs/{id}/logs/raw?download=1` | viewer | plain text всего лога — потоковая выдача батчами, без лимита на запрос |
| `GET /api/v1/jobs/{id}/steps/{name}/log` | viewer | лог шага из хранилища (`log_uri`, до 5 МБ) |

### 2.4 Хранилища

| Метод/путь | Роль | Тело/результат |
|---|---|---|
| `GET /api/v1/storages` | viewer | список (без секретов) |
| `POST /api/v1/storages` | operator | `{name, kind(local/nfs/smb/s3/ftp), base_uri, mount_path?, options?{}, secret_ref?, read_only?, enabled?}` → 201 |
| `PATCH /api/v1/storages/{id}` | operator | частичное обновление |
| `DELETE /api/v1/storages/{id}` | **admin** | FK-занятые удаляются с ошибкой (409/500 detail) |
| `POST /api/v1/storages/{id}/test` | operator | диагностика подключения → `{kind, entries[], writable, latency_ms, ok, error?}`; человекочитаемые подсказки (`hint`) добавляет только UI-роут `POST /storages/{id}/test` |

### 2.5 Папки наблюдения

| Метод/путь | Роль | Примечание |
|---|---|---|
| `GET /api/v1/watch-folders` | viewer | |
| `POST /api/v1/watch-folders` | operator | создать (поля — как форма UI раздел 9) |
| `PATCH /api/v1/watch-folders/{id}` | operator | правка |
| `DELETE /api/v1/watch-folders/{id}` | **admin** | удалить |
| `POST /api/v1/watch-folders/{id}/scan-now` | operator | «Scan now» (внеочередной проход) |
| `GET /api/v1/watch-folders/{id}/dry-run` | operator | безопасный предпросмотр будущих задач |

(вкл/выкл — `PATCH {"enabled": true|false}`; кнопка ⏻ в UI использует свой серверный роут `POST /folders/{id}/toggle`, не API)

### 2.6 Пресеты

| Метод/путь | Роль | Описание |
|---|---|---|
| `GET /api/v1/presets` | viewer | список с version/enabled |
| `POST /api/v1/presets` | operator | `{spec: <объект>}` (JSON; YAML не принимается) — сервер валидирует (`validate_spec`) и сохраняет name/version из спека |
| `PATCH /api/v1/presets/{id}` | operator | `spec` / `enabled` / `description` |
| `POST /api/v1/presets/validate` | operator | та же валидация **без сохранения**: успех → `{ok:true, spec, warnings[], workers, gpu_workers}`; ошибка → HTTP 400 `{ok:false, error, details}` |
| `POST /api/v1/presets/seed` | admin | загрузить `BUILTIN_PRESETS` (proxy_1080p_cpu/nvenc, av1_l40, imx50_pal_ffmbc, loudnorm_archive, stream_capture, fetch_only) |

(отключение — `PATCH {"enabled": false}`; удаление пресета доступно только через UI-роут.
Спеки пресетов — [Presets.md](Presets.md))

### 2.7 Воркеры, пользователи, аудит, расписания

| Метод/путь | Роль | Описание |
|---|---|---|
| `GET /api/v1/workers` | viewer | карточки + heartbeat |
| `POST /api/v1/workers/{id}/drain` | operator | перестать брать новые |
| `GET/POST /api/v1/schedules`, `PATCH /{id}`, `DELETE /{id}` | operator | вкл/выкл — `PATCH {"enabled":…}` (API-роута toggle нет); cron-расписания (`ScheduleIn`: name, cron, timezone, enabled, job_template, misfire_grace_s) |
| `POST /api/v1/schedules/preview` | viewer | `{next:[ISO…]}` — ближайшие N срабатываний крона |
| `GET /api/v1/audit?limit=200` | **admin** | журнал действий (ts, actor, action, target, data, ip) |
| пользователи | **admin** | управление — только через UI (`/users`), API-маршрутов нет |

### 2.8 Внутренний контракт UI ↔ Worker (`/internal/v1`)

Только для сервисов; Bearer `MF_UI_INTERNAL_TOKEN`, без CSRF. Не задавайте его пользователю.

| Путь | Смысл |
|---|---|
| `GET /internal/v1/jobs/{id}` | задача для воркера: `{id, spec, params, cancel_requested, attempts}` |
| `POST /internal/v1/jobs/{id}/events` | добавить событие `{type, message, level, data}` |
| `POST /internal/v1/jobs/{id}/artifacts` | зарегистрировать артефакт `{storage_id, uri, role, size, checksum, probe}` |
| `GET /internal/v1/storages` | включённые хранилища (без секретов) |

## 3. WebSocket

| Путь | Охрана | Поток |
|---|---|---|
| `GET /ws/jobs?state=` | cookie-сессия (viewer+) | по умолчанию — HTML-фрагменты строки задачи (`_job_row.html`); с `?format=json` — JSON `{id, state, progress, attempts, worker_id, error, updated_at}` на каждое изменение задачи (полей kind/step нет) (pg LISTEN/NOTIFY, coalescing). `state` — фильтр. keepalive ping каждые 25с. Лимит клиентов `MF_UI_WS_MAX_CLIENTS` |
| `GET /ws/jobs/{id}/logs` | cookie-сессия | кадры построчных логов задачи (`MF_UI_LOG_PAGE_SIZE` строк на кадр, затем live-догон по NOTIFY) |

WS использует cookie-аутентификацию браузера; из curl — только как трюк с заголовками,
обычно достаточно REST-курсорных пачек (`after=`).

## 4. Полные примеры (curl)

### 4.1 Логин → создать probe-задачу → дождаться → забрать логи

```bash
BASE=http://localhost:8080
PASS=$(grep '^MF_UI_BOOTSTRAP_PASSWORD=' docker/.env | cut -d= -f2-)
curl -sc jar -o /dev/null -X POST $BASE/login -d "username=admin" --data-urlencode "password=$PASS"
TOK=$(curl -sb jar $BASE/jobs | grep -o '"X-CSRF-Token": "[^"]*"' | head -1 | sed 's/.*: "//;s/"//')

JOB=$(curl -sb jar -H "X-CSRF-Token: $TOK" -H 'Content-Type: application/json' \
  -X POST $BASE/api/v1/jobs \
  -d '{"kind":"probe","input_uri":"smb://fs01/movies/test.mkv","preset_name":"fetch_only"}')
ID=$(echo "$JOB" | jq -r .id)

# ждём терминального состояния
until st=$(curl -sb jar $BASE/api/v1/jobs/$ID | jq -r .job.state); \
      [[ $st == succeeded || $st == failed || $st == cancelled ]]; do sleep 2; done
echo "state=$st"

curl -sb jar "$BASE/api/v1/jobs/$ID/logs?tail=1&stream=stderr" | jq '.lines[-3:]'   # последние строки (ответ — объект {lines, last_id, has_more, total})
curl -sb jar -H "X-CSRF-Token: $TOK" -X POST $BASE/api/v1/jobs/$ID/retry      # перезапуск
```

### 4.2 Создать хранилище → протестировать → включить папку с авто-транскодом

```bash
SID=$(curl -sb jar -H "X-CSRF-Token: $TOK" -H 'Content-Type: application/json' -X POST $BASE/api/v1/storages \
  -d '{"name":"in_movies","kind":"smb","base_uri":"smb://fs01/media","read_only":true,
       "secret_ref":"env:in_smb","mount_path":"/mnt/fs01"}' | jq -r .id)
curl -sb jar -H "X-CSRF-Token: $TOK" -X POST $BASE/api/v1/storages/$SID/test | jq
PID=$(curl -sb jar $BASE/api/v1/presets | jq -r '.[] | select(.name=="proxy_1080p_cpu") | .id')

curl -sb jar -H "X-CSRF-Token: $TOK" -H 'Content-Type: application/json' -X POST $BASE/api/v1/watch-folders -d "{
  \"storage_id\":\"$SID\",\"name\":\"movies_autotranscode\",\"path\":\"incoming\",
  \"recursive\":true,\"include\":[\"*.mkv\",\"*.mp4\"],\"exclude\":[\"*.part\"],
  \"stability_s\":300,\"preset_id\":\"$PID\",\"archive_mode\":\"move\",\"archive_path\":\"processed\"}"
```

(поля идентичны форме UI «Папки».)

### 4.3 Валидация пресета без сохранения

```bash
curl -sb jar -H "X-CSRF-Token: $TOK" -H 'Content-Type: application/json' -X POST $BASE/api/v1/presets/validate \
  -d '{"spec":{"name":"my_proxy","version":1,"steps":[
        {"id":"acquire"},{"id":"probe"},{"id":"transcode",
         "video":{"codec":"libx264"},"scale":{"height":720},
         "audio":[{"codec":"aac","bitrate":"128k"}]},
        {"id":"publish","storage":"out","path":"{yyyy}/{mm}/{asset.stem}_720p.mp4"}]}}' | jq
```

### 4.4 Аудит и метрики

```bash
curl -sb jar "$BASE/api/v1/audit?limit=50" | jq '.[].action' | sort | uniq -c
curl -s $BASE/metrics | grep mediafarm_
```

## 5. Соглашения и ошибки

- `401 {"detail":"требуется вход"}` — сессии нет/протухла → логин заново.
- `403 {"detail":"CSRF token missing/invalid"}` — забыт `X-CSRF-Token` (или сменилась сессия —
  извлеките токен заново с той же cookie-коробкой).
- `403 "нужна роль operator+"` — недостаточно прав; `409` — конфликт состояния (cancel завершённой,
  retry не из failed/cancelled, FK при удалении); `422` — pydantic-валидация payload
  (`{"detail":[{"loc":[…],"msg":…}]}`).
- Итоги bulk-операций UI-форм (`/assets/bulk-jobs`, `/jobs`) приходят flash-плашкой
  («Создано задач: N, уже в очереди: M»), а не телом JSON — для автоматизации юзайте `/api/v1`.

## 6. См. также

[UI.md](UI.md) (страницы/формы) · [Configuration.md](Configuration.md) ·
[Presets.md](Presets.md) · [Security.md](Security.md)
