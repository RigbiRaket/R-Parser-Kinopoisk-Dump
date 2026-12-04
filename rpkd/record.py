from __future__ import annotations

from .base import *  # noqa: F401,F403
from .client import *  # noqa: F401,F403
from .parsers import *  # noqa: F401,F403
from .graphql import *  # noqa: F401,F403
def _person_date(node) -> str | None:
    if isinstance(node, dict):
        return str(node.get("date") or "")[:10] or None
    if isinstance(node, str) and node.strip():
        return node.strip()[:10]
    return None


def parse_person_page(html: str, person_id: int) -> dict | None:
    """Профиль персоны + фильмография + награды из Apollo `/name/{id}/`."""
    apollo = _extract_full_apollo(html) or _collect_mini_apollo(html)
    if not apollo:
        return None
    person = None
    for v in apollo.values():
        if isinstance(v, dict) and v.get("__typename") == "Person" \
                and v.get("id") == person_id:
            person = v
            break
    if not person:
        return None

    out: dict = {
        "person_id": person_id,
        "name": clean(person.get("name")),
        "name_original": clean(person.get("originalName")),
        "gender": person.get("gender"),
        "height_cm": as_int(person.get("height")),
        "age": as_int(person.get("age")),
        "birth_date": _person_date(person.get("dateOfBirth")),
        "death_date": _person_date(person.get("dateOfDeath")),
        "birth_place": clean(person.get("birthPlace")),
        "death_place": clean(person.get("deathPlace")),
        "poster_url": _image_url(person.get("poster")),
    }
    zodiac = person.get("zodiacSign")
    if isinstance(zodiac, dict):
        out["zodiac"] = clean(((zodiac.get("title") or {}).get("russian")))

    genres: list[str] = []
    for g in (person.get("mainGenres") or []):
        obj = _resolve_obj(apollo, g)
        if isinstance(obj, dict) and obj.get("name"):
            name = clean(obj["name"])
            if name:
                genres.append(name)
    out["main_genres"] = genres or None

    professions: list[str] = []
    role_counts: dict[str, int] = {}
    career_roles: list[str] = []
    for k, v in person.items():
        if not isinstance(k, str) or not k.startswith("roles(") \
                or not isinstance(v, dict):
            continue
        is_career = '"isCareer":true' in k
        for it in (v.get("items") or []):
            role = it.get("role") or {}
            slug = role.get("slug")
            title = clean(((role.get("title") or {}).get("russian")))
            if title and title not in professions:
                professions.append(title)
            if is_career and slug and slug not in career_roles:
                career_roles.append(slug)
            total = as_int((it.get("movies") or {}).get("total"))
            if slug and total is not None:
                role_counts[slug] = total
    out["professions"] = professions or None
    out["career_roles"] = career_roles or None
    out["role_counts"] = role_counts or None

    years = person.get("filmographyYears")
    if isinstance(years, dict):
        out["filmography_years"] = {"start": as_int(years.get("start")),
                                    "end": as_int(years.get("end"))}

    filmography: list[dict] = []
    seen: set[tuple] = set()
    for k, v in person.items():
        if not isinstance(k, str) or not k.startswith("filmographyRelations") \
                or not isinstance(v, dict):
            continue
        for it in (v.get("items") or []):
            movie = _resolve_obj(apollo, it.get("movie")) or {}
            mid = as_int(movie.get("id"))
            if mid is None:
                continue
            title = movie.get("title") or {}
            role = char = None
            for pk, pv in it.items():
                if isinstance(pk, str) and pk.startswith("participations") \
                        and isinstance(pv, dict):
                    for p in (pv.get("items") or []):
                        role = (p.get("role") or {}).get("slug")
                        char = clean(p.get("name"))
                        break
                    break
            fp = (mid, role, char or "")
            if fp in seen:
                continue
            seen.add(fp)
            filmography.append({
                "kp_id": mid,
                "title_ru": clean((title or {}).get("russian")),
                "title_original": clean((title or {}).get("original")),
                "year": as_int(movie.get("productionYear") or movie.get("year")),
                "role": role,
                "character_name": char,
                "order_no": len(filmography) + 1,
            })
    out["filmography"] = filmography or None

    awards: list[dict] = []
    seen_awards: set[tuple] = set()
    for k, v in person.items():
        if not isinstance(k, str) or not k.startswith("awards(") \
                or not isinstance(v, dict):
            continue
        for it in (v.get("items") or []):
            nom = it.get("nomination") or {}
            award = nom.get("award") or {}
            movie = _resolve_obj(apollo, it.get("movie")) or {}
            row = {
                "award": clean(award.get("title")),
                "year": as_int(award.get("year")),
                "nomination": clean(nom.get("title")),
                "win": bool(it.get("win")),
                "kp_id": as_int(movie.get("id")),
            }
            key = (row["award"], row["year"], row["nomination"],
                   row["win"], row["kp_id"])
            if key in seen_awards:
                continue
            seen_awards.add(key)
            row["order_no"] = len(awards) + 1
            awards.append(row)
    out["awards"] = awards or None

    facts: list[dict] = []
    for k, v in person.items():
        if isinstance(k, str) and k.startswith("trivias(") \
                and isinstance(v, dict):
            for it in (v.get("items") or []):
                txt = _trivias_text(it.get("text"))
                if txt:
                    facts.append({"text": txt, "type": it.get("type"),
                                  "spoiler": bool(it.get("isSpoiler")),
                                  "order_no": len(facts) + 1})
            break
    out["facts"] = facts or None

    out["marriages_count"] = len(person.get("marriages") or []) or None
    return out


