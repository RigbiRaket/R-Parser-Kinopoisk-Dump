# R-Parser-Kinopoisk-Dump

Парсер каталога **Кинопоиска** (HTML/Apollo, без официального API) с **GUI**
(Qt/PySide6) и терминальным мастером. Пишет **JSONL**, а `export.py` раскладывает
его в SQLite/CSV/Excel/JSON/Parquet. Код — в пакете `rpkd/`, точки входа:
`gui.py` (GUI) и `kinopoisk_dump.py` (терминал). SQLite используется как
необязательный источник ID и как один из форматов экспорта.

> **Лицензия:** PolyForm Noncommercial 1.0.0 — см. [`license.md`](license.md).

---

## Что собирает

| Раздел JSONL | Что внутри |
|---|---|
| `film` | карточка: название, год, описание, рейтинги (**в т.ч. критиков**), жанры, страны, постер, трейлер, премьеры, сборы, возраст, **MPAA, место в Топ-250, IMDb/КП, счётчики** |
| `credits` | актёры и съёмочная группа (`person_id` для связи с персонами) |
| `seasons` / `episodes` | сезоны и серии |
| `similar` | похожие и «связанные» (сиквелы/приквелы/ремейки) |
| `images` | постер, фон, кадры |
| `facts` | факты и киноляпы (GraphQL сайта, без API) |
| `studios` | студии: производство, спецэффекты, дубляж, прокат (в `film.studios_json`) |
| `awards` | награды и номинации (`award`, `year`, `nomination`, `win`) |
| `reviews` | рецензии (`author`, `title`, `text`, `date`, `type`), `--reviews-limit` |
| `keywords` | ключевые слова (`keyword`, `keyword_id`) — до нескольких сотен на тайтл |
| `videos` | все видео (`video_id`, `title`, `type`, `url`, `embed_url`) |
| `gallery` | картинки всех типов (`image_type`, `picture_id`, `url`, `width`, `height`) |
| `releases` | релизы носителей (`type`, `date`, `releaser_ids`) |
| `persons` | профили персон (`person_id`): рост, дата/место рождения, профессии, **фильмография** и награды |
| `watch` | где смотреть: сервисы, прямые ссылки, логотипы |
| `audience` | аудитория по странам (`country`, `count`) из Apollo-карточки |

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

Меню — пошаговый **мастер** с той же логикой, что и GUI:
- **что делаем** — сбор / внешние ID / экспорт;
- **какие тайтлы** — «Первые N существующих ID» (по умолчанию), диапазон
  «от–до», свой список/файл, поиск, подборка, каталог с фильтрами, случайные;
  своя база SQLite — в конце списка, как исключение;
- **что сохранять** — «Полный», «Только kp_id», «Только название и год»,
  «Только описание» или «Свой набор» (выбор разделов и полей карточки);
- **вывод** — папка и имя файла, шардинг, gzip;
- **скорость** — шаблоны «Безопасный/Сбалансированный/Быстрый/Агрессивный»
  с пояснениями (по умолчанию самый безопасный), затем тонкая настройка;
- **лимиты** — персоны, галерея, рецензии, кэш, GraphQL.

Перед запуском показывает сводку и спрашивает подтверждение. **Ctrl+C** —
остановка с сохранением прогресса (аналог кнопки «Стоп» в GUI). Логика выбора
вынесена в `rpkd/base.py` и **общая для терминала и GUI**.

**Продолжение включено всегда**: если файл вывода уже существует, мастер
допишет только недостающие тайтлы — уже собранное не перекачивается и не
теряется. Чтобы начать с нуля, ответьте «да» на вопрос «Начать заново».

Во время сбора — **живое табло**: прогресс-бар, скорость, счётчики
429/403/блокировок и текущая стадия каждого тайтла (`карточка → факты →
награды → рецензии → … → персоны`). Отключается флагом `--no-status`
(по умолчанию — авто: табло в терминале, построчная печать в pipe/файл).

### Графический интерфейс (GUI)

```bash
pip install PySide6           # один раз
python gui.py                 # или: python kinopoisk_dump.py --gui
```

Светлый **адаптивный** интерфейс на **Qt (PySide6)**:
- **Какие тайтлы собирать** — список способов: **«Первые N существующих ID»**
  (указать, например, 100 — соберёт первые 100 реально существующих тайтлов,
  пропуская пустые ID; если файл вывода уже есть — продолжит после последнего
  ID в нём), диапазон «от–до», свой список/файл, поиск, подборка, каталог с
  фильтрами, случайные. Своя база SQLite — в конце списка, как исключение
  (путь не подставляется).
