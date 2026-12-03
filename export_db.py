#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Экспорт каталога Кинопоиска (SQLite) в JSONL.

Использование:
    python export_db.py --db kp_catalog.sqlite3 --out example_dump/tables --limit 50
    python export_db.py --db kp_catalog.sqlite3 --out build/full --gzip

Пишет по файлу на таблицу (`<table>.jsonl` или `<table>.jsonl.gz`), плюс
`manifest.json` со счётчиками, размерами и sha256. FTS-индексы и служебные
таблицы SQLite пропускаются.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

SKIP_PREFIX = ("sqlite_", "kp_films_fts", "discovered_films_fts")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def table_names(conn: sqlite3.Connection) -> list[str]:
    names = []
    for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        if name.startswith(SKIP_PREFIX):
            continue
        names.append(name)
    return names


def export_table(conn, table: str, out_dir: Path, limit: int, gz: bool):
    suffix = ".jsonl.gz" if gz else ".jsonl"
    path = out_dir / f"{table}{suffix}"
    h = hashlib.sha256()
    rows = 0
    opener = (lambda p: gzip.open(p, "wt", encoding="utf-8", newline="\n")) if gz \
        else (lambda p: open(p, "w", encoding="utf-8", newline="\n"))
    conn.row_factory = sqlite3.Row
    sql = f'SELECT * FROM "{table}"'
    if limit and limit > 0:
        sql += f" LIMIT {int(limit)}"
    with opener(path) as f:
        for row in conn.execute(sql):
            line = json.dumps(dict(row), ensure_ascii=False) + "\n"
            f.write(line)
            h.update(line.encode("utf-8"))
            rows += 1
    return {"rows": rows, "bytes": path.stat().st_size, "sha256": h.hexdigest(),
            "file": path.name}


def main() -> int:
    p = argparse.ArgumentParser(description="Экспорт каталога в JSONL")
    p.add_argument("--db", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--limit", type=int, default=0, help="строк на таблицу (0 — все)")
    p.add_argument("--gzip", action="store_true")
    p.add_argument("--tables", default="", help="список таблиц через запятую")
    args = p.parse_args()

    db = Path(args.db)
    if not db.exists():
        raise SystemExit(f"нет базы: {db}")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    names = table_names(conn)
    if args.tables:
        wanted = {t.strip() for t in args.tables.split(",") if t.strip()}
        names = [n for n in names if n in wanted]

    manifest = {
        "generated_at": utc_now(),
        "source_db": db.name,
        "source_bytes": db.stat().st_size,
        "limit_per_table": args.limit,
        "gzip": bool(args.gzip),
        "tables": {},
    }
    print(f"db: {db} ({db.stat().st_size/2**30:.2f} GB), tables: {len(names)}")
    for i, name in enumerate(names, 1):
        info = export_table(conn, name, out, args.limit, args.gzip)
        manifest["tables"][name] = info
        print(f"  [{i}/{len(names)}] {name:24} rows={info['rows']:>10} "
              f"bytes={info['bytes']:>12}", flush=True)
    conn.close()

    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    total = sum(t["bytes"] for t in manifest["tables"].values())
    rows = sum(t["rows"] for t in manifest["tables"].values())
    print(f"\nИтого: {rows:,} строк, {total/2**20:.1f} МБ → {out}")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    raise SystemExit(main())