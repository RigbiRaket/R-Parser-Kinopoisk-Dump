#!/usr/bin/env python3
"""Ядро парсера Кинопоиска (HTML/Apollo, без API).

Движок проекта **R-Parser-Kinopoisk-Dump**: разбирает страницы kinopoisk.ru и
возвращает данные словарями. Терминальный интерфейс и вывод JSONL — в
`rpdump.py`.

Покрытие (можно включать/выключать): карточка фильма, актёры и съёмочная
группа, сезоны и серии, похожие и «связанные», факты и киноляпы, студии,
трейлер, постеры и кадры, рейтинги, внешние ID (JSON-LD/Apollo).

Запускать через `python rpdump.py` (см. README).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import random
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter

# ============================================================
#                         ПУТИ / URL-Ы
# ============================================================
ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "kp_catalog.sqlite3"      # только для режима SQLite (см. rpdump)
RAW_DIR = ROOT / "raw" / "html"
LOG_PATH = ROOT / "logs" / "kinopoisk_parser.log"
BACKUP_DIR = ROOT / "backups"
SYNC_SOURCE = "html"

BASE = "https://www.kinopoisk.ru"
FILM_PAGE = BASE + "/film/{id}/"
STAFF_PAGE = BASE + "/film/{id}/staff/"
EPISODES_PAGE = BASE + "/film/{id}/episodes/"
RELATIONS_PAGE = BASE + "/film/{id}/relations/"
SIMILAR_PAGE = BASE + "/film/{id}/similar/"
FACTS_PAGE = BASE + "/film/{id}/facts/"
BLOOPERS_PAGE = BASE + "/film/{id}/bloopers/"
BOX_PAGE = BASE + "/film/{id}/box/"
STUDIOS_PAGE = BASE + "/film/{id}/studio/"
IMAGES_PAGE = BASE + "/film/{id}/images/"
TRAILER_PAGE = BASE + "/film/{id}/trailer/"
RATINGS_PAGE = BASE + "/film/{id}/ratings/"

# ============================================================
#                    КОНСТАНТЫ / РЕГЕКСПЫ
# ============================================================
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.3 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
]

PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
SPACE_RE = re.compile(r"\s+", re.UNICODE)
AGE_RE = re.compile(r"(\d{1,2})\s*\+")
AGE_PREFIX_RE = re.compile(r"^age\s*(\d{1,2})$", re.IGNORECASE)
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DUR_H_RE = re.compile(r"(\d+)\s*ч")
DUR_M_RE = re.compile(r"(\d+)\s*мин")
DUR_JUST_MIN_RE = re.compile(r"^(\d+)\s*мин")
DATE_DMY_RE = re.compile(r"(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{4})")
EP_DATE_RE = DATE_DMY_RE

_EMOJI_PREFIX_RE = re.compile(
    r"^[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF"
    r"\U0001F300-\U0001F5FF\U0001F600-\U0001F64F\U0001F680-\U0001F6FF]+\s*"
)
_DESC_NOISE_RE = re.compile(
    r"\s*(?:Подробная информация о .*|"
    r"Вся информация о фильме.*|"
    r"Смотрите онлайн.*|"
    r"на сайте Кинопоиск\.?)\s*$",
    re.IGNORECASE | re.DOTALL,
)
_SLOGAN_PREFIX_RE = re.compile(
    r"^\s*(?:Слоган|Tagline)\s*[:\-]?\s*[«\"']?", re.IGNORECASE)

_BAD_IMAGE_SUBSTR = (
    "get-bunker", "no-poster", "no_cover",
    "/empty/", "no-poster.png", "empty.png",
)

MPAA_AGE_MAP = {
    "G": "0+", "PG": "6+", "PG-13": "12+",
    "R": "18+", "NC-17": "18+",
    "NR": None, "UNRATED": None,
}

RU_MONTHS = (
    ("янв", 1), ("фев", 2), ("мар", 3), ("апр", 4), ("ма", 5), ("июн", 6),
    ("июл", 7), ("авг", 8), ("сен", 9), ("окт", 10), ("ноя", 11), ("дек", 12),
)
SEASON_HINT_RE = re.compile(r"(\d+)\s*сезон", re.IGNORECASE)

# ============================================================
#                    МАППИНГИ
# ============================================================
STAFF_ROLE_MAP = (
    ("актёр дубляжа", "voice"), ("актер дубляжа", "voice"),
    ("актёры озвучивания", "voice"), ("актеры озвучивания", "voice"),
    ("дубляж", "voice"), ("озвуч", "voice"), ("voice", "voice"),
    ("актёр", "actor"), ("актер", "actor"), ("в ролях", "actor"),
    ("камео", "actor"), ("себя", "actor"),
    ("режиссёр", "director"), ("режиссер", "director"),
    ("director", "director"),
    ("сценарист", "writer"), ("автор сценария", "writer"),
    ("writer", "writer"),
    ("продюсер", "producer"), ("продюссер", "producer"),
    ("producer", "producer"),
    ("композитор", "composer"), ("composer", "composer"),
    ("оператор", "operator"), ("cinematographer", "operator"),
    ("художник", "artist"), ("арт-директор", "artist"),
    ("design", "artist"), ("художник-постановщик", "artist"),
    ("монтажёр", "editor"), ("монтажер", "editor"),
    ("editor", "editor"),
    ("переводчик", "other"), ("редактор", "other"),
    ("звукорежиссёр", "other"), ("звукорежиссер", "other"),
)

DT_STAFF_ROLES = {
    "directors": "director", "режиссеры": "director",
    "writers": "writer", "сценаристы": "writer",
    "producers": "producer", "продюсеры": "producer",
    "composers": "composer", "композиторы": "composer",
    "operators": "operator", "операторы": "operator",
    "filmEditors": "editor", "монтажеры": "editor",
    "artDirectors": "artist", "art-directors": "artist",
    "designers": "artist", "художники": "artist",
}

_ROLE_PREFIX_RE = re.compile(
    r"^(?:реж\.|режисс[её]р[ы]?|сценарист[ы]?|продюсер[ы]?|"
    r"композитор[ы]?|оператор[ы]?|монтаж[её]р[ы]?|"
    r"художник[и]?|акт[её]р[ы]?|"
    r"directors?|writers?|producers?|composers?|"
    r"operators?|editors?)\s*[:\-]?\s*",
    re.IGNORECASE,
)

RELATION_TITLE_MAP = (
    ("сиквел", "sequel"), ("продолжен", "sequel"),
    ("приквел", "prequel"), ("предыстор", "prequel"),
    ("ремейк", "remake"), ("ремейки", "remake"),
    ("спин-офф", "spin_off"), ("спинофф", "spin_off"), ("спин офф", "spin_off"),
    ("экранизац", "adaptation"),
    ("отсылк", "reference"), ("упоминан", "reference"),
    ("верси", "other"), ("пароди", "other"), ("спуф", "other"),
    ("похож", "similar"), ("связан", "related"), ("связи", "related"),
)

FILL_FIELDS = (
    "content_type", "title_ru", "title_original", "title_alternative_json",
    "year", "description", "short_description", "slogan",
    "rating_kp", "rating_kp_count", "rating_imdb", "rating_imdb_count",
    "duration_minutes", "age_rating",
    "premiere_world", "premiere_ru", "premiere_digital", "status",
    "is_released", "poster_url", "backdrop_url", "trailer_url",
    "seasons_count", "episodes_count",
    "genres_json", "countries_json", "studios_json", "box_office_json",
    "source_url",
)

# 16.3: точечное обновление оценок «горячего набора» (`--ratings-only`).
RATING_FIELDS = ("rating_kp", "rating_kp_count",
                 "rating_imdb", "rating_imdb_count")

EMPTY_EQUIVALENTS = {"status": {"unknown"}, "content_type": {"unknown"}}

# Значения-заглушки Кинопоиска: выглядят как данные, но ими не являются.
# Их не пишем в БД, а в существующих строках считаем пустотой, чтобы
# следующий проход мог заменить заглушку настоящим значением.
DASH_VALUES = {"—", "–", "-", "−", "―"}
GENERIC_BACKDROP = (
    "https://avatars.mds.yandex.net/get-kinopoisk-image/6201401/"
    "bccc2f0a-9419-4abd-92d6-66cf880e7a0f/1200x630"
)

SKIPPABLE = (
    "staff", "seasons", "facts", "box_office", "similar",
    "relations", "videos", "stills", "studios",
)

APOLLO_RELATION_MAP = {
    "SIMILAR": "similar", "SEQUEL": "sequel", "PREQUEL": "prequel",
    "REMAKE": "remake", "SPIN_OFF": "spin_off", "SPUN_OFF_FROM": "spin_off",
    "ADAPTATION": "adaptation",
    "REFERENCES": "reference", "REFERENCES_IN": "reference",
    "VERSION": "other", "SPOOFS": "other", "SPOOFED": "other",
    "EDITED_FROM": "other", "EDITED_INTO": "other",
    "ALTERNATE_LANGUAGE": "other",
    "UNKNOWN": "related", "RELATED": "related",
}

_MINI_TYPES = {
    "Film", "TvSeries", "Video", "Movie",
    "Person", "Profession", "Genre", "Country",
    "FilmCrewMember", "Trailer", "MoneyAmount", "Currency",
    "BoxOffice", "Rating", "Season", "Episode", "Image", "ImageV2",
    "Cover", "Poster", "Logo", "Wallpaper",
    "PagingList_Movie", "PagingList_Season", "PagingList_Episode",
    "PagingList_FilmCrewMember", "PagingList_Image",
    "PagingList_RelatedMovie", "PagingList_SimilarMovie",
    "PagingList_Trailer",
}
_MINI_APOLLO_RE = re.compile(
    r'"([A-Za-z_][A-Za-z0-9_]*):([^"\\]+)"\s*:\s*\{'
)
_APOLLO_STATE_NAMES = ("__APOLLO_STATE__", "__INITIAL_STATE__", "__NUXT__")
_APOLLO_MARKER_RE = re.compile(r'"Film:\d+"\s*:\s*\{')
_APOLLO_SCRIPT_RE = re.compile(
    r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', re.DOTALL)


# ============================================================
#                    ХЕЛПЕРЫ
# ============================================================
def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def clean(v):
    if v is None:
        return None
    s = str(v).replace("\u00a0", " ").strip()
    return s or None


def as_int(v):
    if v is None:
        return None
    try:
        return int(float(str(v).replace(",", ".").replace(" ", "").replace("\u00a0", "")))
    except (TypeError, ValueError):
        return None


def as_float(v):
    if v is None:
        return None
    try:
        return round(float(str(v).replace(",", ".").replace(" ", "")), 3)
    except (TypeError, ValueError):
        return None


def normalize_title(v: str | None) -> str | None:
    if not v:
        return None
    s = v.lower().replace("ё", "е")
    s = PUNCT_RE.sub(" ", s)
    s = SPACE_RE.sub(" ", s).strip()
    return s or None


def json_list(values) -> str | None:
    cleaned: list[str] = []
    for v in values or []:
        t = clean(v)
        if t and t not in cleaned:
            cleaned.append(t)
    return json.dumps(cleaned, ensure_ascii=False) if cleaned else None


def _age_rating_from_any(value) -> str | None:
    text = clean(value)
    if not text:
        return None
    m = AGE_PREFIX_RE.match(text)
    if m:
        return f"{m.group(1)}+"
    m = AGE_RE.search(text)
    if m:
        return f"{m.group(1)}+"
    for token in ("PG-13", "NC-17", "UNRATED", "NR", "PG", "R", "G"):
        if re.search(rf"(?<![A-Za-z]){re.escape(token)}(?![A-Za-z])",
                     text, re.IGNORECASE):
            mapped = MPAA_AGE_MAP.get(token)
            if mapped:
                return mapped
    return text


def _clean_slogan(text) -> str | None:
    if not text:
        return None
    s = str(text).strip()
    s = _SLOGAN_PREFIX_RE.sub("", s)
    s = s.strip("«»\"'  ")
    return s or None


def _clean_description(text: str | None) -> str | None:
    if not text:
        return None
    s = text.strip()
    s = _EMOJI_PREFIX_RE.sub("", s)
    s = _DESC_NOISE_RE.sub("", s).strip()
    return s or None


def _is_valid_image(url: str | None) -> bool:
    if not url or not isinstance(url, str):
        return False
    if not url.startswith("http"):
        return False
    low = url.lower()
    for bad in _BAD_IMAGE_SUBSTR:
        if bad in low:
            return False
    return True


def _upgrade_poster_url(url: str | None) -> str | None:
    if not url:
        return url
    if re.search(r"/72x108(?=\?|$)", url):
        return re.sub(r"/72x108(?=\?|$)", "/600x900", url)
    return url


def parse_duration(text) -> int | None:
    if not text:
        return None
    s = str(text).lower()
    h = DUR_H_RE.search(s)
    m = DUR_M_RE.search(s) or DUR_JUST_MIN_RE.search(s)
    total = 0
    if h:
        total += int(h.group(1)) * 60
    if m:
        total += int(m.group(1))
    return total or as_int(s)


def _iso_from_dmy(m: re.Match) -> str:
    d, mo, y = m.groups()
    return f"{y}-{int(mo):02d}-{int(d):02d}"


def parse_ru_date(text: str) -> str | None:
    if not text:
        return None
    m = DATE_DMY_RE.search(text)
    if m:
        return _iso_from_dmy(m)
    m = re.search(r"(\d{1,2})\s+([а-яё]+)\s+(\d{4})", text, re.IGNORECASE)
    if m:
        d, month, y = m.groups()
        low = month.lower()
        for prefix, num in RU_MONTHS:
            if low.startswith(prefix):
                return f"{y}-{num:02d}-{int(d):02d}"
    return None


def is_placeholder(field: str, value) -> bool:
    """True для известных заглушек Кинопоиска (слоган «—», общий backdrop)."""
    if not isinstance(value, str):
        return False
    s = value.strip()
    if field == "slogan":
        return s in DASH_VALUES
    if field == "backdrop_url":
        return s == GENERIC_BACKDROP
    if field == "poster_url":
        low = s.lower()
        return any(bad in low for bad in _BAD_IMAGE_SUBSTR)
    return False


def is_empty(field: str, value) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    if is_placeholder(field, value):
        return True
    return value in EMPTY_EQUIVALENTS.get(field, set())


def _set_if_empty(out: dict, key: str, value):
    if value in (None, "", [], {}):
        return
    if not out.get(key):
        out[key] = value


# ============================================================
#                    ИСКЛЮЧЕНИЯ
# ============================================================
class BudgetExceeded(RuntimeError):
    pass


class CaptchaHit(RuntimeError):
    pass


# ============================================================
#         HTTP-КЛИЕНТ с token bucket
# ============================================================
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
                 debug_html: bool = False):
        self.max_rps = max(0.1, max_rps)
        self.burst = max(1, int(burst))
        self.retries = max(1, retries)
        self.max_requests = max_requests
        self.timeout = timeout
        self.warmup = warmup
        self.debug_html = debug_html
        self.requests = 0
        self.captcha_hits = 0
        self.blocked_hits = 0
        self._lock = threading.Lock()
        self._local = threading.local()
        # Token bucket
        self._tokens = float(self.burst)
        self._last_refill = time.monotonic()
        self._cooldown_until = 0.0

    def _make_session(self) -> requests.Session:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=2, pool_maxsize=8, max_retries=0)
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
        if not self.warmup:
            return
        try:
            sess.get(BASE + "/", timeout=self.timeout, allow_redirects=True)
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
        """Token bucket: 1 токен = 1 запрос. max_rps глобально."""
        wait_s = 0.0
        with self._lock:
            now = time.monotonic()
            if now < self._cooldown_until:
                wait_s = self._cooldown_until - now
            else:
                elapsed = now - self._last_refill
                if elapsed > 0:
                    self._tokens = min(self.burst,
                                       self._tokens + elapsed * self.max_rps)
                    self._last_refill = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                # Токенов нет — резервируем всё, что есть, и ждём
                wait_s = (1.0 - self._tokens) / self.max_rps
                self._tokens = 0.0
                self._last_refill = now + wait_s

        if wait_s > 0:
            time.sleep(wait_s)

    def _cooldown(self, seconds: float):
        with self._lock:
            self._cooldown_until = max(self._cooldown_until,
                                       time.monotonic() + seconds)

    def get(self, url: str, params: dict | None = None) -> str | None:
        last_err: Exception | None = None
        blocked_streak = 0

        for attempt in range(1, self.retries + 1):
            self._count()
            self._throttle()

            try:
                r = self._session().get(url, params=params,
                                        timeout=self.timeout,
                                        allow_redirects=True)
            except requests.RequestException as e:
                last_err = e
                self._reset_session()
                if attempt >= self.retries:
                    raise
                time.sleep(min(2 ** attempt, 8))
                continue

            if r.status_code == 404:
                return None

            if r.status_code in (429, 403):
                wait_s = int(r.headers.get("Retry-After", "0") or 0) or (8 * attempt)
                self._cooldown(wait_s)
                print(f"    ⏳ HTTP {r.status_code} на {url}, пауза {wait_s}с",
                      flush=True)
                last_err = RuntimeError(f"HTTP {r.status_code}")
                continue

            if r.status_code >= 500:
                last_err = RuntimeError(f"HTTP {r.status_code} на {url}")
                if attempt >= self.retries:
                    raise last_err
                time.sleep(2 * attempt)
                continue

            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code} на {url}")

            text = r.text or ""
            if self._is_blocked(r.url, text):
                blocked_streak += 1
                self.blocked_hits += 1
                print(f"    🛡 антибот на {url} → {r.url[:80]}", flush=True)
                self._reset_session()
                self._cooldown(2.0)
                if blocked_streak >= 2:
                    self.captcha_hits += 1
                    raise CaptchaHit(f"антибот на {url}")
                continue

            self._local.last_url = r.url
            if self.debug_html:
                _save_debug(
                    f"debug_{url.replace('/', '_').replace(':', '_')[:120]}.html",
                    text)
            return text

        if last_err:
            raise last_err
        raise RuntimeError(f"too many retries on {url}")


# ============================================================
#         APOLLO: ЕДИНЫЙ DICT (full или mini)
# ============================================================
def _get_script_bodies(html: str) -> str:
    parts: list[str] = []
    for m in re.finditer(r"<script([^>]*)>(.*?)</script>", html, re.DOTALL):
        attrs, body = m.group(1), m.group(2)
        if "src=" in attrs or len(body) < 200:
            continue
        parts.append(body)
    return "\n".join(parts)


def _balanced_json(text: str, start: int) -> str | None:
    if start >= len(text) or text[start] != "{":
        return None
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        c = text[i]
        if escape:
            escape = False
            continue
        if in_string:
            if c == "\\":
                escape = True
            elif c == '"':
                in_string = False
            continue
        if c == '"':
            in_string = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def _extract_full_apollo(body: str) -> dict | None:
    for name in _APOLLO_STATE_NAMES:
        for m in re.finditer(
                rf"(?:window\.)?{re.escape(name)}\s*=\s*\{{", body):
            js = _balanced_json(body, m.end() - 1)
            if not js or '"Film:' not in js:
                continue
            try:
                data = json.loads(js, parse_constant=lambda _x: None)
            except (ValueError, TypeError):
                continue
            if isinstance(data, dict) and any(
                    str(k).startswith(("Film:", "TvSeries:")) for k in data):
                return data

    for m in _APOLLO_SCRIPT_RE.finditer(body):
        txt = m.group(1)
        if '"Film:' not in txt and '"TvSeries:' not in txt:
            continue
        try:
            data = json.loads(txt, parse_constant=lambda _x: None)
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict) and any(
                str(k).startswith(("Film:", "TvSeries:")) for k in data):
            return data

    marker = _APOLLO_MARKER_RE.search(body)
    if not marker:
        return None
    lo = max(0, marker.start() - 5000)
    for i in range(marker.start() - 1, lo - 1, -1):
        if body[i] != "{":
            continue
        js = _balanced_json(body, i)
        if not js or '"Person:' not in js:
            continue
        try:
            data = json.loads(js, parse_constant=lambda _x: None)
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict) and any(
                str(k).startswith(("Film:", "TvSeries:")) for k in data):
            return data
    return None


def _collect_mini_apollo(body: str) -> dict:
    apollo: dict = {}
    for m in _MINI_APOLLO_RE.finditer(body):
        typ = m.group(1)
        if typ not in _MINI_TYPES:
            continue
        key = f"{typ}:{m.group(2)}"
        if key in apollo:
            continue
        js = _balanced_json(body, m.end() - 1)
        if not js:
            continue
        try:
            apollo[key] = json.loads(js, parse_constant=lambda _x: None)
        except (ValueError, TypeError):
            continue
    return apollo


def _resolve_obj(apollo: dict, node) -> dict | None:
    if not isinstance(node, dict):
        return None
    ref = node.get("__ref")
    if isinstance(ref, str):
        v = apollo.get(ref)
        return v if isinstance(v, dict) else None
    return node


def _resolve_person_from_body(body: str, ref_obj) -> dict | None:
    if not isinstance(ref_obj, dict):
        return None
    if "__ref" not in ref_obj:
        if ref_obj.get("__typename") == "Person":
            return ref_obj
        return None
    ref = ref_obj["__ref"]
    m = re.search(rf'"{re.escape(ref)}"\s*:\s*\{{', body)
    if not m:
        return None
    js = _balanced_json(body, m.end() - 1)
    if not js:
        return None
    try:
        obj = json.loads(js, parse_constant=lambda _x: None)
        return obj if isinstance(obj, dict) else None
    except (ValueError, TypeError):
        return None


def _find_film_node(apollo: dict, kp_id: int) -> dict | None:
    for prefix in ("Film", "TvSeries", "Video", "Movie"):
        node = apollo.get(f"{prefix}:{kp_id}")
        if isinstance(node, dict):
            return node
    return None


def _find_paging_field(film: dict, prefix: str) -> dict | None:
    low = prefix.lower()
    candidates: list[dict] = []
    for k, v in film.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        kl = k.lower()
        if kl == low or kl.startswith(low + "("):
            candidates.append(v)
    for v in candidates:
        if v.get("items"):
            return v
    return candidates[0] if candidates else None


def _paging_total(film: dict, prefix: str) -> int:
    """total из Apollo по префиксу ключа. 0 если нет."""
    low = prefix.lower()
    for k, v in film.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        kl = k.lower()
        if kl == low or kl.startswith(low + "("):
            t = v.get("total")
            if isinstance(t, int):
                return t
            return len(v.get("items") or [])
    return 0


def _paging_total_by_substr(film: dict, key_substr: str) -> int:
    """total для полей, у которых ключ содержит key_substr (напр. trivias FACT)."""
    for k, v in film.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        if key_substr not in k:
            continue
        t = v.get("total")
        if isinstance(t, int):
            return t
        return len(v.get("items") or [])
    return 0


def _extract_skip_flags(film: dict) -> dict:
    """Метрики Apollo для skip-логики: чего нет — то не запрашиваем."""
    main_trailer = film.get("mainTrailer")
    has_main_trailer = isinstance(main_trailer, dict) and bool(main_trailer)
    return {
        "facts_total": _paging_total_by_substr(film, '"type":"FACT"'),
        "bloopers_total": _paging_total_by_substr(film, '"type":"BLOOPER"'),
        "related_movies_total": _paging_total(film, "relatedMovies"),
        "seasons_total": _paging_total(film, "seasons"),
        "episodes_total": _paging_total(film, "episodes"),
        "has_main_trailer": has_main_trailer,
    }


# ============================================================
#        APOLLO: извлечение полей верхнего уровня
# ============================================================
def _parse_film_dict(data: dict, out: dict, apollo: dict) -> None:
    title = data.get("title")
    if isinstance(title, dict):
        if title.get("russian"):
            _set_if_empty(out, "title_ru", clean(title["russian"]))
        if title.get("original"):
            _set_if_empty(out, "title_original", clean(title["original"]))

    y = data.get("productionYear")
    if isinstance(y, int) and y > 0:
        out["year"] = y

    sd = data.get("shortDescription")
    if isinstance(sd, str) and sd.strip():
        out["short_description"] = _clean_description(sd)
    syn = data.get("synopsis")
    if isinstance(syn, str) and syn.strip():
        out["description"] = _clean_description(syn)

    dur = data.get("duration")
    if isinstance(dur, int) and dur > 0:
        out["duration_minutes"] = dur
    sdur = data.get("seriesDuration")
    if isinstance(sdur, int) and sdur > 0:
        out["_series_duration"] = sdur

    rating = data.get("rating")
    if isinstance(rating, dict):
        kin = rating.get("kinopoisk") or {}
        imdb = rating.get("imdb") or {}
        if isinstance(kin, dict):
            kv = as_float(kin.get("value"))
            kc = as_int(kin.get("count"))
            if kv is not None:
                out["rating_kp"] = kv
            if kc is not None:
                out["rating_kp_count"] = kc
        if isinstance(imdb, dict):
            iv = as_float(imdb.get("value"))
            ic = as_int(imdb.get("count"))
            if iv is not None:
                out["rating_imdb"] = iv
            if ic is not None:
                out["rating_imdb_count"] = ic

    bo = data.get("boxOffice")
    if isinstance(bo, dict):
        box: dict[str, dict] = {}
        for src_key, out_key in (
                ("budget", "budget"), ("usaBox", "usa"),
                ("worldBox", "world"), ("marketing", "marketing"),
                ("rusBox", "rus")):
            v = bo.get(src_key)
            if isinstance(v, dict) and v.get("amount") is not None:
                cur = (v.get("currency") or {}).get("symbol") or "$"
                try:
                    box[out_key] = {"amount": int(v["amount"]),
                                    "currency": str(cur)}
                except (TypeError, ValueError):
                    continue
        if box:
            out["box_office_json"] = json.dumps(box, ensure_ascii=False)

    tag = data.get("tagline")
    if isinstance(tag, str) and tag.strip():
        sl = _clean_slogan(tag)
        if sl:
            out["slogan"] = sl

    restr = data.get("restriction")
    if isinstance(restr, dict):
        age = restr.get("age")
        if age is not None:
            _set_if_empty(out, "age_rating", _age_rating_from_any(str(age)))
        mpaa = restr.get("mpaa")
        if mpaa and not out.get("age_rating"):
            _set_if_empty(out, "age_rating",
                          _age_rating_from_any(str(mpaa)))
    age = data.get("ratingAgeLimits")
    if isinstance(age, str) and age.strip() and not out.get("age_rating"):
        _set_if_empty(out, "age_rating", _age_rating_from_any(age))

    # Trailer из mainTrailer / trailer / trailerId
    tid: str | None = None
    for key in ("mainTrailer", "trailer"):
        tr = data.get(key)
        if not isinstance(tr, dict):
            continue
        if isinstance(tr.get("id"), int):
            tid = str(tr["id"])
            break
        ref = tr.get("__ref")
        if isinstance(ref, str):
            m = re.match(r"Trailer:(\d+)", ref)
            if m:
                tid = m.group(1)
                break
    if not tid and isinstance(data.get("trailerId"), int):
        tid = str(data["trailerId"])
    if tid:
        out["trailer_url"] = (
            f"https://widgets.kinopoisk.ru/discovery/trailer/{tid}"
            f"?onlyPlayer=1&autoplay=1&cover=1")

    prem = data.get("premieres")
    if isinstance(prem, dict):
        for it in (prem.get("items") or []):
            if not isinstance(it, dict):
                continue
            dt = it.get("date") or it.get("eventDate")
            if not dt:
                continue
            dt_str = str(dt)
            iso = dt_str[:10] if ISO_DATE_RE.match(dt_str[:10]) \
                else parse_ru_date(dt_str)
            if not iso:
                continue
            kind = str(it.get("type") or it.get("eventType") or "").lower()
            country = str(it.get("country") or "").lower()
            if "digital" in kind or "цифров" in kind:
                _set_if_empty(out, "premiere_digital", iso)
            elif "росси" in country or "russia" in country:
                _set_if_empty(out, "premiere_ru", iso)
            elif "world" in kind or "мир" in kind or not kind:
                _set_if_empty(out, "premiere_world", iso)


# ============================================================
#        APOLLO: кредиты / similar / сезоны / лукапы
# ============================================================
def _extract_credits_from_apollo(apollo: dict, film: dict,
                                 body: str) -> list[dict]:
    role_from_scalar = {
        "DIRECTOR": "director", "WRITER": "writer",
        "PRODUCER": "producer", "COMPOSER": "composer",
        "OPERATOR": "operator", "EDITOR": "editor",
        "VOICEOVER": "voice", "VOICE": "voice",
    }
    role_from_array = (
        (frozenset({"ACTOR", "CAMEO", "UNCREDITED"}), "actor"),
        (frozenset({"PRODUCTION_DESIGNER", "DESIGN", "ART",
                    "COSTUMER", "DECORATOR"}), "artist"),
    )

    rows: list[dict] = []
    order: dict[str, int] = {}
    seen: set[tuple] = set()

    for k, v in film.items():
        if not isinstance(k, str) or not k.startswith("members("):
            continue
        if not isinstance(v, dict):
            continue
        items = v.get("items") or []
        if not items:
            continue

        role: str | None = None
        m = re.search(r'"role"\s*:\s*"([A-Z_]+)"', k)
        if m:
            role = role_from_scalar.get(m.group(1))
        if role is None:
            m = re.search(r'"role"\s*:\s*\[([^\]]+)\]', k)
            if m:
                roles_set = {r.strip().strip('"')
                             for r in m.group(1).split(",") if r.strip()}
                for need, mapped in role_from_array:
                    if need <= roles_set:
                        role = mapped
                        break
        if role is None:
            role = "other"

        for it in items:
            crew = _resolve_obj(apollo, it) or it
            if not isinstance(crew, dict):
                continue
            person_ref = crew.get("person")
            person = _resolve_obj(apollo, person_ref)
            if not isinstance(person, dict):
                person = _resolve_person_from_body(body, person_ref)
            if not isinstance(person, dict):
                continue
            name = (clean(person.get("nameRus"))
                    or clean(person.get("name"))
                    or clean(person.get("nameEn"))
                    or clean(person.get("originalName")))
            if not name:
                continue
            char = clean(crew.get("description")) \
                if role in ("actor", "voice") else None
            fp = (role, name, char or "")
            if fp in seen:
                continue
            seen.add(fp)
            order[role] = order.get(role, 0) + 1
            rows.append({"role_type": role, "name": name,
                         "character_name": char,
                         "order_no": order[role]})
    return rows


def _extract_similar_from_apollo(apollo: dict, film: dict,
                                 kp_id: int) -> list[dict]:
    rows: list[dict] = []
    seen: set[tuple] = set()
    paging = _find_paging_field(film, "relatedMovies")
    if not paging:
        return rows
    for it in (paging.get("items") or []):
        movie = _resolve_obj(apollo, it) or it
        if not isinstance(movie, dict):
            continue
        mid = movie.get("id")
        if not isinstance(mid, int) or mid == kp_id:
            continue
        rel_raw = str(movie.get("relationType") or "").upper()
        rel = APOLLO_RELATION_MAP.get(rel_raw, "related")
        if (mid, rel) in seen:
            continue
        seen.add((mid, rel))
        rows.append({"similar_kp_id": mid, "relation": rel})
    return rows


def _extract_seasons_from_apollo(apollo: dict, film: dict
                                 ) -> tuple[list[dict], list[dict]]:
    seasons_out: list[dict] = []
    episodes_out: list[dict] = []

    paging = _find_paging_field(film, "seasons")
    if paging:
        for it in (paging.get("items") or []):
            season = _resolve_obj(apollo, it)
            if not isinstance(season, dict):
                continue
            s_no = season.get("number")
            if not isinstance(s_no, int):
                continue
            eps = season.get("episodes") or []
            ep_count = 0
            years: list[int] = []
            for ep_it in eps:
                ep = _resolve_obj(apollo, ep_it)
                if not isinstance(ep, dict):
                    continue
                ep_no = ep.get("number")
                if not isinstance(ep_no, int):
                    continue
                release = ep.get("releaseDate") or ep.get("release_date")
                release_iso = None
                if isinstance(release, str):
                    release_iso = (release[:10]
                                   if ISO_DATE_RE.match(release[:10]) else None)
                    if release_iso:
                        y = as_int(release_iso[:4])
                        if y:
                            years.append(y)
                ep_dur = ep.get("duration")
                if not isinstance(ep_dur, int):
                    ep_dur = None
                episodes_out.append({
                    "season_number": s_no,
                    "episode_number": ep_no,
                    "title": clean(ep.get("name") or ep.get("title")),
                    "release_date": release_iso,
                    "duration_minutes": ep_dur,
                    "description": clean(ep.get("synopsis")),
                })
                ep_count += 1
            seasons_out.append({
                "season_number": s_no,
                "year": min(years) if years else None,
                "episodes_count": ep_count or None,
                "title": None, "description": None,
            })

    if not episodes_out:
        eps_paging = _find_paging_field(film, "episodes")
        if eps_paging:
            for it in (eps_paging.get("items") or []):
                ep = _resolve_obj(apollo, it)
                if not isinstance(ep, dict):
                    continue
                s_no = ep.get("seasonNumber") or ep.get("season_number")
                ep_no = ep.get("number") or ep.get("episodeNumber")
                if not isinstance(s_no, int) or not isinstance(ep_no, int):
                    continue
                release = ep.get("releaseDate") or ep.get("release_date")
                release_iso = None
                if isinstance(release, str) and ISO_DATE_RE.match(release[:10]):
                    release_iso = release[:10]
                episodes_out.append({
                    "season_number": s_no,
                    "episode_number": ep_no,
                    "title": clean(ep.get("name") or ep.get("title")),
                    "release_date": release_iso,
                    "duration_minutes": (ep.get("duration")
                                         if isinstance(ep.get("duration"), int)
                                         else None),
                    "description": clean(ep.get("synopsis")),
                })

    episodes_out.sort(key=lambda e: (e["season_number"], e["episode_number"]))
    return seasons_out, episodes_out


def _extract_lookup_from_apollo(apollo: dict, film: dict, out: dict) -> None:
    for field, json_field in (("genres", "genres_json"),
                              ("countries", "countries_json")):
        items = film.get(field)
        if not isinstance(items, list) or not items:
            continue
        resolved = []
        for it in items:
            obj = _resolve_obj(apollo, it)
            if obj:
                resolved.append(obj)
        names = [clean(g.get("name")) for g in resolved if g.get("name")]
        names = [n for n in names if n]
        if names:
            _set_if_empty(out, json_field, json_list(names))


def parse_apollo_full(html: str, kp_id: int) -> dict:
    result = {"values": {}, "credits": [], "similar": [],
              "seasons": [], "episodes": [], "ok": False,
              "strategy": "fail",
              "flags": {"facts_total": 0, "bloopers_total": 0,
                        "related_movies_total": 0, "seasons_total": 0,
                        "episodes_total": 0, "has_main_trailer": False}}
    body = _get_script_bodies(html)
    if not body:
        return result

    apollo = _extract_full_apollo(body)
    strategy = "full_dict"
    if apollo is None:
        apollo = _collect_mini_apollo(body)
        strategy = "mini"
    if not apollo:
        return result

    film = _find_film_node(apollo, kp_id)
    if film is None:
        return result

    values = result["values"]
    _parse_film_dict(film, values, apollo)
    _extract_lookup_from_apollo(apollo, film, values)
    result["credits"] = _extract_credits_from_apollo(apollo, film, body)
    result["similar"] = _extract_similar_from_apollo(apollo, film, kp_id)
    seasons, episodes = _extract_seasons_from_apollo(apollo, film)
    result["seasons"] = seasons
    result["episodes"] = episodes
    result["flags"] = _extract_skip_flags(film)
    result["ok"] = True
    result["strategy"] = strategy
    return result


# ============================================================
#           DOM-FALLBACK (всегда вызывается — добирает поля)
# ============================================================
def _jsonld(soup: BeautifulSoup) -> dict | None:
    candidates: list[dict] = []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(script.string or "")
        except (ValueError, TypeError):
            continue
        items = data if isinstance(data, list) else [data]
        for it in items:
            if isinstance(it, dict) and it.get("@type") in ("Movie", "TVSeries"):
                candidates.append(it)
    if not candidates:
        return None

    def score(d):
        return sum(1 for k in ("name", "description", "image", "genre",
                              "actor", "director", "aggregateRating",
                              "datePublished") if d.get(k))
    candidates.sort(key=score, reverse=True)
    return candidates[0]


def _dt_ids(soup: BeautifulSoup) -> dict[str, str]:
    out: dict[str, str] = {}
    for el in soup.find_all(attrs={"data-test-id": True}):
        key = el.get("data-test-id")
        if not key or key in out:
            continue
        txt = el.get_text(" ", strip=True)
        if txt and len(txt) < 500:
            out[key] = txt
    return out


def _meta(soup: BeautifulSoup, prop: str) -> str | None:
    m = soup.find("meta", attrs={"property": prop}) or \
        soup.find("meta", attrs={"name": prop})
    return clean(m.get("content")) if m else None


def _extract_dt_staff(soup: BeautifulSoup) -> list[dict]:
    rows: list[dict] = []
    order: dict[str, int] = {}
    seen: set[tuple] = set()
    for key, role in DT_STAFF_ROLES.items():
        for el in soup.find_all(attrs={"data-test-id": key}):
            names: list[str] = []
            for a in el.find_all("a", href=re.compile(r"/name/\d+")):
                n = clean(a.get_text(" ", strip=True))
                if n and n not in names:
                    names.append(n)
            if not names:
                text = _ROLE_PREFIX_RE.sub("", el.get_text(" ", strip=True))
                names = [clean(x) for x in text.split(",") if clean(x)]
            for n in names:
                fp = (role, n)
                if fp in seen:
                    continue
                seen.add(fp)
                order[role] = order.get(role, 0) + 1
                rows.append({"role_type": role, "name": n,
                             "character_name": None,
                             "order_no": order[role]})
    return rows


def _parse_premieres_dom(soup: BeautifulSoup, dt: dict) -> dict:
    out = {"world": None, "ru": None, "digital": None}

    def assign(kind, iso):
        if iso and not out[kind]:
            out[kind] = iso

    if "worldPremieres" in dt:
        assign("world", parse_ru_date(dt["worldPremieres"]))
    if "ruPremiere" in dt:
        assign("ru", parse_ru_date(dt["ruPremiere"]))
    for label, kind in (("Премьера в мире", "world"),
                        ("Премьера в России", "ru"),
                        ("Цифровая премьера", "digital")):
        for s in soup.find_all(string=re.compile(label, re.IGNORECASE)):
            parent = s.parent
            if parent:
                iso = parse_ru_date(parent.get_text(" ", strip=True))
                if iso:
                    assign(kind, iso)
                    break
    return out


def _parse_alternatives_dom(soup: BeautifulSoup) -> list[str]:
    alts: list[str] = []
    for block in soup.find_all(
            attrs={"data-test-id": re.compile(
                r"title-alt|alt-names|alt-names-list|alternative",
                re.IGNORECASE)}):
        for el in block.find_all(["li", "span", "p"]):
            t = clean(el.get_text(" ", strip=True))
            if t and t not in alts:
                alts.append(t)
    return alts


def _parse_backdrop_from_main(soup: BeautifulSoup) -> str | None:
    for el in soup.find_all(
            attrs={"data-test-id": re.compile(
                r"backdrop|cover", re.IGNORECASE)}):
        for img in el.find_all("img"):
            src = img.get("src") or img.get("data-src")
            if _is_valid_image(src):
                return clean(src)
    for el in soup.find_all(style=re.compile(r"background-image")):
        m = re.search(r"url\(['\"]?([^'\")]+)['\"]?\)", el["style"])
        if m and _is_valid_image(m.group(1)):
            return clean(m.group(1))
    return None


def _parse_poster_from_jsonld(jsonld: dict) -> str | None:
    if not jsonld:
        return None
    img = jsonld.get("image")
    if isinstance(img, str) and _is_valid_image(img):
        return _upgrade_poster_url(img)
    if isinstance(img, dict):
        url = img.get("url") or img.get("contentUrl")
        if isinstance(url, str) and _is_valid_image(url):
            return _upgrade_poster_url(url)
    return None


def dom_fallback(soup: BeautifulSoup, values: dict, kp_id: int,
                 final_url: str) -> dict:
    out = dict(values)
    out.setdefault("source_url", final_url)
    jsonld = _jsonld(soup)
    dt = _dt_ids(soup)

    if jsonld:
        t = (jsonld.get("@type") or "").lower()
        out.setdefault("content_type", "series" if t == "tvseries" else "film")
        _set_if_empty(out, "title_ru", clean(jsonld.get("name")))
        _set_if_empty(out, "title_original",
                      clean(jsonld.get("alternateName")
                            or jsonld.get("alternativeHeadline")))
        _set_if_empty(out, "description",
                      _clean_description(clean(jsonld.get("description"))))

        poster = _parse_poster_from_jsonld(jsonld)
        if poster:
            out["poster_url"] = poster

        _set_if_empty(out, "age_rating",
                      _age_rating_from_any(jsonld.get("contentRating")))
        ar = jsonld.get("aggregateRating") or {}
        _set_if_empty(out, "rating_kp", as_float(ar.get("ratingValue")))
        _set_if_empty(out, "rating_kp_count", as_int(ar.get("ratingCount")))

        g = jsonld.get("genre") or []
        if isinstance(g, str):
            g = [g]
        if g:
            _set_if_empty(out, "genres_json",
                          json_list([str(x) for x in g]))

        dp = jsonld.get("datePublished") or jsonld.get("dateCreated")
        if dp and ISO_DATE_RE.match(str(dp)[:10]):
            _set_if_empty(out, "premiere_world", str(dp)[:10])

        trailer = jsonld.get("trailer")
        if isinstance(trailer, dict):
            url = clean(trailer.get("url") or trailer.get("embedUrl"))
            if url:
                _set_if_empty(out, "trailer_url", url)

    og = _meta(soup, "og:image")
    if _is_valid_image(og):
        _set_if_empty(out, "backdrop_url", og)
    _set_if_empty(out, "title_ru", _meta(soup, "og:title"))

    if "year" in dt:
        m = re.search(r"(\d{4})", dt["year"])
        if m:
            _set_if_empty(out, "year", int(m.group(1)))
        ms = SEASON_HINT_RE.search(dt["year"])
        if ms:
            _set_if_empty(out, "seasons_count", int(ms.group(1)))

    if "countries" in dt:
        text = re.sub(r"^Страна\s*", "", dt["countries"]).strip()
        if text:
            _set_if_empty(out, "countries_json",
                          json_list([c.strip() for c in text.split(",")
                                     if c.strip()]))

    for k in ("slogan", "tagline"):
        if k in dt:
            sl = _clean_slogan(dt[k])
            if sl:
                _set_if_empty(out, "slogan", sl)
                break

    if "age-limits" in dt:
        _set_if_empty(out, "age_rating",
                      _age_rating_from_any(dt["age-limits"]))
    if "ratingMPAA" in dt:
        _set_if_empty(out, "age_rating",
                      _age_rating_from_any(dt["ratingMPAA"]))
    if "ageRestriction" in dt:
        _set_if_empty(out, "age_rating",
                      _age_rating_from_any(dt["ageRestriction"]))

    prem = _parse_premieres_dom(soup, dt)
    _set_if_empty(out, "premiere_world", prem["world"])
    _set_if_empty(out, "premiere_ru", prem["ru"])
    _set_if_empty(out, "premiere_digital", prem["digital"])

    alts = _parse_alternatives_dom(soup)
    ru_t = out.get("title_ru")
    orig_t = out.get("title_original")
    alts = [a for a in alts if a and a != ru_t and a != orig_t]
    if alts:
        _set_if_empty(out, "title_alternative_json", json_list(alts))

    _set_if_empty(out, "backdrop_url", _parse_backdrop_from_main(soup))

    if not out.get("title_ru"):
        h1 = soup.find("h1")
        if h1:
            _set_if_empty(out, "title_ru",
                          clean(h1.get_text(" ", strip=True)))

    if out.get("poster_url"):
        out["poster_url"] = _upgrade_poster_url(out["poster_url"])

    out["_dt_staff"] = _extract_dt_staff(soup)
    return out


def _finalize_values(values: dict, final_url: str) -> None:
    is_series_url = "/series/" in final_url
    _set_if_empty(values, "source_url", final_url)

    if is_series_url:
        values.setdefault("content_type", "series")
    values.setdefault(
        "content_type",
        "series" if (values.get("seasons_count") or 0) > 1 else "film",
    )
    if values.get("content_type") == "series":
        values.pop("duration_minutes", None)
        sdur = values.pop("_series_duration", None)
        if sdur:
            values["duration_minutes"] = sdur
        values.setdefault("seasons_count", 0)
        if values.get("episodes_count") is None:
            values["episodes_count"] = 0
    else:
        values.pop("_series_duration", None)

    today = date.today().isoformat()
    if values.get("premiere_world"):
        values["status"] = ("released" if values["premiere_world"] <= today
                            else "upcoming")
        values["is_released"] = 1 if values["status"] == "released" else 0
    elif values.get("year"):
        values["status"] = ("released" if values["year"] <= date.today().year
                            else "upcoming")
        values["is_released"] = 1 if values["status"] == "released" else 0
    else:
        values["status"] = "unknown"


# ============================================================
#       ПАРСЕРЫ ДОП. СТРАНИЦ
# ============================================================
def _staff_role_from_header(text: str) -> str | None:
    low = (text or "").lower()
    for needle, role in STAFF_ROLE_MAP:
        if needle in low:
            return role
    return None


def _extract_character(a) -> str | None:
    parent = a
    for _ in range(4):
        parent = parent.parent if parent else None
        if not parent:
            break
        text = parent.get_text(" ", strip=True)
        m = re.search(r"(?:в\s+роли|роль)\s*[:\-]?\s*(.+?)$",
                      text, re.IGNORECASE | re.DOTALL)
        if m:
            val = clean(m.group(1))
            if val and 20 < len(val) < 200 and val.lower() != "себя":
                return val
    return None


def parse_staff_page(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    order: dict[str, int] = {}
    seen: set[tuple] = set()

    def add(role, name, char):
        fp = (role, name, char or "")
        if fp in seen:
            return
        seen.add(fp)
        order[role] = order.get(role, 0) + 1
        rows.append({"role_type": role, "name": name,
                     "character_name": char, "order_no": order[role]})

    for section in soup.find_all(
            attrs={"data-test-id": re.compile(
                r"staff|cast|creator", re.IGNORECASE)}):
        h = section.find(["h2", "h3", "h4"])
        role = _staff_role_from_header(h.get_text(" ", strip=True) if h else "")
        if not role:
            continue
        for a in section.find_all("a", href=re.compile(r"/name/\d+")):
            name = clean(a.get_text(" ", strip=True))
            if not name:
                continue
            char = _extract_character(a) if role in ("actor", "voice") else None
            add(role, name, char)

    if not rows:
        for h in soup.find_all(["h2", "h3", "h4"]):
            role = _staff_role_from_header(h.get_text(" ", strip=True))
            if not role:
                continue
            block = h.find_parent(["section", "div"])
            if not block:
                continue
            for a in block.find_all("a", href=re.compile(r"/name/\d+")):
                name = clean(a.get_text(" ", strip=True))
                if not name:
                    continue
                char = _extract_character(a) if role in ("actor", "voice") else None
                add(role, name, char)
    return rows


def parse_episodes_page(html: str) -> tuple[list[dict], list[dict], int | None]:
    soup = BeautifulSoup(html, "lxml")
    seasons: list[dict] = []
    episodes: list[dict] = []
    first_dur: int | None = None

    for block in soup.find_all(
            attrs={"data-test-id": re.compile(r"^eplists", re.IGNORECASE)}):
        block_id = block.get("data-test-id") or ""
        sm = re.search(r"eplists-?(\d+)", block_id)
        season_no = int(sm.group(1)) if sm else 1
        items = block.find_all(attrs={"data-test-id": re.compile(
            r"^eplists-.*item|episode-item", re.IGNORECASE)}) or block.find_all("li")
        for i, it in enumerate(items, start=1):
            num_el = it.find(attrs={"data-test-id": re.compile(
                r"number|num", re.IGNORECASE)})
            ep_no = as_int(num_el.get_text(strip=True)) if num_el else i
            name_el = it.find(attrs={"data-test-id": re.compile(
                r"name", re.IGNORECASE)}) or it.find("a")
            title = clean(name_el.get_text(" ", strip=True)) if name_el else None
            text = it.get_text(" ", strip=True)
            dm = EP_DATE_RE.search(text)
            rdate = _iso_from_dmy(dm) if dm else None
            dur = None
            dm2 = re.search(r"(\d+)\s*мин", text)
            if dm2:
                dur = as_int(dm2.group(1))
            if first_dur is None and dur:
                first_dur = dur
            ep_link = None
            a = it.find("a", href=re.compile(r"/episodes/\d+/\d+"))
            if a:
                ep_link = urljoin(BASE, a["href"])
            episodes.append({
                "season_number": season_no, "episode_number": ep_no or i,
                "title": title, "release_date": rdate,
                "duration_minutes": dur, "description": None,
                "_link": ep_link,
            })

    if not episodes:
        # Старый XHTML-макет страницы серий: названия лежат в тексте ссылок
        # вида `/series/<id>/season-<s>/episode-<e>`. Кинопоиск отдаёт его
        # вместо нового (`data-test-id="eplists"`) части сериалов.
        seen: set[tuple[int, int]] = set()
        for a in soup.select("a.episode-page-link[href]"):
            href = a.get("href") or ""
            m = re.search(r"/season-(\d+)/episode-(\d+)", href)
            if not m:
                continue
            s_no, e_no = int(m.group(1)), int(m.group(2))
            if (s_no, e_no) in seen:
                continue
            seen.add((s_no, e_no))
            episodes.append({
                "season_number": s_no, "episode_number": e_no,
                "title": clean(a.get_text(" ", strip=True)),
                "release_date": None, "duration_minutes": None,
                "description": None, "_link": urljoin(BASE, href),
            })

    if not episodes:
        for row in soup.find_all("tr"):
            cells = [c.get_text(" ", strip=True)
                     for c in row.find_all(["td", "th"])]
            if len(cells) < 2:
                continue
            m = re.match(r"(\d+)\s*сезон[,\s]+(\d+)\s*серия",
                         cells[0], re.IGNORECASE)
            if m:
                episodes.append({
                    "season_number": int(m.group(1)),
                    "episode_number": int(m.group(2)),
                    "title": clean(cells[1]) if len(cells) > 1 else None,
                    "release_date": None, "duration_minutes": None,
                    "description": None, "_link": None,
                })

    by_season: dict[int, list[dict]] = {}
    for ep in episodes:
        by_season.setdefault(ep["season_number"], []).append(ep)
    for s_no in sorted(by_season):
        eps = by_season[s_no]
        years = []
        for ep in eps:
            if ep["release_date"]:
                y = as_int(ep["release_date"][:4])
                if y:
                    years.append(y)
        seasons.append({
            "season_number": s_no,
            "year": min(years) if years else None,
            "episodes_count": len(eps), "title": None, "description": None,
        })
    episodes.sort(key=lambda e: (e["season_number"], e["episode_number"]))
    return seasons, episodes, first_dur


def parse_episode_page(html: str) -> tuple[int | None, str | None]:
    soup = BeautifulSoup(html, "lxml")
    dur = None
    syn = None
    for el in soup.find_all(attrs={"data-test-id": re.compile(
            r"duration", re.IGNORECASE)}):
        dur = parse_duration(el.get_text(" ", strip=True))
        if dur:
            break
    for el in soup.find_all(attrs={"data-test-id": re.compile(
            r"synopsis|description", re.IGNORECASE)}):
        t = clean(el.get_text(" ", strip=True))
        if t and len(t) > 20:
            syn = t
            break
    if not syn:
        syn = _meta(soup, "description")
    return dur, syn


def parse_relations_page(html: str, kp_id: int) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[tuple] = set()

    def add(target, relation):
        if target == kp_id or (target, relation) in seen:
            return
        seen.add((target, relation))
        rows.append({"similar_kp_id": target, "relation": relation})

    for h in soup.find_all(["h2", "h3", "h4"]):
        header = h.get_text(" ", strip=True).lower()
        rel = None
        for needle, r in RELATION_TITLE_MAP:
            if needle in header:
                rel = r
                break
        if not rel:
            continue
        block = h.find_parent(["section", "div"])
        if not block:
            continue
        for a in block.find_all("a", href=re.compile(r"/film/\d+|/series/\d+")):
            m = re.search(r"/(?:film|series)/(\d+)", a["href"])
            if m:
                add(int(m.group(1)), rel)
    return rows


def parse_similar_page(html: str, kp_id: int) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[int] = set()
    for a in soup.find_all("a", href=re.compile(r"/film/\d+|/series/\d+")):
        m = re.search(r"/(?:film|series)/(\d+)", a["href"])
        if not m:
            continue
        sid = int(m.group(1))
        if sid == kp_id or sid in seen:
            continue
        seen.add(sid)
        rows.append({"similar_kp_id": sid, "relation": "similar"})
    return rows


def parse_facts_page(html: str, default_type: str = "fact") -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    for i, block in enumerate(soup.find_all(
            attrs={"data-test-id": re.compile(
                r"^fact|^blooper", re.IGNORECASE)}), start=1):
        text = clean(block.get_text(" ", strip=True))
        if not text or len(text) < 20:
            continue
        low = text.lower()
        spoiler = 1 if ("спойлер" in low
                        or block.get("data-spoiler") == "true") else 0
        kind = default_type
        if "blooper" in (block.get("data-test-id") or "").lower():
            kind = "blooper"
        rows.append({"text": text, "type": kind, "spoiler": spoiler,
                     "order_no": i})
    return rows


def parse_studios_page(html: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    names: list[str] = []
    for a in soup.find_all("a", href=re.compile(r"/studio/\d+")):
        name = clean(a.get_text(" ", strip=True))
        if name and name not in names:
            names.append(name)
    return names


def parse_images_page(html: str, kind: str, limit: int = 10) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    for i, img in enumerate(soup.find_all("img"), start=1):
        src = img.get("src") or img.get("data-src") or img.get("data-original")
        if not _is_valid_image(src):
            continue
        src = re.sub(r"/w_\d+_h_\d+[^/]*/", "/", src)
        image_type = "backdrop" if kind == "cover" else kind
        rows.append({"image_type": image_type, "url": src, "order_no": i})
        if len(rows) >= limit:
            break
    return rows


# ============================================================
#              RAW / DEBUG
# ============================================================
def save_raw(kp_id: int, bundle: dict) -> tuple[str, str]:
    bucket = f"{kp_id // 1000 * 1000:07d}"
    target = RAW_DIR / bucket / f"{kp_id:07d}.json.gz"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(bundle, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(payload, 6)
    target.write_bytes(compressed)
    return (target.relative_to(ROOT).as_posix(),
            hashlib.sha256(compressed).hexdigest())


def _save_debug(name: str, html: str | None) -> None:
    if not html:
        return
    dbg = ROOT / "logs" / name
    dbg.parent.mkdir(parents=True, exist_ok=True)
    dbg.write_text(html, encoding="utf-8")


# ============================================================
#       СБОРКА BUNDLE
# ============================================================
def fetch_film(client: HtmlClient, args, skip: set[str], kp_id: int) -> dict:
    main_html = client.get(FILM_PAGE.format(id=kp_id))
    if not main_html:
        return {"kp_id": kp_id, "not_found": True}
    final_url = client.last_url() or FILM_PAGE.format(id=kp_id)

    # 1) Apollo
    apollo = parse_apollo_full(main_html, kp_id)
    values = apollo["values"]
    credits = apollo["credits"]
    similar = apollo["similar"]
    seasons = apollo["seasons"]
    episodes = apollo["episodes"]
    flags = apollo["flags"]
    strat = apollo["strategy"]

    if args.verbose and strat in ("full_dict", "mini"):
        print(
            f"\n    [apollo] credits={len(credits)}, "
            f"similar={len(similar)}, seasons={len(seasons)}, "
            f"episodes={len(episodes)}, "
            f"trailer={'yes' if values.get('trailer_url') else 'no'}, "
            f"facts={flags['facts_total']}, bloopers={flags['bloopers_total']}, "
            f"related={flags['related_movies_total']}, "
            f"seasons_total={flags['seasons_total']}",
            flush=True,
        )

    # 2) DOM — всегда (добирает poster 600×900, age, premieres, alt)
    soup = BeautifulSoup(main_html, "lxml")
    values = dom_fallback(soup, values, kp_id, final_url)
    _finalize_values(values, final_url)

    # 3) Параллельные доп. запросы — СКИП по Apollo total
    no_skip = getattr(args, "no_skip", False)

    need_staff = (not credits) and ("staff" not in skip)
    need_facts_page = ("facts" not in skip) and (
        no_skip or flags["facts_total"] > 0)
    need_bloopers_page = ("facts" not in skip) and (
        no_skip or flags["bloopers_total"] > 0)
    need_studio = "studios" not in skip and not values.get("studios_json")
    need_box = "box_office" not in skip and not values.get("box_office_json")
    need_trailer = ("videos" not in skip
                    and not values.get("trailer_url")
                    and (no_skip or flags["has_main_trailer"]))
    need_episodes = ("seasons" not in skip
                     and values.get("content_type") == "series"
                     and not seasons
                     and (no_skip
                          or flags["seasons_total"] > 0
                          or flags["episodes_total"] > 0))
    # related: при 0 — пропускаем; при 1 — тоже пропускаем (в API пусто);
    # при >=2 — запрашиваем
    need_similar = (not similar
                    and ("similar" not in skip or "relations" not in skip)
                    and (no_skip or flags["related_movies_total"] >= 2))
    need_stills = "stills" not in skip
    need_cover = not values.get("backdrop_url")

    parallel_n = max(1, int(getattr(args, "parallel", 1) or 1))
    executor = (ThreadPoolExecutor(max_workers=parallel_n)
                if parallel_n > 1 else None)
    jobs: dict = {}

    def _submit(name: str, url: str, params=None):
        if executor:
            jobs[name] = executor.submit(client.get, url, params)
        else:
            jobs[name] = ("SYNC", url, params)

    if need_staff:
        _submit("staff", STAFF_PAGE.format(id=kp_id))
    if need_facts_page:
        _submit("facts", FACTS_PAGE.format(id=kp_id))
    if need_bloopers_page:
        _submit("bloopers", BLOOPERS_PAGE.format(id=kp_id))
    if need_studio:
        _submit("studio", STUDIOS_PAGE.format(id=kp_id))
    if need_box:
        _submit("box", BOX_PAGE.format(id=kp_id))
    if need_trailer:
        _submit("trailer", TRAILER_PAGE.format(id=kp_id))
    if need_episodes:
        _submit("episodes", EPISODES_PAGE.format(id=kp_id))
    if need_similar:
        _submit("relations", RELATIONS_PAGE.format(id=kp_id))
        _submit("similar", SIMILAR_PAGE.format(id=kp_id))
    if need_cover:
        _submit("cover", IMAGES_PAGE.format(id=kp_id), {"type": "cover"})
    if need_stills:
        _submit("stills", IMAGES_PAGE.format(id=kp_id), {"type": "still"})

    fetched: dict = {}
    if executor:
        for name, fut in jobs.items():
            try:
                fetched[name] = fut.result()
            except Exception:
                fetched[name] = None
        executor.shutdown(wait=False)
    else:
        for name, item in jobs.items():
            if isinstance(item, tuple) and item[0] == "SYNC":
                _, url, params = item
                try:
                    fetched[name] = client.get(url, params)
                except Exception:
                    fetched[name] = None

    # 4) обработка результатов
    if need_staff and fetched.get("staff"):
        credits = parse_staff_page(fetched["staff"])

    if not credits:
        dt_staff = values.get("_dt_staff") or []
        if dt_staff:
            credits = list(dt_staff)

    if need_episodes and fetched.get("episodes"):
        seasons, episodes, first_dur = parse_episodes_page(fetched["episodes"])
        if getattr(args, "with_episode_synopsis", False):
            for ep in episodes:
                link = ep.pop("_link", None)
                if not link:
                    continue
                ep_html = client.get(link)
                if not ep_html:
                    continue
                dur, syn = parse_episode_page(ep_html)
                if dur:
                    ep["duration_minutes"] = dur
                if syn:
                    ep["description"] = syn
        else:
            for ep in episodes:
                ep.pop("_link", None)
        if not values.get("duration_minutes") and first_dur:
            values["duration_minutes"] = first_dur

    if need_similar:
        for name in ("relations", "similar"):
            html = fetched.get(name)
            if not html:
                continue
            if name == "relations":
                similar.extend(parse_relations_page(html, kp_id))
            else:
                similar.extend(parse_similar_page(html, kp_id))

    facts: list[dict] | None = None
    if need_facts_page or need_bloopers_page:
        facts = []
        if fetched.get("facts"):
            facts.extend(parse_facts_page(fetched["facts"], "fact"))
        if fetched.get("bloopers"):
            facts.extend(parse_facts_page(fetched["bloopers"], "blooper"))

    if need_studio and fetched.get("studio"):
        studios = parse_studios_page(fetched["studio"])
        if studios:
            values["studios_json"] = json_list(studios)

    if need_trailer and fetched.get("trailer"):
        m = re.search(
            r"(https?://widgets\.kinopoisk\.ru/discovery/trailer/\d+[^\"'\s<>]*)",
            fetched["trailer"])
        if m:
            values["trailer_url"] = m.group(1).replace("\\/", "/")

    if seasons:
        values["seasons_count"] = len(seasons)
    if episodes:
        values["episodes_count"] = len(episodes)

    # 5) images
    images: list[dict] = []
    if values.get("poster_url"):
        images.append({"image_type": "poster",
                       "url": values["poster_url"], "order_no": 1})

    if not values.get("backdrop_url") and fetched.get("cover"):
        covers = parse_images_page(fetched["cover"], "cover", 1)
        if covers:
            values["backdrop_url"] = covers[0]["url"]
    if values.get("backdrop_url"):
        images.append({"image_type": "backdrop",
                       "url": values["backdrop_url"], "order_no": 1})

    if need_stills and fetched.get("stills"):
        images.extend(parse_images_page(fetched["stills"], "still",
                                        args.stills_limit))

    keep_stills = "stills" in skip

    values.pop("_jsonld_directors", None)
    values.pop("_jsonld_actors", None)
    values.pop("_dt_staff", None)
    values.pop("_series_duration", None)
    raw_path = raw_sha256 = None
    if not args.no_raw:
        bundle = {
            "source": "html", "kp_id": kp_id, "final_url": final_url,
            "fetched_at": utc_now(), "apollo_strategy": strat,
            "apollo_flags": flags,
            "values": values, "credits": credits,
            "seasons": seasons, "episodes": episodes,
            "similar": similar, "facts": facts, "images": images,
        }
        raw_path, raw_sha256 = save_raw(kp_id, bundle)

    return {
        "kp_id": kp_id, "not_found": False,
        "is_series": values.get("content_type") == "series",
        "values": values, "credits": credits,
        "seasons": seasons, "episodes": episodes,
        "similar": similar,
        "similar_fetched": ("similar" not in skip
                            or "relations" not in skip),
        "facts": facts,
        "images": images, "keep_stills": keep_stills,
        "apollo_strategy": strat, "apollo_flags": flags,
        "raw_path": raw_path, "raw_sha256": raw_sha256,
    }


# ============================================================
#              ЗАПИСЬ В БД
# ============================================================
def apply_film(conn, kp_id, values, overwrite, raw_path, raw_sha256):
    row = conn.execute("SELECT * FROM kp_films WHERE kp_id = ?", (kp_id,)).fetchone()
    if not row:
        conn.execute("INSERT INTO kp_films (kp_id, source_stage) "
                     "VALUES (?, 'manual')", (kp_id,))
        row = conn.execute("SELECT * FROM kp_films WHERE kp_id = ?", (kp_id,)).fetchone()
    updates: dict = {}
    for f, v in values.items():
        if f not in FILL_FIELDS or v in (None, ""):
            continue
        if f == "poster_url":
            v = _upgrade_poster_url(v)
        if is_placeholder(f, v):
            continue
        if overwrite or is_empty(f, row[f]):
            updates[f] = v
    title_ru = updates.get("title_ru") or row["title_ru"]
    if title_ru:
        updates["title_key"] = normalize_title(title_ru)
    title_original = updates.get("title_original") or row["title_original"]
    if title_original:
        updates["title_key_original"] = normalize_title(title_original)
    now = utc_now()
    updates["source_stage"] = "manual"
    updates["scraped_at"] = now
    if raw_path:
        updates["raw_path"] = raw_path
        updates["raw_sha256"] = raw_sha256
    assignments = ", ".join(f"{f} = ?" for f in updates)
    conn.execute(f"UPDATE kp_films SET {assignments}, updated_at = ? "
                 f"WHERE kp_id = ?", [*updates.values(), now, kp_id])
    return sorted(updates)


def ratings_to_update(conn, kp_id, values) -> list[str]:
    """16.3: какие оценки реально изменятся (только чтение, для dry-run)."""
    row = conn.execute(
        f"SELECT {', '.join(RATING_FIELDS)} FROM kp_films WHERE kp_id = ?",
        (kp_id,)).fetchone()
    if not row:
        return []
    current = dict(zip(RATING_FIELDS, row))
    changed: list[str] = []
    for field in RATING_FIELDS:
        value = values.get(field)
        if value in (None, ""):
            continue
        if current[field] != value:
            changed.append(field)
    return sorted(changed)


def update_ratings(conn, kp_id, values) -> list[str]:
    """16.3: обновить только оценки, и только если они изменились.

    Строку не создаёт: если тайтла нет в каталоге, возвращает пустой список.
    `None`/пустые значения из HTML не затирают старые оценки.
    """
    changed = ratings_to_update(conn, kp_id, values)
    if not changed:
        return []
    updates = {field: values[field] for field in changed}
    assignments = ", ".join(f"{field} = ?" for field in updates)
    conn.execute(f"UPDATE kp_films SET {assignments} WHERE kp_id = ?",
                 [*updates.values(), kp_id])
    return changed


def apply_credits(conn, kp_id, rows, overwrite):
    if overwrite:
        conn.execute("DELETE FROM kp_credits WHERE kp_id = ?", (kp_id,))
    if not rows:
        return 0
    conn.executemany(
        "INSERT INTO kp_credits (kp_id, role_type, name, character_name, "
        "order_no, source) VALUES (?, ?, ?, ?, ?, 'manual') "
        "ON CONFLICT DO UPDATE SET order_no = excluded.order_no, source = 'manual'",
        [(kp_id, r["role_type"], r["name"], r["character_name"], r["order_no"])
         for r in rows])
    return len(rows)


def apply_seasons(conn, kp_id, rows, overwrite):
    if overwrite:
        conn.execute("DELETE FROM kp_seasons WHERE kp_id = ?", (kp_id,))
    if not rows:
        return 0
    conn.executemany(
        "INSERT INTO kp_seasons (kp_id, season_number, title, year, "
        "episodes_count, description, source) "
        "VALUES (?, ?, ?, ?, ?, ?, 'manual') "
        "ON CONFLICT(kp_id, season_number) DO UPDATE SET "
        "title=COALESCE(excluded.title, kp_seasons.title), "
        "year=COALESCE(excluded.year, kp_seasons.year), "
        "episodes_count=COALESCE(excluded.episodes_count, kp_seasons.episodes_count), "
        "description=COALESCE(excluded.description, kp_seasons.description), "
        "source='manual'",
        [(kp_id, r["season_number"], r["title"], r["year"],
          r["episodes_count"], r["description"]) for r in rows])
    return len(rows)


def apply_episodes(conn, kp_id, rows, overwrite):
    if overwrite:
        conn.execute("DELETE FROM kp_episodes WHERE kp_id = ?", (kp_id,))
    if not rows:
        return 0
    conn.executemany(
        "INSERT INTO kp_episodes (kp_id, season_number, episode_number, "
        "title, release_date, duration_minutes, description, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'manual') "
        "ON CONFLICT(kp_id, season_number, episode_number) DO UPDATE SET "
        "title=COALESCE(excluded.title, kp_episodes.title), "
        "release_date=COALESCE(excluded.release_date, kp_episodes.release_date), "
        "duration_minutes=COALESCE(excluded.duration_minutes, kp_episodes.duration_minutes), "
        "description=COALESCE(excluded.description, kp_episodes.description), "
        "source='manual'",
        [(kp_id, r["season_number"], r["episode_number"], r["title"],
          r["release_date"], r["duration_minutes"], r["description"])
         for r in rows])
    return len(rows)


def apply_similar(conn, kp_id, rows, overwrite):
    if overwrite:
        conn.execute("DELETE FROM kp_similar WHERE kp_id = ?", (kp_id,))
    payload = [(kp_id, r["similar_kp_id"], r["relation"], i)
               for i, r in enumerate(rows, 1) if r["similar_kp_id"] != kp_id]
    if not payload:
        return 0
    conn.executemany(
        "INSERT INTO kp_similar (kp_id, similar_kp_id, relation, order_no, "
        "source) VALUES (?, ?, ?, ?, 'manual') "
        "ON CONFLICT(kp_id, similar_kp_id, relation) DO UPDATE SET "
        "order_no = excluded.order_no, source = 'manual'", payload)
    return len(payload)


def apply_facts(conn, kp_id, rows, overwrite):
    if overwrite:
        conn.execute("DELETE FROM kp_facts WHERE kp_id = ?", (kp_id,))
        existing: set[str] = set()
    else:
        existing = {r[0] for r in conn.execute(
            "SELECT text FROM kp_facts WHERE kp_id = ?", (kp_id,))}
    new_rows = [r for r in rows if r["text"] not in existing]
    if not new_rows:
        return 0
    conn.executemany(
        "INSERT INTO kp_facts (kp_id, text, type, spoiler, order_no, source) "
        "VALUES (?, ?, ?, ?, ?, 'manual')",
        [(kp_id, r["text"], r["type"], r["spoiler"], r["order_no"])
         for r in new_rows])
    return len(new_rows)


def apply_images(conn, kp_id, rows, overwrite, keep_stills=False):
    if overwrite:
        if keep_stills:
            conn.execute("DELETE FROM kp_images WHERE kp_id = ? "
                         "AND image_type <> 'still'", (kp_id,))
        else:
            conn.execute("DELETE FROM kp_images WHERE kp_id = ?", (kp_id,))
        existing: set[tuple] = set()
    else:
        existing = {(r[0], r[1]) for r in conn.execute(
            "SELECT image_type, url FROM kp_images WHERE kp_id = ?", (kp_id,))}
    new_rows = [r for r in rows if (r["image_type"], r["url"]) not in existing]
    if not new_rows:
        return 0
    conn.executemany(
        "INSERT INTO kp_images (kp_id, image_type, url, order_no, source) "
        "VALUES (?, ?, ?, ?, 'manual')",
        [(kp_id, r["image_type"], r["url"], r["order_no"]) for r in new_rows])
    return len(new_rows)


# ============================================================
#                       CLI-ХЕЛПЕРЫ
# ============================================================
def _clone_schema(src: Path, dst: Path) -> None:
    src_conn = sqlite3.connect(str(src))
    try:
        ddl = [row[0] for row in src_conn.execute(
            "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL "
            "ORDER BY CASE type WHEN 'table' THEN 0 "
            "WHEN 'index' THEN 1 ELSE 2 END, name").fetchall()]
    finally:
        src_conn.close()
    dst_conn = sqlite3.connect(str(dst))
    try:
        with dst_conn:
            for stmt in ddl:
                try:
                    dst_conn.execute(stmt)
                except sqlite3.Error as e:
                    print(f"  schema skip: {e}", flush=True)
    finally:
        dst_conn.close()


def load_cursor(conn) -> int | None:
    """Последний успешно обработанный kp_id из прошлого запуска."""
    try:
        row = conn.execute("SELECT cursor FROM sync_state WHERE source = ?",
                           (SYNC_SOURCE,)).fetchone()
    except sqlite3.Error:
        return None
    if not row or not row[0]:
        return None
    try:
        return int(row[0])
    except (TypeError, ValueError):
        return None


def save_state(conn, *, total: int, processed: int, cursor,
               status: str, notes: str = "") -> None:
    """Сохранить точку остановки: sync_state(source='html')."""
    try:
        with conn:
            conn.execute(
                "INSERT INTO sync_state (source, last_run_at, cursor, total, "
                "processed, status, notes) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(source) DO UPDATE SET "
                "last_run_at = excluded.last_run_at, "
                "cursor = excluded.cursor, total = excluded.total, "
                "processed = excluded.processed, status = excluded.status, "
                "notes = excluded.notes",
                (SYNC_SOURCE, utc_now(),
                 None if cursor is None else str(cursor),
                 total, processed, status, notes[:900]))
    except sqlite3.Error as e:
        print(f"  sync_state not saved: {e}", flush=True)


def format_eta(seconds: float | None) -> str:
    if seconds is None or seconds <= 0 or seconds != seconds:
        return "--:--:--"
    total = int(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def collect_ids(conn, args):
    if args.id:
        return [int(v) for v in args.id]
    if args.ids_file:
        raw = Path(args.ids_file).read_text(encoding="utf-8-sig")
        ids = []
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            head = re.split(r"[,;\t ]+", line)[0]
            if head.isdigit():
                ids.append(int(head))
        return ids
    q = "SELECT kp_id FROM kp_films"
    if args.where:
        q += f" WHERE {args.where}"
    q += " ORDER BY kp_id"
    if args.limit:
        q += f" LIMIT {int(args.limit)}"
    return [row[0] for row in conn.execute(q)]


# ============================================================
#                         MAIN
# ============================================================
def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    p = argparse.ArgumentParser(
        description="Fill kp_catalog.sqlite3 (HTML, Apollo v6).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--id", action="append")
    p.add_argument("--ids-file")
    p.add_argument("--from-db", action="store_true")
    p.add_argument("--ratings-only", action="store_true",
                   help="16.3: обновить только оценки (rating_kp/imdb и "
                        "счётчики), только для --id/--ids-file")
    p.add_argument("--where", default="detail_status = 'pending'")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--resume", action="store_true",
                   help="продолжить с курсора sync_state(source='html'), "
                        "пропуская уже обработанные kp_id")
    p.add_argument("--progress-every", type=float, default=15.0,
                   help="печатать строку прогресса раз в N секунд "
                        "(0 — на каждый фильм, как раньше)")
    p.add_argument("--shard", metavar="I/N",
                   help="только kp_id %% N == I (0-based)")
    p.add_argument("--db", default=None, metavar="PATH")
    p.add_argument("--max-rps", type=float, default=6.0,
                   help="глобальный лимит запросов/сек (default 6; "
                        "4 — безопасно, 8+ — риск 429)")
    p.add_argument("--burst", type=int, default=12,
                   help="размер burst в token bucket (default 12)")
    p.add_argument("--delay", type=float, default=None,
                   help="устаревший: эквивалент --max-rps 1/delay. "
                        "Игнорируется если задан --max-rps")
    p.add_argument("--workers", type=int, default=6,
                   help="потоков-фильмов (default 6)")
    p.add_argument("--parallel", type=int, default=8,
                   help="запросов одного фильма параллельно (default 8)")
    p.add_argument("--retries", type=int, default=3)
    p.add_argument("--max-requests", type=int, default=0)
    p.add_argument("--no-warmup", action="store_true")
    p.add_argument("--minimal", action="store_true")
    p.add_argument("--full", action="store_true")
    p.add_argument("--no-skip", action="store_true",
                   help="игнорировать Apollo total — запрашивать ВСЕ страницы "
                        "(медленнее, но 100%% как в API)")
    p.add_argument("--skip", default="")
    p.add_argument("--stills", action="store_true")
    p.add_argument("--stills-limit", type=int, default=10)
    p.add_argument("--studios", action="store_true")
    p.add_argument("--with-episode-synopsis", action="store_true")
    p.add_argument("--overwrite", action="store_true")
    p.add_argument("--no-raw", action="store_true")
    p.add_argument("--detail-status", choices=["skip", "ok", "pending"],
                   default="skip")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--backup", action="store_true")
    p.add_argument("--verbose", "-v", action="store_true")
    p.add_argument("--debug-html", action="store_true")
    args = p.parse_args()

    # --delay (deprecated) → --max-rps
    if args.delay is not None and args.delay > 0:
        args.max_rps = 1.0 / args.delay

    if args.minimal:
        skip = set(SKIPPABLE)
    else:
        skip = {x.strip() for x in args.skip.split(",") if x.strip()}
        if not args.stills:
            skip.add("stills")
    unknown = skip - set(SKIPPABLE)
    if unknown:
        raise SystemExit(f"unknown --skip: {', '.join(sorted(unknown))}")

    db_path = Path(args.db).expanduser() if args.db else DB_PATH
    if not db_path.exists():
        if not DB_PATH.exists():
            raise SystemExit(f"no database: {db_path}")
        print(f"creating {db_path} from schema of {DB_PATH}", flush=True)
        _clone_schema(DB_PATH, db_path)
    if not (args.id or args.ids_file or args.from_db):
        raise SystemExit("choose --id, --ids-file or --from-db")
    if args.ratings_only and args.from_db:
        raise SystemExit("--ratings-only: используйте --id/--ids-file, "
                         "а не --from-db (полный проход не нужен)")

    if args.shard:
        try:
            i_s, n_s = args.shard.split("/")
            i, n = int(i_s), int(n_s)
            assert 0 <= i < n
        except (ValueError, AssertionError):
            raise SystemExit(f"bad --shard: {args.shard!r}")
        clause = f"kp_id % {n} = {i}"
        args.where = (f"({args.where}) AND {clause}"
                      if args.where else clause)
        print(f"shard: {i}/{n} -> {clause}", flush=True)

    conn = sqlite3.connect(db_path, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 60000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = OFF")
    conn.execute("PRAGMA cache_size = -8000")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA wal_autocheckpoint = 20000")

    client = HtmlClient(max_rps=args.max_rps, burst=args.burst,
                        retries=args.retries,
                        max_requests=args.max_requests,
                        warmup=not args.no_warmup,
                        debug_html=args.debug_html)
    ids = collect_ids(conn, args)
    if args.resume:
        cursor = load_cursor(conn)
        if cursor is not None:
            before = len(ids)
            ids = [i for i in ids if i > cursor]
            print(f"resume: cursor={cursor}, skipped {before - len(ids)} ids",
                  flush=True)
        else:
            print("resume: no cursor in sync_state, starting from the top",
                  flush=True)
    print(f"db: {db_path}", flush=True)
    print(f"films: {len(ids)}"
          + ("  (dry run)" if not args.apply else ""), flush=True)
    print(f"skip: {', '.join(sorted(skip)) or '-'}", flush=True)
    print(f"mode: workers={args.workers}, parallel={args.parallel}, "
          f"max-rps={args.max_rps:.1f}, burst={args.burst}",
          flush=True)

    if args.apply and args.backup:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        target = (BACKUP_DIR /
                  f"kp_catalog_{datetime.now():%Y%m%d_%H%M%S}.sqlite3")
        dest = sqlite3.connect(target)
        try:
            conn.backup(dest)
        finally:
            dest.close()
        print(f"backup: {target}", flush=True)

    stats = {k: 0 for k in ("ok", "not_found", "errors", "captcha",
                            "blocked", "apollo_full", "apollo_mini",
                            "apollo_fail", "skipped_pages",
                            "credits", "seasons", "episodes", "similar",
                            "facts", "images", "raw", "series",
                            "rating_fields")}
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    log = LOG_PATH.open("a", encoding="utf-8") if args.apply else None

    pool = ThreadPoolExecutor(max_workers=max(1, args.workers),
                              thread_name_prefix="kp-html")
    BATCH = max(4, args.workers * 3)
    pending: dict = {}
    id_iter = iter(ids)
    done = 0
    total = len(ids)
    stop = False
    last_cursor = None
    started = time.monotonic()
    last_progress = started
    last_apply = started
    if args.apply and total:
        save_state(conn, total=total, processed=0, cursor=None,
                   status="running",
                   notes=f"where={args.where}; workers={args.workers}; "
                         f"parallel={args.parallel}; rps={args.max_rps}")

    def _fill_pending():
        while not stop and len(pending) < BATCH:
            try:
                nxt = next(id_iter)
            except StopIteration:
                return
            pending[pool.submit(fetch_film, client, args, skip, nxt)] = nxt

    try:
        _fill_pending()
        while pending and not stop:
            finished, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in finished:
                if stop:
                    break
                kp_id = pending.pop(future)
                done += 1
                if args.verbose or args.progress_every <= 0:
                    print(f"[{done}/{total}] {kp_id}", end=" ", flush=True)
                else:
                    now_m = time.monotonic()
                    if now_m - last_progress >= args.progress_every:
                        elapsed = max(0.001, now_m - started)
                        rate = done / elapsed
                        eta = (total - done) / rate if rate > 0 else None
                        print(f"[{done}/{total} {done * 100.0 / max(1, total):5.1f}%]"
                              f" {kp_id}"
                              f" {rate:5.2f} films/s"
                              f" eta {format_eta(eta)}"
                              f" ok={stats['ok']} 404={stats['not_found']}"
                              f" err={stats['errors']}"
                              f" series={stats['series']}",
                              flush=True)
                        last_progress = now_m
                    elif now_m - last_apply >= 30.0 and args.apply:
                        save_state(conn, total=total, processed=done,
                                   cursor=last_cursor, status="running",
                                   notes=f"where={args.where}")
                        last_apply = now_m
                try:
                    result = future.result()
                except CaptchaHit as e:
                    stats["captcha"] += 1
                    print(f"captcha/antibot: {e}", flush=True)
                    stop = True
                    for f in list(pending):
                        f.cancel()
                    pending.clear()
                    break
                except BudgetExceeded as e:
                    print(f"\nstopped: {e}", flush=True)
                    stop = True
                    for f in list(pending):
                        f.cancel()
                    pending.clear()
                    break
                except SystemExit:
                    raise
                except Exception as e:
                    stats["errors"] += 1
                    print(f"error: {e}", flush=True)
                    if args.apply:
                        try:
                            conn.execute(
                                "INSERT INTO import_errors (kp_id, source, "
                                "stage, error) VALUES (?, 'kinopoisk-html', "
                                "'api', ?)", (kp_id, str(e)[:800]))
                            conn.commit()
                        except sqlite3.Error:
                            pass
                    continue

                if result.get("not_found"):
                    stats["not_found"] += 1
                    last_cursor = (kp_id if last_cursor is None
                                   else max(last_cursor, kp_id))
                    print(f"not found: {kp_id}", flush=True)
                    if args.apply:
                        conn.execute(
                            "INSERT INTO import_errors (kp_id, source, stage, "
                            "http_status, error) VALUES (?, 'kinopoisk-html', "
                            "'api', 404, 'film not found')", (kp_id,))
                        conn.commit()
                    continue

                if result.get("is_series"):
                    stats["series"] += 1
                strat = result.get("apollo_strategy", "fail")
                if strat == "full_dict":
                    stats["apollo_full"] += 1
                elif strat == "mini":
                    stats["apollo_mini"] += 1
                else:
                    stats["apollo_fail"] += 1

                # Сколько страниц мы НЕ запросили благодаря skip
                flags = result.get("apollo_flags") or {}
                skipped = sum(1 for k in
                              ("facts_total", "bloopers_total",
                               "related_movies_total", "seasons_total",
                               "episodes_total")
                              if flags.get(k) == 0)
                if not flags.get("has_main_trailer"):
                    skipped += 1
                stats["skipped_pages"] += skipped

                if not args.apply:
                    # 16.3: в режиме оценок dry-run показывает только их,
                    # чтобы «would fill 24 fields» не пугал лишними полями.
                    if args.ratings_only:
                        changed = ratings_to_update(conn, kp_id,
                                                    result["values"])
                        stats["rating_fields"] += len(changed)
                        if args.verbose or args.progress_every <= 0:
                            print(f"would update ratings: "
                                  f"{', '.join(changed) or '—'}", flush=True)
                        stats["ok"] += 1
                        continue
                    filled_list = [k for k, v in result["values"].items()
                                   if not k.startswith("_")
                                   and v not in (None, "", [], {})
                                   and not is_placeholder(k, v)]
                    empty_list = [k for k in FILL_FIELDS
                                  if k not in filled_list]
                    if args.verbose or args.progress_every <= 0:
                        print(f"would fill {len(filled_list)} fields, "
                              f"{len(result['credits'])} credits, "
                              f"{len(result['seasons'])}s/"
                              f"{len(result['episodes'])}e, "
                              f"{len(result['similar']) if result['similar_fetched'] else 0} "
                              f"related, apollo={strat}, skipped={skipped}",
                              flush=True)
                    if args.verbose:
                        print(f"    filled: {', '.join(filled_list)}", flush=True)
                        print(f"    empty:  {', '.join(empty_list) or '-'}", flush=True)
                        for f in ("duration_minutes", "rating_kp",
                                  "rating_kp_count", "rating_imdb",
                                  "rating_imdb_count", "age_rating",
                                  "poster_url", "trailer_url"):
                            print(f"    {f} = {result['values'].get(f)!r}",
                                  flush=True)
                    # накапливаем в dry-run, чтобы summary был корректным
                    stats["credits"] += len(result["credits"])
                    stats["seasons"] += len(result["seasons"])
                    stats["episodes"] += len(result["episodes"])
                    if result["similar_fetched"]:
                        stats["similar"] += len(result["similar"])
                    if result["facts"] is not None:
                        stats["facts"] += len(result["facts"])
                    stats["images"] += len(result["images"])
                    stats["ok"] += 1
                    continue

                # 16.3: точечный режим — трогаем только оценки.
                if args.ratings_only:
                    try:
                        with conn:
                            changed = update_ratings(conn, kp_id,
                                                     result["values"])
                    except Exception as e:
                        stats["errors"] += 1
                        print(f"db error: {e}", flush=True)
                        continue
                    stats["ok"] += 1
                    stats["rating_fields"] += len(changed)
                    last_cursor = (kp_id if last_cursor is None
                                   else max(last_cursor, kp_id))
                    if args.verbose or args.progress_every <= 0:
                        print(f"ok: ratings {', '.join(changed) or '—'}",
                              flush=True)
                    if log:
                        log.write(json.dumps({
                            "at": utc_now(), "kp_id": kp_id,
                            "ratings_only": True, "fields": changed,
                        }, ensure_ascii=False) + "\n")
                        log.flush()
                    continue

                try:
                    with conn:
                        changed = apply_film(
                            conn, kp_id, result["values"], args.overwrite,
                            result["raw_path"], result["raw_sha256"])
                        c_added = apply_credits(conn, kp_id, result["credits"],
                                                args.overwrite)
                        s_added = e_added = 0
                        if result["seasons"] or result["episodes"]:
                            s_added = apply_seasons(conn, kp_id,
                                                    result["seasons"],
                                                    args.overwrite)
                            e_added = apply_episodes(conn, kp_id,
                                                     result["episodes"],
                                                     args.overwrite)
                        sim_added = (apply_similar(conn, kp_id,
                                                    result["similar"],
                                                    args.overwrite)
                                     if result["similar_fetched"] else 0)
                        # facts: вызываем даже если None (при overwrite очищает старые)
                        f_added = 0
                        if result["facts"] is not None:
                            f_added = apply_facts(conn, kp_id,
                                                   result["facts"],
                                                   args.overwrite)
                        elif args.overwrite:
                            apply_facts(conn, kp_id, [], True)
                        im_added = apply_images(conn, kp_id, result["images"],
                                                args.overwrite,
                                                keep_stills=result["keep_stills"])
                        conn.execute(
                            "UPDATE kp_films SET detail_status = ?, "
                            "updated_at = ?, data_version = data_version + 1 "
                            "WHERE kp_id = ?",
                            (args.detail_status, utc_now(), kp_id))
                except Exception as e:
                    stats["errors"] += 1
                    print(f"db error: {e}", flush=True)
                    continue

                stats["ok"] += 1
                stats["credits"] += c_added
                stats["seasons"] += s_added
                stats["episodes"] += e_added
                stats["similar"] += sim_added
                stats["facts"] += f_added
                stats["images"] += im_added
                if result["raw_path"]:
                    stats["raw"] += 1
                last_cursor = kp_id if last_cursor is None else max(last_cursor, kp_id)
                if args.verbose or args.progress_every <= 0:
                    print(f"ok: {len(changed)} fields, {c_added} credits, "
                          f"{s_added}s/{e_added}e, {sim_added} related, "
                          f"skipped={skipped}",
                          flush=True)
                if log:
                    log.write(json.dumps({
                        "at": utc_now(), "kp_id": kp_id,
                        "fields": changed, "credits": c_added,
                        "seasons": s_added, "episodes": e_added,
                        "similar": sim_added, "facts": f_added,
                        "images": im_added, "apollo_strategy": strat,
                        "skipped_pages": skipped,
                        "is_series": result.get("is_series", False),
                    }, ensure_ascii=False) + "\n")
                    log.flush()

            if not stop:
                _fill_pending()
    except KeyboardInterrupt:
        stop = True
        print("\ninterrupted by user: saving resume point...", flush=True)
        for f in list(pending):
            f.cancel()
        pending.clear()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
        if log:
            log.close()
        if args.apply:
            save_state(conn, total=total, processed=done,
                       cursor=last_cursor,
                       status="done" if done >= total else "paused",
                       notes="where=%s; %s" % (
                           args.where,
                           json.dumps(stats, ensure_ascii=False)))
        conn.close()

    print("\n== summary ==", flush=True)
    print(f"requests: {client.requests}", flush=True)
    print(f"captcha hits: {client.captcha_hits}", flush=True)
    print(f"antibot blocks: {client.blocked_hits}", flush=True)
    for k, v in stats.items():
        print(f"  {k:<14}: {v}", flush=True)
    if not args.apply:
        print("\ndry run: nothing was written (add --apply)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())