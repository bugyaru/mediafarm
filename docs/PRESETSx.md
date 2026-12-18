# Пресеты MediaFarm

Пресет — именованная версионированная спецификация конвейера (`spec`, JSONB в таблице
`preset`). Задача (`job`) ссылается на пресет, но при постановке в очередь получает
**снапшот** `spec` в `job.spec`: правка пресета не меняет уже созданные задачи и ретраи.

Код: `mf_core/schemas.py` (схема), `mf_core/media/presets.py` (встроенные пресеты,
валидация, оверрайды), `worker/steps.py` (что реально делает каждый шаг),
`mf_core/storage/template.py` (шаблоны путей).

---

## 1. Быстрый старт

**UI** `/presets`:
* «Загрузить встроенные» → `POST /presets/seed` (идемпотентно, `ON CONFLICT (name, version) DO NOTHING`);
* textarea `spec` → «Проверить» (`POST /presets/validate`, ничего не сохраняет) → «Сохранить» (`POST /presets`);
* в таблице — вкл/выкл (`/presets/{id}/toggle`) и удаление (`/presets/{id}/delete`, роль admin).

**API** (`/api/v1`, авторизация — сессионная cookie, роль `operator` для записи, `viewer` для чтения):

```bash
# 1. логин, сохраняем cookie
curl -c c.txt -X POST http://localhost:8080/login \
     -d 'username=admin&password=…'

# 2. проверка спецификации (вернёт spec + warnings + список воркеров)
curl -b c.txt -X POST http://localhost:8080/api/v1/presets/validate \
     -H 'Content-Type: application/json' -d @my_preset.json

# 3. сохранение
curl -b c.txt -X POST http://localhost:8080/api/v1/presets \
     -H 'Content-Type: application/json' -d @my_preset.json

# 4. задача по пресету
curl -b c.txt -X POST http://localhost:8080/api/v1/jobs \
     -H 'Content-Type: application/json' \
     -d '{"preset_name":"proxy_1080p_cpu","url":"https://example.com/a.mp4","priority":100}'
```

`POST /api/v1/presets` принимает как «голый» spec, так и обёртку `{"spec": {...}}`.
Повторное сохранение той же пары `(name, version)` → `409`. Хотите изменить поведение —
поднимайте `version`.

---

## 2. Верхний уровень spec

| Поле | Тип | Дефолт | Смысл |
|---|---|---|---|
| `name` | str | — | имя; вместе с `version` образует уникальный ключ |
| `version` | int | `1` | версия; `load_preset(name=…)` берёт **максимальную включённую** |
| `description` | str\|null | `null` | показывается в UI |
| `steps` | list | — | непустой список шагов, `id` уникальны |
| `requires_gpu` | bool | `false` | задача не берётся воркером без свободного GPU-слота |
| `gpu_sessions` | int | **`1`** | сколько GPU-слотов занимает задача (см. §3 — важно!) |
| `cpu_cost` | int | `1` | сколько CPU-слотов занимает задача |
| `selector` | dict[str,str] | `{}` | требование к меткам воркера (см. §3) |
| `max_attempts` | int | `3` | попытки для задач из **watcher/schedule** (см. §10) |
| `timeout_s` | int\|null | `null` | зарезервировано: в коде сейчас **не применяется** |

Жёсткая валидация (`PresetSpec._validate`, отклоняет сохранение):
* пустой `steps` или повторяющиеся `id`;
* неизвестный `id` шага — допустимы только `acquire, probe, transcode, thumbnail, verify, publish, notify`;
* `publish` без `acquire`/`transcode` в списке;
* у шага `publish` обязательны `storage` **и** `path`;
* у шага `transcode` обязателен блок `video`;
* `scale` требует `width` или `height`.

