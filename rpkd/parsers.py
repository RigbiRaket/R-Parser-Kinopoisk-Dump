from __future__ import annotations

from .base import *  # noqa: F401,F403
from .client import *  # noqa: F401,F403
def _get_script_bodies(html: str) -> str:
    parts: list[str] = []
    for m in re.finditer(r"<script([^>]*)>(.*?)</script>", html, re.DOTALL):
        attrs, body = m.group(1), m.group(2)
        if "src=" in attrs or len(body) < 200:
            continue
        parts.append(body)
    return "\n".join(parts)


def _balanced_json(text: str, start: int) -> str | None:
    if start >= len(text) or text[start] != "{":
        return None
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        c = text[i]
        if escape:
            escape = False
            continue
        if in_string:
            if c == "\\":
                escape = True
            elif c == '"':
                in_string = False
            continue
        if c == '"':
            in_string = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def _extract_full_apollo(body: str) -> dict | None:
    for name in _APOLLO_STATE_NAMES:
        for m in re.finditer(
                rf"(?:window\.)?{re.escape(name)}\s*=\s*\{{", body):
            js = _balanced_json(body, m.end() - 1)
            if not js or '"Film:' not in js:
                continue
            try:
                data = json.loads(js, parse_constant=lambda _x: None)
            except (ValueError, TypeError):
                continue
            if isinstance(data, dict) and any(
                    str(k).startswith(("Film:", "TvSeries:")) for k in data):
                return data

    for m in _APOLLO_SCRIPT_RE.finditer(body):
        txt = m.group(1)
        if '"Film:' not in txt and '"TvSeries:' not in txt:
            continue
        try:
            data = json.loads(txt, parse_constant=lambda _x: None)
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict) and any(
                str(k).startswith(("Film:", "TvSeries:")) for k in data):
            return data

    marker = _APOLLO_MARKER_RE.search(body)
    if not marker:
        return None
    lo = max(0, marker.start() - 5000)
    for i in range(marker.start() - 1, lo - 1, -1):
        if body[i] != "{":
            continue
        js = _balanced_json(body, i)
        if not js or '"Person:' not in js:
            continue
        try:
            data = json.loads(js, parse_constant=lambda _x: None)
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict) and any(
                str(k).startswith(("Film:", "TvSeries:")) for k in data):
            return data
    return None


def _collect_mini_apollo(body: str) -> dict:
    apollo: dict = {}
    for m in _MINI_APOLLO_RE.finditer(body):
        typ = m.group(1)
        if typ not in _MINI_TYPES:
            continue
        key = f"{typ}:{m.group(2)}"
        if key in apollo:
            continue
        js = _balanced_json(body, m.end() - 1)
        if not js:
            continue
        try:
            apollo[key] = json.loads(js, parse_constant=lambda _x: None)
        except (ValueError, TypeError):
            continue
    return apollo


def _resolve_obj(apollo: dict, node) -> dict | None:
    if not isinstance(node, dict):
        return None
    ref = node.get("__ref")
    if isinstance(ref, str):
        v = apollo.get(ref)
        return v if isinstance(v, dict) else None
    return node


def _resolve_person_from_body(body: str, ref_obj) -> dict | None:
    if not isinstance(ref_obj, dict):
        return None
    if "__ref" not in ref_obj:
        if ref_obj.get("__typename") == "Person":
            return ref_obj
        return None
    ref = ref_obj["__ref"]
    m = re.search(rf'"{re.escape(ref)}"\s*:\s*\{{', body)
    if not m:
        return None
    js = _balanced_json(body, m.end() - 1)
    if not js:
        return None
    try:
        obj = json.loads(js, parse_constant=lambda _x: None)
        return obj if isinstance(obj, dict) else None
    except (ValueError, TypeError):
        return None


def _find_film_node(apollo: dict, kp_id: int) -> dict | None:
    for prefix in ("Film", "TvSeries", "Video", "Movie"):
        node = apollo.get(f"{prefix}:{kp_id}")
        if isinstance(node, dict):
            return node
    return None


def _find_paging_field(film: dict, prefix: str) -> dict | None:
    low = prefix.lower()
    candidates: list[dict] = []
    for k, v in film.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        kl = k.lower()
        if kl == low or kl.startswith(low + "("):
            candidates.append(v)
    for v in candidates:
        if v.get("items"):
            return v
    return candidates[0] if candidates else None


def _paging_total(film: dict, prefix: str) -> int:
    """total из Apollo по префиксу ключа. 0 если нет."""
    low = prefix.lower()
    for k, v in film.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        kl = k.lower()
        if kl == low or kl.startswith(low + "("):
            t = v.get("total")
            if isinstance(t, int):
                return t
            return len(v.get("items") or [])
    return 0


def _paging_total_by_substr(film: dict, key_substr: str) -> int:
    """total для полей, у которых ключ содержит key_substr (напр. trivias FACT)."""
    for k, v in film.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        if key_substr not in k:
            continue
        t = v.get("total")
        if isinstance(t, int):
            return t
        return len(v.get("items") or [])
    return 0


def _paging_total_max(film: dict, prefix: str) -> int:
    """Максимальный total по всем ключам с данным префиксом (напр. awards)."""
    low = prefix.lower()
    best = 0
    for k, v in film.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        kl = k.lower()
        if kl == low or kl.startswith(low + "("):
            t = v.get("total")
            if isinstance(t, int):
                best = max(best, t)
            else:
                best = max(best, len(v.get("items") or []))
    return best


def _extract_skip_flags(film: dict) -> dict:
    """Метрики Apollo для skip-логики: чего нет — то не запрашиваем."""
    main_trailer = film.get("mainTrailer")
    has_main_trailer = isinstance(main_trailer, dict) and bool(main_trailer)

    reviews_total = 0
    rating = film.get("rating")
    if isinstance(rating, dict):
        rc = rating.get("reviewCount")
        if isinstance(rc, dict) and isinstance(rc.get("count"), int):
            reviews_total = rc["count"]

    has_box = False
    bo = film.get("boxOffice")
    if isinstance(bo, dict):
        for key in ("budget", "usaBox", "worldBox", "marketing", "rusBox"):
            v = bo.get(key)
            if isinstance(v, dict) and v.get("amount") is not None:
                has_box = True
                break

    return {
        "facts_total": _paging_total_by_substr(film, '"type":"FACT"'),
        "bloopers_total": _paging_total_by_substr(film, '"type":"BLOOPER"'),
        "related_movies_total": _paging_total(film, "relatedMovies"),
        "seasons_total": _paging_total(film, "seasons"),
        "episodes_total": _paging_total(film, "episodes"),
        "has_main_trailer": has_main_trailer,
        "awards_total": _paging_total_max(film, "awards"),
        "watchability_total": _paging_total(film, "watchability"),
        "keywords_total": _paging_total(film, "keywords"),
        "trailers_total": _paging_total(film, "trailers"),
        "images_total": _paging_total_max(film, "images"),
        "reviews_total": reviews_total,
        "has_box": has_box,
    }


