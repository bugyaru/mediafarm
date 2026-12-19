# Развёртывание в Kubernetes (Helm)

Чарт: **`deploy/helm/mediafarm`** (v0.2.0). Полный конвейер MediaFarm: миграционная
Job, UI (+Service+Ingress), Watcher, Worker-CPU, опционально Worker-CUDA, секреты/конфиг,
PDB, опционально KEDA, Prometheus-оператор (2×ServiceMonitor) и NetworkPolicy.

| Ресурс | Когда создаётся | Имя (release `mf`) |
|---|---|---|
| Job миграций | всегда (helm-hook pre-install/pre-upgrade) | `mf-mediafarm-migrate-<revision>` |
| Deployment+Service+Ingress UI | Ingress — при `ui.ingress.enabled` | `mf-mediafarm-ui` |
| Deployment Watcher | всегда | `mf-mediafarm-watcher` |
| Deployment Worker-CPU | всегда | `mf-mediafarm-cpu` |
| Deployment Worker-CUDA | `workerCuda.enabled=true` | `mf-mediafarm-cuda` |
| ConfigMap / Secret | Secret — если `existingSecret=""` | `mf-mediafarm-config` / `mf-mediafarm-secrets` |
| PodDisruptionBudget (ui, watcher) | `pdb.enabled` (по умолчанию ✓) | `mf-mediafarm-ui` / `-watcher` |
| ScaledObject + TriggerAuthentication | `keda.enabled` | `mf-mediafarm-cpu` (и `-cuda`, если GPU-парк включён) |
| Service(headless) + 2×ServiceMonitor | `monitoring.enabled` | `mf-mediafarm-metrics`, `-`, `-ui` |
| NetworkPolicy | `networkPolicy.enabled` | `mf-mediafarm-default` |

## 1. Предварительные требования

- Kubernetes ≥ 1.27, helm 3;
- **образы**. По умолчанию чарт тянет публичные `ghcr.io/bugyaru/mf-{ui,watcher,mf-wrk-cpu,mf-wrk-gpu,migrations}:latest`
  (публикация — `scripts/publish_ghcr.sh`, см. [Development.md](Development.md)). Для приватного
  registry: `image.repository`, `image.tag`, при необходимости `image.names.*` и `imagePullSecrets`.
 media-base — промежуточный build-слой, чарту не нужен;
- **PostgreSQL 16** — чарт БД не деплоит (CloudNativePG/Zalando/managed); строка
  подключения — `secrets.dbDsn`;
- для S3/MinIO-хранилищ — доступ из подов (+правило egress при включённом NetworkPolicy);
- для GPU-воркеров: NVIDIA device plugin (`runtimeClass: nvidia`), метка ноды
  `nvidia.com/gpu.present=true` (или своя в `workerCuda.nodeSelector`);
- опционально: KEDA (+postgresql scaler), Prometheus-оператор (CRD `ServiceMonitor`).

## 2. Быстрая установка

```bash
# секреты обязательны: заглушки из values чарт честно смонтирует, но приложение
# не стартует (валидаторы, §3.1). Генерируем и ставим:
helm upgrade --install mf deploy/helm/mediafarm -n mediafarm --create-namespace \
  --set secrets.dbDsn="$DB_DSN" \
  --set secrets.uiSecretKey="$(openssl rand -base64 48 | tr '+/' '-_')" \
  --set secrets.internalToken="$(openssl rand -base64 24 | tr '+/' '-_')" \
  --set secrets.uiBootstrapPassword="$(openssl rand -base64 18 | tr -d '=+/')" \
  --set secrets.kedaConnection="$KEDA_PG_DSN" \
  --set config.MF_UI_BASE_URL="https://mf.example.com" \
  --set ui.ingress.host=mf.example.com \
  --set 'ui.ingress.tls[0].secretName=mf-tls' --set 'ui.ingress.tls[0].hosts[0]=mf.example.com' \
  --wait
```

