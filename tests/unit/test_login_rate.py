"""rate-limit логина: окно, лимиты по IP/имени, отключение нулём, сброс после успеха."""
from mf_core.config import Settings
from ui.login_rate import SlidingWindow, check, clear, limiter


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _win():
    c = FakeClock()
    return SlidingWindow(clock=c), c


def test_ip_limit_blocks_and_reports_retry():
    w, c = _win()
    for _ in range(3):
        ok, retry = w.allow("ip:1.2.3.4", limit=3, window_s=60)
        assert ok and retry == 0
    ok, retry = w.allow("ip:1.2.3.4", limit=3, window_s=60)
    assert not ok and 1 <= retry <= 60
    c.t += 61                      # окно прошло
    assert w.allow("ip:1.2.3.4", limit=3, window_s=60)[0]


def test_keys_independent():
    w, _ = _win()
    for _ in range(2):
        assert w.allow("ip:a", 2, 60)[0]
    assert not w.allow("ip:a", 2, 60)[0]
    assert w.allow("ip:b", 2, 60)[0]      # другой IP не задет
    assert w.allow("u:a", 2, 60)[0]       # ключ пользователя — отдельный


def test_zero_limit_disables():
    w, _ = _win()
    for _ in range(10):
        assert w.allow("ip:x", 0, 60)[0]


def test_clear_resets_key():
    w, _ = _win()
    for _ in range(2):
        w.allow("ip:x", 2, 60)
    assert not w.allow("ip:x", 2, 60)[0]
    w.clear("ip:x")
    assert w.allow("ip:x", 2, 60)[0]


def test_check_uses_settings_and_case_insensitive_username():
    s = Settings(ui_login_rate_ip_max=2, ui_login_rate_ip_window_s=60,
                 ui_login_rate_user_max=2, ui_login_rate_user_window_s=300)
    lim = limiter()
    lim.clear("ip:9.9.9.9", "u:alice", "u:ALLISON")   # изоляция от других тестов
    assert check(s, ip="9.9.9.9", username="Alice")[0]
    assert check(s, ip="9.9.9.9", username="alice")[0]        # тот же u:ключ
    ok, retry = check(s, ip="9.9.9.9", username="ALICE")      # лимит имени = 2
    assert not ok and retry >= 1
    # IP ещё не исчерпан (лимит 2 — тоже исчерпан этим же циклом); проверяем раздельность:
    lim = limiter()
    lim.clear("u:alice", "ip:8.8.8.8")
    for _ in range(2):
        assert check(s, ip="8.8.8.8", username="bob")[0]
    assert not check(s, ip="8.8.8.8", username="dave")[0]     # упёрлись в IP-лимит


def test_success_clears_counters():
    s = Settings(ui_login_rate_ip_max=1, ui_login_rate_ip_window_s=60,
                 ui_login_rate_user_max=1, ui_login_rate_user_window_s=60)
    limiter().clear("ip:7.7.7.7", "u:zed")
    assert check(s, ip="7.7.7.7", username="zed")[0]
    assert not check(s, ip="7.7.7.7", username="zed")[0]
    clear(ip="7.7.7.7", username="zed")
    assert check(s, ip="7.7.7.7", username="zed")[0]