# ============================================================
#        APOLLO: извлечение полей верхнего уровня
# ============================================================
def _parse_film_dict(data: dict, out: dict, apollo: dict) -> None:
    title = data.get("title")
    if isinstance(title, dict):
        if title.get("russian"):
            _set_if_empty(out, "title_ru", clean(title["russian"]))
        if title.get("original"):
            _set_if_empty(out, "title_original", clean(title["original"]))
        loc = title.get("localized")
        if isinstance(loc, str) and loc.strip():
            _set_if_empty(out, "title_localized", clean(loc))

    y = data.get("productionYear")
    if isinstance(y, int) and y > 0:
        out["year"] = y

    sd = data.get("shortDescription")
    if isinstance(sd, str) and sd.strip():
        out["short_description"] = _clean_description(sd)
    syn = data.get("synopsis")
    if isinstance(syn, str) and syn.strip():
        out["description"] = _clean_description(syn)

    dur = data.get("duration")
    if isinstance(dur, int) and dur > 0:
        out["duration_minutes"] = dur
    sdur = data.get("seriesDuration")
    if isinstance(sdur, int) and sdur > 0:
        out["_series_duration"] = sdur

    rating = data.get("rating")
    if isinstance(rating, dict):
        kin = rating.get("kinopoisk") or {}
        imdb = rating.get("imdb") or {}
        if isinstance(kin, dict):
            kv = as_float(kin.get("value"))
            kc = as_int(kin.get("count"))
            if kv is not None:
                out["rating_kp"] = kv
            if kc is not None:
                out["rating_kp_count"] = kc
        if isinstance(imdb, dict):
            iv = as_float(imdb.get("value"))
            ic = as_int(imdb.get("count"))
            if iv is not None:
                out["rating_imdb"] = iv
            if ic is not None:
                out["rating_imdb_count"] = ic
        # Критики: российские и мировые, плюс сводка по рецензиям.
        for src, val_key, cnt_key in (
                ("russianCritics", "rating_critics_ru", "rating_critics_ru_count"),
                ("worldwideCritics", "rating_critics_world",
                 "rating_critics_world_count")):
            obj = rating.get(src)
            if isinstance(obj, dict):
                cv = as_float(obj.get("value"))
                cc = as_int(obj.get("count"))
                if cv is not None:
                    out[val_key] = cv
                if cc is not None:
                    out[cnt_key] = cc
        reviews_obj = rating.get("reviewCount")
        if isinstance(reviews_obj, dict):
            rc = as_int(reviews_obj.get("count"))
            if rc is not None:
                out["reviews_count"] = rc
        planned = rating.get("plannedToWatch")
        if isinstance(planned, dict):
            pc = as_int(planned.get("count"))
            if pc is not None:
                out["planned_to_watch_count"] = pc

    # Списки/топы: место в Топ-250 (если есть).
    rl = data.get("ratingLists")
    if isinstance(rl, dict):
        for slug in ("top250", "top10"):
            node = rl.get(slug)
            if isinstance(node, dict):
                pos = as_int(node.get("position"))
                if pos is not None:
                    out[f"{slug}_rank"] = pos

    bo = data.get("boxOffice")
    if isinstance(bo, dict):
        box: dict[str, dict] = {}
        for src_key, out_key in (
                ("budget", "budget"), ("usaBox", "usa"),
                ("worldBox", "world"), ("marketing", "marketing"),
                ("rusBox", "rus")):
            v = bo.get(src_key)
            if isinstance(v, dict) and v.get("amount") is not None:
                cur = (v.get("currency") or {}).get("symbol") or "$"
                try:
                    box[out_key] = {"amount": int(v["amount"]),
                                    "currency": str(cur)}
                except (TypeError, ValueError):
                    continue
        if box:
            out["box_office_json"] = json.dumps(box, ensure_ascii=False)

    tag = data.get("tagline")
    if isinstance(tag, str) and tag.strip():
        sl = _clean_slogan(tag)
        if sl:
            out["slogan"] = sl

    restr = data.get("restriction")
    if isinstance(restr, dict):
        age = restr.get("age")
        if age is not None:
            _set_if_empty(out, "age_rating", _age_rating_from_any(str(age)))
        mpaa = restr.get("mpaa")
        if mpaa:
            _set_if_empty(out, "mpaa_rating", str(mpaa).upper())
        if mpaa and not out.get("age_rating"):
            _set_if_empty(out, "age_rating",
                          _age_rating_from_any(str(mpaa)))
    age = data.get("ratingAgeLimits")
    if isinstance(age, str) and age.strip() and not out.get("age_rating"):
        _set_if_empty(out, "age_rating", _age_rating_from_any(age))

    # Технические параметры проката и служебные идентификаторы.
    ro = data.get("releaseOptions")
    if isinstance(ro, dict):
        for src, key in (("isImax", "is_imax"), ("is3d", "is_3d")):
            if isinstance(ro.get(src), bool):
                out[key] = 1 if ro[src] else 0
    cid = data.get("contentId")
    if isinstance(cid, str) and cid.strip():
        _set_if_empty(out, "content_id", cid.strip())
    py = data.get("productionYear")
    if isinstance(py, int) and py > 0:
        out["production_year"] = py

    # Логотип и обложки из gallery (есть у части тайтлов).
    gal = data.get("gallery")
    if isinstance(gal, dict):
        logos = gal.get("logos")
        if isinstance(logos, dict):
            for lk in ("horizontal", "vertical", "square"):
                url = _image_url(logos.get(lk))
                if url:
                    out["logo_url"] = url
                    break
        covers = gal.get("covers")
        if isinstance(covers, dict):
            sq = _image_url(covers.get("square"))
            if sq:
                out["cover_square_url"] = sq
            hz = _image_url(covers.get("horizontal"))
            if hz:
                out["cover_horizontal_url"] = hz

    # Счётчики связанных сущностей (из Apollo, без доп. запросов).
    for prefix, key in (
            ("audience", "audience_count"),
            ("relatedMovies", "related_count"),
            ("keywords", "keywords_count"),
            ("trailers", "trailers_count"),
            ("soundtrack", "soundtracks_count"),
            ("post", "posts_count"),
            ("premieres", "premieres_count")):
        total = _paging_total(data, prefix)
        if total:
            out[key] = total
    img_total = 0
    for k, v in data.items():
        if isinstance(k, str) and k.startswith("images") \
                and isinstance(v, dict):
            t = as_int(v.get("total"))
            if t and t > img_total:
                img_total = t
    if img_total:
        out["images_total"] = img_total

    # Trailer из mainTrailer / trailer / trailerId
    tid: str | None = None
    for key in ("mainTrailer", "trailer"):
        tr = data.get(key)
        if not isinstance(tr, dict):
            continue
        if isinstance(tr.get("id"), int):
            tid = str(tr["id"])
            break
        ref = tr.get("__ref")
        if isinstance(ref, str):
            m = re.match(r"Trailer:(\d+)", ref)
            if m:
                tid = m.group(1)
                break
    if not tid and isinstance(data.get("trailerId"), int):
        tid = str(data["trailerId"])
    if tid:
        out["trailer_url"] = (
            f"https://widgets.kinopoisk.ru/discovery/trailer/{tid}"
            f"?onlyPlayer=1&autoplay=1&cover=1")

    prem = data.get("premieres")
    if isinstance(prem, dict):
        for it in (prem.get("items") or []):
            if not isinstance(it, dict):
                continue
            dt = it.get("date") or it.get("eventDate")
            if not dt:
                continue
            dt_str = str(dt)
            iso = dt_str[:10] if ISO_DATE_RE.match(dt_str[:10]) \
                else parse_ru_date(dt_str)
            if not iso:
                continue
            kind = str(it.get("type") or it.get("eventType") or "").lower()
            country = str(it.get("country") or "").lower()
            if "digital" in kind or "цифров" in kind:
                _set_if_empty(out, "premiere_digital", iso)
            elif "росси" in country or "russia" in country:
                _set_if_empty(out, "premiere_ru", iso)
            elif "world" in kind or "мир" in kind or not kind:
                _set_if_empty(out, "premiere_world", iso)