def person_profile_incomplete(prof) -> bool:
    """Профиль без фильмографии и ролей — вероятно, неполная страница."""
    if not isinstance(prof, dict) or not prof.get("name"):
        return True
    return not prof.get("filmography") and not prof.get("role_counts")


def fetch_person(client, person_id: int, *, retries: int = 2) -> dict | None:
    """Страница персоны с повтором при неполном (частичном) ответе."""
    last: dict | None = None
    for _ in range(max(0, retries) + 1):
        html = client.get(NAME_PAGE.format(id=person_id))
        if not html:
            continue
        prof = parse_person_page(html, person_id)
        if not prof:
            continue
        last = prof
        if not person_profile_incomplete(prof):
            return prof
    if last is not None:
        last["incomplete"] = True
    return last


def parse_images_page(html: str, kind: str, limit: int = 10) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    for i, img in enumerate(soup.find_all("img"), start=1):
        src = img.get("src") or img.get("data-src") or img.get("data-original")
        if not _is_valid_image(src):
            continue
        src = re.sub(r"/w_\d+_h_\d+[^/]*/", "/", src)
        image_type = "backdrop" if kind == "cover" else kind
        rows.append({"image_type": image_type, "url": src, "order_no": i})
        if len(rows) >= limit:
            break
    return rows