- **Разделы и поля данных** — режимы «Полный», «Только kp_id», «Только название
  и год», «Только описание» и «Свой набор» (галочки по разделам и по полям
  карточки; невыбранное вырезается из записи).
- **Скорость** — список шаблонов с описанием (по умолчанию самый безопасный),
  затем поля; транспорт и профиль браузера — тоже с подсказками.
- **Вывод** — папка и имя файла отдельно; уровень gzip показывается только при
  включённом сжатии.
- **Панель статуса** можно **тянуть за разделитель** (или свернуть кликом по
  заголовку — остаётся тонкая строка). Окно лога тоже растягивается —
  разделитель между списком тайтлов и логом. Каждый тайтл **раскрывается**: видно
  список этапов (✓ пройден, ▶ текущий, · впереди), текущую стадию и `k/N`,
  плюс живой счётчик записанных параметров, прогресс и лог. Завершённые тайтлы
  из списка убираются. Кнопка «Стоп» прерывает сбор за ~1–2 с.

Продолжение сбора включено всегда: если файл вывода уже есть, собранные
тайтлы не скачиваются повторно. Хотите начать заново — удалите файл вручную.

Терминальный мастер (`rpkd/tui.py`) и GUI (`gui.py`) — отдельные файлы.

### Надёжность: антибот и продолжение

- **SSO-редирект Яндекс** (`sso.passport.yandex.ru/push?retpath=…`) больше не
  считается фатальной ошибкой: клиент **не сбрасывает сессию** (SSO выставляет
  нужные cookies), ждёт и повторяет запрос по исходному адресу (до 8 раз) —
  обычно страница после этого открывается.
- **Ошибки НЕ попадают в дамп.** Рядом с файлом вывода ведётся компактный
  прогресс `<файл>.progress` со строками `kp_id ok|skip|fail`. В самом дампе
  только успешные записи (и `not_found`, если не включён «Пропускать
  ненайденные»). Ошибочные тайтлы `fail` **повторяются** при следующем запуске.
- **Частичные данные сохраняются** в `<файл>.partial.jsonl` (та же папка): если
  тайтл оборвался на середине (антибот/таймаут), уже собранные разделы пишутся
  туда, а при повторной сборке **подмешиваются** в итоговую запись (пустые поля
  добираются из частичной). Так ничего не теряется.
- **Быстрое продолжение.** При `--resume` читается маленький прогресс-файл, а не
  весь дамп: уже собранное (`ok`) и пропущенное (`skip`) пропускаются, ошибки и
  незаполненные ID добираются.
- Режим **«Первые N существующих»** — «чтобы в файле стало N успешных тайтлов
  всего»: если что-то уже собрано, доберётся только остаток.

### Командная строка

```bash
python kinopoisk_dump.py --ids 435,1448 -o out.jsonl -v
python kinopoisk_dump.py --from-db kp_catalog.sqlite3 --limit 100 -o sample.jsonl
python kinopoisk_dump.py --ids-file ids.txt --sections staff -o out.jsonl --shard-lines 10000
python kinopoisk_dump.py --search "матрица" -o search.jsonl
python kinopoisk_dump.py --search "друзья" --search-ids -o ids.txt
python kinopoisk_dump.py --search "матрица" --search-limit 5 --search-parse -o out.jsonl
python kinopoisk_dump.py --list top250 -o top250.jsonl
python kinopoisk_dump.py --list popular --list-ids -o ids.txt
python kinopoisk_dump.py --dictionaries -o dictionaries.jsonl
python kinopoisk_dump.py --random --random-count 3 -o random.jsonl
python kinopoisk_dump.py --catalog --genre "боевик" --country "США" --year-from 2000 --year-to 2010 -o catalog.jsonl
python kinopoisk_dump.py --catalog --genre 3 --catalog-type film --catalog-ids -o ids.txt
python kinopoisk_dump.py --external-ids --ids 301,333 -o external_ids.jsonl
python kinopoisk_dump.py --external-ids --from-db kp_catalog.sqlite3 --limit 1000 -o external_ids.jsonl
python kinopoisk_dump.py --merge dump.jsonl -o dump_ext.jsonl
```

