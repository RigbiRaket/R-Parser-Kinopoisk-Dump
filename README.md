# R-Parser-Kinopoisk-Dump

Парсер каталога **Кинопоиска** (HTML/GraphQL без официального API) с терминальным
интерфейсом и выгрузкой в **JSONL**. Плюс примеры данных: лёгкий срез каталога
и полный дамп.

> **Лицензия:** PolyForm Noncommercial 1.0.0 — см. [`license.md`](license.md).
> Коммерческое использование запрещено.

---

## Что собирает

| Раздел | Что внутри | Статус |
|---|---|---|
| `film` | карточка: название, год, описание, рейтинги, жанры, страны, постер, трейлер, премьеры, сборы, возраст | ✅ |
| `credits` | актёры и съёмочная группа (роль, имя, персонаж) | ✅ |
| `seasons` / `episodes` | сезоны и серии (названия, даты, длительность) | ✅ |
| `similar` | похожие и «связанные» (сиквелы/приквелы/ремейки) | ✅ |
| `images` | постер, фон, кадры | ✅ |
| `facts` | факты и киноляпы | ⚠️ см. «Ограничения» |
| `studios` | студии | ⚠️ см. «Ограничения» |

## Установка

```bash
python -m pip install -r requirements.txt
```

Нужен Python 3.11+ (проверено на 3.14).

## Использование

### Интерактивное меню (цифрами)

```bash
python rpdump.py
```

Меню спрашивает:
1. **Что собирать** — всё / только карточка / +люди / +серии / +связи / +факты /
   +изображения / свой набор разделов.
2. **Откуда ID** — вручную, из файла (по строке или JSONL с `kp_id`), или из
   SQLite-каталога (первые N).
3. Файл вывода, скорость, параллельность, разбивка на части.

### Из командной строки

```bash
# один/несколько id
python rpdump.py --ids 435,1448 -o out.jsonl -v

# первые 100 тайтлов из каталога
python rpdump.py --from-db kp_catalog.sqlite3 --limit 100 -o sample.jsonl

# только карточка + люди, с разбивкой по 10 000 строк
python rpdump.py --ids-file ids.txt --sections staff -o out.jsonl --shard-lines 10000

# всё, с ограничением скорости
python rpdump.py --from-db kp_catalog.sqlite3 --limit 1000 -o big.jsonl --max-rps 6
```

Полезные флаги: `--sections all|none|staff,seasons,...`, `--shard-lines N`,
`--max-rps`, `--parallel`, `--resume`, `--verbose`.

## Формат вывода (JSONL)

Одна строка = один тайтл. Пример структуры:

```json
{
  "kp_id": 435,
  "not_found": false,
  "is_series": false,
  "content_type": "film",
  "fetched_at": "2026-12-03T12:00:00Z",
  "apollo_strategy": "full_dict",
  "apollo_flags": {"facts_total": 20, "related_movies_total": 35},
  "film": {"title_ru": "Зеленая миля", "year": 1999, "rating_kp": 9.08, "...": "..."},
  "credits": [{"role_type": "actor", "name": "Том Хэнкс", "character_name": null}],
  "seasons": [],
  "episodes": [],
  "similar": [{"similar_kp_id": 333, "relation": "sequel"}],
  "facts": null,
  "images": [{"image_type": "poster", "url": "https://..."}]
}
```

`facts` = `null`, если раздел не запрашивался, или `[]`, если запрашивался и пуст.

## Пример данных (`example_dump/`)

| Путь | Что это |
|---|---|
| `example_dump/sample_100/kinopoisk_sample.jsonl` | **100 первых тайтлов** каталога, полный проход парсером |
| `example_dump/tables/*.jsonl` | по 50 строк каждой таблицы каталога (лёгкий срез) |
| `example_dump/tables/manifest.json` | счётчики/размеры/sha256 среза |

**Дата примера:** 2026-12-03.
**Что парсилось:** первые 100 тайтлов по возрастанию `kp_id` (диапазон 298–398 —
меньших id в каталоге нет).
**Итог:** 100/100 валидных JSON, 0 ошибок. Наполнение: карточка 100, люди 100,
постеры/изображения 100, трейлер 98, связи 62, сборы 99.
**Ограничение:** факты и студии в этой версии сайта недоступны (см. ниже).

Полный дамп каталога (18 таблиц, 20 068 741 строка, ~717 МБ в `.jsonl.gz`) —
в **GitHub Releases**: https://github.com/RigbiRaket/R-Parser-Kinopoisk-Dump/releases/tag/dump-2026-12-03
Файлы: `<table>.jsonl.gz` + `manifest.json` (счётчики, размеры, sha256).
В репозиторий он не коммитится из-за размера.

## Структура

```
kinopoisk_parser.py   # движок: HTML/Apollo-парсинг и HTTP-клиент
rpdump.py             # терминальное меню + JSONL-вывод
export_db.py          # экспорт SQLite-каталога в JSONL
requirements.txt
license.md
example_dump/         # примеры данных
```

## Ограничения

- **Факты (`facts`) и студии (`studios`)** Кинопоиск теперь отдаёт только
  клиентским GraphQL-запросом (`FilmTrivias`), а сервер принимает лишь запросы
  из своего allowlist. Поэтому в свежем парсинге этих разделов нет. В полном
  дампе БД они сохранены (собраны ранее).
- Сайт может включать капчу/бот-защиту: скрипт делает прогрев сессии и
  уважает `--max-rps`, но при массовом парсинге возможны блокировки.
- Это неофициальный парсер; структура сайта может меняться.

## Лицензия

PolyForm Noncommercial License 1.0.0. См. [`license.md`](license.md).