# ============================================================
#              RAW / DEBUG
# ============================================================
def save_raw(kp_id: int, bundle: dict) -> tuple[str, str]:
    bucket = f"{kp_id // 1000 * 1000:07d}"
    target = RAW_DIR / bucket / f"{kp_id:07d}.json.gz"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(bundle, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(payload, 6)
    target.write_bytes(compressed)
    return (target.relative_to(ROOT).as_posix(),
            hashlib.sha256(compressed).hexdigest())




# ============================================================
#       СБОРКА BUNDLE
# ============================================================
def _status(args, stage: str, title: str | None = None) -> None:
    """Сообщить стадию сбора (для живого табло), если оно включено."""
    cb = getattr(args, "status", None)
    if cb is None:
        return
    try:
        cb(stage, title)
    except TypeError:
        cb(stage)


def fetch_film(client: HtmlClient, args, skip: set[str], kp_id: int) -> dict:
    _status(args, "карточка")
    main_html = client.get(FILM_PAGE.format(id=kp_id))
    if not main_html:
        # транзиентный 404/сбой на главной странице — пробуем ещё раз
        time.sleep(0.5)
        main_html = client.get(FILM_PAGE.format(id=kp_id))
    if not main_html:
        return {"kp_id": kp_id, "not_found": True}
    final_url = client.last_url() or FILM_PAGE.format(id=kp_id)

    # 1) Apollo
    apollo = parse_apollo_full(main_html, kp_id)
    values = apollo["values"]
    credits = apollo["credits"]
    similar = apollo["similar"]
    seasons = apollo["seasons"]
    episodes = apollo["episodes"]
    audience = apollo.get("audience") or []
    releases = apollo.get("releases") or []
    flags = apollo["flags"]
    strat = apollo["strategy"]

    if args.verbose and strat in ("full_dict", "mini"):
        print(
            f"\n    [apollo] credits={len(credits)}, "
            f"similar={len(similar)}, seasons={len(seasons)}, "
            f"episodes={len(episodes)}, "
            f"trailer={'yes' if values.get('trailer_url') else 'no'}, "
            f"facts={flags['facts_total']}, bloopers={flags['bloopers_total']}, "
            f"related={flags['related_movies_total']}, "
            f"seasons_total={flags['seasons_total']}",
            flush=True,
        )

    # 2) DOM — всегда (добирает poster 600×900, age, premieres, alt)
    soup = BeautifulSoup(main_html, "lxml")
    values = dom_fallback(soup, values, kp_id, final_url)
    _finalize_values(values, final_url)

    # 3) Параллельные доп. запросы — СКИП по Apollo total
    no_skip = getattr(args, "no_skip", False)

    need_staff = (not credits) and ("staff" not in skip)
    need_facts_page = ("facts" not in skip) and (
        no_skip or flags["facts_total"] > 0)
    need_bloopers_page = ("facts" not in skip) and (
        no_skip or flags["bloopers_total"] > 0)
    need_studio = "studios" not in skip and not values.get("studios_json")
    need_box = ("box_office" not in skip and not values.get("box_office_json")
                and (no_skip or strat != "full_dict" or flags["has_box"]))
    need_trailer = ("videos" not in skip
                    and not values.get("trailer_url")
                    and (no_skip or flags["has_main_trailer"]))
    need_episodes = ("seasons" not in skip
                     and values.get("content_type") == "series"
                     and not seasons
                     and (no_skip
                          or flags["seasons_total"] > 0
                          or flags["episodes_total"] > 0))
    # related: при 0 — пропускаем; при 1 — тоже пропускаем (в API пусто);
    # при >=2 — запрашиваем
    need_similar = (not similar
                    and ("similar" not in skip or "relations" not in skip)
                    and (no_skip or flags["related_movies_total"] >= 2))
    need_stills = "stills" not in skip
    need_cover = not values.get("backdrop_url")

    parallel_n = max(1, int(getattr(args, "parallel", 1) or 1))
    executor = (ThreadPoolExecutor(max_workers=parallel_n)
                if parallel_n > 1 else None)
    jobs: dict = {}

    def _submit(name: str, url: str, params=None):
        if executor:
            jobs[name] = executor.submit(client.get, url, params)
        else:
            jobs[name] = ("SYNC", url, params)

    if need_staff:
        _submit("staff", STAFF_PAGE.format(id=kp_id))
    if need_facts_page:
        _submit("facts", FACTS_PAGE.format(id=kp_id))
    if need_bloopers_page:
        _submit("bloopers", BLOOPERS_PAGE.format(id=kp_id))
    if need_studio:
        _submit("studio", STUDIOS_PAGE.format(id=kp_id))
    if need_box:
        _submit("box", BOX_PAGE.format(id=kp_id))
    if need_trailer:
        _submit("trailer", TRAILER_PAGE.format(id=kp_id))
    if need_episodes:
        _submit("episodes", EPISODES_PAGE.format(id=kp_id))
    if need_similar:
        _submit("relations", RELATIONS_PAGE.format(id=kp_id))
        _submit("similar", SIMILAR_PAGE.format(id=kp_id))
    if need_cover:
        _submit("cover", IMAGES_PAGE.format(id=kp_id), {"type": "cover"})
    if need_stills:
        _submit("stills", IMAGES_PAGE.format(id=kp_id), {"type": "still"})

    fetched: dict = {}
    if executor:
        for name, fut in jobs.items():
            try:
                fetched[name] = fut.result()
            except Exception:
                fetched[name] = None
        executor.shutdown(wait=False)
    else:
        for name, item in jobs.items():
            if isinstance(item, tuple) and item[0] == "SYNC":
                _, url, params = item
                try:
                    fetched[name] = client.get(url, params)
                except Exception:
                    fetched[name] = None

    # 4) обработка результатов
    if need_staff and fetched.get("staff"):
        credits = parse_staff_page(fetched["staff"])

    if not credits:
        dt_staff = values.get("_dt_staff") or []
        if dt_staff:
            credits = list(dt_staff)

    if need_episodes and fetched.get("episodes"):
        seasons, episodes, first_dur = parse_episodes_page(fetched["episodes"])
        if getattr(args, "with_episode_synopsis", False):
            for ep in episodes:
                link = ep.pop("_link", None)
                if not link:
                    continue
                ep_html = client.get(link)
                if not ep_html:
                    continue
                dur, syn = parse_episode_page(ep_html)
                if dur:
                    ep["duration_minutes"] = dur
                if syn:
                    ep["description"] = syn
        else:
            for ep in episodes:
                ep.pop("_link", None)
        if not values.get("duration_minutes") and first_dur:
            values["duration_minutes"] = first_dur

    if need_similar:
        for name in ("relations", "similar"):
            html = fetched.get(name)
            if not html:
                continue
            if name == "relations":
                similar.extend(parse_relations_page(html, kp_id))
            else:
                similar.extend(parse_similar_page(html, kp_id))

    facts: list[dict] | None = None
    if need_facts_page or need_bloopers_page:
        facts = []
        if fetched.get("facts"):
            facts.extend(parse_facts_page(fetched["facts"], "fact"))
        if fetched.get("bloopers"):
            facts.extend(parse_facts_page(fetched["bloopers"], "blooper"))

    if need_studio and fetched.get("studio"):
        studios = parse_studios_page(fetched["studio"])
        if studios:
            values["studios_json"] = json_list(studios)

    if need_trailer and fetched.get("trailer"):
        m = re.search(
            r"(https?://widgets\.kinopoisk\.ru/discovery/trailer/\d+[^\"'\s<>]*)",
            fetched["trailer"])
        if m:
            values["trailer_url"] = m.group(1).replace("\\/", "/")

    if seasons:
        values["seasons_count"] = len(seasons)
    if episodes:
        values["episodes_count"] = len(episodes)

    # 5) images
    images: list[dict] = []
    if values.get("poster_url"):
        images.append({"image_type": "poster",
                       "url": values["poster_url"], "order_no": 1})

    if not values.get("backdrop_url") and fetched.get("cover"):
        covers = parse_images_page(fetched["cover"], "cover", 1)
        if covers:
            values["backdrop_url"] = covers[0]["url"]
    if values.get("backdrop_url"):
        images.append({"image_type": "backdrop",
                       "url": values["backdrop_url"], "order_no": 1})

    if need_stills and fetched.get("stills"):
        images.extend(parse_images_page(fetched["stills"], "still",
                                        args.stills_limit))

    keep_stills = "stills" in skip

    values.pop("_jsonld_directors", None)
    values.pop("_jsonld_actors", None)
    values.pop("_dt_staff", None)
    values.pop("_series_duration", None)
    raw_path = raw_sha256 = None
    if not args.no_raw:
        bundle = {
            "source": "html", "kp_id": kp_id, "final_url": final_url,
            "fetched_at": utc_now(), "apollo_strategy": strat,
            "apollo_flags": flags,
            "values": values, "credits": credits,
            "seasons": seasons, "episodes": episodes,
            "similar": similar, "facts": facts, "images": images,
            "audience": audience, "releases": releases,
        }
        raw_path, raw_sha256 = save_raw(kp_id, bundle)

    return {
        "kp_id": kp_id, "not_found": False,
        "is_series": values.get("content_type") == "series",
        "values": values, "credits": credits,
        "seasons": seasons, "episodes": episodes,
        "similar": similar,
        "similar_fetched": ("similar" not in skip
                            or "relations" not in skip),
        "facts": facts,
        "images": images, "keep_stills": keep_stills,
        "audience": audience, "releases": releases,
        "apollo_strategy": strat, "apollo_flags": flags,
        "raw_path": raw_path, "raw_sha256": raw_sha256,
    }


# ============================================================
#              ЗАПИСЬ В БД
# ============================================================


















# ============================================================
#                       CLI-ХЕЛПЕРЫ
# ============================================================










# ============================================================
#                         MAIN
# ============================================================


# ======================================================================
#  ТЕРМИНАЛЬНОЕ МЕНЮ И ВЫВОД JSONL
# ======================================================================

"""R-Parser-Kinopoisk-Dump — парсер Кинопоиска с терминальным меню.

Движок — `kinopoisk_dump.py` (HTML/Apollo, без API). Этот файл:
  * даёт интерактивное меню (выбор цифрами), что именно собирать;
  * берёт список kp_id (вручную, из файла или из SQLite-дампа);
  * пишет результат в JSONL (одна строка = один тайтл), с разбивкой на части.

Примеры:
    python kinopoisk_dump.py                         # интерактивное меню
    python kinopoisk_dump.py --ids 435,1448 -o out.jsonl
    python kinopoisk_dump.py --from-db kp_catalog.sqlite3 --limit 100 -o sample.jsonl
    python kinopoisk_dump.py --from-db kp_catalog.sqlite3 --all --shard-lines 10000

Разделы (по умолчанию — все):
    staff  facts  studios  box_office  videos  seasons  similar  relations  stills
"""

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


ALL_SECTIONS = ("staff", "facts", "studios", "box_office", "videos",
                "seasons", "similar", "relations", "stills",
                "awards", "reviews", "keywords", "gallery", "persons",
                "watch")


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
        if limit and limit > 0:
            sql += f" ORDER BY {order} LIMIT ? OFFSET ?"
            params = (limit, offset)
        else:
            sql += f" ORDER BY {order} LIMIT -1 OFFSET ?"
            params = (offset,)
        return [int(r[0]) for r in con.execute(sql, params)]
    finally:
        con.close()
class GqlLimiter:
    """Отдельный лимитер для GraphQL-запросов (сглаживает всплески)."""

    def __init__(self, max_rps: float = 8.0, burst: int = 1):
        self.max_rps = max(0.1, max_rps)
        self.burst = max(0, int(burst))
        self._lock = threading.Lock()
        self._next_slot = time.monotonic() - (self.burst / self.max_rps)

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next_slot)
            self._next_slot = slot + 1.0 / self.max_rps
        wait = slot - now
        if wait > 0:
            time.sleep(wait)