# ============================================================
#        APOLLO: кредиты / similar / сезоны / лукапы
# ============================================================
def _extract_credits_from_apollo(apollo: dict, film: dict,
                                 body: str) -> list[dict]:
    role_from_scalar = {
        "DIRECTOR": "director", "WRITER": "writer",
        "PRODUCER": "producer", "COMPOSER": "composer",
        "OPERATOR": "operator", "EDITOR": "editor",
        "VOICEOVER": "voice", "VOICE": "voice",
    }
    role_from_array = (
        (frozenset({"ACTOR", "CAMEO", "UNCREDITED"}), "actor"),
        (frozenset({"PRODUCTION_DESIGNER", "DESIGN", "ART",
                    "COSTUMER", "DECORATOR"}), "artist"),
    )

    rows: list[dict] = []
    order: dict[str, int] = {}
    seen: set[tuple] = set()

    for k, v in film.items():
        if not isinstance(k, str) or not k.startswith("members("):
            continue
        if not isinstance(v, dict):
            continue
        items = v.get("items") or []
        if not items:
            continue

        role: str | None = None
        m = re.search(r'"role"\s*:\s*"([A-Z_]+)"', k)
        if m:
            role = role_from_scalar.get(m.group(1))
        if role is None:
            m = re.search(r'"role"\s*:\s*\[([^\]]+)\]', k)
            if m:
                roles_set = {r.strip().strip('"')
                             for r in m.group(1).split(",") if r.strip()}
                for need, mapped in role_from_array:
                    if need <= roles_set:
                        role = mapped
                        break
        if role is None:
            role = "other"

        for it in items:
            crew = _resolve_obj(apollo, it) or it
            if not isinstance(crew, dict):
                continue
            person_ref = crew.get("person")
            person = _resolve_obj(apollo, person_ref)
            if not isinstance(person, dict):
                person = _resolve_person_from_body(body, person_ref)
            if not isinstance(person, dict):
                continue
            name = (clean(person.get("nameRus"))
                    or clean(person.get("name"))
                    or clean(person.get("nameEn"))
                    or clean(person.get("originalName")))
            if not name:
                continue
            char = clean(crew.get("description")) \
                if role in ("actor", "voice") else None
            pid = person.get("id")
            pid = pid if isinstance(pid, int) else None
            fp = (role, name, char or "")
            if fp in seen:
                continue
            seen.add(fp)
            order[role] = order.get(role, 0) + 1
            rows.append({"role_type": role, "name": name,
                         "character_name": char,
                         "person_id": pid,
                         "order_no": order[role]})
    return rows


def _extract_similar_from_apollo(apollo: dict, film: dict,
                                 kp_id: int) -> list[dict]:
    rows: list[dict] = []
    seen: set[tuple] = set()
    paging = _find_paging_field(film, "relatedMovies")
    if not paging:
        return rows
    for it in (paging.get("items") or []):
        movie = _resolve_obj(apollo, it) or it
        if not isinstance(movie, dict):
            continue
        mid = movie.get("id")
        if not isinstance(mid, int) or mid == kp_id:
            continue
        rel_raw = str(movie.get("relationType") or "").upper()
        rel = APOLLO_RELATION_MAP.get(rel_raw, "related")
        if (mid, rel) in seen:
            continue
        seen.add((mid, rel))
        rows.append({"similar_kp_id": mid, "relation": rel})
    return rows


def _extract_seasons_from_apollo(apollo: dict, film: dict
                                 ) -> tuple[list[dict], list[dict]]:
    seasons_out: list[dict] = []
    episodes_out: list[dict] = []

    paging = _find_paging_field(film, "seasons")
    if paging:
        for it in (paging.get("items") or []):
            season = _resolve_obj(apollo, it)
            if not isinstance(season, dict):
                continue
            s_no = season.get("number")
            if not isinstance(s_no, int):
                continue
            eps = season.get("episodes") or []
            ep_count = 0
            years: list[int] = []
            for ep_it in eps:
                ep = _resolve_obj(apollo, ep_it)
                if not isinstance(ep, dict):
                    continue
                ep_no = ep.get("number")
                if not isinstance(ep_no, int):
                    continue
                release = ep.get("releaseDate") or ep.get("release_date")
                release_iso = None
                if isinstance(release, str):
                    release_iso = (release[:10]
                                   if ISO_DATE_RE.match(release[:10]) else None)
                    if release_iso:
                        y = as_int(release_iso[:4])
                        if y:
                            years.append(y)
                ep_dur = ep.get("duration")
                if not isinstance(ep_dur, int):
                    ep_dur = None
                episodes_out.append({
                    "season_number": s_no,
                    "episode_number": ep_no,
                    "title": clean(ep.get("name") or ep.get("title")),
                    "release_date": release_iso,
                    "duration_minutes": ep_dur,
                    "description": clean(ep.get("synopsis")),
                })
                ep_count += 1
            seasons_out.append({
                "season_number": s_no,
                "year": min(years) if years else None,
                "episodes_count": ep_count or None,
                "title": None, "description": None,
            })

    if not episodes_out:
        eps_paging = _find_paging_field(film, "episodes")
        if eps_paging:
            for it in (eps_paging.get("items") or []):
                ep = _resolve_obj(apollo, it)
                if not isinstance(ep, dict):
                    continue
                s_no = ep.get("seasonNumber") or ep.get("season_number")
                ep_no = ep.get("number") or ep.get("episodeNumber")
                if not isinstance(s_no, int) or not isinstance(ep_no, int):
                    continue
                release = ep.get("releaseDate") or ep.get("release_date")
                release_iso = None
                if isinstance(release, str) and ISO_DATE_RE.match(release[:10]):
                    release_iso = release[:10]
                episodes_out.append({
                    "season_number": s_no,
                    "episode_number": ep_no,
                    "title": clean(ep.get("name") or ep.get("title")),
                    "release_date": release_iso,
                    "duration_minutes": (ep.get("duration")
                                         if isinstance(ep.get("duration"), int)
                                         else None),
                    "description": clean(ep.get("synopsis")),
                })

    episodes_out.sort(key=lambda e: (e["season_number"], e["episode_number"]))
    return seasons_out, episodes_out


