# Метрики Prometheus: справочник

Где что отдаётся и что с этим делать. Все метрики MediaFarm имеют префикс `mf_`.
Общесистемные метрики процесса (`python_*`, `process_*`) добавляет клиент Prometheus
автоматически — здесь они не описаны.

## 1. Что где скрейпить

| Процесс | Эндпоинт | Кто пишет метрики |
|---|---|---|
| UI (`ui`) | `GET http://<ui>:8080/metrics` | планировщик-лидер: глубина очереди, reaper. Пишутся **только в реплике-лидере** (advisory lock `MF_UI_LEADER_LOCK_KEY`) — скрейпьте все реплики и агрегируйте `max`, либо только лидер |
| Worker | `GET http://<worker>:9100/metrics` (`MF_METRICS_PORT`) | всё про исполнение: задачи, шаги, слоты, GPU, трафик хранилищ |
| Watcher | `GET http://<watcher>:9101/metrics` | семейство `mf_watch_*`: сканы папок, новые ассеты/задачи, бэклог, ошибки парсинга (см. таблицу ниже) |

- ⚠ Эндпоинты **не требуют авторизации** — наружу не публикуем (см. чек-лист
  [Security.md](Security.md) §порт UI); в Kubernetes — `ServiceMonitor`
  ([Deployment-Kubernetes.md](Deployment-Kubernetes.md)).
- ⚠ Это справочник **названий и лейблов**. Значения лейблов `state` (у очереди) и
  `result` (у счётчика задач) могут пополняться кодом без смены версии — не стройте
  алерты на точное перечисление, используйте `>0`, `count by (...)`, gap-выражения.

## 2. Справочник метрик

### Очередь и планировщик (пишет UI-лидер)

| Метрика | Тип | Лейблы | Смысл |
|---|---|---|---|
| `mf_queue_depth` | Gauge | `state` (queued, running, retry_scheduled, lease-потерянные мимолётно…), `gpu` (`cpu` \| `gpu`) | число задач в состоянии, срез раз в `MF_REAPER_INTERVAL_S` (10 с) |
| `mf_lease_reaped_total` | Counter | — | сколько задач вернула в очередь «коса» lease (воркер умер/завис с задачей); рост = воркеры падают или висят без heartbeat |

### Исполнение задач (пишет worker)

| Метрика | Тип | Лейблы | Смысл |
|---|---|---|---|
| `mf_jobs_total` | Counter | `result`, `error_class` | финал задачи. `result`: `succeeded` (error_class="") · `retry` и `failed` (error_class — см. ниже) · `requeued` (`lease_lost` \| `drain`) · `cancelled` (`user` \| причина стоп-флажка) |
| `mf_job_duration_seconds` | Histogram | `kind` (transcode/capture/fetch/probe…), `engine`, `result` | стен-час выполнения задачи. ⚠ для `result="failed"` наблюдение всегда `0` (сбой — не длительность): средние считайте **только** по `result="succeeded"` |
| `mf_step_duration_seconds` | Histogram | `step` (id шага спека: `probe`, `transcode`, `exec:…`, `thumbnail`, `verify`, `publish`…), `engine` | длительность отдельного шага; лейбл `engine` = движок шага или `python` |
| `mf_ffmpeg_speed_ratio` | Histogram | `engine`, `codec` | realtime-фактор кодирования (среднее `speed=` из вывода ffmpeg): 1 = реальное время, 4 = в 4 раза быстрее. Падает до ~0.5 на стенде под QEMU-эмуляцией |
| `mf_hw_fallback_total` | Counter | `reason` (например `gpu_unavailable`, …) | переходы GPU→CPU во время работы (hwaccel auto-fallback); рост = GPU-профиль/драйвер деградируют |
| `mf_worker_slots` | Gauge | `kind` (`cpu` \| `gpu`), `state` (`used` \| `total`) | ёмкость и занятость слотов этого воркера (из цикла heartbeat) |

### Хранилища (worker)

| Метрика | Тип | Лейблы | Смысл |
|---|---|---|---|
| `mf_transfer_bytes_total` | Counter | `direction` (`download` \| `upload`), `kind` (`http`, `ytdlp` и kind хранилищ: `local`/`nfs`/`smb`/`s3`/`ftp`) | байты, протянутые через acquire/publish |

### GPU (worker, из опроса nvml при наличии)

| Метрика | Тип | Лейблы | Смысл |
|---|---|---|---|
| `mf_gpu_utilization` | Gauge | `index` (номер GPU), `engine` (`gpu` \| `encoder` \| `decoder`) | проценты утилизации; пустой список = нет CUDA-профиля/виртуальная машина |
| `mf_gpu_memory_bytes` | Gauge | `index`, `state` (`free` \| `total`) | память GPU в байтах (источник — МБ × 1048576) |