Проверка: `kubectl -n mediafarm get pods,job,svc,ing`, UI `/login` отвечает 200/302,
воркеры видны в UI на `/workers` со state `online`.

## 3. Секреты: два способа

### 3.1 Через `secrets.*` (Secret создаёт чарт)

Ключи Secret'а `mf-mediafarm-secrets`: `db-dsn`, `ui-secret-key`, `ui-bootstrap-password`,
`internal-token`, `keda-connection` + произвольные пары из `secrets.storage` (ключ = имя
env-переменной). **⚠ валидаторы конфигурации блокируют запуск** на заглушках
(`uiSecretKey: change-me…`, `internalToken: internal-dev-token`,
`uiBootstrapPassword: admin-password-123`) — поды UI упадут в `CrashLoopBackOff` с внятным
текстом в логах. Дефолты values — только чтобы «пощупать» install.

### 3.2 Внешний Secret: `existingSecret`

`--set existingSecret=my-mf-secret` — чарт Secret не создаёт. **Контракт ключей** внешнего
Secret'а — тот же (см. 3.1). Произвольные ключи (секреты хранилищ `MF_SECRET_<REF>`,
`MF_UI_OIDC_CLIENT_SECRET`, …) добавляются теми же literal'ами и попадают в контейнеры
через `envFrom`:

```bash
kubectl -n mediafarm create secret generic my-mf-secret \
  --from-literal=db-dsn='postgresql+asyncpg://…' \
  --from-literal=ui-secret-key="$(openssl rand -base64 48 | tr '+/' '-_')" \
  --from-literal=internal-token="$(openssl rand -base64 24 | tr '+/' '-_')" \
  --from-literal=ui-bootstrap-password="$(openssl rand -base64 18 | tr -d '=+/')" \
  --from-literal=keda-connection='postgresql://…' \
  --from-literal=MF_SECRET_IN_SMB_USERNAME=smbguest \
  --from-literal=MF_SECRET_IN_SMB_PASSWORD='…' \
  --from-literal=MF_SECRET_OUT_S3_ACCESS_KEY='…' \
  --from-literal=MF_SECRET_OUT_S3_SECRET_KEY='…' \
  --from-literal=MF_UI_OIDC_CLIENT_SECRET='…'
```

Нюанс: при `existingSecret` чарт не считает checksum внешнего Secret'а — его смена сама
по себе поды не перезапустит. Либо External Secrets operator (обновляет Secret-объект и
может триггернуть rollout), либо `kubectl rollout restart deploy/mf-mediafarm-ui -n mediafarm`.

Ссылка на секрет хранилища в UI «Хранилища» — `secret_ref=env:in_smb` и т.п. (см. Storages.md).

## 4. Справочник values.yaml

