#!/usr/bin/env python3
"""Ядро парсера Кинопоиска (HTML/Apollo, без API).

Движок проекта **R-Parser-Kinopoisk-Dump**: разбирает страницы kinopoisk.ru и
возвращает данные словарями. Терминальный интерфейс и вывод JSONL — в
`kinopoisk_dump.py`.

Покрытие (можно включать/выключать): карточка фильма, актёры и съёмочная
группа, сезоны и серии, похожие и «связанные», факты и киноляпы, студии,
трейлер, постеры и кадры, рейтинги, внешние ID (JSON-LD/Apollo).

Запускать через `python kinopoisk_dump.py` (см. README).
"""
from __future__ import annotations

import argparse
import copy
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
from urllib.parse import quote, urljoin

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter

# ============================================================
#                         ПУТИ / URL-Ы
# ============================================================
ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "kp_catalog.sqlite3"      # только для режима SQLite (см. kinopoisk_dump)
RAW_DIR = ROOT / "raw" / "html"
LOG_PATH = ROOT / "logs" / "kinopoisk_dump.log"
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
AWARDS_PAGE = BASE + "/film/{id}/awards/"
REVIEWS_PAGE = BASE + "/film/{id}/reviews/"
KEYWORDS_PAGE = BASE + "/film/{id}/keywords/"
VIDEO_PAGE = BASE + "/film/{id}/video/"
VIDEO_TYPE_PAGE = BASE + "/film/{id}/video/type/{type}/"
GALLERY_PAGE = BASE + "/film/{id}/{kind}/"
GALLERY_TYPES = ("posters", "stills", "screenshots", "concept", "shooting",
                 "fanart", "wall", "promo", "covers")
NAME_PAGE = BASE + "/name/{id}/"
SEARCH_PAGE = BASE + "/s/type/film/list/1/find/{query}/order/{sort}/page/{page}/"
SEARCH_SORTS = ("relevant", "name", "rating", "year")
SEARCH_POSTER_BASE = "https://st.kp.yandex.net"
LIST_URL = BASE + "/lists/{path}/"
LIST_PAGE_SIZE = 50
DICT_PAGE = BASE + "/s/"
CATALOG_URL = BASE + "/index.php"
CATALOG_PAGE_SIZE = 11

# --- GraphQL: факты/киноляпы (тот же запрос, что отправляет сайт; allowlist) ---
TRIVIAS_URL = "https://graphql.kinopoisk.ru/graphql/?operationName=FilmTrivias"
TRIVIAS_QUERY = (
    "query FilmTrivias($filmId: Long!, $triviasType: TriviaType!, "
    "$triviasLimit: Int = 10, $triviasOffset: Int = 0) { "
    "film(id: $filmId) { id trivias(type: $triviasType, limit: $triviasLimit, "
    "offset: $triviasOffset) { items { id isSpoiler text type __typename } "
    "total limit offset __typename } __typename } }"
)
TV_TRIVIAS_URL = "https://graphql.kinopoisk.ru/graphql/?operationName=TvSeriesTrivias"
TV_TRIVIAS_QUERY = (
    "query TvSeriesTrivias($tvSeriesId: Long!, $triviasType: TriviaType!, "
    "$triviasLimit: Int = 10, $triviasOffset: Int = 0) { "
    "tvSeries(id: $tvSeriesId) { id trivias(type: $triviasType, limit: $triviasLimit, "
    "offset: $triviasOffset) { items { id isSpoiler text type __typename } "
    "total limit offset __typename } __typename } }"
)
TRIVIAS_MAX_LIMIT = 30  # сервер: max allowed value is 30
FILMOGRAPHY_URL = "https://graphql.kinopoisk.ru/graphql/?operationName=FilmographyItems"
FILMOGRAPHY_QUERY = "query FilmographyItems($personId: Long!, $roleSlugs: [String], $genre: Int = null, $year: YearsRangeInput = null, $orderBy: FilmographyItemOrderBy = YEAR_DESC, $itemsLimit: Int = 10, $itemsOffset: Int = 0, $participationsLimit: Int = 10, $withUserData: Boolean = false, $seasonSubscriptionsSupported: Boolean = false) {\n  person(id: $personId) {\n    id\n    filmographyRelations(roleSlugs: $roleSlugs, limit: $itemsLimit, offset: $itemsOffset, genre: $genre, year: $year, orderBy: $orderBy) {\n      items {\n        movie {\n          id\n          contentId\n          title {\n            russian\n            original\n            __typename\n          }\n          genres {\n            id\n            name\n            __typename\n          }\n          ...MoviePosterGallery\n          rating {\n            kinopoisk {\n              ...KpRatingValue\n              __typename\n            }\n            __typename\n          }\n          countries {\n            id\n            name\n            __typename\n          }\n          viewOption(context: {seasonSubscriptionsSupported: $seasonSubscriptionsSupported}) {\n            buttonText\n            originalButtonText\n            promotionIcons {\n              avatarsUrl\n              fallbackUrl\n              __typename\n            }\n            isAvailableOnline: isWatchable(filter: {anyDevice: false, anyRegion: false})\n            purchasabilityStatus\n            type\n            rightholderLogoUrlForPoster\n            __typename\n          }\n          ...MovieIsTicketsAvailable\n          ... on Film {\n            productionYear\n            isShortFilm\n            ratingLists {\n              top250 {\n                ...MovieRatingListsItem\n                __typename\n              }\n              __typename\n            }\n            __typename\n          }\n          ... on TvSeries {\n            releaseYears {\n              start\n              end\n              __typename\n            }\n            ratingLists {\n              top250 {\n                ...MovieRatingListsItem\n                __typename\n              }\n              __typename\n            }\n            __typename\n          }\n          ... on MiniSeries {\n            releaseYears {\n              start\n              end\n              __typename\n            }\n            __typename\n          }\n          ... on TvShow {\n            releaseYears {\n              start\n              end\n              __typename\n            }\n            __typename\n          }\n          ... on Video {\n            productionYear\n            isShortFilm\n            __typename\n          }\n          ...FilmographyItemUserData @include(if: $withUserData)\n          __typename\n        }\n        participations(limit: $participationsLimit) {\n          items {\n            notice\n            role {\n              title {\n                russian\n                english\n                __typename\n              }\n              slug\n              __typename\n            }\n            ... on CastMovieParticipation {\n              name\n              __typename\n            }\n            ... on StaffMovieParticipation {\n              relatedCast {\n                name\n                person {\n                  id\n                  name\n                  originalName\n                  url\n                  __typename\n                }\n                __typename\n              }\n              __typename\n            }\n            __typename\n          }\n          __typename\n        }\n        salaries {\n          items {\n            amount\n            currency {\n              symbol\n              __typename\n            }\n            note\n            __typename\n          }\n          __typename\n        }\n        __typename\n      }\n      limit\n      offset\n      total\n      __typename\n    }\n    __typename\n  }\n}\n\nfragment KpTicketOptionPurchasable on Movie {\n  ticketOption {\n    purchasable\n    __typename\n  }\n  __typename\n}\n\nfragment Folder on Folder {\n  id\n  name\n  public\n  __typename\n}\n\nfragment MovieUserFolders on Movie {\n  userData {\n    userFolders(offset: 0, limit: 20) {\n      items {\n        ...Folder\n        __typename\n      }\n      __typename\n    }\n    isFavorite\n    __typename\n  }\n  __typename\n}\n\nfragment MoviePosterGallery on Movie {\n  gallery {\n    posters {\n      vertical {\n        avatarsUrl\n        __typename\n      }\n      __typename\n    }\n    logos {\n      rightholderForPoster {\n        avatarsUrl\n        __typename\n      }\n      __typename\n    }\n    __typename\n  }\n  __typename\n}\n\nfragment KpRatingValue on RatingValue {\n  value\n  isActive\n  count\n  __typename\n}\n\nfragment MovieIsTicketsAvailable on Movie {\n  ...KpTicketOptionPurchasable\n  __typename\n}\n\nfragment MovieRatingListsItem on MovieInList {\n  movieListSlug\n  position\n  __typename\n}\n\nfragment FilmographyItemUserData on Movie {\n  userData {\n    watchStatuses {\n      notInterested {\n        value\n        __typename\n      }\n      watched {\n        value\n        __typename\n      }\n      __typename\n    }\n    voting {\n      value\n      votedAt\n      __typename\n    }\n    isPlannedToWatch\n    __typename\n  }\n  ...MovieUserFolders\n  __typename\n}"
FILMOGRAPHY_PAGE = 50
FILMOGRAPHY_MAX_PAGES = 50
WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
WIKIDATA_UA = ("R-Parser-Kinopoisk-Dump/0.1 "
               "(+https://github.com/RigbiRaket/R-Parser-Kinopoisk-Dump)")
EXTERNAL_CACHE_DEFAULT = "external_ids_cache.jsonl"
WATCHABILITY_URL = "https://graphql.kinopoisk.ru/graphql/?operationName=MovieWatchability"
WATCHABILITY_QUERY = "query MovieWatchability($id: Long!, $externalViewOptionsContext: ExternalViewOptionsContextInput, $isAuthorized: Boolean!) {\n  movie(id: $id) {\n    id\n    ...MovieIsTicketsAvailable\n    externalViewOptions(context: $externalViewOptionsContext) {\n      ...ExternalViewOptions\n      __typename\n    }\n    __typename\n  }\n}\n\nfragment KpTicketOptionPurchasable on Movie {\n  ticketOption {\n    purchasable\n    __typename\n  }\n  __typename\n}\n\nfragment ExternalViewOptionContentBrand on ContentBrand {\n  id\n  name\n  gallery {\n    logos {\n      colored {\n        avatarsUrl\n        __typename\n      }\n      square {\n        avatarsUrl\n        __typename\n      }\n      __typename\n    }\n    __typename\n  }\n  colors {\n    main\n    __typename\n  }\n  userData @include(if: $isAuthorized) {\n    isLiked\n    __typename\n  }\n  __typename\n}\n\nfragment ExternalViewOptionAction on ExternalPartnerOption {\n  action {\n    ... on BillingFeaturePurchaseAction {\n      purchaseOptionCustomProperties\n      __typename\n    }\n    ... on PartnerPromoCodePurchaseAction {\n      campaign {\n        id\n        offerText\n        activationUntil\n        legal {\n          text\n          items {\n            __typename\n            key\n            ... on TextTemplateLinkItem {\n              text\n              link\n              __typename\n            }\n          }\n          __typename\n        }\n        __typename\n      }\n      __typename\n    }\n    __typename\n  }\n  __typename\n}\n\nfragment MovieIsTicketsAvailable on Movie {\n  ...KpTicketOptionPurchasable\n  __typename\n}\n\nfragment ExternalViewOptions on ExternalViewOption {\n  ... on ExternalPartnerOption {\n    contentBrand {\n      ...ExternalViewOptionContentBrand\n      __typename\n    }\n    ...ExternalViewOptionAction\n    externalUrl\n    __typename\n  }\n  ... on ExternalBaseOption {\n    contentBrand {\n      ...ExternalViewOptionContentBrand\n      __typename\n    }\n    externalUrl\n    __typename\n  }\n  __typename\n}"
TRIVIAS_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:161.0) "
                   "Gecko/20100101 Firefox/161.0"),
    "Accept": "*/*",
    "Accept-Language": "ru,en;q=0.9",
    "Referer": "https://www.kinopoisk.ru/",
    "content-type": "application/json",
    "service-id": "25",
    "x-preferred-language": "ru",
    "Origin": "https://www.kinopoisk.ru",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-site",
}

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
    "content_type", "title_ru", "title_original", "title_localized",
    "title_alternative_json",
    "year", "production_year", "description", "short_description", "slogan",
    "rating_kp", "rating_kp_count", "rating_imdb", "rating_imdb_count",
    "rating_critics_ru", "rating_critics_ru_count",
    "rating_critics_world", "rating_critics_world_count",
    "reviews_count", "planned_to_watch_count",
    "top250_rank", "top10_rank",
    "duration_minutes", "age_rating", "mpaa_rating",
    "is_imax", "is_3d",
    "premiere_world", "premiere_ru", "premiere_digital", "status",
    "is_released", "poster_url", "backdrop_url", "trailer_url",
    "logo_url", "cover_square_url", "cover_horizontal_url",
    "content_id", "seasons_count", "episodes_count",
    "audience_count", "related_count", "keywords_count", "trailers_count",
    "soundtracks_count", "posts_count", "premieres_count", "images_total",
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
    "relations", "videos", "stills", "studios", "awards", "reviews",
    "keywords", "gallery", "persons", "watch",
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
        self.max_requests = max_requests
        self.timeout = timeout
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
            time.sleep(wait_s)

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

        for attempt in range(1, self.retries + 1):
            self._count()
            self._throttle()

            try:
                r = self._session().get(url, params=params,
                                        timeout=self.timeout,
                                        allow_redirects=True)
            except Exception as e:  # requests.RequestException, curl_cffi и др.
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
                with self._lock:
                    self.rate_limited += 1
                self._on_throttle()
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
                self._on_throttle()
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
            self._on_success()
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


