#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-Parser-Kinopoisk-Dump — графический интерфейс (tkinter, без зависимостей).

Запуск:  python gui.py   (или  python kinopoisk_dump.py --gui)

Слева — навигация (Тайтлы / Вывод / Скорость / Лимиты / Статус),
снизу — управление и прогресс, на «Статусе» — живая таблица по стадиям.
"""
from __future__ import annotations

import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from rpkd.base import DB_PATH
from rpkd.cli import run
from rpkd.client import HtmlClient
from rpkd.modes import (fetch_catalog, fetch_external_ids, fetch_list,
                        random_ids_from_db, search_titles)
from rpkd.record import ALL_SECTIONS, ids_from_db, ids_from_file, parse_ids

# --- палитра и шрифты -------------------------------------------------------
BG = "#f4f6fb"
CARD = "#ffffff"
BORDER = "#e3e8f0"
SIDEBAR = "#0f172a"
SIDEBAR_FG = "#cbd5e1"
SIDEBAR_HOVER = "#1e293b"
SIDEBAR_ACTIVE = "#2563eb"
ACCENT = "#3b82f6"
ACCENT_HOVER = "#2563eb"
TEXT = "#111827"
MUTED = "#6b7280"
OK = "#16a34a"
ERR = "#dc2626"
WARN = "#d97706"
FONT = ("Segoe UI", 10)
FONT_B = ("Segoe UI Semibold", 10)
FONT_H = ("Segoe UI Semibold", 16)
FONT_H2 = ("Segoe UI Semibold", 11)


def _default_db() -> str:
    local = Path(DB_PATH)
    if local.exists():
        return str(local)
    return str(Path(__file__).parent.parent / "Telegram Bots" / "R_FilmsBot"
               / "kp_catalog.sqlite3")


class _QueueWriter:
    def __init__(self, q: queue.Queue):
        self.q = q

    def write(self, text: str) -> int:
        if text:
            self.q.put(("log", text))
        return len(text)

    def flush(self) -> None:
        pass


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("R-Parser-Kinopoisk-Dump")
        self.geometry("1120x780")
        self.minsize(980, 660)
        self.configure(bg=BG)

        self._q: queue.Queue = queue.Queue()
        self._active: dict[int, str] = {}
        self._done = self._errors = self._total = 0
        self._running = False
        self._stop = threading.Event()
        self._t0 = 0.0
        self._thread = None
        self._pages: dict[str, tk.Frame] = {}
        self._nav: dict[str, tk.Button] = {}

        self._style()
        self._build()
        self.after(100, self._drain)

    # ------------------------------------------------------------- theme
    def _style(self):
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure(".", background=BG, foreground=TEXT, font=FONT)
        st.configure("TFrame", background=BG)
        st.configure("Card.TFrame", background=CARD)
        st.configure("TLabel", background=BG, foreground=TEXT, font=FONT)
        st.configure("Card.TLabel", background=CARD, foreground=TEXT)
        st.configure("Muted.TLabel", background=CARD, foreground=MUTED)
        st.configure("H.TLabel", background=BG, foreground=TEXT, font=FONT_H)
        st.configure("H2.TLabel", background=CARD, foreground=TEXT, font=FONT_H2)
        st.configure("TEntry", fieldbackground="#ffffff", bordercolor=BORDER,
                     lightcolor=BORDER, darkcolor=BORDER, padding=4)
        st.configure("TCheckbutton", background=CARD, foreground=TEXT)
        st.map("TCheckbutton", background=[("active", CARD)])
        st.configure("TCombobox", padding=3)
        st.configure("Treeview", background=CARD, fieldbackground=CARD,
                     foreground=TEXT, rowheight=26, borderwidth=0)
        st.configure("Treeview.Heading", font=FONT_B, background="#eef2f8",
                     foreground=MUTED, relief="flat")
        st.map("Treeview", background=[("selected", "#dbeafe")],
               foreground=[("selected", TEXT)])
        st.configure("Bar.Horizontal.TProgressbar", troughcolor="#e5eaf3",
                     background=ACCENT, borderwidth=0, thickness=10)

    # ------------------------------------------------------------- layout
    def _build(self):
        self._build_sidebar()
        area = tk.Frame(self, bg=BG)
        area.pack(side="left", fill="both", expand=True)
        self._build_header(area)
        self._content = tk.Frame(area, bg=BG)
        self._content.pack(fill="both", expand=True, padx=18, pady=(0, 8))
        for name, builder in (("Тайтлы", self._page_titles),
                              ("Вывод", self._page_output),
                              ("Скорость", self._page_speed),
                              ("Лимиты", self._page_limits),
                              ("Статус", self._page_status)):
            fr = tk.Frame(self._content, bg=BG)
            fr.place(relwidth=1, relheight=1)
            builder(fr)
            self._pages[name] = fr
        self._build_actionbar(area)
        self._show("Тайтлы")

    def _build_sidebar(self):
        bar = tk.Frame(self, bg=SIDEBAR, width=210)
        bar.pack(side="left", fill="y")
        bar.pack_propagate(False)
        tk.Label(bar, text="  R-Parser", bg=SIDEBAR, fg="white",
                 font=("Segoe UI Semibold", 15)).pack(anchor="w", pady=(18, 0))
        tk.Label(bar, text="  Kinopoisk · Dump", bg=SIDEBAR, fg="#94a3b8",
                 font=("Segoe UI", 9)).pack(anchor="w", pady=(0, 16))
        for name in ("Тайтлы", "Вывод", "Скорость", "Лимиты", "Статус"):
            b = tk.Button(bar, text="   " + name, anchor="w", relief="flat",
                          bg=SIDEBAR, fg=SIDEBAR_FG, activebackground=SIDEBAR_HOVER,
                          activeforeground="white", font=FONT, bd=0,
                          highlightthickness=0, padx=14, pady=10,
                          command=lambda n=name: self._show(n))
            b.pack(fill="x")
            self._nav[name] = b
        tk.Label(bar, text="  v2 · PolyForm NC", bg=SIDEBAR, fg="#475569",
                 font=("Segoe UI", 8)).pack(side="bottom", anchor="w", pady=10)

    def _build_header(self, parent):
        head = tk.Frame(parent, bg=BG)
        head.pack(fill="x", padx=18, pady=(16, 6))
        tk.Label(head, text="Сбор данных Кинопоиска", bg=BG, fg=TEXT,
                 font=FONT_H).pack(side="left")
        m = tk.Menu(self, tearoff=0)
        m.add_command(label="Экспорт JSONL в формат…", command=self._dialog_export)
        m.add_command(label="Внешние ID (IMDb/TMDB)…", command=self._dialog_external)
        tk.Button(head, text="Меню ▾", relief="flat", bg=BG, fg=MUTED,
                  activebackground=BG, font=FONT, bd=0, cursor="hand2",
                  command=lambda: m.tk_popup(self.winfo_pointerx(),
                                            self.winfo_pointery())).pack(side="right")

    def _build_actionbar(self, parent):
        bar = tk.Frame(parent, bg=CARD, highlightbackground=BORDER,
                       highlightthickness=1)
        bar.pack(fill="x", side="bottom")
        inner = tk.Frame(bar, bg=CARD)
        inner.pack(fill="x", padx=14, pady=10)
        self.btn_start = tk.Button(inner, text="▶  Старт", relief="flat",
                                   bg=ACCENT, fg="white", activebackground=ACCENT_HOVER,
                                   activeforeground="white", font=FONT_B, bd=0,
                                   padx=18, pady=7, cursor="hand2",
                                   command=self._start)
        self.btn_start.pack(side="left")
        self.btn_stop = tk.Button(inner, text="■  Стоп", relief="flat", bg="#e5eaf3",
                                  fg=TEXT, activebackground="#d5ddeb", font=FONT,
                                  bd=0, padx=14, pady=7, cursor="hand2",
                                  state="disabled", command=self._stop_run)
        self.btn_stop.pack(side="left", padx=8)
        self.progress = ttk.Progressbar(inner, style="Bar.Horizontal.TProgressbar",
                                        mode="determinate")
        self.progress.pack(side="left", fill="x", expand=True, padx=14)
        self.lbl_stat = ttk.Label(inner, text="готов", style="Card.TLabel",
                                  font=FONT_B)
        self.lbl_stat.pack(side="right")

    def _show(self, name):
        for n, b in self._nav.items():
            b.configure(bg=SIDEBAR_ACTIVE if n == name else SIDEBAR,
                        fg="white" if n == name else SIDEBAR_FG,
                        font=FONT_B if n == name else FONT)
        self._pages[name].tkraise()

    # ------------------------------------------------------------- pages
    def _card(self, parent, title):
        card = tk.Frame(parent, bg=CARD, highlightbackground=BORDER,
                        highlightthickness=1)
        card.pack(fill="x", pady=8)
        tk.Label(card, text=title, bg=CARD, fg=TEXT, font=FONT_H2).pack(
            anchor="w", padx=16, pady=(12, 2))
        body = tk.Frame(card, bg=CARD)
        body.pack(fill="x", padx=16, pady=(0, 14))
        return body

    def _entry(self, parent, label, default, width=42):
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=5)
        tk.Label(row, text=label, bg=CARD, fg=MUTED, font=FONT,
                 width=32, anchor="w").pack(side="left")
        e = ttk.Entry(row, width=width)
        e.insert(0, default)
        e.pack(side="left")
        return e

    def _page_titles(self, page):
        body = self._card(page, "Что собирать")
        self._sec_vars = {}
        grid = tk.Frame(body, bg=CARD)
        grid.pack(anchor="w")
        for i, name in enumerate(ALL_SECTIONS):
            v = tk.BooleanVar(value=True)
            self._sec_vars[name] = v
            ttk.Checkbutton(grid, text=name, variable=v).grid(
                row=i // 6, column=i % 6, sticky="w", padx=(0, 16), pady=2)
        r = tk.Frame(body, bg=CARD)
        r.pack(anchor="w", pady=(8, 0))
        for t, val in (("Все", True), ("Ничего", False)):
            tk.Button(r, text=t, relief="flat", bg="#eef2f8", fg=TEXT, bd=0,
                      padx=12, pady=4, cursor="hand2",
                      command=lambda v=val: [x.set(v) for x in self._sec_vars.values()]
                      ).pack(side="left", padx=(0, 8))

        body2 = self._card(page, "Откуда взять тайтлы")
        top = tk.Frame(body2, bg=CARD)
        top.pack(fill="x")
        tk.Label(top, text="Источник", bg=CARD, fg=MUTED, font=FONT,
                 width=32, anchor="w").pack(side="left")
        self.src = tk.StringVar(value="db")
        cb = ttk.Combobox(top, textvariable=self.src, state="readonly", width=38,
                          values=["manual", "file", "db", "search", "list",
                                  "catalog", "random"])
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda _e: self._on_source())

        holder = tk.Frame(body2, bg=CARD)
        holder.pack(fill="x", pady=(6, 0))
        self.src_frames = {
            "manual": self._src_manual(holder),
            "file": self._src_file(holder),
            "db": self._src_db(holder),
            "search": self._src_search(holder),
            "list": self._src_list(holder),
            "catalog": self._src_catalog(holder),
            "random": self._src_random(holder),
        }
        for fr in self.src_frames.values():
            fr.pack(fill="x")
        self._on_source()

    def _src_manual(self, parent):
        fr = tk.Frame(parent, bg=CARD)
        tk.Label(fr, text="kp_id через запятую", bg=CARD, fg=MUTED, font=FONT,
                 width=24, anchor="w").pack(side="left")
        self.e_ids = ttk.Entry(fr, width=60)
        self.e_ids.pack(side="left")
        return fr

    def _src_file(self, parent):
        fr = tk.Frame(parent, bg=CARD)
        tk.Label(fr, text="Файл", bg=CARD, fg=MUTED, font=FONT,
                 width=24, anchor="w").pack(side="left")
        self.e_file = ttk.Entry(fr, width=52)
        self.e_file.pack(side="left")
        ttk.Button(fr, text="Обзор…", command=self._pick_file).pack(side="left", padx=6)
        return fr

    def _src_db(self, parent):
        fr = tk.Frame(parent, bg=CARD)
        row = tk.Frame(fr, bg=CARD); row.pack(fill="x")
        tk.Label(row, text="SQLite", bg=CARD, fg=MUTED, font=FONT,
                 width=24, anchor="w").pack(side="left")
        self.e_db = ttk.Entry(row, width=52)
        self.e_db.insert(0, _default_db()); self.e_db.pack(side="left")
        ttk.Button(row, text="…", width=3, command=self._pick_db).pack(side="left", padx=6)
        row2 = tk.Frame(fr, bg=CARD); row2.pack(fill="x", pady=4)
        tk.Label(row2, text="Сколько (0=все) / смещение", bg=CARD, fg=MUTED,
                 font=FONT, width=24, anchor="w").pack(side="left")
        self.e_dblimit = ttk.Entry(row2, width=10); self.e_dblimit.insert(0, "100")
        self.e_dblimit.pack(side="left")
        self.e_dboff = ttk.Entry(row2, width=10); self.e_dboff.insert(0, "0")
        self.e_dboff.pack(side="left", padx=8)
        return fr

    def _src_search(self, parent):
        fr = tk.Frame(parent, bg=CARD)
        tk.Label(fr, text="Строка поиска", bg=CARD, fg=MUTED, font=FONT,
                 width=24, anchor="w").pack(side="left")
        self.e_query = ttk.Entry(fr, width=50)
        self.e_query.pack(side="left")
        return fr

    def _src_list(self, parent):
        fr = tk.Frame(parent, bg=CARD)
        tk.Label(fr, text="Подборка", bg=CARD, fg=MUTED, font=FONT,
                 width=24, anchor="w").pack(side="left")
        self.e_list = ttk.Combobox(fr, width=28, values=["top250", "popular", "series/top250"])
        self.e_list.set("top250"); self.e_list.pack(side="left")
        return fr

    def _src_catalog(self, parent):
        fr = tk.Frame(parent, bg=CARD)
        for label, attr, default in (("Жанры (id/названия)", "e_genres", ""),
                                     ("Страна", "e_country", ""),
                                     ("Год от / до", None, None)):
            row = tk.Frame(fr, bg=CARD); row.pack(fill="x", pady=3)
            tk.Label(row, text=label, bg=CARD, fg=MUTED, font=FONT,
                     width=24, anchor="w").pack(side="left")
            if attr:
                e = ttk.Entry(row, width=40); e.insert(0, default)
                e.pack(side="left"); setattr(self, attr, e)
            else:
                self.e_yf = ttk.Entry(row, width=8); self.e_yf.pack(side="left")
                self.e_yt = ttk.Entry(row, width=8); self.e_yt.pack(side="left", padx=8)
        row = tk.Frame(fr, bg=CARD); row.pack(fill="x", pady=3)
        tk.Label(row, text="Сколько результатов", bg=CARD, fg=MUTED, font=FONT,
                 width=24, anchor="w").pack(side="left")
        self.e_catlimit = ttk.Entry(row, width=10); self.e_catlimit.insert(0, "100")
        self.e_catlimit.pack(side="left")
        return fr

    def _src_random(self, parent):
        fr = tk.Frame(parent, bg=CARD)
        tk.Label(fr, text="Сколько случайных", bg=CARD, fg=MUTED, font=FONT,
                 width=24, anchor="w").pack(side="left")
        self.e_rand = ttk.Entry(fr, width=10); self.e_rand.insert(0, "10")
        self.e_rand.pack(side="left")
        return fr

    def _page_output(self, page):
        body = self._card(page, "Файл и формат")
        self.e_out = self._entry(body, "Файл вывода", "dump/kinopoisk.jsonl", 56)
        self.e_shard = self._entry(body, "Строк в части (0 — не резать)", "0", 12)
        self.e_gzlevel = self._entry(body, "Уровень gzip 0-9", "6", 8)
        row = tk.Frame(body, bg=CARD); row.pack(fill="x", pady=(6, 0))
        self.v_gzip = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text="Сжимать gzip (*.jsonl.gz)",
                        variable=self.v_gzip).pack(side="left")
        self.v_resume = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text="--resume (докачивать)",
                        variable=self.v_resume).pack(side="left", padx=18)

    def _page_speed(self, page):
        body = self._card(page, "Скорость и сеть")
        row = tk.Frame(body, bg=CARD); row.pack(fill="x", pady=5)
        tk.Label(row, text="Адаптивный лимит (AIMD)", bg=CARD, fg=MUTED,
                 font=FONT, width=32, anchor="w").pack(side="left")
        self.v_adaptive = tk.BooleanVar(value=True)
        ttk.Checkbutton(row, variable=self.v_adaptive).pack(side="left")
        self.e_maxrps = self._entry(body, "Потолок запросов/с", "96", 12)
        self.e_minrps = self._entry(body, "Нижний предел rps", "2", 12)
        self.e_parallel = self._entry(body, "Одновременных тайтлов", "48", 12)
        self.e_burst = self._entry(body, "Начальный burst", "12", 12)
        self.e_retries = self._entry(body, "Повторов при ошибке", "3", 12)
        self.e_impersonate = self._entry(body, "Профиль имперсонации", "chrome", 20)
        row = tk.Frame(body, bg=CARD); row.pack(fill="x", pady=5)
        tk.Label(row, text="Транспорт", bg=CARD, fg=MUTED, font=FONT,
                 width=32, anchor="w").pack(side="left")
        self.e_transport = ttk.Combobox(row, width=14, state="readonly",
                                        values=["curl", "requests"])
        self.e_transport.set("curl"); self.e_transport.pack(side="left")

    def _page_limits(self, page):
        body = self._card(page, "Лимиты и объём")
        self.e_persons = self._entry(body, "Персон на тайтл (0 — все)", "0", 12)
        self.e_gallery = self._entry(body, "Страниц на тип изображений", "1", 12)
        self.e_reviews = self._entry(body, "Рецензий на тайтл", "20", 12)
        self.e_gqlrps = self._entry(body, "Лимит GraphQL/с (0 — нет)", "0", 12)
        self.e_cachettl = self._entry(body, "Срок кэша персон, дней", "30", 12)
        self.e_cachepath = self._entry(body, "Файл кэша персон", "person_cache.jsonl", 32)
        row = tk.Frame(body, bg=CARD); row.pack(fill="x", pady=6)
        self.v_cache = tk.BooleanVar(value=True)
        ttk.Checkbutton(row, text="Кэш профилей персон", variable=self.v_cache
                        ).pack(side="left")
        self.v_filo = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text="Полная фильмография персон",
                        variable=self.v_filo).pack(side="left", padx=18)
        self.e_filopages = self._entry(body, "Страниц на роль (0 — все)", "0", 12)

    def _page_status(self, page):
        card = tk.Frame(page, bg=CARD, highlightbackground=BORDER,
                        highlightthickness=1)
        card.pack(fill="both", expand=True, pady=8)
        top = tk.Frame(card, bg=CARD); top.pack(fill="x", padx=14, pady=(10, 4))
        tk.Label(top, text="Статус тайтлов", bg=CARD, fg=TEXT,
                 font=FONT_H2).pack(side="left")
        self.lbl_sub = tk.Label(top, text="ожидание", bg=CARD, fg=MUTED, font=FONT)
        self.lbl_sub.pack(side="right")
        cols = ("kp", "title", "stage")
        self.tree = ttk.Treeview(card, columns=cols, show="headings", height=14)
        for c, h, w in (("kp", "kp_id", 110), ("title", "Название", 480),
                        ("stage", "Стадия", 260)):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, anchor="w")
        self.tree.tag_configure("done", foreground=OK)
        self.tree.tag_configure("err", foreground=ERR)
        self.tree.pack(fill="both", expand=True, padx=14)
        self.log = tk.Text(card, height=5, relief="flat", bg="#fbfcfe",
                           fg=MUTED, font=("Consolas", 9), wrap="word",
                           state="disabled")
        self.log.pack(fill="x", padx=14, pady=(6, 12))

    # ------------------------------------------------------------- helpers
    def _on_source(self):
        key = self.src.get()
        for name, fr in self.src_frames.items():
            if name == key:
                fr.pack(fill="x")
            else:
                fr.pack_forget()

    def _pick_file(self):
        p = filedialog.askopenfilename()
        if p:
            self.e_file.delete(0, "end"); self.e_file.insert(0, p)

    def _pick_db(self):
        p = filedialog.askopenfilename()
        if p:
            self.e_db.delete(0, "end"); self.e_db.insert(0, p)

    def _log(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    @staticmethod
    def _num(entry, default, cast=float):
        try:
            return cast(entry.get().strip())
        except Exception:
            return default

    def _resolve_ids(self, p: dict, client) -> list[int]:
        mode = p["mode"]
        if mode == "manual":
            return parse_ids(p["ids"])
        if mode == "file":
            return ids_from_file(p["file"])
        if mode == "db":
            return ids_from_db(p["db"], p["limit"], p["offset"])
        if mode == "search":
            return [r["kp_id"] for r in search_titles(p["query"], client=client)]
        if mode == "list":
            return [r["kp_id"] for r in fetch_list(p["list"], client=client)]
        if mode == "catalog":
            genres = [g.strip() for g in p["genres"].split(",") if g.strip()]
            yf, yt = p["year_from"].strip(), p["year_to"].strip()
            found = fetch_catalog(
                genres=genres or None, country=p["country"].strip() or None,
                year_from=int(yf) if yf.isdigit() else None,
                year_to=int(yt) if yt.isdigit() else None,
                limit=p["cat_limit"], client=client)
            return [r["kp_id"] for r in found]
        if mode == "random":
            n = p["random"]
            db = p["db"] if Path(p["db"]).exists() else _default_db()
            if Path(db).exists():
                return random_ids_from_db(db, n)
            pool = fetch_list("top250", client=client)
            import random as _r
            return [r["kp_id"] for r in _r.sample(pool, min(n, len(pool)))]
        return []

    # ------------------------------------------------------------- run
    def _start(self):
        if self._running:
            return
        sections = {n for n, v in self._sec_vars.items() if v.get()}
        if not sections and not messagebox.askyesno(
                "Разделы", "Разделы не выбраны — собрать только карточки?"):
            return
        out = Path(self.e_out.get().strip() or "dump/kinopoisk.jsonl")
        speed = dict(
            max_rps=self._num(self.e_maxrps, 96.0),
            min_rps=self._num(self.e_minrps, 2.0),
            adaptive=bool(self.v_adaptive.get()),
            parallel=int(self._num(self.e_parallel, 48, int)),
            burst=int(self._num(self.e_burst, 12, int)),
            retries=int(self._num(self.e_retries, 3, int)),
            transport=self.e_transport.get(),
            impersonate=self.e_impersonate.get().strip() or "chrome")
        limits = dict(
            persons_limit=int(self._num(self.e_persons, 0, int)),
            gallery_pages=int(self._num(self.e_gallery, 1, int)),
            reviews_limit=int(self._num(self.e_reviews, 20, int)),
            gql_rps=self._num(self.e_gqlrps, 0.0),
            filmography_full=bool(self.v_filo.get()),
            filmography_pages=int(self._num(self.e_filopages, 0, int)),
            person_cache_path=self.e_cachepath.get().strip() or "person_cache.jsonl",
            person_cache_ttl=self._num(self.e_cachettl, 30.0),
            person_cache_enabled=bool(self.v_cache.get()))
        out_opts = dict(
            shard_lines=int(self._num(self.e_shard, 0, int)),
            compress=bool(self.v_gzip.get()),
            compresslevel=int(self._num(self.e_gzlevel, 6, int)),
            resume=bool(self.v_resume.get()))
        src_params = {
            "mode": self.src.get(), "ids": self.e_ids.get(),
            "file": self.e_file.get(), "db": self.e_db.get() or _default_db(),
            "limit": int(self._num(self.e_dblimit, 100, int)),
            "offset": int(self._num(self.e_dboff, 0, int)),
            "query": self.e_query.get(), "list": self.e_list.get(),
            "genres": self.e_genres.get(), "country": self.e_country.get(),
            "year_from": self.e_yf.get(), "year_to": self.e_yt.get(),
            "cat_limit": int(self._num(self.e_catlimit, 100, int)),
            "random": int(self._num(self.e_rand, 10, int))}
        self._running = True
        self._stop.clear()
        self._active.clear()
        self._done = self._errors = self._total = 0
        self._t0 = time.monotonic()
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.btn_start.configure(state="disabled", bg="#93b4ec")
        self.btn_stop.configure(state="normal", bg="#e5eaf3")
        self.lbl_stat.configure(text="получаю ID…")
        self.lbl_sub.configure(text="работа…")
        self._show("Статус")
        self._thread = threading.Thread(
            target=self._run_bg,
            args=(sections, out, speed, limits, out_opts, src_params),
            daemon=True)
        self._thread.start()

    def _run_bg(self, sections, out, speed, limits, out_opts, src_params):
        old = sys.stdout
        sys.stdout = _QueueWriter(self._q)
        try:
            client = HtmlClient(max_rps=max(1.0, speed["max_rps"]),
                                burst=speed["burst"],
                                transport=("curl" if speed["transport"] == "curl"
                                           else "requests"))
            ids = self._resolve_ids(src_params, client)
            if self._stop.is_set():
                self._q.put(("log", "остановлено до старта\n"))
                return
            if not ids:
                self._q.put(("log", "ID не найдены\n"))
                return
            self._q.put(("total", len(ids)))
            run(ids, sections, out,
                max_rps=speed["max_rps"], burst=speed["burst"],
                parallel=speed["parallel"], retries=speed["retries"],
                resume=out_opts["resume"], shard_lines=out_opts["shard_lines"],
                verbose=False, facts_source="graphql",
                reviews_limit=limits["reviews_limit"],
                gallery_pages=limits["gallery_pages"],
                persons_limit=limits["persons_limit"],
                filmography_full=limits["filmography_full"],
                filmography_pages=limits["filmography_pages"],
                adaptive=speed["adaptive"], min_rps=speed["min_rps"],
                person_cache_path=limits["person_cache_path"],
                person_cache_ttl=limits["person_cache_ttl"],
                person_cache_enabled=limits["person_cache_enabled"],
                gql_rps=limits["gql_rps"], transport=speed["transport"],
                impersonate=speed["impersonate"],
                compress=out_opts["compress"],
                compresslevel=out_opts["compresslevel"],
                status=False,
                on_status=lambda kp, st, ti: self._q.put(("status", (kp, st, ti))))
        except Exception:  # noqa: BLE001
            import traceback
            self._q.put(("log", "Ошибка: " + traceback.format_exc() + "\n"))
        finally:
            sys.stdout = old
            self._q.put(("finish", None))

    def _stop_run(self):
        self._stop.set()
        self.lbl_stat.configure(text="останавливаю…")

    def _drain(self):
        try:
            while True:
                kind, payload = self._q.get_nowait()
                if kind == "status":
                    self._on_status(*payload)
                elif kind == "total":
                    self._total = payload
                    self.progress.configure(maximum=max(1, payload), value=0)
                elif kind == "log":
                    self._log(payload)
                elif kind == "finish":
                    self._finish()
        except queue.Empty:
            pass
        if self._running:
            self._tick()
        self.after(100, self._drain)

    def _on_status(self, kp, stage, title):
        if stage == "готово":
            if kp in self._active:
                self.tree.item(self._active.pop(kp), tags=("done",))
            self._done += 1
        elif stage == "ошибка":
            if kp in self._active:
                self.tree.delete(self._active.pop(kp))
            else:
                self.tree.insert("", "end", values=(kp, "-", "ошибка"), tags=("err",))
            self._errors += 1
        else:
            if kp not in self._active:
                self._active[kp] = self.tree.insert(
                    "", "end", values=(kp, title or "-", stage))
            else:
                vals = self.tree.item(self._active[kp], "values")
                self.tree.item(self._active[kp],
                               values=(kp, title or vals[1], stage))
        self._update_bar()

    def _tick(self):
        self._update_bar()

    def _update_bar(self):
        if not self._total:
            return
        pct = 100.0 * self._done / self._total
        self.progress.configure(value=self._done)
        el = time.monotonic() - self._t0
        rate = self._done / el if el > 0 else 0.0
        txt = (f"{self._done}/{self._total}  {pct:.1f}%  "
               f"{rate:.1f} т/с")
        if self._errors:
            txt += f"  ошибок {self._errors}"
        self.lbl_stat.configure(text=txt)

    def _finish(self):
        self._running = False
        self.btn_start.configure(state="normal", bg=ACCENT)
        self.btn_stop.configure(state="disabled", bg="#e5eaf3")
        self.lbl_sub.configure(text="готово")
        self._update_bar()

    # ------------------------------------------------------------- dialogs
    def _dialog_external(self):
        win = tk.Toplevel(self)
        win.title("Внешние ID (IMDb/TMDB)")
        win.configure(bg=CARD)
        win.geometry("620x220")
        body = tk.Frame(win, bg=CARD); body.pack(fill="both", expand=True, padx=16, pady=14)
        e = self._entry(body, "kp_id или путь к JSONL", "", 40)
        eo = self._entry(body, "Файл вывода", "external_ids.jsonl", 32)

        def go():
            raw = e.get().strip()
            ids = ids_from_file(raw) if Path(raw).exists() else parse_ids(raw)
            if not ids:
                messagebox.showwarning("Внешние ID", "Нет ID")
                return

            def bg():
                old = sys.stdout
                sys.stdout = _QueueWriter(self._q)
                try:
                    mapping = fetch_external_ids(ids, verbose=True)
                    out = Path(eo.get().strip() or "external_ids.jsonl")
                    with out.open("w", encoding="utf-8", newline="\n") as f:
                        for kp in ids:
                            row = mapping.get(int(kp)) or {"kp_id": int(kp)}
                            f.write(__import__("json").dumps(row, ensure_ascii=False) + "\n")
                    self._q.put(("log", f"Внешние ID: {len(ids)} → {out}\n"))
                except Exception as ex:  # noqa: BLE001
                    self._q.put(("log", f"Ошибка: {ex}\n"))
                finally:
                    sys.stdout = old
            threading.Thread(target=bg, daemon=True).start()
            win.destroy()

        tk.Button(body, text="Получить", relief="flat", bg=ACCENT, fg="white",
                  font=FONT_B, padx=16, pady=6, bd=0, cursor="hand2",
                  command=go).pack(anchor="e", pady=8)

    def _dialog_export(self):
        try:
            from export import FORMATS, run_export
        except Exception as ex:  # noqa: BLE001
            messagebox.showerror("Экспорт", f"export.py недоступен: {ex}")
            return
        win = tk.Toplevel(self)
        win.title("Экспорт JSONL")
        win.configure(bg=CARD)
        win.geometry("640x240")
        body = tk.Frame(win, bg=CARD); body.pack(fill="both", expand=True, padx=16, pady=14)
        row = tk.Frame(body, bg=CARD); row.pack(fill="x", pady=5)
        tk.Label(row, text="Формат", bg=CARD, fg=MUTED, font=FONT,
                 width=28, anchor="w").pack(side="left")
        efmt = ttk.Combobox(row, state="readonly", width=28, values=list(FORMATS))
        efmt.set("sqlite"); efmt.pack(side="left")
        ein = self._entry(body, "Вход (файл/папка/маска)", "dump/*.jsonl*", 40)
        eout = self._entry(body, "Вывод", "dump/export", 40)
        elim = self._entry(body, "Лимит (0 — все)", "0", 10)

        def go():
            fmt = efmt.get()
            out = eout.get().strip() or "dump/export"
            if fmt not in ("csv", "parquet") and not out.endswith(
                    (".sqlite3", ".sql", ".json", ".ndjson", ".xlsx")):
                out += f".{fmt}"
            lim = int(elim.get() or "0")

            def bg():
                old = sys.stdout
                sys.stdout = _QueueWriter(self._q)
                try:
                    run_export([ein.get()], fmt, Path(out), limit=lim)
                except Exception as ex:  # noqa: BLE001
                    self._q.put(("log", f"Ошибка экспорта: {ex}\n"))
                finally:
                    sys.stdout = old
            threading.Thread(target=bg, daemon=True).start()
            win.destroy()

        tk.Button(body, text="Экспорт", relief="flat", bg=ACCENT, fg="white",
                  font=FONT_B, padx=16, pady=6, bd=0, cursor="hand2",
                  command=go).pack(anchor="e", pady=8)


def main() -> int:
    try:
        app = App()
        app.mainloop()
        return 0
    except Exception as e:  # noqa: BLE001
        print("GUI не запустился:", e)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
