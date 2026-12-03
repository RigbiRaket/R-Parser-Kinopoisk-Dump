#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-Parser-Kinopoisk-Dump — парсер Кинопоиска с терминальным меню.

Движок — `kinopoisk_parser.py` (HTML/Apollo, без API). Этот файл:
  * даёт интерактивное меню (выбор цифрами), что именно собирать;
  * берёт список kp_id (вручную, из файла или из SQLite-дампа);
  * пишет результат в JSONL (одна строка = один тайтл), с разбивкой на части.

Примеры:
    python rpdump.py                         # интерактивное меню
    python rpdump.py --ids 435,1448 -o out.jsonl
    python rpdump.py --from-db kp_catalog.sqlite3 --limit 100 -o sample.jsonl
    python rpdump.py --from-db kp_catalog.sqlite3 --all --shard-lines 10000

Разделы (по умолчанию — все):
    staff  facts  studios  box_office  videos  seasons  similar  relations  stills
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kinopoisk_parser as kp  # noqa: E402

ALL_SECTIONS = ("staff", "facts", "studios", "box_office", "videos",
                "seasons", "similar", "relations", "stills")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------------------------------------------------------------- ids sources
def parse_ids(raw: str) -> list[int]:
    out: list[int] = []
    for tok in raw.replace(";", ",").replace(" ", ",").split(","):
        tok = tok.strip()
        if tok.isdigit():
            out.append(int(tok))
    return out


def ids_from_file(path: str) -> list[int]:
    ids: list[int] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("{"):
            try:
                obj = json.loads(line)
                v = obj.get("kp_id") or obj.get("id")
                if v:
                    ids.append(int(v))
                    continue
            except Exception:
                pass
        ids.extend(parse_ids(line))
    seen, out = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def ids_from_db(db_path: str, limit: int, offset: int = 0,
                order: str = "kp_id", where: str = "") -> list[int]:
    uri = f"file:{Path(db_path).as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        sql = f"SELECT kp_id FROM kp_films"
        if where:
            sql += f" WHERE {where}"
        sql += f" ORDER BY {order} LIMIT ? OFFSET ?"
        return [int(r[0]) for r in con.execute(sql, (limit, offset))]
    finally:
        con.close()


# ---------------------------------------------------------------- record
def build_record(client, args, skip: set, kp_id: int) -> dict:
    res = kp.fetch_film(client, args, skip, kp_id)
    record = {
        "kp_id": kp_id,
        "not_found": bool(res.get("not_found")),
        "is_series": bool(res.get("is_series")),
        "fetched_at": utc_now(),
        "apollo_strategy": res.get("apollo_strategy"),
        "apollo_flags": res.get("apollo_flags"),
    }
    if res.get("not_found"):
        return record
    values = dict(res.get("values") or {})
    record["content_type"] = values.get("content_type")
    record["source_url"] = values.get("source_url")
    record["film"] = values
    record["credits"] = res.get("credits") or []
    record["seasons"] = res.get("seasons") or []
    record["episodes"] = res.get("episodes") or []
    record["similar"] = res.get("similar") or []
    record["facts"] = res.get("facts")
    record["images"] = res.get("images") or []
    return record