Автоматика: если ни один шаг не использует `engine: ffmpeg` (`GPU_ENGINES = {"ffmpeg"}`),
то `requires_gpu` принудительно сбрасывается в `false`, а из `selector` убирается ключ `gpu`.
Если `requires_gpu: true` — в `selector` добавляется `gpu: nvidia`.

> `engine: ffmpeg` у шага `probe` тоже считается «GPU-движком» для этого правила.

---

## 3. Планирование: чтобы задачу вообще взяли

Очередь (`mf_core/queue.py`, `CLAIM`) отбирает задачу так:

```sql
WHERE state='queued' AND run_after <= now()
  AND CAST(:labels AS jsonb) @> j.selector      -- метки воркера ⊇ selector
  AND (NOT j.requires_gpu OR :gpu_free > 0)
  AND j.gpu_sessions <= :gpu_free               -- ← безусловно!
  AND j.cpu_cost    <= :cpu_free
```

### ⚠️ Главная грабля: `gpu_sessions` по умолчанию = 1

У CPU-воркера `gpu_free = 0`, поэтому **любой пресет без явного `"gpu_sessions": 0`
никогда не будет взят CPU-воркером** — задача вечно висит в `queued` без ошибок.

```jsonc
{ "name": "cpu_only", "requires_gpu": false, "gpu_sessions": 0, "cpu_cost": 4, ... }
```

Это касается и встроенных пресетов `proxy_1080p_cpu`, `imx50_pal_ffmbc`,
`stream_capture`, `fetch_only` — они не задают `gpu_sessions`. На CPU-ферме их нужно
переопределить (сохранить свою версию с `gpu_sessions: 0`).

### Метки воркера (`Hardware.labels()`)

| Ключ | Значение | Когда есть |
|---|---|---|
| `arch` | `platform.machine()`, напр. `x86_64` | всегда |
| `gpu` | `nvidia` | только если CUDA реально доступна |
| `nvenc` | список через запятую, напр. `av1_nvenc,h264_nvenc,hevc_nvenc` | CUDA |
| `nvdec` | список через запятую | CUDA |
| `gpu_model` | имя первой GPU, напр. `NVIDIA L40` | CUDA |

Сравнение **точное** (`@>`), поэтому `"selector": {"nvenc": "h264_nvenc"}` не совпадёт
со строкой `av1_nvenc,h264_nvenc,hevc_nvenc`. Для адресации используйте `arch`, `gpu`,
`gpu_model`.

> Ещё одна грабля встроенного `imx50_pal_ffmbc`: у него `selector: {"gpu": "nvidia"}`
> при `requires_gpu: false`. Такой пресет поедет **только на CUDA-ноду**, хотя кодирует
> на CPU. Уберите `selector` в своей версии.

### Стоимость слотов

`cpu_cost` — «вес» задачи: при `MF_CPU_SLOTS=4` и `cpu_cost=4` воркер возьмёт одну такую
задачу; `cpu_cost=1` — до четырёх параллельно. `gpu_sessions` — сколько NVENC-сессий
резервируется (`MF_GPU_SLOTS`, `MF_NVENC_SESSION_LIMIT`).

---

## 4. Шаги конвейера

Порядок выполнения = порядок в списке. Вклад в общий прогресс (`worker/context.py`):

| Шаг | Вес | Что делает |
|---|---|---|
| `acquire` | 10 | достаёт источник: yt-dlp / HTTP / хранилище / прямой поток |
| `probe` | 2 | `ffprobe` + при необходимости `idet`; пишет `asset.probe` |
| `transcode` | 75 | ffmpeg / ffmbc; loudnorm pass 1 при `ebu_r128` |
| `thumbnail` | 3 | JPEG-превью |
| `verify` | 2 | проверки результата по `ffprobe` |
| `publish` | 8 | загрузка в хранилище + запись `artifact` |
| `notify` | 1 | webhook |

Пропущенные шаги просто не выполняются. Шаг с неизвестным `id` не пройдёт валидацию.