class PersonCache:
    """Кэш профилей персон (`person_id` → профиль) в JSONL, потокобезопасный."""

    def __init__(self, path, ttl_days: float = 30.0, enabled: bool = True):
        self.path = Path(path) if path else None
        self.ttl = float(ttl_days) * 86400 if ttl_days else 0.0
        self.enabled = bool(enabled) and self.path is not None
        self._lock = threading.Lock()
        self._data: dict = {}
        self._fh = None
        self.hits = 0
        self.misses = 0
        if self.enabled:
            if self.path.exists():
                for line in self.path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    pid = row.get("person_id")
                    if pid is not None:
                        self._data[int(pid)] = row
            self._fh = self.path.open("a", encoding="utf-8", newline="\n")

    def get(self, person_id: int) -> dict | None:
        if not self.enabled:
            return None
        with self._lock:
            row = self._data.get(int(person_id))
        if not row:
            return None
        if self.ttl and (time.time() - float(row.get("_ts", 0))) > self.ttl:
            return None
        prof = row.get("profile")
        if not isinstance(prof, dict) or person_profile_incomplete(prof):
            return None
        return copy.deepcopy(prof)

    def put(self, person_id: int, profile: dict) -> None:
        if not self.enabled or not isinstance(profile, dict):
            return
        if profile.get("incomplete"):
            return
        row = {"person_id": int(person_id), "_ts": time.time(),
               "profile": profile}
        with self._lock:
            self._data[int(person_id)] = row
            if self._fh:
                self._fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                self._fh.flush()

    def close(self) -> None:
        with self._lock:
            if self._fh:
                self._fh.close()
                self._fh = None


