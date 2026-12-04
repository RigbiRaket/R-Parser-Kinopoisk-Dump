from __future__ import annotations

import signal
import threading

from .base import *  # noqa: F401,F403
from .client import *  # noqa: F401,F403
from .parsers import *  # noqa: F401,F403
from .graphql import *  # noqa: F401,F403
from .modes import *  # noqa: F401,F403
from .record import *  # noqa: F401,F403
from .ui import *  # noqa: F401,F403
from .cli import run  # noqa: F401


# ---------------------------------------------------------------- ввод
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


def _select_many(title: str, options, default_all: bool = True) -> set:
    """Выбор нескольких пунктов по номерам (all / none / пусто = по умолч.)."""
    print(f"\n{title}:")
    for i, (key, label) in enumerate(options, 1):
        print(f"  {i:>2}. {label}")
    d = "all" if default_all else "none"
    raw = ask(f"Номера через запятую (all/none/Enter={d}): ", d).lower()
    if raw in ("all", "все"):
        return {k for k, _ in options}
    if raw in ("none", "ничего", "-", "0"):
        return set()
    chosen = set()
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit() and 1 <= int(part) <= len(options):
            chosen.add(options[int(part) - 1][0])
    return chosen


def _default_db() -> str:
    local = Path(ROOT) / "kp_catalog.sqlite3"
    if local.exists():
        return str(local)
    return str(Path(ROOT).parent.parent / "Telegram Bots" / "R_FilmsBot"
               / "kp_catalog.sqlite3")


def _new_client(rps: float = 6.0):
    return HtmlClient(max_rps=rps, burst=6, transport="curl")


# ---------------------------------------------------------------- источник
def _ask_source():
    """Возвращает (ids, флаги_запуска). Логика совпадает с GUI."""
    print("\nСписок тайтлов: все данные берутся с сайта Кинопоиска. Здесь "
          "задаётся только перечень kp_id — какие тайтлы обойти.")
    for _, label, hint in SOURCE_OPTIONS:
        print(f"  • {label}: {hint}")
    key = _menu("Как задать список тайтлов?",
                [(k, label) for k, label, _ in SOURCE_OPTIONS], "first")
    label = next((lab for k, lab, _ in SOURCE_OPTIONS if k == key), key)
    flags = {"stop_after": 0, "skip_not_found": False,
             "continue_from_last": False, "ordered": False, "label": label}

    if key == "first":
        n = _ask_int("Сколько первых существующих", 100, lo=1)
        flags.update({"stop_after": n, "skip_not_found": True,
                      "continue_from_last": True, "ordered": True})
        return range(1, MAX_ID_SCAN), flags
    if key == "range":
        frm = _ask_int("ID от", 1, lo=1)
        to = _ask_int("ID до", frm, lo=frm)
        return range(frm, to + 1), flags
    if key == "custom":
        manual = ask("kp_id через запятую (или Enter — файл): ")
        if manual:
            return parse_ids(manual), flags
        return ids_from_file(ask("Путь к файлу: ")), flags
    if key == "search":
        found = search_titles(ask("Строка поиска: "), client=_new_client())
        for r in found[:15]:
            print(f"   {r['kp_id']:>8} {r['content_type']:6} "
                  f"{str(r['year'] or ''):4} {r['title_ru']}")
        if len(found) > 15:
            print(f"   … ещё {len(found) - 15}")
        return [r["kp_id"] for r in found], flags
    if key == "collection":
        slug = _menu("Подборка", [(k, label) for k, label, _ in COLLECTION_OPTIONS],
                     "top250")
        found = fetch_list(slug, client=_new_client())
        print(f"   найдено {len(found)}")
        return [r["kp_id"] for r in found], flags
    if key == "catalog_filter":
        genres = ask("Жанры (id или названия через запятую) []: ")
        country = ask("Страна (id или название) []: ")
        yf = ask("Год от []: ")
        yt = ask("Год до []: ")
        limit = _ask_int("Сколько результатов", 100, lo=1)
        found = fetch_catalog(
            genres=[g.strip() for g in genres.split(",") if g.strip()] or None,
            country=country or None,
            year_from=int(yf) if yf.isdigit() else None,
            year_to=int(yt) if yt.isdigit() else None,
            limit=limit, client=_new_client())
        print(f"   найдено {len(found)}")
        return [r["kp_id"] for r in found], flags
    if key == "random":
        n = _ask_int("Сколько случайных", 10, lo=1)
        pool = fetch_list("top250", client=_new_client())
        return [r["kp_id"] for r in random.sample(pool, min(n, len(pool)))], flags
    if key == "db":
        db = ask(f"Путь к SQLite [{_default_db()}]: ", _default_db())
        limit = _ask_int("Сколько (0 — все)", 100, lo=0)
        off = _ask_int("Смещение", 0, lo=0)
        return ids_from_db(db, limit, off), flags
    return [], flags


# ---------------------------------------------------------------- что сохранять
def _ask_data():
    """Возвращает (sections, ids_only, transform). Логика совпадает с GUI."""
    print("\nЧто сохранять:")
    for _, label, hint in DATA_MODES:
        print(f"  • {label}: {hint}")
    mode = _menu("Режим", [(k, label) for k, label, _ in DATA_MODES], "full")
    if mode == "full":
        return set(ALL_SECTIONS), False, None
    if mode == "ids":
        return set(), True, None
    if mode == "title":
        return set(), False, make_transform(
            ["title_ru", "title_original", "year", "content_type"],
            keep_sections=set())
    if mode == "desc":
        return set(), False, make_transform(
            ["title_ru", "description", "content_type"], keep_sections=set())
    sections = _select_many(
        "Разделы", [(k, SECTION_TITLES.get(k, k)) for k in ALL_SECTIONS], True)
    fields = _select_many("Поля карточки", FILM_FIELD_OPTIONS, True)
    return sections, False, make_transform(fields, keep_sections=sections)