> **`capture` не является шагом.** В `worker/steps.py` обработчик есть, но `STEP_IDS`
> его не содержит —_spec с `{"id":"capture"}` не сохранится. Захват живого потока
> делается через `acquire` (yt-dlp `live` или прямой URL). Значение `kind` у задачи
> (`transcode|capture|fetch|probe`) — это метка для метрик, конвейер определяют шаги.

### 4.1 `acquire`

| Поле | Значения | Смысл |
|---|---|---|
| `engine` | `ytdlp` \| `ffmpeg` \| omit | omit → авто: web-страница = yt-dlp, прямой файл/поток = нет |
| `mode` | `staged` (деф.) \| `stream` | `stream` — не скачивать, отдать URL дальше в ffmpeg |
| `resume` | bool, деф. `true` | докачка (`--continue` / Range / resume в хранилище) |
| `live` | bool | live-трансляция (yt-dlp) |
| `live_from_start` | bool | `--live-from-start` |
| `max_duration_s` | int | `--download-sections *0-N` |
| `format` | str | селектор формата yt-dlp, напр. `bv*+ba/b` |
| `playlist` | bool | `--yes-playlist` / `--no-playlist` |
| `cookies_file` | str | путь к cookies **внутри контейнера воркера** |
| `archive_file` | str | `--download-archive` |

Автоопределение «прямого» источника: схема `rtmp/rtmps/rtsp/srt/mms/mmsh` или расширение
`.m3u8 .mpd .mp4 .mkv .mov .ts .m4v .webm .mp3 .m4a`. Всё остальное уходит в yt-dlp.

Источник берётся из `params.url` → `params.input_uri` → `asset.uri`.
Домены ограничиваются `MF_EGRESS_ALLOW_DOMAINS`, приватные IP — `MF_EGRESS_BLOCK_PRIVATE_IP`.

> `mode: "stream"` + `publish` без `transcode` не работает: публиковать нечего
> (локального файла нет). Либо `staged`, либо добавьте `transcode`.

### 4.2 `probe`

`engine: ffmpeg` (используется `ffprobe`). Полей настройки нет.
Дополнительный `idet` (150 кадров) запускается, если у `transcode` стоит
`deinterlace: "auto"`, а `field_order` в контейнере не определён; отключается
`params.idet = false`.

### 4.3 `transcode`

Общие поля: `engine` (`ffmpeg` деф. / `ffmbc`), `hwaccel` (`auto|cuda|cpu`),
`fallback_to_cpu` (деф. `true`), `deinterlace` (`off|auto|force`), `video`, `audio`,
`scale`, `container`, `extra_in`, `extra_out`.

**ffmpeg.** Итоговая команда: `-hide_banner -loglevel level+$MF_MEDIA_LOGLEVEL
-progress pipe:1 -nostats -y` → hwaccel → вход → `-map 0:v:0` → фильтры → видео →
аудио → `-map_metadata 0 -map_chapters 0` → `-f <контейнер>` → `extra_out` → файл.

**ffmbc (IMX/D-10).** Дополнительные поля шага:

| Поле | Значения |
|---|---|
| `profile` | `imx30`/`imx50` (префикс `imx` включает режим D-10) |
| `standard` | `pal` (720x608@25) \| `ntsc` (720x512@29.97) |
| `bitrate_mbps` | `30` \| `40` \| `50` |
| `audio_channels` | `2` \| `4` \| `8` |

ffmbc — legacy-форк FFmpeg: набор флагов подбирается пробой бинарника
(`mf_core/media/ffmbc.py`), GPU не используется никогда. peculiarities вашей сборки
видны в логе воркера событием `ffmbc_caps` и в деталях задачи в строке `$ ffmbc …`.