def build_record(client, args, skip: set, kp_id: int, *,
                 gql_session=None, facts_source: str = "graphql",
                 partial: dict | None = None) -> dict:
    res = fetch_film(client, args, skip, kp_id)
    record = {
        "kp_id": kp_id,
        "not_found": bool(res.get("not_found")),
        "is_series": bool(res.get("is_series")),
        "fetched_at": utc_now(),
        "apollo_strategy": res.get("apollo_strategy"),
        "apollo_flags": res.get("apollo_flags"),
    }

    def _snap():
        """Сохраняет текущее состояние в `partial` (для незавершённых тайтлов)."""
        if partial is not None:
            partial.clear()
            partial.update(record)

    if res.get("not_found"):
        _snap()
        return record
    values = dict(res.get("values") or {})
    _status(args, "карточка", values.get("title_ru"))
    no_skip = getattr(args, "no_skip", False)
    aflags = res.get("apollo_flags") or {}
    # счётчики awards/reviews/keywords/trailers надёжны и в mini-Apollo
    gate = not no_skip
    record["content_type"] = values.get("content_type")
    record["source_url"] = values.get("source_url")
    record["film"] = values
    record["credits"] = res.get("credits") or []
    record["seasons"] = res.get("seasons") or []
    record["episodes"] = res.get("episodes") or []
    record["similar"] = res.get("similar") or []
    record["facts"] = res.get("facts")
    _snap()
    if facts_source == "graphql" and gql_session is not None:
        _status(args, "факты")
        gql_facts = fetch_trivias(kp_id, session=gql_session,
                                  tv_series=bool(res.get("is_series")),
                                  limiter=getattr(args, "gql_limiter", None))
        if gql_facts:
            record["facts"] = gql_facts
    _snap()
    if "awards" not in skip and (not gate or aflags.get("awards_total", 0) > 0):
        _status(args, "награды")
        ah = client.get(AWARDS_PAGE.format(id=kp_id))
        record["awards"] = parse_awards_page(ah) if ah else []
    elif "awards" not in skip:
        record["awards"] = []
    if "reviews" not in skip and (not gate or aflags.get("reviews_total", 0) > 0):
        _status(args, "рецензии")
        limit = int(getattr(args, "reviews_limit", 20) or 0)
        reviews: list[dict] = []
        page = 1
        while limit > 0 and len(reviews) < limit:
            url = REVIEWS_PAGE.format(id=kp_id) + (f"?page={page}" if page > 1 else "")
            rh = client.get(url)
            if not rh:
                break
            batch = parse_reviews_page(rh, limit - len(reviews))
            if not batch:
                break
            reviews.extend(batch)
            if len(batch) < 10:
                break
            page += 1
            if page > 30:
                break
        record["reviews"] = reviews
    elif "reviews" not in skip:
        record["reviews"] = []
    if "keywords" not in skip and (not gate or aflags.get("keywords_total", 0) > 0):
        _status(args, "ключевые слова")
        kh = client.get(KEYWORDS_PAGE.format(id=kp_id))
        record["keywords"] = parse_keywords_page(kh) if kh else []
    elif "keywords" not in skip:
        record["keywords"] = []
    if "videos" not in skip and (not gate or aflags.get("trailers_total", 0) > 0):
        _status(args, "видео")
        vh = client.get(VIDEO_PAGE.format(id=kp_id))
        vids = parse_video_page(vh, kp_id) if vh else []
        for v in vids:
            v["type"] = classify_video_type(v.get("title"))
        record["videos"] = vids
    elif "videos" not in skip:
        record["videos"] = []
    if "gallery" not in skip:
        _status(args, "галерея")
        pages = int(getattr(args, "gallery_pages", 1) or 0)

        def _gallery_kind(kind: str) -> list[dict]:
            seen_pics: set[int] = set()
            out: list[dict] = []
            page = 1
            while True:
                suffix = f"?page={page}" if page > 1 else ""
                gh = client.get(GALLERY_PAGE.format(id=kp_id, kind=kind) + suffix)
                if not gh:
                    break
                batch = [r for r in parse_gallery_page(gh, kind)
                         if r["picture_id"] not in seen_pics]
                if not batch:
                    break
                seen_pics.update(r["picture_id"] for r in batch)
                out.extend(batch)
                page += 1
                if (pages and page > pages) or page > 25:
                    break
            return out

        gworkers = min(4, len(GALLERY_TYPES))
        if gworkers > 1:
            with ThreadPoolExecutor(max_workers=gworkers) as gex:
                per_kind = list(gex.map(_gallery_kind, GALLERY_TYPES))
        else:
            per_kind = [_gallery_kind(k) for k in GALLERY_TYPES]
        items: list[dict] = [r for sub in per_kind for r in sub]
        for i, r in enumerate(items, 1):
            r["order_no"] = i
        record["gallery"] = items
    _snap()
    if "persons" not in skip:
        _status(args, "персоны")
        limit = int(getattr(args, "persons_limit", 0) or 0)
        pids: list[int] = []
        seen_p: set[int] = set()
        for c in (record.get("credits") or []):
            pid = c.get("person_id")
            if isinstance(pid, int) and pid not in seen_p:
                seen_p.add(pid)
                pids.append(pid)
        if limit > 0:
            pids = pids[:limit]
        person_cache = getattr(args, "person_cache", None)
        persons: list[dict] = []
        filmo_full = bool(getattr(args, "filmography_full", False))
        filmo_pages = int(getattr(args, "filmography_pages", 0) or 0)
        f_sess = gql_session
        if filmo_full and f_sess is None:
            f_sess = requests.Session()
            f_sess.headers.update(TRIVIAS_HEADERS)
        for pid in pids:
            prof = person_cache.get(pid) if person_cache is not None else None
            if prof is not None:
                person_cache.hits += 1
            else:
                if person_cache is not None:
                    person_cache.misses += 1
                prof = fetch_person(client, pid)
                if prof and person_cache is not None:
                    person_cache.put(pid, prof)
            if prof:
                if filmo_full:
                    roles = prof.get("career_roles") or ["ACTOR"]
                    full = fill_filmography(pid, roles, session=f_sess,
                                            pages=filmo_pages,
                                            limiter=getattr(args, "gql_limiter", None))
                    if full:
                        prof["filmography"] = full
                persons.append(prof)
        record["persons"] = persons
    _snap()
    if "watch" not in skip:
        _status(args, "где смотреть")
        wsess = gql_session
        if wsess is None:
            wsess = requests.Session()
            wsess.headers.update(TRIVIAS_HEADERS)
        record["watch"] = fetch_watchability(
            kp_id, session=wsess,
            limiter=getattr(args, "gql_limiter", None))
    record["images"] = res.get("images") or []
    record["audience"] = res.get("audience") or []
    record["releases"] = res.get("releases") or []
    _snap()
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


