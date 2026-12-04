from __future__ import annotations

from .base import *  # noqa: F401,F403
from .client import *  # noqa: F401,F403
from .parsers import *  # noqa: F401,F403
from .graphql import *  # noqa: F401,F403
from .modes import *  # noqa: F401,F403
from .record import *  # noqa: F401,F403
from .ui import *  # noqa: F401,F403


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
        compress: bool = False, compresslevel: int = 6,
        status: bool | None = None) -> int:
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

    workers = max(1, int(parallel))
    todo = max(0, len(ids) - len(done))
    board = StatusBoard(todo, workers,
                        enabled=(status is not False) and not verbose)
    board_enabled = board.enabled
    board.set_client(client)
    board.set_subtitle(f"Сбор {todo} тайтлов → {out.name}")
    if board_enabled:
        args.status = board.stage
        board.start()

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
        if board_enabled:
            board.begin(kp_id)
        err = False
        try:
            rec = _sanitize(build_record(client, args, skip, kp_id,
                                         gql_session=_gql_session(),
                                         facts_source=facts_source))
        except Exception as e:  # noqa: BLE001
            err = True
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
        if board_enabled:
            board.finish(ok=not err)
        elif verbose or n % 10 == 0:
            title = (rec.get("film") or {}).get("title_ru") or "-"
            print(f"[{n}/{total}] {kp_id}  {title}  (+{n})", flush=True)

    if workers == 1:
        for kp_id in ids:
            worker(kp_id)
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(worker, ids))

    if board_enabled:
        board.close()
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


def _ask_int(prompt: str, default: int, lo: int | None = None,
             hi: int | None = None) -> int:
    while True:
        raw = ask(f"{prompt} [{default}]: ", str(default))
        try:
            v = int(raw)
        except ValueError:
            print("  нужно целое число")
            continue
        if lo is not None and v < lo:
            print(f"  не меньше {lo}")
            continue
        if hi is not None and v > hi:
            print(f"  не больше {hi}")
            continue
        return v


def _ask_float(prompt: str, default: float, lo: float | None = None) -> float:
    while True:
        raw = ask(f"{prompt} [{default:g}]: ", f"{default:g}")
        try:
            v = float(raw.replace(",", "."))
        except ValueError:
            print("  нужно число")
            continue
        if lo is not None and v < lo:
            print(f"  не меньше {lo}")
            continue
        return v


def _ask_bool(prompt: str, default: bool) -> bool:
    d = "y" if default else "n"
    while True:
        raw = ask(f"{prompt} (y/n) [{d}]: ", d).lower()
        if raw in ("y", "yes", "д", "да"):
            return True
        if raw in ("n", "no", "н", "нет"):
            return False
        print("  введите y или n")


def _menu(title: str, options: list[tuple[str, str]], default: str) -> str:
    print(f"\n{title}")
    keys = [k for k, _ in options]
    for i, (k, label) in enumerate(options, 1):
        print(f"  {i:>2}. {label}")
    while True:
        raw = ask(f"Выбор [{default}]: ", default)
        if raw in keys:
            return raw
        if raw.isdigit() and 1 <= int(raw) <= len(keys):
            return keys[int(raw) - 1]
        print("  нет такого пункта")


def _default_db() -> str:
    local = Path(ROOT) / "kp_catalog.sqlite3"
    if local.exists():
        return str(local)
    return str(Path(ROOT).parent.parent / "Telegram Bots" / "R_FilmsBot"
               / "kp_catalog.sqlite3")


def _new_client(rps: float = 6.0):
    return HtmlClient(max_rps=rps, burst=6, transport="curl")