**Когда включается CUDA** (`Hardware.decide`) — по порядку отказа:
`hwaccel=cpu` → `video.copy` → нет CUDA → нет нужного `_nvenc` → у источника есть
`rotation` → HDR + `tonemap` → мало свободной VRAM (`MF_GPU_MIN_FREE_MEM_MB`).
Если всё ок — выбирается GPU с наибольшей свободной памятью; декод на CUDA
включается только при наличии `<codec>_cuvid`, иначе CPU-декод + `hwupload_cuda`.

При `hwaccel: "cuda"` и недоступной CUDA: `fallback_to_cpu: true` → шаг
перезапускается на CPU (событие `hw_fallback`), `false` → ошибка `hwaccel`.

### 4.4 `thumbnail`

`at` — список отметок: проценты (`"10%"`) или секунды (`"12.5"`). Дефолт `["10%"]`.
Ширина превью фиксирована — 640 px, высота считается по аспекту. Файлы
`thumb_NN.jpg` публикуются вместе с результатом как `{base}_thumb_NN.jpg`.

### 4.5 `verify`

`checks` — список строк. Флаги: `has_video`, `has_audio`, `no_audio`, `has_subtitles`.
Сравнения: `<метрика><оператор><число>`, операторы `<= >= == < >`.

Метрики: `duration`, `size` (байты), `bitrate`, `width`, `height`, `fps`,
`audio_streams`, а также флаги выше. Особый случай — `duration_delta<=1.0`
(расхождение с длительностью источника).

```json
"checks": ["has_video", "has_audio", "duration_delta<=1.0", "height==1080", "size>1024"]
```

Неизвестная метрика или нераспознанная строка = **провал** проверки
(`source_invalid`, без ретраев). Проверяется результат `transcode`, иначе `acquire`.

### 4.6 `publish`

| Поле | Смысл |
|---|---|
| `storage` | **имя** хранилища из `/storages` (обязательно) |
| `path` | шаблон относительного пути (обязательно), см. §6 |
| `on_conflict` | `skip` (деф.) \| `overwrite` \| `version` (`_v2`, `_v3`, …) |
| `checksum` | `true` → считать SHA-256 и записать в `artifact.checksum` |

Пишет `artifact` (роль `output` + `thumbnail`), переводит ассет в `done`.
Цель можно переопределить на задачу: `params.output = {"storage": "...", "path": "..."}`.

### 4.7 `notify`

`url` (поле шага) или `params.notify_url`. POST JSON:
`{"job_id", "state": "succeeded", "artifacts": [...], "metrics": {...}}`, таймаут 10 с.
Без URL шаг помечается `skipped`.

---

## 5. Блоки `video`, `audio`, `scale`

### `video`

| Поле | Дефолт | Примечание |
|---|---|---|
| `codec` | `h264_nvenc` | целевой кодек **для CUDA** |
| `cpu_codec` | `libx264` | кодек **для CPU** (используется при fallback и `hwaccel=cpu`) |
| `rc` | `vbr` | `vbr` \| `cbr` \| `cq` \| `constqp` |
| `bitrate` | `6M` | `50M`, `6M`, `1500k` … |
| `maxrate` / `bufsize` | `null` | VBV |
| `cq` | `null` | для `cq`/`constqp` (если не задан — 23) |
| `preset` | `p5` | NVENC `p1…p7`; для libx264/libx265 маппится (см. ниже) |
| `profile` | `null` | напр. `high` |
| `gop` | `50` | `-g` |
| `bframes` | `2` | `-bf`; для `av1_nvenc` опускается |
| `pix_fmt` | `yuv420p` | для CPU добавляется `-pix_fmt`; для IMX — `yuv422p` |
| `copy` | `false` | `-c:v copy`, фильтры и hwaccel отключаются |

Что реально уходит в команду (`media/args.py::rate_args`):

| `rc` | CUDA | CPU |
|---|---|---|
| `vbr` | `-rc vbr` + bitrate/maxrate/bufsize | bitrate/maxrate/bufsize |
| `cbr` | `-rc cbr` + bitrate/maxrate/bufsize | bitrate/maxrate/bufsize |
| `cq` | `-rc vbr -cq N -b:v 0` | `-crf N` |
| `constqp` | `-rc constqp -qp N` | `-qp N` |

