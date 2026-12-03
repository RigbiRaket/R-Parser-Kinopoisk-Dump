# Полный дамп данных парсера

Дамп **не хранится в репозитории** из-за размера. Он прикреплён к GitHub Release:

**https://github.com/RigbiRaket/R-Parser-Kinopoisk-Dump/releases/tag/dump-2026-12-03**

## Состав

- **7 таблиц**, которые производит парсер Кинопоиска:
  `kp_films`, `kp_credits`, `kp_seasons`, `kp_episodes`, `kp_images`,
  `kp_facts`, `kp_similar`.
- **18 157 057** строк, **~693 МБ** в сжатом виде (`.jsonl.gz`).
- По файлу на таблицу: `kp_films.jsonl.gz`, `kp_credits.jsonl.gz`, `kp_facts.jsonl.gz` и т.д.
- `manifest.json` — счётчики строк, размеры и `sha256` каждого файла.
- `schema.sql` — схема этой БД (7 таблиц + FTS).
- Источник: `kp_catalog.sqlite3`, дата снимка — **2026-12-03**.

Внешние/служебные таблицы **не включены**: `anime_relations` (Shikimori),
`external_ids`/`id_sources`/`external_id_conflicts`/`ext_*` (связки с
IMDb/TMDB/TVDB/Shikimori), `hidden_titles`/`hide_rules` (ручные скрытия),
`source_pages`/`sync_state`/`import_errors` (служебные журналы). Их заполняют
другие источники/скрипты, парсер Кинопоиска их не производит.

Факты теперь собираются парсером через GraphQL сайта; студии — пока нет.
В этом дампе есть и факты, и студии (собраны ранее).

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