### Watcher (папки наблюдения, `:9101`)

| Метрика | Тип | Лейблы | Смысл |
|---|---|---|---|
| `mf_watch_scans_total` | Counter | `folder`, `result` (`ok` \| `with_errors` \| `backpressure` \| `storage_error` \| `config_error`) | сканирования папок; рост ошибок = проблемы с расшаренным хранилищем/маркером/парсером |
| `mf_watch_scan_duration_seconds` | Histogram | `folder` | длительность скана (медленные шары видно по хвосту) |
| `mf_watch_assets_created_total` | Counter | `folder` | найдено новых файлов |
| `mf_watch_jobs_created_total` | Counter | `folder` | поставлено задач в очередь |
| `mf_watch_parse_errors_total` | Counter | `folder`, `parser` | ошибки манифестов-описателей (csv/json/xml/m3u8/mpd) |
| `mf_watch_pending_stability` | Gauge | `folder` | файлы ждут стабилизации (`stability_s`) |
| `mf_watch_backlog` | Gauge | `folder` | активных задач с папки; упёрся в `max_backlog` → рост `mf_watch_scans_total{result="backpressure"}` |
| `mf_watch_owned_folders` | Gauge | — | папок во владении этой реплики (advisory lock; суммарно по репликам = все папки) |
| `mf_watch_archived_total` | Counter | `folder`, `mode` (`mark` \| `move`) | архивирование исходников после обработки |

### Классы ошибок (`error_class`)

Из `mf_core/errors.py`; в метрике появляются те, что реально достигли финала:

| значение | смысл | retryable |
|---|---|---|
| `""` (пусто) | успех | — |
| `transient_network` | сеть/хранилище споткнулись | ✅ |
| `stall` | процесс встал (нет прогресса) | ✅ |
| `hwaccel` | GPU отказал (обычно + `mf_hw_fallback_total`) | ✅ (+fallback CPU) |
| `resource` | кончились слоты/диск | ✅ |
| `source_invalid` | вход битый/недоступный | ❌ |
| `config_invalid` | кривой пресет/настройки | ❌ |
| `timeout` | превышен `timeout_s` задачи | — |
| `unknown` | прочее исключение | — |

## 3. Готовые запросы и пороги для алертов

```promql
# очередь не двигается >10 мин (queued есть, running нет)
(min_over_time(sum(mf_queue_depth{state="queued"})[10m]) > 0)
  and (max_over_time(sum(mf_queue_depth{state="running"})[10m]) == 0)

# воркеры молчат (все total-слоты исчезли) — нет ни одного живого
absent(max(mf_worker_slots{state="total"}) by (kind))

# reaper возвращает задачи пачками (воркеры падают с lease)
increase(mf_lease_reaped_total[15m]) > 5

# неуспешные финалы задач — доля за 15 мин (кроме success-«0»)
sum(increase(mf_jobs_total{result=~"failed|cancelled"}[15m]))
  / clamp_min(sum(increase(mf_jobs_total[15m])), 1) > 0.1

# кодирование деградировало: медианный realtime-фактор ниже 1 на GPU-пресетах
histogram_quantile(0.5, sum by (le, engine) (rate(mf_ffmpeg_speed_ratio_bucket[10m]))) < 1

# GPU скоро упадёт в CPU-фолбэки
increase(mf_hw_fallback_total[30m]) > 3

# память GPU исчерпана (free < 5%)
min(mf_gpu_memory_bytes{state="free"}) by (index)
  / min(mf_gpu_memory_bytes{state="total"}) by (index) < 0.05

# watcher: бэклог любой папки упёрся в max_backlog (дефолт 5000)
max by (folder) (mf_watch_backlog) > 4500

# watcher: хранилище папки деградирует (ошибки скана mount/smb/s3)
sum by (folder) (increase(mf_watch_scans_total{result="storage_error"}[15m])) > 0
```

## 4. Как добавляется новая метрика (для разработчика)

1. определите в `mf_core/telemetry.py` (`Counter/Gauge/Histogram("mf_имя", "описание", ["лейблы"])`);
2. инкрементьте **в процессе-владельце** (очередь — UI-лидер, исполнение — worker);
3. префикс `mf_`, лейблы без значений с запятыми/переводами;
4. обновите раздел 2/3 этого файла — он и есть контракт для Grafana-дашбордов и алертов.

Смежное: [Architecture.md](Architecture.md) (что такое lease/reaper, слоты) ·
[Security.md](Security.md) (не публиковать :9100/:9101) ·
[Deployment-Kubernetes.md](Deployment-Kubernetes.md) (ServiceMonitor, KEDA по `mf_queue_depth`).
