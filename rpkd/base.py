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
ROOT = Path(__file__).resolve().parent.parent  # корень проекта (пакет в rpkd/)
DB_PATH = ROOT / "kp_catalog.sqlite3"      # только для режима SQLite (см. kinopoisk_dump)
RAW_DIR = ROOT / "raw" / "html"
LOG_PATH = ROOT / "logs" / "kinopoisk_dump.log"
BACKUP_DIR = ROOT / "backups"
SYNC_SOURCE = "html"

# ============================================================
#            ОБЩИЕ НАСТРОЙКИ ИНТЕРФЕЙСА (GUI и терминал)
# ============================================================
# Шаблоны скорости. Чем ниже лимиты, тем меньше риск временной блокировки.
SPEED_PRESETS = {
    "Безопасный": {
        "max_rps": 8.0, "min_rps": 2.0, "parallel": 8, "burst": 4,
        "adaptive": True,
        "hint": "Минимальная нагрузка и минимальный риск блокировок.\n"
                "Рекомендуется для первого запуска и для больших объёмов: "
                "уже собранные тайтлы всё равно не перекачиваются.",
    },
    "Сбалансированный": {
        "max_rps": 24.0, "min_rps": 2.0, "parallel": 16, "burst": 8,
        "adaptive": True,
        "hint": "Разумный компромисс между скоростью и нагрузкой на сайт.\n"
                "Подходит, если сайт уже отвечает стабильно.",
    },
    "Быстрый": {
        "max_rps": 96.0, "min_rps": 2.0, "parallel": 48, "burst": 12,
        "adaptive": True,
        "hint": "Максимум, что сайт обычно выдерживает без блокировок.\n"
                "Требует стабильного соединения; лимит сам снижается при 429/403.",
    },
    "Агрессивный": {
        "max_rps": 160.0, "min_rps": 4.0, "parallel": 64, "burst": 16,
        "adaptive": True,
        "hint": "Высокий риск временных блокировок IP.\n"
                "Используйте только если уверены в соединении и готовы к паузам.",
    },
}
DEFAULT_SPEED_PRESET = "Безопасный"

# Понятные названия и пояснения для «сырых» задач (sections).
SECTION_TITLES = {
    "staff": "Съёмочная группа",
    "facts": "Факты",
    "studios": "Студии",
    "box_office": "Сборы и бюджет",
    "videos": "Видео",
    "seasons": "Сезоны и серии",
    "similar": "Похожее",
    "relations": "Связи",
    "stills": "Кадры",
    "awards": "Награды",
    "reviews": "Рецензии",
    "keywords": "Ключевые слова",
    "gallery": "Галерея",
    "persons": "Персоны",
    "watch": "Где смотреть",
}
SECTION_HINTS = {
    "staff": "Актёры, режиссёры, сценаристы, продюсеры и их роли в тайтле.",
    "facts": "Интересные факты о фильме (запрашиваются у Кинопоиска отдельно).",
    "studios": "Компании-производители.",
    "box_office": "Сборы, бюджет и кассовые данные.",
    "videos": "Трейлеры, тизеры и прочие видео.",
    "seasons": "Сезоны и эпизоды (в основном для сериалов).",
    "similar": "Похожие фильмы и сериалы.",
    "relations": "Связи: сиквелы, приквелы, ремейки, спин-оффы.",
    "stills": "Кадры из фильма.",
    "awards": "Награды и номинации.",
    "reviews": "Рецензии пользователей и критиков.",
    "keywords": "Ключевые слова и теги.",
    "gallery": "Галерея изображений: постеры, кадры, логотипы.",
    "persons": "Подробные профили персон и их фильмографии.",
    "watch": "Где смотреть онлайн (стриминговые сервисы).",
}

# ============================================================
#   ОБЩИЕ ВАРИАНТЫ ВЫБОРА (используются и GUI, и терминалом)
# ============================================================
MAX_ID_SCAN = 20_000_000   # верхняя граница перебора для «первых N»

