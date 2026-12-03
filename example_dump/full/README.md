# Полный дамп каталога Кинопоиска

Дамп **не хранится в репозитории** из-за размера. Он прикреплён к GitHub Release:

**https://github.com/RigbiRaket/R-Parser-Kinopoisk-Dump/releases/tag/dump-2026-12-03**

## Состав

Это снимок **фактической** базы каталога, а не только того, что производит
парсер Кинопоиска.

- **18 таблиц**, **20 068 741** строка, **~717 МБ** в сжатом виде (`.jsonl.gz`).
- По файлу на таблицу: `kp_films.jsonl.gz`, `kp_credits.jsonl.gz`, `kp_facts.jsonl.gz` и т.д.
- `manifest.json` — счётчики строк, размеры и `sha256` каждого файла.
- Источник: `kp_catalog.sqlite3` (4.59 ГБ), дата снимка — **2026-12-03**.

**Важно:** в этой БД есть таблицы, которые парсер Кинопоиска не заполняет:
`anime_relations` (Shikimori), `external_ids`/`id_sources`/`external_id_conflicts`/
`ext_*` (связки с IMDb/TMDB/TVDB/Shikimori), `hidden_titles`/`hide_rules` (ручные
скрытия), `source_pages`/`sync_state`/`import_errors` (служебные журналы).
Схема именно «парсерной» части (7 таблиц + FTS) — в `../schema.sql`.

Факты/студии в свежем парсинге недоступны (клиентский GraphQL с allowlist), но
**в этом дампе они есть** — собраны ранее.

## Как читать

```python
import gzip, json

with gzip.open("kp_films.jsonl.gz", "rt", encoding="utf-8") as f:
    for line in f:
        row = json.loads(line)
        ...
```

Или pandas:

```python
import pandas as pd
df = pd.read_json("kp_films.jsonl.gz", lines=True)
```

Таблицы повторяют схему `kp_catalog.sqlite3` (см. `example_dump/tables/` и
`dev/schema.sql` в основном проекте).