#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-Parser-Kinopoisk-Dump — графический интерфейс (customtkinter).

Запуск:  python gui.py   (или  python kinopoisk_dump.py --gui)

Один экран со всеми настройками (прокручивается) и сворачиваемым меню слева.
Снизу — управление и панель статуса: живая таблица по каждому тайтлу,
прогресс, счётчик и лог.

Требует пакет customtkinter (ставится автоматически, см. README).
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

from rpkd.base import (DEFAULT_SPEED_PRESET, DB_PATH, SECTION_HINTS,
                       SECTION_TITLES, SPEED_PRESETS)
from rpkd.cli import run
from rpkd.client import HtmlClient
from rpkd.modes import (fetch_catalog, fetch_external_ids, fetch_list,
                        random_ids_from_db, search_titles)
from rpkd.record import ALL_SECTIONS, ids_from_db, ids_from_file, parse_ids


# --------------------------------------------------------------------- вид
ctk.set_appearance_mode("light")
ctk.set_default_color_theme("blue")

PALETTE = {
    "bg": "#eef1f6",
    "card": "#ffffff",
    "card_user": "#ffffff",
    "border": "#dfe4ec",
    "sidebar": "#111827",
    "sidebar_hover": "#1f2937",
    "sidebar_active": "#2563eb",
    "sidebar_text": "#cbd5e1",
    "sidebar_muted": "#64748b",
    "text": "#0f172a",
    "muted": "#64748b",
    "accent": "#2563eb",
    "accent_hover": "#1d4ed8",
    "danger": "#dc2626",
    "ok": "#16a34a",
    "warn": "#d97706",
    "track": "#dbe3ef",
}


# Как задать список тайтлов. Все данные берутся с сайта; здесь — только «что обойти».
SOURCE_OPTIONS = [
    ("Вручную (перечислить kp_id)", "manual"),
    ("Из файла со списком ID", "file"),
    ("Из базы SQLite", "db"),
    ("Поиск по сайту", "search"),
    ("Подборка Кинопоиска", "list"),
    ("Каталог Кинопоиска (фильтры)", "catalog"),
    ("Случайные тайтлы", "random"),
]
SOURCE_LABEL_TO_KEY = {label: key for label, key in SOURCE_OPTIONS}
SOURCE_KEY_TO_LABEL = {key: label for label, key in SOURCE_OPTIONS}


def _default_catalog_db() -> str:
    """Путь к SQLite-каталогу по умолчанию: рядом с проектом или у R_FilmsBot."""
    local = Path(DB_PATH)
    if local.exists():
        return str(local)
    neighbour = (Path(__file__).parent.parent / "Telegram Bots" / "R_FilmsBot"
                 / "kp_catalog.sqlite3")
    return str(neighbour)