def _extract_releases_from_apollo(film: dict) -> list[dict]:
    """Релизы носителей (DVD/Blu-ray/цифра) из Apollo `releases`."""
    rows: list[dict] = []
    for it in (film.get("releases") or []):
        if not isinstance(it, dict):
            continue
        date = str(it.get("date") or "")[:10] or None
        rtype = it.get("type")
        ids: list[int] = []
        for rel in (it.get("releasers") or []):
            ref = rel.get("__ref") if isinstance(rel, dict) else None
            if isinstance(ref, str):
                m = re.search(r":(\d+)$", ref)
                if m:
                    ids.append(int(m.group(1)))
        rows.append({"type": rtype, "date": date,
                     "releaser_ids": ids or None,
                     "order_no": len(rows) + 1})
    return rows


def _extract_lookup_from_apollo(apollo: dict, film: dict, out: dict) -> None:
    for field, json_field in (("genres", "genres_json"),
                              ("countries", "countries_json")):
        items = film.get(field)
        if not isinstance(items, list) or not items:
            continue
        resolved = []
        for it in items:
            obj = _resolve_obj(apollo, it)
            if obj:
                resolved.append(obj)
        names = [clean(g.get("name")) for g in resolved if g.get("name")]
        names = [n for n in names if n]
        if names:
            _set_if_empty(out, json_field, json_list(names))


def _extract_audience_from_apollo(apollo: dict, film: dict) -> list[dict]:
    """Аудитория по странам (просмотры/покупки) из Apollo: `count` + страна."""
    rows: list[dict] = []
    for key, val in film.items():
        if not isinstance(key, str) or not key.startswith("audience(") \
                and key != "audience":
            continue
        if not isinstance(val, dict):
            continue
        for it in (val.get("items") or []):
            if not isinstance(it, dict):
                continue
            count = as_int(it.get("count"))
            if count is None:
                continue
            country_obj = _resolve_obj(apollo, it.get("country")) or {}
            country = clean(country_obj.get("name")) if isinstance(
                country_obj, dict) else None
            rows.append({"country": country, "count": count,
                         "order_no": len(rows) + 1})
        if rows:
            break
    return rows


def parse_apollo_full(html: str, kp_id: int) -> dict:
    result = {"values": {}, "credits": [], "similar": [],
              "seasons": [], "episodes": [], "ok": False,
              "strategy": "fail",
              "flags": {"facts_total": 0, "bloopers_total": 0,
                        "related_movies_total": 0, "seasons_total": 0,
                        "episodes_total": 0, "has_main_trailer": False,
                        "awards_total": 0, "watchability_total": 0,
                        "keywords_total": 0, "trailers_total": 0,
                        "images_total": 0, "reviews_total": 0,
                        "has_box": False}}
    body = _get_script_bodies(html)
    if not body:
        return result

    apollo = _extract_full_apollo(body)
    strategy = "full_dict"
    if apollo is None:
        apollo = _collect_mini_apollo(body)
        strategy = "mini"
    if not apollo:
        return result

    film = _find_film_node(apollo, kp_id)
    if film is None:
        return result

    values = result["values"]
    _parse_film_dict(film, values, apollo)
    _extract_lookup_from_apollo(apollo, film, values)
    result["audience"] = _extract_audience_from_apollo(apollo, film)
    result["releases"] = _extract_releases_from_apollo(film)
    result["credits"] = _extract_credits_from_apollo(apollo, film, body)
    result["similar"] = _extract_similar_from_apollo(apollo, film, kp_id)
    seasons, episodes = _extract_seasons_from_apollo(apollo, film)
    result["seasons"] = seasons
    result["episodes"] = episodes
    result["flags"] = _extract_skip_flags(film)
    result["ok"] = True
    result["strategy"] = strategy
    return result


# ============================================================
#           DOM-FALLBACK (всегда вызывается — добирает поля)
# ============================================================
def _jsonld(soup: BeautifulSoup) -> dict | None:
    candidates: list[dict] = []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(script.string or "")
        except (ValueError, TypeError):
            continue
        items = data if isinstance(data, list) else [data]
        for it in items:
            if isinstance(it, dict) and it.get("@type") in ("Movie", "TVSeries"):
                candidates.append(it)
    if not candidates:
        return None

    def score(d):
        return sum(1 for k in ("name", "description", "image", "genre",
                              "actor", "director", "aggregateRating",
                              "datePublished") if d.get(k))
    candidates.sort(key=score, reverse=True)
    return candidates[0]


def _dt_ids(soup: BeautifulSoup) -> dict[str, str]:
    out: dict[str, str] = {}
    for el in soup.find_all(attrs={"data-test-id": True}):
        key = el.get("data-test-id")
        if not key or key in out:
            continue
        txt = el.get_text(" ", strip=True)
        if txt and len(txt) < 500:
            out[key] = txt
    return out


def _meta(soup: BeautifulSoup, prop: str) -> str | None:
    m = soup.find("meta", attrs={"property": prop}) or \
        soup.find("meta", attrs={"name": prop})
    return clean(m.get("content")) if m else None


def _extract_dt_staff(soup: BeautifulSoup) -> list[dict]:
    rows: list[dict] = []
    order: dict[str, int] = {}
    seen: set[tuple] = set()
    for key, role in DT_STAFF_ROLES.items():
        for el in soup.find_all(attrs={"data-test-id": key}):
            names: list[str] = []
            for a in el.find_all("a", href=re.compile(r"/name/\d+")):
                n = clean(a.get_text(" ", strip=True))
                if n and n not in names:
                    names.append(n)
            if not names:
                text = _ROLE_PREFIX_RE.sub("", el.get_text(" ", strip=True))
                names = [clean(x) for x in text.split(",") if clean(x)]
            for n in names:
                fp = (role, n)
                if fp in seen:
                    continue
                seen.add(fp)
                order[role] = order.get(role, 0) + 1
                rows.append({"role_type": role, "name": n,
                             "character_name": None,
                             "order_no": order[role]})
    return rows


