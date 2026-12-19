"""Rate-limit логина: скользящее окно в памяти, ключи — IP и имя пользователя.

Однопроцессный UI (leader-locks в БД рассчитаны на один UI) — in-memory счётчики
уместны. Для нескольких реплик каждый считает своё; это мягче, но argon2-хэш всё
равно делает перебор дорогим. Нулевые лимиты = защита выключена.
"""
from __future__ import annotations

import threading
import time

_KEY_TTL_S = 3600.0  # ключ без попаданий час — забываем


class SlidingWindow:
    def __init__(self, clock=time.monotonic) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, list[float]] = {}
        self._clock = clock
        self._last_prune = 0.0

    def allow(self, key: str, limit: int, window_s: float) -> tuple[bool, float]:
        """True — попытка разрешена. False — (False, retry_after_s)."""
        if limit <= 0 or window_s <= 0:      # выключено
            return True, 0.0
        now = self._clock()
        with self._lock:
            self._prune(now)
            q = [t for t in self._hits.get(key, ()) if now - t < window_s]
            if len(q) >= limit:
                self._hits[key] = q
                return False, max(1.0, window_s - (now - q[0]))
            q.append(now)
            self._hits[key] = q
            return True, 0.0

    def clear(self, *keys: str) -> None:
        """После успешного логина: сбрасываем счётчики неудач."""
        with self._lock:
            for k in keys:
                self._hits.pop(k, None)

    def _prune(self, now: float) -> None:
        if now - self._last_prune < 60.0:
            return
        self._last_prune = now
        for k in [k for k, q in self._hits.items() if not q or now - q[-1] > _KEY_TTL_S]:
            self._hits.pop(k, None)


_login_rate = SlidingWindow()


def limiter() -> SlidingWindow:
    return _login_rate


def check(s, *, ip: str | None, username: str) -> tuple[bool, float]:
    """Лимиты из Settings; возвращает (разрешено, retry_after_s)."""
    win = limiter()
    retry = 0.0
    for key, limit, window in (
        (f"ip:{ip or '-'}", s.ui_login_rate_ip_max, s.ui_login_rate_ip_window_s),
        (f"u:{username.lower()}", s.ui_login_rate_user_max, s.ui_login_rate_user_window_s),
    ):
        allowed, r = win.allow(key, limit, window)
        retry = max(retry, r)
        if not allowed:
            # откатываем засчитанную попытку по второму ключу нельзя — окно
            # и так короткое, лишний хэш не даёт перебору ускориться
            return False, retry
    return True, 0.0


def clear(*, ip: str | None, username: str) -> None:
    limiter().clear(f"ip:{ip or '-'}", f"u:{username.lower()}")
