#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-Parser-Kinopoisk-Dump — графический интерфейс на PySide6 (Qt).

Запуск:  python gui.py   (или  python kinopoisk_dump.py --gui)

Светлый адаптивный интерфейс: список тайтлов, разделы/поля данных, скорость,
вывод. Внизу — управление и сворачиваемая панель статуса (активные тайтлы,
прогресс и лог).

Зависимость: PySide6 (только для GUI).
"""
from __future__ import annotations

import json
import queue
import random as _random
import sys
import threading
import time
from pathlib import Path

try:
    from PySide6.QtCore import QPoint, QPointF, QRect, QSize, Qt, QTimer
    from PySide6.QtGui import QColor, QIcon, QPainter, QPolygonF, QTextCursor
    from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox,
                                   QComboBox, QDialog, QFileDialog, QFrame,
                                   QGridLayout, QHBoxLayout, QHeaderView, QLabel,
                                   QLayout, QLineEdit, QMainWindow, QMessageBox,
                                   QPlainTextEdit, QProgressBar, QPushButton,
                                   QRadioButton, QScrollArea, QSizePolicy,
                                   QSplitter, QTableWidget, QTableWidgetItem,
                                   QToolButton, QTreeWidget, QTreeWidgetItem,
                                   QVBoxLayout, QWidget)
except Exception as exc:  # noqa: BLE001
    raise SystemExit("Нужен пакет PySide6. Установите: pip install PySide6\n"
                     f"({exc})")

from rpkd.base import (DEFAULT_SPEED_PRESET, SECTION_HINTS, SECTION_TITLES,
                       SPEED_PRESETS)
from rpkd.cli import run
from rpkd.client import HtmlClient
from rpkd.modes import (fetch_catalog, fetch_external_ids, fetch_list,
                        random_ids_from_db, search_titles)
from rpkd.record import ALL_SECTIONS, ids_from_db, ids_from_file, parse_ids


# --------------------------------------------------------------------- вид
QSS = """
* { font-family: 'Segoe UI'; font-size: 13px; color: #0f172a; }
QWidget#root { background: #eef1f6; }
QLabel#h1 { font-size: 19px; font-weight: 600; }
QLabel#sub { color: #64748b; font-size: 12px; }
QLabel#hint { color: #64748b; font-size: 12px; }
QLabel#cardtitle { font-size: 15px; font-weight: 600; }
QFrame#card { background: #ffffff; border: 1px solid #dde3ec; border-radius: 12px; }
QFrame#topbar { background: #ffffff; border-bottom: 1px solid #dde3ec; }
QFrame#actionbar { background: #ffffff; border: 1px solid #dde3ec; border-radius: 12px; }
QLineEdit, QComboBox {
    border: 1px solid #dde3ec; border-radius: 8px;
    padding: 4px 8px; min-height: 24px;
}
QLineEdit { background: #f3f6fb; }
QComboBox { background: #ffffff; }
QLineEdit:focus, QComboBox:focus { border: 1px solid #2563eb; }
QComboBox:hover { border: 1px solid #b9c4d6; }
QComboBox::drop-down { border: none; width: 26px; }
QComboBox::down-arrow { image: none; width: 0; height: 0; }
QComboBox { padding-right: 26px; }
QComboBox QAbstractItemView { border: 1px solid #dde3ec; background: #ffffff;
    selection-background-color: #e8f0fe; selection-color: #0f172a; outline: none; }
QPushButton {
    background: #eef1f6; border: 1px solid #dde3ec; border-radius: 8px;
    padding: 6px 12px;
}
QPushButton:hover { background: #e2e8f0; }
QPushButton:disabled { color: #94a3b8; }
QPushButton#primary { background: #2563eb; color: #ffffff; border: none;
    font-weight: 600; padding: 7px 16px; }
QPushButton#primary:hover { background: #1d4ed8; }
QPushButton#primary:disabled { background: #9db8ea; }
QPushButton#ghost { background: transparent; border: none; padding: 4px 8px; }
QPushButton#ghost:hover { background: #f1f5fb; }
QCheckBox { spacing: 8px; }
QRadioButton { spacing: 8px; }
QProgressBar { background: #dbe3ef; border: none; border-radius: 6px;
    height: 12px; text-align: center; }
QProgressBar::chunk { background: #2563eb; border-radius: 6px; }
QScrollArea { border: none; }
QScrollBar:vertical { background: transparent; width: 12px; margin: 2px; }
QScrollBar::handle:vertical { background: #c3ccdb; border-radius: 5px;
    min-height: 32px; }
QScrollBar::handle:vertical:hover { background: #9fb0c9; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; background: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QTableWidget { border: 1px solid #e3e8f0; border-radius: 8px; gridline-color: #eef2f8;
    selection-background-color: #e8f0fe; selection-color: #0f172a; }
QTreeWidget { border: 1px solid #e3e8f0; border-radius: 8px; background: #ffffff;
    selection-background-color: #e8f0fe; selection-color: #0f172a; }
QTreeWidget::item { padding: 2px 4px; }
QTreeView::branch { background: transparent; }
QSplitter::handle { background: #cfd9ea; }
QSplitter::handle:hover { background: #9fb0c9; }
QHeaderView::section { background: #eef2f8; border: none; padding: 6px;
    color: #64748b; font-weight: 600; }
QPlainTextEdit { background: #f7f9fc; border: 1px solid #e3e8f0;
    border-radius: 8px; color: #475569; }
"""

ACCENT = "#2563eb"
OK = "#16a34a"
DANGER = "#dc2626"
MUTED = "#64748b"

LABEL_W = 230
LOG_MAX_LINES = 400
ERROR_ROWS_MAX = 120
MAX_ID_SCAN = 20_000_000   # верхняя граница перебора для «первых N»

# Источник списка тайтлов (ключ, заголовок, подсказка).
SOURCE_OPTIONS = [
    ("first", "Первые N существующих ID",
     "Взять первые N существующих тайтлов, пропуская несуществующие ID. "
     "Если файл вывода уже есть — продолжит после последнего ID в нём."),
    ("range", "Диапазон ID",
     "Свой диапазон «от»–«до». Для полного прохода укажите большой диапазон."),
    ("custom", "Свой список (вручную или файл)",
     "Перечислите kp_id через запятую или укажите файл (txt / JSONL)."),
    ("search", "Поиск по сайту",
     "Найти тайтлы по названию и собрать их."),
    ("collection", "Подборка Кинопоиска",
     "Готовые подборки: Top-250, популярное, сериалы."),
    ("catalog_filter", "Каталог с фильтрами",
     "Отбор по жанру, стране и годам."),
    ("random", "Случайные тайтлы",
     "Несколько случайных тайтлов из Top-250."),
    ("db", "Из своей базы SQLite (если есть)",
     "Только для случая, когда у вас уже есть база каталога со списком kp_id."),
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
DATA_MODES = [
    ("full", "Полный (все данные)",
     "Карточка и все разделы по каждому тайтлу."),
    ("ids", "Только kp_id (без загрузки страниц)",
     "Быстро: сохраняются только идентификаторы, без запросов к страницам."),
    ("title", "Только название и год",
     "Один запрос на тайтл; сохраняются название и год."),
    ("desc", "Только описание",
     "Один запрос на тайтл; сохраняется описание."),
    ("custom", "Свой набор (разделы и поля)",
     "Выбрать разделы и поля карточки вручную."),
]
# Поля карточки фильма (ключ, подпись).
FILM_FIELD_OPTIONS = [
    ("title_ru", "Название"),
    ("title_original", "Оригинальное название"),
    ("year", "Год"),
    ("description", "Описание"),
    ("short_description", "Краткое описание"),
    ("slogan", "Слоган"),
    ("genres_json", "Жанры"),
    ("countries_json", "Страны"),
    ("duration_minutes", "Длительность"),
    ("age_rating", "Возрастной рейтинг"),
    ("mpaa_rating", "Рейтинг MPAA"),
    ("rating_kp", "Рейтинг Кинопоиска"),
    ("rating_imdb", "Рейтинг IMDb"),
    ("premiere_ru", "Премьера в РФ"),
    ("studios_json", "Студии"),
    ("box_office_json", "Сборы и бюджет"),
    ("poster_url", "Постер"),
    ("backdrop_url", "Фоновое изображение"),
    ("top250_rank", "Место в Top-250"),
]
# Какие ключи записи принадлежат какому разделу (для «своего набора»).
SECTION_KEYS = {
    "staff": ["credits"],
    "facts": ["facts"],
    "seasons": ["seasons", "episodes"],
    "similar": ["similar"],
    "relations": ["similar"],
    "videos": ["videos"],
    "awards": ["awards"],
    "reviews": ["reviews"],
    "keywords": ["keywords"],
    "gallery": ["gallery"],
    "stills": ["images"],
    "persons": ["persons"],
    "watch": ["watch"],
    "studios": [],
    "box_office": [],
}
ALL_SECTION_KEYS = {k for keys in SECTION_KEYS.values() for k in keys}
FORMAT_HINTS = {
    "sqlite": "Одна база SQLite с таблицами.",
    "sql": "SQL-дамп (CREATE + INSERT).",
    "csv": "CSV по папкам.",
    "xlsx": "Excel-книга.",
    "json": "Один JSON-массив.",
    "ndjson": "JSON-строки (по одной на запись).",
    "parquet": "Parquet (колоночный формат).",
}
EXPORT_SUFFIX = {
    "sqlite": ".sqlite3", "sql": ".sql", "json": ".json", "ndjson": ".ndjson",
    "xlsx": ".xlsx", "csv": "", "parquet": "",
}


# ------------------------------------------------------------------ утилиты
class FlowLayout(QLayout):
    """Раскладка «потоком»: элементы заполняют всю ширину и переносятся."""

    def __init__(self, parent=None, spacing: int = 8):
        super().__init__(parent)
        self._items: list = []
        self.setSpacing(spacing)

    def addItem(self, item):  # noqa: N802
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientations(0)

    def hasHeightForWidth(self):  # noqa: N802
        return True

    def heightForWidth(self, width):  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):  # noqa: N802
        return self.minimumSize()

    def minimumSize(self):  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _do_layout(self, rect, test_only):
        x = rect.x()
        y = rect.y()
        line_height = 0
        for item in self._items:
            widget = item.widget()
            if widget is None:
                continue
            space = self.spacing()
            next_x = x + widget.sizeHint().width() + space
            if next_x - space > rect.right() and line_height > 0:
                x = rect.x()
                y += line_height + space
                next_x = x + widget.sizeHint().width() + space
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), widget.sizeHint()))
            x = next_x
            line_height = max(line_height, widget.sizeHint().height())
        return y + line_height - rect.y()


class OptionCombo(QComboBox):
    """Выпадающий список с подсказкой на каждый вариант."""

    def __init__(self, options):
        super().__init__()
        self._options = options
        for value, title, _hint in options:
            self.addItem(title, userData=value)
        self.setMinimumWidth(260)

    def value(self) -> str:
        return self.currentData()

    def wheelEvent(self, event):  # noqa: N802
        # Колесо никогда не меняет значение списка — событие уходит родителю.
        event.ignore()

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#64748b"))
        cx = self.width() - 15
        cy = self.height() / 2
        painter.drawPolygon(QPolygonF([
            QPointF(cx - 5, cy - 2), QPointF(cx + 5, cy - 2),
            QPointF(cx, cy + 4)]))

    def hint(self) -> str:
        value = self.currentData()
        for opt_value, _title, hint in self._options:
            if opt_value == value:
                return hint
        return ""


class _StreamToQueue:
    def __init__(self, msg_queue: queue.Queue):
        self.msg_queue = msg_queue

    def write(self, text: str) -> int:
        if text:
            self.msg_queue.put(("log", text))
        return len(text)

    def flush(self) -> None:
        pass


def make_transform(keep_fields, keep_sections=None):
    """Оставляет выбранные поля карточки и разделы записи."""
    keys = set(keep_fields)
    drop: set[str] = set()
    if keep_sections is not None:
        allowed: set[str] = set()
        for section in keep_sections:
            allowed.update(SECTION_KEYS.get(section, []))
        drop = ALL_SECTION_KEYS - allowed

    def transform(record: dict) -> dict:
        film = record.get("film")
        if isinstance(film, dict):
            record["film"] = {k: v for k, v in film.items() if k in keys}
        for key in drop:
            record.pop(key, None)
        return record
    return transform


# -------------------------------------------------------------------- окно
class ParserApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("R-Parser-Kinopoisk-Dump")
        icon_path = Path(__file__).resolve().parent / "assets" / "icon.png"
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(1120, 820)
        self.setMinimumSize(900, 620)

        self.message_queue: queue.Queue = queue.Queue()
        self.active_items: dict[int, QTreeWidgetItem] = {}
        self.stage_items: dict[int, dict] = {}
        self.done_stages: dict[int, set] = {}
        self.current_stage: dict[int, str | None] = {}
        self.error_items: list = []
        self.expected_stages: list[str] = []
        self.finished_count = 0
        self.error_count = 0
        self.total_count = 0
        self.is_running = False
        self.stop_event = threading.Event()
        self.started_at = 0.0
        self._last_counter = 0.0
        self._log_lines: list[str] = []
        self._run_token = 0
        self._stats_text = ""

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        layout.addWidget(self._build_toolbar())

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(12, 10, 12, 8)
        body_layout.setSpacing(8)

        self.splitter = QSplitter(Qt.Vertical)
        self.splitter.setHandleWidth(10)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self._build_settings())
        self.splitter.addWidget(self._build_status())
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([620, 200])
        body_layout.addWidget(self.splitter, 1)
        layout.addWidget(body, 1)
        layout.addWidget(self._build_actionbar())

        self._set_source("first")
        self._on_data_mode()
        self._on_gzip_change()
        self._on_impersonate_change()
        self._apply_speed_preset(DEFAULT_SPEED_PRESET)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._drain)
        self.timer.start(80)

    # ------------------------------------------------------ верхняя панель
    def _build_toolbar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("topbar")
        bar.setFixedHeight(56)
        row = QHBoxLayout(bar)
        row.setContentsMargins(16, 8, 16, 8)
        title = QLabel("R·Parser - Kinopoisk Dump")
        title.setObjectName("h1")
        row.addWidget(title)
        row.addStretch(1)
        for text, command in (("Внешние ID", self._dialog_external_ids),
                              ("Экспорт", self._dialog_export)):
            button = QPushButton(text)
            button.clicked.connect(command)
            row.addWidget(button)
        return bar

    def _card(self, parent_layout, title: str, subtitle: str = "") -> QVBoxLayout:
        card = QFrame()
        card.setObjectName("card")
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        outer = QVBoxLayout(card)
        outer.setContentsMargins(16, 14, 16, 16)
        outer.setSpacing(6)
        title_label = QLabel(title)
        title_label.setObjectName("cardtitle")
        outer.addWidget(title_label)
        if subtitle:
            sub = QLabel(subtitle)
            sub.setObjectName("sub")
            sub.setWordWrap(True)
            outer.addWidget(sub)
        body = QVBoxLayout()
        body.setSpacing(4)
        outer.addLayout(body)
        parent_layout.addWidget(card)
        return body

    def _field(self, layout, label: str, hint: str = "", default: str = "",
               width: int = 150) -> QLineEdit:
        row = QHBoxLayout()
        name = QLabel(label)
        name.setFixedWidth(LABEL_W)
        row.addWidget(name)
        entry = QLineEdit(default)
        entry.setFixedWidth(width)
        row.addWidget(entry)
        if hint:
            hint_label = QLabel(hint)
            hint_label.setObjectName("hint")
            hint_label.setWordWrap(True)
            row.addWidget(hint_label, 1)
        else:
            row.addStretch(1)
        layout.addLayout(row)
        return entry

    def _path_field(self, layout, label: str, kind: str = "file",
                    hint: str = "", width: int = 360) -> QLineEdit:
        """Поле пути с кнопкой «Обзор…» справа от него."""
        row = QHBoxLayout()
        name = QLabel(label)
        name.setFixedWidth(LABEL_W)
        row.addWidget(name)
        entry = QLineEdit()
        entry.setMinimumWidth(width)
        row.addWidget(entry, 1)
        button = QPushButton("Обзор…")
        button.setFixedWidth(90)
        button.clicked.connect(lambda: self._browse_into(entry, kind))
        row.addWidget(button)
        if hint:
            hint_label = QLabel(hint)
            hint_label.setObjectName("hint")
            row.addWidget(hint_label)
        layout.addLayout(row)
        return entry

    def _combo(self, layout, label: str, options, on_change=None) -> OptionCombo:
        row = QHBoxLayout()
        name = QLabel(label)
        name.setFixedWidth(LABEL_W)
        row.addWidget(name)
        combo = OptionCombo(options)
        row.addWidget(combo)
        hint_label = QLabel(combo.hint())
        hint_label.setObjectName("hint")
        hint_label.setWordWrap(True)
        row.addWidget(hint_label, 1)

        def changed():
            hint_label.setText(combo.hint())
            if on_change is not None:
                on_change()

        combo.currentIndexChanged.connect(lambda _i: changed())
        layout.addLayout(row)
        return combo

    def _check(self, layout, label: str, hint: str = "", checked: bool = True,
               width: int = LABEL_W) -> QCheckBox:
        row = QHBoxLayout()
        box = QCheckBox(label)
        box.setChecked(checked)
        box.setFixedWidth(width)
        if hint:
            box.setToolTip(hint)
        row.addWidget(box)
        if hint:
            hint_label = QLabel(hint)
            hint_label.setObjectName("hint")
            hint_label.setWordWrap(True)
            row.addWidget(hint_label, 1)
        else:
            row.addStretch(1)
        layout.addLayout(row)
        return box

    # ------------------------------------------------------ правая часть
    def _build_settings(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        scroll.setWidget(inner)
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(2, 2, 8, 2)
        layout.setSpacing(12)
        layout.setAlignment(Qt.AlignTop)
        self._card_collect(layout)
        self._card_data(layout)
        self._card_speed(layout)
        self._card_output(layout)
        self._card_advanced(layout)
        return scroll

    # ---- 1. какие тайтлы ----
    def _card_collect(self, layout):
        body = self._card(
            layout, "Какие тайтлы собирать",
            "Задаётся только список kp_id. Все данные о тайтлах берутся с сайта "
            "Кинопоиска.")
        self.source_combo = self._combo(body, "Список тайтлов", SOURCE_OPTIONS,
                                        on_change=self._on_source)
        self.source_holder = QWidget()
        holder_layout = QVBoxLayout(self.source_holder)
        holder_layout.setContentsMargins(0, 4, 0, 0)
        holder_layout.setSpacing(4)
        body.addWidget(self.source_holder)
        self.skip_not_found_box = self._check(
            body, "Пропускать ненайденные",
            "Не записывать ID, для которых нет тайтла.", True)
        self._source_current: QWidget | None = None

    def _clear_layout(self, layout):
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())

    def _on_source(self):
        layout = self.source_holder.layout()
        self._clear_layout(layout)
        key = self.source_combo.value()
        builder = {
            "first": self._source_first,
            "range": self._source_range,
            "custom": self._source_custom,
            "search": self._source_search,
            "collection": self._source_collection,
            "catalog_filter": self._source_catalog,
            "random": self._source_random,
            "db": self._source_db,
        }.get(key)
        if builder is not None:
            builder(layout)

    def _source_first(self, layout):
        self.first_count_entry = self._field(
            layout, "Сколько первых", "Сколько существующих тайтлов собрать.",
            "", width=120)
        self.first_count_entry.setPlaceholderText("напр. 100")

    def _source_range(self, layout):
        row = QHBoxLayout()
        label = QLabel("Диапазон kp_id")
        label.setFixedWidth(LABEL_W)
        row.addWidget(label)
        self.range_from_entry = QLineEdit()
        self.range_from_entry.setPlaceholderText("от 1")
        self.range_from_entry.setFixedWidth(140)
        row.addWidget(self.range_from_entry)
        row.addWidget(QLabel("—"))
        self.range_to_entry = QLineEdit()
        self.range_to_entry.setPlaceholderText("до, напр. 100")
        self.range_to_entry.setFixedWidth(140)
        row.addWidget(self.range_to_entry)
        hint = QLabel("Для теста укажите 1–100; для всего каталога — большой "
                      "диапазон. Ненайденные ID помечаются как not_found.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        row.addWidget(hint, 1)
        layout.addLayout(row)

    def _source_custom(self, layout):
        self.manual_ids_entry = self._field(
            layout, "kp_id через запятую", "Например: 301, 435, 1448.", "")
        self.ids_file_entry = self._path_field(
            layout, "…или файл со списком", kind="file",
            hint="txt (по одному kp_id в строке) или JSONL.", width=360)

    def _source_search(self, layout):
        self.search_query_entry = self._field(layout, "Поисковый запрос",
                                              "Например: матрица.", "")

    def _source_collection(self, layout):
        self.collection_combo = self._combo(layout, "Подборка",
                                            COLLECTION_OPTIONS)

    def _source_catalog(self, layout):
        self.catalog_genres_entry = self._field(
            layout, "Жанры", "id или названия через запятую.", "", width=280)
        self.catalog_country_entry = self._field(
            layout, "Страна", "Название или id страны.", "", width=200)
        self.catalog_year_row = None
        self.catalog_year_from_entry = self._field(
            layout, "Год от", "Пусто — без ограничения.", "", width=90)
        self.catalog_year_to_entry = self._field(
            layout, "Год до", "Пусто — без ограничения.", "", width=90)
        self.catalog_limit_entry = self._field(
            layout, "Сколько результатов", "Ограничение выдачи.", "100")

    def _source_random(self, layout):
        self.random_count_entry = self._field(layout, "Сколько случайных",
                                              "Из Top-250.", "10", width=90)

    def _source_db(self, layout):
        self.db_path_entry = self._path_field(
            layout, "База SQLite", kind="file",
            hint="Файл .sqlite3 со списком kp_id (таблица kp_films).", width=360)
        self.db_limit_entry = self._field(layout, "Сколько", "0 — все.", "100",
                                          width=90)
        self.db_offset_entry = self._field(layout, "Смещение", "Пропустить N.",
                                           "0", width=90)

    # ---- 2. данные ----
    def _card_data(self, layout):
        body = self._card(
            layout, "Разделы и поля данных",
            "Что сохранять по каждому тайтлу. «Свой набор» — точный выбор "
            "разделов и полей карточки.")
        self.data_mode_combo = self._combo(body, "Что сохранять", DATA_MODES,
                                           on_change=self._on_data_mode)
        self.data_holder = QWidget()
        self.data_holder_layout = QVBoxLayout(self.data_holder)
        self.data_holder_layout.setContentsMargins(0, 4, 0, 0)
        self.data_holder_layout.setSpacing(6)
        body.addWidget(self.data_holder)

    def _on_data_mode(self):
        layout = self.data_holder_layout
        self._clear_layout(layout)
        mode = self.data_mode_combo.value()
        if mode != "custom":
            return
        sections_label = QLabel("Разделы")
        sections_label.setObjectName("cardtitle")
        layout.addWidget(sections_label)
        sections_box = QWidget()
        sections_flow = FlowLayout(sections_box, spacing=10)
        self.section_boxes: dict[str, QCheckBox] = {}
        for key in ALL_SECTIONS:
            box = QCheckBox(SECTION_TITLES.get(key, key))
            box.setChecked(True)
            box.setToolTip(SECTION_HINTS.get(key, ""))
            self.section_boxes[key] = box
            sections_flow.addWidget(box)
        layout.addWidget(sections_box)
        row = QHBoxLayout()
        for text, value in (("Выбрать все", True), ("Снять все", False)):
            button = QPushButton(text)
            button.setFixedWidth(120)
            button.clicked.connect(lambda _c=False, v=value:
                                   [b.setChecked(v)
                                    for b in self.section_boxes.values()])
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)

        fields_label = QLabel("Поля карточки")
        fields_label.setObjectName("cardtitle")
        layout.addWidget(fields_label)
        fields_box = QWidget()
        fields_flow = FlowLayout(fields_box, spacing=10)
        self.field_boxes: dict[str, QCheckBox] = {}
        for key, label in FILM_FIELD_OPTIONS:
            box = QCheckBox(label)
            box.setChecked(True)
            self.field_boxes[key] = box
            fields_flow.addWidget(box)
        layout.addWidget(fields_box)
        row2 = QHBoxLayout()
        for text, value in (("Выбрать все", True), ("Снять все", False)):
            button = QPushButton(text)
            button.setFixedWidth(120)
            button.clicked.connect(lambda _c=False, v=value:
                                   [b.setChecked(v)
                                    for b in self.field_boxes.values()])
            row2.addWidget(button)
        row2.addStretch(1)
        layout.addLayout(row2)

    # ---- 3. скорость ----
    def _card_speed(self, layout):
        body = self._card(layout, "Скорость",
                          "Шаблон подставит значения ниже; их можно поправить.")
        self.speed_combo = self._combo(
            body, "Шаблон",
            [(name, name, preset["hint"].replace("\n", " "))
             for name, preset in SPEED_PRESETS.items()],
            on_change=lambda: self._apply_speed_preset(self.speed_combo.value()))
        self.max_rps_entry = self._field(body, "Потолок запросов/с",
                                         "Верхний предел.", "8", width=100)
        self.min_rps_entry = self._field(body, "Нижний предел",
                                         "Ниже не опускается.", "2", width=100)
        self.parallel_entry = self._field(body, "Одновременных тайтлов",
                                          "Больше — быстрее.", "8", width=100)
        self.burst_entry = self._field(body, "Стартовый разгон",
                                       "Запросов на старте.", "4", width=100)
        self.retries_entry = self._field(body, "Повторов при ошибке",
                                         "Сколько раз повторять.", "3", width=100)
        self.adaptive_box = self._check(
            body, "Адаптивная скорость (AIMD)", "", True, width=LABEL_W)
        self.transport_combo = self._combo(body, "Транспорт", TRANSPORT_OPTIONS)
        self.impersonate_combo = self._combo(body, "Профиль браузера",
                                             IMPERSONATE_OPTIONS,
                                             on_change=self._on_impersonate_change)
        self.impersonate_row = QHBoxLayout()
        imp_name = QLabel("Свой профиль")
        imp_name.setFixedWidth(LABEL_W)
        self.impersonate_custom_entry = QLineEdit()
        self.impersonate_custom_entry.setFixedWidth(200)
        self.impersonate_row.addWidget(imp_name)
        self.impersonate_row.addWidget(self.impersonate_custom_entry)
        self.impersonate_row.addStretch(1)
        body.addLayout(self.impersonate_row)

    def _apply_speed_preset(self, name: str):
        preset = SPEED_PRESETS.get(name)
        if preset is None:
            return
        self.max_rps_entry.setText(str(preset["max_rps"]))
        self.min_rps_entry.setText(str(preset["min_rps"]))
        self.parallel_entry.setText(str(preset["parallel"]))
        self.burst_entry.setText(str(preset["burst"]))
        self.adaptive_box.setChecked(preset["adaptive"])

    def _on_impersonate_change(self):
        custom = self.impersonate_combo.value() == "custom"
        for i in range(self.impersonate_row.count()):
            widget = self.impersonate_row.itemAt(i).widget()
            if widget is not None:
                widget.setVisible(custom)

    # ---- 4. вывод ----
    def _card_output(self, layout):
        body = self._card(layout, "Вывод", "Куда сохранять данные.")
        self.output_dir_entry = self._path_field(
            body, "Папка", kind="dir", hint="", width=360)
        self.output_name_entry = self._field(
            body, "Имя файла", "Например: kinopoisk.jsonl", "", width=280)
        self.shard_lines_entry = self._field(
            body, "Строк в части", "0 — не резать.", "0", width=100)
        self.gzip_box = self._check(body, "Сжимать gzip",
                                    "Добавляет *.gz к имени файла.", False)
        self.gzip_level_row = QHBoxLayout()
        gz_name = QLabel("Уровень gzip (0-9)")
        gz_name.setFixedWidth(LABEL_W)
        self.gzip_level_entry = QLineEdit("6")
        self.gzip_level_entry.setFixedWidth(80)
        self.gzip_level_row.addWidget(gz_name)
        self.gzip_level_row.addWidget(self.gzip_level_entry)
        self.gzip_level_row.addStretch(1)
        body.addLayout(self.gzip_level_row)
        self.gzip_box.stateChanged.connect(lambda _s: self._on_gzip_change())

    def _on_gzip_change(self):
        self._set_layout_visible(self.gzip_level_row, self.gzip_box.isChecked())

    def _set_layout_visible(self, layout, visible: bool):
        for i in range(layout.count()):
            widget = layout.itemAt(i).widget()
            if widget is not None:
                widget.setVisible(visible)

    # ---- 5. дополнительно ----
    def _card_advanced(self, layout):
        body = self._card(layout, "Дополнительно",
                          "Лимиты объёма. По умолчанию всё максимально полно.")
        self.persons_limit_entry = self._field(body, "Профилей персон",
                                               "0 — все.", "0", width=100)
        self.gallery_pages_entry = self._field(body, "Страниц галереи",
                                               "0 — все.", "1", width=100)
        self.reviews_limit_entry = self._field(body, "Рецензий",
                                               "0 — не собирать.", "20", width=100)
        self.gql_rps_entry = self._field(body, "Лимит GraphQL/с",
                                         "0 — без лимита.", "0", width=100)
        self.person_cache_ttl_entry = self._field(body, "Срок кэша персон, дней",
                                                  "0 — не устаревает.", "30",
                                                  width=100)
        self.person_cache_path_entry = self._path_field(
            body, "Файл кэша персон", kind="file", width=280)
        self.person_cache_box = self._check(body, "Кэш персон",
                                            "Ускоряет повторные сборы.", True)
        self.filmography_full_box = self._check(body, "Полная фильмография", "", False)
        self.filmography_pages_entry = self._field(body, "Страниц на роль",
                                                   "0 — все.", "0", width=100)

    # ------------------------------------------------------ статус
    def _build_status(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        self.status_card = card
        outer = QVBoxLayout(card)
        outer.setContentsMargins(16, 8, 16, 12)
        outer.setSpacing(6)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        title = QLabel("Статус тайтлов")
        title.setObjectName("cardtitle")
        header.addWidget(title)
        header.addSpacing(10)
        self.status_subtitle = QLabel("")
        self.status_subtitle.setObjectName("sub")
        header.addWidget(self.status_subtitle)
        header.addStretch(1)
        self.status_toggle = QToolButton()
        self.status_toggle.setText("▾")
        self.status_toggle.setFixedSize(28, 26)
        self.status_toggle.setStyleSheet(
            "QToolButton{border:none;font-size:16px;padding:0;}")
        self.status_toggle.clicked.connect(self._toggle_status)
        header.addWidget(self.status_toggle)
        outer.addLayout(header)

        self.status_body = QWidget()
        body_layout = QVBoxLayout(self.status_body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        # Внутренний разделитель: список тайтлов <-> окно лога (можно тянуть).
        self.status_split = QSplitter(Qt.Vertical)
        self.status_split.setHandleWidth(8)
        self.status_split.setChildrenCollapsible(False)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(
            ["kp_id", "Название / этапы", "Стадия", "Этапы"])
        self.tree.setRootIsDecorated(True)
        self.tree.setIndentation(16)
        self.tree.setUniformRowHeights(True)
        self.tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tree.setSelectionMode(QAbstractItemView.NoSelection)
        header_view = self.tree.header()
        header_view.setSectionResizeMode(0, QHeaderView.Fixed)
        header_view.setSectionResizeMode(1, QHeaderView.Stretch)
        header_view.setSectionResizeMode(2, QHeaderView.Fixed)
        header_view.setSectionResizeMode(3, QHeaderView.Fixed)
        self.tree.setColumnWidth(0, 90)
        self.tree.setColumnWidth(2, 170)
        self.tree.setColumnWidth(3, 80)
        self.tree.setMinimumHeight(80)
        self.status_split.addWidget(self.tree)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumBlockCount(LOG_MAX_LINES)
        self.log_box.setMinimumHeight(46)
        self.status_split.addWidget(self.log_box)

        self.status_split.setStretchFactor(0, 1)
        self.status_split.setStretchFactor(1, 0)
        self.status_split.setSizes([200, 90])
        body_layout.addWidget(self.status_split, 1)
        outer.addWidget(self.status_body, 1)
        return card

    def _toggle_status(self):
        visible = not self.status_body.isVisible()
        self.status_body.setVisible(visible)
        self.status_toggle.setText("▾" if visible else "▸")
        # Свёрнутый статус оставляет только тонкую строку заголовка.
        height = max(200, self.splitter.height())
        if visible:
            self.splitter.setSizes([max(200, height - 280), 280])
        else:
            self.splitter.setSizes([max(200, height - 48), 48])

    # ------------------------------------------------------ нижняя панель
    def _build_actionbar(self) -> QWidget:
        container = QWidget()
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(12, 0, 12, 12)
        bar = QFrame()
        bar.setObjectName("actionbar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(14, 10, 14, 10)
        self.start_button = QPushButton("▶  Старт")
        self.start_button.setObjectName("primary")
        self.start_button.setFixedWidth(130)
        self.start_button.clicked.connect(self._start)
        row.addWidget(self.start_button)
        self.stop_button = QPushButton("■  Стоп")
        self.stop_button.setFixedWidth(110)
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self._stop_run)
        row.addWidget(self.stop_button)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        row.addWidget(self.progress, 1)
        self.counter_label = QLabel("")
        self.counter_label.setMinimumWidth(220)
        self.counter_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self.counter_label)
        container_layout.addWidget(bar)
        return container

    # ------------------------------------------------------ вспомогательное
    def _browse_into(self, entry: QLineEdit, kind: str):
        if kind == "dir":
            path = QFileDialog.getExistingDirectory(self, "Выберите папку")
        else:
            path, _ = QFileDialog.getOpenFileName(self, "Выберите файл")
        if path:
            entry.setText(path)

    @staticmethod
    def _number(entry, default, cast=float):
        try:
            return cast(entry.text().strip())
        except Exception:  # noqa: BLE001
            return default

    def _set_source(self, key: str):
        for i in range(self.source_combo.count()):
            if self.source_combo.itemData(i) == key:
                self.source_combo.setCurrentIndex(i)
                break
        self._on_source()

    def _collect_source_params(self) -> dict:
        key = self.source_combo.value()
        if key == "first":
            return {"mode": "first", "count": self.first_count_entry.text().strip()}
        if key == "range":
            start = self.range_from_entry.text().strip() or "1"
            end = self.range_to_entry.text().strip()
            return {"mode": "range", "start": start, "end": end}
        if key == "custom":
            manual = self.manual_ids_entry.text().strip()
            if manual:
                return {"mode": "manual", "ids": manual}
            return {"mode": "file", "file": self.ids_file_entry.text()}
        if key == "search":
            return {"mode": "search", "query": self.search_query_entry.text()}
        if key == "collection":
            return {"mode": "list", "list": self.collection_combo.value()}
        if key == "catalog_filter":
            return {"mode": "catalog", "genres": self.catalog_genres_entry.text(),
                    "country": self.catalog_country_entry.text(),
                    "year_from": self.catalog_year_from_entry.text(),
                    "year_to": self.catalog_year_to_entry.text(),
                    "cat_limit": int(self._number(self.catalog_limit_entry, 100, int))}
        if key == "random":
            return {"mode": "random",
                    "random": int(self._number(self.random_count_entry, 10, int))}
        if key == "db":
            return {"mode": "db", "db": self.db_path_entry.text(),
                    "limit": int(self._number(self.db_limit_entry, 0, int)),
                    "offset": int(self._number(self.db_offset_entry, 0, int))}
        return {"mode": "range", "start": "1", "end": ""}

    def _validate_source(self, params: dict) -> str | None:
        mode = params.get("mode")
        if mode == "first":
            count = str(params.get("count", "")).strip()
            if not count.isdigit() or int(count) <= 0:
                return "Укажите количество первых ID (например, 100)."
        if mode == "range":
            end = params.get("end", "").strip()
            if not end.isdigit():
                return "Укажите конечный ID (поле «до»)."
            if int(end) < int(params.get("start", "1") or "1"):
                return "Конечный ID меньше начального."
        if mode == "db":
            db = params.get("db", "")
            if not db:
                return "Укажите файл базы SQLite или введите путь вручную."
            if not Path(db).exists():
                return f"Файл базы не найден:\n{db}"
        if mode == "file" and not params.get("file"):
            return "Укажите файл со списком ID или впишите kp_id вручную."
        if mode == "search" and not params.get("query", "").strip():
            return "Введите поисковый запрос."
        return None

    def _data_settings(self) -> tuple[set, bool, object]:
        """Возвращает (sections, ids_only, transform)."""
        mode = self.data_mode_combo.value()
        if mode == "ids":
            return set(), True, None
        if mode == "title":
            return set(), False, make_transform(
                ["title_ru", "title_original", "year", "content_type"],
                keep_sections=set())
        if mode == "desc":
            return set(), False, make_transform(
                ["title_ru", "description", "content_type"],
                keep_sections=set())
        if mode == "custom":
            sections = {k for k, b in self.section_boxes.items() if b.isChecked()}
            fields = {k for k, b in self.field_boxes.items() if b.isChecked()}
            return sections, False, make_transform(fields, keep_sections=sections)
        return set(ALL_SECTIONS), False, None

    def _collect_settings(self, sections: set, output: Path) -> dict:
        impersonate = self.impersonate_combo.value()
        if impersonate == "custom":
            impersonate = self.impersonate_custom_entry.text().strip() or "chrome"
        return {
            "sections": sections, "out": output,
            "ids_only": False,
            "max_rps": self._number(self.max_rps_entry, 8.0),
            "min_rps": self._number(self.min_rps_entry, 2.0),
            "adaptive": self.adaptive_box.isChecked(),
            "parallel": int(self._number(self.parallel_entry, 8, int)),
            "burst": int(self._number(self.burst_entry, 4, int)),
            "retries": int(self._number(self.retries_entry, 3, int)),
            "transport": self.transport_combo.value(),
            "impersonate": impersonate,
            "persons_limit": int(self._number(self.persons_limit_entry, 0, int)),
            "gallery_pages": int(self._number(self.gallery_pages_entry, 1, int)),
            "reviews_limit": int(self._number(self.reviews_limit_entry, 20, int)),
            "gql_rps": self._number(self.gql_rps_entry, 0.0),
            "filmography_full": self.filmography_full_box.isChecked(),
            "filmography_pages": int(self._number(self.filmography_pages_entry, 0, int)),
            "person_cache_path": self.person_cache_path_entry.text().strip()
                                 or "person_cache.jsonl",
            "person_cache_ttl": self._number(self.person_cache_ttl_entry, 30.0),
            "person_cache_enabled": self.person_cache_box.isChecked(),
            "shard_lines": int(self._number(self.shard_lines_entry, 0, int)),
            "compress": self.gzip_box.isChecked(),
            "compresslevel": int(self._number(self.gzip_level_entry, 6, int)),
        }

    def _resolve_ids(self, params: dict, client) -> object:
        mode = params.get("mode")
        if mode == "first":
            return range(1, MAX_ID_SCAN)
        if mode == "range":
            return range(int(params["start"] or "1"), int(params["end"]) + 1)
        if mode == "manual":
            return parse_ids(params.get("ids", ""))
        if mode == "file":
            return ids_from_file(params.get("file", ""))
        if mode == "db":
            return ids_from_db(params.get("db", ""), params.get("limit", 0),
                               params.get("offset", 0))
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
            pool = fetch_list("top250", client=client)
            return [r["kp_id"] for r in _random.sample(pool, min(count, len(pool)))]
        return []

    # ------------------------------------------------------ запуск
    def _start(self):
        if self.is_running:
            return
        out_dir = self.output_dir_entry.text().strip() or "dump"
        out_name = self.output_name_entry.text().strip() or "kinopoisk.jsonl"
        output = Path(out_dir) / out_name
        source_params = self._collect_source_params()
        error = self._validate_source(source_params)
        if error:
            QMessageBox.warning(self, "Недостаточно данных", error)
            return
        sections, ids_only, transform = self._data_settings()
        settings = self._collect_settings(sections, output)
        settings["ids_only"] = ids_only
        settings["transform"] = transform
        is_first = source_params.get("mode") == "first"
        settings["stop_after"] = (int(self._number(self.first_count_entry, 0, int))
                                  if is_first else 0)
        settings["skip_not_found"] = (True if is_first
                                      else self.skip_not_found_box.isChecked())
        settings["continue_from_last"] = is_first
        settings["ordered"] = is_first

        self.is_running = True
        self.stop_event.clear()
        self._run_token += 1
        self._stats_text = ""
        self._log_lines.clear()
        self.log_box.setPlainText("")
        self.active_items.clear()
        self.stage_items.clear()
        self.done_stages.clear()
        self.current_stage.clear()
        self.error_items.clear()
        self.expected_stages = self._expected_stages(sections, ids_only)
        self.tree.clear()
        self.finished_count = self.error_count = self.total_count = 0
        self.started_at = time.monotonic()
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.counter_label.setText("получаю список тайтлов…")
        self.status_subtitle.setText("идёт сбор")
        threading.Thread(target=self._run_bg,
                         args=(settings, source_params, self._run_token),
                         daemon=True).start()

    def _run_bg(self, settings: dict, source_params: dict, token: int):
        original_stdout = sys.stdout
        sys.stdout = _StreamToQueue(self.message_queue)
        try:
            client = HtmlClient(
                max_rps=max(1.0, settings["max_rps"]),
                burst=settings["burst"],
                transport="curl" if settings["transport"] == "curl" else "requests")
            ids = self._resolve_ids(source_params, client)
            if self.stop_event.is_set():
                self.message_queue.put(("log", "остановлено до старта\n"))
                return
            if not len(ids):
                self.message_queue.put(("log", "Список тайтлов пуст\n"))
                return
            self.message_queue.put(
                ("total", token, settings.get("stop_after") or len(ids)))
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
                ids_only=settings["ids_only"], transform=settings["transform"],
                stop_after=settings.get("stop_after", 0),
                skip_not_found=settings.get("skip_not_found", False),
                continue_from_last=settings.get("continue_from_last", False),
                ordered=settings.get("ordered", False),
                should_stop=lambda: self.stop_event.is_set(),
                on_stats=lambda done, fields: self.message_queue.put(
                    ("stats", token, done, fields)),
                on_status=lambda kp, stage, title: self.message_queue.put(
                    ("status", token, kp, stage, title)))
        except Exception:  # noqa: BLE001
            import traceback
            self.message_queue.put(("log", "Ошибка: " + traceback.format_exc() + "\n"))
        finally:
            sys.stdout = original_stdout
            self.message_queue.put(("finish", token))

    def _stop_run(self):
        self.stop_event.set()
        self.stop_button.setEnabled(False)
        self.counter_label.setText("останавливаю…")
        self.status_subtitle.setText("останавливаю…")

    # ------------------------------------------------------ очередь
    def _drain(self):
        logs: list[str] = []
        try:
            while True:
                message = self.message_queue.get_nowait()
                kind = message[0]
                if kind == "status":
                    _, token, kp, stage, title = message
                    if token == self._run_token and self.is_running:
                        self._on_status(kp, stage, title)
                elif kind == "total":
                    _, token, value = message
                    if token == self._run_token:
                        self.total_count = value
                        self.progress.setRange(0, value)
                        self.progress.setValue(0)
                elif kind == "log":
                    logs.append(message[1])
                elif kind == "stats":
                    _, token, done, fields = message
                    if token == self._run_token and self.is_running:
                        self.finished_count = done
                        self._stats_text = f"{done} тайтлов · {fields} параметров"
                        self.status_subtitle.setText("идёт сбор · " + self._stats_text)
                elif kind == "finish":
                    if message[1] == self._run_token:
                        self._finish()
        except queue.Empty:
            pass
        if logs:
            self._append_log("".join(logs))
        now = time.monotonic()
        if self.is_running and now - self._last_counter > 0.15:
            self._last_counter = now
            self._refresh_counter()

    @staticmethod
    def _expected_stages(sections: set, ids_only: bool) -> list[str]:
        """Ожидаемая последовательность стадий — для счётчика «пройдено»."""
        if ids_only:
            return []
        order = ["карточка"]
        for key, name in (("facts", "факты"), ("awards", "награды"),
                          ("reviews", "рецензии"),
                          ("keywords", "ключевые слова"), ("videos", "видео"),
                          ("gallery", "галерея"), ("persons", "персоны"),
                          ("watch", "где смотреть")):
            if key in sections:
                order.append(name)
        return order

    def _new_stage_items(self, kp_id, parent):
        items = {}
        for stage in self.expected_stages:
            child = QTreeWidgetItem(["", f"· {stage}", "", ""])
            child.setForeground(1, QColor(MUTED))
            parent.addChild(child)
            items[stage] = child
        self.stage_items[kp_id] = items

    def _update_stage_items(self, kp_id):
        parent = self.active_items.get(kp_id)
        items = self.stage_items.get(kp_id)
        if parent is None or items is None:
            return
        done = self.done_stages.setdefault(kp_id, set())
        current = self.current_stage.get(kp_id)
        for stage, child in items.items():
            if stage in done:
                child.setText(1, f"✓ {stage}")
                child.setForeground(1, QColor(OK))
            elif stage == current:
                child.setText(1, f"▶ {stage}")
                child.setForeground(1, QColor(ACCENT))
            else:
                child.setText(1, f"· {stage}")
                child.setForeground(1, QColor(MUTED))
        count = len(done) + (1 if current and current not in done else 0)
        total = len(self.expected_stages)
        parent.setText(2, current or "старт")
        parent.setText(3, f"{count}/{total}" if total else "—")
        parent.setForeground(3, QColor(OK) if total and count >= total
                             else QColor(MUTED))

    def _on_status(self, kp_id, stage, title):
        if stage in ("готово", "пропуск"):
            self._remove_active(kp_id)
            return
        if stage == "ошибка":
            self._remove_active(kp_id)
            item = QTreeWidgetItem([str(kp_id), "—", "ошибка", ""])
            item.setForeground(2, QColor(DANGER))
            self.tree.addTopLevelItem(item)
            self.error_items.append(item)
            if len(self.error_items) > ERROR_ROWS_MAX:
                old = self.error_items.pop(0)
                index = self.tree.indexOfTopLevelItem(old)
                if index >= 0:
                    self.tree.takeTopLevelItem(index)
            self.error_count += 1
            return
        if kp_id not in self.active_items:
            parent = QTreeWidgetItem([str(kp_id), title or "—", stage, ""])
            self.tree.addTopLevelItem(parent)
            self.active_items[kp_id] = parent
            self.done_stages[kp_id] = set()
            self.current_stage[kp_id] = None
            self._new_stage_items(kp_id, parent)
            self.tree.scrollToItem(parent)
        parent = self.active_items[kp_id]
        if title:
            parent.setText(1, title)
        if stage == "старт":
            self._update_stage_items(kp_id)
            return
        done = self.done_stages.setdefault(kp_id, set())
        current = self.current_stage.get(kp_id)
        if current and current != stage:
            done.add(current)
        self.current_stage[kp_id] = stage
        if stage not in self.stage_items.get(kp_id, {}):
            child = QTreeWidgetItem(["", f"· {stage}", "", ""])
            parent.addChild(child)
            self.stage_items.setdefault(kp_id, {})[stage] = child
        self._update_stage_items(kp_id)

    def _remove_active(self, kp_id):
        item = self.active_items.pop(kp_id, None)
        self.stage_items.pop(kp_id, None)
        self.done_stages.pop(kp_id, None)
        self.current_stage.pop(kp_id, None)
        if item is not None:
            index = self.tree.indexOfTopLevelItem(item)
            if index >= 0:
                self.tree.takeTopLevelItem(index)

    def _append_log(self, text: str):
        for raw in text.split("\n"):
            line = raw.rstrip()
            if line.strip():
                self._log_lines.append(line)
        if len(self._log_lines) > LOG_MAX_LINES:
            self._log_lines = self._log_lines[-LOG_MAX_LINES:]
        self.log_box.setPlainText("\n".join(self._log_lines))
        self.log_box.moveCursor(QTextCursor.End)
        self.log_box.verticalScrollBar().setValue(
            self.log_box.verticalScrollBar().maximum())

    def _refresh_counter(self):
        if not self.total_count:
            return
        fraction = self.finished_count / self.total_count
        self.progress.setValue(int(fraction * self.total_count))
        elapsed = time.monotonic() - self.started_at
        rate = self.finished_count / elapsed if elapsed > 0 else 0.0
        text = (f"{self.finished_count}/{self.total_count}  "
                f"{fraction * 100:.1f}%  {rate:.1f} т/с")
        if self.error_count:
            text += f"  ошибок {self.error_count}"
        self.counter_label.setText(text)

    def _finish(self):
        self.is_running = False
        for kp_id in list(self.active_items):
            self._remove_active(kp_id)
        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.status_subtitle.setText(
            ("собрано · " + self._stats_text) if self._stats_text else "")
        self._refresh_counter()

    # ------------------------------------------------------ диалоги
    def _dialog_base(self, title: str):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setMinimumWidth(620)
        outer = QVBoxLayout(dialog)
        card = QFrame()
        card.setObjectName("card")
        body = QVBoxLayout(card)
        body.setContentsMargins(16, 14, 16, 16)
        body.setSpacing(6)
        outer.addWidget(card)
        return dialog, body

    def _line_with_suffix(self, layout, label: str, suffix: str,
                          placeholder: str = ""):
        row = QHBoxLayout()
        name = QLabel(label)
        name.setFixedWidth(LABEL_W)
        row.addWidget(name)
        entry = QLineEdit()
        entry.setPlaceholderText(placeholder)
        row.addWidget(entry, 1)
        suffix_label = QLabel(suffix)
        suffix_label.setObjectName("hint")
        row.addWidget(suffix_label)
        layout.addLayout(row)
        return entry, suffix_label

    def _path_with_suffix(self, layout, label: str, kind: str, suffix: str):
        row = QHBoxLayout()
        name = QLabel(label)
        name.setFixedWidth(LABEL_W)
        row.addWidget(name)
        container = QWidget()
        container_layout = QHBoxLayout(container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setSpacing(6)
        entry = QLineEdit()
        container_layout.addWidget(entry, 1)
        browse = QPushButton("Обзор…")
        browse.setFixedWidth(90)
        browse.clicked.connect(lambda: self._browse_into(entry, kind))
        container_layout.addWidget(browse)
        row.addWidget(container, 1)
        suffix_label = QLabel(suffix)
        suffix_label.setObjectName("hint")
        row.addWidget(suffix_label)
        layout.addLayout(row)
        return entry

    def _browse_file_into(self, entry: QLineEdit):
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите входной файл", "",
            "JSONL (*.jsonl *.jsonl.gz);;Все файлы (*.*)")
        if path:
            entry.setText(path)

    @staticmethod
    def _export_base_name(file_name: str) -> str:
        name = file_name
        if name.endswith(".gz"):
            name = name[:-3]
        if name.endswith(".jsonl"):
            name = name[:-6]
        return name + "_export"

    def _dialog_export(self):
        try:
            from export import (FORMATS, _human_size, estimate_export,
                                run_export)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Экспорт", f"export.py недоступен: {exc}")
            return
        dialog, body = self._dialog_base("Экспорт JSONL в формат")
        hint = QLabel("Выберите входной файл — выходная папка и имя подставятся "
                      "автоматически: <имя>_export.<расширение>.")
        hint.setObjectName("sub")
        hint.setWordWrap(True)
        body.addWidget(hint)

        format_combo = self._combo(body, "Формат",
                                   [(f, f, FORMAT_HINTS.get(f, ""))
                                    for f in FORMATS])

        in_entry = self._path_with_suffix(body, "Входной файл", "file", "")
        # входной файл — только выбор файла, без ручного ввода имени
        for _btn in in_entry.parent().findChildren(QPushButton):
            _btn.clicked.disconnect()
            _btn.clicked.connect(lambda _c=False, e=in_entry:
                                 self._browse_file_into(e))

        out_dir = self._line_with_suffix(body, "Выход: папка", "")[0]
        out_name, out_suffix = self._line_with_suffix(
            body, "Выход: имя файла",
            EXPORT_SUFFIX.get(format_combo.value(), ""), "")
        est_row = QHBoxLayout()
        est_name = QLabel("Оценка")
        est_name.setFixedWidth(LABEL_W)
        est_row.addWidget(est_name)
        est_label = QLabel("")
        est_label.setObjectName("hint")
        est_row.addWidget(est_label, 1)
        body.addLayout(est_row)
        limit_entry = self._field(body, "Лимит записей", "0 — все записи.", "",
                                  width=100)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        run_button = QPushButton("Экспортировать")
        run_button.setObjectName("primary")
        run_button.setEnabled(False)
        buttons.addWidget(run_button)
        body.addLayout(buttons)

        def refresh():
            fmt = format_combo.value()
            suffix = EXPORT_SUFFIX.get(fmt, "")
            out_suffix.setText(suffix)
            src = Path(in_entry.text().strip())
            if src.is_file():
                out_dir.setText(str(src.parent))
                out_name.setText(self._export_base_name(src.name))
                size, seconds = estimate_export(src.stat().st_size, fmt)
                est_label.setText(f"≈ {_human_size(size)}, ≈ {seconds:.0f} с")
                run_button.setEnabled(True)
            else:
                est_label.setText("выберите существующий файл")
                run_button.setEnabled(False)

        in_entry.textChanged.connect(lambda _s: refresh())
        format_combo.currentIndexChanged.connect(lambda _i: refresh())
        refresh()

        def on_run():
            src = Path(in_entry.text().strip())
            if not src.is_file():
                return  # ничего не делаем без входного файла
            fmt = format_combo.value()
            suffix = EXPORT_SUFFIX.get(fmt, "")
            out_dir_text = out_dir.text().strip() or str(src.parent)
            name = out_name.text().strip() or self._export_base_name(src.name)
            if suffix and not name.endswith(suffix):
                name += suffix
            out = str(Path(out_dir_text) / name)
            limit = int((limit_entry.text() or "0").strip() or "0")

            def worker():
                original = sys.stdout
                sys.stdout = _StreamToQueue(self.message_queue)
                try:
                    rc = run_export([str(src)], fmt, Path(out), limit=limit)
                    if rc == 0:
                        self.message_queue.put(
                            ("log", f"Экспорт завершён → {out}\n"))
                except Exception as exc:  # noqa: BLE001
                    self.message_queue.put(("log", f"Ошибка экспорта: {exc}\n"))
                finally:
                    sys.stdout = original
            threading.Thread(target=worker, daemon=True).start()
            dialog.accept()

        run_button.clicked.connect(on_run)
        dialog.exec()

    def _dialog_external_ids(self):
        dialog, body = self._dialog_base(
            "Внешние ID (IMDb/TMDB) через Wikidata")
        hint = QLabel("Получает IMDb/TMDB ID по kp_id через Wikidata. "
                      "Источник — список kp_id: введите их через запятую "
                      "или укажите файл (txt с одним kp_id в строке или JSONL).")
        hint.setObjectName("sub")
        hint.setWordWrap(True)
        body.addWidget(hint)
        source_entry = self._path_field(
            body, "kp_id или файл", kind="file",
            hint="Пример файла: строки с числами 301, 435 …", width=320)
        output_dir = self._path_with_suffix(body, "Папка вывода", "dir", "")
        output_name = self._field(body, "Имя файла", "Например: external_ids",
                                  "", width=240)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        run_button = QPushButton("Получить")
        run_button.setObjectName("primary")
        buttons.addWidget(run_button)
        body.addLayout(buttons)

        def on_run():
            raw = source_entry.text().strip()
            ids = ids_from_file(raw) if Path(raw).exists() else parse_ids(raw)
            if not ids:
                QMessageBox.warning(self, "Внешние ID", "Не заданы kp_id")
                return
            out = Path(output_dir.text().strip() or ".") / (
                output_name.text().strip() or "external_ids.jsonl")
            if not out.suffix:
                out = out.with_suffix(".jsonl")

            def worker():
                original = sys.stdout
                sys.stdout = _StreamToQueue(self.message_queue)
                try:
                    mapping = fetch_external_ids(ids, verbose=True)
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
            dialog.accept()

        run_button.clicked.connect(on_run)
        dialog.exec()


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyleSheet(QSS)
    window = ParserApp()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
