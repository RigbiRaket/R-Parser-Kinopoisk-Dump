from __future__ import annotations

from .base import *  # noqa: F401,F403
from .parsers import *  # noqa: F401,F403


# ---------------------------------------------------------------- facts (GraphQL)


def fetch_trivias(kp_id: int, *, session: requests.Session | None = None,
                  timeout: float = 30.0, tv_series: bool = False,
                  limiter=None) -> list[dict]:
    """Факты и киноляпы по kp_id разрешённым GraphQL-запросом сайта.

    Для фильмов — `FilmTrivias` (`filmId`), для сериалов — `TvSeriesTrivias`
    (`tvSeriesId`). Возвращает `[{text, type, spoiler, order_no}]`.
    При ошибке/блокировке — пустой список (сбор не роняем).
    """
    sess = session
    if sess is None:
        sess = requests.Session()
        sess.headers.update(TRIVIAS_HEADERS)
    if tv_series:
        url, query, id_var, root, op_name = (
            TV_TRIVIAS_URL, TV_TRIVIAS_QUERY, "tvSeriesId", "tvSeries", "TvSeriesTrivias")
    else:
        url, query, id_var, root, op_name = (
            TRIVIAS_URL, TRIVIAS_QUERY, "filmId", "film", "FilmTrivias")
    rows: list[dict] = []
    order = 0
    for trivias_type, kind in (("FACT", "fact"), ("BLOOPER", "blooper")):
        offset = 0
        while True:
            payload = {
                "operationName": op_name,
                "variables": {"triviasLimit": TRIVIAS_MAX_LIMIT,
                              "triviasOffset": offset,
                              id_var: int(kp_id),
                              "triviasType": trivias_type},
                "query": query,
            }
            if limiter is not None:
                limiter.acquire()
            try:
                data = sess.post(url, json=payload, timeout=timeout).json()
            except Exception:  # noqa: BLE001
                return rows
            if not isinstance(data, dict):
                return rows
            payload_data = data.get("data") if isinstance(data.get("data"), dict) else {}
            node = (payload_data or {}).get(root) or {}
            tr = node.get("trivias") or {}
            items = tr.get("items") or []
            for it in items:
                text = _trivias_text(it.get("text"))
                if not text:
                    continue
                order += 1
                rows.append({"text": text, "type": kind,
                             "spoiler": 1 if it.get("isSpoiler") else 0,
                             "order_no": order})
            total = int(tr.get("total") or 0)
            offset += TRIVIAS_MAX_LIMIT
            if not items or offset >= total:
                break
    return rows


