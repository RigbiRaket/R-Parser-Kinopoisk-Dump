#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-Parser-Kinopoisk-Dump — графический интерфейс (customtkinter).

Запуск:  python gui.py   (или  python kinopoisk_dump.py --gui)

Светлый одноэкранный интерфейс. Настройки — компактными списками и полями,
у каждого варианта есть подсказка. Внизу — управление и сворачиваемая панель
статуса (активные тайтлы, прогресс, лог).

Требует пакет customtkinter (только для GUI, см. README).
"""
from __future__ import annotations

import json
import queue
import random as _random
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:
    import customtkinter as ctk
except Exception as exc:  # noqa: BLE001
    raise SystemExit(
        "Нужен пакет customtkinter. Установите: pip install customtkinter\n"
        f"({exc})"
    )

from rpkd.base import (DEFAULT_SPEED_PRESET, SECTION_HINTS, SECTION_TITLES,
                       SPEED_PRESETS)
from rpkd.cli import run
from rpkd.client import HtmlClient
from rpkd.modes import (fetch_catalog, fetch_external_ids, fetch_list,
                        random_ids_from_db, search_titles)
from rpkd.record import ALL_SECTIONS, ids_from_db, ids_from_file, parse_ids


# --------------------------------------------------------------------- вид
ctk.set_appearance_mode("light")
ctk.set_default_color_theme("blue")

ACCENT = "#2563eb"
ACCENT_HOVER = "#1d4ed8"
ACCENT_SOFT = "#e8f0fe"
BG = "#eef1f6"
FIELD_BG = "#f3f6fb"
CARD = "#ffffff"
BORDER = "#dde3ec"
TEXT = "#0f172a"
MUTED = "#64748b"
OK = "#16a34a"
DANGER = "#dc2626"
FONT = ("Segoe UI", 13)
FONT_SM = ("Segoe UI", 12)
FONT_B = ("Segoe UI Semibold", 13)
FONT_H = ("Segoe UI Semibold", 19)
FONT_H2 = ("Segoe UI Semibold", 15)

ENTRY_W = 150          # единая ширина коротких полей
LABEL_W = 320          # единая ширина подписи слева
MENU_W = 300           # ширина выпадающих списков
LOG_MAX_LINES = 400
ERROR_ROWS_MAX = 120

# Источник списка тайтлов: ключ, заголовок, подсказка.
SOURCE_OPTIONS = [
    ("whole", "Весь каталог Кинопоиска",
     "Обойти все тайтлы из базы каталога (≈1,09 млн). Можно прерывать: "
     "повторный запуск продолжит с места."),
    ("db_part", "Часть каталога (из базы)",
     "Взять из базы первые N тайтлов или начиная со смещения."),
    ("custom", "Свой список (ID вручную или файл)",
     "Перечислить kp_id через запятую или указать файл со списком."),
    ("search", "Поиск по сайту",
     "Найти тайтлы по названию и собрать их."),
    ("collection", "Подборка Кинопоиска",
     "Готовые подборки: Top-250, популярное, сериалы."),
    ("catalog_filter", "Каталог с фильтрами",
     "Отбор по жанру, стране и годам."),
    ("random", "Случайные тайтлы",
     "Несколько случайных тайтлов из базы или Top-250."),
]
COLLECTION_OPTIONS = [
    ("top250", "Top-250 фильмов", "250 лучших фильмов."),
    ("popular", "Популярное", "Сейчас популярные тайтлы."),
    ("series/top250", "Top-250 сериалов", "250 лучших сериалов."),
]
TRANSPORT_OPTIONS = [
    ("curl", "curl", "HTTP/2 и маскировка под браузер: быстрее и незаметнее."),
    ("requests", "requests", "Обычный HTTP/1.1: проще, но медленнее."),
]
IMPERSONATE_OPTIONS = [
    ("chrome", "Chrome", "Свежий профиль Chrome (по умолчанию)."),
    ("chrome110", "Chrome 110", "Если сайт не принимает новый профиль."),
    ("edge101", "Edge 101", "Профиль браузера Edge."),
    ("firefox", "Firefox", "Профиль Firefox."),
    ("safari", "Safari", "Профиль Safari."),
    ("custom", "Другой профиль…", "Указать имя профиля вручную."),
]
FORMAT_HINTS = {
    "sqlite": "Одна база SQLite с таблицами.",
    "sql": "SQL-дамп (CREATE + INSERT).",
    "csv": "CSV по папкам.",
    "xlsx": "Excel-книга.",
    "json": "Один JSON-массив.",
    "ndjson": "JSON-строки (по одной на запись).",
    "parquet": "Parquet (колоночный формат).",
}


def _titles(options) -> list[str]:
    return [title for _, title, _ in options]


def _value_of(options, title: str) -> str:
    for value, option_title, _ in options:
        if option_title == title:
            return value
    return options[0][0]


def _hint_of(options, title: str) -> str:
    for _, option_title, hint in options:
        if option_title == title:
            return hint
    return ""


class Tooltip:
    """Короткая всплывающая подсказка (только для не-списковых элементов)."""

    def __init__(self, widget, text: str, delay: int = 300):
        self.widget = widget
        self.text = text
        self.delay = delay
        self._tip: tk.Toplevel | None = None
        self._after: str | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        self._after = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self._after:
            try:
                self.widget.after_cancel(self._after)
            except Exception:  # noqa: BLE001
                pass
            self._after = None

    def _show(self):
        if self._tip is not None or not self.text:
            return
        try:
            x = self.widget.winfo_rootx() + 12
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        except Exception:  # noqa: BLE001
            return
        tip = tk.Toplevel(self.widget)
        tip.overrideredirect(True)
        tip.attributes("-topmost", True)
        frame = ctk.CTkFrame(tip, corner_radius=8, fg_color="#0f172a")
        frame.pack()
        ctk.CTkLabel(frame, text=self.text, justify="left", wraplength=340,
                     text_color="#f1f5f9",
                     font=ctk.CTkFont(size=12)).pack(padx=12, pady=9)
        tip.update_idletasks()
        sw, sh = tip.winfo_screenwidth(), tip.winfo_screenheight()
        w, h = tip.winfo_width(), tip.winfo_height()
        if x + w > sw:
            x = sw - w - 8
        if y + h > sh:
            y = self.widget.winfo_rooty() - h - 6
        tip.geometry(f"+{x}+{y}")
        self._tip = tip

    def _hide(self, _event=None):
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:  # noqa: BLE001
                pass
            self._tip = None


class _StreamToQueue:
    """Перенаправляет stdout парсера в очередь сообщений GUI."""

    def __init__(self, msg_queue: queue.Queue):
        self.msg_queue = msg_queue

    def write(self, text: str) -> int:
        if text:
            self.msg_queue.put(("log", text))
        return len(text)

    def flush(self) -> None:
        pass


class ParserApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("R-Parser-Kinopoisk-Dump")
        self.geometry("1120x820")
        self.minsize(980, 680)
        self.configure(fg_color=BG)

        self.message_queue: queue.Queue = queue.Queue()
        self.active_rows: dict[int, str] = {}
        self.error_rows: list[str] = []
        self.finished_count = 0
        self.error_count = 0
        self.total_count = 0
        self.is_running = False
        self.stop_event = threading.Event()
        self.started_at = 0.0
        self.worker_thread: threading.Thread | None = None
        self.status_visible = True
        self._log_lines = 0
        self._tooltips: list[Tooltip] = []

        self._configure_tree_style()
        self._build_toolbar()
        self._build_body()
        self._build_actionbar()
        self._build_status_drawer()
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._set_source("whole")
        self._on_gzip_change()
        self._on_impersonate_change()
        self._drain_job = None
        self._last_counter = 0.0
        self.after(60, self._drain_queue)

    def destroy(self):
        try:
            if self._drain_job is not None:
                self.after_cancel(self._drain_job)
        except Exception:  # noqa: BLE001
            pass
        super().destroy()

    # ------------------------------------------------------------ оформление
    def _configure_tree_style(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:  # noqa: BLE001
            pass
        style.configure("Rpkd.Treeview", background=CARD, fieldbackground=CARD,
                        foreground=TEXT, rowheight=24, borderwidth=0,
                        font=("Segoe UI", 11))
        style.configure("Rpkd.Treeview.Heading", background="#eef2f8",
                        foreground=MUTED, relief="flat",
                        font=("Segoe UI Semibold", 11))
        style.map("Rpkd.Treeview", background=[("selected", ACCENT_SOFT)],
                  foreground=[("selected", TEXT)])

    # ---- строительные блоки ----
    def _tip(self, widget, text: str):
        if text:
            self._tooltips.append(Tooltip(widget, text))

    def _card(self, parent, title: str, subtitle: str = ""):
        card = ctk.CTkFrame(parent, corner_radius=12, fg_color=CARD,
                            border_width=1, border_color=BORDER)
        card.pack(fill="x", pady=(0, 12), padx=2)
        ctk.CTkLabel(card, text=title, anchor="w", font=FONT_H2,
                     text_color=TEXT).pack(fill="x", padx=18, pady=(14, 2))
        if subtitle:
            ctk.CTkLabel(card, text=subtitle, anchor="w", justify="left",
                         wraplength=840, font=FONT_SM,
                         text_color=MUTED).pack(fill="x", padx=18)
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=18, pady=(10, 16))
        return body

    def _collapsible_card(self, parent, title: str, subtitle: str, builder):
        card = ctk.CTkFrame(parent, corner_radius=12, fg_color=CARD,
                            border_width=1, border_color=BORDER)
        card.pack(fill="x", pady=(0, 12), padx=2)
        body = ctk.CTkFrame(card, fg_color="transparent")
        state = {"open": False, "built": False}

        def toggle():
            if not state["built"]:
                builder(body)
                state["built"] = True
            if state["open"]:
                body.pack_forget()
            else:
                body.pack(fill="x", padx=18, pady=(0, 16))
            state["open"] = not state["open"]
            header.configure(text=("▾  " if state["open"] else "▸  ") + title)

        header = ctk.CTkButton(card, text="▸  " + title, anchor="w",
                               fg_color="transparent", hover_color="#f1f5fb",
                               text_color=TEXT, font=FONT_H2, command=toggle)
        header.pack(fill="x", padx=10, pady=(8, 4))
        ctk.CTkLabel(card, text=subtitle, anchor="w", justify="left",
                     wraplength=840, font=FONT_SM, text_color=MUTED).pack(
            fill="x", padx=18, pady=(0, 4))
        return card

    def _field(self, parent, label: str, hint: str, default: str = "",
               width: int = ENTRY_W, label_width: int = LABEL_W,
               hint_wrap: int = 470):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkLabel(row, text=label, width=label_width, anchor="w",
                     font=FONT, text_color=TEXT).pack(side="left")
        entry = ctk.CTkEntry(row, width=width, height=32, border_color=BORDER)
        entry.insert(0, default)
        entry.pack(side="left")
        ctk.CTkLabel(row, text=hint, anchor="w", justify="left",
                     wraplength=hint_wrap, font=FONT_SM,
                     text_color=MUTED).pack(side="left", padx=12)
        return entry

    def _dropdown(self, parent, label: str, options, variable, on_change=None,
                  width: int = MENU_W, label_width: int = LABEL_W,
                  hint_wrap: int = 520):
        """Компактный список; подсказка обновляется при выборе варианта."""
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkLabel(row, text=label, width=label_width, anchor="w",
                     font=FONT, text_color=TEXT).pack(side="left")
        menu = ctk.CTkOptionMenu(
            row, variable=variable, values=_titles(options), width=width,
            height=32, fg_color=FIELD_BG, button_color="#dbe3ef",
            button_hover_color="#cfd9ea", text_color=TEXT,
            dropdown_fg_color=CARD, dropdown_text_color=TEXT,
            dropdown_hover_color=ACCENT_SOFT, font=FONT)
        menu.pack(side="left")
        hint_label = ctk.CTkLabel(row, text="", anchor="w", justify="left",
                                  wraplength=hint_wrap, font=FONT_SM,
                                  text_color=MUTED)
        hint_label.pack(side="left", padx=12)

        def refresh_hint(*_):
            hint_label.configure(text=_hint_of(options, variable.get()))

        def update(*_):
            refresh_hint()
            if on_change is not None:
                on_change()

        menu.configure(command=lambda _v: update())
        refresh_hint()
        return menu

    def _switch(self, parent, label: str, variable, hint: str):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkSwitch(row, text=label, variable=variable, onvalue=True,
                      offvalue=False, progress_color=ACCENT, font=FONT).pack(
            side="left")
        ctk.CTkLabel(row, text=hint, anchor="w", justify="left", wraplength=560,
                     font=FONT_SM, text_color=MUTED).pack(side="left", padx=14)
        return row

    # ------------------------------------------------------------ верхняя панель
    def _build_toolbar(self):
        bar = ctk.CTkFrame(self, height=58, corner_radius=0, fg_color=CARD)
        bar.grid(row=0, column=0, sticky="ew")
        bar.grid_propagate(False)
        ctk.CTkLabel(bar, text="R-Parser · Kinopoisk Dump", anchor="w",
                     font=FONT_H, text_color=TEXT).pack(side="left", padx=18)
        self.status_pill = ctk.CTkLabel(bar, text="готов", corner_radius=12,
                                        height=28, fg_color=BG, text_color=MUTED,
                                        font=FONT_SM)
        self.status_pill.pack(side="right", padx=16)
        for text, cmd in (("Статус", self._toggle_status),
                          ("Внешние ID", self._dialog_external_ids),
                          ("Экспорт", self._dialog_export)):
            ctk.CTkButton(bar, text=text, width=110, height=34, corner_radius=9,
                          fg_color=BG, hover_color="#e2e8f0", text_color=TEXT,
                          font=FONT_SM, command=cmd).pack(side="right", padx=5)

    # ------------------------------------------------------------ экран настроек
    def _build_body(self):
        self.page = ctk.CTkScrollableFrame(self, corner_radius=0, fg_color=BG,
                                           scrollbar_button_color="#c3ccdb",
                                           scrollbar_button_hover_color="#9fb0c9")
        self.page.grid(row=1, column=0, sticky="nsew", padx=12, pady=(10, 6))
        self._card_collect(self.page)
        self._card_sections(self.page)
        self._card_speed(self.page)
        self._card_output(self.page)
        self._collapsible_card(
            self.page, "Дополнительно: лимиты и производительность",
            "Тонкая настройка объёма. По умолчанию всё максимально полно; "
            "менять стоит только при нехватке ресурсов.", self._card_advanced)

    # ---- 1. что собирать ----
    def _card_collect(self, parent):
        body = self._card(
            parent, "Какие тайтлы собирать",
            "Здесь задаётся только список kp_id (какие тайтлы обойти). "
            "Все данные о каждом тайтле берутся с сайта Кинопоиска.")
        self.source_var = tk.StringVar(value="Весь каталог Кинопоиска")
        self._dropdown(body, "Список тайтлов", SOURCE_OPTIONS, self.source_var,
                       on_change=self._on_source_change)
        self.source_holder = ctk.CTkFrame(body, fg_color="transparent")
        self.source_holder.pack(fill="x", pady=(6, 0))
        self._source_builders = {
            "whole": self._source_whole,
            "db_part": self._source_db_part,
            "custom": self._source_custom,
            "search": self._source_search,
            "collection": self._source_collection,
            "catalog_filter": self._source_catalog,
            "random": self._source_random,
        }
        self._source_frame: ctk.CTkFrame | None = None

    def _on_source_change(self):
        if not hasattr(self, "source_holder"):
            return
        if self._source_frame is not None:
            self._source_frame.destroy()
            self._source_frame = None
        key = _value_of(SOURCE_OPTIONS, self.source_var.get())
        builder = self._source_builders.get(key)
        if builder is not None:
            self._source_frame = builder(self.source_holder)
            self._source_frame.pack(fill="x")

    def _source_whole(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        self.whole_db_entry = self._field(
            frame, "База каталога", "SQLite-файл со списком всех kp_id.",
            "", width=380, label_width=200)
        ctk.CTkButton(frame, text="Обзор…", width=90, height=30, corner_radius=8,
                      fg_color=BG, hover_color="#e2e8f0", text_color=TEXT,
                      command=lambda: self._pick_file_into(self.whole_db_entry)
                      ).pack(anchor="w", padx=(200, 0), pady=(0, 4))
        return frame

    def _source_db_part(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        self.part_db_entry = self._field(
            frame, "База каталога", "SQLite-файл со списком kp_id.",
            "", width=380, label_width=200)
        ctk.CTkButton(frame, text="Обзор…", width=90, height=30, corner_radius=8,
                      fg_color=BG, hover_color="#e2e8f0", text_color=TEXT,
                      command=lambda: self._pick_file_into(self.part_db_entry)
                      ).pack(anchor="w", padx=(200, 0), pady=(0, 4))
        self.part_limit_entry = self._field(
            frame, "Сколько взять", "Число тайтлов из базы.",
            "500", width=ENTRY_W, label_width=200)
        self.part_offset_entry = self._field(
            frame, "Смещение", "Пропустить первые N тайтлов.",
            "0", width=ENTRY_W, label_width=200)
        return frame

    def _source_custom(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        self.manual_ids_entry = self._field(
            frame, "kp_id через запятую", "Например: 301, 435, 1448.",
            "", width=430, label_width=200)
        self.ids_file_entry = self._field(
            frame, "…или файл со списком", "Текстовый список ID или JSONL.",
            "", width=430, label_width=200)
        ctk.CTkButton(frame, text="Обзор…", width=90, height=30, corner_radius=8,
                      fg_color=BG, hover_color="#e2e8f0", text_color=TEXT,
                      command=lambda: self._pick_file_into(self.ids_file_entry)
                      ).pack(anchor="w", padx=(200, 0), pady=(0, 4))
        return frame

    def _source_search(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        self.search_query_entry = self._field(
            frame, "Поисковый запрос", "Например: матрица.",
            "", width=430, label_width=200)
        return frame

    def _source_collection(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        self.collection_var = tk.StringVar(value=COLLECTION_OPTIONS[0][1])
        self._dropdown(frame, "Подборка", COLLECTION_OPTIONS, self.collection_var,
                       width=240, label_width=200)
        return frame

    def _source_catalog(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        self.catalog_genres_entry = self._field(
            frame, "Жанры", "id или названия через запятую.",
            "", width=300, label_width=200)
        self.catalog_country_entry = self._field(
            frame, "Страна", "Название или id страны.", "",
            width=220, label_width=200)
        self.catalog_year_from_entry = self._field(
            frame, "Год от", "Пусто — без ограничения.", "",
            width=90, label_width=200)
        self.catalog_year_to_entry = self._field(
            frame, "Год до", "Пусто — без ограничения.", "",
            width=90, label_width=200)
        self.catalog_limit_entry = self._field(
            frame, "Сколько результатов", "Ограничение выдачи каталога.",
            "100", width=ENTRY_W, label_width=200)
        return frame

    def _source_random(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        self.random_count_entry = self._field(
            frame, "Сколько случайных", "Из базы, а если её нет — из Top-250.",
            "10", width=ENTRY_W, label_width=200)
        return frame

    # ---- 2. разделы (сеткой) ----
    def _card_sections(self, parent):
        body = self._card(parent, "Разделы данных",
                          "Что именно собирать по каждому тайтлу "
                          "(наведите курсор на пункт — увидите пояснение).")
        grid = ctk.CTkFrame(body, fg_color="transparent")
        grid.pack(anchor="w")
        self.section_vars: dict[str, tk.BooleanVar] = {}
        columns = 4
        for index, key in enumerate(ALL_SECTIONS):
            var = tk.BooleanVar(value=True)
            self.section_vars[key] = var
            box = ctk.CTkCheckBox(grid, text=SECTION_TITLES.get(key, key),
                                  variable=var, onvalue=True, offvalue=False,
                                  fg_color=ACCENT, font=FONT)
            box.grid(row=index // columns, column=index % columns, sticky="w",
                     padx=(0, 34), pady=4)
            self._tip(box, SECTION_HINTS.get(key, ""))
        buttons = ctk.CTkFrame(body, fg_color="transparent")
        buttons.pack(anchor="w", pady=(8, 0))
        for text, value in (("Выбрать все", True), ("Снять все", False)):
            ctk.CTkButton(buttons, text=text, width=110, height=30,
                          corner_radius=8, fg_color=BG, hover_color="#e2e8f0",
                          text_color=TEXT, font=FONT_SM,
                          command=lambda v=value: [x.set(v)
                                                   for x in self.section_vars.values()]
                          ).pack(side="left", padx=(0, 8))

    # ---- 3. скорость (компактно) ----
    def _card_speed(self, parent):
        body = self._card(parent, "Скорость",
                          "Выберите шаблон — он подставит значения ниже. "
                          "Дальше можно поправить вручную.")
        self.speed_var = tk.StringVar(value=DEFAULT_SPEED_PRESET)
        self._dropdown(
            body, "Шаблон",
            [(name, name, preset["hint"].replace("\n", " "))
             for name, preset in SPEED_PRESETS.items()],
            self.speed_var,
            on_change=lambda: self._apply_speed_preset(self.speed_var.get()))
        self.max_rps_entry = self._field(
            body, "Потолок запросов/с", "Верхний предел скорости.", "8")
        self.min_rps_entry = self._field(
            body, "Нижний предел запросов/с", "Ниже не опускается.", "2")
        self.parallel_entry = self._field(
            body, "Одновременных тайтлов", "Больше — быстрее, выше нагрузка.", "8")
        self.burst_entry = self._field(
            body, "Стартовый разгон", "Запросов на старте.", "4")
        self.retries_entry = self._field(
            body, "Повторов при ошибке", "Сколько раз повторять запрос.", "3")
        self.adaptive_var = tk.BooleanVar(value=True)
        self._switch(body, "Адаптивная скорость (AIMD)", self.adaptive_var,
                     "Сама снижает лимит при 429/403 и восстанавливает позже.")
        self.transport_var = tk.StringVar(value="curl")
        self._dropdown(body, "Транспорт", TRANSPORT_OPTIONS, self.transport_var)
        self.impersonate_var = tk.StringVar(value="Chrome")
        self._dropdown(body, "Профиль браузера", IMPERSONATE_OPTIONS,
                       self.impersonate_var,
                       on_change=self._on_impersonate_change)
        self.impersonate_custom_entry = self._field(
            body, "Свой профиль", "Точное имя профиля curl_cffi.", "",
            width=220)
        self.impersonate_custom_row = self.impersonate_custom_entry.master
        self._apply_speed_preset(DEFAULT_SPEED_PRESET)

    def _apply_speed_preset(self, name: str):
        preset = SPEED_PRESETS.get(name)
        if preset is None:
            return
        for entry, value in ((self.max_rps_entry, preset["max_rps"]),
                             (self.min_rps_entry, preset["min_rps"]),
                             (self.parallel_entry, preset["parallel"]),
                             (self.burst_entry, preset["burst"])):
            entry.delete(0, "end")
            entry.insert(0, str(value))
        self.adaptive_var.set(preset["adaptive"])

    def _on_impersonate_change(self):
        if not hasattr(self, "impersonate_custom_row"):
            return
        if _value_of(IMPERSONATE_OPTIONS, self.impersonate_var.get()) == "custom":
            self.impersonate_custom_row.pack(fill="x", pady=4)
        else:
            self.impersonate_custom_row.pack_forget()

    # ---- 4. вывод ----
    def _card_output(self, parent):
        body = self._card(parent, "Вывод", "Куда и в каком виде сохранять данные.")
        self.output_dir_entry = self._field(
            body, "Папка", "Куда сохранять файл вывода.", "dump", width=380)
        ctk.CTkButton(body, text="Обзор…", width=90, height=30, corner_radius=8,
                      fg_color=BG, hover_color="#e2e8f0", text_color=TEXT,
                      command=lambda: self._pick_dir_into(self.output_dir_entry)
                      ).pack(anchor="w", padx=(320, 0), pady=(0, 4))
        self.output_name_entry = self._field(
            body, "Имя файла", "Например: kinopoisk.jsonl.",
            "kinopoisk.jsonl", width=280)
        self.shard_lines_entry = self._field(
            body, "Строк в части", "0 — не резать; иначе разбить на части.", "0")
        self.gzip_var = tk.BooleanVar(value=False)
        self._switch(body, "Сжимать gzip", self.gzip_var,
                     "Экономит место, добавляет *.gz к имени файла.")
        self.gzip_level_entry = self._field(
            body, "Уровень gzip (0-9)", "6 — баланс размера и скорости.", "6",
            width=90)
        self.gzip_level_row = self.gzip_level_entry.master

    def _on_gzip_change(self):
        if not hasattr(self, "gzip_level_row"):
            return
        if self.gzip_var.get():
            self.gzip_level_row.pack(fill="x", pady=4)
        else:
            self.gzip_level_row.pack_forget()

    # ---- 5. дополнительно ----
    def _card_advanced(self, body):
        self.persons_limit_entry = self._field(
            body, "Профилей персон на тайтл", "0 — все персоны из титров.", "0")
        self.gallery_pages_entry = self._field(
            body, "Страниц на тип изображений", "0 — все страницы галереи.", "1")
        self.reviews_limit_entry = self._field(
            body, "Рецензий на тайтл", "0 — не собирать рецензии.", "20")
        self.gql_rps_entry = self._field(
            body, "Лимит GraphQL/с", "0 — без ограничения.", "0")
        self.person_cache_ttl_entry = self._field(
            body, "Срок кэша персон, дней", "0 — кэш не устаревает.", "30")
        self.person_cache_path_entry = self._field(
            body, "Файл кэша персон", "Общий кэш ускоряет повторные сборы.",
            "person_cache.jsonl", width=280)
        self.person_cache_var = tk.BooleanVar(value=True)
        self._switch(body, "Использовать кэш персон", self.person_cache_var,
                     "Одна и та же персона не скачивается повторно.")
        self.filmography_full_var = tk.BooleanVar(value=False)
        self._switch(body, "Полная фильмография персон", self.filmography_full_var,
                     "Много запросов; включайте только при необходимости.")
        self.filmography_pages_entry = self._field(
            body, "Страниц на роль", "0 — все (при полной фильмографии).", "0")

    # ------------------------------------------------------------ нижняя панель
    def _build_actionbar(self):
        bar = ctk.CTkFrame(self, corner_radius=12, fg_color=CARD,
                           border_width=1, border_color=BORDER)
        bar.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 6))
        inner = ctk.CTkFrame(bar, fg_color="transparent")
        inner.pack(fill="x", padx=16, pady=12)
        self.start_button = ctk.CTkButton(
            inner, text="▶  Старт", width=130, height=40, corner_radius=10,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=FONT_B,
            command=self._start)
        self.start_button.pack(side="left")
        self.stop_button = ctk.CTkButton(
            inner, text="■  Стоп", width=110, height=40, corner_radius=10,
            fg_color=BG, hover_color="#e2e8f0", text_color=TEXT,
            state="disabled", command=self._stop_run)
        self.stop_button.pack(side="left", padx=10)
        self.progress = ctk.CTkProgressBar(inner, height=12, progress_color=ACCENT,
                                           fg_color="#dbe3ef")
        self.progress.set(0)
        self.progress.pack(side="left", fill="x", expand=True, padx=16)
        self.counter_label = ctk.CTkLabel(inner, text="готов", width=230,
                                          anchor="e", font=FONT_B, text_color=TEXT)
        self.counter_label.pack(side="right")

    def _build_status_drawer(self):
        drawer = ctk.CTkFrame(self, corner_radius=12, fg_color=CARD,
                              border_width=1, border_color=BORDER)
        drawer.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 12))
        self.status_drawer = drawer
        head = ctk.CTkFrame(drawer, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(10, 4))
        ctk.CTkLabel(head, text="Статус тайтлов", anchor="w", font=FONT_H2,
                     text_color=TEXT).pack(side="left")
        self.drawer_subtitle = ctk.CTkLabel(head, text="ожидание", anchor="e",
                                            font=FONT_SM, text_color=MUTED)
        self.drawer_subtitle.pack(side="right")
        table = ctk.CTkFrame(drawer, fg_color="transparent")
        table.pack(fill="both", expand=True, padx=16, pady=(0, 6))
        columns = ("kp_id", "title", "stage")
        self.tree = ttk.Treeview(table, columns=columns, show="headings",
                                 height=7, style="Rpkd.Treeview")
        for col, head_text, width in (("kp_id", "kp_id", 110),
                                      ("title", "Название", 560),
                                      ("stage", "Стадия", 300)):
            self.tree.heading(col, text=head_text)
            self.tree.column(col, width=width, anchor="w")
        self.tree.tag_configure("error", foreground=DANGER)
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.log_box = ctk.CTkTextbox(drawer, height=68, corner_radius=8,
                                      fg_color="#f7f9fc", text_color=MUTED,
                                      font=ctk.CTkFont(family="Consolas", size=11))
        self.log_box.pack(fill="x", padx=16, pady=(0, 12))
        self.log_box.configure(state="disabled")

    # ------------------------------------------------------------ вспомогательное
    def _pick_file_into(self, entry):
        path = filedialog.askopenfilename()
        if path:
            entry.delete(0, "end")
            entry.insert(0, path)

    def _pick_dir_into(self, entry):
        path = filedialog.askdirectory()
        if path:
            entry.delete(0, "end")
            entry.insert(0, path)

    @staticmethod
    def _number(entry, default, cast=float):
        try:
            return cast(entry.get().strip())
        except Exception:  # noqa: BLE001
            return default

    def _safe_entry(self, name: str, default, cast=float):
        entry = getattr(self, name, None)
        if entry is None:
            return cast(default)
        return self._number(entry, default, cast)

    def _safe_var(self, name: str, default: bool) -> bool:
        var = getattr(self, name, None)
        return bool(var.get()) if var is not None else default

    def _toggle_status(self):
        if self.status_visible:
            self.status_drawer.grid_remove()
        else:
            self.status_drawer.grid()
        self.status_visible = not self.status_visible

    def _set_source(self, key: str):
        self.source_var.set(dict((k, t) for k, t, _ in SOURCE_OPTIONS)[key])
        self._on_source_change()

    def _collect_source_params(self) -> dict:
        key = _value_of(SOURCE_OPTIONS, self.source_var.get())
        if key == "whole":
            return {"mode": "db", "db": self.whole_db_entry.get(), "limit": 0,
                    "offset": 0}
        if key == "db_part":
            return {"mode": "db", "db": self.part_db_entry.get(),
                    "limit": int(self._number(self.part_limit_entry, 500, int)),
                    "offset": int(self._number(self.part_offset_entry, 0, int))}
        if key == "custom":
            manual = self.manual_ids_entry.get().strip()
            if manual:
                return {"mode": "manual", "ids": manual}
            return {"mode": "file", "file": self.ids_file_entry.get()}
        if key == "search":
            return {"mode": "search", "query": self.search_query_entry.get()}
        if key == "collection":
            return {"mode": "list",
                    "list": _value_of(COLLECTION_OPTIONS, self.collection_var.get())}
        if key == "catalog_filter":
            return {"mode": "catalog", "genres": self.catalog_genres_entry.get(),
                    "country": self.catalog_country_entry.get(),
                    "year_from": self.catalog_year_from_entry.get(),
                    "year_to": self.catalog_year_to_entry.get(),
                    "cat_limit": int(self._number(self.catalog_limit_entry, 100, int))}
        if key == "random":
            return {"mode": "random",
                    "random": int(self._number(self.random_count_entry, 10, int)),
                    "db": ""}
        return {"mode": "db", "db": "", "limit": 0, "offset": 0}

    def _validate_source(self, params: dict) -> str | None:
        """Возвращает текст ошибки или None, если всё в порядке."""
        mode = params.get("mode")
        if mode == "db":
            db = params.get("db", "")
            if not db:
                return ("Укажите файл базы каталога: выберите «Обзор…» "
                        "или введите путь.")
            if not Path(db).exists():
                return f"Файл базы не найден:\n{db}"
        if mode == "file" and not params.get("file"):
            return "Укажите файл со списком ID или впишите kp_id вручную."
        if mode == "manual" and not parse_ids(params.get("ids", "")):
            return "Не распознано ни одного kp_id."
        if mode == "search" and not params.get("query", "").strip():
            return "Введите поисковый запрос."
        return None

    def _collect_run_settings(self, sections: set, output: Path) -> dict:
        impersonate_value = _value_of(IMPERSONATE_OPTIONS, self.impersonate_var.get())
        if impersonate_value == "custom":
            impersonate_value = self.impersonate_custom_entry.get().strip() or "chrome"
        return {
            "sections": sections, "out": output,
            "max_rps": self._number(self.max_rps_entry, 8.0),
            "min_rps": self._number(self.min_rps_entry, 2.0),
            "adaptive": bool(self.adaptive_var.get()),
            "parallel": int(self._number(self.parallel_entry, 8, int)),
            "burst": int(self._number(self.burst_entry, 4, int)),
            "retries": int(self._number(self.retries_entry, 3, int)),
            "transport": _value_of(TRANSPORT_OPTIONS, self.transport_var.get()),
            "impersonate": impersonate_value,
            "persons_limit": self._safe_entry("persons_limit_entry", 0, int),
            "gallery_pages": self._safe_entry("gallery_pages_entry", 1, int),
            "reviews_limit": self._safe_entry("reviews_limit_entry", 20, int),
            "gql_rps": self._safe_entry("gql_rps_entry", 0.0),
            "filmography_full": self._safe_var("filmography_full_var", False),
            "filmography_pages": self._safe_entry("filmography_pages_entry", 0, int),
            "person_cache_path": (getattr(self, "person_cache_path_entry", None)
                                  and self.person_cache_path_entry.get().strip())
                                 or "person_cache.jsonl",
            "person_cache_ttl": self._safe_entry("person_cache_ttl_entry", 30.0),
            "person_cache_enabled": self._safe_var("person_cache_var", True),
            "shard_lines": int(self._number(self.shard_lines_entry, 0, int)),
            "compress": bool(self.gzip_var.get()),
            "compresslevel": int(self._number(self.gzip_level_entry, 6, int)),
        }

    def _resolve_source_ids(self, params: dict, client) -> list[int]:
        mode = params.get("mode")
        if mode == "manual":
            return parse_ids(params.get("ids", ""))
        if mode == "file":
            return ids_from_file(params.get("file", ""))
        if mode == "db":
            return ids_from_db(params.get("db", ""), int(params.get("limit", 0)),
                               int(params.get("offset", 0)))
        if mode == "search":
            return [r["kp_id"] for r in search_titles(params.get("query", ""),
                                                      client=client)]
        if mode == "list":
            return [r["kp_id"] for r in fetch_list(params.get("list", "top250"),
                                                   client=client)]
        if mode == "catalog":
            genres = [g.strip() for g in params.get("genres", "").split(",")
                      if g.strip()]
            year_from = str(params.get("year_from", "")).strip()
            year_to = str(params.get("year_to", "")).strip()
            found = fetch_catalog(
                genres=genres or None,
                country=str(params.get("country", "")).strip() or None,
                year_from=int(year_from) if year_from.isdigit() else None,
                year_to=int(year_to) if year_to.isdigit() else None,
                limit=int(params.get("cat_limit", 100)), client=client)
            return [r["kp_id"] for r in found]
        if mode == "random":
            count = int(params.get("random", 10))
            db = params.get("db") or ""
            if db and Path(db).exists():
                return random_ids_from_db(db, count)
            pool = fetch_list("top250", client=client)
            return [r["kp_id"] for r in _random.sample(pool, min(count, len(pool)))]
        return []

    # ------------------------------------------------------------ запуск
    def _start(self):
        if self.is_running:
            return
        sections = {key for key, var in self.section_vars.items() if var.get()}
        if not sections and not messagebox.askyesno(
                "Разделы данных",
                "Ни один раздел не выбран — собрать только карточки тайтлов?"):
            return
        out_dir = self.output_dir_entry.get().strip() or "dump"
        out_name = self.output_name_entry.get().strip() or "kinopoisk.jsonl"
        output = Path(out_dir) / out_name
        source_params = self._collect_source_params()
        error = self._validate_source(source_params)
        if error:
            messagebox.showwarning("Недостаточно данных", error)
            return
        settings = self._collect_run_settings(sections, output)

        self.is_running = True
        self.stop_event.clear()
        self.active_rows.clear()
        self.error_rows.clear()
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.finished_count = self.error_count = self.total_count = 0
        self.started_at = time.monotonic()
        self.start_button.configure(state="disabled", fg_color="#9db8ea")
        self.stop_button.configure(state="normal")
        self.counter_label.configure(text="получаю список тайтлов…")
        self.status_pill.configure(text="работа", fg_color=ACCENT_SOFT,
                                   text_color=ACCENT)
        self.drawer_subtitle.configure(text="работа…")
        if not self.status_visible:
            self._toggle_status()
        self.worker_thread = threading.Thread(
            target=self._run_in_background,
            args=(settings, source_params), daemon=True)
        self.worker_thread.start()

    def _run_in_background(self, settings: dict, source_params: dict):
        original_stdout = sys.stdout
        sys.stdout = _StreamToQueue(self.message_queue)
        try:
            client = HtmlClient(
                max_rps=max(1.0, settings["max_rps"]),
                burst=settings["burst"],
                transport="curl" if settings["transport"] == "curl" else "requests")
            ids = self._resolve_source_ids(source_params, client)
            if self.stop_event.is_set():
                self.message_queue.put(("log", "остановлено до старта\n"))
                return
            if not ids:
                self.message_queue.put(("log", "Список тайтлов пуст\n"))
                return
            self.message_queue.put(("total", len(ids)))
            run(ids, settings["sections"], settings["out"],
                max_rps=settings["max_rps"], burst=settings["burst"],
                parallel=settings["parallel"], retries=settings["retries"],
                resume=False, shard_lines=settings["shard_lines"], verbose=False,
                facts_source="graphql", reviews_limit=settings["reviews_limit"],
                gallery_pages=settings["gallery_pages"],
                persons_limit=settings["persons_limit"],
                filmography_full=settings["filmography_full"],
                filmography_pages=settings["filmography_pages"],
                adaptive=settings["adaptive"], min_rps=settings["min_rps"],
                person_cache_path=settings["person_cache_path"],
                person_cache_ttl=settings["person_cache_ttl"],
                person_cache_enabled=settings["person_cache_enabled"],
                gql_rps=settings["gql_rps"], transport=settings["transport"],
                impersonate=settings["impersonate"], compress=settings["compress"],
                compresslevel=settings["compresslevel"], status=False,
                on_status=lambda kp, stage, title: self.message_queue.put(
                    ("status", (kp, stage, title))))
        except Exception:  # noqa: BLE001
            import traceback
            self.message_queue.put(("log", "Ошибка: " + traceback.format_exc() + "\n"))
        finally:
            sys.stdout = original_stdout
            self.message_queue.put(("finish", None))

    def _stop_run(self):
        self.stop_event.set()
        self.counter_label.configure(text="останавливаю…")

    # ------------------------------------------------------------ очередь/статус
    def _drain_queue(self):
        logs: list[str] = []
        try:
            while True:
                kind, payload = self.message_queue.get_nowait()
                if kind == "status":
                    self._on_status(*payload)
                elif kind == "total":
                    self.total_count = payload
                    self.progress.set(0)
                elif kind == "log":
                    logs.append(payload)
                elif kind == "finish":
                    self._finish()
        except queue.Empty:
            pass
        if logs:
            self._append_log("".join(logs))
        now = time.monotonic()
        if self.is_running and now - self._last_counter > 0.15:
            self._last_counter = now
            self._refresh_counter()
        self._drain_job = self.after(80, self._drain_queue)

    def _on_status(self, kp_id, stage, title):
        if stage == "готово":
            if kp_id in self.active_rows:
                self.tree.delete(self.active_rows.pop(kp_id))
            self.finished_count += 1
        elif stage == "ошибка":
            if kp_id in self.active_rows:
                self.tree.delete(self.active_rows.pop(kp_id))
            row = self.tree.insert("", "end", values=(kp_id, "—", "ошибка"),
                                   tags=("error",))
            self.error_rows.append(row)
            if len(self.error_rows) > ERROR_ROWS_MAX:
                self.tree.delete(self.error_rows.pop(0))
            self.error_count += 1
        else:
            if kp_id not in self.active_rows:
                self.active_rows[kp_id] = self.tree.insert(
                    "", "end", values=(kp_id, title or "—", stage))
                self.tree.see(self.active_rows[kp_id])

    def _refresh_counter(self):
        if not self.total_count:
            return
        fraction = self.finished_count / self.total_count
        self.progress.set(min(1.0, fraction))
        percent = fraction * 100
        elapsed = time.monotonic() - self.started_at
        rate = self.finished_count / elapsed if elapsed > 0 else 0.0
        text = f"{self.finished_count}/{self.total_count}  {percent:.1f}%  {rate:.1f} т/с"
        if self.error_count:
            text += f"  ошибок {self.error_count}"
        self.counter_label.configure(text=text)
        self.status_pill.configure(text=f"{percent:.0f}%")

    def _append_log(self, text: str):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", text)
        self._log_lines += text.count("\n")
        if self._log_lines > LOG_MAX_LINES:
            drop = self._log_lines - LOG_MAX_LINES
            self.log_box.delete("1.0", f"{drop + 1}.0")
            self._log_lines = LOG_MAX_LINES
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _finish(self):
        self.is_running = False
        self.start_button.configure(state="normal", fg_color=ACCENT)
        self.stop_button.configure(state="disabled")
        self.drawer_subtitle.configure(text="готово")
        self.status_pill.configure(text="готов", fg_color=BG, text_color=MUTED)
        self._refresh_counter()

    # ------------------------------------------------------------ диалоги
    def _dialog(self, title: str):
        window = ctk.CTkToplevel(self)
        window.title(title)
        window.configure(fg_color=BG)
        window.transient(self)
        window.resizable(False, False)
        body = ctk.CTkFrame(window, corner_radius=12, fg_color=CARD)
        body.pack(fill="both", expand=True, padx=14, pady=14)
        return window, body

    @staticmethod
    def _fit_dialog(window):
        window.update_idletasks()
        window.geometry(f"{window.winfo_reqwidth()}x{window.winfo_reqheight()}")

    def _dialog_export(self):
        try:
            from export import FORMATS, run_export
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Экспорт", f"export.py недоступен: {exc}")
            return
        window, body = self._dialog("Экспорт JSONL в формат")
        format_var = tk.StringVar(value="sqlite")
        self._dropdown(body, "Формат",
                       [(f, f, FORMAT_HINTS.get(f, "")) for f in FORMATS],
                       format_var, width=220, label_width=150, hint_wrap=250)
        input_entry = self._field(
            body, "Вход", "Файл, папка или маска для конвертации.",
            "dump/*.jsonl*", width=320, label_width=150, hint_wrap=240)
        output_entry = self._field(
            body, "Вывод", "Куда сохранить результат.", "dump/export",
            width=320, label_width=150, hint_wrap=200)
        limit_entry = self._field(
            body, "Лимит", "0 — все записи.", "0", width=100,
            label_width=150, hint_wrap=200)

        def do_export():
            fmt = format_var.get()
            out = output_entry.get().strip() or "dump/export"
            if fmt not in ("csv", "parquet") and not out.endswith(
                    (".sqlite3", ".sql", ".json", ".ndjson", ".xlsx")):
                out += f".{fmt}"
            limit = int(limit_entry.get() or "0")

            def worker():
                original = sys.stdout
                sys.stdout = _StreamToQueue(self.message_queue)
                try:
                    run_export([input_entry.get()], fmt, Path(out), limit=limit)
                    self.message_queue.put(("log", f"Экспорт готов → {out}\n"))
                except Exception as exc:  # noqa: BLE001
                    self.message_queue.put(("log", f"Ошибка экспорта: {exc}\n"))
                finally:
                    sys.stdout = original
            threading.Thread(target=worker, daemon=True).start()
            window.destroy()

        ctk.CTkButton(body, text="Экспортировать", width=170, height=38,
                      corner_radius=10, fg_color=ACCENT, hover_color=ACCENT_HOVER,
                      font=FONT_B, command=do_export).pack(anchor="e", pady=(12, 0))
        self._fit_dialog(window)

    def _dialog_external_ids(self):
        window, body = self._dialog("Внешние ID (IMDb/TMDB) через Wikidata")
        source_entry = self._field(
            body, "kp_id или файл", "Перечислите ID или укажите файл.",
            "", width=300, label_width=150, hint_wrap=220)
        ctk.CTkButton(body, text="Обзор…", width=90, height=30, corner_radius=8,
                      fg_color=BG, hover_color="#e2e8f0", text_color=TEXT,
                      command=lambda: self._pick_file_into(source_entry)
                      ).pack(anchor="w", padx=(150, 0), pady=(0, 4))
        output_entry = self._field(
            body, "Файл вывода", "Куда сохранить соответствия.",
            "external_ids.jsonl", width=300, label_width=150, hint_wrap=220)

        def do_fetch():
            raw = source_entry.get().strip()
            ids = ids_from_file(raw) if Path(raw).exists() else parse_ids(raw)
            if not ids:
                messagebox.showwarning("Внешние ID", "Не заданы kp_id")
                return

            def worker():
                original = sys.stdout
                sys.stdout = _StreamToQueue(self.message_queue)
                try:
                    mapping = fetch_external_ids(ids, verbose=True)
                    out = Path(output_entry.get().strip() or "external_ids.jsonl")
                    with out.open("w", encoding="utf-8", newline="\n") as handle:
                        for kp in ids:
                            record = mapping.get(int(kp)) or {"kp_id": int(kp)}
                            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                    self.message_queue.put(
                        ("log", f"Внешние ID: {len(ids)} → {out}\n"))
                except Exception as exc:  # noqa: BLE001
                    self.message_queue.put(("log", f"Ошибка: {exc}\n"))
                finally:
                    sys.stdout = original
            threading.Thread(target=worker, daemon=True).start()
            window.destroy()

        ctk.CTkButton(body, text="Получить", width=150, height=38,
                      corner_radius=10, fg_color=ACCENT, hover_color=ACCENT_HOVER,
                      font=FONT_B, command=do_fetch).pack(anchor="e", pady=(12, 0))
        self._fit_dialog(window)


def main() -> int:
    try:
        app = ParserApp()
        app.mainloop()
        return 0
    except Exception as exc:  # noqa: BLE001
        print("GUI не запустился:", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