Флаги: `--sections all|none|staff,seasons,images,facts,studios,awards,reviews,keywords,videos,gallery,persons,watch,...`,
`--shard-lines N`, `--gzip`, `--gzip-level 0-9`, `--max-rps N` (потолок, по умолчанию 96), `--min-rps N`,
`--adaptive`/`--no-adaptive` (AIMD), `--gql-rps N` (лимит GraphQL, 0 — выкл),
`--transport curl|requests` (curl — HTTP/2 + имперсонация, по умолчанию),
`--impersonate chrome`, `--parallel`, `--resume`/`--overwrite` (по умолчанию продолжает существующий файл; `--overwrite` — стереть и начать заново), `--verbose`,
`--gui` (графический интерфейс), `--status/--no-status` (живое табло),
`--person-cache PATH`, `--person-cache-ttl N`, `--person-cache-enabled/--no-person-cache`,
`--facts-source graphql|html|none`, `--reviews-limit N` (0 — не собирать),
`--gallery-pages N` (0 — все страницы каждого типа),
`--persons-limit N` (0 — все персоны из титров),
`--filmography-full`, `--filmography-pages N` (0 — все).
Режимы: `--search`, `--list`, `--dictionaries`, `--random`, `--catalog`,
`--external-ids` (см. ниже).

**Скорость.** Тайтлы обрабатываются параллельно (`--parallel`, по умолчанию 48).
Лимит запросов — `--max-rps` (по умолчанию 96). Adaptive AIMD (`--adaptive`,
включён) стартует сразу с потолка и откатывается (×0.6) при 429/403/антиботе,
затем возвращается (+0.5 за 20 успехов, не ниже `--min-rps`). Профили персон
кэшируются (`--person-cache`, `--person-cache-ttl`, `--person-cache-enabled`).

Замер на 50 тайтлах (данные идентичны): последовательно 781 с → **~37 с (~21×)**
при дефолтах (96 rps / 48 воркеров), 429/403: 0. Транспорт по умолчанию —
`curl` (`curl_cffi`: HTTP/2 + имперсонация браузера), ~+5% к скорости; если
пакета нет — автоматический откат на `requests`. Фактический потолок ~25 rps:
выше не растёт — ограничивает латентность при большой конкурентности, а не сайт.
Опционально `--gql-rps N` сглаживает GraphQL (по умолчанию выключено).

### Поиск тайтлов

Режим `--search "строка"` ищет тайтлы на самом сайте Кинопоиска (страница
`/s/type/film/list/...`) — без сторонних API. Выдаёт краткие карточки в JSONL:
`kp_id`, `content_type`, `title_ru`, `title_original`, `year`, `year_end`,
`rating_kp`, `rating_kp_count`, `duration_minutes`, `countries`, `genres`,
`directors`, `actors`, `poster_url`, `url`.

- `--search-sort relevant|name|rating|year` — сортировка;
- `--search-limit N` — сколько результатов брать (0 — все страницы);
- `--search-ids` — вывести только `kp_id` (по одному в строке);
- `--search-parse` — сразу собрать полные карточки найденных тайтлов.

В интерактивном меню поиск доступен как пункт **«4. Поиск по названию»**.

### Подборки, справочники, random

- `--list NAME` — подборка с `/lists/...`: `top250`, `popular`, `series/top250`
  и любые другие пути (`--list movies/top250`).
  Флаги: `--list-limit N`, `--list-ids` (только `kp_id`), `--list-parse`
  (сразу полный сбор).
- `--dictionaries` — справочники с формы расширенного поиска `/s/`:
  жанры, страны, годы, MPAA, типы контента (JSONL: `dict_type`, `id`, `name`).
- `--random` — случайные тайтлы: из БД (`--from-db`) или, если БД нет, из Top-250.
  `--random-count N` (по умолчанию 1).

### Каталог с фильтрами

`--catalog` + фильтры (форма `/s/` → `/index.php?result=adv`):

- `--genre "боевик"` — жанры: id или названия через запятую;
- `--country "США"` — страна: id или название;
- `--year-from 2000`, `--year-to 2010`;
- `--mpaa R`, `--catalog-type film|series`, `--company ID`.

Названия жанров/стран автоматически переводятся в id через справочники `/s/`.
Лимит: `--catalog-limit N` (по умолчанию 100, `0` — все). Вывод:
`--catalog-ids` (только `kp_id`), `--catalog-parse` (сразу полный сбор).

### Внешние ID (IMDb / TMDB)

На Кинопоиске внешних ID нет, поэтому берём их из **Wikidata** (открытые данные
CC0, без ключа): свойство `P2603` (Kinopoisk film ID) → `P345` (IMDb),
`P4947` (TMDB movie), `P4983` (TMDB TV).

