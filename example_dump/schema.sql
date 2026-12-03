-- R-Parser-Kinopoisk-Dump — схема «возможной БД» (только Кинопоиск).
-- Заполняется данными парсера: карточка, люди, сезоны/серии, изображения,
-- факты, похожие. Внешние/служебные таблицы (anime_relations, external_ids,
-- hidden_titles и т.п.) сюда не входят — их заполняют другие источники.

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE kp_films (
    kp_id                 INTEGER PRIMARY KEY,
    content_type          TEXT NOT NULL DEFAULT 'unknown'
                          CHECK (content_type IN ('film', 'series', 'unknown')),

    title_ru              TEXT,
    title_original        TEXT,
    title_alternative_json TEXT,
    title_key             TEXT,
    title_key_original    TEXT,

    year                  INTEGER,
    description           TEXT,
    short_description     TEXT,
    slogan                TEXT,

    -- v3: английское описание (TMDB en-US). Русское остаётся в description;
    -- заполняется только когда пусто, Кинопоиск не перезаписывается.
    description_en        TEXT,

    rating_kp             REAL,
    rating_kp_count       INTEGER,
    rating_imdb           REAL,
    rating_imdb_count     INTEGER,

    duration_minutes      INTEGER,
    age_rating            TEXT,

    premiere_world        TEXT,
    premiere_ru           TEXT,
    premiere_digital      TEXT,
    status                TEXT NOT NULL DEFAULT 'unknown'
                          CHECK (status IN ('released', 'upcoming', 'unknown')),
    is_released           INTEGER
                          CHECK (is_released IN (0, 1) OR is_released IS NULL),

    poster_url            TEXT,
    backdrop_url          TEXT,
    trailer_url           TEXT,

    seasons_count         INTEGER,
    episodes_count        INTEGER,

    genres_json           TEXT,
    countries_json        TEXT,
    studios_json          TEXT,
    box_office_json       TEXT,

    source_url            TEXT,
    source_stage          TEXT
                          CHECK (source_stage IN ('sitemap', 'list', 'detail', 'manual')
                                 OR source_stage IS NULL),
    scraped_at            TEXT,

    detail_status         TEXT NOT NULL DEFAULT 'pending'
                          CHECK (detail_status IN ('pending', 'ok', 'error', 'skip')),
    raw_path              TEXT,
    raw_sha256            TEXT,
    data_version          INTEGER NOT NULL DEFAULT 1,

    created_at            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),

    -- v2: кто дал каноническую запись. У синтетических медиа без Кинопоиска
    -- kp_id >= 2000000000 и media_source != 'kinopoisk'.
    media_source          TEXT NOT NULL DEFAULT 'kinopoisk'
                          CHECK (media_source IN ('kinopoisk', 'tmdb',
                                                  'anilist', 'shikimori',
                                                  'manual'))
);

CREATE TABLE kp_credits (
    credit_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    kp_id           INTEGER NOT NULL
                    REFERENCES kp_films(kp_id) ON DELETE CASCADE,
    role_type       TEXT NOT NULL
                    CHECK (role_type IN (
                        'actor', 'director', 'writer', 'producer',
                        'composer', 'operator', 'artist', 'editor',
                        'voice', 'other'
                    )),
    name            TEXT NOT NULL,
    character_name  TEXT,
    order_no        INTEGER,
    source          TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE kp_seasons (
    season_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    kp_id           INTEGER NOT NULL
                    REFERENCES kp_films(kp_id) ON DELETE CASCADE,
    season_number   INTEGER NOT NULL,
    title           TEXT,
    year            INTEGER,
    episodes_count  INTEGER,
    description     TEXT,
    source          TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (kp_id, season_number)
);

CREATE TABLE kp_episodes (
    episode_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    kp_id             INTEGER NOT NULL
                      REFERENCES kp_films(kp_id) ON DELETE CASCADE,
    season_number     INTEGER NOT NULL,
    episode_number    INTEGER NOT NULL,
    title             TEXT,
    release_date      TEXT,
    duration_minutes  INTEGER,
    description       TEXT,
    image_url         TEXT,
    source            TEXT,
    created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (kp_id, season_number, episode_number)
);

CREATE TABLE kp_images (
    image_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    kp_id         INTEGER NOT NULL
                  REFERENCES kp_films(kp_id) ON DELETE CASCADE,
    image_type    TEXT NOT NULL
                  CHECK (image_type IN ('poster', 'backdrop', 'still', 'logo', 'other')),
    url           TEXT NOT NULL,
    width         INTEGER,
    height        INTEGER,
    language      TEXT,
    order_no      INTEGER,
    source        TEXT,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE kp_facts (
    fact_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    kp_id       INTEGER NOT NULL
                REFERENCES kp_films(kp_id) ON DELETE CASCADE,
    text        TEXT NOT NULL,
    type        TEXT,
    spoiler     INTEGER NOT NULL DEFAULT 0
                CHECK (spoiler IN (0, 1)),
    order_no    INTEGER,
    source      TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE kp_similar (
    kp_id          INTEGER NOT NULL
                   REFERENCES kp_films(kp_id) ON DELETE CASCADE,
    similar_kp_id  INTEGER NOT NULL,
    relation       TEXT NOT NULL DEFAULT 'similar',
    order_no       INTEGER,
    source         TEXT,
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (kp_id, similar_kp_id, relation)
);

CREATE VIRTUAL TABLE kp_films_fts USING fts5(
    title_ru,
    title_original,
    content='kp_films',
    content_rowid='kp_id',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE INDEX idx_kp_films_title_key
    ON kp_films(title_key);

CREATE INDEX idx_kp_films_title_key_original
    ON kp_films(title_key_original);

CREATE INDEX idx_kp_films_year
    ON kp_films(year);

CREATE INDEX idx_kp_films_type_status
    ON kp_films(content_type, status);

CREATE INDEX idx_kp_films_detail_status
    ON kp_films(detail_status);

CREATE INDEX idx_kp_films_rating
    ON kp_films(rating_kp);

CREATE INDEX idx_kp_credits_kp_role
    ON kp_credits(kp_id, role_type, order_no);

CREATE INDEX idx_kp_credits_name
    ON kp_credits(name);

CREATE UNIQUE INDEX uq_kp_credits_film_role_name_character
    ON kp_credits(kp_id, role_type, name, COALESCE(character_name, ''));

CREATE INDEX idx_kp_seasons_kp
    ON kp_seasons(kp_id, season_number);

CREATE INDEX idx_kp_episodes_kp
    ON kp_episodes(kp_id, season_number, episode_number);

CREATE INDEX idx_kp_images_kp_type
    ON kp_images(kp_id, image_type, order_no);

CREATE INDEX idx_kp_facts_kp
    ON kp_facts(kp_id, order_no);

CREATE INDEX idx_kp_similar_similar
    ON kp_similar(similar_kp_id);
