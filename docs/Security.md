# Безопасность MediaFarm

Документ описывает модель безопасности как она реализована в коде: аутентификация,
авторизация, CSRF, секреты, контуры доверия между сервисами, защитные ограничения на
воркере и по сети. В конце — чек-лист прода и известные остаточные риски.

## 1. Роли и авторизация (RBAC)

Три роли с наследованием `admin ⊃ operator ⊃ viewer` (`security.py: ROLE_RANK`):

| Область | viewer | operator | admin |
|---|:-:|:-:|:-:|
| чтение всех сущностей (jobs/assets/storages/folders/presets/schedules/workers) | ✅ | ✅ | ✅ |
| создание/отмена/повтор задач, bulk-операции ассетов | — | ✅ | ✅ |
| CRUD (создание/изменение/вкл-выкл/тест) хранилищ, папок, пресетов, расписаний; drain воркеров | — | ✅ | ✅ |
| **удаление** хранилища/папки/пресета/расписания; **удаление воркера** из реестра | — | — | ✅ |
| управление пользователями, журнал аудита (`/api/v1/audit`, `/users`) | — | — | ✅ |

Реализация: FastAPI-зависимости `require_role("viewer|operator|admin")` на каждом маршруте
UI и API; несоответствие → 403 («нужна роль …»), нет сессии → 401 (браузер — редирект на
`/login`). Nav-ссылка «Пользователи» рендерится только admin.

**Принцип наименьших привилегий по умолчанию**: OIDC-вход создаёт пользователя в роли
`viewer`; bootstrap-аккаунт — единственный admin, пока не создадите операторов.

## 2. Аутентификация

### 2.1 Логин/пароль

- Пароли — **argon2** (`argon2.PasswordHasher`), минимальная длина **12** символов
  (проверка при создании/смене). Пользователи с пустым паролем — только внешний вход (OIDC).
- **Rate-limit входа** (`MF_UI_LOGIN_RATE_*`): скользящее окно по IP (по умолчанию 10/мин) и по
  имени (5/5 мин); превышение — HTTP 429 + `Retry-After` + запись `login_rate_limited` в audit_log.
  Счётчики in-memory на реплику UI (лидер не важен — лимит проверяется до auth); обнуляются после
  успешного входа с того же IP/имени. Нулевые лимиты = выключено.
- Хранится в таблице `app_user.password_hash`; в UI/API хэши не отдаются никогда.

### 2.2 Сессия

- Подписанное значение (itsdangerous, salt `mf-session`): `{uid, username, role}`;
  cookie **`mf_session`**: `HttpOnly`, `SameSite=Lax`, `Max-Age = MF_UI_SESSION_TTL_S`
  (24ч), `Secure` — автоматически при `MF_UI_BASE_URL` на `https://`.
- Роль в cookie — только для отображения; **проверка прав идёт по БД на каждый запрос**
  (`user.is_active`, актуальный `role`) → деактивация/понижение работают мгновенно.
- Подпись — `MF_UI_SECRET_KEY`; валидатор конфига блокирует placeholder/короткие значения.

### 2.3 OIDC (SSO)

`MF_UI_OIDC_ISSUER` + `MF_UI_OIDC_CLIENT_ID` → кнопка «Войти через SSO» на `/login`;
authlib, authorization code, `state`/`nonce` в серверной сессии, `sub` → `app_user.external_id`,
первый вход автоматически создаёт аккаунт в минимальной роли `viewer`. Полное руководство
(настройка IdP, compose/k8s, диагностика, ограничения) — **[OIDC.md](OIDC.md)**.

### 2.4 Bootstrap админа

Только при пустой таблице `app_user`: `MF_UI_BOOTSTRAP_PASSWORD` (известные дефолты
заблокированы валидатором) **или** криптостойкий пароль генерируется и печатается в лог UI
(однократно). Смена/восстановление — [RUNBOOK.md](RUNBOOK.md).

## 3. CSRF