Маппинг `preset` для libx264/libx265:
`p1→veryfast, p2→faster, p3→fast, p4→medium, p5→medium, p6→slow, p7→veryslow`.

> На CPU используется `cpu_codec`, а не `codec`. Если оставить `cpu_codec` по умолчанию,
> CPU-пресет с `codec: hevc_nvenc` закодирует в **libx264**. Задавайте оба явно.

### `audio` (список)

| Поле | Дефолт |
|---|---|
| `codec` | `aac` |
| `bitrate` | `192k` |
| `channels` | `2` |
| `sample_rate` | `48000` |
| `loudnorm` | `off` \| `ebu_r128` |
| `copy` | `false` |
| `map` | `0:a?` |

Каждый элемент = отдельная дорожка (`-c:a:0`, `-c:a:1`, …).

> **Пустой `audio` — это не «без звука»**, а `-map 0:a? -c:a copy` (копирование).
> Чтобы убрать звук: `"extra_out": ["-an"]`.

`ebu_r128` включает двухпроходный loudnorm: pass 1 измеряет **дорожку `0:a:0`**,
полученные значения применяются ко всем дорожкам с `loudnorm: ebu_r128`
(целевые I=-23, LRA=7, TP=-2).

### `scale`

| Поле | Дефолт | Смысл |
|---|---|---|
| `width` / `height` | — | нужен хотя бы один |
| `mode` | `fit` | `fit` — вписать; `fill` — покрыть с кропом; `exact` — как задано |
| `keep_aspect` | `true` | `false` → точные размеры без учёта аспекта |
| `hw` | `auto` | `cpu` — принудительно CPU-масштабирование даже при CUDA-декоде |

Размеры округляются до чётных. На CUDA используется `scale_npp` (если есть) иначе
`scale_cuda`; при отсутствии CUDA-фильтров — CPU-цепочка с `hwdownload/hwupload_cuda`.

### `container`

`mp4→mp4, mov→mov, mkv→matroska, mxf→mxf, mxf_d10→mxf_d10, ts→mpegts, webm, mp3, wav, flac, hls`.
Не задан → `-f` не добавляется, формат определяется расширением. Имя промежуточного
файла — `output.<ext>` (дефолт `mkv`).

### `extra_in` / `extra_out`

Списки аргументов, вставляются дословно перед `-i` и перед именем выходного файла.
Это escape hatch для всего, чего нет в схеме:

```json
"extra_out": ["-movflags", "+faststart", "-metadata", "comment=mediafarm"]
```

Для ffmbc используйте legacy-формы (например `["-map", "0:1"]`, а не `0:a:0`).

---

## 6. Шаблоны путей `publish.path`

Токены (`storage/template.py`), неизвестный токен → ошибка `config_invalid`:

| Токен | Пример |
|---|---|
| `{yyyy}` `{yy}` `{mm}` `{dd}` `{hh}` | `2026` `26` `11` `19` `12` |
| `{date}` | `2026-11-19` |
| `{ts}` | unix-время, `1795000000` |
| `{asset.name}` | имя файла с расширением |
| `{asset.stem}` | имя без расширения |
| `{asset.uri}` | полный URI источника |
| `{preset.name}` | имя пресета |
| `{job.id}` | UUID задачи |
| `{meta.<ключ>}` | любое поле метаданных ассета / info.json yt-dlp |

Правила: части санитизируются (`[^\w.\-]+ → _`, обрезка до 180 символов), ведущий `/`
убирается, `..` запрещён. Время — UTC на момент публикации.

```
{yyyy}/{mm}/{asset.stem}_1080p.mp4
{yyyy}/{mm}/{dd}/{asset.stem}_{ts}.mkv
incoming/{asset.name}
{meta.channel}/{asset.stem}.mkv
```