def _ask_sections() -> set:
    presets = {
        "1": set(ALL_SECTIONS),
        "2": set(),
        "3": {"staff"},
        "4": {"seasons"},
        "5": {"similar", "relations"},
        "6": {"facts"},
        "7": {"stills"},
        "8": {"awards", "reviews"},
        "9": {"videos", "gallery"},
        "10": {"persons"},
        "11": {"watch"},
        "12": {"keywords"},
        "13": None,  # custom
    }
    opts = [
        ("1", "Всё (карточка + все разделы)"),
        ("2", "Только карточка"),
        ("3", "Карточка + люди"),
        ("4", "Карточка + сезоны/серии"),
        ("5", "Карточка + связи"),
        ("6", "Карточка + факты/киноляпы"),
        ("7", "Карточка + изображения"),
        ("8", "Карточка + награды + рецензии"),
        ("9", "Карточка + видео + галерея"),
        ("10", "Карточка + профили персон"),
        ("11", "Карточка + где смотреть"),
        ("12", "Карточка + ключевые слова"),
        ("13", "Свой набор (перечислить)"),
    ]
    key = _menu("Что собирать?", opts, "1")
    if presets[key] is None:
        print("   доступно:", ", ".join(ALL_SECTIONS))
        raw = ask("   через запятую: ")
        return {s.strip() for s in raw.split(",") if s.strip()} & set(ALL_SECTIONS)
    return set(presets[key])


def _ask_ids() -> list[int]:
    mode = _menu("Откуда взять тайтлы?", [
        ("manual", "Ввести kp_id вручную"),
        ("file", "Из файла (список или JSONL с kp_id)"),
        ("db", "Из SQLite-каталога"),
        ("search", "Поиск по названию (сайт)"),
        ("list", "Подборка (top250, popular, …)"),
        ("catalog", "Каталог с фильтрами (жанр/страна/годы)"),
        ("random", "Случайные тайтлы"),
    ], "db")
    if mode == "manual":
        return parse_ids(ask("kp_id через запятую: "))
    if mode == "file":
        return ids_from_file(ask("Путь к файлу: "))
    if mode == "db":
        db = ask(f"Путь к SQLite [{_default_db()}]: ", _default_db())
        how = _menu("Сколько брать?", [
            ("all", "Весь каталог"),
            ("first", "Первые N"),
            ("offset", "N, начиная с позиции"),
        ], "first")
        if how == "all":
            return ids_from_db(db, 0)
        n = _ask_int("Сколько", 100, lo=1)
        off = 0 if how == "first" else _ask_int("Смещение", 0, lo=0)
        return ids_from_db(db, n, off)
    if mode == "search":
        found = search_titles(ask("Строка поиска: "), client=_new_client())
        for r in found[:15]:
            print(f"   {r['kp_id']:>8} {r['content_type']:6} "
                  f"{str(r['year'] or ''):4} {r['title_ru']}")
        if len(found) > 15:
            print(f"   … ещё {len(found) - 15}")
        return [r["kp_id"] for r in found]
    if mode == "list":
        slug = ask("Подборка (top250/popular/series/top250) [top250]: ", "top250")
        found = fetch_list(slug, client=_new_client())
        print(f"   найдено {len(found)}")
        return [r["kp_id"] for r in found]
    if mode == "catalog":
        genres = ask("Жанры (id или названия через запятую) []: ")
        country = ask("Страна (id или название) []: ")
        yf = ask("Год от []: ")
        yt = ask("Год до []: ")
        ctype = _menu("Тип", [("any", "любой"), ("film", "фильмы"),
                              ("series", "сериалы")], "any")
        limit = _ask_int("Сколько результатов", 100, lo=1)
        found = fetch_catalog(
            genres=[g.strip() for g in genres.split(",") if g.strip()] or None,
            country=country or None,
            year_from=int(yf) if yf.isdigit() else None,
            year_to=int(yt) if yt.isdigit() else None,
            content_type=None if ctype == "any" else ctype,
            limit=limit, client=_new_client())
        print(f"   найдено {len(found)}")
        return [r["kp_id"] for r in found]
    if mode == "random":
        n = _ask_int("Сколько случайных", 10, lo=1)
        db = ask(f"БД для выборки [{_default_db()}]: ", _default_db())
        if Path(db).exists():
            return random_ids_from_db(db, n)
        pool = fetch_list("top250", client=_new_client())
        return [r["kp_id"] for r in random.sample(pool, min(n, len(pool)))]
    return []


def _ask_output() -> dict:
    out = ask("Файл вывода [dump/kinopoisk.jsonl]: ", "dump/kinopoisk.jsonl")
    shard = _ask_int("Строк в части (0 — не резать)", 0, lo=0)
    gz = _ask_bool("Сжимать gzip (*.jsonl.gz)?", False)
    level = _ask_int("Уровень gzip 0-9", 6, lo=0, hi=9) if gz else 6
    return {"out": out, "shard": shard, "gzip": gz, "gzip_level": level}