```bash
python kinopoisk_dump.py --external-ids --ids 301,333 -o external_ids.jsonl
python kinopoisk_dump.py --external-ids --from-db kp_catalog.sqlite3 --limit 1000 -o external_ids.jsonl
python kinopoisk_dump.py --merge dump.jsonl -o dump_ext.jsonl
```

Выход JSONL: `kp_id`, `wikidata_id`, `imdb_id`, `tmdb_movie_id`, `tmdb_tv_id`.

- `--external-batch N` — ID на один запрос (по умолчанию 50);
- `--external-cache PATH` — кэш, чтобы не запрашивать повторно;
- `--merge dump.jsonl` — дописать `external_ids` в существующий дамп.

Покрытие на тесте — **9 из 10** (IMDb); недостающие остаются `null`.

## Сжатие

Вывод можно сжимать: `--gzip` (`--gzip-level 0-9`, по умолчанию 6). Файлы —
`*.jsonl.gz` (шарды тоже: `*.partNNN.jsonl.gz`). JSON-текст сжимается примерно
в 8–10 раз; `--resume` работает и с gz.

## Экспорт в другие форматы (`export.py`)

Парсер пишет JSONL, а `export.py` превращает его в другие форматы (читает и
`*.jsonl`, и `*.jsonl.gz`, и сразу все шарды по маске/папке):

| Формат | Что получается |
|---|---|
| `sqlite` | нормализованная БД `.sqlite3` (16 таблиц: films, credits, seasons, episodes, similar, facts, images, awards, reviews, keywords, videos, gallery, persons, watch, audience, releases) |
| `sql` | SQL-дамп `.sql` для SQLite/MySQL/PostgreSQL (без драйверов) |
| `csv` | папка, по файлу на таблицу |
| `xlsx` | Excel `.xlsx` (свой writer, без сторонних библиотек) |
| `json` | JSON-массив |
| `ndjson` | как есть |
| `parquet` | если установлен `pyarrow` |

```bash
python export.py --input "dump/*.jsonl.gz" --format sqlite -o dump/kinopoisk.sqlite3
python export.py --input dump/ --format csv -o dump/csv
python export.py --input "dump/*.jsonl" --format xlsx -o dump/kinopoisk.xlsx --limit 100000
python export.py            # интерактивное меню
```

В GUI («Экспорт») выбирается **готовый файл** (не папка): выходная папка
подставляется та же, имя — `<имя>_export.<расширение>`; рядом показывается
**примерный размер и время** преобразования. Если входной файл не найден —
экспорт не запускается. По завершении печатается фактический размер и время.

## Сборка `.exe`

```bash
pip install pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed \
  --name "RParser-Kinopoisk-Dump" --icon "assets/icon.ico" \
  --add-data "assets;assets" --collect-all curl_cffi \
  --hidden-import export gui.py
# результат: dist/RParser-Kinopoisk-Dump.exe
```

