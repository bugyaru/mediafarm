from __future__ import annotations

import secrets
import socket
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Role = Literal["ui", "watcher", "worker", "migrate", "tool"]
WorkerKind = Literal["cpu", "cuda"]
OnSigterm = Literal["drain", "requeue"]
MediaLogLevel = Literal["quiet", "error", "warning", "info", "verbose", "debug"]

# Известные дефолты из compose/README — с ними запуск запрещён
BLOCKED_SECRETS = frozenset({"change-me-32-bytes-min", "change-me-32-bytes-minimum-length",
                             "internal-dev-token", "admin-password-123"})

class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MF_", env_file=".env", env_file_encoding="utf-8",
        extra="ignore", case_sensitive=False,
    )

    # --- общее ---
    role: Role = "tool"
    db_dsn: str = "postgresql+asyncpg://mf:mf@localhost:5432/mf"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_timeout_s: int = 30
    db_echo: bool = False
    db_statement_timeout_ms: int = 30_000
    log_level: str = "INFO"
    log_format: Literal["json", "console"] = "json"
    secret_provider: Literal["env", "file"] = "env"
    secret_cache_ttl_s: int = 60

    # --- полные логи инструментов (live в деталях задачи) ---
    log_stream: bool = True                 # писать построчные логи инструментов в job_log
    log_flush_interval_s: float = 0.7       # период сброса буфера строк в БД
    log_flush_lines: int = 200              # ...или когда набралось столько строк
    log_max_lines_per_job: int = 200_000    # потолок строк на задачу (защита БД)
    log_line_max_chars: int = 8_000         # обрезка гигантских строк
    log_progress_lines: bool = True         # хранить строки прогресса (stream=progress)
    log_redact: bool = True                 # маскировать пароли/токены/cookie
    log_storage: str | None = None          # хранилище для выгрузки *.log после задачи
    log_retention_days: int = 14            # TTL строк job_log (чистит control plane)

    # --- worker ---
    worker_id: str = Field(default_factory=socket.gethostname)
    kind: WorkerKind = "cpu"
    cpu_slots: int = 4
    gpu_slots: int = 0
    nvenc_session_limit: int = 0          # 0 = без лимита (L40 / professional)
    gpu_min_free_mem_mb: int = 2000
    gpu_max_mem_fraction: float = 0.9
    lease_s: int = 60
    heartbeat_s: int = 5
    idle_poll_s: float = 1.0
    progress_throttle_s: float = 2.0
    stall_timeout_s: int = 120
    on_sigterm: OnSigterm = "drain"
    drain_timeout_s: int = 1700
    scratch: str = "/scratch"
    scratch_min_free_gb: int = 10
    metrics_port: int = 9100
    max_attempts: int = 3

    # --- media tools ---
    probe_timeout_s: int = 60
    probe_analyze_s: int = 10
    ffmpeg_stop_grace_s: int = 10
    media_threads: int = 0          # 0 = авто (ffmpeg сам)
    media_loglevel: MediaLogLevel = "info"   # уровень логов ffmpeg/ffmbc/ffprobe
    ffmpeg_path: str = "/usr/local/bin/ffmpeg"
    ffprobe_path: str = "/usr/local/bin/ffprobe"
    ffmbc_path: str = "/usr/local/bin/ffmbc"
    ffmbc_enabled: bool = True
    exec_bin_allowlist: str = ""    # csv glob для шага exec; пусто = разрешено всё
    ytdlp_path: str = "/usr/local/bin/yt-dlp"
    ytdlp_timeout_s: int = 60
    ytdlp_verbose: bool = False     # --verbose в yt-dlp (очень подробный лог)
    egress_allow_domains: list[str] = Field(default_factory=list)   # [] = разрешить всё
    egress_block_private_ip: bool = True

    # --- storage ---
    storage_chunk_mb: int = 8
    storage_s3_multipart_mb: int = 64
    storage_s3_concurrency: int = 8
    storage_ftp_max_sessions: int = 4
    storage_smb_timeout_s: int = 30
    storage_local_allow_paths: list[str] = Field(default_factory=list)
    storage_tmp_suffix: str = ".part"

    # --- watcher ---
    watcher_poll_s: int = 30
    watcher_max_backlog: int = 5000
    watcher_inotify: bool = True
    watcher_lock_base: int = 727_100
    watcher_refresh_s: int = 15
    watcher_max_entries: int = 5000
    watcher_archive_interval_s: int = 60
    watcher_lock_retry_s: int = 20
    watcher_error_backoff_s: int = 30
    watcher_stability_ttl_s: int = 3600

    # --- ui ---
    # Пусто/placeholder запрещены валидатором; без env — эфемерный ключ на процесс
    # (сессии живут до рестарта). Для прода задайте MF_UI_SECRET_KEY в docker/.env.
    ui_secret_key: str = Field(default_factory=lambda: secrets.token_urlsafe(48))
    ui_host: str = "0.0.0.0"
    ui_port: int = 8080
    ui_session_cookie: str = "mf_session"
    ui_session_ttl_s: int = 86_400
    # rate-limit POST /login: 0 = выключено (см. ui/login_rate.py)
    ui_login_rate_ip_max: int = 10        # попыток с одного IP
    ui_login_rate_ip_window_s: int = 60   # за это время
    ui_login_rate_user_max: int = 5       # попыток на одно имя
    ui_login_rate_user_window_s: int = 300
    ui_leader_lock_key: int = 727_001
    ui_oidc_issuer: str | None = None
    ui_oidc_client_id: str | None = None
    ui_oidc_client_secret: str | None = None
    ui_bootstrap_user: str = "admin"
    ui_bootstrap_password: str | None = None
    ui_internal_token: str | None = None
    ui_base_url: str = "http://localhost:8080"
    ui_retention_days: int = 90
    ui_reaper_interval_s: int = 10
    ui_retention_interval_s: int = 21_600     # purge job_log/job_event/job/audit: раз в 6 ч,
                                              # первый проход — сразу после выбора лидера
    ui_schedule_sync_s: int = 15
    ui_ws_max_clients: int = 200
    ui_log_page_size: int = 500         # строк в одном кадре лога
    ui_log_max_page: int = 5000         # максимум строк за один запрос
    ui_log_ws_clients: int = 100        # одновременных «хвостов» логов

    @field_validator("db_dsn")
    @classmethod
    def _check_dsn(cls, v: str) -> str:
        if not v.startswith(("postgresql+asyncpg://", "postgresql://")):
            raise ValueError("MF_DB_DSN должен быть PostgreSQL DSN (postgresql+asyncpg://)")
        return v

    @field_validator("gpu_slots")
    @classmethod
    def _gpu_nonneg(cls, v: int) -> int:
        if v < 0:
            raise ValueError("MF_GPU_SLOTS >= 0")
        return v

    # Известные дефолты из.compose/README — подпись сессий/internal API с ними запрещена

    @field_validator("ui_secret_key")
    @classmethod
    def _check_ui_secret_key(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("MF_UI_SECRET_KEY пуст: уберите env (эфемерный ключ) или задайте ≥32 символов")
        if v.strip().lower() in BLOCKED_SECRETS or v.strip().lower().startswith("change-me"):
            raise ValueError("MF_UI_SECRET_KEY: placeholder-секрет запрещён — сгенерируйте криптостойкий (openssl rand -urlsafe 48)")
        if len(v.strip()) < 32:
            raise ValueError("MF_UI_SECRET_KEY: минимум 32 символа")
        return v.strip()

    @field_validator("ui_internal_token", mode="before")
    @classmethod
    def _check_internal_token(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None          # internal API тогда 503 (fail-closed)
        v = str(v).strip()
        if v.lower() in BLOCKED_SECRETS:
            raise ValueError("MF_UI_INTERNAL_TOKEN: известный дефолт запрещён")
        if len(v) < 12:
            raise ValueError("MF_UI_INTERNAL_TOKEN: минимум 12 символов (или пусто — API выключится)")
        return v

    @field_validator("ui_bootstrap_password", mode="before")
    @classmethod
    def _check_bootstrap_password(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None          # bootstrap сгенерирует криптостойкий пароль и выведет его
        v = str(v)
        if v.strip().lower() in BLOCKED_SECRETS:
            raise ValueError("MF_UI_BOOTSTRAP_PASSWORD: известный дефолт запрещён (или уберите env — сгенерируется)")
        return v

    @property
    def sync_dsn(self) -> str:
        """DSN-URL для SQLAlchemy на драйвере psycopg3 (alembic). Не для psycopg.connect!"""
        return self.db_dsn.replace("postgresql+asyncpg://", "postgresql+psycopg://")

    @property
    def libpq_dsn(self) -> str:
        """Обычный libpq-URL (psycopg.connect, psql): без SQLAlchemy-суффикса драйвера."""
        return (self.db_dsn
                .replace("postgresql+asyncpg://", "postgresql://")
                .replace("postgresql+psycopg://", "postgresql://"))

    @property
    def asyncpg_dsn(self) -> str:
        """Чистый DSN для asyncpg (LISTEN/NOTIFY)."""
        return self.db_dsn.replace("postgresql+asyncpg://", "postgresql://")

    @property
    def redacted_dsn(self) -> str:
        p = urlsplit(self.db_dsn)
        if p.password:
            netloc = f"{p.username}:***@{p.hostname}" + (f":{p.port}" if p.port else "")
            return urlunsplit((p.scheme, netloc, p.path, p.query, p.fragment))
        return self.db_dsn

    @property
    def effective_gpu_slots(self) -> int:
        if self.kind != "cuda":
            return 0
        if self.nvenc_session_limit > 0:
            return min(self.gpu_slots, self.nvenc_session_limit)
        return self.gpu_slots

@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

def reset_settings_cache() -> None:
    get_settings.cache_clear()