# ---------------------------------------------------------------- прочее
def _ask_output() -> dict:
    folder = ask("Папка вывода [dump]: ", "dump")
    name = ask("Имя файла [kinopoisk.jsonl]: ", "kinopoisk.jsonl")
    out = str(Path(folder) / name)
    print("  Автопродолжение включено: уже собранные тайтлы не перекачиваются.")
    overwrite = _ask_bool("  Начать заново (стереть существующий файл)?", False)
    shard = _ask_int("Строк в части (0 — не резать)", 0, lo=0)
    gz = _ask_bool("Сжимать gzip (*.jsonl.gz)?", False)
    level = _ask_int("Уровень gzip 0-9", 6, lo=0, hi=9) if gz else 6
    return {"out": out, "shard": shard, "gzip": gz, "gzip_level": level,
            "overwrite": overwrite}


def _ask_speed() -> dict:
    print("\nСкорость. Шаблоны (чем ниже лимиты, тем меньше риск блокировок):")
    for name, preset in SPEED_PRESETS.items():
        print(f"  • {name}: {preset['hint'].splitlines()[0]}")
    name = _menu("Шаблон скорости",
                 [(n, n) for n in SPEED_PRESETS], DEFAULT_SPEED_PRESET)
    preset = SPEED_PRESETS[name]
    print(f"  {preset['hint']}")
    if not _ask_bool("Настроить скорость вручную?", False):
        return {"max_rps": preset["max_rps"], "min_rps": preset["min_rps"],
                "adaptive": preset["adaptive"], "parallel": preset["parallel"],
                "burst": preset["burst"], "retries": 3,
                "transport": "curl", "impersonate": "chrome"}
    adaptive = _ask_bool("Адаптивный лимит (AIMD)?", preset["adaptive"])
    max_rps = _ask_float("Потолок запросов/с", preset["max_rps"], lo=0.1)
    min_rps = (_ask_float("Нижний предел rps", preset["min_rps"], lo=0.1)
               if adaptive else preset["min_rps"])
    parallel = _ask_int("Одновременных тайтлов", preset["parallel"], lo=1)
    burst = _ask_int("Начальный burst", preset["burst"], lo=1)
    retries = _ask_int("Повторов при ошибке", 3, lo=1)
    transport = _menu("Транспорт",
                      [(k, label) for k, label, _ in TRANSPORT_OPTIONS], "curl")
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


def _print_summary(source, count_text, sections, data_mode, outp, sp, lim, show):
    print("\n" + "─" * 60)
    print("  Итог:")
    print(f"    источник ........... {source}")
    print(f"    тайтлов ............ {count_text}")
    print(f"    что сохранять ...... {data_mode}")
    if sections:
        print(f"    разделы ............ {', '.join(sorted(sections))}")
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
    print(f"    уже собранное ...... "
          f"{'перезаписать' if outp.get('overwrite') else 'продолжить (дописать)'}")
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
    fmt = _menu("Формат", [(k, v) for k, v in FORMATS.items()], "sqlite")
    inp = ask("Входной файл (или маска) [dump/*.jsonl*]: ", "dump/*.jsonl*")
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


# ---------------------------------------------------------------- Ctrl+C = Стоп
_stop_event = threading.Event()


def _install_stop():
    _stop_event.clear()

    def handler(signum, frame):  # noqa: ARG001
        _stop_event.set()
        print("\n  ⏹  остановка… (прогресс сохранится; ещё раз Ctrl+C — выйти)",
              flush=True)

    try:
        signal.signal(signal.SIGINT, handler)
    except (ValueError, OSError):
        pass


def _restore_stop():
    try:
        signal.signal(signal.SIGINT, signal.default_int_handler)
    except (ValueError, OSError):
        pass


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

    ids, flags = _ask_source()
    if not (len(ids) if hasattr(ids, "__len__") else 1):
        print("ID не заданы.")
        return 1
    sections, ids_only, transform = _ask_data()
    outp = _ask_output()
    sp = _ask_speed()
    lim = _ask_limits()
    show = _ask_bool("Показывать живое табло статуса?", True)
    src_label = flags.get("label", "список")
    if flags.get("stop_after"):
        count_text = f"{flags['stop_after']} существующих (цель)"
    else:
        count_text = str(len(ids)) if hasattr(ids, "__len__") else "?"
    data_label = ("только kp_id" if ids_only else
                  "название+год/описание/свой набор" if transform
                  else "полный")
    _print_summary(src_label, count_text, sections, data_label, outp, sp, lim,
                   show)
    if not _ask_bool("Запускать сбор?", True):
        return 0
    _install_stop()
    try:
        return run(ids, sections, Path(outp["out"]),
                   max_rps=sp["max_rps"], burst=sp["burst"],
                   parallel=sp["parallel"], retries=sp["retries"],
                   resume=False, shard_lines=outp["shard"], verbose=False,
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
                   compresslevel=outp["gzip_level"], status=show,
                   overwrite=outp["overwrite"], ids_only=ids_only,
                   transform=transform, stop_after=flags["stop_after"],
                   skip_not_found=flags["skip_not_found"],
                   continue_from_last=flags["continue_from_last"],
                   ordered=flags["ordered"],
                   should_stop=_stop_event.is_set)
    finally:
        _restore_stop()


__all__ = [n for n in list(globals())
           if not n.startswith('__') and n != '__all__']