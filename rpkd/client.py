from __future__ import annotations

from .base import *  # noqa: F401,F403

from urllib.parse import parse_qs, unquote, urlparse


def _retpath_of(url: str) -> str | None:
    """Достаёт исходный адрес из SSO-редиректа (?retpath=…)."""
    try:
        query = parse_qs(urlparse(url).query)
        for key in ("retpath", "ret_url", "url"):
            value = query.get(key)
            if value:
                return unquote(value[0])
    except Exception:  # noqa: BLE001
        pass
    return None


class HtmlClient:
    """Token bucket: --max-rps глобально, --burst для стартового запаса.

    Потоки НЕ синхронизированы через общую очередь (нет _next_slot).
    Каждый поток берёт токен из общего ведра: если есть токен — идёт сразу,
    если нет — ждёт (1 - tokens) / max_rps. Это позволяет N воркерам
    одновременно стартовать пока есть burst, потом упираться в max_rps.
    """

    def __init__(self, max_rps: float = 6.0, burst: int = 12,
                 retries: int = 3, max_requests: int = 0,
                 timeout: float = 20.0, warmup: bool = True,
                 debug_html: bool = False, adaptive: bool = False,
                 min_rps: float = 2.0, transport: str = "requests",
                 impersonate: str = "chrome"):
        self.transport = transport
        self.impersonate = impersonate
        self.max_rps = max(0.1, max_rps)
        self.min_rps = max(0.1, min(min_rps, self.max_rps))
        self.adaptive = bool(adaptive)
        # стартуем сразу с потолка; adaptive только откатывает вниз при
        # 429/403/антиботе и медленно возвращает скорость обратно
        self.current_rps = self.max_rps
        self._ok_since = 0
        self.burst = max(1, int(burst))
        self.retries = max(1, retries)
        self.sso_retries = 8      # попытки обойти SSO-редирект Яндекса
        self.rate_retries = 6     # попытки при 429/403
        self.max_requests = max_requests
        self.timeout = timeout
        self.should_stop = None  # callable() -> bool, для быстрой остановки
        self.warmup = warmup
        self.debug_html = debug_html
        self.requests = 0
        self.captcha_hits = 0
        self.blocked_hits = 0
        self.rate_limited = 0
        self._lock = threading.Lock()
        self._local = threading.local()
        # Прогрев: один раз на процесс, cookies раздаём новым сессиям
        self._warm_lock = threading.Lock()
        self._warmed = False
        self._warmed_cookies = None
        self.warmup_requests = 0
        # Rate limiter: очередь слотов (с начальным burst)
        self._next_slot = time.monotonic() - (self.burst - 1) / self.current_rps
        self._cooldown_until = 0.0

    def _make_session(self):
        if self.transport == "curl":
            try:
                from curl_cffi import requests as creq
                sess = creq.Session(impersonate=self.impersonate)
                sess.headers.update({
                    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
                })
                return sess
            except Exception:
                pass  # нет curl_cffi — откат к requests
        sess = requests.Session()
        adapter = HTTPAdapter(
            pool_connections=max(10, self.burst),
            pool_maxsize=max(16, self.burst), max_retries=0)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        sess.headers.update({
            "User-Agent": random.choice(USER_AGENTS),
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
            "Accept": ("text/html,application/xhtml+xml,application/xml;"
                       "q=0.9,image/avif,image/webp,*/*;q=0.8"),
            "Accept-Encoding": "gzip, deflate, br",
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
        })
        return sess

    def _warmup_session(self, sess: requests.Session):
        """Один сетевой прогрев на процесс; остальным сессиям — cookies."""
        if not self.warmup:
            return
        with self._warm_lock:
            if self._warmed:
                if self._warmed_cookies is not None:
                    try:
                        sess.cookies.update(self._warmed_cookies)
                    except Exception:
                        pass
                return
            try:
                sess.get(BASE + "/", timeout=self.timeout, allow_redirects=True)
                self.warmup_requests += 1
                try:
                    self._warmed_cookies = copy.deepcopy(sess.cookies)
                except Exception:
                    self._warmed_cookies = None
                self._warmed = True
                time.sleep(0.2)
            except Exception:
                pass

    def _session(self) -> requests.Session:
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = self._make_session()
            self._warmup_session(sess)
            self._local.session = sess
        return sess

    def _reset_session(self):
        sess = getattr(self._local, "session", None)
        if sess is not None:
            try:
                sess.close()
            except Exception:
                pass
        self._local.session = None

    @staticmethod
    def _is_blocked(final_url: str, html: str) -> bool:
        low_url = (final_url or "").lower()
        if "passport.yandex" in low_url or "sso.passport" in low_url:
            return True
        if "showcaptcha" in low_url or "/captcha" in low_url:
            return True
        low_html = (html or "")[:4000].lower()
        if "showcaptcha" in low_html or "checkcaptcha" in low_html:
            return True
        return False

    def last_url(self) -> str | None:
        return getattr(self._local, "last_url", None)

    def _count(self):
        with self._lock:
            if self.max_requests and self.requests >= self.max_requests:
                raise BudgetExceeded(f"request budget reached ({self.max_requests})")
            self.requests += 1

    def _throttle(self):
        """Очередь слотов: строго текущий rps в среднем, burst — стартовый запас.

        Каждый поток резервирует свой слот под общим локом, поэтому при
        параллельных запросах лимит не «переливается». При `adaptive` текущий
        rps меняется AIMD (см. `_on_success` / `_on_throttle`).
        """
        with self._lock:
            now = time.monotonic()
            rate = max(0.1, self.current_rps)
            slot = max(now, self._next_slot, self._cooldown_until)
            self._next_slot = slot + 1.0 / rate
        wait_s = slot - now
        if wait_s > 0:
            self._sleep(wait_s)

    def _sleep(self, seconds: float):
        """Сон с проверкой остановки (чтобы «Стоп» срабатывал быстро)."""
        end = time.monotonic() + max(0.0, seconds)
        while True:
            if self.should_stop is not None and self.should_stop():
                raise StopRequested()
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(0.2, left))

    def _on_success(self):
        """AIMD: медленно повышаем rps после серии успехов."""
        if not self.adaptive:
            return
        with self._lock:
            self._ok_since += 1
            if self._ok_since >= 20:
                self._ok_since = 0
                self.current_rps = min(self.max_rps, self.current_rps + 0.5)

    def _on_throttle(self):
        """AIMD: мультипликативно снижаем rps при 429/403/антиботе."""
        if not self.adaptive:
            return
        with self._lock:
            self.current_rps = max(self.min_rps, self.current_rps * 0.6)
            self._ok_since = 0

    def _cooldown(self, seconds: float):
        with self._lock:
            self._cooldown_until = max(self._cooldown_until,
                                       time.monotonic() + seconds)

    def get(self, url: str, params: dict | None = None) -> str | None:
        last_err: Exception | None = None
        blocked_streak = 0
        rate_streak = 0
        sso_streak = 0
        target = url
        attempt = 0
        max_attempts = max(1, self.retries) + self.sso_retries + self.rate_retries

        while attempt < max_attempts:
            attempt += 1
            if self.should_stop is not None and self.should_stop():
                raise StopRequested()
            self._count()
            self._throttle()

            try:
                r = self._session().get(target, params=params,
                                        timeout=self.timeout,
                                        allow_redirects=True)
            except Exception as e:  # requests.RequestException, curl_cffi и др.
                last_err = e
                self._reset_session()
                if attempt >= max_attempts:
                    raise
                self._sleep(min(2 ** attempt, 8))
                continue

            if r.status_code == 404:
                return None

            if r.status_code in (429, 403):
                wait_s = int(r.headers.get("Retry-After", "0") or 0) or (8 * attempt)
                with self._lock:
                    self.rate_limited += 1
                self._on_throttle()
                self._cooldown(wait_s)
                print(f"    ⏳ HTTP {r.status_code} на {url}, пауза {wait_s}с",
                      flush=True)
                last_err = RuntimeError(f"HTTP {r.status_code}")
                rate_streak += 1
                if rate_streak > self.rate_retries:
                    break
                continue

            if r.status_code >= 500:
                last_err = RuntimeError(f"HTTP {r.status_code} на {url}")
                if attempt >= max_attempts:
                    raise last_err
                self._sleep(2 * attempt)
                continue

            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code} на {url}")

            text = r.text or ""
            final_url = r.url or ""
            low_url = final_url.lower()

            # Yandex SSO-редирект: обычно сам возвращает на нужную страницу.
            # Сессию НЕ сбрасываем — SSO выставляет cookies, нужные дальше.
            if ("passport.yandex" in low_url or "sso.passport" in low_url
                    or "/push" in low_url):
                sso_streak += 1
                self.blocked_hits += 1
                print(f"    🔑 SSO-редирект на {url} → {final_url[:70]}",
                      flush=True)
                self._on_throttle()
                self._cooldown(min(2.0 * sso_streak, 20.0))
                back = _retpath_of(final_url)
                if back:
                    target = back
                if sso_streak > self.sso_retries:
                    last_err = CaptchaHit(f"SSO-редирект на {url}")
                    break
                self._sleep(min(1.5 * sso_streak, 8))
                continue

            if self._is_blocked(final_url, text):
                blocked_streak += 1
                self.blocked_hits += 1
                print(f"    🛡 антибот на {url} → {final_url[:80]}", flush=True)
                self._reset_session()
                self._on_throttle()
                self._cooldown(2.0)
                if blocked_streak >= 3:
                    self.captcha_hits += 1
                    raise CaptchaHit(f"антибот на {url}")
                continue

            self._local.last_url = final_url
            if self.debug_html:
                _save_debug(
                    f"debug_{url.replace('/', '_').replace(':', '_')[:120]}.html",
                    text)
            self._on_success()
            return text

        if last_err:
            raise last_err
        raise RuntimeError(f"too many retries on {url}")


# ============================================================
#         APOLLO: ЕДИНЫЙ DICT (full или mini)
# ============================================================

__all__ = [n for n in list(globals())
           if not n.startswith('__') and n != '__all__']