def _parse_premieres_dom(soup: BeautifulSoup, dt: dict) -> dict:
    out = {"world": None, "ru": None, "digital": None}

    def assign(kind, iso):
        if iso and not out[kind]:
            out[kind] = iso

    if "worldPremieres" in dt:
        assign("world", parse_ru_date(dt["worldPremieres"]))
    if "ruPremiere" in dt:
        assign("ru", parse_ru_date(dt["ruPremiere"]))
    for label, kind in (("Премьера в мире", "world"),
                        ("Премьера в России", "ru"),
                        ("Цифровая премьера", "digital")):
        for s in soup.find_all(string=re.compile(label, re.IGNORECASE)):
            parent = s.parent
            if parent:
                iso = parse_ru_date(parent.get_text(" ", strip=True))
                if iso:
                    assign(kind, iso)
                    break
    return out


def _parse_alternatives_dom(soup: BeautifulSoup) -> list[str]:
    alts: list[str] = []
    for block in soup.find_all(
            attrs={"data-test-id": re.compile(
                r"title-alt|alt-names|alt-names-list|alternative",
                re.IGNORECASE)}):
        for el in block.find_all(["li", "span", "p"]):
            t = clean(el.get_text(" ", strip=True))
            if t and t not in alts:
                alts.append(t)
    return alts


def _parse_backdrop_from_main(soup: BeautifulSoup) -> str | None:
    for el in soup.find_all(
            attrs={"data-test-id": re.compile(
                r"backdrop|cover", re.IGNORECASE)}):
        for img in el.find_all("img"):
            src = img.get("src") or img.get("data-src")
            if _is_valid_image(src):
                return clean(src)
    for el in soup.find_all(style=re.compile(r"background-image")):
        m = re.search(r"url\(['\"]?([^'\")]+)['\"]?\)", el["style"])
        if m and _is_valid_image(m.group(1)):
            return clean(m.group(1))
    return None


def _parse_poster_from_jsonld(jsonld: dict) -> str | None:
    if not jsonld:
        return None
    img = jsonld.get("image")
    if isinstance(img, str) and _is_valid_image(img):
        return _upgrade_poster_url(img)
    if isinstance(img, dict):
        url = img.get("url") or img.get("contentUrl")
        if isinstance(url, str) and _is_valid_image(url):
            return _upgrade_poster_url(url)
    return None


def dom_fallback(soup: BeautifulSoup, values: dict, kp_id: int,
                 final_url: str) -> dict:
    out = dict(values)
    out.setdefault("source_url", final_url)
    jsonld = _jsonld(soup)
    dt = _dt_ids(soup)

    if jsonld:
        t = (jsonld.get("@type") or "").lower()
        out.setdefault("content_type", "series" if t == "tvseries" else "film")
        _set_if_empty(out, "title_ru", clean(jsonld.get("name")))
        _set_if_empty(out, "title_original",
                      clean(jsonld.get("alternateName")
                            or jsonld.get("alternativeHeadline")))
        _set_if_empty(out, "description",
                      _clean_description(clean(jsonld.get("description"))))

        poster = _parse_poster_from_jsonld(jsonld)
        if poster:
            out["poster_url"] = poster

        _set_if_empty(out, "age_rating",
                      _age_rating_from_any(jsonld.get("contentRating")))
        ar = jsonld.get("aggregateRating") or {}
        _set_if_empty(out, "rating_kp", as_float(ar.get("ratingValue")))
        _set_if_empty(out, "rating_kp_count", as_int(ar.get("ratingCount")))

        g = jsonld.get("genre") or []
        if isinstance(g, str):
            g = [g]
        if g:
            _set_if_empty(out, "genres_json",
                          json_list([str(x) for x in g]))

        dp = jsonld.get("datePublished") or jsonld.get("dateCreated")
        if dp and ISO_DATE_RE.match(str(dp)[:10]):
            _set_if_empty(out, "premiere_world", str(dp)[:10])

        trailer = jsonld.get("trailer")
        if isinstance(trailer, dict):
            url = clean(trailer.get("url") or trailer.get("embedUrl"))
            if url:
                _set_if_empty(out, "trailer_url", url)

    og = _meta(soup, "og:image")
    if _is_valid_image(og):
        _set_if_empty(out, "backdrop_url", og)
    _set_if_empty(out, "title_ru", _meta(soup, "og:title"))

    if "year" in dt:
        m = re.search(r"(\d{4})", dt["year"])
        if m:
            _set_if_empty(out, "year", int(m.group(1)))
        ms = SEASON_HINT_RE.search(dt["year"])
        if ms:
            _set_if_empty(out, "seasons_count", int(ms.group(1)))

    if "countries" in dt:
        text = re.sub(r"^Страна\s*", "", dt["countries"]).strip()
        if text:
            _set_if_empty(out, "countries_json",
                          json_list([c.strip() for c in text.split(",")
                                     if c.strip()]))

    for k in ("slogan", "tagline"):
        if k in dt:
            sl = _clean_slogan(dt[k])
            if sl:
                _set_if_empty(out, "slogan", sl)
                break

    if "age-limits" in dt:
        _set_if_empty(out, "age_rating",
                      _age_rating_from_any(dt["age-limits"]))
    if "ratingMPAA" in dt:
        _set_if_empty(out, "age_rating",
                      _age_rating_from_any(dt["ratingMPAA"]))
    if "ageRestriction" in dt:
        _set_if_empty(out, "age_rating",
                      _age_rating_from_any(dt["ageRestriction"]))

    prem = _parse_premieres_dom(soup, dt)
    _set_if_empty(out, "premiere_world", prem["world"])
    _set_if_empty(out, "premiere_ru", prem["ru"])
    _set_if_empty(out, "premiere_digital", prem["digital"])

    alts = _parse_alternatives_dom(soup)
    ru_t = out.get("title_ru")
    orig_t = out.get("title_original")
    alts = [a for a in alts if a and a != ru_t and a != orig_t]
    if alts:
        _set_if_empty(out, "title_alternative_json", json_list(alts))

    _set_if_empty(out, "backdrop_url", _parse_backdrop_from_main(soup))

    if not out.get("title_ru"):
        h1 = soup.find("h1")
        if h1:
            _set_if_empty(out, "title_ru",
                          clean(h1.get_text(" ", strip=True)))

    if out.get("poster_url"):
        out["poster_url"] = _upgrade_poster_url(out["poster_url"])

    out["_dt_staff"] = _extract_dt_staff(soup)
    return out