def _ask_speed() -> dict:
    print("\nСкорость (Enter — значения по умолчанию):")
    adaptive = _ask_bool("Адаптивный лимит (AIMD)?", True)
    max_rps = _ask_float("Потолок запросов/с", 96.0, lo=0.1)
    min_rps = _ask_float("Нижний предел rps", 2.0, lo=0.1) if adaptive else 2.0
    parallel = _ask_int("Одновременных тайтлов", 48, lo=1)
    burst = _ask_int("Начальный burst", 12, lo=1)
    retries = _ask_int("Повторов при ошибке", 3, lo=1)
    transport = _menu("Транспорт", [("curl", "curl (HTTP/2 + имперсонация)"),
                                    ("requests", "requests")], "curl")
    return {"max_rps": max_rps, "min_rps": min_rps, "adaptive": adaptive,
            "parallel": parallel, "burst": burst, "retries": retries,
            "transport": transport, "impersonate": "chrome"}


def _ask_limits() -> dict:
    print("\nЛимиты и объём (Enter — по умолчанию):")
    persons = _ask_int("Персон на тайтл (0 — все из титров)", 0, lo=0)
    gallery = _ask_int("Страниц на тип изображений (0 — все)", 1, lo=0)
    reviews = _ask_int("Рецензий на тайтл", 20, lo=0)
    filo_full = _ask_bool("Полная фильмография персон?", False)
    filo_pages = _ask_int("Страниц на роль (0 — все)", 0, lo=0) if filo_full else 0
    cache_on = _ask_bool("Кэш профилей персон?", True)
    cache_path = "person_cache.jsonl"
    cache_ttl = 30.0
    if cache_on:
        cache_path = ask("  Файл кэша [person_cache.jsonl]: ",
                         "person_cache.jsonl")
        cache_ttl = _ask_float("  Срок жизни кэша, дней (0 — вечно)", 30.0, lo=0)
    gql_rps = _ask_float("Лимит GraphQL/с (0 — без лимита)", 0.0, lo=0)
    return {"persons": persons, "gallery": gallery, "reviews": reviews,
            "filo_full": filo_full, "filo_pages": filo_pages,
            "cache_on": cache_on, "cache_path": cache_path,
            "cache_ttl": cache_ttl, "gql_rps": gql_rps}


def _print_summary(sections, ids, outp, sp, lim, show):
    print("\n" + "─" * 60)
    print("  Итог:")
    print(f"    тайтлов ............ {len(ids)}")
    print(f"    разделы ............ "
          f"{', '.join(sorted(sections)) or 'только карточка'}")
    print(f"    вывод .............. {outp['out']}"
          + (f"  (gzip-{outp['gzip_level']})" if outp["gzip"] else ""))
    print(f"    шардинг ............ "
          f"{outp['shard'] or 'без разбивки'} строк/часть")
    print(f"    скорость ........... до {sp['max_rps']:g} rps, "
          f"{sp['parallel']} воркеров, {sp['transport']}"
          + (", adaptive" if sp["adaptive"] else ", fixed"))
    print(f"    персоны/галерея .... лимит персон {lim['persons']}, "
          f"галерея {lim['gallery']} стр., рецензий {lim['reviews']}")
    print(f"    табло статуса ...... {'вкл' if show else 'выкл'}")
    print("─" * 60)