| Ключ | Дефолт | Значение |
|---|---|---|
| `image.repository` / `image.tag` | `ghcr.io/bugyaru` / `latest` | общий registry/тег |
| `image.names.{ui,watcher,workerCpu,workerCuda,migration}` | `mf-ui`, `mf-watcher`, `mf-wrk-cpu`, `mf-wrk-gpu`, `mf-migrations` | имена образов; точечно переопределяются `<component>.image.{repository,name,tag}` |
| `image.pullPolicy`, `imagePullSecrets` | `IfNotPresent`, `[]` | стандартные |
| `nameOverride` / `fullnameOverride` | `""` | префикс имён ресурсов |
| `existingSecret` | `""` | внешний Secret вместо `secrets.*` (контракт ключей — §3.2) |
| `secrets.{dbDsn,uiSecretKey,uiBootstrapPassword,internalToken,kedaConnection}` | заглушки | ⚠ §3.1 |
| `secrets.storage` | 4 ключа SMB/S3 | произвольные env-секреты (`MF_SECRET_*`, `MF_UI_OIDC_CLIENT_SECRET`, …) |
| `config` | `MF_LOG_FORMAT`, `MF_UI_BASE_URL`, poll/backlog/retention | любые `MF_*` → ConfigMap; читают все сервисы через envFrom. Полная таблица — [Configuration.md](Configuration.md) |
| `ui.{replicas,port}` | 2 / 8080 | UI stateless: лидер control plane выбирается advisory lock'ом в Postgres |
| `ui.service.{type,annotations}` | `ClusterIP`, `{}` | сервис (LoadBalancer/annotations при необходимости) |
| `ui.ingress.{enabled,className,host,annotations,tls}` | `true`, `nginx`, `mediafarm.local`, `{}`, `[]` | `tls`: `[{secretName, hosts:[…]}]`; сам TLS-сертификат — ваш (cert-manager и т.п.) |
| `ui.{nodeSelector,tolerations,affinity,podAnnotations,resources}` | — | стандартные |
| `watcher.{replicas,metricsPort,…}` | 2 / 9101 | лишние реплики пропускают чужие папки (advisory lock) |
| `workerCpu.{replicas,cpuSlots,metricsPort,scratchSize,onSigterm,preStopDrain,terminationGraceSeconds}` | 2 / 4 / 9100 / `50Gi` / `drain` / `true` / `1800` | ёмкость = `replicas × cpuSlots`; grace ≥ drain-таймаута приложения (1700 с), иначе SIGKILL посреди ffmpeg |
| `workerCpu.{nodeSelector,tolerations,affinity,podAnnotations,resources}` | — | стандартные |
| `workerCuda.enabled` | true | false — GPU-деплой и его ScaledObject не создаются |
| `workerCuda.{cpuSlots,gpuSlots,nvencSessionLimit,gpuMinFreeMemMb}` | 4 / 6 / 0 / 2000 | `gpuSlots` — NVENC-сессий на под (L40: 6); `nvencSessionLimit: 0` — без доп. программной проверки; `gpuMinFreeMemMb` — порог свободной VRAM для взятия GPU-задачи |
| `workerCuda.{runtimeClassName,nodeSelector,tolerations,resources}` | `nvidia` / `nvidia.com/gpu.present=true` / toleration `nvidia.com/gpu` / `+ nvidia.com/gpu: "1"` | требования NVIDIA device plugin'а |
| `migration.{resources,nodeSelector,tolerations,affinity}` | 100m/128Mi–1cpu/512Mi | Job `alembic upgrade head` (helm-hook, weight −5, перед install/upgrade) |
| `keda.{enabled,minReplicas,maxReplicas,targetQueuePerReplica,cooldownPeriod,cudaCooldownPeriod}` | false / 1 / 20 / "5" / 300 / 600 | CPU: `queued / worker`; GPU: min **0** (scale-to-zero), свой cooldown |
| `monitoring.{enabled,interval,serviceMonitorLabels}` | false / 30s / `{}` | headless svc (worker 9100/watcher 9101) + SM на него + SM на UI `http:/metrics`. Метрики — [Metrics.md](Metrics.md) |
| `networkPolicy.{enabled,extraEgress,extraIngress}` | false / `[]` / `[]` | ⚠ §8 |
| `pdb.{enabled,uiMinAvailable,watcherMinAvailable}` | true / 1 / 1 | для воркеров PDB сознательно нет (у них свой graceful drain) |

## 5. Как это живёт вместе

- **Конфиг меняется — поды перезапускаются сами**: в pod template каждого Deployment'а
  аннотации `checksum/config` (и `checksum/secret`, пока Secret внутренний). Правка
  `config.*`/`secrets.*` → `helm upgrade` → rolling restart без ручного `rollout restart`.
- **Workers**: scratch — `emptyDir` с `sizeLimit` (диск узла, переживает контейнер, но не пода);
  `readOnlyRootFilesystem` + смонтированные `/scratch` и `/tmp`; `worker_id` = имя пода;
  reaper UI сам возвращает lease мёртвых воркеров в очередь; `preStop` (при `preStopDrain=true`)
  выставляет sentinel `.draining` **до** SIGTERM — restart'нувшийся контейнер не начнёт брать
  задачи, пока предыдущий экземпляр их доделывает.