- Каждая unsafe-операция (POST/PATCH/DELETE) с cookie-сессией требует заголовок
  **`X-CSRF-Token`** — HMAC-SHA256 от значения cookie с ключом `MF_UI_SECRET_KEY`
  (`security.csrf_token/csrf_ok`, сравнение `compare_digest`).
- UI: токен рендерится в `<body hx-headers='{"X-CSRF-Token": "{{ csrf }}"}'>` и htmx шлёт его
  на каждый запрос. Форм без JS-обвязки в UI нет, поэтому hidden-полей нет — только заголовок.
- **API без cookie (Bearer)** не затрагивается: зашитых bearer-клиентов UI/API не имеет,
  поэтому правило простое: «есть cookie → требуется токен».
- Исключения из guard'а: `/internal/*` (там свой Bearer-токен), `/login`, `/logout`
  (login-CSRF оставлен осознанно — см. раздел 9).
- В 2025-12 закрыт обход: скип проверки «если есть любой заголовок Authorization» удалён —
  теперь мусорный `Authorization` без `X-CSRF-Token` даёт 403.

## 4. Секреты и их контур

| Тип | Где живёт | Кто читает | В API/UI |
|---|---|---|---|
| креды хранилищ (SMB/S3/…) | env-переменные `MF_SECRET_<REF>…` (или файл при `secret_provider=file`) процесса UI/worker/watcher | SecretResolver по `secret_ref` | **никогда**: отдаётся только строка `secret_ref` |
| `MF_UI_SECRET_KEY` | env UI | подпись cookie/CSRF | нет |
| `MF_UI_INTERNAL_TOKEN` | env UI + workers | Bearer `/internal/v1/*` | UI-формы не содержат |
| пароли пользователей | argon2-хэш в `app_user` | UI | нет |

Практика: `docker/.env` (`chmod 600`, gitignored) в локальном стеке; в k8s — Secret
(`existingSecret` для externally-managed). **Любой секрет, попадивший в git-историю, подлежит
ротации** (RUNBOOK), а репозиторий с историей — очистки (`git filter-repo`).

## 5. Контур UI ↔ Worker (internal API)

`/internal/v1/*` — служебный контракт (`routes/internal.py`): получить задачу, сообщить
событие/артефакт, список хранилищ.

- Единственная авторизация — `Authorization: Bearer MF_UI_INTERNAL_TOKEN` (constant-time);
- **fail-closed**: токен не задан → все маршруты отвечают 503;
- валидатор конфига блокирует известные дефолты токена;
- ответы не содержат секретов (только `secret_ref`);
- в локальном compose сеть общая с UI (`8080` наружу!) — **не выставляйте `MF_UI_INTERNAL_TOKEN`
  слабосходящим и не публикуйте порт UI в интернет без reverse-proxy/аутентификации**; в k8s
  маршруты остаются внутри кластера (Ingress → service UI).

## 6. Защитные ограничения на воркере

| Механизм | Переменная | Смысл |
|---|---|---|
| allowlist бинарей шага `exec` | `MF_EXEC_BIN_ALLOWLIST` (csv-glob; пусто = всё) | exec выполняет argv **без shell**; без allowlist оператор с правом на пресеты может выполнить что угодно внутри контейнера воркера. Для прод задайте явно (`ffmpeg,ffprobe,yt-dlp`) |
| egress-политика fetch/capture | `MF_EGRESS_ALLOW_DOMAINS`, `MF_EGRESS_BLOCK_PRIVATE_IP` (default true) | SSRF-барьер: только разрешённые домены, приватные сети блокируются |
| scratch-квота | `MF_SCRATCH_MIN_FREE_GB` | защита от забивания диска |
| изоляция контейнера | worker крутится без привилегий; доступ только к `/data/*`, `/scratch` и БД/UI-эндпоинтам | mounted тома — единственные «руки» в файловой системе; не монтируйте в worker чувствительные пути хоста |

## 7. Сетевой контур (локальный стек)

