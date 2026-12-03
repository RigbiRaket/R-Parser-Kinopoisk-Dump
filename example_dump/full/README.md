# Полный дамп каталога Кинопоиска

Дамп **не хранится в репозитории** из-за размера. Он прикреплён к GitHub Release:

**https://github.com/RigbiRaket/R-Parser-Kinopoisk-Dump/releases/tag/dump-2026-12-03**

## Состав

- **18 таблиц**, **20 068 741** строка, **~717 МБ** в сжатом виде (`.jsonl.gz`).
- По файлу на таблицу: `kp_films.jsonl.gz`, `kp_credits.jsonl.gz`, `kp_facts.jsonl.gz` и т.д.
- `manifest.json` — счётчики строк, размеры и `sha256` каждого файла.
- Источник: `kp_catalog.sqlite3` (4.59 ГБ), дата снимка — **2026-12-03**.
- Ограничение: факты/студии в свежем парсинге недоступны (клиентский GraphQL с
  allowlist), но **в этом дампе они есть** — собраны ранее.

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