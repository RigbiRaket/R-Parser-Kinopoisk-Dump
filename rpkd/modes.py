from __future__ import annotations

from .base import *  # noqa: F401,F403
from .client import *  # noqa: F401,F403
from .parsers import *  # noqa: F401,F403
def search_titles(query: str, *, sort: str = "relevant", limit: int = 0,
                  client=None, per_request: int = 100) -> list[dict]:
    """Поиск тайтлов по строке на сайте (SERP) с пагинацией."""
    if client is None:
        client = HtmlClient(max_rps=3, burst=3)
    rows: list[dict] = []
    seen: set[int] = set()
    page = 1
    while True:
        url = SEARCH_PAGE.format(query=quote(query, safe=""), sort=sort,
                                 page=page)
        html = client.get(url)
        if not html:
            break
        batch = parse_search_page(html)
        new = [r for r in batch if r["kp_id"] not in seen]
        for r in new:
            seen.add(r["kp_id"])
        rows.extend(new)
        if limit and len(rows) >= limit:
            break
        if not batch or len(batch) < per_request:
            break
        page += 1
        if page > 50:
            break
    for i, r in enumerate(rows, 1):
        r["order_no"] = i
    return rows[:limit] if limit else rows


def parse_list_page(html: str) -> list[dict]:
    """Краткие карточки со страницы подборки `/lists/...`."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[int] = set()
    for el in soup.select('[data-test-id="movie-list-item"]'):
        href = kind = None
        mid = None
        for a in el.select("a[href]"):
            m = re.match(r"^/(film|series)/(\d+)/", a["href"])
            if m:
                href, kind, mid = a["href"], m.group(1), int(m.group(2))
                break
        if not href or mid is None or mid in seen:
            continue
        seen.add(mid)

        title_el = el.select_one('span[class*="mainTitle"]')
        sec_title = el.select_one('span[class*="secondaryTitle"]')
        sec_text = el.select_one('span[class*="secondaryText"]')
        rank_el = el.select_one('[class*="position"]')
        info = [x.get_text(" ", strip=True)
                for x in el.select('[class*="truncatedText"]')]

        sec_txt = sec_text.get_text(" ", strip=True) if sec_text else ""
        ym = re.search(r"(\d{4})", sec_txt)
        year = int(ym.group(1)) if ym else None
        duration = None
        dm = re.search(r"(\d+)\s*ч\s*(\d+)\s*мин", sec_txt)
        if dm:
            duration = int(dm.group(1)) * 60 + int(dm.group(2))
        else:
            dm = re.search(r"(\d+)\s*мин", sec_txt)
            if dm:
                duration = int(dm.group(1))

        countries: list[str] = []
        genres: list[str] = []
        director = None
        actors: list[str] = []
        if info:
            main = info[0]
            if "Режиссёр:" in main:
                left, director = main.split("Режиссёр:", 1)
                director = director.strip(" .")
            else:
                left = main
            parts = [p.strip() for p in left.split("•") if p.strip()]
            if parts:
                countries = [parts[0]]
            if len(parts) > 1:
                genres = [g.strip() for g in parts[1].split(",") if g.strip()]
        if len(info) > 1 and info[1].startswith("В ролях:"):
            actors = [a.strip() for a in info[1][len("В ролях:"):].split(",")
                      if a.strip()]

        poster = None
        img = el.select_one("img")
        if img is not None:
            poster = _abs_url(img.get("src"))

        rating = None
        rv = el.select_one('[class*="kinopoiskValue"]')
        if rv is not None:
            rm = re.search(r"\d+[.,]\d+", rv.get_text(" ", strip=True))
            if rm:
                rating = float(rm.group(0).replace(",", "."))

        rank_txt = rank_el.get_text(strip=True) if rank_el else ""
        rows.append({
            "kp_id": mid,
            "content_type": "series" if kind == "series" else "film",
            "rank": int(rank_txt) if rank_txt.isdigit() else None,
            "title_ru": title_el.get_text(" ", strip=True) if title_el else None,
            "title_original": (sec_title.get_text(" ", strip=True)
                               if sec_title else None),
            "year": year,
            "duration_minutes": duration,
            "rating_kp": rating,
            "countries": countries or None,
            "genres": genres or None,
            "directors": [director] if director else None,
            "actors": actors or None,
            "poster_url": poster,
            "url": f"{BASE}/{kind}/{mid}/",
            "order_no": len(rows) + 1,
        })
    return rows


def fetch_list(name: str, *, limit: int = 0, client=None,
               per_page: int = LIST_PAGE_SIZE) -> list[dict]:
    """Подборка Кинопоиска (`top250`, `popular`, `series/top250`, …)."""
    if client is None:
        client = HtmlClient(max_rps=3, burst=3)
    path = name if "/" in name else f"movies/{name}"
    rows: list[dict] = []
    seen: set[int] = set()
    page = 1
    while True:
        url = LIST_URL.format(path=path) + (f"?page={page}" if page > 1 else "")
        html = client.get(url)
        if not html:
            break
        batch = parse_list_page(html)
        new = [r for r in batch if r["kp_id"] not in seen]
        for r in new:
            seen.add(r["kp_id"])
        rows.extend(new)
        if limit and len(rows) >= limit:
            break
        if not batch or len(batch) < per_page:
            break
        page += 1
        if page > 50:
            break
    for i, r in enumerate(rows, 1):
        r["order_no"] = i
    return rows[:limit] if limit else rows


def parse_dictionaries(html: str) -> list[dict]:
    """Справочники (жанры, страны, годы, MPAA, типы) с формы `/s/`."""
    soup = BeautifulSoup(html, "lxml")
    mapping = {
        "m_act[genre][]": "genre",
        "m_act[country]": "country",
        "m_act[mpaa]": "mpaa",
        "m_act[from_year]": "year",
    }
    rows: list[dict] = []
    seen: set[tuple] = set()
    for sel in soup.find_all("select"):
        name = sel.get("name") or sel.get("id")
        dtype = mapping.get(name)
        if dtype is None and name == "m_act[content_find]":
            dtype = "content_type"
        if not dtype:
            continue
        for opt in sel.find_all("option"):
            val = opt.get("value")
            if not val:
                continue
            label = clean(opt.get_text(" ", strip=True)) or val
            key = (dtype, str(val))
            if key in seen:
                continue
            seen.add(key)
            rows.append({"dict_type": dtype, "id": str(val), "name": label,
                         "order_no": len(rows) + 1})
    return rows


def dictionary_maps(client=None) -> dict[str, dict[str, str]]:
    """Карты «название → id» из справочников `/s/`."""
    if client is None:
        client = HtmlClient(max_rps=3, burst=3)
    html = client.get(DICT_PAGE)
    maps: dict[str, dict[str, str]] = {}
    for r in (parse_dictionaries(html) if html else []):
        maps.setdefault(r["dict_type"], {})[r["name"].lower()] = r["id"]
    return maps


def _dict_id(maps, dtype: str, value) -> str:
    v = str(value).strip()
    if v.isdigit():
        return v
    return ((maps or {}).get(dtype) or {}).get(v.lower(), v)


def build_catalog_params(*, genres=None, country=None, year_from=None,
                         year_to=None, mpaa=None, content_type=None,
                         company=None, page: int = 1, maps=None) -> dict:
    p = {
        "level": "7", "from": "forma", "result": "adv",
        "m_act[from]": "forma", "m_act[what]": "content",
        "m_act[genre_and]": "on",
    }
    if genres:
        ids = [_dict_id(maps, "genre", g) for g in genres if str(g).strip()]
        if ids:
            p["m_act[genre][]"] = ids
    if country:
        p["m_act[country]"] = _dict_id(maps, "country", country)
    if year_from:
        p["m_act[from_year]"] = str(year_from)
    if year_to:
        p["m_act[to_year]"] = str(year_to)
    if mpaa:
        p["m_act[mpaa]"] = str(mpaa)
    if content_type:
        p["m_act[content_find]"] = content_type
    if company:
        p["m_act[company]"] = str(company)
    if page > 1:
        p["page"] = str(page)
    return p


def fetch_catalog(*, limit: int = 100, client=None, maps=None,
                  per_page: int = CATALOG_PAGE_SIZE, **filters) -> list[dict]:
    """Каталог с фильтрами через `/index.php?result=adv` (SERP)."""
    if client is None:
        client = HtmlClient(max_rps=3, burst=3)
    rows: list[dict] = []
    seen: set[int] = set()
    page = 1
    while True:
        params = build_catalog_params(page=page, maps=maps, **filters)
        html = client.get(CATALOG_URL, params=params)
        if not html:
            break
        batch = parse_search_page(html)
        new = [r for r in batch if r["kp_id"] not in seen]
        for r in new:
            seen.add(r["kp_id"])
        rows.extend(new)
        if limit and len(rows) >= limit:
            break
        if not new:
            break
        page += 1
        if page > 1000:
            break
    for i, r in enumerate(rows, 1):
        r["order_no"] = i
    return rows[:limit] if limit else rows


def random_ids_from_db(db_path: str, n: int) -> list[int]:
    uri = f"file:{Path(db_path).as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        return [int(r[0]) for r in
                con.execute("SELECT kp_id FROM kp_films ORDER BY RANDOM() LIMIT ?",
                            (max(1, n),))]
    finally:
        con.close()


def _load_external_cache(path) -> dict:
    cache: dict = {}
    if not path:
        return cache
    p = Path(path)
    if not p.exists():
        return cache
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        kp = obj.get("kp_id")
        if kp is not None:
            cache[str(kp)] = obj
    return cache


def _save_external_cache(path, cache: dict) -> None:
    if not path:
        return
    def _key(x):
        return int(x) if str(x).isdigit() else 0
    with Path(path).open("w", encoding="utf-8", newline="\n") as f:
        for kp in sorted(cache, key=_key):
            f.write(json.dumps(cache[kp], ensure_ascii=False) + "\n")


def _parse_wikidata(data) -> dict:
    out: dict = {}
    bindings = (((data or {}).get("results") or {}).get("bindings") or [])
    for b in bindings:
        kp = str((b.get("kp") or {}).get("value") or "").strip()
        if not kp:
            continue
        row = out.setdefault(kp, {
            "kp_id": int(kp) if kp.isdigit() else kp,
            "wikidata_id": None, "imdb_id": None,
            "tmdb_movie_id": None, "tmdb_tv_id": None,
        })
        if b.get("imdb"):
            row["imdb_id"] = b["imdb"]["value"]
        if b.get("tmdb"):
            row["tmdb_movie_id"] = as_int(b["tmdb"]["value"])
        if b.get("tmdbTv"):
            row["tmdb_tv_id"] = as_int(b["tmdbTv"]["value"])
        if b.get("wd"):
            row["wikidata_id"] = b["wd"]["value"]
    return out


def fetch_external_ids(ids, *, batch: int = 50,
                       cache_path: str = EXTERNAL_CACHE_DEFAULT,
                       timeout: float = 60.0, verbose: bool = False) -> dict:
    """IMDb/TMDB ID через Wikidata (P2603 → P345/P4947/P4983)."""
    cache = _load_external_cache(cache_path)
    pending: list[str] = []
    seen: set[str] = set()
    for kp in ids:
        s = str(int(kp))
        if s in seen:
            continue
        seen.add(s)
        if s not in cache:
            pending.append(s)

    sess = requests.Session()
    sess.headers.update({"User-Agent": WIKIDATA_UA,
                         "Accept": "application/sparql-results+json"})
    step = max(1, int(batch))
    for i in range(0, len(pending), step):
        chunk = pending[i:i + step]
        values = " ".join(f'"{x}"' for x in chunk)
        query = ("SELECT ?kp ?imdb ?tmdb ?tmdbTv ?wd WHERE { "
                 "VALUES ?kp { " + values + " } "
                 "?film wdt:P2603 ?kp . "
                 "OPTIONAL { ?film wdt:P345 ?imdb } "
                 "OPTIONAL { ?film wdt:P4947 ?tmdb } "
                 "OPTIONAL { ?film wdt:P4983 ?tmdbTv } "
                 'BIND(REPLACE(STR(?film), ".*/", "") AS ?wd) }')
        found: dict = {}
        try:
            r = sess.get(WIKIDATA_SPARQL,
                         params={"query": query, "format": "json"},
                         timeout=timeout)
            if r.status_code == 200:
                found = _parse_wikidata(r.json())
            elif verbose:
                print(f"    wikidata HTTP {r.status_code}")
        except Exception as exc:  # noqa: BLE001
            if verbose:
                print(f"    wikidata error: {type(exc).__name__}")
        for kp in chunk:
            cache[kp] = found.get(kp) or {
                "kp_id": int(kp), "wikidata_id": None, "imdb_id": None,
                "tmdb_movie_id": None, "tmdb_tv_id": None,
            }
        _save_external_cache(cache_path, cache)
        if verbose:
            print(f"    wikidata: {min(i + step, len(pending))}/{len(pending)}")
        time.sleep(0.5)

    result: dict = {}
    for kp in ids:
        s = str(int(kp))
        if s in cache:
            result[int(kp)] = cache[s]
    return result


def merge_external_ids(src_path, out_path, mapping: dict) -> int:
    """Дописать `external_ids` в JSONL-дамп."""
    src = Path(src_path)
    dst = Path(out_path)
    tmp = dst.with_name(dst.name + ".tmp")
    updated = 0
    with src.open("r", encoding="utf-8") as f, \
            tmp.open("w", encoding="utf-8", newline="\n") as g:
        for line in f:
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except Exception:  # noqa: BLE001
                g.write(line)
                continue
            kp = obj.get("kp_id")
            ext = None
            if kp is not None:
                try:
                    ext = mapping.get(int(kp))
                except (TypeError, ValueError):
                    ext = None
            if ext:
                obj["external_ids"] = {k: v for k, v in ext.items()
                                       if k != "kp_id"}
                updated += 1
            g.write(json.dumps(obj, ensure_ascii=False) + "\n")
    tmp.replace(dst)
    return updated


def write_brief(rows: list[dict], out: Path, *, ids_only: bool = False) -> None:
    if ids_only:
        out.write_text("".join(f"{r['kp_id']}\n" for r in rows), encoding="utf-8")
        return
    with out.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")



__all__ = [n for n in list(globals())
           if not n.startswith('__') and n != '__all__']