Логотип программы — чёрная буква **R** (`assets/icon.png`, `assets/icon.ico`).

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
  "film": {
    "title_ru": "Зеленая миля", "year": 1999,
    "rating_kp": 9.08, "rating_imdb": 8.6,
    "mpaa_rating": "R", "top250_rank": 4,
    "audience_count": 33, "images_total": 421
  },
  "credits": [{"role_type": "actor", "name": "Том Хэнкс", "character_name": null, "person_id": 6246}],
  "seasons": [],
  "episodes": [],
  "similar": [{"similar_kp_id": 333, "relation": "sequel"}],
  "facts": null,
  "images": [{"image_type": "poster", "url": "https://..."}],
  "awards": [{"award": "Сатурн", "year": 2000, "nomination": "Лучший фильм", "win": true}],
  "reviews": [{"author": "...", "title": "...", "text": "...", "date": "...", "type": "positive"}],
  "keywords": [{"keyword": "виртуальная реальность", "keyword_id": 1234, "order_no": 1}],
  "videos": [{"video_id": 41450, "title": "Трейлер", "type": "trailer", "url": "https://..."}],
  "gallery": [{"image_type": "posters", "picture_id": 3760309, "url": "https://.../orig", "width": 400, "height": 600, "order_no": 1}],
  "releases": [{"type": "BLURAY", "date": "2009-01-27", "releaser_ids": [5], "order_no": 1}],
  "persons": [{"person_id": 7836, "name": "Киану Ривз", "birth_date": "1964-09-02", "filmography": [{"kp_id": 301, "title_ru": "Матрица", "role": "ACTOR"}]}],
  "watch": {"services": [{"service": "Okko", "url": "https://okko.tv/...", "logo_url": "https://..."}], "tickets_purchasable": false},
  "audience": [{"country": "США", "count": 13600000, "order_no": 1}]
}
```

## Примеры и релизы

В репозитории лежит маленький пример **`example_dump/sample_10.jsonl`** (10
записей) — чтобы быстро посмотреть формат.

Крупные примеры и собранная программа — в GitHub Release
[`dump-2026-12-04`](https://github.com/RigbiRaket/R-Parser-Kinopoisk-Dump/releases/tag/dump-2026-12-04):

| Ассет | Что это |
|---|---|
| `RParser-Kinopoisk-Dump.exe` | программа для Windows x64 (GUI) |
| `first1000.jsonl.gz` | пример дампа: первая 1000 существующих тайтлов (1001 запись) |
| `export.sqlite3` | тот же дамп в SQLite (16 таблиц, `kp_films = 1001`) |
| `export.json.gz` | JSON-массив (gzip) |
| `export_csv.tar.gz` | папка CSV (14 файлов) в архиве |
| `export.xlsx` | Excel, 14 листов |
| `sample_10.jsonl` | 10 записей |

Файлы >100 МБ не хранятся в git — только в Releases. Пересобрать форматы из JSONL:

```bash
python export.py --input first1000.jsonl --format sqlite -o export.sqlite3
python export.py --input first1000.jsonl --format xlsx   -o export.xlsx
python export.py --input first1000.jsonl --format csv    -o export_csv
```

> Старый релиз `dump-2026-12-03` относился к раннему формату «7 таблиц»; сейчас
> парсер пишет полный JSONL, а `export.py` раскладывает его в 16 таблиц.

## Структура

```
kinopoisk_dump.py   # точка входа (терминал): python kinopoisk_dump.py
gui.py              # графический интерфейс (Qt/PySide6): python gui.py
rpkd/               # код парсера, разбит по модулям:
  base.py           #   константы, утилиты, regex-ы
  client.py         #   HTTP-клиент (requests/curl, лимитер, прогрев)
  parsers.py        #   Apollo/DOM и HTML-парсеры страниц
  graphql.py        #   GraphQL: факты, фильмография, «где смотреть»
  modes.py          #   поиск/подборки/каталог/справочники/внешние ID
  record.py         #   сборка записи, кэш персон, запись JSONL, ID из БД
  cli.py            #   run() и аргументы (общая логика)
  tui.py            #   терминальное меню-мастер
  ui.py             #   терминальное табло статуса
export.py           # конвертер JSONL → sqlite/sql/csv/xlsx/json/parquet
assets/             # логотип программы (icon.png / icon.ico)
requirements.txt
license.md
example_dump/sample_10.jsonl  # маленький пример (крупные — в Releases)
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

## Награды и рецензии

- **Награды** — таблица `/film/{id}/awards/` (все награды и номинации, а не только
  15 «главных» из Apollo): `{award, year, nomination, win}`.
- **Рецензии** — `/film/{id}/reviews/` с пагинацией: `{author, title, text, date,
  type}` (`type` — positive/negative/neutral). Лимит: `--reviews-limit N`
  (по умолчанию 20, `0` — не собирать).

## Поля карточки (`film`)

Помимо базовых (название, год, описание, рейтинги КП/IMDb, жанры, страны,
постер/фон, трейлер, премьеры, сборы, возраст, `studios_json`), карточка содержит:

- `title_localized` — локализованное название;
- `mpaa_rating` — рейтинг MPAA (`R`, `PG-13`, …);
- `rating_critics_ru`, `rating_critics_ru_count` — оценка российских критиков;
- `rating_critics_world`, `rating_critics_world_count` — оценка мировых критиков;
- `reviews_count`, `planned_to_watch_count` — счётчики рецензий и «собираются смотреть»;
- `top250_rank`, `top10_rank` — место в Топ-250 / Топ-10 (если есть);
- `is_imax`, `is_3d` — формат проката;
- `content_id`, `production_year` — служебный ID и год производства;
- `logo_url`, `cover_square_url`, `cover_horizontal_url` — логотип и обложки (если есть);
- `audience_count`, `related_count`, `keywords_count`, `trailers_count`,
  `soundtracks_count`, `posts_count`, `premieres_count`, `images_total` —
  счётчики связанных сущностей.