def _finalize_values(values: dict, final_url: str) -> None:
    is_series_url = "/series/" in final_url
    _set_if_empty(values, "source_url", final_url)

    if is_series_url:
        values.setdefault("content_type", "series")
    values.setdefault(
        "content_type",
        "series" if (values.get("seasons_count") or 0) > 1 else "film",
    )
    if values.get("content_type") == "series":
        values.pop("duration_minutes", None)
        sdur = values.pop("_series_duration", None)
        if sdur:
            values["duration_minutes"] = sdur
        values.setdefault("seasons_count", 0)
        if values.get("episodes_count") is None:
            values["episodes_count"] = 0
    else:
        values.pop("_series_duration", None)

    today = date.today().isoformat()
    if values.get("premiere_world"):
        values["status"] = ("released" if values["premiere_world"] <= today
                            else "upcoming")
        values["is_released"] = 1 if values["status"] == "released" else 0
    elif values.get("year"):
        values["status"] = ("released" if values["year"] <= date.today().year
                            else "upcoming")
        values["is_released"] = 1 if values["status"] == "released" else 0
    else:
        values["status"] = "unknown"


# ============================================================
#       ПАРСЕРЫ ДОП. СТРАНИЦ
# ============================================================
def _staff_role_from_header(text: str) -> str | None:
    low = (text or "").lower()
    for needle, role in STAFF_ROLE_MAP:
        if needle in low:
            return role
    return None


def _extract_character(a) -> str | None:
    parent = a
    for _ in range(4):
        parent = parent.parent if parent else None
        if not parent:
            break
        text = parent.get_text(" ", strip=True)
        m = re.search(r"(?:в\s+роли|роль)\s*[:\-]?\s*(.+?)$",
                      text, re.IGNORECASE | re.DOTALL)
        if m:
            val = clean(m.group(1))
            if val and 20 < len(val) < 200 and val.lower() != "себя":
                return val
    return None


