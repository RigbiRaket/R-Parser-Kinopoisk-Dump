# R-Parser-Kinopoisk-Dump

Одностраничный (single-file) парсер каталога **Кинопоиска** (HTML/Apollo, без
официального API) с терминальным меню и выгрузкой **сразу в JSONL**. SQLite для
результата не используется — только как необязательный источник ID.

> **Лицензия:** PolyForm Noncommercial 1.0.0 — см. [`license.md`](license.md).

---

## Что собирает

| Раздел JSONL | Что внутри |
|---|---|
| `film` | карточка: название, год, описание, рейтинги, жанры, страны, постер, трейлер, премьеры, сборы, возраст |
| `credits` | актёры и съёмочная группа |
| `seasons` / `episodes` | сезоны и серии |
| `similar` | похожие и «связанные» (сиквелы/приквелы/ремейки) |
| `images` | постер, фон, кадры |
| `facts` | факты и киноляпы (GraphQL сайта, без API) |
| `studios` | студии: производство, спецэффекты, дубляж, прокат (в `film.studios_json`) |
| `awards` | награды и номинации (`award`, `year`, `nomination`, `win`) |
| `reviews` | рецензии (`author`, `title`, `text`, `date`, `type`), `--reviews-limit` |

## Установка

```bash
python -m pip install -r requirements.txt
```

Python 3.11+ (проверено на 3.14).

## Запуск

### Интерактивное меню (цифрами)

```bash
python kinopoisk_dump.py
```

Меню спрашивает: **что собирать** (всё / карточка / +люди / +серии / +связи /
+факты / +изображения / свой набор), **откуда ID** (вручную / файл / SQLite),
файл вывода, скорость, параллельность, разбивку на части.

### Командная строка

```bash
python kinopoisk_dump.py --ids 435,1448 -o out.jsonl -v
python kinopoisk_dump.py --from-db kp_catalog.sqlite3 --limit 100 -o sample.jsonl
python kinopoisk_dump.py --ids-file ids.txt --sections staff -o out.jsonl --shard-lines 10000
```

Флаги: `--sections all|none|staff,seasons,...`, `--shard-lines N`, `--max-rps`,
`--parallel`, `--resume`, `--verbose`, `--facts-source graphql|html|none`,
`--reviews-limit N` (0 — не собирать).

## Формат JSONL

Одна строка = один тайтл:

```json
{
  "kp_id": 435,
  "not_found": false,
  "is_series": false,
  "content_type": "film",
  "fetched_at": "2026-12-03T12:00:00Z",
  "apollo_strategy": "full_dict",
  "apollo_flags": {"facts_total": 20, "related_movies_total": 35},
  "film": {"title_ru": "Зеленая миля", "year": 1999, "rating_kp": 9.08},
  "credits": [{"role_type": "actor", "name": "Том Хэнкс", "character_name": null}],
  "seasons": [],
  "episodes": [],
  "similar": [{"similar_kp_id": 333, "relation": "sequel"}],
  "facts": null,
  "images": [{"image_type": "poster", "url": "https://..."}]
}
```

## Пример данных (`example_dump/`)

| Путь | Что это |
|---|---|
| `example_dump/sample_100/kinopoisk_sample.jsonl` | 100 первых тайтлов каталога (kp_id 298–398), полный проход парсером |
| `example_dump/tables/*.jsonl` | по 50 строк **только тех 7 таблиц**, которые заполняет парсер Кинопоиска |
| `example_dump/schema.sql` | схема «возможной БД»: 7 таблиц + FTS-индекс, без внешних/служебных таблиц |
| `example_dump/full/` | манифест и ссылка на полный дамп (Release) |

**Дата примера:** 2026-12-03.
**Итог sample_100:** 100/100 валидных JSON, 0 ошибок; карточка/люди/постеры/
**факты**/**студии** 100, трейлер 98, связи 62, сборы 99.

### Что НЕ производит этот парсер

- `anime_relations` — заполняется **Shikimori** (`shikimori_relations_fill.py`), не Кинопоиском.
- `external_ids`, `id_sources`, `external_id_conflicts`, `ext_*` — связки с IMDb/TMDB/TVDB/Shikimori (другие скрипты).
- `hidden_titles`, `hide_rules` — ручные скрытия.
- `source_pages`, `sync_state`, `import_errors` — служебные журналы обхода.

Поэтому в `schema.sql` и `example_dump/tables/` их нет.

### Полный дамп (в Release)

Полный дамп **только тех 7 таблиц, которые производит парсер** (18 157 057 строк,
~693 МБ в `.jsonl.gz`) — в GitHub Release:
https://github.com/RigbiRaket/R-Parser-Kinopoisk-Dump/releases/tag/dump-2026-12-03
Там же `manifest.json` (счётчики, размеры, sha256) и `schema.sql`.
Внешние/служебные таблицы в дамп не входят. В репозиторий он не коммитится.

## Структура

```
kinopoisk_dump.py   # парсер + терминальное меню + JSONL (один файл)
requirements.txt
license.md
example_dump/       # примеры: sample_100, tables, schema.sql, full/
```

## Факты (GraphQL)

Факты и киноляпы не приходят в HTML — сайт догружает их запросом `FilmTrivias` к
`graphql.kinopoisk.ru`. Парсер отправляет **тот же запрос, что и сайт** (с
заголовками `service-id: 25`, `x-preferred-language: ru`), пагинирует по 30 и
чистит HTML из текста. API не нужен. Отключить/переключить:
`--facts-source none|html|graphql`.

## Студии

Собираются с серверной страницы `/film/{id}/studio/` (старый HTML): производство,
спецэффекты, дубляж, прокат. Результат — `film.studios_json` (список названий).

## Ограничения

- Возможны капча/бот-защита: скрипт делает прогрев сессии и уважает `--max-rps`.
- Неофициальный парсер; структура сайта может меняться.

## Лицензия

PolyForm Noncommercial License 1.0.0 — [`license.md`](license.md).