- **Миграции** — helm-hook Job: перед install/upgrade выполняется `alembic upgrade head`.
  Колонки в миграциях добавляются nullable — старые поды переживают окно апгрейда.
- **GPU**: `requires_gpu`-задачи claim'ит только воркер с `gpuSlots>0`; `gpu_sessions`
  учитывается только для GPU-задач (см. Architecture.md).

## 6. Эксплуатация

```bash
# lint/template перед любым деплоем (в Makefile):
make helm-lint
make helm-template | less          # рендер дефолтных values
helm template mf deploy/helm/mediafarm --set keda.enabled=true --set monitoring.enabled=true

# установка/апгрейд идемпотентны:
helm upgrade --install mf deploy/helm/mediafarm -n mediafarm -f my-values.yaml --wait

# статус/диагностика
kubectl -n mediafarm get pods,job,svc,ing,scaledobjects.keda.sh,pdb
kubectl -n mediafarm logs deploy/mf-mediafarm-ui --tail=50
kubectl -n mediafarm describe pod -l app.kubernetes.io/component=worker-cpu   # events

# откат релиза (схему БД этим НЕ откатывать вслепую):
helm history mf -n mediafarm && helm rollback mf <rev> -n mediafarm

# даунгрейд миграций вручную (образ migrations содержит alembic):
kubectl -n mediafarm run mf-downgrade --rm -i --restart=Never \
  --image=ghcr.io/bugyaru/mf-migrations:latest \
  --overrides='{"spec":{"containers":[{"name":"mf-downgrade","image":"ghcr.io/bugyaru/mf-migrations:latest","command":["alembic","downgrade","-1"],"envFrom":[{"secretRef":{"name":"mf-mediafarm-secrets"}}]}]}}'

helm uninstall mf -n mediafarm    # Postgres/MinIO/внешние Secret'ы остаются
```

## 7. Масштабирование и надёжность

- CPU-ёмкость = `replicas × cpuSlots`; KEDA поднимает реплики по `queued / targetQueuePerReplica`;
  вручную: `kubectl scale` (или `--set keda.enabled=false` и свой HPA).
- GPU: `workerCuda.gpuSlots` NVENC-сессий на pod + `gpuMinFreeMemMb` как предохранитель VRAM.
- UI stateless — реплицируйте свободно; Watcher'у хватает одной реплики на шару; inotify:
  следите `fs.inotify.max_user_watches` на узлах.
- Scratch: предупреждение при < `MF_SCRATCH_MIN_FREE_GB` (10) — ставьте `scratchSize` с запасом
  и не занижайте `resources.memory` (ffmpeg буферит).
- `terminationGraceSeconds` worker'а ≥ `drain_timeout_s` (1700 с), иначе kubelet добьёт
  SIGKILL'ом посреди ffmpeg.

## 8. NetworkPolicy: включать осторожно

По умолчанию правила «всё внутри релиза + DNS». **Postgres/S3/IdP почти всегда вне
релиза** — до включения опишите egress/ingress (пример: внешний PostgreSQL `10.20.0.0/16:5432`,
S3 по 443 и ingress-контроллер из другой namespace):

```yaml
networkPolicy:
  enabled: true
  extraEgress:
    - to: [{ipBlock: {cidr: 10.20.0.0/16}}]
      ports: [{protocol: TCP, port: 5432}]
    - to: [{ipBlock: {cidr: 0.0.0.0/0}}]   # внешний S3/MinIO по https (можно сузом)
      ports: [{protocol: TCP, port: 443}]
  extraIngress:
    - from:
        - namespaceSelector:
            matchLabels: {kubernetes.io/metadata.name: ingress-nginx}
      ports: [{protocol: TCP, port: 8080}]
```

## 9. Мониторинг