## Аудитория

Раздел `audience` — просмотры/покупки по странам из Apollo-карточки:
`{country, count, order_no}`. Доступен без дополнительных запросов.

## Ключевые слова

Раздел `keywords` — серверная страница `/film/{id}/keywords/`:
`{keyword, keyword_id, order_no}`. У «Матрицы» — 391 слово, у «Терминатора 2» — 345.
Доступно как секция `keywords` (`--sections all` включает её).

## Видео

Раздел `videos` — серверная страница `/film/{id}/video/`: все ролики тайтла
(`video_id`, `title`, `type` = `trailer`/`tv`/`other`, `url`, `embed_url`).
Тип определяется по страницам `type/1` (трейлеры) и `type/34` (ТВ).
У «Матрицы» — 19 видео, у «Терминатора 2» — 33.

## Галерея

Раздел `gallery` — все типы изображений с legacy-страниц
`/film/{id}/{posters,stills,screenshots,concept,shooting,fanart,wall,promo,covers}/`:
`{image_type, picture_id, url (оригинал), width, height, order_no}`.
По умолчанию берётся 1 страница на тип; `--gallery-pages 0` — все страницы.
У «Матрицы» — 271 картинка по 9 типам.

## Релизы

Раздел `releases` — релизы носителей из Apollo (`releases`):
`{type, date, releaser_ids}` (DVD, Blu-ray и т.п.).

## Персоны

Раздел `persons` — профили людей из титров со страницы `/name/{id}/` (Apollo):
`person_id`, имя (RU/оригинал), пол, рост, возраст, дата и место рождения/смерти,
знак зодиака, постер, профессии, счётчики ролей, жанры, годы фильмографии,
число браков, а также **фильмография** (`kp_id`, названия, год, роль, персонаж)
и **награды персоны** (`award`, `year`, `nomination`, `win`, `kp_id`).
Лимит: `--persons-limit N` (0 — все из титров).

По умолчанию фильмография берётся со страницы (первые 50 позиций роли ACTOR).
Флаг **`--filmography-full`** догружает **полную** фильмографию через
`FilmographyItems` (GraphQL) с пагинацией по всем ролям (актёр, продюсер,
сценарист, режиссёр, озвучка и т.д.). Каждая позиция дополняется оценкой КП,
местом в Топ-250, жанрами, странами, годами сериала и гонораром.
Ограничить: `--filmography-pages N` (0 — все; иначе не больше N страниц на роль).
Пример: Киану Ривз — 145 позиций (122 актёр, 20 продюсер, 2 сценарист, 1 режиссёр).

## Где смотреть

Раздел `watch` — сервисы, где доступен тайтл (GraphQL `MovieWatchability`):
`services` → `{service, service_id, url, logo_url, billing_feature, kp_back_url}`
и `tickets_purchasable`. Пример: «Терминатор 2» — Okko, Иви; «Тайный город» —
Иви, PREMIER; «Зелёная миля» — КИОН. Если сервисов нет, `services` пустой.

## Статус

Функционально парсер готов: GUI и CLI, все разделы карточки, экспорт в
SQLite/CSV/Excel/JSON/Parquet, продолжение с места остановки и повтор ошибок,
обход SSO-редиректа. Проверено на примере первой 1000 тайтлов (1001 запись,
полный проход) и на экспортах всех форматов. **Полный каталог (~1,09 млн) целиком
не прогонялся** — это длительная операция (см. «Ограничения»), запускать стоит
поэтапно, благо сбор продолжаемый.

## Ограничения

- **Полный каталог — это долго и объёмно.** ~1,09 млн тайтлов; на безопасной
  скорости это недели/месяцы и десятки–сотни ГБ. Сбор можно прерывать и
  продолжать: прогресс — в `<файл>.progress`, черновики — в
  `<файл>.partial.jsonl`.
- Капча/антибот возможны; SSO-редирект Яндекса обрабатывается (повтор по
  `retpath`), но сайт может менять защиту. Помогает меньшая скорость (шаблон
  «Безопасный»).
- Неофициальный парсер: вёрстка/GraphQL сайта могут измениться.
- `.exe` собран под Windows x64; на других ОС запускайте из Python.
- `parquet` требует `pyarrow`; остальные форматы — без доп. зависимостей.

## Лицензия

PolyForm Noncommercial License 1.0.0 — [`license.md`](license.md).