class Tooltip:
    """Всплывающая подсказка с описанием настройки."""

    def __init__(self, widget, text: str, delay: int = 350):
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
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 8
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
            y = self.widget.winfo_rooty() - h - 8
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
        self.geometry("1200x820")
        self.minsize(1040, 700)
        self.configure(fg_color=PALETTE["bg"])

        self.message_queue: queue.Queue = queue.Queue()
        self.active_rows: dict[int, str] = {}
        self.finished_count = 0
        self.error_count = 0
        self.total_count = 0
        self.is_running = False
        self.stop_event = threading.Event()
        self.started_at = 0.0
        self.worker_thread: threading.Thread | None = None
        self._tooltips: list[Tooltip] = []
        self.sidebar_visible = True
        self.status_visible = True
        self.section_frames: dict[str, object] = {}
        self.title_source_frames: dict[str, object] = {}
        self.preset_buttons: dict[str, ctk.CTkButton] = {}

        self._configure_tree_style()
        self._build_topbar()
        self._build_workspace()
        self._build_actionbar()
        self._build_status_drawer()
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._apply_speed_preset(DEFAULT_SPEED_PRESET)
        self._drain_job: str | None = self.after(100, self._drain_queue)

    def destroy(self):
        try:
            if self._drain_job is not None:
                self.after_cancel(self._drain_job)
                self._drain_job = None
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
        style.configure("Rpkd.Treeview", background=PALETTE["card"],
                        fieldbackground=PALETTE["card"], foreground=PALETTE["text"],
                        rowheight=26, borderwidth=0, font=("Segoe UI", 10))
        style.configure("Rpkd.Treeview.Heading", background="#e8edf5",
                        foreground=PALETTE["muted"], relief="flat",
                        font=("Segoe UI Semibold", 10))
        style.map("Rpkd.Treeview", background=[("selected", "#dbeafe")],
                  foreground=[("selected", PALETTE["text"])])

    def _tip(self, widget, text: str):
        self._tooltips.append(Tooltip(widget, text))

    def _card(self, parent, title: str, subtitle: str = ""):
        card = ctk.CTkFrame(parent, corner_radius=14, fg_color=PALETTE["card"],
                            border_width=1, border_color=PALETTE["border"])
        card.pack(fill="x", pady=(0, 14), padx=2)
        ctk.CTkLabel(card, text=title, anchor="w",
                     font=ctk.CTkFont(size=16, weight="bold"),
                     text_color=PALETTE["text"]).pack(fill="x", padx=18, pady=(16, 2))
        if subtitle:
            ctk.CTkLabel(card, text=subtitle, anchor="w", justify="left",
                         wraplength=720, font=ctk.CTkFont(size=12),
                         text_color=PALETTE["muted"]).pack(fill="x", padx=18)
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=18, pady=(10, 16))
        return body

    def _row(self, parent):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=5)
        return row

    def _label(self, row, text: str, width: int = 300, description: str = ""):
        lbl = ctk.CTkLabel(row, text=text, width=width, anchor="w",
                           font=ctk.CTkFont(size=13), text_color=PALETTE["text"])
        lbl.pack(side="left")
        if description:
            self._tip(lbl, description)
        return lbl

    def _entry_row(self, parent, label, default, description,
                   width=170, label_width=300):
        row = self._row(parent)
        self._label(row, label, label_width, description)
        entry = ctk.CTkEntry(row, width=width, height=32,
                             border_color=PALETTE["border"])
        entry.insert(0, default)
        entry.pack(side="left")
        self._tip(entry, description)
        return entry

    def _switch_row(self, parent, label, variable, description):
        row = self._row(parent)
        self._label(row, label, 300, description)
        switch = ctk.CTkSwitch(row, text="", variable=variable,
                               onvalue=True, offvalue=False,
                               progress_color=PALETTE["accent"])
        switch.pack(side="left")
        self._tip(switch, description)
        return switch

    # ------------------------------------------------------------ верхняя панель
    def _build_topbar(self):
        bar = ctk.CTkFrame(self, height=60, corner_radius=0,
                           fg_color=PALETTE["card"])
        bar.grid(row=0, column=0, sticky="ew")
        bar.grid_propagate(False)

        self.sidebar_toggle = ctk.CTkButton(
            bar, text="☰", width=42, height=38, corner_radius=10,
            fg_color="#eef1f6", hover_color="#e2e8f0", text_color=PALETTE["text"],
            font=ctk.CTkFont(size=16), command=self._toggle_sidebar)
        self.sidebar_toggle.pack(side="left", padx=(14, 8), pady=11)
        self._tip(self.sidebar_toggle, "Показать или скрыть меню слева")

        ctk.CTkLabel(bar, text="R-Parser · Kinopoisk Dump", anchor="w",
                     font=ctk.CTkFont(size=17, weight="bold"),
                     text_color=PALETTE["text"]).pack(side="left")

        self.status_pill = ctk.CTkLabel(
            bar, text="готов", corner_radius=12, height=30,
            fg_color="#eef1f6", text_color=PALETTE["muted"],
            font=ctk.CTkFont(size=12))
        self.status_pill.pack(side="right", padx=16)

    # ------------------------------------------------------------ рабочая область
    def _build_workspace(self):
        workspace = ctk.CTkFrame(self, fg_color="transparent")
        workspace.grid(row=1, column=0, sticky="nsew", padx=12, pady=(10, 6))
        workspace.grid_rowconfigure(0, weight=1)
        workspace.grid_columnconfigure(1, weight=1)
        self.workspace = workspace

        # Меню (можно скрыть)
        self.sidebar = ctk.CTkFrame(workspace, width=210, corner_radius=14,
                                    fg_color=PALETTE["sidebar"])
        self.sidebar.grid(row=0, column=0, sticky="nsw", padx=(0, 12))
        self.sidebar.grid_propagate(False)
        self._build_sidebar(self.sidebar)

        # Один прокручиваемый экран со всеми настройками
        self.settings_scroll = ctk.CTkScrollableFrame(
            workspace, corner_radius=14, fg_color=PALETTE["bg"],
            scrollbar_button_color="#c3ccdb",
            scrollbar_button_hover_color="#9fb0c9")
        self.settings_scroll.grid(row=0, column=1, sticky="nsew")

        self._card_titles_data(self.settings_scroll)
        self._card_title_source(self.settings_scroll)
        self._card_output(self.settings_scroll)
        self._card_speed(self.settings_scroll)
        self._card_limits(self.settings_scroll)

    def _build_sidebar(self, bar):
        ctk.CTkLabel(bar, text="  R-Parser", anchor="w",
                     font=ctk.CTkFont(size=15, weight="bold"),
                     text_color="#ffffff").pack(fill="x", pady=(18, 0))
        ctk.CTkLabel(bar, text="  парсер Кинопоиска", anchor="w",
                     font=ctk.CTkFont(size=11),
                     text_color=PALETTE["sidebar_muted"]).pack(fill="x", pady=(0, 14))

        nav_items = [
            ("Разделы данных", "sec_sections"),
            ("Список тайтлов", "sec_source"),
            ("Вывод", "sec_output"),
            ("Скорость", "sec_speed"),
            ("Лимиты", "sec_limits"),
        ]
        for title, key in nav_items:
            btn = ctk.CTkButton(
                bar, text="   " + title, anchor="w", height=38, corner_radius=8,
                fg_color="transparent", hover_color=PALETTE["sidebar_hover"],
                text_color=PALETTE["sidebar_text"], font=ctk.CTkFont(size=13),
                command=lambda k=key: self._scroll_to(k))
            btn.pack(fill="x", padx=10, pady=1)
        self._nav_buttons = {}

        ctk.CTkFrame(bar, height=1, fg_color="#1f2937").pack(fill="x", padx=14,
                                                             pady=12)
        tool_items = [
            ("Показать/скрыть статус", self._toggle_status),
            ("Экспорт JSONL в формат…", self._dialog_export),
            ("Внешние ID (IMDb/TMDB)…", self._dialog_external_ids),
        ]
        for title, cmd in tool_items:
            ctk.CTkButton(
                bar, text="   " + title, anchor="w", height=36, corner_radius=8,
                fg_color="transparent", hover_color=PALETTE["sidebar_hover"],
                text_color=PALETTE["sidebar_text"], font=ctk.CTkFont(size=12),
                command=cmd).pack(fill="x", padx=10, pady=1)

    # ------------------------------------------------------------ нижняя панель
    def _build_actionbar(self):
        bar = ctk.CTkFrame(self, corner_radius=14, fg_color=PALETTE["card"],
                           border_width=1, border_color=PALETTE["border"])
        bar.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 6))
        inner = ctk.CTkFrame(bar, fg_color="transparent")
        inner.pack(fill="x", padx=16, pady=12)

        self.start_button = ctk.CTkButton(
            inner, text="▶  Старт", width=130, height=40, corner_radius=10,
            fg_color=PALETTE["accent"], hover_color=PALETTE["accent_hover"],
            font=ctk.CTkFont(size=14, weight="bold"), command=self._start)
        self.start_button.pack(side="left")
        self._tip(self.start_button, "Начать сбор по заданным настройкам.")

        self.stop_button = ctk.CTkButton(
            inner, text="■  Стоп", width=110, height=40, corner_radius=10,
            fg_color="#e5eaf3", hover_color="#d5ddeb",
            text_color=PALETTE["text"], state="disabled", command=self._stop_run)
        self.stop_button.pack(side="left", padx=10)
        self._tip(self.stop_button, "Остановиться после текущих тайтлов.\n"
                                    "Прогресс сохранится — следующий запуск продолжит.")

        self.progress = ctk.CTkProgressBar(inner, height=12,
                                           progress_color=PALETTE["accent"],
                                           fg_color=PALETTE["track"])
        self.progress.set(0)
        self.progress.pack(side="left", fill="x", expand=True, padx=16)

        self.counter_label = ctk.CTkLabel(
            inner, text="готов", width=220, anchor="e",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=PALETTE["text"])
        self.counter_label.pack(side="right")

    def _build_status_drawer(self):
        drawer = ctk.CTkFrame(self, corner_radius=14, fg_color=PALETTE["card"],
                              border_width=1, border_color=PALETTE["border"])
        drawer.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 12))
        self.status_drawer = drawer

        head = ctk.CTkFrame(drawer, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(12, 4))
        ctk.CTkLabel(head, text="Статус тайтлов", anchor="w",
                     font=ctk.CTkFont(size=15, weight="bold"),
                     text_color=PALETTE["text"]).pack(side="left")
        self.drawer_subtitle = ctk.CTkLabel(
            head, text="ожидание", anchor="e",
            font=ctk.CTkFont(size=12), text_color=PALETTE["muted"])
        self.drawer_subtitle.pack(side="right")

        table = ctk.CTkFrame(drawer, fg_color="transparent")
        table.pack(fill="both", expand=True, padx=16, pady=(0, 6))
        columns = ("kp_id", "title", "stage")
        self.tree = ttk.Treeview(table, columns=columns, show="headings",
                                 height=8, style="Rpkd.Treeview")
        for col, head_text, width in (("kp_id", "kp_id", 110),
                                      ("title", "Название", 520),
                                      ("stage", "Стадия", 280)):
            self.tree.heading(col, text=head_text)
            self.tree.column(col, width=width, anchor="w")
        self.tree.tag_configure("done", foreground=PALETTE["ok"])
        self.tree.tag_configure("error", foreground=PALETTE["danger"])
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        self.log_box = ctk.CTkTextbox(drawer, height=72, corner_radius=8,
                                      fg_color="#f7f9fc", text_color=PALETTE["muted"],
                                      font=ctk.CTkFont(family="Consolas", size=12),
                                      activate_scrollbars=True)
        self.log_box.pack(fill="x", padx=16, pady=(0, 14))
        self.log_box.configure(state="disabled")

    # ------------------------------------------------------------ карточки настроек
    def _card_titles_data(self, parent):
        body = self._card(
            parent, "Разделы данных",
            "Отметьте, какие данные собирать по каждому тайтлу. "
            "Наведите курсор на пункт, чтобы увидеть пояснение.")
        grid = ctk.CTkFrame(body, fg_color="transparent")
        grid.pack(anchor="w")
        self.section_vars: dict[str, tk.BooleanVar] = {}
        for index, key in enumerate(ALL_SECTIONS):
            var = tk.BooleanVar(value=True)
            self.section_vars[key] = var
            label = SECTION_TITLES.get(key, key)
            box = ctk.CTkCheckBox(grid, text=label, variable=var,
                                  onvalue=True, offvalue=False,
                                  fg_color=PALETTE["accent"],
                                  font=ctk.CTkFont(size=13))
            box.grid(row=index // 4, column=index % 4, sticky="w",
                     padx=(0, 26), pady=4)
            self._tip(box, SECTION_HINTS.get(key, label))
        buttons = ctk.CTkFrame(body, fg_color="transparent")
        buttons.pack(anchor="w", pady=(10, 0))
        for text, value in (("Выбрать все", True), ("Снять все", False)):
            ctk.CTkButton(
                buttons, text=text, width=110, height=30, corner_radius=8,
                fg_color="#eef1f6", hover_color="#e2e8f0",
                text_color=PALETTE["text"], font=ctk.CTkFont(size=12),
                command=lambda v=value: [x.set(v) for x in self.section_vars.values()]
            ).pack(side="left", padx=(0, 8))
        self.section_frames["sec_sections"] = body.master

    def _card_title_source(self, parent):
        body = self._card(
            parent, "Какие тайтлы собирать",
            "Здесь задаётся только список kp_id — какие тайтлы обойти. "
            "Все данные о каждом тайтле берутся с сайта Кинопоиска; поиск, "
            "подборки и каталог тоже запрашиваются с сайта.")
        row = self._row(body)
        self._label(row, "Как задать список тайтлов", 260,
                    "Способ получить перечень kp_id. Сам сбор данных одинаков "
                    "для любого способа.")
        self.source_var = tk.StringVar(value=SOURCE_KEY_TO_LABEL["db"])
        source_menu = ctk.CTkOptionMenu(
            row, variable=self.source_var, width=320, height=32,
            values=[label for label, _ in SOURCE_OPTIONS],
            fg_color="#eef1f6", button_color="#dde5f1",
            button_hover_color="#cfd9ea", text_color=PALETTE["text"],
            dropdown_fg_color="#ffffff", dropdown_text_color=PALETTE["text"],
            command=lambda _v: self._on_source_change())
        source_menu.pack(side="left")
        self._tip(source_menu, "Откуда взять список kp_id для обхода.")

        holder = ctk.CTkFrame(body, fg_color="transparent")
        holder.pack(fill="x", pady=(8, 0))
        self.title_source_frames = {
            "manual": self._source_manual(holder),
            "file": self._source_file(holder),
            "db": self._source_db(holder),
            "search": self._source_search(holder),
            "list": self._source_list(holder),
            "catalog": self._source_catalog(holder),
            "random": self._source_random(holder),
        }
        for frame in self.title_source_frames.values():
            frame.pack(fill="x")
        self._on_source_change()
        self.section_frames["sec_source"] = body.master

    def _source_manual(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        row = self._row(frame)
        self._label(row, "kp_id через запятую", 260,
                    "Например: 301, 435, 1448")
        self.manual_ids_entry = ctk.CTkEntry(row, width=460, height=32,
                                             border_color=PALETTE["border"])
        self.manual_ids_entry.pack(side="left")
        return frame

    def _source_file(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        row = self._row(frame)
        self._label(row, "Файл со списком ID", 260,
                    "Текстовый файл (по одному ID в строке) или JSONL с kp_id.")
        self.ids_file_entry = ctk.CTkEntry(row, width=430, height=32,
                                           border_color=PALETTE["border"])
        self.ids_file_entry.pack(side="left")
        ctk.CTkButton(row, text="Обзор…", width=90, height=32, corner_radius=8,
                      fg_color="#eef1f6", hover_color="#e2e8f0",
                      text_color=PALETTE["text"], command=self._pick_ids_file
                      ).pack(side="left", padx=8)
        return frame

    def _source_db(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        row = self._row(frame)
        self._label(row, "База SQLite", 260,
                    "Файл каталога; kp_id берутся из таблицы kp_films.")
        self.catalog_db_entry = ctk.CTkEntry(row, width=380, height=32,
                                             border_color=PALETTE["border"])
        self.catalog_db_entry.insert(0, _default_catalog_db())
        self.catalog_db_entry.pack(side="left")
        ctk.CTkButton(row, text="…", width=44, height=32, corner_radius=8,
                      fg_color="#eef1f6", hover_color="#e2e8f0",
                      text_color=PALETTE["text"], command=self._pick_catalog_db
                      ).pack(side="left", padx=8)
        row2 = self._row(frame)
        self._label(row2, "Сколько взять (0 — все)", 260,
                    "Ограничение числа тайтлов из базы.")
        self.db_limit_entry = ctk.CTkEntry(row2, width=100, height=32,
                                           border_color=PALETTE["border"])
        self.db_limit_entry.insert(0, "100")
        self.db_limit_entry.pack(side="left")
        self._label(row2, "Смещение", 90,
                    "Пропустить первые N тайтлов (для больших каталогов).")
        self.db_offset_entry = ctk.CTkEntry(row2, width=100, height=32,
                                            border_color=PALETTE["border"])
        self.db_offset_entry.insert(0, "0")
        self.db_offset_entry.pack(side="left")
        return frame

    def _source_search(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        row = self._row(frame)
        self._label(row, "Поисковый запрос", 260,
                    "Строка поиска по сайту Кинопоиска, например «матрица».")
        self.search_query_entry = ctk.CTkEntry(row, width=430, height=32,
                                               border_color=PALETTE["border"])
        self.search_query_entry.pack(side="left")
        return frame

    def _source_list(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        row = self._row(frame)
        self._label(row, "Подборка", 260,
                    "Готовая подборка Кинопоиска (top250, popular, …).")
        self.list_var = tk.StringVar(value="top250")
        ctk.CTkOptionMenu(row, variable=self.list_var, width=240, height=32,
                          values=["top250", "popular", "series/top250"],
                          fg_color="#eef1f6", button_color="#dde5f1",
                          button_hover_color="#cfd9ea", text_color=PALETTE["text"]
                          ).pack(side="left")
        return frame

    def _source_catalog(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        self._label(self._row(frame), "Жанры (id или названия)", 260,
                    "Через запятую, например: драма, комедия.")
        row = ctk.CTkFrame(frame, fg_color="transparent")
        row.pack(fill="x", pady=5)
        self.catalog_genres_entry = ctk.CTkEntry(row, width=300, height=32,
                                                 border_color=PALETTE["border"])
        self.catalog_genres_entry.pack(side="left")
        self._label(row, "Страна", 90,
                    "Название или id страны.")
        self.catalog_country_entry = ctk.CTkEntry(row, width=170, height=32,
                                                  border_color=PALETTE["border"])
        self.catalog_country_entry.pack(side="left")
        row2 = self._row(frame)
        self._label(row2, "Год от / до", 260,
                    "Диапазон лет выпуска (можно оставить пустым).")
        self.catalog_year_from_entry = ctk.CTkEntry(row2, width=90, height=32,
                                                    border_color=PALETTE["border"])
        self.catalog_year_from_entry.pack(side="left")
        self.catalog_year_to_entry = ctk.CTkEntry(row2, width=90, height=32,
                                                  border_color=PALETTE["border"])
        self.catalog_year_to_entry.pack(side="left", padx=8)
        self._label(row2, "Сколько результатов", 180,
                    "Ограничение выдачи каталога.")
        self.catalog_limit_entry = ctk.CTkEntry(row2, width=90, height=32,
                                                border_color=PALETTE["border"])
        self.catalog_limit_entry.insert(0, "100")
        self.catalog_limit_entry.pack(side="left")
        return frame

    def _source_random(self, parent):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        row = self._row(frame)
        self._label(row, "Сколько случайных тайтлов", 260,
                    "Берутся из базы, а если её нет — из Top-250.")
        self.random_count_entry = ctk.CTkEntry(row, width=100, height=32,
                                               border_color=PALETTE["border"])
        self.random_count_entry.insert(0, "10")
        self.random_count_entry.pack(side="left")
        return frame

    def _card_output(self, parent):
        body = self._card(parent, "Вывод",
                          "Куда и в каком виде сохранять собранные данные.")
        self.output_path_entry = self._entry_row(
            body, "Файл вывода", "dump/kinopoisk.jsonl",
            "Путь к JSONL-файлу (по строке на тайтл). Папки создаются сами.",
            width=430, label_width=260)
        self.shard_lines_entry = self._entry_row(
            body, "Строк в одной части (0 — не резать)", "0",
            "Если задать N, вывод разобьётся на части по N строк "
            "(удобно для загрузки и переноса).", width=120, label_width=260)
        self.gzip_level_entry = self._entry_row(
            body, "Уровень сжатия gzip (0-9)", "6",
            "Используется, если включено сжатие. 6 — разумный баланс "
            "размера и скорости.", width=90, label_width=260)
        self.gzip_var = tk.BooleanVar(value=False)
        self._switch_row(body, "Сжимать вывод gzip (*.jsonl.gz)", self.gzip_var,
                         "Экономит место. Например, ~190 ГБ данных станут "
                         "примерно в 3 раза меньше.")
        self.overwrite_var = tk.BooleanVar(value=False)
        self._switch_row(
            body, "Начать заново (стереть файл и перезаписать)",
            self.overwrite_var,
            "ВЫКЛ (по умолчанию): уже собранные тайтлы не перекачиваются, "
            "новые дописываются — данные не потеряются.\n"
            "ВКЛ: существующий файл будет перезаписан с нуля.")
        ctk.CTkLabel(
            body, anchor="w", justify="left", wraplength=740,
            text="Автопродолжение включено всегда: повторный запуск допишет "
                 "только недостающие тайтлы — включённый ранее сбор не теряется.",
            font=ctk.CTkFont(size=12), text_color=PALETTE["ok"]
        ).pack(fill="x", pady=(6, 0))
        self.section_frames["sec_output"] = body.master

    def _card_speed(self, parent):
        body = self._card(parent, "Скорость",
                          "Выберите готовый шаблон или задайте значения вручную. "
                          "Наведите курсор на шаблон, чтобы увидеть, что он делаёт.")
        presets = ctk.CTkFrame(body, fg_color="transparent")
        presets.pack(anchor="w", pady=(0, 10))
        for name in SPEED_PRESETS:
            btn = ctk.CTkButton(presets, text=name, width=150, height=34,
                                corner_radius=9, fg_color="#eef1f6",
                                hover_color="#e2e8f0", text_color=PALETTE["text"],
                                font=ctk.CTkFont(size=13),
                                command=lambda n=name: self._apply_speed_preset(n))
            btn.pack(side="left", padx=(0, 8))
            self._tip(btn, SPEED_PRESETS[name]["hint"])
            self.preset_buttons[name] = btn
        self.preset_note = ctk.CTkLabel(
            body, text="", anchor="w", justify="left", wraplength=740,
            font=ctk.CTkFont(size=12), text_color=PALETTE["muted"])
        self.preset_note.pack(fill="x", pady=(0, 6))

        self.max_rps_entry = self._entry_row(
            body, "Потолок запросов в секунду", "8",
            "Верхний предел скорости. При появлении 429/403 адаптивный режим "
            "автоматически снижает лимит.", width=120)
        self.min_rps_entry = self._entry_row(
            body, "Нижний предел запросов в секунду", "2",
            "Ниже этого значения адаптивный режим не опускается.", width=120)
        self.parallel_entry = self._entry_row(
            body, "Одновременных тайтлов", "8",
            "Сколько тайтлов обрабатывать параллельно. Больше — быстрее, "
            "но выше нагрузка на сайт.", width=120)
        self.burst_entry = self._entry_row(
            body, "Стартовый разгон (burst)", "4",
            "Сколько запросов разрешить на старте до включения ограничителя.",
            width=120)
        self.retries_entry = self._entry_row(
            body, "Повторов при ошибке", "3",
            "Сколько раз повторять запрос при сетевой ошибке.", width=120)
        self.adaptive_var = tk.BooleanVar(value=True)
        self._switch_row(
            body, "Адаптивная скорость (AIMD)", self.adaptive_var,
            "ВКЛ: скорость сама снижается при ограничениях сайта и постепенно "
            "восстанавливается. Рекомендуется держать включённым.")
        row = self._row(body)
        self._label(row, "Транспорт", 300,
                    "curl: HTTP/2 и маскировка под браузер (быстрее, рекомендуется).\n"
                    "requests: обычный HTTP/1.1.")
        self.transport_var = tk.StringVar(value="curl")
        ctk.CTkOptionMenu(row, variable=self.transport_var, width=150, height=32,
                          values=["curl", "requests"], fg_color="#eef1f6",
                          button_color="#dde5f1", button_hover_color="#cfd9ea",
                          text_color=PALETTE["text"]).pack(side="left")
        self.impersonate_entry = self._entry_row(
            body, "Профиль браузера для curl", "chrome",
            "Под какой браузер маскироваться: chrome, firefox, safari, edge…",
            width=160)
        self.section_frames["sec_speed"] = body.master

    def _apply_speed_preset(self, name: str):
        preset = SPEED_PRESETS[name]
        entries = {
            "max_rps": self.max_rps_entry,
            "min_rps": self.min_rps_entry,
            "parallel": self.parallel_entry,
            "burst": self.burst_entry,
        }
        for key, entry in entries.items():
            entry.delete(0, "end")
            entry.insert(0, str(preset[key]))
        if not hasattr(self, "adaptive_var"):
            self.adaptive_var = tk.BooleanVar(value=True)
        self.adaptive_var.set(preset["adaptive"])
        for preset_name, button in self.preset_buttons.items():
            if preset_name == name:
                button.configure(fg_color=PALETTE["accent"], text_color="#ffffff",
                                 hover_color=PALETTE["accent_hover"])
            else:
                button.configure(fg_color="#eef1f6", text_color=PALETTE["text"],
                                 hover_color="#e2e8f0")
        if hasattr(self, "preset_note"):
            self.preset_note.configure(text=f"Шаблон «{name}»: " + preset["hint"])

    def _card_limits(self, parent):
        body = self._card(parent, "Лимиты и объём",
                          "Ограничения, влияющие на полноту и размер дампа.")
        self.persons_limit_entry = self._entry_row(
            body, "Профилей персон на тайтл (0 — все)", "0",
            "Сколько персон из титров докачивать подробно. 0 — все (больше "
            "данных и запросов).", width=120, label_width=340)
        self.gallery_pages_entry = self._entry_row(
            body, "Страниц на тип изображений", "1",
            "Сколько страниц галереи собирать на каждый тип (0 — все).",
            width=120, label_width=340)
        self.reviews_limit_entry = self._entry_row(
            body, "Рецензий на тайтл", "20",
            "Максимум рецензий на один тайтл (0 — не собирать).",
            width=120, label_width=340)
        self.gql_rps_entry = self._entry_row(
            body, "Лимит GraphQL-запросов/с (0 — без лимита)", "0",
            "Ограничение скорости для GraphQL (факты, фильмографии). "
            "0 — не ограничивать.", width=120, label_width=340)
        self.person_cache_ttl_entry = self._entry_row(
            body, "Срок годности кэша персон, дней", "30",
            "Через сколько дней повторно обновлять профиль персоны. "
            "0 — кэш не устаревает.", width=120, label_width=340)
        self.person_cache_path_entry = self._entry_row(
            body, "Файл кэша персон", "person_cache.jsonl",
            "Где хранить уже скачанные профили персон, чтобы не качать их "
            "повторно в других тайтлах.", width=320, label_width=340)
        self.person_cache_var = tk.BooleanVar(value=True)
        self._switch_row(body, "Использовать кэш профилей персон",
                         self.person_cache_var,
                         "Сильно ускоряет сбор: одна и та же персона не "
                         "скачивается заново.")
        self.filmography_full_var = tk.BooleanVar(value=False)
        self._switch_row(body, "Полная фильмография персон",
                         self.filmography_full_var,
                         "ВКЛ: у каждой персоны собирается вся фильмография "
                         "(много запросов). ВЫКЛ: только основное.")
        self.filmography_pages_entry = self._entry_row(
            body, "Страниц на роль (0 — все)", "0",
            "Ограничение глубины фильмографии при включённой полной выгрузке.",
            width=120, label_width=340)
        self.section_frames["sec_limits"] = body.master

    # ------------------------------------------------------------ поведение меню
    def _toggle_sidebar(self):
        if self.sidebar_visible:
            self.sidebar.grid_remove()
        else:
            self.sidebar.grid()
        self.sidebar_visible = not self.sidebar_visible

    def _toggle_status(self):
        if self.status_visible:
            self.status_drawer.grid_remove()
        else:
            self.status_drawer.grid()
        self.status_visible = not self.status_visible

    def _scroll_to(self, key: str):
        frame = self.section_frames.get(key)
        if frame is None:
            return
        self.update_idletasks()
        try:
            canvas = self.settings_scroll._parent_canvas  # noqa: SLF001
            inner = getattr(self.settings_scroll, "_parent_frame", None)
            total = max(1, inner.winfo_height() if inner else
                        self.settings_scroll.winfo_reqheight())
            fraction = min(1.0, max(0.0, frame.winfo_y() / total))
            canvas.yview_moveto(fraction)
        except Exception:  # noqa: BLE001
            pass

    def _on_source_change(self):
        key = SOURCE_LABEL_TO_KEY.get(self.source_var.get(), "db")
        for name, frame in self.title_source_frames.items():
            if name == key:
                frame.pack(fill="x")
            else:
                frame.pack_forget()

    # ------------------------------------------------------------ диалоги выбора
    def _pick_ids_file(self):
        path = filedialog.askopenfilename()
        if path:
            self.ids_file_entry.delete(0, "end")
            self.ids_file_entry.insert(0, path)

    def _pick_catalog_db(self):
        path = filedialog.askopenfilename(
            filetypes=[("SQLite", "*.sqlite3 *.db"), ("Все файлы", "*.*")])
        if path:
            self.catalog_db_entry.delete(0, "end")
            self.catalog_db_entry.insert(0, path)

    @staticmethod
    def _number(entry, default, cast=float):
        try:
            return cast(entry.get().strip())
        except Exception:  # noqa: BLE001
            return default

    # ------------------------------------------------------------ получение ID
    def _resolve_source_ids(self, params: dict, client) -> list[int]:
        mode = params["mode"]
        if mode == "manual":
            return parse_ids(params["ids"])
        if mode == "file":
            return ids_from_file(params["file"])
        if mode == "db":
            return ids_from_db(params["db"], params["limit"], params["offset"])
        if mode == "search":
            return [r["kp_id"] for r in search_titles(params["query"],
                                                      client=client)]
        if mode == "list":
            return [r["kp_id"] for r in fetch_list(params["list"], client=client)]
        if mode == "catalog":
            genres = [g.strip() for g in params["genres"].split(",") if g.strip()]
            year_from = params["year_from"].strip()
            year_to = params["year_to"].strip()
            found = fetch_catalog(
                genres=genres or None,
                country=params["country"].strip() or None,
                year_from=int(year_from) if year_from.isdigit() else None,
                year_to=int(year_to) if year_to.isdigit() else None,
                limit=params["cat_limit"], client=client)
            return [r["kp_id"] for r in found]
        if mode == "random":
            count = params["random"]
            db = params["db"] if Path(params["db"]).exists() else _default_catalog_db()
            if Path(db).exists():
                return random_ids_from_db(db, count)
            pool = fetch_list("top250", client=client)
            return [r["kp_id"] for r in _random.sample(pool, min(count, len(pool)))]
        return []

    def _collect_source_params(self) -> dict:
        return {
            "mode": SOURCE_LABEL_TO_KEY.get(self.source_var.get(), "db"),
            "ids": self.manual_ids_entry.get(),
            "file": self.ids_file_entry.get(),
            "db": self.catalog_db_entry.get() or _default_catalog_db(),
            "limit": int(self._number(self.db_limit_entry, 100, int)),
            "offset": int(self._number(self.db_offset_entry, 0, int)),
            "query": self.search_query_entry.get(),
            "list": self.list_var.get(),
            "genres": self.catalog_genres_entry.get(),
            "country": self.catalog_country_entry.get(),
            "year_from": self.catalog_year_from_entry.get(),
            "year_to": self.catalog_year_to_entry.get(),
            "cat_limit": int(self._number(self.catalog_limit_entry, 100, int)),
            "random": int(self._number(self.random_count_entry, 10, int)),
        }

    def _collect_run_settings(self, sections: set, output: Path) -> dict:
        return {
            "sections": sections,
            "out": output,
            "max_rps": self._number(self.max_rps_entry, 8.0),
            "min_rps": self._number(self.min_rps_entry, 2.0),
            "adaptive": bool(self.adaptive_var.get()),
            "parallel": int(self._number(self.parallel_entry, 8, int)),
            "burst": int(self._number(self.burst_entry, 4, int)),
            "retries": int(self._number(self.retries_entry, 3, int)),
            "transport": self.transport_var.get(),
            "impersonate": self.impersonate_entry.get().strip() or "chrome",
            "persons_limit": int(self._number(self.persons_limit_entry, 0, int)),
            "gallery_pages": int(self._number(self.gallery_pages_entry, 1, int)),
            "reviews_limit": int(self._number(self.reviews_limit_entry, 20, int)),
            "gql_rps": self._number(self.gql_rps_entry, 0.0),
            "filmography_full": bool(self.filmography_full_var.get()),
            "filmography_pages": int(self._number(self.filmography_pages_entry, 0, int)),
            "person_cache_path": self.person_cache_path_entry.get().strip()
                                 or "person_cache.jsonl",
            "person_cache_ttl": self._number(self.person_cache_ttl_entry, 30.0),
            "person_cache_enabled": bool(self.person_cache_var.get()),
            "shard_lines": int(self._number(self.shard_lines_entry, 0, int)),
            "compress": bool(self.gzip_var.get()),
            "compresslevel": int(self._number(self.gzip_level_entry, 6, int)),
            "overwrite": bool(self.overwrite_var.get()),
        }

    # ------------------------------------------------------------ запуск
    def _start(self):
        if self.is_running:
            return
        sections = {key for key, var in self.section_vars.items() if var.get()}
        if not sections and not messagebox.askyesno(
                "Разделы данных",
                "Ни один раздел не выбран — собрать только карточки тайтлов?"):
            return
        output = Path(self.output_path_entry.get().strip() or "dump/kinopoisk.jsonl")
        source_params = self._collect_source_params()
        settings = self._collect_run_settings(sections, output)

        self.is_running = True
        self.stop_event.clear()
        self.active_rows.clear()
        self.finished_count = self.error_count = self.total_count = 0
        self.started_at = time.monotonic()
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.start_button.configure(state="disabled", fg_color="#9db8ea")
        self.stop_button.configure(state="normal")
        self.counter_label.configure(text="получаю список тайтлов…")
        self.status_pill.configure(text="работа", fg_color="#e0ecff",
                                   text_color=PALETTE["accent"])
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
                overwrite=settings["overwrite"],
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
        try:
            while True:
                kind, payload = self.message_queue.get_nowait()
                if kind == "status":
                    self._on_status(*payload)
                elif kind == "total":
                    self.total_count = payload
                    self.progress.set(0)
                elif kind == "log":
                    self._append_log(payload)
                elif kind == "finish":
                    self._finish()
        except queue.Empty:
            pass
        if self.is_running:
            self._refresh_counter()
        self._drain_job = self.after(100, self._drain_queue)

    def _on_status(self, kp_id, stage, title):
        if stage == "готово":
            if kp_id in self.active_rows:
                self.tree.item(self.active_rows.pop(kp_id), tags=("done",))
            self.finished_count += 1
        elif stage == "ошибка":
            if kp_id in self.active_rows:
                self.tree.delete(self.active_rows.pop(kp_id))
            else:
                self.tree.insert("", "end", values=(kp_id, "—", "ошибка"),
                                 tags=("error",))
            self.error_count += 1
        else:
            if kp_id not in self.active_rows:
                self.active_rows[kp_id] = self.tree.insert(
                    "", "end", values=(kp_id, title or "—", stage))
            else:
                current = self.tree.item(self.active_rows[kp_id], "values")
                self.tree.item(self.active_rows[kp_id],
                               values=(kp_id, title or current[1], stage))
            self.tree.see(self.active_rows[kp_id])
        self._refresh_counter()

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
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _finish(self):
        self.is_running = False
        self.start_button.configure(state="normal", fg_color=PALETTE["accent"])
        self.stop_button.configure(state="disabled")
        self.drawer_subtitle.configure(text="готово")
        self.status_pill.configure(text="готов", fg_color="#eef1f6",
                                   text_color=PALETTE["muted"])
        self._refresh_counter()

    # ------------------------------------------------------------ диалог экспорта
    def _dialog_export(self):
        try:
            from export import FORMATS, run_export
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Экспорт", f"export.py недоступен: {exc}")
            return
        window = ctk.CTkToplevel(self)
        window.title("Экспорт JSONL в формат")
        window.geometry("660x340")
        window.configure(fg_color=PALETTE["bg"])
        window.transient(self)
        body = ctk.CTkFrame(window, corner_radius=14, fg_color=PALETTE["card"])
        body.pack(fill="both", expand=True, padx=14, pady=14)

        row_format = self._row(body)
        self._label(row_format, "Формат", 220,
                    "sqlite, sql, csv, xlsx, json, ndjson или parquet.")
        format_var = tk.StringVar(value="sqlite")
        ctk.CTkOptionMenu(row_format, variable=format_var, width=240, height=32,
                          values=list(FORMATS), fg_color="#eef1f6",
                          button_color="#dde5f1", button_hover_color="#cfd9ea",
                          text_color=PALETTE["text"]).pack(side="left")
        input_entry = self._entry_row(
            body, "Вход (файл/папка/маска)", "dump/*.jsonl*",
            "Что конвертировать: файл, папку или маску.", width=360, label_width=220)
        output_entry = self._entry_row(
            body, "Файл/папка вывода", "dump/export",
            "Куда сохранить результат.", width=360, label_width=220)
        limit_entry = self._entry_row(
            body, "Лимит записей (0 — все)", "0",
            "Сколько записей включить в экспорт.", width=120, label_width=220)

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

        ctk.CTkButton(body, text="Экспортировать", width=160, height=38,
                      corner_radius=10, fg_color=PALETTE["accent"],
                      hover_color=PALETTE["accent_hover"],
                      font=ctk.CTkFont(size=13, weight="bold"),
                      command=do_export).pack(anchor="e", pady=(12, 0))

    # ------------------------------------------------------------ внешние ID
    def _dialog_external_ids(self):
        window = ctk.CTkToplevel(self)
        window.title("Внешние ID (IMDb/TMDB) через Wikidata")
        window.geometry("660x260")
        window.configure(fg_color=PALETTE["bg"])
        window.transient(self)
        body = ctk.CTkFrame(window, corner_radius=14, fg_color=PALETTE["card"])
        body.pack(fill="both", expand=True, padx=14, pady=14)
        source_entry = self._entry_row(
            body, "kp_id или файл JSONL", "",
            "Перечислите kp_id через запятую либо укажите путь к файлу.",
            width=360, label_width=220)
        output_entry = self._entry_row(
            body, "Файл вывода", "external_ids.jsonl",
            "Куда сохранить соответствия IMDb/TMDB.", width=300, label_width=220)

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

        ctk.CTkButton(body, text="Получить", width=140, height=38,
                      corner_radius=10, fg_color=PALETTE["accent"],
                      hover_color=PALETTE["accent_hover"],
                      font=ctk.CTkFont(size=13, weight="bold"),
                      command=do_fetch).pack(anchor="e", pady=(12, 0))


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