def parse_staff_page(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    order: dict[str, int] = {}
    seen: set[tuple] = set()

    def add(role, name, char):
        fp = (role, name, char or "")
        if fp in seen:
            return
        seen.add(fp)
        order[role] = order.get(role, 0) + 1
        rows.append({"role_type": role, "name": name,
                     "character_name": char, "order_no": order[role]})

    for section in soup.find_all(
            attrs={"data-test-id": re.compile(
                r"staff|cast|creator", re.IGNORECASE)}):
        h = section.find(["h2", "h3", "h4"])
        role = _staff_role_from_header(h.get_text(" ", strip=True) if h else "")
        if not role:
            continue
        for a in section.find_all("a", href=re.compile(r"/name/\d+")):
            name = clean(a.get_text(" ", strip=True))
            if not name:
                continue
            char = _extract_character(a) if role in ("actor", "voice") else None
            add(role, name, char)

    if not rows:
        for h in soup.find_all(["h2", "h3", "h4"]):
            role = _staff_role_from_header(h.get_text(" ", strip=True))
            if not role:
                continue
            block = h.find_parent(["section", "div"])
            if not block:
                continue
            for a in block.find_all("a", href=re.compile(r"/name/\d+")):
                name = clean(a.get_text(" ", strip=True))
                if not name:
                    continue
                char = _extract_character(a) if role in ("actor", "voice") else None
                add(role, name, char)
    return rows


def parse_episodes_page(html: str) -> tuple[list[dict], list[dict], int | None]:
    soup = BeautifulSoup(html, "lxml")
    seasons: list[dict] = []
    episodes: list[dict] = []
    first_dur: int | None = None

    for block in soup.find_all(
            attrs={"data-test-id": re.compile(r"^eplists", re.IGNORECASE)}):
        block_id = block.get("data-test-id") or ""
        sm = re.search(r"eplists-?(\d+)", block_id)
        season_no = int(sm.group(1)) if sm else 1
        items = block.find_all(attrs={"data-test-id": re.compile(
            r"^eplists-.*item|episode-item", re.IGNORECASE)}) or block.find_all("li")
        for i, it in enumerate(items, start=1):
            num_el = it.find(attrs={"data-test-id": re.compile(
                r"number|num", re.IGNORECASE)})
            ep_no = as_int(num_el.get_text(strip=True)) if num_el else i
            name_el = it.find(attrs={"data-test-id": re.compile(
                r"name", re.IGNORECASE)}) or it.find("a")
            title = clean(name_el.get_text(" ", strip=True)) if name_el else None
            text = it.get_text(" ", strip=True)
            dm = EP_DATE_RE.search(text)
            rdate = _iso_from_dmy(dm) if dm else None
            dur = None
            dm2 = re.search(r"(\d+)\s*мин", text)
            if dm2:
                dur = as_int(dm2.group(1))
            if first_dur is None and dur:
                first_dur = dur
            ep_link = None
            a = it.find("a", href=re.compile(r"/episodes/\d+/\d+"))
            if a:
                ep_link = urljoin(BASE, a["href"])
            episodes.append({
                "season_number": season_no, "episode_number": ep_no or i,
                "title": title, "release_date": rdate,
                "duration_minutes": dur, "description": None,
                "_link": ep_link,
            })

    if not episodes:
        # Старый XHTML-макет страницы серий: названия лежат в тексте ссылок
        # вида `/series/<id>/season-<s>/episode-<e>`. Кинопоиск отдаёт его
        # вместо нового (`data-test-id="eplists"`) части сериалов.
        seen: set[tuple[int, int]] = set()
        for a in soup.select("a.episode-page-link[href]"):
            href = a.get("href") or ""
            m = re.search(r"/season-(\d+)/episode-(\d+)", href)
            if not m:
                continue
            s_no, e_no = int(m.group(1)), int(m.group(2))
            if (s_no, e_no) in seen:
                continue
            seen.add((s_no, e_no))
            episodes.append({
                "season_number": s_no, "episode_number": e_no,
                "title": clean(a.get_text(" ", strip=True)),
                "release_date": None, "duration_minutes": None,
                "description": None, "_link": urljoin(BASE, href),
            })

    if not episodes:
        for row in soup.find_all("tr"):
            cells = [c.get_text(" ", strip=True)
                     for c in row.find_all(["td", "th"])]
            if len(cells) < 2:
                continue
            m = re.match(r"(\d+)\s*сезон[,\s]+(\d+)\s*серия",
                         cells[0], re.IGNORECASE)
            if m:
                episodes.append({
                    "season_number": int(m.group(1)),
                    "episode_number": int(m.group(2)),
                    "title": clean(cells[1]) if len(cells) > 1 else None,
                    "release_date": None, "duration_minutes": None,
                    "description": None, "_link": None,
                })

    by_season: dict[int, list[dict]] = {}
    for ep in episodes:
        by_season.setdefault(ep["season_number"], []).append(ep)
    for s_no in sorted(by_season):
        eps = by_season[s_no]
        years = []
        for ep in eps:
            if ep["release_date"]:
                y = as_int(ep["release_date"][:4])
                if y:
                    years.append(y)
        seasons.append({
            "season_number": s_no,
            "year": min(years) if years else None,
            "episodes_count": len(eps), "title": None, "description": None,
        })
    episodes.sort(key=lambda e: (e["season_number"], e["episode_number"]))
    return seasons, episodes, first_dur


def parse_episode_page(html: str) -> tuple[int | None, str | None]:
    soup = BeautifulSoup(html, "lxml")
    dur = None
    syn = None
    for el in soup.find_all(attrs={"data-test-id": re.compile(
            r"duration", re.IGNORECASE)}):
        dur = parse_duration(el.get_text(" ", strip=True))
        if dur:
            break
    for el in soup.find_all(attrs={"data-test-id": re.compile(
            r"synopsis|description", re.IGNORECASE)}):
        t = clean(el.get_text(" ", strip=True))
        if t and len(t) > 20:
            syn = t
            break
    if not syn:
        syn = _meta(soup, "description")
    return dur, syn


def parse_relations_page(html: str, kp_id: int) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[tuple] = set()

    def add(target, relation):
        if target == kp_id or (target, relation) in seen:
            return
        seen.add((target, relation))
        rows.append({"similar_kp_id": target, "relation": relation})

    for h in soup.find_all(["h2", "h3", "h4"]):
        header = h.get_text(" ", strip=True).lower()
        rel = None
        for needle, r in RELATION_TITLE_MAP:
            if needle in header:
                rel = r
                break
        if not rel:
            continue
        block = h.find_parent(["section", "div"])
        if not block:
            continue
        for a in block.find_all("a", href=re.compile(r"/film/\d+|/series/\d+")):
            m = re.search(r"/(?:film|series)/(\d+)", a["href"])
            if m:
                add(int(m.group(1)), rel)
    return rows


def parse_similar_page(html: str, kp_id: int) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[int] = set()
    for a in soup.find_all("a", href=re.compile(r"/film/\d+|/series/\d+")):
        m = re.search(r"/(?:film|series)/(\d+)", a["href"])
        if not m:
            continue
        sid = int(m.group(1))
        if sid == kp_id or sid in seen:
            continue
        seen.add(sid)
        rows.append({"similar_kp_id": sid, "relation": "similar"})
    return rows


def parse_facts_page(html: str, default_type: str = "fact") -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    for i, block in enumerate(soup.find_all(
            attrs={"data-test-id": re.compile(
                r"^fact|^blooper", re.IGNORECASE)}), start=1):
        text = clean(block.get_text(" ", strip=True))
        if not text or len(text) < 20:
            continue
        low = text.lower()
        spoiler = 1 if ("спойлер" in low
                        or block.get("data-spoiler") == "true") else 0
        kind = default_type
        if "blooper" in (block.get("data-test-id") or "").lower():
            kind = "blooper"
        rows.append({"text": text, "type": kind, "spoiler": spoiler,
                     "order_no": i})
    return rows


def parse_studios_page(html: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    names: list[str] = []
    # Старая страница /film/{id}/studio/: ссылки вида
    # /lists/m_act[studio]/32/ (плюс запасной вариант /studio/32/).
    href_re = re.compile(r"/(?:studio|lists/m_act\[studio\])/\d+")
    for a in soup.find_all("a", href=href_re):
        name = clean(a.get_text(" ", strip=True))
        if name and name not in names:
            names.append(name)
    return names


def parse_awards_page(html: str) -> list[dict]:
    """Награды/номинации с серверной страницы /film/{id}/awards/."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    award = year = None
    win = None
    for tr in soup.find_all("tr"):
        td = tr.find("td")
        if not td:
            continue
        link = td.find("a", href=re.compile(r"^/awards/"))
        if link:
            txt = clean(link.get_text(" ", strip=True)) or ""
            m = re.match(r"(.+?),\s*(\d{4})\s*год", txt)
            if m:
                award, year = m.group(1).strip(), int(m.group(2))
                win = None
                continue
        txt = clean(td.get_text(" ", strip=True)) or ""
        if txt.startswith("Победитель"):
            win = True
            continue
        if txt.startswith("Номинации"):
            win = False
            continue
        ul = td.find("ul", class_="trivia")
        if ul and award is not None and win is not None:
            for li in ul.find_all("li", class_="trivia"):
                nom = clean(li.get_text(" ", strip=True)) or ""
                if nom:
                    rows.append({"award": award, "year": year,
                                 "nomination": nom, "win": win})
    return rows


def parse_reviews_page(html: str, limit: int = 20) -> list[dict]:
    """Рецензии с серверной страницы /film/{id}/reviews/ (автор, текст, дата)."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    for item in soup.find_all("div", class_="reviewItem"):
        if len(rows) >= limit:
            break
        author = item.find(attrs={"itemprop": "name"})
        title = item.find("p", class_="sub_title")
        body = item.find(attrs={"itemprop": "reviewBody"})
        date = item.find("span", class_="date")
        resp = item.find("div", class_="response")
        classes = resp.get("class") if resp else []
        kind = ("positive" if "good" in classes
                else "negative" if "bad" in classes
                else "neutral" if "neutral" in classes else None)
        text = clean(body.get_text(" ", strip=True)) if body else None
        if not text:
            continue
        rows.append({
            "author": clean(author.get_text(" ", strip=True)) if author else None,
            "title": clean(title.get_text(" ", strip=True)) if title else None,
            "text": text,
            "date": clean(date.get_text(" ", strip=True)) if date else None,
            "type": kind,
        })
    return rows


def parse_keywords_page(html: str) -> list[dict]:
    """Ключевые слова с серверной страницы /film/{id}/keywords/."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[str] = set()
    for ul in soup.find_all("ul", class_="keywordsList"):
        for li in ul.find_all("li"):
            a = li.find("a")
            if not a:
                continue
            name = clean(a.get("data-real-keyword")
                         or a.get_text(" ", strip=True)) or ""
            if not name or name in seen:
                continue
            seen.add(name)
            m = re.search(r"/lists/m_act\[keyword\]/(\d+)/",
                          a.get("href") or "")
            rows.append({"keyword": name,
                         "keyword_id": int(m.group(1)) if m else None,
                         "order_no": len(rows) + 1})
    return rows


def _abs_url(url: str | None) -> str | None:
    """Нормализует URL Кинопоиска (`//cdn...` → `https://cdn...`)."""
    if not isinstance(url, str) or not url.strip():
        return None
    u = url.strip()
    if u.startswith("//"):
        return "https:" + u
    return u


def _image_url(node) -> str | None:
    """URL из Apollo-узла Image (`avatarsUrl`/`fallbackUrl`)."""
    if not isinstance(node, dict):
        return None
    return _abs_url(node.get("avatarsUrl") or node.get("fallbackUrl"))


def parse_video_page(html: str, kp_id: int) -> list[dict]:
    """Список видео с серверной страницы /film/{id}/video/."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[int] = set()
    pattern = re.compile(rf"^/film/{kp_id}/video/(\d+)/$")
    for a in soup.find_all("a", href=True):
        m = pattern.match(a["href"])
        if not m:
            continue
        vid = int(m.group(1))
        if vid in seen:
            continue
        title = clean(a.get_text(" ", strip=True))
        if not title:
            continue
        seen.add(vid)
        rows.append({
            "video_id": vid,
            "title": title,
            "type": None,
            "url": f"https://www.kinopoisk.ru/film/{kp_id}/video/{vid}/",
            "embed_url": ("https://widgets.kinopoisk.ru/discovery/trailer/"
                          f"{vid}?onlyPlayer=1&autoplay=1&cover=1"),
            "order_no": len(rows) + 1,
        })
    return rows


def parse_video_ids(html: str, kp_id: int) -> set[int]:
    return {v["video_id"] for v in parse_video_page(html, kp_id)}


def classify_video_type(title: str) -> str:
    """Тип видео по названию (без доп. запросов к страницам type/)."""
    t = (title or "").lower()
    if "трейлер" in t or "trailer" in t:
        return "trailer"
    if re.search(r"тв-|\bтв\b|\btv\b|\btv-", t):
        return "tv"
    return "other"


def parse_gallery_page(html: str, kind: str) -> list[dict]:
    """Картинки одного типа с /film/{id}/{kind}/ (оригинал + размеры)."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[int] = set()
    link_re = re.compile(r"^/picture/(\d+)/$")
    for a in soup.find_all("a", href=True):
        m = link_re.match(a["href"])
        if not m:
            continue
        pid = int(m.group(1))
        if pid in seen:
            continue
        # ищем ближайший контейнер ровно с одной картинкой и ссылкой «Оригинал»
        cont = a.parent
        orig = None
        while cont is not None:
            pics = cont.find_all("a", href=link_re)
            dl = cont.find("a", href=lambda h: isinstance(h, str)
                           and h.endswith("/orig"))
            if len(pics) == 1 and dl is not None:
                orig = dl.get("href")
                break
            cont = cont.parent
        if not orig:
            img = a.find("img")
            orig = (img.get("src") if img else None)
        orig = _abs_url(orig)
        if not orig:
            continue
        width = height = None
        if cont is not None:
            txt = cont.get_text(" ", strip=True)
            mm = re.search(r"(\d{2,5})\s*[×x]\s*(\d{2,5})", txt)
            if mm:
                width, height = int(mm.group(1)), int(mm.group(2))
        seen.add(pid)
        rows.append({
            "image_type": kind,
            "picture_id": pid,
            "url": orig,
            "width": width,
            "height": height,
            "order_no": len(rows) + 1,
        })
    return rows


def parse_search_page(html: str) -> list[dict]:
    """Краткие карточки из выдачи `/s/type/film/list/...` (SERP)."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []
    seen: set[int] = set()
    for el in soup.select("div.element"):
        a = el.select_one("p.name a")
        if a is None:
            continue
        m = re.match(r"^/(film|series)/(\d+)/", a.get("href", ""))
        if not m:
            continue
        kp_id = int(m.group(2))
        if kp_id in seen:
            continue
        seen.add(kp_id)

        title = clean(a.get_text(" ", strip=True)) or ""
        kind = a.get("data-type")
        if kind not in ("film", "series"):
            kind = "series" if ("(сериал)" in title or m.group(1) == "series") else "film"
        title_clean = re.sub(r"\s*\((?:мини-)?сериал\)\s*$", "", title) or title

        year_start = year_end = None
        year_el = el.select_one(".year")
        if year_el:
            ym = re.search(r"(\d{4})\s*(?:[–—-]\s*(\d{4}))?",
                           year_el.get_text(" ", strip=True))
            if ym:
                year_start = int(ym.group(1))
                year_end = int(ym.group(2)) if ym.group(2) else None

        rating = rating_count = None
        r_el = el.select_one("div.rating")
        if r_el:
            val = clean(r_el.get_text(" ", strip=True))
            if val and val not in DASH_VALUES:
                try:
                    rating = float(val.replace(",", "."))
                except ValueError:
                    rating = None
            rt = r_el.get("title") or ""
            cm = re.search(r"([\d\s\u00a0]+)\)", rt)
            if cm:
                rating_count = as_int(re.sub(r"\D", "", cm.group(1)))

        grays = el.select("span.gray")
        gray_texts = [clean(g.get_text(" ", strip=True)) or "" for g in grays]
        title_original = duration = None
        if gray_texts and gray_texts[0]:
            g0 = gray_texts[0]
            dm = re.search(r"(\d+)\s*мин", g0)
            if dm:
                duration = int(dm.group(1))
            orig = re.sub(r",?\s*\d+\s*мин.*$", "", g0).strip(" ,")
            if orig and orig != title_clean:
                title_original = orig

        countries: list[str] = []
        genres: list[str] = []
        if len(gray_texts) > 1 and gray_texts[1]:
            g1 = gray_texts[1]
            gm = re.search(r"\(([^)]+)\)\s*$", g1)
            if gm:
                genres = [re.sub(r"\.{2,}$", "", x).strip()
                          for x in gm.group(1).split(",")]
                genres = [x for x in genres if x]
            before = g1.split("реж.")[0] if "реж." in g1 else g1
            before = re.sub(r"\([^)]*\)\s*$", "", before)
            before = before.replace("...", " ").strip(" ,")
            if before:
                countries = [x.strip() for x in before.split(",") if x.strip()]

        directors = [clean(x.get_text(" ", strip=True))
                     for x in el.select("i.director a")]
        directors = [d for d in directors if d]
        actors: list[str] = []
        if len(grays) > 2:
            actors = [clean(x.get_text(" ", strip=True))
                      for x in grays[-1].select("a")]
            actors = [a for a in actors if a and a != "..."][:10]

        poster = None
        img = el.select_one("p.pic img")
        if img is not None:
            t = img.get("title") or ""
            if isinstance(t, str) and t.startswith("/") and "no-poster" not in t:
                poster = SEARCH_POSTER_BASE + t

        rows.append({
            "kp_id": kp_id,
            "content_type": kind,
            "title_ru": title_clean,
            "title_original": title_original,
            "year": year_start,
            "year_end": year_end,
            "rating_kp": rating,
            "rating_kp_count": rating_count,
            "duration_minutes": duration,
            "countries": countries or None,
            "genres": genres or None,
            "directors": directors or None,
            "actors": actors or None,
            "poster_url": poster,
            "url": f"{BASE}/{m.group(1)}/{kp_id}/",
            "order_no": len(rows) + 1,
        })
    return rows



__all__ = [n for n in list(globals())
           if not n.startswith('__') and n != '__all__']
