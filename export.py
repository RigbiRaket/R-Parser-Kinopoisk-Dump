#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-Parser-Kinopoisk-Dump — экспорт JSONL в другие форматы.

Читает вывод парсера (`*.jsonl` / `*.jsonl.gz`, в т.ч. все шарды сразу) и
сохраняет в:

  * sqlite  — нормализованная БД (.sqlite3);
  * sql     — SQL-дамп (.sql) для SQLite/MySQL/PostgreSQL (без драйверов);
  * csv     — папка с одним файлом на таблицу;
  * xlsx    — Excel (встроенный writer, без сторонних библиотек);
  * json    — JSON-массив;
  * ndjson  — как есть (копия/переупаковка);
  * parquet — если установлен `pyarrow`.

Запуск:
  python export.py --input "dump/*.jsonl.gz" --format sqlite -o dump/kp.sqlite3
  python export.py           # интерактивное меню
"""
from __future__ import annotations

import argparse
import csv
import glob
import gzip
import json
import sqlite3
import sys
import time
import zipfile
from pathlib import Path

# ---------------------------------------------------------------- схема таблиц
FILM_COLUMNS = [
    "content_type", "title_ru", "title_original", "title_localized",
    "year", "production_year", "short_description", "description", "slogan",
    "rating_kp", "rating_kp_count", "rating_imdb", "rating_imdb_count",
    "rating_critics_ru", "rating_critics_ru_count", "rating_critics_world",
    "rating_critics_world_count", "reviews_count", "planned_to_watch_count",
    "top250_rank", "top10_rank",
    "duration_minutes", "age_rating", "mpaa_rating", "is_imax", "is_3d",
    "premiere_world", "premiere_ru", "premiere_digital", "status",
    "is_released", "poster_url", "backdrop_url", "trailer_url", "logo_url",
    "content_id", "seasons_count", "episodes_count", "audience_count",
    "related_count", "keywords_count", "trailers_count", "soundtracks_count",
    "posts_count", "premieres_count", "images_total",
    "genres_json", "countries_json", "studios_json", "box_office_json",
    "source_url",
]

SCHEMA: dict[str, list[str]] = {
    "kp_films": ["kp_id"] + FILM_COLUMNS
                + ["fetched_at", "not_found", "is_series", "apollo_strategy"],
    "kp_credits": ["kp_id", "role_type", "name", "character_name",
                   "person_id", "order_no"],
    "kp_seasons": ["kp_id", "season_number", "title", "year",
                   "episodes_count", "description"],
    "kp_episodes": ["kp_id", "season_number", "episode_number", "title",
                    "release_date", "duration_minutes", "description"],
    "kp_similar": ["kp_id", "similar_kp_id", "relation", "order_no"],
    "kp_facts": ["kp_id", "text", "type", "spoiler", "order_no"],
    "kp_images": ["kp_id", "image_type", "url", "order_no"],
    "kp_awards": ["kp_id", "award", "year", "nomination", "win", "movie_kp_id"],
    "kp_reviews": ["kp_id", "author", "title", "text", "date", "type"],
    "kp_keywords": ["kp_id", "keyword", "keyword_id", "order_no"],
    "kp_videos": ["kp_id", "video_id", "title", "type", "url", "order_no"],
    "kp_gallery": ["kp_id", "image_type", "picture_id", "url", "width",
                   "height", "order_no"],
    "kp_persons": ["kp_id", "person_id", "name", "name_original", "gender",
                   "height_cm", "age", "birth_date", "death_date",
                   "birth_place", "zodiac", "marriages_count",
                   "professions_json", "filmography_json", "awards_json"],
    "kp_watch": ["kp_id", "service", "service_id", "url", "logo_url",
                 "order_no"],
    "kp_audience": ["kp_id", "country", "count", "order_no"],
    "kp_releases": ["kp_id", "type", "date", "releaser_ids"],
}

_INT_SUFFIX = ("_id", "_count")
_INT_EXACT = {
    "year", "production_year", "season_number", "episode_number", "order_no",
    "top250_rank", "top10_rank", "is_imax", "is_3d", "is_released",
    "not_found", "is_series", "win", "spoiler", "height_cm", "age",
    "marriages_count", "images_total", "seasons_count", "episodes_count",
    "duration_minutes", "width", "height", "video_id", "picture_id",
}


def sql_type(col: str) -> str:
    if col == "content_id":
        return "TEXT"
    if col in _INT_EXACT or col.endswith(_INT_SUFFIX):
        return "INTEGER"
    if col.startswith("rating_"):
        return "REAL"
    return "TEXT"


def _j(obj) -> str | None:
    if obj is None:
        return None
    if isinstance(obj, str):
        return obj
    return json.dumps(obj, ensure_ascii=False)


# ------------------------------------------------------- извлечение строк из record
def extract(rec: dict) -> dict[str, list[dict]]:
    kp = rec.get("kp_id")
    film = rec.get("film") or {}
    out: dict[str, list[dict]] = {}

    row = {c: film.get(c) for c in FILM_COLUMNS}
    row["kp_id"] = kp
    row["fetched_at"] = rec.get("fetched_at")
    row["not_found"] = int(bool(rec.get("not_found")))
    row["is_series"] = int(bool(rec.get("is_series")))
    row["apollo_strategy"] = rec.get("apollo_strategy")
    out["kp_films"] = [row]

    out["kp_credits"] = [
        {"kp_id": kp, "role_type": c.get("role_type"), "name": c.get("name"),
         "character_name": c.get("character_name"),
         "person_id": c.get("person_id"), "order_no": c.get("order_no")}
        for c in (rec.get("credits") or [])]

    out["kp_seasons"] = [
        {"kp_id": kp, "season_number": s.get("season_number"),
         "title": s.get("title"), "year": s.get("year"),
         "episodes_count": s.get("episodes_count"),
         "description": s.get("description")}
        for s in (rec.get("seasons") or [])]

    out["kp_episodes"] = [
        {"kp_id": kp, "season_number": e.get("season_number"),
         "episode_number": e.get("episode_number"), "title": e.get("title"),
         "release_date": e.get("release_date"),
         "duration_minutes": e.get("duration_minutes"),
         "description": e.get("description")}
        for e in (rec.get("episodes") or [])]

    out["kp_similar"] = [
        {"kp_id": kp, "similar_kp_id": s.get("similar_kp_id"),
         "relation": s.get("relation"), "order_no": s.get("order_no")}
        for s in (rec.get("similar") or [])]

    out["kp_facts"] = [
        {"kp_id": kp, "text": f.get("text"), "type": f.get("type"),
         "spoiler": int(bool(f.get("spoiler"))), "order_no": f.get("order_no")}
        for f in (rec.get("facts") or [])]

    out["kp_images"] = [
        {"kp_id": kp, "image_type": i.get("image_type"), "url": i.get("url"),
         "order_no": i.get("order_no")}
        for i in (rec.get("images") or [])]

    out["kp_awards"] = [
        {"kp_id": kp, "award": a.get("award"), "year": a.get("year"),
         "nomination": a.get("nomination"), "win": int(bool(a.get("win"))),
         "movie_kp_id": a.get("kp_id")}
        for a in (rec.get("awards") or [])]

    out["kp_reviews"] = [
        {"kp_id": kp, "author": r.get("author"), "title": r.get("title"),
         "text": r.get("text"), "date": r.get("date"), "type": r.get("type")}
        for r in (rec.get("reviews") or [])]

    out["kp_keywords"] = [
        {"kp_id": kp, "keyword": k.get("keyword"),
         "keyword_id": k.get("keyword_id"), "order_no": k.get("order_no")}
        for k in (rec.get("keywords") or [])]

    out["kp_videos"] = [
        {"kp_id": kp, "video_id": v.get("video_id"), "title": v.get("title"),
         "type": v.get("type"), "url": v.get("url"),
         "order_no": v.get("order_no")}
        for v in (rec.get("videos") or [])]

    out["kp_gallery"] = [
        {"kp_id": kp, "image_type": g.get("image_type"),
         "picture_id": g.get("picture_id"), "url": g.get("url"),
         "width": g.get("width"), "height": g.get("height"),
         "order_no": g.get("order_no")}
        for g in (rec.get("gallery") or [])]

    out["kp_persons"] = [
        {"kp_id": kp, "person_id": p.get("person_id"), "name": p.get("name"),
         "name_original": p.get("name_original"), "gender": p.get("gender"),
         "height_cm": p.get("height_cm"), "age": p.get("age"),
         "birth_date": p.get("birth_date"), "death_date": p.get("death_date"),
         "birth_place": p.get("birth_place"), "zodiac": p.get("zodiac"),
         "marriages_count": p.get("marriages_count"),
         "professions_json": _j(p.get("professions")),
         "filmography_json": _j(p.get("filmography")),
         "awards_json": _j(p.get("awards"))}
        for p in (rec.get("persons") or [])]

    out["kp_watch"] = [
        {"kp_id": kp, "service": s.get("service"),
         "service_id": s.get("service_id"), "url": s.get("url"),
         "logo_url": s.get("logo_url"), "order_no": s.get("order_no")}
        for s in ((rec.get("watch") or {}).get("services") or [])]

    out["kp_audience"] = [
        {"kp_id": kp, "country": a.get("country"), "count": a.get("count"),
         "order_no": a.get("order_no")}
        for a in (rec.get("audience") or [])]

    out["kp_releases"] = [
        {"kp_id": kp, "type": r.get("type"), "date": r.get("date"),
         "releaser_ids": _j(r.get("releaser_ids"))}
        for r in (rec.get("releases") or [])]
    return out


# ---------------------------------------------------------------- чтение входа
def resolve_inputs(specs: list[str]) -> list[Path]:
    paths: list[Path] = []
    for spec in specs:
        p = Path(spec)
        if p.is_dir():
            paths += sorted(p.glob("*.jsonl")) + sorted(p.glob("*.jsonl.gz"))
        elif any(ch in spec for ch in "*?["):
            paths += [Path(x) for x in sorted(glob.glob(spec, recursive=True))]
        elif p.exists():
            paths.append(p)
    # unique, stable
    seen, out = set(), []
    for p in paths:
        rp = str(p.resolve())
        if rp not in seen:
            seen.add(rp)
            out.append(p)
    return out


def iter_records(paths: list[Path], stats: dict | None = None):
    for path in paths:
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except Exception:  # noqa: BLE001
                    if stats is not None:
                        stats["skipped"] = stats.get("skipped", 0) + 1
                    continue


def _human_size(num: float) -> str:
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if num < 1024 or unit == "ТБ":
            return (f"{int(num)} {unit}" if unit == "Б"
                    else f"{num:.1f} {unit}")
        num /= 1024.0
    return f"{num:.1f} ТБ"


def _path_size(path: Path) -> int:
    try:
        if path.is_dir():
            total = 0
            for item in path.rglob("*"):
                if item.is_file():
                    try:
                        total += item.stat().st_size
                    except OSError:
                        pass
            return total
        return path.stat().st_size
    except OSError:
        return 0


# приблизительные коэффициенты «размер вывода / размер входного JSONL»
_EXPORT_SIZE_FACTOR = {
    "sqlite": 1.0, "sql": 1.25, "json": 1.05, "ndjson": 1.0,
    "csv": 1.15, "xlsx": 0.16, "parquet": 0.55,
}
# приблизительная скорость записи, байт/с
_EXPORT_SPEED = {
    "sqlite": 8e6, "sql": 6e6, "json": 25e6, "ndjson": 120e6,
    "csv": 15e6, "xlsx": 2.5e6, "parquet": 10e6,
}


def estimate_export(input_bytes: int, fmt: str) -> tuple[int, float]:
    """Грубая оценка (размер вывода, секунды) по размеру входа."""
    size = int(input_bytes * _EXPORT_SIZE_FACTOR.get(fmt, 1.0))
    seconds = input_bytes / _EXPORT_SPEED.get(fmt, 15e6)
    return size, seconds


# ---------------------------------------------------------------- sinks
class SqliteSink:
    name = "sqlite"

    def __init__(self, out: Path):
        self.out = out
        self.con = None
        self.buf: dict[str, list[tuple]] = {}

    def open(self):
        self.out.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(str(self.out))
        for table, cols in SCHEMA.items():
            decls = []
            for c in cols:
                if table == "kp_films" and c == "kp_id":
                    decls.append("kp_id INTEGER PRIMARY KEY")
                else:
                    decls.append(c)
            self.con.execute(
                f'CREATE TABLE IF NOT EXISTS "{table}" ({", ".join(decls)})')
        self.con.commit()

    def write(self, rec: dict):
        for table, rows in extract(rec).items():
            buf = self.buf.setdefault(table, [])
            cols = SCHEMA[table]
            for row in rows:
                buf.append(tuple(row.get(c) for c in cols))
            if len(buf) >= 1000:
                self._flush(table)

    def _flush(self, table: str):
        buf = self.buf.get(table)
        if not buf:
            return
        cols = SCHEMA[table]
        verb = "INSERT OR REPLACE" if table == "kp_films" else "INSERT"
        ph = ",".join("?" * len(cols))
        self.con.executemany(
            f'{verb} INTO "{table}" ({",".join(cols)}) VALUES ({ph})', buf)
        self.con.commit()
        buf.clear()

    def close(self):
        for table in list(self.buf):
            self._flush(table)
        if self.con:
            self.con.commit()
            self.con.close()


class SqlSink:
    """SQL-дамп (портативный; подходит для SQLite/PostgreSQL, MySQL)."""
    name = "sql"

    def __init__(self, out: Path, dialect: str = "sqlite"):
        self.out = out
        self.dialect = dialect
        self.fh = None
        q = "`" if dialect == "mysql" else '"'
        self.q = q

    def _ident(self, name: str) -> str:
        return f"{self.q}{name}{self.q}"

    def open(self):
        self.out.parent.mkdir(parents=True, exist_ok=True)
        self.fh = self.out.open("w", encoding="utf-8", newline="\n")
        for table, cols in SCHEMA.items():
            decls = [f"{self._ident(c)} {sql_type(c)}" for c in cols]
            if table == "kp_films":
                decls[0] = f"{self._ident('kp_id')} INTEGER PRIMARY KEY"
            self.fh.write(
                f"CREATE TABLE IF NOT EXISTS {self._ident(table)} "
                f"({', '.join(decls)});\n")

    @staticmethod
    def _lit(v) -> str:
        if v is None:
            return "NULL"
        if isinstance(v, bool):
            return "1" if v else "0"
        if isinstance(v, (int, float)):
            return str(v)
        s = str(v).replace("'", "''")
        return f"'{s}'"

    def write(self, rec: dict):
        for table, rows in extract(rec).items():
            cols = SCHEMA[table]
            col_list = ",".join(self._ident(c) for c in cols)
            for row in rows:
                vals = ",".join(self._lit(row.get(c)) for c in cols)
                self.fh.write(
                    f"INSERT INTO {self._ident(table)} ({col_list}) "
                    f"VALUES ({vals});\n")

    def close(self):
        if self.fh:
            self.fh.close()


class CsvSink:
    name = "csv"

    def __init__(self, out: Path):
        self.out = out
        self.handles: dict[str, object] = {}
        self.writers: dict[str, csv.writer] = {}
        self.wrote_header: set[str] = set()

    def open(self):
        self.out.mkdir(parents=True, exist_ok=True)

    def _writer(self, table: str):
        if table not in self.writers:
            fh = (self.out / f"{table}.csv").open(
                "w", encoding="utf-8-sig", newline="")
            self.handles[table] = fh
            self.writers[table] = csv.writer(fh)
        return self.writers[table]

    def write(self, rec: dict):
        for table, rows in extract(rec).items():
            if not rows:
                continue
            w = self._writer(table)
            cols = SCHEMA[table]
            if table not in self.wrote_header:
                w.writerow(cols)
                self.wrote_header.add(table)
            for row in rows:
                w.writerow([row.get(c) for c in cols])

    def close(self):
        for fh in self.handles.values():
            fh.close()


class JsonSink:
    name = "json"

    def __init__(self, out: Path, as_array: bool = True):
        self.out = out
        self.as_array = as_array
        self.fh = None
        self.first = True

    def open(self):
        self.out.parent.mkdir(parents=True, exist_ok=True)
        self.fh = self.out.open("w", encoding="utf-8", newline="\n")
        if self.as_array:
            self.fh.write("[\n")

    def write(self, rec: dict):
        if self.as_array:
            self.fh.write(("" if self.first else ",\n")
                          + json.dumps(rec, ensure_ascii=False))
            self.first = False
        else:
            self.fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def close(self):
        if self.fh:
            if self.as_array:
                self.fh.write("\n]\n")
            self.fh.close()


def _xml_escape(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _col_letter(idx: int) -> str:
    s = ""
    while idx:
        idx, r = divmod(idx - 1, 26)
        s = chr(65 + r) + s
    return s


def _sheet_name(name: str, used: set) -> str:
    safe = "".join(ch for ch in name if ch not in '[]:*?/\\')[:31] or "sheet"
    base, i = safe, 1
    while safe in used:
        i += 1
        safe = f"{base[:28]}_{i}"
    used.add(safe)
    return safe


def write_xlsx(path: Path, sheets: list[tuple[str, list[str], list[list]]]):
    """Минимальный .xlsx без сторонних библиотек (inline strings)."""
    used: set = set()
    sheets = [(_sheet_name(n, used), cols, rows) for n, cols, rows in sheets]

    def cell(r: int, c: int, v) -> str:
        ref = f"{_col_letter(c)}{r}"
        if v is None:
            return ""
        if isinstance(v, bool):
            v = int(v)
        if isinstance(v, (int, float)):
            return f'<c r="{ref}"><v>{v}</v></c>'
        return (f'<c r="{ref}" t="inlineStr"><is>'
                f'<t xml:space="preserve">{_xml_escape(str(v))}</t></is></c>')

    def sheet_xml(cols, rows) -> str:
        parts = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
                 '<worksheet xmlns="http://schemas.openxmlformats.org/'
                 'spreadsheetml/2006/main"><sheetData>',
                 '<row r="1">' + "".join(cell(1, j, c)
                                         for j, c in enumerate(cols, 1))
                 + '</row>']
        for i, row in enumerate(rows, 2):
            parts.append(f'<row r="{i}">'
                         + "".join(cell(i, j, v) for j, v in enumerate(row, 1))
                         + '</row>')
        parts.append('</sheetData></worksheet>')
        return "".join(parts)

    n = len(sheets)
    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
        f'ContentType="application/vnd.openxmlformats-officedocument.'
        f'spreadsheetml.worksheet+xml"/>' for i in range(1, n + 1))
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        'content-types">'
        '<Default Extension="rels" ContentType="application/vnd.'
        'openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        + overrides + '</Types>')
    rels_root = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
        '2006/relationships"><Relationship Id="rId1" Type="http://schemas.'
        'openxmlformats.org/officeDocument/2006/relationships/officeDocument"'
        ' Target="xl/workbook.xml"/></Relationships>')
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/'
        '2006/main" xmlns:r="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships"><sheets>'
        + "".join(f'<sheet name="{_xml_escape(name)}" sheetId="{i}" '
                  f'r:id="rId{i}"/>' for i, (name, _, _) in enumerate(sheets, 1))
        + '</sheets></workbook>')
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
        '2006/relationships">'
        + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.'
                  f'openxmlformats.org/officeDocument/2006/relationships/'
                  f'worksheet" Target="worksheets/sheet{i}.xml"/>'
                  for i in range(1, n + 1))
        + '</Relationships>')

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels_root)
        z.writestr("xl/workbook.xml", workbook)
        z.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        for i, (_, cols, rows) in enumerate(sheets, 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", sheet_xml(cols, rows))


class XlsxSink:
    name = "xlsx"

    def __init__(self, out: Path, limit: int = 0):
        self.out = out
        self.limit = limit
        self.rows: dict[str, list[list]] = {}

    def open(self):
        pass

    def write(self, rec: dict):
        for table, rows in extract(rec).items():
            buf = self.rows.setdefault(table, [])
            for row in rows:
                if self.limit and len(buf) >= self.limit:
                    continue
                buf.append([row.get(c) for c in SCHEMA[table]])

    def close(self):
        sheets = [(t, SCHEMA[t], self.rows[t]) for t in SCHEMA if self.rows.get(t)]
        write_xlsx(self.out, sheets)


class ParquetSink:
    name = "parquet"

    def __init__(self, out: Path):
        self.out = out
        self.rows: dict[str, list[dict]] = {}

    def open(self):
        try:
            import pyarrow  # noqa: F401
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(
                "для parquet нужен пакет pyarrow: pip install pyarrow") from e
        self.out.mkdir(parents=True, exist_ok=True)

    def write(self, rec: dict):
        for table, rows in extract(rec).items():
            self.rows.setdefault(table, []).extend(rows)

    def close(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        for table, rows in self.rows.items():
            if not rows:
                continue
            cols = SCHEMA[table]
            table_obj = pa.table({c: [r.get(c) for r in rows] for c in cols})
            pq.write_table(table_obj, self.out / f"{table}.parquet")


def make_sink(fmt: str, out: Path, *, dialect: str = "sqlite",
              limit: int = 0) -> object:
    if fmt == "sqlite":
        return SqliteSink(out)
    if fmt == "sql":
        return SqlSink(out, dialect)
    if fmt == "csv":
        return CsvSink(out)
    if fmt == "json":
        return JsonSink(out, as_array=True)
    if fmt == "ndjson":
        return JsonSink(out, as_array=False)
    if fmt == "xlsx":
        return XlsxSink(out, limit)
    if fmt == "parquet":
        return ParquetSink(out)
    raise ValueError(f"неизвестный формат: {fmt}")


FORMATS = {
    "sqlite": "БД SQLite (.sqlite3)",
    "sql": "SQL-дамп (.sql) для SQLite/MySQL/PostgreSQL",
    "csv": "папка с CSV (один файл на таблицу)",
    "xlsx": "Excel (.xlsx)",
    "json": "JSON-массив",
    "ndjson": "NDJSON (как есть)",
    "parquet": "Parquet (нужен pyarrow)",
}


def run_export(input_specs: list[str], fmt: str, out: Path, *,
               dialect: str = "sqlite", limit: int = 0) -> int:
    paths = resolve_inputs(input_specs)
    if not paths:
        print("Не найдено входных файлов — экспорт не выполняется.")
        return 1
    in_bytes = sum(_path_size(p) for p in paths)
    est_size, est_secs = estimate_export(in_bytes, fmt)
    print(f"Вход: {len(paths)} файл(ов), {_human_size(in_bytes)} → "
          f"формат {fmt} → {out}")
    print(f"  оценка: ~{_human_size(est_size)}, ~{est_secs:.0f} с")
    sink = make_sink(fmt, out, dialect=dialect, limit=limit)
    sink.open()
    started = time.monotonic()
    stats: dict = {}
    n = 0
    try:
        for rec in iter_records(paths, stats):
            sink.write(rec)
            n += 1
            if limit and n >= limit:
                break
            if n % 1000 == 0:
                print(f"  обработано {n}", flush=True)
    finally:
        sink.close()
    spent = time.monotonic() - started
    out_size = _path_size(out)
    print(f"Готово: {n} записей за {spent:.1f} с → {out} "
          f"(~{_human_size(out_size)})")
    if stats.get("skipped"):
        print(f"  пропущено битых строк: {stats['skipped']} (не JSON)")
    return 0


def interactive() -> int:
    print("=" * 60)
    print("  R-Parser-Kinopoisk-Dump — экспорт в другой формат")
    print("=" * 60)
    print("Форматы:")
    items = list(FORMATS.items())
    for i, (key, desc) in enumerate(items, 1):
        print(f"  {i}. {key:8} — {desc}")
    choice = input("Выбор формата [1]: ").strip() or "1"
    try:
        fmt = items[int(choice) - 1][0]
    except (ValueError, IndexError):
        fmt = "sqlite"
    inp = input("Вход (файл/папка/маска) [dump/*.jsonl*]: ").strip() \
        or "dump/*.jsonl*"
    default_out = {
        "sqlite": "dump/kinopoisk.sqlite3", "sql": "dump/kinopoisk.sql",
        "csv": "dump/csv", "xlsx": "dump/kinopoisk.xlsx",
        "json": "dump/kinopoisk.json", "ndjson": "dump/kinopoisk.ndjson",
        "parquet": "dump/parquet",
    }[fmt]
    out = Path(input(f"Вывод [{default_out}]: ").strip() or default_out)
    limit = int(input("Лимит записей (0 — все): ").strip() or "0")
    dialect = "sqlite"
    if fmt == "sql":
        dialect = input("Диалект sql (sqlite/mysql/postgres) [sqlite]: ").strip() \
            or "sqlite"
    return run_export([inp], fmt, out, dialect=dialect, limit=limit)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Экспорт JSONL парсера в другие форматы")
    p.add_argument("--input", "-i", action="append", default=None,
                   help="вход: файл, папка или маска (можно несколько)")
    p.add_argument("--format", "-f", choices=list(FORMATS), default=None)
    p.add_argument("--out", "-o", default=None, help="файл или папка вывода")
    p.add_argument("--dialect", choices=["sqlite", "mysql", "postgres"],
                   default="sqlite", help="диалект для --format sql")
    p.add_argument("--limit", type=int, default=0, help="лимит записей (0 — все)")
    args = p.parse_args(argv)

    if not args.input or not args.format:
        return interactive()

    out = args.out or {
        "sqlite": "dump/kinopoisk.sqlite3", "sql": "dump/kinopoisk.sql",
        "csv": "dump/csv", "xlsx": "dump/kinopoisk.xlsx",
        "json": "dump/kinopoisk.json", "ndjson": "dump/kinopoisk.ndjson",
        "parquet": "dump/parquet",
    }[args.format]
    return run_export(args.input, args.format, Path(out),
                      dialect=args.dialect, limit=args.limit)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    raise SystemExit(main())