- Наружу смотрит только UI `:8080`; postgres/minio/adminer — `127.0.0.1:*`
  (см. compose; dev-override `compose.dev.yml` может расширять биндинги — не путать с продом).
- В Kubernetes — NetworkPolicy по флагу `networkPolicy.enabled`, Ingress с TLS на ваше усмотрение.
- Метрики Prometheus (`/metrics` UI, `:9100/:9101`) **без аутентификации** — держите их
  внутри сети/кластера (relabel/serve только для scraper'ов).

## 8. Что логируется/аудитируется

- `audit_log`: логин (успех/провал — с actor и ip), CRUD всех значимых сущностей, bulk-действия,
  drain/удаление воркеров, create/cancel/retry задач. Просмотр: `GET /api/v1/audit` (admin).
- structlog JSON-логи процессов (`MF_LOG_FORMAT=json`) — stdout контейнеров.
- **Логи инструментов задач** (`job_log`) — пользовательский ввод в них (URL, argv exec) может
  содержать токены: не включайте секреты в `params`/`job_template`/URL запросов capture.

## 9. Остаточные риски и приняемые компромиссы (осознанно)

| Риск | Статус | Митигция / план |
|---|---|---|
| Нет rate limit/блокировки на `/login` | принято (dev-периметр) | reverse-proxy (nginx `limit_req`, oauth2-proxy), либо антибрутфорс на периметре; пароль ≥ 16 случайных символов |
| Logout/login не под CSRF-guard | low | logout CSRF — только досада; login-CSRF бесполезен без последующих действий «в чужой сессии из браузера атакующего» |
| Отзыв сессии до истечения TTL (нет jti/revocation list) | принято | деактивация пользователя работает мгновенно (роль/is_active из БД); для «убить все сессии» — смена `MF_UI_SECRET_KEY` + рестарт |
| `/metrics`, `/readyz`, `/api/docs` без аутентификации | принято (внутренний контур) | не публиковать наружу; Ingress allow-list |
| Внутренние IP в audit (`request.client.host`) при прокси | доверие `X-Forwarded-For` (`proxy_headers=True`, `forwarded_allow_ips="*"`) | за траст-прокси; при прямом публика — ограничить `forwarded_allow_ips` |
| Пароли в `docker/.env` локального стека | вне git; файл 600 | не коммитить; ротация при утечке машины |

## 10. Чек-лист прода

- [ ] `MF_UI_SECRET_KEY`, `MF_UI_INTERNAL_TOKEN` — длинные случайные, **не из примеров**;
      в k8s Secret или `existingSecret`.
- [ ] `MF_UI_BASE_URL` на `https://` (иначе cookie без `Secure`).
- [ ] `MF_EXEC_BIN_ALLOWLIST` задан на воркерах; `MF_EGRESS_ALLOW_DOMAINS` по минимуму;
      `MF_EGRESS_BLOCK_PRIVATE_IP=true` (по умолчанию ✓).
- [ ] Порт UI — только через reverse-proxy с TLS (Ingress/nginx + limit_req); metrics/DB/S3
      не публикуются.
- [ ] Созданы operator/viewer-аккаунты, admin не используется в рутинной работе; OIDC вместо паролей,
      где возможно.
- [ ] Секреты хранилищ — `env:` из managed-Secret; в `params`/URL задач токенов нет.
- [ ] Ротация секретов и отзыв сессий описаны в вашем runbook (смена ключей + рестарт UI).
- [ ] Аудит `/api/v1/audit` подключён к вашему логу-приёмнику; бэкапы PostgreSQL регулярны.
- [ ] Обновления: images signed/pinned tag'и; миграции применяются контейнером `migrate` перед
      катом UI.

## 11. Связанные документы

[Configuration.md](Configuration.md) · [RUNBOOK.md](RUNBOOK.md) ·
[Storages.md](Storages.md) (шаблоны путей, траверсал) · [Deployment-Kubernetes.md](Deployment-Kubernetes.md)