def _ensure_trailing_newline(path: Path) -> None:
    """Добавляет перевод строки в конец, если его нет.

    Иначе при дозаписи новая запись склеится с последней и сломает JSONL.
    """
    if path.suffix == ".gz" or not path.exists():
        return
    try:
        with path.open("rb+") as handle:
            handle.seek(0, 2)
            if handle.tell() == 0:
                return
            handle.seek(-1, 2)
            if handle.read(1) != b"\n":
                handle.seek(0, 2)
                handle.write(b"\n")
    except OSError:
        pass


class ShardWriter:
    """Пишет JSONL; при `shard_lines > 0` режет на части <base>.partNNN.jsonl.

    При `append=True` (режим `--resume`) дописывает существующий вывод и
    продолжает нумерацию частей, не затирая уже собранное.
    При `compress=True` пишет `*.jsonl.gz`.
    """

    def __init__(self, base: Path, shard_lines: int = 0, append: bool = False,
                 compress: bool = False, compresslevel: int = 6):
        self.base = base
        self.shard_lines = shard_lines
        self.append = append
        self.compress = compress
        self.compresslevel = max(0, min(9, int(compresslevel)))
        self.count = 0
        self.part = 0
        self.part_count = 0
        self.fh = None
        self._lock = threading.Lock()
        self._init_open()

    def _target(self, part: int) -> Path:
        if self.shard_lines and self.shard_lines > 0:
            name = f"{self.base.stem}.part{part:03d}.jsonl"
        else:
            name = (self.base.name if self.base.suffix == ".jsonl"
                    else self.base.stem + ".jsonl")
        if self.compress:
            name += ".gz"
        return self.base.parent / name

    def _open_stream(self, path: Path, mode: str):
        if self.compress:
            return gzip.open(path, mode + "t", encoding="utf-8",
                             newline="\n", compresslevel=self.compresslevel)
        return path.open(mode, encoding="utf-8", newline="\n")

    @staticmethod
    def _lines(path: Path) -> int:
        opener = gzip.open if path.suffix == ".gz" else open
        n = 0
        with opener(path, "rt", encoding="utf-8", errors="replace") as f:
            for _ in f:
                n += 1
        return n

    def _glob_parts(self):
        pattern = f"{self.base.stem}.part*.jsonl" + (".gz" if self.compress else "")
        return sorted(self.base.parent.glob(pattern))

    def _init_open(self):
        if self.append and (self.shard_lines or 0) > 0:
            parts = self._glob_parts()
            if parts:
                last = parts[-1]
                m = re.search(r"part(\d+)", last.name)
                self.part = int(m.group(1)) if m else 0
                n = self._lines(last)
                if n >= self.shard_lines:
                    self.part += 1
                    self.part_count = 0
                    self._open()
                else:
                    self.part_count = n
                    _ensure_trailing_newline(last)
                    self.fh = self._open_stream(last, "a")
                    self.path = last
                return
        path = self._target(self.part)
        path.parent.mkdir(parents=True, exist_ok=True)
        if self.append and path.exists():
            self.part_count = self._lines(path)
            _ensure_trailing_newline(path)
            self.fh = self._open_stream(path, "a")
        else:
            self.fh = self._open_stream(path, "w")
        self.path = path

    def _open(self):
        path = self._target(self.part)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = self._open_stream(path, "w")
        self.path = path

    def write(self, record: dict):
        with self._lock:
            if self.fh is None:
                self._open()
            self.fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            self.fh.flush()
            self.count += 1
            self.part_count += 1
            if self.shard_lines and self.part_count >= self.shard_lines:
                self.fh.close()
                self.fh = None
                self.part += 1
                self.part_count = 0

    def close(self):
        with self._lock:
            if self.fh:
                self.fh.close()
                self.fh = None