`{job.id}` доступен только на этапе публикации — в ключе идемпотентности такие шаблоны
участвуют как строка шаблона (job.id ещё неизвестен при постановке задачи).

---

## 7. Оверрайды и `params` задачи

`params.overrides` — точечная правка шагов без нового пресета (deep merge):

```json
{
  "preset_name": "proxy_1080p_nvenc",
  "url": "https://example.com/a.mp4",
  "params": {
    "overrides": {"transcode": {"video": {"bitrate": "10M"}, "scale": {"height": 720}}},
    "output": {"storage": "out", "path": "adhoc/{asset.stem}_720p.mp4"},
    "idet": false
  }
}
```

Словари сливаются рекурсивно, **списки заменяются целиком** (переопределяя `audio`,
задайте весь список). Оверрайд неизвестного шага игнорируется.

Поля `params`, которые читает код:

| Ключ | Где | Смысл |
|---|---|---|
| `url` / `input_uri` | acquire | источник |
| `asset_meta` | publish | метаданные для шаблонов |
| `overrides` | постановка задачи | правка spec |
| `output` | publish | переопределение `storage`/`path` |
| `idet` | probe | `false` — не запускать анализ чересстрочности |
| `notify_url` | notify | адрес webhook |
| `log_storage` | воркер | куда выгрузить `*.log` задачи |

---

## 8. Идемпотентность и повторный запуск

Ключ = `sha256(identity_ассета_или_uri | preset.name | preset.version | output_uri)`.
Повторная постановка той же комбинации **не создаёт** новую задачу
(`ON CONFLICT DO NOTHING`, API вернёт `created: false`).

Чтобы прогнать заново:
* поднять `version` пресета, либо
* изменить `params.output.path`, либо
* использовать «Перезапустить» (`/jobs/{id}/retry`) для `failed`/`cancelled`.

---

## 9. Папки наблюдения, парсеры, расписания

* **Папка** (`/folders`) ссылается на `preset_id`; `job_template` добавляет `params`,
  `overrides`, `priority`, `kind`, `log_storage`, а также `concurrency_key` /
  `max_concurrency` для ограничения параллельности.
* **Парсер** (`parser_id`: `csv`, `json`, `xml`, `m3u8`, `mpd`, свои через entry-point
  `mediafarm.parsers`) может для каждой строки манифеста задать `preset_name`,
  `priority`, `output`, `params`, `identity` — то есть **пресет на источник**.
  Проверить без постановки задач: `/folders/{id}/dry-run`.
* **Расписание** (`/schedules`, cron 5–6 полей) использует `job_template.preset_name`
  или `preset_id` (+ `overrides`), берёт `max_attempts` из пресета.

---

## 10. Что проверяется, а что только предупреждает

`POST /presets/validate` (`ui/services.py::validate_preset`) сравнивает spec с
возможностями **онлайн-воркеров** и возвращает `warnings`, но **не блокирует** сохранение:

* `ffmbc: только CPU`;
* `codec *_nvenc` нет ни на одном воркере → будет fallback CPU;
* нет CUDA-фильтров → масштабирование на CPU;
* `requires_gpu`, а GPU-воркеров нет → задача будет ждать.

Жёстко валидируется только схема (§2). Обратите внимание: `max_attempts` из пресета
применяется к задачам из watcher и расписаний; при создании задачи через UI/API
используется `max_attempts` из тела запроса `JobCreate` (дефолт 3).

---

## 11. Рецепты

### CPU-прокси H.264 1080p (без GPU)