def _sanitize(obj):
    """Убрать внутренние ключи `_*`, привести всё к JSON-совместимому виду."""
    if isinstance(obj, dict):
        return {k: _sanitize(v) for k, v in obj.items()
                if not (isinstance(k, str) and k.startswith("_"))}
    if isinstance(obj, (list, tuple)):
        return [_sanitize(v) for v in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return str(obj)


class ShardWriter:
    """Пишет JSONL; при `shard_lines > 0` режет на части <base>.partNNN.jsonl."""

    def __init__(self, base: Path, shard_lines: int = 0):
        self.base = base
        self.shard_lines = shard_lines
        self.count = 0
        self.part = 0
        self.fh = None
        self._open()

    def _open(self):
        if self.shard_lines and self.shard_lines > 0:
            path = self.base.with_suffix(f".part{self.part:03d}.jsonl")
        else:
            path = self.base if self.base.suffix == ".jsonl" else self.base.with_suffix(".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = path.open("w", encoding="utf-8", newline="\n")
        self.path = path

    def write(self, record: dict):
        self.fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.fh.flush()
        self.count += 1
        if self.shard_lines and self.count % self.shard_lines == 0:
            self.fh.close()
            self.part += 1
            self._open()

    def close(self):
        if self.fh:
            self.fh.close()


# ---------------------------------------------------------------- run
def run(ids: list[int], sections: set, out: Path, *,
        max_rps: float, burst: int, parallel: int, retries: int,
        resume: bool, shard_lines: int, verbose: bool) -> int:
    skip = set(ALL_SECTIONS) - sections
    args = argparse.Namespace(
        verbose=verbose, parallel=max(1, parallel), stills_limit=10,
        no_raw=True, no_skip=False, with_episode_synopsis=False,
    )
    client = kp.HtmlClient(max_rps=max_rps, burst=burst, retries=retries)

    done_path = out.with_suffix(out.suffix + ".done")
    done: set[int] = set()
    if resume and done_path.exists():
        done = {int(x) for x in done_path.read_text(encoding="utf-8").split() if x.strip().isdigit()}
        print(f"resume: уже собрано {len(done)}")

    writer = ShardWriter(out, shard_lines)
    started = time.monotonic()
    ok = 0
    for i, kp_id in enumerate(ids, 1):
        if kp_id in done:
            continue
        try:
            rec = _sanitize(build_record(client, args, skip, kp_id))
        except Exception as e:  # noqa: BLE001
            rec = {"kp_id": kp_id, "error": f"{type(e).__name__}: {e}", "fetched_at": utc_now()}
        writer.write(rec)
        ok += 1
        if resume:
            with done_path.open("a", encoding="utf-8") as f:
                f.write(f"{kp_id}\n")
        if verbose or i % 10 == 0:
            title = (rec.get("film") or {}).get("title_ru") or "-"
            print(f"[{i}/{len(ids)}] {kp_id}  {title}  (+{writer.count})", flush=True)

    writer.close()
    spent = time.monotonic() - started
    print(f"\nГотово: {ok} тайтлов за {spent:.1f} с → {writer.path}")
    print(f"Секции: {', '.join(sorted(sections)) or 'только карточка'}")
    return 0


# ---------------------------------------------------------------- interactive
def ask(prompt: str, default: str = "") -> str:
    val = input(prompt).strip()
    return val or default


def interactive() -> int:
    print("=" * 60)
    print("  R-Parser-Kinopoisk-Dump — что собирать?")
    print("=" * 60)
    print("  1. Всё (карточка + люди + серии + связи + факты + изображения)")
    print("  2. Только карточка фильма")
    print("  3. Карточка + люди (актёры/съёмочная группа)")
    print("  4. Карточка + сезоны/серии")
    print("  5. Карточка + связи (похожие/related)")
    print("  6. Карточка + факты/киноляпы")
    print("  7. Карточка + изображения (постер/кадры)")
    print("  8. Свой набор разделов")
    print("  0. Выход")
    choice = ask("Выбор: ", "1")
    if choice == "0":
        return 0
    presets = {
        "1": set(ALL_SECTIONS),
        "2": set(),
        "3": {"staff"},
        "4": {"seasons"},
        "5": {"similar", "relations"},
        "6": {"facts"},
        "7": {"stills"},
    }
    if choice == "8":
        print("Доступно:", ", ".join(ALL_SECTIONS))
        sections = {s.strip() for s in ask("Через запятую: ").split(",") if s.strip()}
    else:
        sections = presets.get(choice, set(ALL_SECTIONS))

    print("\nОткуда ID?")
    print("  1. Ввести вручную")
    print("  2. Из файла (по строке или JSONL с kp_id)")
    print("  3. Из SQLite (kp_catalog.sqlite3): первые N")
    src = ask("Выбор: ", "1")
    if src == "2":
        ids = ids_from_file(ask("Путь к файлу: "))
    elif src == "3":
        db = ask("Путь к kp_catalog.sqlite3: ", "../../Python/Telegram Bots/R_FilmsBot/kp_catalog.sqlite3")
        n = int(ask("Сколько тайтлов: ", "100") or "100")
        ids = ids_from_db(db, n)
    else:
        ids = parse_ids(ask("kp_id через запятую: "))
    if not ids:
        print("ID не заданы.")
        return 1

    out = Path(ask("Файл вывода [out.jsonl]: ", "out.jsonl"))
    rps = float(ask("Запросов/с [6]: ", "6") or "6")
    par = int(ask("Параллельно [8]: ", "8") or "8")
    shard = int(ask("Строк в части (0 — без разбивки) [0]: ", "0") or "0")
    return run(ids, sections, out, max_rps=rps, burst=12, parallel=par,
               retries=3, resume=False, shard_lines=shard, verbose=True)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="R-Parser-Kinopoisk-Dump")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--ids", help="kp_id через запятую")
    src.add_argument("--ids-file", help="файл со списком kp_id (или JSONL)")
    src.add_argument("--from-db", help="SQLite-каталог: взять kp_id из kp_films")
    p.add_argument("--limit", type=int, default=100, help="сколько из --from-db")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--where", default="", help="доп. WHERE для --from-db")
    p.add_argument("--sections", default="all",
                   help="all | none | список через запятую из " + ",".join(ALL_SECTIONS))
    p.add_argument("--out", "-o", default="out.jsonl")
    p.add_argument("--shard-lines", type=int, default=0, help="строк в части (0 — не резать)")
    p.add_argument("--max-rps", type=float, default=6.0)
    p.add_argument("--burst", type=int, default=12)
    p.add_argument("--parallel", type=int, default=8)
    p.add_argument("--retries", type=int, default=3)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args(argv)

    if not any([args.ids, args.ids_file, args.from_db]):
        return interactive()

    if args.ids:
        ids = parse_ids(args.ids)
    elif args.ids_file:
        ids = ids_from_file(args.ids_file)
    else:
        ids = ids_from_db(args.from_db, args.limit, args.offset, where=args.where)

    if args.sections == "all":
        sections = set(ALL_SECTIONS)
    elif args.sections == "none":
        sections = set()
    else:
        sections = {s.strip() for s in args.sections.split(",") if s.strip()} & set(ALL_SECTIONS)

    return run(ids, sections, Path(args.out), max_rps=args.max_rps, burst=args.burst,
               parallel=args.parallel, retries=args.retries, resume=args.resume,
               shard_lines=args.shard_lines, verbose=args.verbose)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    raise SystemExit(main())