def _paging_total_max(film: dict, prefix: str) -> int:
    """Максимальный total по всем ключам с данным префиксом (напр. awards)."""
    low = prefix.lower()
    best = 0
    for k, v in film.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        kl = k.lower()
        if kl == low or kl.startswith(low + "("):
            t = v.get("total")
            if isinstance(t, int):
                best = max(best, t)
            else:
                best = max(best, len(v.get("items") or []))
    return best


def _extract_skip_flags(film: dict) -> dict:
    """Метрики Apollo для skip-логики: чего нет — то не запрашиваем."""
    main_trailer = film.get("mainTrailer")
    has_main_trailer = isinstance(main_trailer, dict) and bool(main_trailer)

    reviews_total = 0
    rating = film.get("rating")
    if isinstance(rating, dict):
        rc = rating.get("reviewCount")
        if isinstance(rc, dict) and isinstance(rc.get("count"), int):
            reviews_total = rc["count"]

    has_box = False
    bo = film.get("boxOffice")
    if isinstance(bo, dict):
        for key in ("budget", "usaBox", "worldBox", "marketing", "rusBox"):
            v = bo.get(key)
            if isinstance(v, dict) and v.get("amount") is not None:
                has_box = True
                break

    return {
        "facts_total": _paging_total_by_substr(film, '"type":"FACT"'),
        "bloopers_total": _paging_total_by_substr(film, '"type":"BLOOPER"'),
        "related_movies_total": _paging_total(film, "relatedMovies"),
        "seasons_total": _paging_total(film, "seasons"),
        "episodes_total": _paging_total(film, "episodes"),
        "has_main_trailer": has_main_trailer,
        "awards_total": _paging_total_max(film, "awards"),
        "watchability_total": _paging_total(film, "watchability"),
        "keywords_total": _paging_total(film, "keywords"),
        "trailers_total": _paging_total(film, "trailers"),
        "images_total": _paging_total_max(film, "images"),
        "reviews_total": reviews_total,
        "has_box": has_box,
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
        loc = title.get("localized")
        if isinstance(loc, str) and loc.strip():
            _set_if_empty(out, "title_localized", clean(loc))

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
        # Критики: российские и мировые, плюс сводка по рецензиям.
        for src, val_key, cnt_key in (
                ("russianCritics", "rating_critics_ru", "rating_critics_ru_count"),
                ("worldwideCritics", "rating_critics_world",
                 "rating_critics_world_count")):
            obj = rating.get(src)
            if isinstance(obj, dict):
                cv = as_float(obj.get("value"))
                cc = as_int(obj.get("count"))
                if cv is not None:
                    out[val_key] = cv
                if cc is not None:
                    out[cnt_key] = cc
        reviews_obj = rating.get("reviewCount")
        if isinstance(reviews_obj, dict):
            rc = as_int(reviews_obj.get("count"))
            if rc is not None:
                out["reviews_count"] = rc
        planned = rating.get("plannedToWatch")
        if isinstance(planned, dict):
            pc = as_int(planned.get("count"))
            if pc is not None:
                out["planned_to_watch_count"] = pc

    # Списки/топы: место в Топ-250 (если есть).
    rl = data.get("ratingLists")
    if isinstance(rl, dict):
        for slug in ("top250", "top10"):
            node = rl.get(slug)
            if isinstance(node, dict):
                pos = as_int(node.get("position"))
                if pos is not None:
                    out[f"{slug}_rank"] = pos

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
        if mpaa:
            _set_if_empty(out, "mpaa_rating", str(mpaa).upper())
        if mpaa and not out.get("age_rating"):
            _set_if_empty(out, "age_rating",
                          _age_rating_from_any(str(mpaa)))
    age = data.get("ratingAgeLimits")
    if isinstance(age, str) and age.strip() and not out.get("age_rating"):
        _set_if_empty(out, "age_rating", _age_rating_from_any(age))

    # Технические параметры проката и служебные идентификаторы.
    ro = data.get("releaseOptions")
    if isinstance(ro, dict):
        for src, key in (("isImax", "is_imax"), ("is3d", "is_3d")):
            if isinstance(ro.get(src), bool):
                out[key] = 1 if ro[src] else 0
    cid = data.get("contentId")
    if isinstance(cid, str) and cid.strip():
        _set_if_empty(out, "content_id", cid.strip())
    py = data.get("productionYear")
    if isinstance(py, int) and py > 0:
        out["production_year"] = py

    # Логотип и обложки из gallery (есть у части тайтлов).
    gal = data.get("gallery")
    if isinstance(gal, dict):
        logos = gal.get("logos")
        if isinstance(logos, dict):
            for lk in ("horizontal", "vertical", "square"):
                url = _image_url(logos.get(lk))
                if url:
                    out["logo_url"] = url
                    break
        covers = gal.get("covers")
        if isinstance(covers, dict):
            sq = _image_url(covers.get("square"))
            if sq:
                out["cover_square_url"] = sq
            hz = _image_url(covers.get("horizontal"))
            if hz:
                out["cover_horizontal_url"] = hz

    # Счётчики связанных сущностей (из Apollo, без доп. запросов).
    for prefix, key in (
            ("audience", "audience_count"),
            ("relatedMovies", "related_count"),
            ("keywords", "keywords_count"),
            ("trailers", "trailers_count"),
            ("soundtrack", "soundtracks_count"),
            ("post", "posts_count"),
            ("premieres", "premieres_count")):
        total = _paging_total(data, prefix)
        if total:
            out[key] = total
    img_total = 0
    for k, v in data.items():
        if isinstance(k, str) and k.startswith("images") \
                and isinstance(v, dict):
            t = as_int(v.get("total"))
            if t and t > img_total:
                img_total = t
    if img_total:
        out["images_total"] = img_total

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
            pid = person.get("id")
            pid = pid if isinstance(pid, int) else None
            fp = (role, name, char or "")
            if fp in seen:
                continue
            seen.add(fp)
            order[role] = order.get(role, 0) + 1
            rows.append({"role_type": role, "name": name,
                         "character_name": char,
                         "person_id": pid,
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


def _extract_releases_from_apollo(film: dict) -> list[dict]:
    """Релизы носителей (DVD/Blu-ray/цифра) из Apollo `releases`."""
    rows: list[dict] = []
    for it in (film.get("releases") or []):
        if not isinstance(it, dict):
            continue
        date = str(it.get("date") or "")[:10] or None
        rtype = it.get("type")
        ids: list[int] = []
        for rel in (it.get("releasers") or []):
            ref = rel.get("__ref") if isinstance(rel, dict) else None
            if isinstance(ref, str):
                m = re.search(r":(\d+)$", ref)
                if m:
                    ids.append(int(m.group(1)))
        rows.append({"type": rtype, "date": date,
                     "releaser_ids": ids or None,
                     "order_no": len(rows) + 1})
    return rows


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


def _extract_audience_from_apollo(apollo: dict, film: dict) -> list[dict]:
    """Аудитория по странам (просмотры/покупки) из Apollo: `count` + страна."""
    rows: list[dict] = []
    for key, val in film.items():
        if not isinstance(key, str) or not key.startswith("audience(") \
                and key != "audience":
            continue
        if not isinstance(val, dict):
            continue
        for it in (val.get("items") or []):
            if not isinstance(it, dict):
                continue
            count = as_int(it.get("count"))
            if count is None:
                continue
            country_obj = _resolve_obj(apollo, it.get("country")) or {}
            country = clean(country_obj.get("name")) if isinstance(
                country_obj, dict) else None
            rows.append({"country": country, "count": count,
                         "order_no": len(rows) + 1})
        if rows:
            break
    return rows


def parse_apollo_full(html: str, kp_id: int) -> dict:
    result = {"values": {}, "credits": [], "similar": [],
              "seasons": [], "episodes": [], "ok": False,
              "strategy": "fail",
              "flags": {"facts_total": 0, "bloopers_total": 0,
                        "related_movies_total": 0, "seasons_total": 0,
                        "episodes_total": 0, "has_main_trailer": False,
                        "awards_total": 0, "watchability_total": 0,
                        "keywords_total": 0, "trailers_total": 0,
                        "images_total": 0, "reviews_total": 0,
                        "has_box": False}}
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
    result["audience"] = _extract_audience_from_apollo(apollo, film)
    result["releases"] = _extract_releases_from_apollo(film)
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
    # Старая страница /film/{id}/studio/: ссылки вида
    # /lists/m_act[studio]/32/ (плюс запасной вариант /studio/32/).
    href_re = re.compile(r"/(?:studio|lists/m_act\[studio\])/\d+")
    for a in soup.find_all("a", href=href_re):
        name = clean(a.get_text(" ", strip=True))
        if name and name not in names:
            names.append(name)
    return names


def parse_awards_page(html: str) -> list[dict]:
    """Награды/номинации с серверной страницы /film/{id}/awards/."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    award = year = None
    win = None
    for tr in soup.find_all("tr"):
        td = tr.find("td")
        if not td:
            continue
        link = td.find("a", href=re.compile(r"^/awards/"))
        if link:
            txt = clean(link.get_text(" ", strip=True)) or ""
            m = re.match(r"(.+?),\s*(\d{4})\s*год", txt)
            if m:
                award, year = m.group(1).strip(), int(m.group(2))
                win = None
                continue
        txt = clean(td.get_text(" ", strip=True)) or ""
        if txt.startswith("Победитель"):
            win = True
            continue
        if txt.startswith("Номинации"):
            win = False
            continue
        ul = td.find("ul", class_="trivia")
        if ul and award is not None and win is not None:
            for li in ul.find_all("li", class_="trivia"):
                nom = clean(li.get_text(" ", strip=True)) or ""
                if nom:
                    rows.append({"award": award, "year": year,
                                 "nomination": nom, "win": win})
    return rows


def parse_reviews_page(html: str, limit: int = 20) -> list[dict]:
    """Рецензии с серверной страницы /film/{id}/reviews/ (автор, текст, дата)."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    for item in soup.find_all("div", class_="reviewItem"):
        if len(rows) >= limit:
            break
        author = item.find(attrs={"itemprop": "name"})
        title = item.find("p", class_="sub_title")
        body = item.find(attrs={"itemprop": "reviewBody"})
        date = item.find("span", class_="date")
        resp = item.find("div", class_="response")
        classes = resp.get("class") if resp else []
        kind = ("positive" if "good" in classes
                else "negative" if "bad" in classes
                else "neutral" if "neutral" in classes else None)
        text = clean(body.get_text(" ", strip=True)) if body else None
        if not text:
            continue
        rows.append({
            "author": clean(author.get_text(" ", strip=True)) if author else None,
            "title": clean(title.get_text(" ", strip=True)) if title else None,
            "text": text,
            "date": clean(date.get_text(" ", strip=True)) if date else None,
            "type": kind,
        })
    return rows


def parse_keywords_page(html: str) -> list[dict]:
    """Ключевые слова с серверной страницы /film/{id}/keywords/."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[str] = set()
    for ul in soup.find_all("ul", class_="keywordsList"):
        for li in ul.find_all("li"):
            a = li.find("a")
            if not a:
                continue
            name = clean(a.get("data-real-keyword")
                         or a.get_text(" ", strip=True)) or ""
            if not name or name in seen:
                continue
            seen.add(name)
            m = re.search(r"/lists/m_act\[keyword\]/(\d+)/",
                          a.get("href") or "")
            rows.append({"keyword": name,
                         "keyword_id": int(m.group(1)) if m else None,
                         "order_no": len(rows) + 1})
    return rows


def _abs_url(url: str | None) -> str | None:
    """Нормализует URL Кинопоиска (`//cdn...` → `https://cdn...`)."""
    if not isinstance(url, str) or not url.strip():
        return None
    u = url.strip()
    if u.startswith("//"):
        return "https:" + u
    return u


def _image_url(node) -> str | None:
    """URL из Apollo-узла Image (`avatarsUrl`/`fallbackUrl`)."""
    if not isinstance(node, dict):
        return None
    return _abs_url(node.get("avatarsUrl") or node.get("fallbackUrl"))


def parse_video_page(html: str, kp_id: int) -> list[dict]:
    """Список видео с серверной страницы /film/{id}/video/."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[int] = set()
    pattern = re.compile(rf"^/film/{kp_id}/video/(\d+)/$")
    for a in soup.find_all("a", href=True):
        m = pattern.match(a["href"])
        if not m:
            continue
        vid = int(m.group(1))
        if vid in seen:
            continue
        title = clean(a.get_text(" ", strip=True))
        if not title:
            continue
        seen.add(vid)
        rows.append({
            "video_id": vid,
            "title": title,
            "type": None,
            "url": f"https://www.kinopoisk.ru/film/{kp_id}/video/{vid}/",
            "embed_url": ("https://widgets.kinopoisk.ru/discovery/trailer/"
                          f"{vid}?onlyPlayer=1&autoplay=1&cover=1"),
            "order_no": len(rows) + 1,
        })
    return rows


def parse_video_ids(html: str, kp_id: int) -> set[int]:
    return {v["video_id"] for v in parse_video_page(html, kp_id)}


def classify_video_type(title: str) -> str:
    """Тип видео по названию (без доп. запросов к страницам type/)."""
    t = (title or "").lower()
    if "трейлер" in t or "trailer" in t:
        return "trailer"
    if re.search(r"тв-|\bтв\b|\btv\b|\btv-", t):
        return "tv"
    return "other"


def parse_gallery_page(html: str, kind: str) -> list[dict]:
    """Картинки одного типа с /film/{id}/{kind}/ (оригинал + размеры)."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[int] = set()
    link_re = re.compile(r"^/picture/(\d+)/$")
    for a in soup.find_all("a", href=True):
        m = link_re.match(a["href"])
        if not m:
            continue
        pid = int(m.group(1))
        if pid in seen:
            continue
        # ищем ближайший контейнер ровно с одной картинкой и ссылкой «Оригинал»
        cont = a.parent
        orig = None
        while cont is not None:
            pics = cont.find_all("a", href=link_re)
            dl = cont.find("a", href=lambda h: isinstance(h, str)
                           and h.endswith("/orig"))
            if len(pics) == 1 and dl is not None:
                orig = dl.get("href")
                break
            cont = cont.parent
        if not orig:
            img = a.find("img")
            orig = (img.get("src") if img else None)
        orig = _abs_url(orig)
        if not orig:
            continue
        width = height = None
        if cont is not None:
            txt = cont.get_text(" ", strip=True)
            mm = re.search(r"(\d{2,5})\s*[×x]\s*(\d{2,5})", txt)
            if mm:
                width, height = int(mm.group(1)), int(mm.group(2))
        seen.add(pid)
        rows.append({
            "image_type": kind,
            "picture_id": pid,
            "url": orig,
            "width": width,
            "height": height,
            "order_no": len(rows) + 1,
        })
    return rows


def parse_search_page(html: str) -> list[dict]:
    """Краткие карточки из выдачи `/s/type/film/list/...` (SERP)."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[int] = set()
    for el in soup.select("div.element"):
        a = el.select_one("p.name a")
        if a is None:
            continue
        m = re.match(r"^/(film|series)/(\d+)/", a.get("href", ""))
        if not m:
            continue
        kp_id = int(m.group(2))
        if kp_id in seen:
            continue
        seen.add(kp_id)

        title = clean(a.get_text(" ", strip=True)) or ""
        kind = a.get("data-type")
        if kind not in ("film", "series"):
            kind = "series" if ("(сериал)" in title or m.group(1) == "series") else "film"
        title_clean = re.sub(r"\s*\((?:мини-)?сериал\)\s*$", "", title) or title

        year_start = year_end = None
        year_el = el.select_one(".year")
        if year_el:
            ym = re.search(r"(\d{4})\s*(?:[–—-]\s*(\d{4}))?",
                           year_el.get_text(" ", strip=True))
            if ym:
                year_start = int(ym.group(1))
                year_end = int(ym.group(2)) if ym.group(2) else None

        rating = rating_count = None
        r_el = el.select_one("div.rating")
        if r_el:
            val = clean(r_el.get_text(" ", strip=True))
            if val and val not in DASH_VALUES:
                try:
                    rating = float(val.replace(",", "."))
                except ValueError:
                    rating = None
            rt = r_el.get("title") or ""
            cm = re.search(r"([\d\s\u00a0]+)\)", rt)
            if cm:
                rating_count = as_int(re.sub(r"\D", "", cm.group(1)))

        grays = el.select("span.gray")
        gray_texts = [clean(g.get_text(" ", strip=True)) or "" for g in grays]
        title_original = duration = None
        if gray_texts and gray_texts[0]:
            g0 = gray_texts[0]
            dm = re.search(r"(\d+)\s*мин", g0)
            if dm:
                duration = int(dm.group(1))
            orig = re.sub(r",?\s*\d+\s*мин.*$", "", g0).strip(" ,")
            if orig and orig != title_clean:
                title_original = orig

        countries: list[str] = []
        genres: list[str] = []
        if len(gray_texts) > 1 and gray_texts[1]:
            g1 = gray_texts[1]
            gm = re.search(r"\(([^)]+)\)\s*$", g1)
            if gm:
                genres = [re.sub(r"\.{2,}$", "", x).strip()
                          for x in gm.group(1).split(",")]
                genres = [x for x in genres if x]
            before = g1.split("реж.")[0] if "реж." in g1 else g1
            before = re.sub(r"\([^)]*\)\s*$", "", before)
            before = before.replace("...", " ").strip(" ,")
            if before:
                countries = [x.strip() for x in before.split(",") if x.strip()]

        directors = [clean(x.get_text(" ", strip=True))
                     for x in el.select("i.director a")]
        directors = [d for d in directors if d]
        actors: list[str] = []
        if len(grays) > 2:
            actors = [clean(x.get_text(" ", strip=True))
                      for x in grays[-1].select("a")]
            actors = [a for a in actors if a and a != "..."][:10]

        poster = None
        img = el.select_one("p.pic img")
        if img is not None:
            t = img.get("title") or ""
            if isinstance(t, str) and t.startswith("/") and "no-poster" not in t:
                poster = SEARCH_POSTER_BASE + t

        rows.append({
            "kp_id": kp_id,
            "content_type": kind,
            "title_ru": title_clean,
            "title_original": title_original,
            "year": year_start,
            "year_end": year_end,
            "rating_kp": rating,
            "rating_kp_count": rating_count,
            "duration_minutes": duration,
            "countries": countries or None,
            "genres": genres or None,
            "directors": directors or None,
            "actors": actors or None,
            "poster_url": poster,
            "url": f"{BASE}/{m.group(1)}/{kp_id}/",
            "order_no": len(rows) + 1,
        })
    return rows


def search_titles(query: str, *, sort: str = "relevant", limit: int = 0,
                  client=None, per_request: int = 100) -> list[dict]:
    """Поиск тайтлов по строке на сайте (SERP) с пагинацией."""
    if client is None:
        client = HtmlClient(max_rps=3, burst=3)
    rows: list[dict] = []
    seen: set[int] = set()
    page = 1
    while True:
        url = SEARCH_PAGE.format(query=quote(query, safe=""), sort=sort,
                                 page=page)
        html = client.get(url)
        if not html:
            break
        batch = parse_search_page(html)
        new = [r for r in batch if r["kp_id"] not in seen]
        for r in new:
            seen.add(r["kp_id"])
        rows.extend(new)
        if limit and len(rows) >= limit:
            break
        if not batch or len(batch) < per_request:
            break
        page += 1
        if page > 50:
            break
    for i, r in enumerate(rows, 1):
        r["order_no"] = i
    return rows[:limit] if limit else rows


def parse_list_page(html: str) -> list[dict]:
    """Краткие карточки со страницы подборки `/lists/...`."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[int] = set()
    for el in soup.select('[data-test-id="movie-list-item"]'):
        href = kind = None
        mid = None
        for a in el.select("a[href]"):
            m = re.match(r"^/(film|series)/(\d+)/", a["href"])
            if m:
                href, kind, mid = a["href"], m.group(1), int(m.group(2))
                break
        if not href or mid is None or mid in seen:
            continue
        seen.add(mid)

        title_el = el.select_one('span[class*="mainTitle"]')
        sec_title = el.select_one('span[class*="secondaryTitle"]')
        sec_text = el.select_one('span[class*="secondaryText"]')
        rank_el = el.select_one('[class*="position"]')
        info = [x.get_text(" ", strip=True)
                for x in el.select('[class*="truncatedText"]')]

        sec_txt = sec_text.get_text(" ", strip=True) if sec_text else ""
        ym = re.search(r"(\d{4})", sec_txt)
        year = int(ym.group(1)) if ym else None
        duration = None
        dm = re.search(r"(\d+)\s*ч\s*(\d+)\s*мин", sec_txt)
        if dm:
            duration = int(dm.group(1)) * 60 + int(dm.group(2))
        else:
            dm = re.search(r"(\d+)\s*мин", sec_txt)
            if dm:
                duration = int(dm.group(1))

        countries: list[str] = []
        genres: list[str] = []
        director = None
        actors: list[str] = []
        if info:
            main = info[0]
            if "Режиссёр:" in main:
                left, director = main.split("Режиссёр:", 1)
                director = director.strip(" .")
            else:
                left = main
            parts = [p.strip() for p in left.split("•") if p.strip()]
            if parts:
                countries = [parts[0]]
            if len(parts) > 1:
                genres = [g.strip() for g in parts[1].split(",") if g.strip()]
        if len(info) > 1 and info[1].startswith("В ролях:"):
            actors = [a.strip() for a in info[1][len("В ролях:"):].split(",")
                      if a.strip()]

        poster = None
        img = el.select_one("img")
        if img is not None:
            poster = _abs_url(img.get("src"))

        rating = None
        rv = el.select_one('[class*="kinopoiskValue"]')
        if rv is not None:
            rm = re.search(r"\d+[.,]\d+", rv.get_text(" ", strip=True))
            if rm:
                rating = float(rm.group(0).replace(",", "."))

        rank_txt = rank_el.get_text(strip=True) if rank_el else ""
        rows.append({
            "kp_id": mid,
            "content_type": "series" if kind == "series" else "film",
            "rank": int(rank_txt) if rank_txt.isdigit() else None,
            "title_ru": title_el.get_text(" ", strip=True) if title_el else None,
            "title_original": (sec_title.get_text(" ", strip=True)
                               if sec_title else None),
            "year": year,
            "duration_minutes": duration,
            "rating_kp": rating,
            "countries": countries or None,
            "genres": genres or None,
            "directors": [director] if director else None,
            "actors": actors or None,
            "poster_url": poster,
            "url": f"{BASE}/{kind}/{mid}/",
            "order_no": len(rows) + 1,
        })
    return rows


def fetch_list(name: str, *, limit: int = 0, client=None,
               per_page: int = LIST_PAGE_SIZE) -> list[dict]:
    """Подборка Кинопоиска (`top250`, `popular`, `series/top250`, …)."""
    if client is None:
        client = HtmlClient(max_rps=3, burst=3)
    path = name if "/" in name else f"movies/{name}"
    rows: list[dict] = []
    seen: set[int] = set()
    page = 1
    while True:
        url = LIST_URL.format(path=path) + (f"?page={page}" if page > 1 else "")
        html = client.get(url)
        if not html:
            break
        batch = parse_list_page(html)
        new = [r for r in batch if r["kp_id"] not in seen]
        for r in new:
            seen.add(r["kp_id"])
        rows.extend(new)
        if limit and len(rows) >= limit:
            break
        if not batch or len(batch) < per_page:
            break
        page += 1
        if page > 50:
            break
    for i, r in enumerate(rows, 1):
        r["order_no"] = i
    return rows[:limit] if limit else rows


def parse_dictionaries(html: str) -> list[dict]:
    """Справочники (жанры, страны, годы, MPAA, типы) с формы `/s/`."""
    soup = BeautifulSoup(html, "lxml")
    mapping = {
        "m_act[genre][]": "genre",
        "m_act[country]": "country",
        "m_act[mpaa]": "mpaa",
        "m_act[from_year]": "year",
    }
    rows: list[dict] = []
    seen: set[tuple] = set()
    for sel in soup.find_all("select"):
        name = sel.get("name") or sel.get("id")
        dtype = mapping.get(name)
        if dtype is None and name == "m_act[content_find]":
            dtype = "content_type"
        if not dtype:
            continue
        for opt in sel.find_all("option"):
            val = opt.get("value")
            if not val:
                continue
            label = clean(opt.get_text(" ", strip=True)) or val
            key = (dtype, str(val))
            if key in seen:
                continue
            seen.add(key)
            rows.append({"dict_type": dtype, "id": str(val), "name": label,
                         "order_no": len(rows) + 1})
    return rows


def dictionary_maps(client=None) -> dict[str, dict[str, str]]:
    """Карты «название → id» из справочников `/s/`."""
    if client is None:
        client = HtmlClient(max_rps=3, burst=3)
    html = client.get(DICT_PAGE)
    maps: dict[str, dict[str, str]] = {}
    for r in (parse_dictionaries(html) if html else []):
        maps.setdefault(r["dict_type"], {})[r["name"].lower()] = r["id"]
    return maps


def _dict_id(maps, dtype: str, value) -> str:
    v = str(value).strip()
    if v.isdigit():
        return v
    return ((maps or {}).get(dtype) or {}).get(v.lower(), v)


def build_catalog_params(*, genres=None, country=None, year_from=None,
                         year_to=None, mpaa=None, content_type=None,
                         company=None, page: int = 1, maps=None) -> dict:
    p = {
        "level": "7", "from": "forma", "result": "adv",
        "m_act[from]": "forma", "m_act[what]": "content",
        "m_act[genre_and]": "on",
    }
    if genres:
        ids = [_dict_id(maps, "genre", g) for g in genres if str(g).strip()]
        if ids:
            p["m_act[genre][]"] = ids
    if country:
        p["m_act[country]"] = _dict_id(maps, "country", country)
    if year_from:
        p["m_act[from_year]"] = str(year_from)
    if year_to:
        p["m_act[to_year]"] = str(year_to)
    if mpaa:
        p["m_act[mpaa]"] = str(mpaa)
    if content_type:
        p["m_act[content_find]"] = content_type
    if company:
        p["m_act[company]"] = str(company)
    if page > 1:
        p["page"] = str(page)
    return p


def fetch_catalog(*, limit: int = 100, client=None, maps=None,
                  per_page: int = CATALOG_PAGE_SIZE, **filters) -> list[dict]:
    """Каталог с фильтрами через `/index.php?result=adv` (SERP)."""
    if client is None:
        client = HtmlClient(max_rps=3, burst=3)
    rows: list[dict] = []
    seen: set[int] = set()
    page = 1
    while True:
        params = build_catalog_params(page=page, maps=maps, **filters)
        html = client.get(CATALOG_URL, params=params)
        if not html:
            break
        batch = parse_search_page(html)
        new = [r for r in batch if r["kp_id"] not in seen]
        for r in new:
            seen.add(r["kp_id"])
        rows.extend(new)
        if limit and len(rows) >= limit:
            break
        if not new:
            break
        page += 1
        if page > 1000:
            break
    for i, r in enumerate(rows, 1):
        r["order_no"] = i
    return rows[:limit] if limit else rows


def random_ids_from_db(db_path: str, n: int) -> list[int]:
    uri = f"file:{Path(db_path).as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        return [int(r[0]) for r in
                con.execute("SELECT kp_id FROM kp_films ORDER BY RANDOM() LIMIT ?",
                            (max(1, n),))]
    finally:
        con.close()


def _load_external_cache(path) -> dict:
    cache: dict = {}
    if not path:
        return cache
    p = Path(path)
    if not p.exists():
        return cache
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        kp = obj.get("kp_id")
        if kp is not None:
            cache[str(kp)] = obj
    return cache


def _save_external_cache(path, cache: dict) -> None:
    if not path:
        return
    def _key(x):
        return int(x) if str(x).isdigit() else 0
    with Path(path).open("w", encoding="utf-8", newline="\n") as f:
        for kp in sorted(cache, key=_key):
            f.write(json.dumps(cache[kp], ensure_ascii=False) + "\n")


def _parse_wikidata(data) -> dict:
    out: dict = {}
    bindings = (((data or {}).get("results") or {}).get("bindings") or [])
    for b in bindings:
        kp = str((b.get("kp") or {}).get("value") or "").strip()
        if not kp:
            continue
        row = out.setdefault(kp, {
            "kp_id": int(kp) if kp.isdigit() else kp,
            "wikidata_id": None, "imdb_id": None,
            "tmdb_movie_id": None, "tmdb_tv_id": None,
        })
        if b.get("imdb"):
            row["imdb_id"] = b["imdb"]["value"]
        if b.get("tmdb"):
            row["tmdb_movie_id"] = as_int(b["tmdb"]["value"])
        if b.get("tmdbTv"):
            row["tmdb_tv_id"] = as_int(b["tmdbTv"]["value"])
        if b.get("wd"):
            row["wikidata_id"] = b["wd"]["value"]
    return out


def fetch_external_ids(ids, *, batch: int = 50,
                       cache_path: str = EXTERNAL_CACHE_DEFAULT,
                       timeout: float = 60.0, verbose: bool = False) -> dict:
    """IMDb/TMDB ID через Wikidata (P2603 → P345/P4947/P4983)."""
    cache = _load_external_cache(cache_path)
    pending: list[str] = []
    seen: set[str] = set()
    for kp in ids:
        s = str(int(kp))
        if s in seen:
            continue
        seen.add(s)
        if s not in cache:
            pending.append(s)

    sess = requests.Session()
    sess.headers.update({"User-Agent": WIKIDATA_UA,
                         "Accept": "application/sparql-results+json"})
    step = max(1, int(batch))
    for i in range(0, len(pending), step):
        chunk = pending[i:i + step]
        values = " ".join(f'"{x}"' for x in chunk)
        query = ("SELECT ?kp ?imdb ?tmdb ?tmdbTv ?wd WHERE { "
                 "VALUES ?kp { " + values + " } "
                 "?film wdt:P2603 ?kp . "
                 "OPTIONAL { ?film wdt:P345 ?imdb } "
                 "OPTIONAL { ?film wdt:P4947 ?tmdb } "
                 "OPTIONAL { ?film wdt:P4983 ?tmdbTv } "
                 'BIND(REPLACE(STR(?film), ".*/", "") AS ?wd) }')
        found: dict = {}
        try:
            r = sess.get(WIKIDATA_SPARQL,
                         params={"query": query, "format": "json"},
                         timeout=timeout)
            if r.status_code == 200:
                found = _parse_wikidata(r.json())
            elif verbose:
                print(f"    wikidata HTTP {r.status_code}")
        except Exception as exc:  # noqa: BLE001
            if verbose:
                print(f"    wikidata error: {type(exc).__name__}")
        for kp in chunk:
            cache[kp] = found.get(kp) or {
                "kp_id": int(kp), "wikidata_id": None, "imdb_id": None,
                "tmdb_movie_id": None, "tmdb_tv_id": None,
            }
        _save_external_cache(cache_path, cache)
        if verbose:
            print(f"    wikidata: {min(i + step, len(pending))}/{len(pending)}")
        time.sleep(0.5)

    result: dict = {}
    for kp in ids:
        s = str(int(kp))
        if s in cache:
            result[int(kp)] = cache[s]
    return result


def merge_external_ids(src_path, out_path, mapping: dict) -> int:
    """Дописать `external_ids` в JSONL-дамп."""
    src = Path(src_path)
    dst = Path(out_path)
    tmp = dst.with_name(dst.name + ".tmp")
    updated = 0
    with src.open("r", encoding="utf-8") as f, \
            tmp.open("w", encoding="utf-8", newline="\n") as g:
        for line in f:
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except Exception:  # noqa: BLE001
                g.write(line)
                continue
            kp = obj.get("kp_id")
            ext = None
            if kp is not None:
                try:
                    ext = mapping.get(int(kp))
                except (TypeError, ValueError):
                    ext = None
            if ext:
                obj["external_ids"] = {k: v for k, v in ext.items()
                                       if k != "kp_id"}
                updated += 1
            g.write(json.dumps(obj, ensure_ascii=False) + "\n")
    tmp.replace(dst)
    return updated


def write_brief(rows: list[dict], out: Path, *, ids_only: bool = False) -> None:
    if ids_only:
        out.write_text("".join(f"{r['kp_id']}\n" for r in rows), encoding="utf-8")
        return
    with out.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _person_date(node) -> str | None:
    if isinstance(node, dict):
        return str(node.get("date") or "")[:10] or None
    if isinstance(node, str) and node.strip():
        return node.strip()[:10]
    return None


def parse_person_page(html: str, person_id: int) -> dict | None:
    """Профиль персоны + фильмография + награды из Apollo `/name/{id}/`."""
    apollo = _extract_full_apollo(html) or _collect_mini_apollo(html)
    if not apollo:
        return None
    person = None
    for v in apollo.values():
        if isinstance(v, dict) and v.get("__typename") == "Person" \
                and v.get("id") == person_id:
            person = v
            break
    if not person:
        return None

    out: dict = {
        "person_id": person_id,
        "name": clean(person.get("name")),
        "name_original": clean(person.get("originalName")),
        "gender": person.get("gender"),
        "height_cm": as_int(person.get("height")),
        "age": as_int(person.get("age")),
        "birth_date": _person_date(person.get("dateOfBirth")),
        "death_date": _person_date(person.get("dateOfDeath")),
        "birth_place": clean(person.get("birthPlace")),
        "death_place": clean(person.get("deathPlace")),
        "poster_url": _image_url(person.get("poster")),
    }
    zodiac = person.get("zodiacSign")
    if isinstance(zodiac, dict):
        out["zodiac"] = clean(((zodiac.get("title") or {}).get("russian")))

    genres: list[str] = []
    for g in (person.get("mainGenres") or []):
        obj = _resolve_obj(apollo, g)
        if isinstance(obj, dict) and obj.get("name"):
            name = clean(obj["name"])
            if name:
                genres.append(name)
    out["main_genres"] = genres or None

    professions: list[str] = []
    role_counts: dict[str, int] = {}
    career_roles: list[str] = []
    for k, v in person.items():
        if not isinstance(k, str) or not k.startswith("roles(") \
                or not isinstance(v, dict):
            continue
        is_career = '"isCareer":true' in k
        for it in (v.get("items") or []):
            role = it.get("role") or {}
            slug = role.get("slug")
            title = clean(((role.get("title") or {}).get("russian")))
            if title and title not in professions:
                professions.append(title)
            if is_career and slug and slug not in career_roles:
                career_roles.append(slug)
            total = as_int((it.get("movies") or {}).get("total"))
            if slug and total is not None:
                role_counts[slug] = total
    out["professions"] = professions or None
    out["career_roles"] = career_roles or None
    out["role_counts"] = role_counts or None

    years = person.get("filmographyYears")
    if isinstance(years, dict):
        out["filmography_years"] = {"start": as_int(years.get("start")),
                                    "end": as_int(years.get("end"))}

    filmography: list[dict] = []
    seen: set[tuple] = set()
    for k, v in person.items():
        if not isinstance(k, str) or not k.startswith("filmographyRelations") \
                or not isinstance(v, dict):
            continue
        for it in (v.get("items") or []):
            movie = _resolve_obj(apollo, it.get("movie")) or {}
            mid = as_int(movie.get("id"))
            if mid is None:
                continue
            title = movie.get("title") or {}
            role = char = None
            for pk, pv in it.items():
                if isinstance(pk, str) and pk.startswith("participations") \
                        and isinstance(pv, dict):
                    for p in (pv.get("items") or []):
                        role = (p.get("role") or {}).get("slug")
                        char = clean(p.get("name"))
                        break
                    break
            fp = (mid, role, char or "")
            if fp in seen:
                continue
            seen.add(fp)
            filmography.append({
                "kp_id": mid,
                "title_ru": clean((title or {}).get("russian")),
                "title_original": clean((title or {}).get("original")),
                "year": as_int(movie.get("productionYear") or movie.get("year")),
                "role": role,
                "character_name": char,
                "order_no": len(filmography) + 1,
            })
    out["filmography"] = filmography or None

    awards: list[dict] = []
    seen_awards: set[tuple] = set()
    for k, v in person.items():
        if not isinstance(k, str) or not k.startswith("awards(") \
                or not isinstance(v, dict):
            continue
        for it in (v.get("items") or []):
            nom = it.get("nomination") or {}
            award = nom.get("award") or {}
            movie = _resolve_obj(apollo, it.get("movie")) or {}
            row = {
                "award": clean(award.get("title")),
                "year": as_int(award.get("year")),
                "nomination": clean(nom.get("title")),
                "win": bool(it.get("win")),
                "kp_id": as_int(movie.get("id")),
            }
            key = (row["award"], row["year"], row["nomination"],
                   row["win"], row["kp_id"])
            if key in seen_awards:
                continue
            seen_awards.add(key)
            row["order_no"] = len(awards) + 1
            awards.append(row)
    out["awards"] = awards or None

    facts: list[dict] = []
    for k, v in person.items():
        if isinstance(k, str) and k.startswith("trivias(") \
                and isinstance(v, dict):
            for it in (v.get("items") or []):
                txt = _trivias_text(it.get("text"))
                if txt:
                    facts.append({"text": txt, "type": it.get("type"),
                                  "spoiler": bool(it.get("isSpoiler")),
                                  "order_no": len(facts) + 1})
            break
    out["facts"] = facts or None

    out["marriages_count"] = len(person.get("marriages") or []) or None
    return out


def person_profile_incomplete(prof) -> bool:
    """Профиль без фильмографии и ролей — вероятно, неполная страница."""
    if not isinstance(prof, dict) or not prof.get("name"):
        return True
    return not prof.get("filmography") and not prof.get("role_counts")


def fetch_person(client, person_id: int, *, retries: int = 2) -> dict | None:
    """Страница персоны с повтором при неполном (частичном) ответе."""
    last: dict | None = None
    for _ in range(max(0, retries) + 1):
        html = client.get(NAME_PAGE.format(id=person_id))
        if not html:
            continue
        prof = parse_person_page(html, person_id)
        if not prof:
            continue
        last = prof
        if not person_profile_incomplete(prof):
            return prof
    if last is not None:
        last["incomplete"] = True
    return last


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
        # транзиентный 404/сбой на главной странице — пробуем ещё раз
        time.sleep(0.5)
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
    audience = apollo.get("audience") or []
    releases = apollo.get("releases") or []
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
    need_box = ("box_office" not in skip and not values.get("box_office_json")
                and (no_skip or strat != "full_dict" or flags["has_box"]))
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
            "audience": audience, "releases": releases,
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
        "audience": audience, "releases": releases,
        "apollo_strategy": strat, "apollo_flags": flags,
        "raw_path": raw_path, "raw_sha256": raw_sha256,
    }


# ============================================================
#              ЗАПИСЬ В БД
# ============================================================


















# ============================================================
#                       CLI-ХЕЛПЕРЫ
# ============================================================










# ============================================================
#                         MAIN
# ============================================================


# ======================================================================
#  ТЕРМИНАЛЬНОЕ МЕНЮ И ВЫВОД JSONL
# ======================================================================

"""R-Parser-Kinopoisk-Dump — парсер Кинопоиска с терминальным меню.

Движок — `kinopoisk_dump.py` (HTML/Apollo, без API). Этот файл:
  * даёт интерактивное меню (выбор цифрами), что именно собирать;
  * берёт список kp_id (вручную, из файла или из SQLite-дампа);
  * пишет результат в JSONL (одна строка = один тайтл), с разбивкой на части.

Примеры:
    python kinopoisk_dump.py                         # интерактивное меню
    python kinopoisk_dump.py --ids 435,1448 -o out.jsonl
    python kinopoisk_dump.py --from-db kp_catalog.sqlite3 --limit 100 -o sample.jsonl
    python kinopoisk_dump.py --from-db kp_catalog.sqlite3 --all --shard-lines 10000

Разделы (по умолчанию — все):
    staff  facts  studios  box_office  videos  seasons  similar  relations  stills
"""

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


ALL_SECTIONS = ("staff", "facts", "studios", "box_office", "videos",
                "seasons", "similar", "relations", "stills",
                "awards", "reviews", "keywords", "gallery", "persons",
                "watch")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------------------------------------------------------------- ids sources
def parse_ids(raw: str) -> list[int]:
    out: list[int] = []
    for tok in raw.replace(";", ",").replace(" ", ",").split(","):
        tok = tok.strip()
        if tok.isdigit():
            out.append(int(tok))
    return out


def ids_from_file(path: str) -> list[int]:
    ids: list[int] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("{"):
            try:
                obj = json.loads(line)
                v = obj.get("kp_id") or obj.get("id")
                if v:
                    ids.append(int(v))
                    continue
            except Exception:
                pass
        ids.extend(parse_ids(line))
    seen, out = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def ids_from_db(db_path: str, limit: int, offset: int = 0,
                order: str = "kp_id", where: str = "") -> list[int]:
    uri = f"file:{Path(db_path).as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        sql = f"SELECT kp_id FROM kp_films"
        if where:
            sql += f" WHERE {where}"
        if limit and limit > 0:
            sql += f" ORDER BY {order} LIMIT ? OFFSET ?"
            params = (limit, offset)
        else:
            sql += f" ORDER BY {order} LIMIT -1 OFFSET ?"
            params = (offset,)
        return [int(r[0]) for r in con.execute(sql, params)]
    finally:
        con.close()


# ---------------------------------------------------------------- facts (GraphQL)
def _trivias_text(raw) -> str:
    """Текст факта: снять HTML-теги и сущности (в GraphQL приходят ссылки)."""
    if not raw:
        return ""
    return clean(BeautifulSoup(str(raw), "lxml").get_text(" ", strip=True)) or ""


def fetch_trivias(kp_id: int, *, session: requests.Session | None = None,
                  timeout: float = 30.0, tv_series: bool = False,
                  limiter=None) -> list[dict]:
    """Факты и киноляпы по kp_id разрешённым GraphQL-запросом сайта.

    Для фильмов — `FilmTrivias` (`filmId`), для сериалов — `TvSeriesTrivias`
    (`tvSeriesId`). Возвращает `[{text, type, spoiler, order_no}]`.
    При ошибке/блокировке — пустой список (сбор не роняем).
    """
    sess = session
    if sess is None:
        sess = requests.Session()
        sess.headers.update(TRIVIAS_HEADERS)
    if tv_series:
        url, query, id_var, root, op_name = (
            TV_TRIVIAS_URL, TV_TRIVIAS_QUERY, "tvSeriesId", "tvSeries", "TvSeriesTrivias")
    else:
        url, query, id_var, root, op_name = (
            TRIVIAS_URL, TRIVIAS_QUERY, "filmId", "film", "FilmTrivias")
    rows: list[dict] = []
    order = 0
    for trivias_type, kind in (("FACT", "fact"), ("BLOOPER", "blooper")):
        offset = 0
        while True:
            payload = {
                "operationName": op_name,
                "variables": {"triviasLimit": TRIVIAS_MAX_LIMIT,
                              "triviasOffset": offset,
                              id_var: int(kp_id),
                              "triviasType": trivias_type},
                "query": query,
            }
            if limiter is not None:
                limiter.acquire()
            try:
                data = sess.post(url, json=payload, timeout=timeout).json()
            except Exception:  # noqa: BLE001
                return rows
            if not isinstance(data, dict):
                return rows
            payload_data = data.get("data") if isinstance(data.get("data"), dict) else {}
            node = (payload_data or {}).get(root) or {}
            tr = node.get("trivias") or {}
            items = tr.get("items") or []
            for it in items:
                text = _trivias_text(it.get("text"))
                if not text:
                    continue
                order += 1
                rows.append({"text": text, "type": kind,
                             "spoiler": 1 if it.get("isSpoiler") else 0,
                             "order_no": order})
            total = int(tr.get("total") or 0)
            offset += TRIVIAS_MAX_LIMIT
            if not items or offset >= total:
                break
    return rows


def fill_filmography(person_id: int, role_slugs: list[str], *,
                     session: requests.Session | None = None,
                     pages: int = 0, per_page: int = FILMOGRAPHY_PAGE,
                     timeout: float = 30.0, limiter=None) -> list[dict]:
    """Полная фильмография персоны (`FilmographyItems`, пагинация по ролям)."""
    sess = session
    if sess is None:
        sess = requests.Session()
        sess.headers.update(TRIVIAS_HEADERS)
    out: list[dict] = []
    seen: set[tuple] = set()
    for slug in (role_slugs or ["ACTOR"]):
        offset = 0
        page_no = 0
        while True:
            variables = {
                "genre": None, "year": None, "orderBy": "YEAR_DESC",
                "itemsLimit": per_page, "itemsOffset": offset,
                "participationsLimit": 30, "withUserData": False,
                "seasonSubscriptionsSupported": True,
                "personId": int(person_id), "roleSlugs": [slug],
            }
            if limiter is not None:
                limiter.acquire()
            try:
                data = sess.post(FILMOGRAPHY_URL, json={
                    "operationName": "FilmographyItems",
                    "variables": variables,
                    "query": FILMOGRAPHY_QUERY,
                }, timeout=timeout).json()
            except Exception:  # noqa: BLE001
                break
            node = (data.get("data") or {}).get("person") \
                if isinstance(data.get("data"), dict) else None
            fr = (node or {}).get("filmographyRelations") or {}
            items = fr.get("items") or []
            total = as_int(fr.get("total"))
            if not items:
                break
            for it in items:
                if not isinstance(it, dict):
                    continue
                movie = it.get("movie") or {}
                mid = as_int(movie.get("id"))
                if mid is None:
                    continue
                title = movie.get("title") or {}
                role = char = None
                for pk, pv in it.items():
                    if isinstance(pk, str) and pk.startswith("participations") \
                            and isinstance(pv, dict):
                        for p in (pv.get("items") or []):
                            role = (p.get("role") or {}).get("slug")
                            char = clean(p.get("name"))
                            break
                        break
                key = (mid, role, char or "")
                if key in seen:
                    continue
                seen.add(key)
                rating = ((movie.get("rating") or {}).get("kinopoisk") or {})
                rel_years = movie.get("releaseYears") or []
                year = as_int(movie.get("productionYear"))
                if year is None and rel_years:
                    year = as_int(rel_years[0].get("start"))
                top250 = ((movie.get("ratingLists") or {}).get("top250") or {})
                genres = [clean(g.get("name")) for g in (movie.get("genres") or [])
                          if isinstance(g, dict) and g.get("name")]
                countries = [clean(c.get("name"))
                             for c in (movie.get("countries") or [])
                             if isinstance(c, dict) and c.get("name")]
                salaries = []
                for s in ((it.get("salaries") or {}).get("items") or []):
                    if isinstance(s, dict):
                        salaries.append({
                            "amount": as_int(s.get("amount")),
                            "currency": ((s.get("currency") or {}).get("symbol")),
                            "note": clean(s.get("note")),
                        })
                out.append({
                    "kp_id": mid,
                    "content_id": movie.get("contentId"),
                    "title_ru": clean((title or {}).get("russian")),
                    "title_original": clean((title or {}).get("original")),
                    "year": year,
                    "role": role,
                    "character_name": char,
                    "rating_kp": as_float(rating.get("value")),
                    "top250_rank": as_int(top250.get("position")),
                    "is_short_film": bool(movie.get("isShortFilm")),
                    "genres": [g for g in genres if g] or None,
                    "countries": [c for c in countries if c] or None,
                    "release_years": ([{"start": as_int(rel_years[0].get("start")),
                                        "end": as_int(rel_years[0].get("end"))}]
                                      if rel_years else None),
                    "salaries": salaries or None,
                    "order_no": len(out) + 1,
                })
            offset += len(items)
            page_no += 1
            if pages and page_no >= pages:
                break
            if total is not None and offset >= total:
                break
            if len(items) < per_page:
                break
            if page_no > FILMOGRAPHY_MAX_PAGES:
                break
    for i, row in enumerate(out, 1):
        row["order_no"] = i
    return out


# ---------------------------------------------------------------- record
def fetch_watchability(kp_id: int, *, session=None,
                       timeout: float = 30.0, limiter=None) -> dict:
    """«Где смотреть»: сервисы с ссылками (`MovieWatchability`)."""
    sess = session
    if sess is None:
        sess = requests.Session()
        sess.headers.update(TRIVIAS_HEADERS)
    if limiter is not None:
        limiter.acquire()
    try:
        data = sess.post(WATCHABILITY_URL, json={
            "operationName": "MovieWatchability",
            "variables": {"id": int(kp_id),
                          "externalViewOptionsContext": None,
                          "isAuthorized": False},
            "query": WATCHABILITY_QUERY,
        }, timeout=timeout).json()
    except Exception:  # noqa: BLE001
        return {"services": [], "tickets_purchasable": None}
    movie = None
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        movie = data["data"].get("movie")
    movie = movie or {}
    services: list[dict] = []
    for o in (movie.get("externalViewOptions") or []):
        if not isinstance(o, dict):
            continue
        brand = o.get("contentBrand") or {}
        logos = (brand.get("gallery") or {}).get("logos") or {}
        logo = _image_url(logos.get("colored") or logos.get("square"))
        action = o.get("action") or {}
        props = action.get("purchaseOptionCustomProperties") or {}
        services.append({
            "service_id": brand.get("id"),
            "service": clean(brand.get("name")),
            "logo_url": logo,
            "url": o.get("externalUrl"),
            "billing_feature": props.get("billingFeatureName"),
            "kp_back_url": props.get("kpBackUrl"),
            "action_type": action.get("__typename"),
            "order_no": len(services) + 1,
        })
    tk = movie.get("ticketOption") or {}
    return {
        "services": services,
        "tickets_purchasable": (bool(tk.get("purchasable"))
                                if isinstance(tk, dict) else None),
    }


class GqlLimiter:
    """Отдельный лимитер для GraphQL-запросов (сглаживает всплески)."""

    def __init__(self, max_rps: float = 8.0, burst: int = 1):
        self.max_rps = max(0.1, max_rps)
        self.burst = max(0, int(burst))
        self._lock = threading.Lock()
        self._next_slot = time.monotonic() - (self.burst / self.max_rps)

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next_slot)
            self._next_slot = slot + 1.0 / self.max_rps
        wait = slot - now
        if wait > 0:
            time.sleep(wait)


class PersonCache:
    """Кэш профилей персон (`person_id` → профиль) в JSONL, потокобезопасный."""

    def __init__(self, path, ttl_days: float = 30.0, enabled: bool = True):
        self.path = Path(path) if path else None
        self.ttl = float(ttl_days) * 86400 if ttl_days else 0.0
        self.enabled = bool(enabled) and self.path is not None
        self._lock = threading.Lock()
        self._data: dict = {}
        self._fh = None
        self.hits = 0
        self.misses = 0
        if self.enabled:
            if self.path.exists():
                for line in self.path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    pid = row.get("person_id")
                    if pid is not None:
                        self._data[int(pid)] = row
            self._fh = self.path.open("a", encoding="utf-8", newline="\n")

    def get(self, person_id: int) -> dict | None:
        if not self.enabled:
            return None
        with self._lock:
            row = self._data.get(int(person_id))
        if not row:
            return None
        if self.ttl and (time.time() - float(row.get("_ts", 0))) > self.ttl:
            return None
        prof = row.get("profile")
        if not isinstance(prof, dict) or person_profile_incomplete(prof):
            return None
        return copy.deepcopy(prof)

    def put(self, person_id: int, profile: dict) -> None:
        if not self.enabled or not isinstance(profile, dict):
            return
        if profile.get("incomplete"):
            return
        row = {"person_id": int(person_id), "_ts": time.time(),
               "profile": profile}
        with self._lock:
            self._data[int(person_id)] = row
            if self._fh:
                self._fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                self._fh.flush()

    def close(self) -> None:
        with self._lock:
            if self._fh:
                self._fh.close()
                self._fh = None


def build_record(client, args, skip: set, kp_id: int, *,
                 gql_session=None, facts_source: str = "graphql") -> dict:
    res = fetch_film(client, args, skip, kp_id)
    record = {
        "kp_id": kp_id,
        "not_found": bool(res.get("not_found")),
        "is_series": bool(res.get("is_series")),
        "fetched_at": utc_now(),
        "apollo_strategy": res.get("apollo_strategy"),
        "apollo_flags": res.get("apollo_flags"),
    }
    if res.get("not_found"):
        return record
    values = dict(res.get("values") or {})
    no_skip = getattr(args, "no_skip", False)
    aflags = res.get("apollo_flags") or {}
    # счётчики awards/reviews/keywords/trailers надёжны и в mini-Apollo
    gate = not no_skip
    record["content_type"] = values.get("content_type")
    record["source_url"] = values.get("source_url")
    record["film"] = values
    record["credits"] = res.get("credits") or []
    record["seasons"] = res.get("seasons") or []
    record["episodes"] = res.get("episodes") or []
    record["similar"] = res.get("similar") or []
    record["facts"] = res.get("facts")
    if facts_source == "graphql" and gql_session is not None:
        gql_facts = fetch_trivias(kp_id, session=gql_session,
                                  tv_series=bool(res.get("is_series")),
                                  limiter=getattr(args, "gql_limiter", None))
        if gql_facts:
            record["facts"] = gql_facts
    if "awards" not in skip and (not gate or aflags.get("awards_total", 0) > 0):
        ah = client.get(AWARDS_PAGE.format(id=kp_id))
        record["awards"] = parse_awards_page(ah) if ah else []
    elif "awards" not in skip:
        record["awards"] = []
    if "reviews" not in skip and (not gate or aflags.get("reviews_total", 0) > 0):
        limit = int(getattr(args, "reviews_limit", 20) or 0)
        reviews: list[dict] = []
        page = 1
        while limit > 0 and len(reviews) < limit:
            url = REVIEWS_PAGE.format(id=kp_id) + (f"?page={page}" if page > 1 else "")
            rh = client.get(url)
            if not rh:
                break
            batch = parse_reviews_page(rh, limit - len(reviews))
            if not batch:
                break
            reviews.extend(batch)
            if len(batch) < 10:
                break
            page += 1
            if page > 30:
                break
        record["reviews"] = reviews
    elif "reviews" not in skip:
        record["reviews"] = []
    if "keywords" not in skip and (not gate or aflags.get("keywords_total", 0) > 0):
        kh = client.get(KEYWORDS_PAGE.format(id=kp_id))
        record["keywords"] = parse_keywords_page(kh) if kh else []
    elif "keywords" not in skip:
        record["keywords"] = []
    if "videos" not in skip and (not gate or aflags.get("trailers_total", 0) > 0):
        vh = client.get(VIDEO_PAGE.format(id=kp_id))
        vids = parse_video_page(vh, kp_id) if vh else []
        for v in vids:
            v["type"] = classify_video_type(v.get("title"))
        record["videos"] = vids
    elif "videos" not in skip:
        record["videos"] = []
    if "gallery" not in skip:
        pages = int(getattr(args, "gallery_pages", 1) or 0)

        def _gallery_kind(kind: str) -> list[dict]:
            seen_pics: set[int] = set()
            out: list[dict] = []
            page = 1
            while True:
                suffix = f"?page={page}" if page > 1 else ""
                gh = client.get(GALLERY_PAGE.format(id=kp_id, kind=kind) + suffix)
                if not gh:
                    break
                batch = [r for r in parse_gallery_page(gh, kind)
                         if r["picture_id"] not in seen_pics]
                if not batch:
                    break
                seen_pics.update(r["picture_id"] for r in batch)
                out.extend(batch)
                page += 1
                if (pages and page > pages) or page > 25:
                    break
            return out

        gworkers = min(4, len(GALLERY_TYPES))
        if gworkers > 1:
            with ThreadPoolExecutor(max_workers=gworkers) as gex:
                per_kind = list(gex.map(_gallery_kind, GALLERY_TYPES))
        else:
            per_kind = [_gallery_kind(k) for k in GALLERY_TYPES]
        items: list[dict] = [r for sub in per_kind for r in sub]
        for i, r in enumerate(items, 1):
            r["order_no"] = i
        record["gallery"] = items
    if "persons" not in skip:
        limit = int(getattr(args, "persons_limit", 0) or 0)
        pids: list[int] = []
        seen_p: set[int] = set()
        for c in (record.get("credits") or []):
            pid = c.get("person_id")
            if isinstance(pid, int) and pid not in seen_p:
                seen_p.add(pid)
                pids.append(pid)
        if limit > 0:
            pids = pids[:limit]
        person_cache = getattr(args, "person_cache", None)
        persons: list[dict] = []
        filmo_full = bool(getattr(args, "filmography_full", False))
        filmo_pages = int(getattr(args, "filmography_pages", 0) or 0)
        f_sess = gql_session
        if filmo_full and f_sess is None:
            f_sess = requests.Session()
            f_sess.headers.update(TRIVIAS_HEADERS)
        for pid in pids:
            prof = person_cache.get(pid) if person_cache is not None else None
            if prof is not None:
                person_cache.hits += 1
            else:
                if person_cache is not None:
                    person_cache.misses += 1
                prof = fetch_person(client, pid)
                if prof and person_cache is not None:
                    person_cache.put(pid, prof)
            if prof:
                if filmo_full:
                    roles = prof.get("career_roles") or ["ACTOR"]
                    full = fill_filmography(pid, roles, session=f_sess,
                                            pages=filmo_pages,
                                            limiter=getattr(args, "gql_limiter", None))
                    if full:
                        prof["filmography"] = full
                persons.append(prof)
        record["persons"] = persons
    if "watch" not in skip:
        wsess = gql_session
        if wsess is None:
            wsess = requests.Session()
            wsess.headers.update(TRIVIAS_HEADERS)
        record["watch"] = fetch_watchability(
            kp_id, session=wsess,
            limiter=getattr(args, "gql_limiter", None))
    record["images"] = res.get("images") or []
    record["audience"] = res.get("audience") or []
    record["releases"] = res.get("releases") or []
    return record


def _sanitize(obj):
    """Убрать внутренние ключи `_*`, привести всё к JSON-совместимому виду."""
    if isinstance(obj, dict):
        return {k: _sanitize(v) for k, v in obj.items()
                if not (isinstance(k, str) and k.startswith("_"))}
    if isinstance(obj, (list, tuple)):
        return [_sanitize(v) for v in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return str(obj)


class ShardWriter:
    """Пишет JSONL; при `shard_lines > 0` режет на части <base>.partNNN.jsonl.

    При `append=True` (режим `--resume`) дописывает существующий вывод и
    продолжает нумерацию частей, не затирая уже собранное.
    При `compress=True` пишет `*.jsonl.gz`.
    """

    def __init__(self, base: Path, shard_lines: int = 0, append: bool = False,
                 compress: bool = False, compresslevel: int = 6):
        self.base = base
        self.shard_lines = shard_lines
        self.append = append
        self.compress = compress
        self.compresslevel = max(0, min(9, int(compresslevel)))
        self.count = 0
        self.part = 0
        self.part_count = 0
        self.fh = None
        self._lock = threading.Lock()
        self._init_open()

    def _target(self, part: int) -> Path:
        if self.shard_lines and self.shard_lines > 0:
            name = f"{self.base.stem}.part{part:03d}.jsonl"
        else:
            name = (self.base.name if self.base.suffix == ".jsonl"
                    else self.base.stem + ".jsonl")
        if self.compress:
            name += ".gz"
        return self.base.parent / name

    def _open_stream(self, path: Path, mode: str):
        if self.compress:
            return gzip.open(path, mode + "t", encoding="utf-8",
                             newline="\n", compresslevel=self.compresslevel)
        return path.open(mode, encoding="utf-8", newline="\n")

    @staticmethod
    def _lines(path: Path) -> int:
        opener = gzip.open if path.suffix == ".gz" else open
        n = 0
        with opener(path, "rt", encoding="utf-8", errors="replace") as f:
            for _ in f:
                n += 1
        return n

    def _glob_parts(self):
        pattern = f"{self.base.stem}.part*.jsonl" + (".gz" if self.compress else "")
        return sorted(self.base.parent.glob(pattern))

    def _init_open(self):
        if self.append and (self.shard_lines or 0) > 0:
            parts = self._glob_parts()
            if parts:
                last = parts[-1]
                m = re.search(r"part(\d+)", last.name)
                self.part = int(m.group(1)) if m else 0
                n = self._lines(last)
                if n >= self.shard_lines:
                    self.part += 1
                    self.part_count = 0
                    self._open()
                else:
                    self.part_count = n
                    self.fh = self._open_stream(last, "a")
                    self.path = last
                return
        path = self._target(self.part)
        path.parent.mkdir(parents=True, exist_ok=True)
        if self.append and path.exists():
            self.part_count = self._lines(path)
            self.fh = self._open_stream(path, "a")
        else:
            self.fh = self._open_stream(path, "w")
        self.path = path

    def _open(self):
        path = self._target(self.part)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = self._open_stream(path, "w")
        self.path = path

    def write(self, record: dict):
        with self._lock:
            if self.fh is None:
                self._open()
            self.fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            self.fh.flush()
            self.count += 1
            self.part_count += 1
            if self.shard_lines and self.part_count >= self.shard_lines:
                self.fh.close()
                self.fh = None
                self.part += 1
                self.part_count = 0

    def close(self):
        with self._lock:
            if self.fh:
                self.fh.close()
                self.fh = None


def _collect_existing_ids(base: Path, shard_lines: int,
                          compress: bool = False) -> set[int]:
    """kp_id из уже записанных частей/файла — чтобы не дублировать при resume."""
    if shard_lines and shard_lines > 0:
        pattern = f"{base.stem}.part*.jsonl" + (".gz" if compress else "")
        paths = sorted(base.parent.glob(pattern))
    else:
        name = (base.name if base.suffix == ".jsonl"
                else base.stem + ".jsonl")
        if compress:
            name += ".gz"
        p = base.parent / name
        paths = [p] if p.exists() else []
    ids: set[int] = set()
    for path in paths:
        opener = gzip.open if path.suffix == ".gz" else open
        try:
            with opener(path, "rt", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    kp = obj.get("kp_id")
                    if kp is not None:
                        try:
                            ids.add(int(kp))
                        except (TypeError, ValueError):
                            pass
        except OSError:
            continue
    return ids


# ---------------------------------------------------------------- run
def run(ids: list[int], sections: set, out: Path, *,
        max_rps: float, burst: int, parallel: int, retries: int,
        resume: bool, shard_lines: int, verbose: bool,
        facts_source: str = "graphql", reviews_limit: int = 20,
        gallery_pages: int = 1, persons_limit: int = 0,
        filmography_full: bool = False, filmography_pages: int = 0,
        adaptive: bool = True, min_rps: float = 2.0,
        person_cache_path: str = "person_cache.jsonl",
        person_cache_ttl: float = 30.0,
        person_cache_enabled: bool = True,
        gql_rps: float = 0.0, transport: str = "curl",
        impersonate: str = "chrome",
        compress: bool = False, compresslevel: int = 6) -> int:
    skip = set(ALL_SECTIONS) - sections
    need_gql = False
    if "facts" in sections and facts_source == "graphql":
        skip.add("facts")  # HTML-факты пусты: берём через GraphQL
        need_gql = True
    elif facts_source == "none":
        skip.add("facts")
    gql_local = threading.local()

    def _gql_session():
        if not need_gql:
            return None
        sess = getattr(gql_local, "sess", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update(TRIVIAS_HEADERS)
            gql_local.sess = sess
        return sess
    person_cache = PersonCache(person_cache_path, ttl_days=person_cache_ttl,
                               enabled=person_cache_enabled)
    gql_limiter = GqlLimiter(gql_rps) if gql_rps and gql_rps > 0 else None
    args = argparse.Namespace(
        verbose=verbose, parallel=max(1, min(8, parallel)), stills_limit=10,
        no_raw=True, no_skip=False, with_episode_synopsis=False,
        reviews_limit=max(0, int(reviews_limit)),
        gallery_pages=max(0, int(gallery_pages)),
        persons_limit=max(0, int(persons_limit)),
        filmography_full=bool(filmography_full),
        filmography_pages=max(0, int(filmography_pages)),
        person_cache=person_cache,
        gql_limiter=gql_limiter,
    )
    client = HtmlClient(max_rps=max_rps, burst=burst, retries=retries,
                        adaptive=adaptive, min_rps=min_rps,
                        transport=transport, impersonate=impersonate)

    done_path = out.with_suffix(out.suffix + ".done")
    done: set[int] = set()
    if resume:
        done = _collect_existing_ids(out, shard_lines, compress)
        if done_path.exists():
            done |= {int(x) for x in done_path.read_text(encoding="utf-8").split()
                     if x.strip().isdigit()}
        print(f"resume: уже собрано {len(done)}")

    writer = ShardWriter(out, shard_lines, append=resume,
                         compress=compress, compresslevel=compresslevel)
    started = time.monotonic()
    total = len(ids)
    ok = 0
    done_count = 0
    counters_lock = threading.Lock()

    def worker(kp_id: int):
        nonlocal ok, done_count
        if kp_id in done:
            return
        try:
            rec = _sanitize(build_record(client, args, skip, kp_id,
                                         gql_session=_gql_session(),
                                         facts_source=facts_source))
        except Exception as e:  # noqa: BLE001
            rec = {"kp_id": kp_id, "error": f"{type(e).__name__}: {e}",
                   "fetched_at": utc_now()}
        with counters_lock:
            writer.write(rec)
            ok += 1
            done_count += 1
            n = done_count
            if resume:
                with done_path.open("a", encoding="utf-8") as f:
                    f.write(f"{kp_id}\n")
        if verbose or n % 10 == 0:
            title = (rec.get("film") or {}).get("title_ru") or "-"
            print(f"[{n}/{total}] {kp_id}  {title}  (+{n})", flush=True)

    workers = max(1, int(parallel))
    if workers == 1:
        for kp_id in ids:
            worker(kp_id)
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(worker, ids))

    writer.close()
    person_cache.close()
    spent = time.monotonic() - started
    rps = (client.requests / spent) if spent > 0 else 0.0
    print(f"\nГотово: {ok} тайтлов за {spent:.1f} с → {writer.path}")
    print(f"Секции: {', '.join(sorted(sections)) or 'только карточка'}")
    print(f"Запросов: {client.requests} | ~{rps:.1f} rps | "
          f"лимит: {client.current_rps:.1f} "
          f"({'adaptive' if client.adaptive else 'fixed'}) | "
          f"429/403: {client.rate_limited} | "
          f"блокировок: {client.blocked_hits}, капч: {client.captcha_hits}")
    if person_cache.enabled:
        print(f"Персоны: кэш hits {person_cache.hits}, misses {person_cache.misses}")
    return 0


# ---------------------------------------------------------------- interactive
def ask(prompt: str, default: str = "") -> str:
    val = input(prompt).strip()
    return val or default


def interactive() -> int:
    print("=" * 60)
    print("  R-Parser-Kinopoisk-Dump — что собирать?")
    print("=" * 60)
    print("  1. Всё (карточка + люди + серии + связи + факты + изображения)")
    print("  2. Только карточка фильма")
    print("  3. Карточка + люди (актёры/съёмочная группа)")
    print("  4. Карточка + сезоны/серии")
    print("  5. Карточка + связи (похожие/related)")
    print("  6. Карточка + факты/киноляпы")
    print("  7. Карточка + изображения (постер/кадры)")
    print("  8. Свой набор разделов")
    print("  9. Карточка + награды + рецензии")
    print(" 10. Карточка + видео + галерея")
    print(" 11. Карточка + профили персон")
    print(" 12. Карточка + где смотреть")
    print("  0. Выход")
    choice = ask("Выбор: ", "1")
    if choice == "0":
        return 0
    presets = {
        "1": set(ALL_SECTIONS),
        "2": set(),
        "3": {"staff"},
        "4": {"seasons"},
        "5": {"similar", "relations"},
        "6": {"facts"},
        "7": {"stills"},
        "9": {"awards", "reviews"},
        "10": {"videos", "gallery"},
        "11": {"persons"},
        "12": {"watch"},
    }
    if choice == "8":
        print("Доступно:", ", ".join(ALL_SECTIONS))
        sections = {s.strip() for s in ask("Через запятую: ").split(",") if s.strip()}
    else:
        sections = presets.get(choice, set(ALL_SECTIONS))

    print("\nОткуда ID?")
    print("  1. Ввести вручную")
    print("  2. Из файла (по строке или JSONL с kp_id)")
    print("  3. Из SQLite (kp_catalog.sqlite3): первые N")
    print("  4. Поиск по названию (сайт Кинопоиска)")
    src = ask("Выбор: ", "1")
    if src == "4":
        found = search_titles(ask("Строка поиска: "))
        ids = [r["kp_id"] for r in found]
        for r in found[:15]:
            print(f"  {r['kp_id']:>8} {r['content_type']:6} "
                  f"{str(r['year'] or ''):4} {r['title_ru']}")
        if len(found) > 15:
            print(f"  … ещё {len(found) - 15}")
    elif src == "2":
        ids = ids_from_file(ask("Путь к файлу: "))
    elif src == "3":
        db = ask("Путь к kp_catalog.sqlite3: ", "../../Python/Telegram Bots/R_FilmsBot/kp_catalog.sqlite3")
        n = int(ask("Сколько тайтлов: ", "100") or "100")
        ids = ids_from_db(db, n)
    else:
        ids = parse_ids(ask("kp_id через запятую: "))
    if not ids:
        print("ID не заданы.")
        return 1

    out = Path(ask("Файл вывода [out.jsonl]: ", "out.jsonl"))
    rps = float(ask("Запросов/с [6]: ", "6") or "6")
    par = int(ask("Параллельно [8]: ", "8") or "8")
    shard = int(ask("Строк в части (0 — без разбивки) [0]: ", "0") or "0")
    return run(ids, sections, out, max_rps=rps, burst=12, parallel=par,
               retries=3, resume=False, shard_lines=shard, verbose=True)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="R-Parser-Kinopoisk-Dump")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--ids", help="kp_id через запятую")
    src.add_argument("--ids-file", help="файл со списком kp_id (или JSONL)")
    src.add_argument("--from-db", help="SQLite-каталог: взять kp_id из kp_films")
    p.add_argument("--limit", type=int, default=100,
                   help="сколько из --from-db (0 — все)")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--where", default="", help="доп. WHERE для --from-db")
    p.add_argument("--sections", default="all",
                   help="all | none | список через запятую из " + ",".join(ALL_SECTIONS))
    p.add_argument("--out", "-o", default="out.jsonl")
    p.add_argument("--shard-lines", type=int, default=0, help="строк в части (0 — не резать)")
    p.add_argument("--gzip", action="store_true",
                   help="сжимать вывод (*.jsonl.gz)")
    p.add_argument("--gzip-level", type=int, default=6,
                   help="уровень сжатия gzip 0-9 (по умолчанию 6)")
    p.add_argument("--max-rps", type=float, default=96.0,
                   help="потолок запросов/с (adaptive откатывает при 429/403)")
    p.add_argument("--min-rps", type=float, default=2.0,
                   help="нижний предел при adaptive")
    p.add_argument("--adaptive", action=argparse.BooleanOptionalAction,
                   default=True, help="адаптивный rps (AIMD)")
    p.add_argument("--gql-rps", type=float, default=0.0,
                   help="лимит GraphQL-запросов/с (0 — без лимита; >0 безопаснее, но медленнее)")
    p.add_argument("--transport", choices=["requests", "curl"],
                   default="curl",
                   help="HTTP-транспорт: curl (HTTP/2 + имперсонация) или requests")
    p.add_argument("--impersonate", default="chrome",
                   help="профиль имперсонации для curl (chrome, firefox, …)")
    p.add_argument("--burst", type=int, default=12)
    p.add_argument("--parallel", type=int, default=48,
                   help="одновременных тайтлов (и потоков подстраниц)")
    p.add_argument("--retries", type=int, default=3)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--facts-source", choices=["graphql", "html", "none"],
                   default="graphql", help="откуда факты (по умолчанию graphql)")
    p.add_argument("--reviews-limit", type=int, default=20,
                   help="рецензий на тайтл (0 — не собирать)")
    p.add_argument("--gallery-pages", type=int, default=1,
                   help="страниц на тип изображений (0 — все)")
    p.add_argument("--persons-limit", type=int, default=0,
                   help="профилей персон на тайтл (0 — все из титров)")
    p.add_argument("--filmography-full", action="store_true",
                   help="полная фильмография персон (GraphQL, пагинация)")
    p.add_argument("--filmography-pages", type=int, default=0,
                   help="страниц на роль (0 — все)")
    p.add_argument("--person-cache", default="person_cache.jsonl",
                   help="файл кэша профилей персон")
    p.add_argument("--person-cache-ttl", type=float, default=30.0,
                   help="срок жизни кэша персон, дней (0 — без устаревания)")
    p.add_argument("--person-cache-enabled", action=argparse.BooleanOptionalAction,
                   default=True, help="кэш профилей персон")
    p.add_argument("--verbose", "-v", action="store_true")
    p.add_argument("--search", help="поиск тайтлов по названию (сайт Кинопоиска)")
    p.add_argument("--search-sort", choices=list(SEARCH_SORTS),
                   default="relevant", help="сортировка выдачи")
    p.add_argument("--search-limit", type=int, default=0,
                   help="сколько результатов (0 — все)")
    p.add_argument("--search-ids", action="store_true",
                   help="вывести только kp_id (по одному в строке)")
    p.add_argument("--search-parse", action="store_true",
                   help="сразу собрать полные карточки найденных тайтлов")
    p.add_argument("--list", help="подборка: top250, popular, series/top250, …")
    p.add_argument("--list-limit", type=int, default=0,
                   help="сколько из подборки (0 — все)")
    p.add_argument("--list-ids", action="store_true",
                   help="вывести только kp_id подборки")
    p.add_argument("--list-parse", action="store_true",
                   help="сразу собрать полные карточки подборки")
    p.add_argument("--dictionaries", action="store_true",
                   help="справочники: жанры, страны, годы, MPAA, типы")
    p.add_argument("--random", action="store_true",
                   help="случайные тайтлы (из БД или Top-250)")
    p.add_argument("--random-count", type=int, default=1,
                   help="сколько случайных тайтлов")
    p.add_argument("--catalog", action="store_true",
                   help="каталог с фильтрами (жанр, страна, годы, MPAA, тип)")
    p.add_argument("--genre", help="жанры: id или названия через запятую")
    p.add_argument("--country", help="страна: id или название")
    p.add_argument("--year-from", type=int, help="год от")
    p.add_argument("--year-to", type=int, help="год до")
    p.add_argument("--mpaa", help="рейтинг MPAA (G, PG, PG-13, R, …)")
    p.add_argument("--catalog-type", choices=["film", "series"],
                   dest="catalog_type", help="фильм или сериал")
    p.add_argument("--company", help="id компании")
    p.add_argument("--catalog-limit", type=int, default=100,
                   help="сколько результатов (0 — все, до ~11 000)")
    p.add_argument("--catalog-ids", action="store_true",
                   help="вывести только kp_id каталога")
    p.add_argument("--catalog-parse", action="store_true",
                   help="сразу собрать полные карточки каталога")
    p.add_argument("--external-ids", action="store_true",
                   help="IMDb/TMDB ID через Wikidata")
    p.add_argument("--external-batch", type=int, default=50,
                   help="ID на один запрос Wikidata")
    p.add_argument("--external-cache", default="external_ids_cache.jsonl",
                   help="кэш внешних ID (пусто — не кэшировать)")
    p.add_argument("--merge", help="дописать external_ids в JSONL-дамп")
    args = p.parse_args(argv)

    if not any([args.ids, args.ids_file, args.from_db, args.search,
                args.list, args.dictionaries, args.random, args.catalog,
                args.external_ids, args.merge]):
        return interactive()

    if args.sections == "all":
        sections = set(ALL_SECTIONS)
    elif args.sections == "none":
        sections = set()
    else:
        sections = {s.strip() for s in args.sections.split(",") if s.strip()} & set(ALL_SECTIONS)

    run_kwargs = dict(
        max_rps=args.max_rps, burst=args.burst, parallel=args.parallel,
        retries=args.retries, resume=args.resume,
        shard_lines=args.shard_lines, verbose=args.verbose,
        facts_source=args.facts_source, reviews_limit=args.reviews_limit,
        gallery_pages=args.gallery_pages, persons_limit=args.persons_limit,
        filmography_full=args.filmography_full,
        filmography_pages=args.filmography_pages,
        adaptive=args.adaptive, min_rps=args.min_rps,
        person_cache_path=args.person_cache,
        person_cache_ttl=args.person_cache_ttl,
        person_cache_enabled=args.person_cache_enabled,
        gql_rps=args.gql_rps,
        transport=args.transport, impersonate=args.impersonate,
        compress=args.gzip, compresslevel=args.gzip_level,
    )

    if args.dictionaries:
        dclient = HtmlClient(max_rps=args.max_rps, burst=args.burst)
        dh = dclient.get(DICT_PAGE)
        rows = parse_dictionaries(dh) if dh else []
        out = Path(args.out)
        write_brief(rows, out)
        print(f"Справочников: {len(rows)} → {out}")
        return 0

    if args.list:
        lclient = HtmlClient(max_rps=args.max_rps, burst=args.burst)
        found = fetch_list(args.list, limit=args.list_limit, client=lclient)
        if not found:
            print("Ничего не найдено")
            return 1
        if args.list_parse:
            print(f"Найдено {len(found)}, собираю полные карточки…")
            return run([r["kp_id"] for r in found], sections,
                       Path(args.out), **run_kwargs)
        write_brief(found, Path(args.out), ids_only=args.list_ids)
        print(f"Найдено {len(found)} → {args.out}")
        return 0

    if args.external_ids or args.merge:
        if args.merge:
            if not Path(args.merge).exists():
                print("Нет файла:", args.merge)
                return 1
            ids = ids_from_file(args.merge)
        elif args.ids:
            ids = parse_ids(args.ids)
        elif args.ids_file:
            ids = ids_from_file(args.ids_file)
        elif args.from_db:
            ids = ids_from_db(args.from_db, args.limit, args.offset,
                              where=args.where)
        else:
            print("Нужны ID: --ids / --ids-file / --from-db / --merge")
            return 1
        if not ids:
            print("ID не заданы.")
            return 1
        print(f"Внешние ID: {len(ids)} тайтлов, запрос к Wikidata…")
        mapping = fetch_external_ids(ids, batch=args.external_batch,
                                     cache_path=args.external_cache,
                                     verbose=True)
        got = sum(1 for v in mapping.values() if v.get("imdb_id"))
        if args.merge:
            n = merge_external_ids(args.merge, args.out, mapping)
            print(f"Обогащено {n} записей → {args.out}")
        else:
            out = Path(args.out)
            with out.open("w", encoding="utf-8", newline="\n") as f:
                for kp in ids:
                    row = mapping.get(int(kp)) or {
                        "kp_id": int(kp), "wikidata_id": None,
                        "imdb_id": None, "tmdb_movie_id": None,
                        "tmdb_tv_id": None}
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"IMDb найдено: {got}/{len(ids)} → {out}")
        return 0

    if args.catalog:
        cclient = HtmlClient(max_rps=args.max_rps, burst=args.burst)
        genres = [g.strip() for g in (args.genre or "").split(",") if g.strip()]
        need_maps = any(not g.isdigit() for g in genres) or bool(
            args.country and not str(args.country).isdigit())
        maps = dictionary_maps(cclient) if need_maps else None
        found = fetch_catalog(
            genres=genres or None, country=args.country,
            year_from=args.year_from, year_to=args.year_to,
            mpaa=args.mpaa, content_type=args.catalog_type,
            company=args.company, limit=args.catalog_limit,
            client=cclient, maps=maps)
        if not found:
            print("Ничего не найдено")
            return 1
        if args.catalog_parse:
            print(f"Найдено {len(found)}, собираю полные карточки…")
            return run([r["kp_id"] for r in found], sections,
                       Path(args.out), **run_kwargs)
        write_brief(found, Path(args.out), ids_only=args.catalog_ids)
        print(f"Найдено {len(found)} → {args.out}")
        return 0

    if args.random:
        n = max(1, args.random_count)
        db = args.from_db or str(DB_PATH)
        ids: list[int] = []
        if Path(db).exists():
            ids = random_ids_from_db(db, n)
        else:
            rclient = HtmlClient(max_rps=args.max_rps, burst=args.burst)
            pool = fetch_list("top250", client=rclient)
            if pool:
                ids = [r["kp_id"] for r in random.sample(pool, min(n, len(pool)))]
        if not ids:
            print("Не удалось выбрать случайные тайтлы")
            return 1
        print("Случайные:", ", ".join(map(str, ids)))
        return run(ids, sections, Path(args.out), **run_kwargs)

    if args.search:
        sclient = HtmlClient(max_rps=args.max_rps, burst=args.burst)
        found = search_titles(args.search, sort=args.search_sort,
                              limit=args.search_limit, client=sclient)
        if not found:
            print("Ничего не найдено")
            return 1
        if args.search_parse:
            print(f"Найдено {len(found)}, собираю полные карточки…")
            return run([r["kp_id"] for r in found], sections,
                       Path(args.out), **run_kwargs)
        write_brief(found, Path(args.out), ids_only=args.search_ids)
        print(f"Найдено {len(found)} → {args.out}")
        return 0

    if args.ids:
        ids = parse_ids(args.ids)
    elif args.ids_file:
        ids = ids_from_file(args.ids_file)
    else:
        ids = ids_from_db(args.from_db, args.limit, args.offset, where=args.where)

    return run(ids, sections, Path(args.out), **run_kwargs)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    raise SystemExit(main())
