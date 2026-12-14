# Развёртывание в Kubernetes (Helm)

Чарт: **`deploy/helm/mediafarm`** (v0.1.0). Состав: миграционная Job, UI (Deployment+Service+
Ingress), Watcher, Worker-CPU, опционально Worker-CUDA, секреты/конфиг, опционально KEDA
(hpa по глубине очереди) и Prometheus-мониторинг (ServiceMonitor), NetworkPolicy, PDB.

## 1. Предварительно

- Kubernetes ≥ 1.27, helm 3;
- образы `mediafarm/{ui,watcher,worker,migrations}` собраны и запушены (media-base — промежуточный build-слой, чарту не нужен; либо публичные ghcr.io/bugyaru/*) в ваш
  registry (см. [Development.md](Development.md) раздел 6 / `scripts/build_images.sh`), тег —
  `image.tag`; при приватном registry — `imagePullSecrets`;
- PostgreSQL 16 (отдельно: CloudNativePG/Зорр/managed) **или** свой инстанс в кластере —
  чарт БД не деплоит; подключение через `secrets.dbDsn`;
- для `s3`-хранилищ — S3/MinIO; для GPU-нод — NVIDIA device plugin (`runtimeClass: nvidia`).

## 2. Значения values.yaml (карта)

```yaml
image: {registry: mediafarm, tag: dev, pullPolicy: IfNotPresent}
imagePullSecrets: []
existingSecret: ""            # имя уже созданного Secret → secret.yaml не рендерится
secrets:
  dbDsn: postgresql+asyncpg://mf:***@mediafarm-postgres:5432/mf
  uiSecretKey: ...            # подпись сессий (≥32, см. ⚠ ниже)
  uiBootstrapPassword: ...    # первичный admin
  internalToken: ...          # Bearer /internal/v1 (UI ↔ worker)
  kedaConnection: postgresql://mf:***@host/db?sslmode=disable   # для postgres-scaler
  storage:                    # MF_SECRET_<REF> для хранилищ (smb/s3/…)
    MF_SECRET_IN_SMB_USERNAME: ""
    MF_SECRET_IN_SMB_PASSWORD: ""
    MF_SECRET_OUT_S3_ACCESS_KEY: ""
    MF_SECRET_OUT_S3_SECRET_KEY: ""
config:                       # general-настройки → ConfigMap (см. Configuration.md)
  MF_LOG_FORMAT: json
  MF_UI_BASE_URL: http://mediafarm.local
  MF_WATCHER_POLL_S: "30"
  MF_UI_RETENTION_DAYS: "90"
  # …любой MF_* из Configuration.md
ui: {replicas: 2, port: 8080, ingress: {enabled: true, className: nginx, host: mediafarm.local, tls: []}, resources…}
watcher: {replicas: 2, metricsPort: 9101, resources…}
workerCpu: {replicas: 2, cpuSlots: 4, gpuSlots: 0, scratchSize: 50Gi, onSigterm: drain,
            metricsPort: 9100, resources…}
workerCuda: {enabled: true, replicas: 1, cpuSlots: 4, gpuSlots: 6, nvencSessionLimit: 0,
             gpuMinFreeMemMb: 2000, scratchSize: 200Gi, runtimeClassName: nvidia,
             nodeSelector: {nvidia.com/gpu.present: "true"}, tolerations: [...],
             resources: {... nvidia.com/gpu: "1"}}
keda: {enabled: false, minReplicas: 1, maxReplicas: 20, targetQueuePerReplica: "5"}
monitoring: {enabled: false}      # ServiceMonitor/PodMonitor Prometheus-оператора
networkPolicy: {enabled: false}
pdb: {enabled: true}              # PodDisruptionBudget для ui/workers
```

## ⚠ 3. Секреты обязательны (поведение с 2025-12)

Валидаторы конфигурации **блокируют запуск** при placeholder-значениях:
`secrets.uiSecretKey: change-me-…`, `internalToken: internal-dev-token`,
`uiBootstrapPassword: admin-password-123` — pods уйдут в `CrashLoopBackOff` с текстом
проверки. В проде/стенде обязательно:

```bash
helm upgrade --install mf deploy/helm/mediafarm -n mediafarm --create-namespace \
  --set secrets.dbDsn="$DB_DSN" \
  --set secrets.uiSecretKey="$(openssl rand -base64 48 | tr "+/" "-_")" \
  --set secrets.internalToken="$(openssl rand -base64 24 | tr "+/" "-_")" \
  --set secrets.uiBootstrapPassword="$(openssl rand -base64 18 | tr -d '=+/')" \
  --set config.MF_UI_BASE_URL="https://mf.example.com" \
  --set ui.ingress.host=mf.example.com
```

Ещё чище — управлять Secret снаружи (sealed-secrets/External Secrets/Vault):
`--set existingSecret=my-mf-secret` (секрет должен содержать ключи `db-dsn`, `ui-secret-key`,
`internal-token`, `ui-bootstrap-password`, `keda-connection`, ключи хранилищ — см.
`templates/secret.yaml`). Тогда `secrets.*` в values не трогаем вовсе.

## 4. Что деплоится

| Workload | Особенность |
|---|---|
| Job `migration` | `alembic upgrade head` (image `migrations`). Перед `helm upgrade` убедитесь, что миграции новой версии совместимы с работающими подами (обычно да: колонки добавляются nullable) |
| Deployment `ui` (N≥2) | лидер control plane выбирается advisory-lock'ом в Postgres — реплики безопасны; probes `/readyz` (ready)/`/healthz` |
| Deployment `watcher` (N≥2) | по одной папке сканирует владелец advisory-lock'а, остальные пропускают |
| StatefulSet/Deployment `worker-cpu` / `worker-cuda` | ephemeral-identity: `worker_id` = hostname; reaper подчистит lease при смерти пода; `preStop`/`terminationGracePeriodSeconds` ≈ `drain_timeout_s` (1700с) — задача успеет доделаться или корректно вернётся в очередь; `MF_ON_SIGTERM=drain` уже в env |
| PVC `/scratch` | `workerCpu.scratchSize` / `workerCuda.scratchSize` (локальный SSD предпочтительно) |
| KEDA | ScaledObject: CPU-workler'ы — по `SELECT count(*) FROM job WHERE state='queued' AND NOT requires_gpu` (`targetQueuePerReplica`), CUDA — по `requires_gpu` (min 0, cooldown 600) |
| monitoring | ServiceMonitor для /metrics UI + PodMonitor'ы метрик 9100/9101 (при включённом Prometheus-операторе) |
| networkPolicy | при `enabled` — трафик только внутри release (настройте под ваш ingress/БД) |
| pdb | минимум доступных подов UI/workers при drain узлов |

## 5. Установка / обновление / удаление

```bash
# lint/template перед любым деплоем (в Makefile):
make helm-lint
make helm-template | less

# install/upgrade
helm upgrade --install mf deploy/helm/mediafarm -n mediafarm -f my-values.yaml

# статус
kubectl -n mediafarm get pods,job,svc,ing,pvc
kubectl -n mediafarm logs deploy/mf-ui --tail=50
# worker'ы видны в UI /workers (state=online)

# миграции при откате версии:
kubectl -n mediafarm exec deploy/mf-ui -- alembic downgrade -1   # если образ содержит alembic; иначе job миграций вручную

helm uninstall mf -n mediafarm    # PVC/pgdata/minio остаются
```

## 6. Параметры first-run

1. Откройте `https://<ingress-host>/login`; `admin` + `secrets.uiBootstrapPassword`.
   (Если поле пустое и БД была пуста — пароль напечатан в логах пода UI.)
2. Хранилища: создайте `in` (smb/nfs/local) и `out` (s3) c `secret_ref` и проверьте кнопку «Тест».
3. «Пресеты → Загрузить встроенные», затем папка наблюдения с авто-пресетом — дальше всё
   само; сценарии в [UI.md](UI.md) раздел 17 и [API.md](API.md) раздел 4.
4. S3 `options`: `{"endpoint": "http://minio.mediafarm.svc:9000", "region": "us-east-1", "verify_tls": false}`.
5. `config.MF_UI_BASE_URL` должен совпадать с фактическим https-адресом — иначе cookie
   `Secure` не включится и OIDC redirect слетит.

## 7. Масштабирование и надёжность

- CPU-ёмкость = `replicas × cpuSlots`; очередь растёт — KEDA поднимает реплики
  (`targetQueuePerReplica` ≈ глубина на воркер); вручную: `kubectl scale`.
- GPU: `workerCuda.gpuSlots` сессий на pod; NVENC-лимиты драйвера/`nvencSessionLimit`.
- UI stateless (лидер control plane выбирается в БД) — реплицируйте свободно.
- Watcher'у достаточно одной реплики на шару; inotify-дескрипторы: следите
  `fs.inotify.max_user_watches` на узлах.
- Scratch: предупреждение при < `MF_SCRATCH_MIN_FREE_GB` (10) — не занижайте PVC.
- `terminationGracePeriodSeconds` worker'а ≥ `drain_timeout_s`, иначе kubelet добьёт SIGKILL'ом
  посреди ffmpeg.

## 8. Диагностика

| Симптом | Куда смотреть |
|---|---|
| `CrashLoopBackOff` у ui/watcher/worker | `kubectl logs` — тексты валидаторов секретов («задайте MF_UI_… в docker/.env») или DSN ошибки |
| job не стартует, очередь растёт | worker'ы online на `/workers`? слоты?scratch? `kubectl describe pod` (events, affinity GPU) |
| UI отдаёт 502 | readiness `/readyz` (БД/bus); миграции применены? |
| ingress TLS redirect зациклился | `MF_UI_BASE_URL` https + annotation `nginx.ingress.kubernetes.io/ssl-redirect` |
| KEDA не масштабирует | секрет `keda-connection`, наличие postgres-scaler, query `requires_gpu` |
| worker поды reap'ятся | reaper UI возвращает lease в очередь — это ожидаемо; смотрите `error.code=lease_expired` |

## 9. Связанные документы

[Configuration.md](Configuration.md) · [Security.md](Security.md) ·
[Deployment-Docker.md](Deployment-Docker.md) · [RUNBOOK.md](RUNBOOK.md)