```json
{
  "name": "proxy_1080p_cpu_v2",
  "version": 2,
  "description": "CPU x264 1080p, 4 слота",
  "requires_gpu": false,
  "gpu_sessions": 0,
  "cpu_cost": 4,
  "steps": [
    {"id": "acquire", "mode": "staged", "resume": true},
    {"id": "probe", "engine": "ffmpeg"},
    {"id": "transcode", "engine": "ffmpeg", "hwaccel": "cpu", "deinterlace": "auto",
     "video": {"codec": "libx264", "cpu_codec": "libx264", "rc": "cq", "cq": 23,
               "preset": "p4", "profile": "high", "gop": 50, "pix_fmt": "yuv420p"},
     "scale": {"height": 1080, "mode": "fit"},
     "audio": [{"codec": "aac", "bitrate": "192k", "channels": 2}],
     "container": "mp4", "extra_out": ["-movflags", "+faststart"]},
    {"id": "verify", "checks": ["has_video", "has_audio", "duration_delta<=1.0", "height==1080"]},
    {"id": "publish", "storage": "out", "path": "{yyyy}/{mm}/{asset.stem}_1080p.mp4",
     "on_conflict": "skip"}
  ]
}
```

### NVENC 1080p с fallback на CPU

```json
{
  "name": "proxy_1080p_nvenc_v2", "version": 2,
  "requires_gpu": true, "gpu_sessions": 1, "cpu_cost": 2,
  "steps": [
    {"id": "acquire", "mode": "staged"},
    {"id": "probe", "engine": "ffmpeg"},
    {"id": "transcode", "engine": "ffmpeg", "hwaccel": "auto", "fallback_to_cpu": true,
     "deinterlace": "auto",
     "video": {"codec": "h264_nvenc", "cpu_codec": "libx264", "rc": "vbr",
               "bitrate": "6M", "maxrate": "8M", "bufsize": "12M",
               "preset": "p5", "profile": "high", "gop": 50, "bframes": 2},
     "scale": {"height": 1080, "mode": "fit"},
     "audio": [{"codec": "aac", "bitrate": "192k", "channels": 2}],
     "container": "mp4", "extra_out": ["-movflags", "+faststart"]},
    {"id": "thumbnail", "engine": "ffmpeg", "at": ["10%", "50%"]},
    {"id": "verify", "checks": ["has_video", "has_audio", "duration_delta<=1.0", "size>1024"]},
    {"id": "publish", "storage": "out", "path": "{yyyy}/{mm}/{asset.stem}_1080p.mp4"}
  ]
}
```

### IMX 50 PAL MXF (ffmbc, только CPU)

```json
{
  "name": "imx50_pal_ffmbc_v2", "version": 2,
  "description": "IMX 50 Mbit/s PAL MXF OP1a",
  "requires_gpu": false, "gpu_sessions": 0, "cpu_cost": 2,
  "selector": {},
  "steps": [
    {"id": "acquire", "mode": "staged"},
    {"id": "probe", "engine": "ffmpeg"},
    {"id": "transcode", "engine": "ffmbc", "hwaccel": "cpu", "container": "mxf",
     "profile": "imx50", "standard": "pal", "bitrate_mbps": 50, "audio_channels": 2,
     "video": {"codec": "mpeg2video", "cpu_codec": "mpeg2video", "pix_fmt": "yuv422p",
               "bitrate": "50M"}},
    {"id": "verify", "checks": ["has_video", "has_audio", "height==608"]},
    {"id": "publish", "storage": "out", "path": "{yyyy}/{mm}/{asset.stem}_IMX50.mxf",
     "on_conflict": "version", "checksum": true}
  ]
}
```

### Архив с нормализацией громкости

```json
{
  "name": "loudnorm_archive_v2", "version": 2,
  "requires_gpu": true, "gpu_sessions": 1, "cpu_cost": 2,
  "steps": [
    {"id": "acquire", "mode": "staged"},
    {"id": "probe", "engine": "ffmpeg"},
    {"id": "transcode", "engine": "ffmpeg", "hwaccel": "auto",
     "video": {"codec": "hevc_nvenc", "cpu_codec": "libx265", "rc": "vbr",
               "bitrate": "8M", "preset": "p5", "gop": 50},
     "audio": [{"codec": "aac", "bitrate": "192k", "channels": 2, "loudnorm": "ebu_r128"}],
     "container": "mkv"},
    {"id": "verify", "checks": ["has_video", "has_audio"]},
    {"id": "publish", "storage": "out", "path": "{yyyy}/{mm}/{asset.stem}_norm.mkv"}
  ]
}
```