def fill_filmography(person_id: int, role_slugs: list[str], *,
                     session: requests.Session | None = None,
                     pages: int = 0, per_page: int = FILMOGRAPHY_PAGE,
                     timeout: float = 30.0, limiter=None) -> list[dict]:
    """Полная фильмография персоны (`FilmographyItems`, пагинация по ролям)."""
    sess = session
    if sess is None:
        sess = requests.Session()
        sess.headers.update(TRIVIAS_HEADERS)
    out: list[dict] = []
    seen: set[tuple] = set()
    for slug in (role_slugs or ["ACTOR"]):
        offset = 0
        page_no = 0
        while True:
            variables = {
                "genre": None, "year": None, "orderBy": "YEAR_DESC",
                "itemsLimit": per_page, "itemsOffset": offset,
                "participationsLimit": 30, "withUserData": False,
                "seasonSubscriptionsSupported": True,
                "personId": int(person_id), "roleSlugs": [slug],
            }
            if limiter is not None:
                limiter.acquire()
            try:
                data = sess.post(FILMOGRAPHY_URL, json={
                    "operationName": "FilmographyItems",
                    "variables": variables,
                    "query": FILMOGRAPHY_QUERY,
                }, timeout=timeout).json()
            except Exception:  # noqa: BLE001
                break
            node = (data.get("data") or {}).get("person") \
                if isinstance(data.get("data"), dict) else None
            fr = (node or {}).get("filmographyRelations") or {}
            items = fr.get("items") or []
            total = as_int(fr.get("total"))
            if not items:
                break
            for it in items:
                if not isinstance(it, dict):
                    continue
                movie = it.get("movie") or {}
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
                key = (mid, role, char or "")
                if key in seen:
                    continue
                seen.add(key)
                rating = ((movie.get("rating") or {}).get("kinopoisk") or {})
                rel_years = movie.get("releaseYears") or []
                year = as_int(movie.get("productionYear"))
                if year is None and rel_years:
                    year = as_int(rel_years[0].get("start"))
                top250 = ((movie.get("ratingLists") or {}).get("top250") or {})
                genres = [clean(g.get("name")) for g in (movie.get("genres") or [])
                          if isinstance(g, dict) and g.get("name")]
                countries = [clean(c.get("name"))
                             for c in (movie.get("countries") or [])
                             if isinstance(c, dict) and c.get("name")]
                salaries = []
                for s in ((it.get("salaries") or {}).get("items") or []):
                    if isinstance(s, dict):
                        salaries.append({
                            "amount": as_int(s.get("amount")),
                            "currency": ((s.get("currency") or {}).get("symbol")),
                            "note": clean(s.get("note")),
                        })
                out.append({
                    "kp_id": mid,
                    "content_id": movie.get("contentId"),
                    "title_ru": clean((title or {}).get("russian")),
                    "title_original": clean((title or {}).get("original")),
                    "year": year,
                    "role": role,
                    "character_name": char,
                    "rating_kp": as_float(rating.get("value")),
                    "top250_rank": as_int(top250.get("position")),
                    "is_short_film": bool(movie.get("isShortFilm")),
                    "genres": [g for g in genres if g] or None,
                    "countries": [c for c in countries if c] or None,
                    "release_years": ([{"start": as_int(rel_years[0].get("start")),
                                        "end": as_int(rel_years[0].get("end"))}]
                                      if rel_years else None),
                    "salaries": salaries or None,
                    "order_no": len(out) + 1,
                })
            offset += len(items)
            page_no += 1
            if pages and page_no >= pages:
                break
            if total is not None and offset >= total:
                break
            if len(items) < per_page:
                break
            if page_no > FILMOGRAPHY_MAX_PAGES:
                break
    for i, row in enumerate(out, 1):
        row["order_no"] = i
    return out


# ---------------------------------------------------------------- record
def fetch_watchability(kp_id: int, *, session=None,
                       timeout: float = 30.0, limiter=None) -> dict:
    """«Где смотреть»: сервисы с ссылками (`MovieWatchability`)."""
    sess = session
    if sess is None:
        sess = requests.Session()
        sess.headers.update(TRIVIAS_HEADERS)
    if limiter is not None:
        limiter.acquire()
    try:
        data = sess.post(WATCHABILITY_URL, json={
            "operationName": "MovieWatchability",
            "variables": {"id": int(kp_id),
                          "externalViewOptionsContext": None,
                          "isAuthorized": False},
            "query": WATCHABILITY_QUERY,
        }, timeout=timeout).json()
    except Exception:  # noqa: BLE001
        return {"services": [], "tickets_purchasable": None}
    movie = None
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        movie = data["data"].get("movie")
    movie = movie or {}
    services: list[dict] = []
    for o in (movie.get("externalViewOptions") or []):
        if not isinstance(o, dict):
            continue
        brand = o.get("contentBrand") or {}
        logos = (brand.get("gallery") or {}).get("logos") or {}
        logo = _image_url(logos.get("colored") or logos.get("square"))
        action = o.get("action") or {}
        props = action.get("purchaseOptionCustomProperties") or {}
        services.append({
            "service_id": brand.get("id"),
            "service": clean(brand.get("name")),
            "logo_url": logo,
            "url": o.get("externalUrl"),
            "billing_feature": props.get("billingFeatureName"),
            "kp_back_url": props.get("kpBackUrl"),
            "action_type": action.get("__typename"),
            "order_no": len(services) + 1,
        })
    tk = movie.get("ticketOption") or {}
    return {
        "services": services,
        "tickets_purchasable": (bool(tk.get("purchasable"))
                                if isinstance(tk, dict) else None),
    }



__all__ = [n for n in list(globals())
           if not n.startswith('__') and n != '__all__']