`monitoring.enabled=true` создаёт headless Service (worker :9100, watcher :9101) и два
ServiceMonitor (второй — UI `http:/metrics`). Нужен Prometheus-оператор; если он выбирает
`ServiceMonitor` по лейблу — добавьте: `monitoring.serviceMonitorLabels.release: prometheus`.
Справочник всех `mf_*` метрик, лейблы и готовые PromQL-алерты (очередь встала, воркеры
молчат, lease reap'ятся, деградация NVENC/VRAM…) — **[Metrics.md](Metrics.md)**.

## 10. First-run

1. Откройте `https://<ingress-host>/login`; `admin` + `secrets.uiBootstrapPassword`
   (если поле пустое при первой установке — сгенерированный пароль в логах пода UI).
2. «Хранилища»: создайте `in` (smb/nfs/local) и `out` (s3) c `secret_ref=env:<REF>` (§3),
   кнопка «Тест» → ok. Пример S3-опций: `{"endpoint": "http://minio.mediafarm.svc:9000", "region": "us-east-1", "verify_tls": false}`.
3. «Пресеты → Загрузить встроенные», затем папка наблюдения с авто-пресетом. Сценарии —
   [UI.md](UI.md) §17, [Folders.md](Folders.md).
4. `config.MF_UI_BASE_URL` обязан совпадать с фактическим https-адресом: от него зависят
   флаг `Secure` у cookie и OIDC redirect.
5. SSO (OIDC): `config.MF_UI_OIDC_ISSUER` / `CLIENT_ID` — в ConfigMap;
   `MF_UI_OIDC_CLIENT_SECRET` — ключ внешнего Secret'а (§3.2) или `secrets.storage` (§3.1),
   попадает в env через `envFrom`. Подробно: [OIDC.md](OIDC.md) §4.2.

## 11. Диагностика

| Симптом | Причина / действие |
|---|---|
| `CrashLoopBackOff` у ui/watcher/worker, в логах «placeholder/задайте…» | не заданы реальные секреты (§3.1) — сгенерируйте и `helm upgrade` |
| ImagePullBackOff | приватный registry без `imagePullSecrets`, или `image.tag/names` не пропущены |
| Job миграций падает при upgrade | `kubectl logs job/mf-mediafarm-migrate-N`; частое — недоступный DSN/стена. `helm rollback` схему БД не откатывает (§6) |
| Задачи `queued` вечно, воркеры online | слоты (`replicas × cpuSlots` исчерпаны)? scratch full? ошибки на `/workers`; KEDA выключен/не видит БД (§8) |
| GPU-задачи не берутся | у cuda-подов `gpuSlots>0`? нет подходящей ноды (nodeSelector/taints); `gpuMinFreeMemMb` выше реальной VRAM; `workerCuda.enabled=false` |
| cuda-под Pending: «RuntimeClass nvidia not found» | нет NVIDIA device plugin / `runtimeClassName` не тот |
| UI отдаёт 502 | readiness `/readyz`: БД/bus доступны, миграции применены? |
| ingress TLS redirect по кругу | `MF_UI_BASE_URL` http при https-ingress → синхронизируйте (§10.4); секрет из `ui.ingress.tls[].secretName` существует |
| KEDA не масштабирует | `keda.enabled`, postgresql scaler, egress scaler'а к БД (§8), `keda-connection` |
| worker-поды reap'ятся (lease_expired) | ожидаемо при смерти пода; если массово — OOM (поднимите `resources.limits.memory`), evictions (PDB для воркеров нет намеренно) |
| задачи перестали браться после restart'а worker-пода | leftover sentinel `.draining` в scratch (in-pod restart): `kubectl exec <pod> -- rm -f /scratch/.draining` или `preStopDrain=false` |
| KEDA cuda minReplicas 0 → долгий первый запуск GPU-задачи | холодный старт ~минута; `cudaCooldownPeriod` занижать не стоит |

## 12. Связанные документы

[Configuration.md](Configuration.md) (все `MF_*`) · [Metrics.md](Metrics.md) (метрики/PromQL) ·
[Security.md](Security.md) · [OIDC.md](OIDC.md) · [RUNBOOK.md](RUNBOOK.md) ·
[Storages.md](Storages.md) · [Deployment-Docker.md](Deployment-Docker.md)