SOURCE_OPTIONS = [
    ("first", "Первые N существующих ID",
     "Взять первые N существующих тайтлов, пропуская несуществующие ID. "
     "Если файл вывода уже есть — продолжит после последнего ID в нём."),
    ("range", "Диапазон ID",
     "Свой диапазон «от»–«до». Для полного прохода укажите большой диапазон."),
    ("custom", "Свой список (вручную или файл)",
     "Перечислите kp_id через запятую или укажите файл (txt / JSONL)."),
    ("search", "Поиск по сайту",
     "Найти тайтлы по названию и собрать их."),
    ("collection", "Подборка Кинопоиска",
     "Готовые подборки: Top-250, популярное, сериалы."),
    ("catalog_filter", "Каталог с фильтрами",
     "Отбор по жанру, стране и годам."),
    ("random", "Случайные тайтлы",
     "Несколько случайных тайтлов из Top-250."),
    ("db", "Из своей базы SQLite (если есть)",
     "Только для случая, когда у вас уже есть база каталога со списком kp_id."),
]
COLLECTION_OPTIONS = [
    ("top250", "Top-250 фильмов", "250 лучших фильмов."),
    ("popular", "Популярное", "Сейчас популярные тайтлы."),
    ("series/top250", "Top-250 сериалов", "250 лучших сериалов."),
]
TRANSPORT_OPTIONS = [
    ("curl", "curl", "HTTP/2 и маскировка под браузер: быстрее и незаметнее."),
    ("requests", "requests", "Обычный HTTP/1.1: проще, но медленнее."),
]
IMPERSONATE_OPTIONS = [
    ("chrome", "Chrome", "Свежий профиль Chrome (по умолчанию)."),
    ("chrome110", "Chrome 110", "Если сайт не принимает новый профиль."),
    ("edge101", "Edge 101", "Профиль браузера Edge."),
    ("firefox", "Firefox", "Профиль Firefox."),
    ("safari", "Safari", "Профиль Safari."),
    ("custom", "Другой профиль…", "Указать имя профиля вручную."),
]
DATA_MODES = [
    ("full", "Полный (все данные)",
     "Карточка и все разделы по каждому тайтлу."),
    ("ids", "Только kp_id (без загрузки страниц)",
     "Быстро: сохраняются только идентификаторы, без запросов к страницам."),
    ("title", "Только название и год",
     "Один запрос на тайтл; сохраняются название и год."),
    ("desc", "Только описание",
     "Один запрос на тайтл; сохраняется описание."),
    ("custom", "Свой набор (разделы и поля)",
     "Выбрать разделы и поля карточки вручную."),
]
# Поля карточки фильма (ключ, подпись).
FILM_FIELD_OPTIONS = [
    ("title_ru", "Название"),
    ("title_original", "Оригинальное название"),
    ("year", "Год"),
    ("description", "Описание"),
    ("short_description", "Краткое описание"),
    ("slogan", "Слоган"),
    ("genres_json", "Жанры"),
    ("countries_json", "Страны"),
    ("duration_minutes", "Длительность"),
    ("age_rating", "Возрастной рейтинг"),
    ("mpaa_rating", "Рейтинг MPAA"),
    ("rating_kp", "Рейтинг Кинопоиска"),
    ("rating_imdb", "Рейтинг IMDb"),
    ("premiere_ru", "Премьера в РФ"),
    ("studios_json", "Студии"),
    ("box_office_json", "Сборы и бюджет"),
    ("poster_url", "Постер"),
    ("backdrop_url", "Фоновое изображение"),
    ("top250_rank", "Место в Top-250"),
]
# Какие ключи записи принадлежат какому разделу (для «своего набора»).
SECTION_KEYS = {
    "staff": ["credits"],
    "facts": ["facts"],
    "seasons": ["seasons", "episodes"],
    "similar": ["similar"],
    "relations": ["similar"],
    "videos": ["videos"],
    "awards": ["awards"],
    "reviews": ["reviews"],
    "keywords": ["keywords"],
    "gallery": ["gallery"],
    "stills": ["images"],
    "persons": ["persons"],
    "watch": ["watch"],
    "studios": [],
    "box_office": [],
}
ALL_SECTION_KEYS = {k for keys in SECTION_KEYS.values() for k in keys}
FORMAT_HINTS = {
    "sqlite": "Одна база SQLite с таблицами.",
    "sql": "SQL-дамп (CREATE + INSERT).",
    "csv": "CSV по папкам.",
    "xlsx": "Excel-книга.",
    "json": "Один JSON-массив.",
    "ndjson": "JSON-строки (по одной на запись).",
    "parquet": "Parquet (колоночный формат).",
}
EXPORT_SUFFIX = {
    "sqlite": ".sqlite3", "sql": ".sql", "json": ".json", "ndjson": ".ndjson",
    "xlsx": ".xlsx", "csv": "", "parquet": "",
}


def make_transform(keep_fields, keep_sections=None):
    """Оставляет выбранные поля карточки и разделы записи."""
    keys = set(keep_fields)
    drop: set[str] = set()
    if keep_sections is not None:
        allowed: set[str] = set()
        for section in keep_sections:
            allowed.update(SECTION_KEYS.get(section, []))
        drop = ALL_SECTION_KEYS - allowed

    def transform(record: dict) -> dict:
        film = record.get("film")
        if isinstance(film, dict):
            record["film"] = {k: v for k, v in film.items() if k in keys}
        for key in drop:
            record.pop(key, None)
        return record
    return transform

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
class StopRequested(RuntimeError):
    """Сбор остановлен пользователем (проверяется между запросами)."""


class BudgetExceeded(RuntimeError):
    pass


class CaptchaHit(RuntimeError):
    pass


# ============================================================
#         HTTP-КЛИЕНТ с token bucket
# ============================================================
def _save_debug(name: str, html: str | None) -> None:
    if not html:
        return
    dbg = ROOT / "logs" / name
    dbg.parent.mkdir(parents=True, exist_ok=True)
    dbg.write_text(html, encoding="utf-8")
def _trivias_text(raw) -> str:
    """Текст факта: снять HTML-теги и сущности (в GraphQL приходят ссылки)."""
    if not raw:
        return ""
    return clean(BeautifulSoup(str(raw), "lxml").get_text(" ", strip=True)) or ""

__all__ = [n for n in list(globals())
           if not n.startswith('__') and n != '__all__']