def _output_paths(base: Path, shard_lines: int, compress: bool = False) -> list:
    """Список файлов вывода (одна часть или набор .partNNN)."""
    if shard_lines and shard_lines > 0:
        pattern = f"{base.stem}.part*.jsonl" + (".gz" if compress else "")
        return sorted(base.parent.glob(pattern))
    name = (base.name if base.suffix == ".jsonl" else base.stem + ".jsonl")
    if compress:
        name += ".gz"
    path = base.parent / name
    return [path] if path.exists() else []


def _scan_output_state(base: Path, shard_lines: int,
                       compress: bool = False):
    """Разбирает вывод: (успешные kp_id, первый чистый ошибочный, ошибочные).

    Ошибочные записи ({"error": ...}) НЕ считаются собранными — их нужно
    повторить при resume. Если по одному kp_id есть и успех, и старая ошибка —
    считается собранным (успех важнее).
    """
    ids: set[int] = set()
    errors: set[int] = set()
    for path in _output_paths(base, shard_lines, compress):
        opener = gzip.open if path.suffix == ".gz" else open
        try:
            with opener(path, "rt", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    kp = obj.get("kp_id")
                    if kp is None:
                        continue
                    try:
                        kpi = int(kp)
                    except (TypeError, ValueError):
                        continue
                    if obj.get("error"):
                        errors.add(kpi)
                    else:
                        ids.add(kpi)
        except OSError:
            continue
    pure_errors = errors - ids
    first_error = min(pure_errors) if pure_errors else None
    return ids, first_error, pure_errors


def _strip_errors(base: Path, shard_lines: int, compress: bool = False) -> int:
    """Удаляет из вывода старые ошибочные записи (перед повторной попыткой)."""
    removed = 0
    for path in _output_paths(base, shard_lines, compress):
        opener = gzip.open if path.suffix == ".gz" else open
        tmp = path.with_name(path.name + ".tmp")
        changed = False
        try:
            with opener(path, "rt", encoding="utf-8", errors="replace") as src, \
                    opener(tmp, "wt", encoding="utf-8", newline="\n") as dst:
                for line in src:
                    stripped = line.strip()
                    drop = False
                    if stripped:
                        try:
                            obj = json.loads(stripped)
                        except Exception:  # noqa: BLE001
                            obj = None
                        if isinstance(obj, dict) and obj.get("error"):
                            drop = True
                    if drop:
                        changed = True
                        removed += 1
                    else:
                        dst.write(line)
        except OSError:
            continue
        if changed:
            try:
                os.replace(tmp, path)
            except OSError:
                pass
        else:
            try:
                tmp.unlink()
            except OSError:
                pass
    return removed


def _read_progress(path: Path):
    """Читает прогресс-файл: возвращает (ok, skip, fail) — множества kp_id.

    Последний статус по kp_id побеждает. `ok` — записано в дамп,
    `skip` — тайтла нет (not_found), `fail` — ошибка (нужно повторить).
    """
    ok: set[int] = set()
    skip: set[int] = set()
    fail: set[int] = set()
    if not path.exists():
        return ok, skip, fail
    status: dict[int, str] = {}
    try:
        with path.open("rt", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                parts = line.split()
                if len(parts) != 2:
                    continue
                try:
                    kp = int(parts[0])
                except ValueError:
                    continue
                status[kp] = parts[1]
    except OSError:
        return ok, skip, fail
    for kp, state in status.items():
        if state == "ok":
            ok.add(kp)
        elif state == "skip":
            skip.add(kp)
        else:
            fail.add(kp)
    return ok, skip, fail


def _read_partials(path: Path) -> dict[int, dict]:
    """Читает частичные записи (последняя по kp_id побеждает)."""
    out: dict[int, dict] = {}
    if not path.exists():
        return out
    try:
        with path.open("rt", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                kp = obj.get("kp_id")
                if kp is None:
                    continue
                try:
                    out[int(kp)] = obj
                except (TypeError, ValueError):
                    continue
    except OSError:
        pass
    return out


def _merge_partial(record: dict, partial: dict) -> dict:
    """Дополняет собранную запись непустыми полями из частичной."""
    if not partial:
        return record
    for key, value in partial.items():
        if key == "film" and isinstance(value, dict):
            film = record.get("film")
            if not isinstance(film, dict):
                record["film"] = dict(value)
                continue
            for fkey, fvalue in value.items():
                if fkey not in film or film[fkey] in (None, "", [], {}):
                    film[fkey] = fvalue
        elif key not in record or record[key] in (None, "", [], {}):
            record[key] = value
    return record


def _collect_existing_ids(base: Path, shard_lines: int,
                          compress: bool = False) -> set[int]:
    """kp_id уже записанных успешных записей (ошибочные не считаются)."""
    return _scan_output_state(base, shard_lines, compress)[0]

__all__ = [n for n in list(globals())
           if not n.startswith('__') and n != '__all__']
