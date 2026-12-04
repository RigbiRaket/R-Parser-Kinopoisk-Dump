from __future__ import annotations

from .base import *  # noqa: F401,F403
from .client import *  # noqa: F401,F403
from .parsers import *  # noqa: F401,F403
from .graphql import *  # noqa: F401,F403
from .modes import *  # noqa: F401,F403
from .record import *  # noqa: F401,F403
from .ui import *  # noqa: F401,F403


def _count_fields(obj) -> int:
    """Считает непустые значения (записанные параметры) в записи."""
    if isinstance(obj, dict):
        return sum(_count_fields(v) for v in obj.values())
    if isinstance(obj, (list, tuple)):
        return sum(_count_fields(v) for v in obj)
    if obj is None or obj == "":
        return 0
    return 1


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
        status: bool | None = None, on_status=None,
        overwrite: bool = False, ids_only: bool = False,
        transform=None, stop_after: int = 0, skip_not_found: bool = False,
        continue_from_last: bool = False, ordered: bool = False,
        should_stop=None, on_stats=None) -> int:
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
        should_stop=should_stop,
    )
    client = HtmlClient(max_rps=max_rps, burst=burst, retries=retries,
                        adaptive=adaptive, min_rps=min_rps,
                        transport=transport, impersonate=impersonate)
    client.should_stop = should_stop

    counters_lock = threading.Lock()
    progress_path = out.with_suffix(out.suffix + ".progress")
    if overwrite and progress_path.exists():
        try:
            progress_path.unlink()
        except OSError:
            pass
    ok_ids, skip_ids, fail_ids = _read_progress(progress_path)
    if not (ok_ids or skip_ids or fail_ids):
        # Старый дамп без прогресс-файла — разово читаем его и заводим прогресс.
        existing, _first, error_ids = _scan_output_state(out, shard_lines, compress)
        ok_ids = set(existing)
        fail_ids = set(error_ids)
    # Миграция: старые ошибочные строки из дампа убираем (их больше не будет).
    if fail_ids:
        removed = _strip_errors(out, shard_lines, compress)
        if removed:
            print(f"чищу старые ошибки из дампа: {removed} записей")
    do_resume = (resume or bool(ok_ids) or bool(skip_ids)) and not overwrite
    done: set[int] = (ok_ids | skip_ids) if do_resume else set()
    if ok_ids:
        extra = f", пропущено (нет тайтла) {len(skip_ids)}" if skip_ids else ""
        print(f"продолжаю: уже собрано {len(ok_ids)}{extra} — файл не перезаписываю")
    if fail_ids:
        print(f"к повторной попытке: {len(fail_ids)} ошибочных тайтлов")

    # Цель «первые N» = сколько успешных тайтлов должно быть в файле всего.
    requested = stop_after if (stop_after and stop_after > 0) else 0
    baseline = len(ok_ids)
    if requested:
        remaining = max(0, requested - len(ok_ids))
        if remaining == 0:
            print(f"Цель достигнута: в файле уже {len(ok_ids)} тайтлов "
                  f"(нужно {requested}).")
            person_cache.close()
            return 0
        stop_after = remaining
    else:
        stop_after = 0

    start_after = 0
    progress_fh = progress_path.open("a", encoding="utf-8", newline="\n")
    partial_path = out.with_suffix(out.suffix + ".partial.jsonl")
    if overwrite and partial_path.exists():
        try:
            partial_path.unlink()
        except OSError:
            pass
    partials = _read_partials(partial_path)
    partial_fh = partial_path.open("a", encoding="utf-8", newline="\n")

    def write_progress(kp_id: int, state: str):
        with counters_lock:
            progress_fh.write(f"{kp_id} {state}\n")
            progress_fh.flush()

    workers = max(1, int(parallel))
    if requested:
        todo = stop_after
    else:
        todo = max(0, len(ids) - len(done))
    status_local = threading.local()

    def _stage_cb(stage, title=None):
        on_status(getattr(status_local, "kp", None), stage, title)

    board = None
    if on_status is not None:
        args.status = _stage_cb
        board_enabled = False
    else:
        board = StatusBoard(todo, workers,
                            enabled=(status is not False) and not verbose)
        board_enabled = board.enabled
        board.set_client(client)
        board.set_subtitle(f"Сбор {todo} тайтлов → {out.name}")
        if board_enabled:
            args.status = board.stage
            board.start()

    writer = ShardWriter(out, shard_lines, append=do_resume,
                         compress=compress, compresslevel=compresslevel)
    started = time.monotonic()
    total = len(ids)
    ok = 0
    done_count = 0
    fields_total = 0

    def _start_status(kp_id):
        if on_status is not None:
            on_status(kp_id, "старт", None)

    def _finish_status(kp_id, stage, title):
        if board_enabled:
            board.finish(ok=(stage != "ошибка"))
        elif on_status is not None:
            on_status(kp_id, stage, title)

    def make_record(kp_id: int):
        """Собирает запись: (rec, err, not_found, partial)."""
        status_local.kp = kp_id
        err = False
        not_found = False
        partial: dict = {}
        try:
            if ids_only:
                rec = {"kp_id": kp_id, "fetched_at": utc_now()}
            else:
                rec = _sanitize(build_record(client, args, skip, kp_id,
                                             gql_session=_gql_session(),
                                             facts_source=facts_source,
                                             partial=partial))
                not_found = bool(rec.get("not_found"))
                prev = partials.get(kp_id)
                if prev:
                    rec = _merge_partial(rec, prev)
                if transform is not None:
                    rec = transform(rec)
        except StopRequested:
            # Остановили пользователем — сохраним уже собранное, чтобы не терять.
            if partial and len(partial) > 1:
                with counters_lock:
                    partial_fh.write(
                        json.dumps(_sanitize(partial), ensure_ascii=False) + "\n")
                    partial_fh.flush()
            raise
        except Exception as e:  # noqa: BLE001
            err = True
            rec = {"kp_id": kp_id, "error": f"{type(e).__name__}: {e}",
                   "fetched_at": utc_now()}
        return rec, err, not_found, partial

    def commit(kp_id: int, rec: dict, err: bool, not_found: bool,
               part: dict | None = None) -> bool:
        nonlocal ok, done_count, fields_total
        if skip_not_found and not_found:
            write_progress(kp_id, "skip")
            _finish_status(kp_id, "пропуск", None)
            return False
        with counters_lock:
            if stop_after and ok >= stop_after:
                capped = True
                n = done_count
            else:
                capped = False
                done_count += 1
                n = done_count
                if err:
                    # Ошибки НЕ пишем в дамп — только прогресс и частичную запись.
                    progress_fh.write(f"{kp_id} fail\n")
                    progress_fh.flush()
                    if part and len(part) > 1:
                        partial_fh.write(
                            json.dumps(_sanitize(part), ensure_ascii=False) + "\n")
                        partial_fh.flush()
                else:
                    writer.write(rec)
                    ok += 1
                    fields_total += _count_fields(rec.get("film") or {})
                    progress_fh.write(f"{kp_id} ok\n")
                    progress_fh.flush()
        if capped:
            _finish_status(kp_id, "пропуск", None)
            return False
        if on_stats is not None:
            on_stats(baseline + ok, fields_total)
        _finish_status(kp_id, "ошибка" if err else "готово",
                       (rec.get("film") or {}).get("title_ru"))
        if (not board_enabled and on_status is None
                and (verbose or n % 10 == 0)):
            title = (rec.get("film") or {}).get("title_ru") or "-"
            print(f"[{n}/{total}] {kp_id}  {title}  (+{n})", flush=True)
        return not err

    def worker(kp_id: int) -> bool:
        if kp_id in done or kp_id <= start_after:
            return False
        if should_stop is not None and should_stop():
            return False
        if board_enabled:
            board.begin(kp_id)
        else:
            _start_status(kp_id)
        try:
            rec, err, not_found, part = make_record(kp_id)
        except StopRequested:
            _finish_status(kp_id, "пропуск", None)
            return False
        return commit(kp_id, rec, err, not_found, part)

    def scan_ordered():
        """Параллельно, но запись идёт в порядке возрастания kp_id."""
        import collections
        iterator = iter(ids)
        order: "collections.deque[int]" = collections.deque()
        pending: dict = {}
        window = max(2, workers * 2)
        stop_now = should_stop if should_stop is not None else (lambda: False)
        with ThreadPoolExecutor(max_workers=workers) as ex:

            def submit_more():
                while True:
                    if stop_after:
                        limit = max(1, min(window, stop_after - ok))
                    else:
                        limit = window
                    if len(pending) >= limit:
                        return
                    try:
                        kp = next(iterator)
                    except StopIteration:
                        return
                    if kp in done or kp <= start_after:
                        continue
                    if board_enabled:
                        board.begin(kp)
                    else:
                        _start_status(kp)
                    pending[kp] = ex.submit(make_record, kp)
                    order.append(kp)

            submit_more()
            while order:
                if stop_now():
                    break
                head = order[0]
                future = pending[head]
                if not future.done():
                    wait(list(pending.values()), timeout=0.25,
                         return_when=FIRST_COMPLETED)
                    if stop_now():
                        break
                    if not future.done():
                        continue
                order.popleft()
                pending.pop(head, None)
                try:
                    rec, err, not_found, part = future.result()
                except StopRequested:
                    _finish_status(head, "пропуск", None)
                    continue
                except Exception:  # noqa: BLE001
                    rec, err, not_found, part = (
                        {"kp_id": head, "error": "worker failed",
                         "fetched_at": utc_now()}, True, False, {})
                commit(head, rec, err, not_found, part)
                if stop_after and ok >= stop_after:
                    break
                submit_more()
            for future in pending.values():
                future.cancel()

    def run_bounded():
        """Параллельный обход с остановкой после `stop_after` записей."""
        iterator = iter(ids)
        stop_now = should_stop if should_stop is not None else (lambda: False)
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures: dict = {}

            def fill():
                while len(futures) < workers:
                    if stop_now():
                        return
                    try:
                        kp = next(iterator)
                    except StopIteration:
                        return
                    if kp in done or kp <= start_after:
                        continue
                    futures[ex.submit(worker, kp)] = kp

            fill()
            while futures:
                if stop_now():
                    break
                finished, _ = wait(list(futures), timeout=0.3,
                                   return_when=FIRST_COMPLETED)
                for fut in finished:
                    futures.pop(fut, None)
                    try:
                        fut.result()
                    except StopRequested:
                        pass
                    except Exception:  # noqa: BLE001
                        pass
                if stop_after and ok >= stop_after:
                    break
                fill()
            for fut in futures:
                fut.cancel()

    def run_unordered():
        """Обычный параллельный обход с быстрой реакцией на «Стоп»."""
        iterator = iter(ids)
        stop_now = should_stop if should_stop is not None else (lambda: False)
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures: set = set()

            def fill():
                while len(futures) < max(2, workers * 2):
                    if stop_now():
                        return
                    try:
                        kp = next(iterator)
                    except StopIteration:
                        return
                    if kp in done or kp <= start_after:
                        continue
                    futures.add(ex.submit(worker, kp))

            fill()
            while futures:
                if stop_now():
                    break
                finished, futures = wait(futures, timeout=0.3,
                                         return_when=FIRST_COMPLETED)
                for fut in finished:
                    try:
                        fut.result()
                    except StopRequested:
                        pass
                    except Exception:  # noqa: BLE001
                        pass
                fill()
            for fut in futures:
                fut.cancel()

    if ordered:
        scan_ordered()
    elif workers == 1:
        for kp_id in ids:
            if should_stop is not None and should_stop():
                break
            if stop_after and ok >= stop_after:
                break
            worker(kp_id)
    elif stop_after and stop_after > 0:
        run_bounded()
    else:
        run_unordered()

    if board_enabled:
        board.close()
    writer.close()
    try:
        progress_fh.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        partial_fh.close()
    except Exception:  # noqa: BLE001
        pass
    person_cache.close()
    spent = time.monotonic() - started
    rps = (client.requests / spent) if spent > 0 else 0.0
    print(f"\nГотово: {ok} тайтлов за {spent:.1f} с → {writer.path}")
    print(f"Секции: {', '.join(sorted(sections)) or 'только карточка'}")
    print(f"Записано параметров: {fields_total}")
    print(f"Запросов: {client.requests} | ~{rps:.1f} rps | "
          f"лимит: {client.current_rps:.1f} "
          f"({'adaptive' if client.adaptive else 'fixed'}) | "
          f"429/403: {client.rate_limited} | "
          f"блокировок: {client.blocked_hits}, капч: {client.captcha_hits}")
    if person_cache.enabled:
        print(f"Персоны: кэш hits {person_cache.hits}, misses {person_cache.misses}")
    return 0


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
    p.add_argument("--resume", action="store_true",
                   help="продолжить существующий вывод (по умолчанию и так продолжает)")
    p.add_argument("--overwrite", action="store_true",
                   help="перезаписать существующий вывод (по умолчанию — продолжаем)")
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
    p.add_argument("--gui", action="store_true",
                   help="графический интерфейс (tkinter)")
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

    if getattr(args, "gui", False):
        try:
            from gui import main as gui_main
            return gui_main()
        except Exception as e:  # noqa: BLE001
            print("GUI не удалось запустить:", e)
            return 1

    if not any([args.ids, args.ids_file, args.from_db, args.search,
                args.list, args.dictionaries, args.random, args.catalog,
                args.external_ids, args.merge]):
        from .tui import interactive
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
        status=args.status, overwrite=args.overwrite,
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
