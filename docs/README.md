# Документация MediaFarm — индекс

Проект: медиа-ферма (watcher → очередь PostgreSQL → ffmpeg-воркеры), UI/API на FastAPI.
Краткий вход — [../README.md](../README.md) (быстрый старт одной командной секцией).

## С чего начать (по ролям)

| Кто вы | Читайте по порядку |
|---|---|
| **Оператор UI** (работаю в браузере) | [UI.md](UI.md) — все страницы и сценарии → при необходимости [Presets.md](Presets.md), [Storages.md](Storages.md) |
| **Инженер внедрения** (поднять/эксплуатировать) | [Deployment-Docker.md](Deployment-Docker.md) → [Configuration.md](Configuration.md) → [Security.md](Security.md) (чек-лист прода) → [RUNBOOK.md](RUNBOOK.md) |
| **K8s-оператор** | [Deployment-Kubernetes.md](Deployment-Kubernetes.md) + [Configuration.md](Configuration.md) |
| **Интегратор/автоматизация** | [API.md](API.md) (auth+CSRF+cURL) → endpoints в UI-доке (раздел 16 → API.md) |
| **Разработчик репо** | [Development.md](Development.md) → [Architecture.md](Architecture.md) → [RUNBOOK.md](RUNBOOK.md) раздел 10 (тесты) |
| **Security-ревью** | [Security.md](Security.md) → Configuration.md (валидаторы) → Storages.md раздел 5 |

## Полный список документов

| Документ | Объём / назначение |
|---|---|
| [UI.md](UI.md) | руководство пользователя веб-интерфейса: страницы, фильтры, массовые операции, сценарии, FAQ |
| [Architecture.md](Architecture.md) | сервисы, модель данных (13 таблиц), очередь/lease/reaper, control plane, сценарии |
| [Configuration.md](Configuration.md) | все `MF_*` env-переменные, валидаторы секретов, где задавать (compose/k8s) |
| [Deployment-Docker.md](Deployment-Docker.md) | локальный стек: `.env`, конвейер сборки образов, up, обновление кода, ловушки |
| [Deployment-Kubernetes.md](Deployment-Kubernetes.md) | helm-чарт: values, секреты, миграции-Job, KEDA/GPU, диагностика |
| [Security.md](Security.md) | роли/RBAC, сессии/CSRF, обращение с секретами, internal API, exec/egress, чек-лист |
| [OIDC.md](OIDC.md) | подключение корпоративного входа (SSO/OIDC): настройка IdP, переменные, compose/k8s, авто-регистрация viewers, диагностика, ограничения |
| [Metrics.md](Metrics.md) | справочник Prometheus-метрик (`mf_*`): кто что пишет, лейблы, готовые PromQL-алерты |
| [API.md](API.md) | REST + WebSocket: curl-аутентификация, все эндпоинты, internal контракт, примеры сценариев |
| [RUNBOOK.md](RUNBOOK.md) | эксплуатация: деплой, миграции, ротация секретов, потеря пароля, очередь, бэкап, инциденты |
| [Development.md](Development.md) | dev-окружение, структура репо, рабочий цикл, полная сборка образов, тесты, соглашения |
| [Storages.md](Storages.md) | подсистема хранилищ: local/nfs/smb/s3/ftp, тестирование, secret_ref, шаблоны путей, traversal |
| [Presets.md](Presets.md) | справочник пресетов: PresetSpec/StepSpec, video/audio/scale, checks, overrides, шаг `exec` |
| [Folders.md](Folders.md) | папки наблюдения простым языком: как система выбирает файлы и ждёт готовности, файлы-описания (плейлисты/таблицы/XML) и их настройки, защита от повторов, архивация, готовые настройки под типовые задачи, частые грабли |
| [advanced/Pipeline.md](advanced/Pipeline.md) | внутреннее исполнение pipeline в воркере (шаги, lease, прогресс, отмена) |

## Кросс-ссылки «нужное → где искать»

- **Забыли пароль admin** → [RUNBOOK.md](RUNBOOK.md) раздел 4
- **Какие env нужны для шага exec / egress** → [Configuration.md](Configuration.md) + [Security.md](Security.md) раздел 6
- **curl: создать задачу** → [API.md](API.md) раздел 4.1
- **Файлы не появляются в /assets** → [RUNBOOK.md](RUNBOOK.md) раздел 7
- **Как устроена очередь (SKIP LOCKED/lease)** → [Architecture.md](Architecture.md) разделы 1 и 2.4 + [advanced/Pipeline.md](advanced/Pipeline.md)
- **Шаблон пути публикаций `{{date}}/…`** → [Storages.md](Storages.md) раздел 6
- **Плитка «Ошибки»/дровер строки что делают** → [UI.md](UI.md) разделы 4 и 5
- **Смена секрета = разлогин?** → да, при смене `MF_UI_SECRET_KEY` ([RUNBOOK.md](RUNBOOK.md) раздел 3.1)
- **Что за `mf_session` кука** → [Security.md](Security.md) раздел 2.2

## Обслуживание доков

Документация — часть кодовой базы: правка фичи без абзаца в доке считается незавершённой
([Development.md](Development.md) разделы 3 и 6). Черновик `docs/PRESETSx.md` — личный, в git не попадает.