def _wizard_external() -> int:
    src = _menu("Откуда ID для внешних ID?", [
        ("manual", "Вручную"), ("file", "Из файла"), ("db", "Из SQLite"),
        ("merge", "Дописать в JSONL-дамп"),
    ], "db")
    if src == "merge":
        path = ask("Путь к JSONL-дампу: ")
        ids = ids_from_file(path) if Path(path).exists() else []
        merge_from = path
    else:
        merge_from = None
        if src == "manual":
            ids = parse_ids(ask("kp_id через запятую: "))
        elif src == "file":
            ids = ids_from_file(ask("Путь к файлу: "))
        else:
            ids = ids_from_db(ask(f"БД [{_default_db()}]: ", _default_db()),
                              _ask_int("Сколько", 100, lo=1))
    if not ids and src != "merge":
        print("ID не заданы.")
        return 1
    batch = _ask_int("ID на запрос Wikidata", 50, lo=1)
    cache = ask("Файл кэша [external_ids_cache.jsonl]: ",
                "external_ids_cache.jsonl")
    mapping = fetch_external_ids(ids, batch=batch, cache_path=cache,
                                 verbose=True)
    got = sum(1 for v in mapping.values() if v.get("imdb_id"))
    if merge_from:
        out = ask("Куда записать обогащённый JSONL [dump/merged.jsonl]: ",
                  "dump/merged.jsonl")
        n = merge_external_ids(merge_from, out, mapping)
        print(f"Обогащено {n} записей → {out}")
    else:
        out = Path(ask("Файл вывода [external_ids.jsonl]: ",
                       "external_ids.jsonl"))
        with out.open("w", encoding="utf-8", newline="\n") as f:
            for kp in ids:
                row = mapping.get(int(kp)) or {"kp_id": int(kp)}
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"IMDb найдено: {got}/{len(ids)} → {out}")
    return 0


def _wizard_export() -> int:
    try:
        from export import run_export, FORMATS  # type: ignore
    except Exception as e:  # noqa: BLE001
        print("Не удалось загрузить export.py:", e)
        return 1
    fmt = _menu("Формат", [(k, v) for k, v in FORMATS.items()],
                "sqlite")
    inp = ask("Вход (файл/папка/маска) [dump/*.jsonl*]: ", "dump/*.jsonl*")
    default_out = (f"dump/export.{fmt}" if fmt not in ("csv", "parquet")
                   else f"dump/{fmt}")
    out = ask(f"Вывод [{default_out}]: ", default_out)
    limit = _ask_int("Лимит записей (0 — все)", 0, lo=0)
    dialect = "sqlite"
    if fmt == "sql":
        dialect = _menu("Диалект", [("sqlite", "SQLite"),
                                    ("mysql", "MySQL"),
                                    ("postgres", "PostgreSQL")], "sqlite")
    return run_export([inp], fmt, Path(out), dialect=dialect, limit=limit)


def interactive() -> int:
    enable_ansi()
    print("=" * 62)
    print("   R-Parser-Kinopoisk-Dump — мастер настройки")
    print("=" * 62)
    task = _menu("Что делаем?", [
        ("collect", "Собрать тайтлы (по ID/каталогу)"),
        ("external", "Внешние ID (IMDb/TMDB) через Wikidata"),
        ("export", "Экспорт JSONL → SQLite/Excel/CSV/…"),
        ("quit", "Выход"),
    ], "collect")
    if task == "quit":
        return 0
    if task == "external":
        return _wizard_external()
    if task == "export":
        return _wizard_export()

    sections = _ask_sections()
    ids = _ask_ids()
    if not ids:
        print("ID не заданы.")
        return 1
    outp = _ask_output()
    sp = _ask_speed()
    lim = _ask_limits()
    show = _ask_bool("Показывать живое табло статуса?", True)
    _print_summary(sections, ids, outp, sp, lim, show)
    if not _ask_bool("Запускать сбор?", True):
        return 0
    resume = _ask_bool("Докачивать, если уже что-то собрано (--resume)?", False)
    return run(ids, sections, Path(outp["out"]),
               max_rps=sp["max_rps"], burst=sp["burst"],
               parallel=sp["parallel"], retries=sp["retries"],
               resume=resume, shard_lines=outp["shard"], verbose=False,
               facts_source="graphql", reviews_limit=lim["reviews"],
               gallery_pages=lim["gallery"], persons_limit=lim["persons"],
               filmography_full=lim["filo_full"],
               filmography_pages=lim["filo_pages"],
               adaptive=sp["adaptive"], min_rps=sp["min_rps"],
               person_cache_path=lim["cache_path"],
               person_cache_ttl=lim["cache_ttl"],
               person_cache_enabled=lim["cache_on"],
               gql_rps=lim["gql_rps"], transport=sp["transport"],
               impersonate=sp["impersonate"], compress=outp["gzip"],
               compresslevel=outp["gzip_level"], status=show)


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
    p.add_argument("--status", action=argparse.BooleanOptionalAction,
                   default=None,
                   help="живое табло статуса (по умолчанию — авто)")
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
        status=args.status,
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



__all__ = [n for n in list(globals())
           if not n.startswith('__') and n != '__all__']