### Скачать web-источник без перекодирования

```json
{
  "name": "fetch_only_v2", "version": 2,
  "requires_gpu": false, "gpu_sessions": 0, "cpu_cost": 1,
  "steps": [
    {"id": "acquire", "engine": "ytdlp", "mode": "staged", "resume": true,
     "format": "bv*+ba/b"},
    {"id": "probe", "engine": "ffmpeg"},
    {"id": "verify", "checks": ["size>1024"]},
    {"id": "publish", "storage": "out", "path": "incoming/{asset.name}", "on_conflict": "skip"}
  ]
}
```

### Захват live-потока на 10 минут

```json
{
  "name": "live_10min", "version": 1,
  "requires_gpu": false, "gpu_sessions": 0, "cpu_cost": 1,
  "steps": [
    {"id": "acquire", "engine": "ytdlp", "mode": "staged", "live": true,
     "live_from_start": false, "max_duration_s": 600},
    {"id": "probe", "engine": "ffmpeg"},
    {"id": "verify", "checks": ["size>1024"]},
    {"id": "publish", "storage": "out",
     "path": "{yyyy}/{mm}/{dd}/{asset.stem}_{ts}.mkv", "on_conflict": "version"},
    {"id": "notify", "url": "https://hooks.example.com/mediafarm"}
  ]
}
```

---

## 12. Подводные камни (сводка)

1. **`gpu_sessions` по умолчанию 1** → CPU-пресет без `gpu_sessions: 0` висит в очереди
   навсегда. Касается и части встроенных пресетов (§3).
2. `imx50_pal_ffmbc` из встроенных имеет `selector: {"gpu": "nvidia"}` — уедет только
   на CUDA-ноду.
3. На CPU кодирует `cpu_codec`, а не `codec`.
4. Пустой `audio` = копирование звука; для «без звука» нужен `extra_out: ["-an"]`.
5. `capture` нельзя использовать как `id` шага; `kind` задачи — только метка.
6. `timeout_s` в схеме есть, но нигде не применяется.
7. `selector.nvenc`/`nvdec` — строки со списками через запятую, точное сравнение.
8. Списки в `overrides` заменяются целиком, словари — сливаются.
9. `mode: "stream"` несовместим с `publish` без `transcode`.
10. Неизвестная метрика в `verify.checks` = провал задачи, а не предупреждение.
11. loudnorm измеряет только первую дорожку, применяет ко всем помеченным.
12. Ширина превью всегда 640 px.
13. Повтор той же комбинации источник+пресет+версия+путь не создаёт задачу (§8).
14. `cookies_file`/`archive_file` — пути внутри контейнера воркера, не на хосте.

---

## 13. Чек-лист перед сохранением

- [ ] `name` + новая `version` (или это осознанное обновление существующей пары)
- [ ] CPU-пресет: `requires_gpu: false` **и** `gpu_sessions: 0`
- [ ] GPU-пресет: `requires_gpu: true`, `gpu_sessions` по числу NVENC-сессий
- [ ] `cpu_cost` соответствует желаемой параллельности при `MF_CPU_SLOTS`
- [ ] у `transcode` заданы и `codec`, и `cpu_codec`
- [ ] `publish.storage` — существующее **имя** хранилища, `path` — валидный шаблон
- [ ] `verify.checks` используют только известные метрики
- [ ] нажали «Проверить» и прочитали `warnings`
- [ ] прогнали одну задачу и посмотрели логи инструментов в деталях задачи