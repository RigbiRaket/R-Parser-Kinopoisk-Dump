# -*- coding: utf-8 -*-
"""Терминальный интерфейс: живое табло статуса и мелкие помощники.

Живое табло (`StatusBoard`) показывает прогресс-бар, скорость и текущую
стадию каждого собираемого тайтла. Если вывод не в терминал (pipe/файл),
табло отключается и работает обычная построчная печать.
"""
from __future__ import annotations

import os
import sys
import threading
import time

CSI = "\x1b["


def enable_ansi() -> None:
    """Включить ANSI/VT на Windows-консоли (для цветов и перерисовки)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


def is_tty() -> bool:
    try:
        return bool(sys.stdout.isatty())
    except Exception:
        return False


def c(text: str, code: str) -> str:
    """Окрасить текст, если терминал это поддерживает."""
    if not is_tty():
        return text
    return f"{CSI}{code}m{text}{CSI}0m"


class StatusBoard:
    def __init__(self, total: int, workers: int, *, enabled: bool = True,
                 max_lines: int = 14, interval: float = 0.35):
        self.total = total
        self.workers = workers
        self.enabled = bool(enabled) and is_tty()
        self.max_lines = max_lines
        self.interval = interval
        self._lock = threading.RLock()
        self._lines: dict[int, dict] = {}
        self._done = 0
        self._errors = 0
        self._started = time.monotonic()
        self._stop = threading.Event()
        self._thread = None
        self._prev = 0
        self._client = None
        self._subtitle = ""

    def set_client(self, client) -> None:
        self._client = client

    def set_total(self, total: int) -> None:
        with self._lock:
            self.total = total

    def set_subtitle(self, text: str) -> None:
        self._subtitle = text

    def start(self) -> None:
        if not self.enabled:
            return
        enable_ansi()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self._render()

    # ---- события воркера (по идентификатору потока)
    def begin(self, kp_id: int) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._lines[threading.get_ident()] = {
                "kp_id": kp_id, "title": "-", "stage": "…"}

    def stage(self, stage: str, title: str | None = None) -> None:
        if not self.enabled:
            return
        key = threading.get_ident()
        with self._lock:
            line = self._lines.get(key)
            if line is None:
                line = {"kp_id": None, "title": "-", "stage": stage}
                self._lines[key] = line
            line["stage"] = stage
            if title:
                line["title"] = title

    def finish(self, ok: bool = True) -> None:
        if not self.enabled:
            return
        key = threading.get_ident()
        with self._lock:
            self._lines.pop(key, None)
            self._done += 1
            if not ok:
                self._errors += 1
        self._render()

    # ---- отрисовка
    def _render(self) -> None:
        with self._lock:
            done, errors, total = self._done, self._errors, self.total
            active = list(self._lines.values())
            elapsed = time.monotonic() - self._started
            rps = limit = None
            blocked = captcha = 0
            if self._client is not None and elapsed > 0:
                rps = self._client.requests / elapsed
                limit = getattr(self._client, "current_rps", None)
                blocked = getattr(self._client, "blocked_hits", 0)
                captcha = getattr(self._client, "captcha_hits", 0)

        lines = [self._header(done, total, elapsed, rps, limit, errors,
                              blocked, captcha)]
        for line in active[:self.max_lines]:
            kp = line["kp_id"]
            title = (line["title"] or "-")[:30]
            lines.append(f"   {c('▶', '36')} {str(kp):>8}  {title:30}  "
                         f"{line['stage']}")
        extra = len(active) - self.max_lines
        if extra > 0:
            lines.append(f"   … ещё {extra} в работе")
        self._draw(lines)

    def _header(self, done, total, elapsed, rps, limit, errors,
                blocked, captcha) -> str:
        width = 26
        if total:
            filled = int(width * done / total)
            bar = "[" + c("#" * filled, "32") + "." * (width - filled) + "]"
        else:
            bar = "[" + " " * width + "]"
        pct = f"{100 * done / total:5.1f}%" if total else "  —  "
        parts = [bar, f"{done}/{total}", pct, f"{elapsed:6.0f}с"]
        if rps is not None:
            parts.append(f"{rps:5.1f} rps")
        if limit:
            parts.append(f"(лимит {limit:.1f})")
        if errors:
            parts.append(c(f"ошибок {errors}", "31"))
        if blocked:
            parts.append(c(f"блок {blocked}", "33"))
        if captcha:
            parts.append(c(f"капч {captcha}", "31"))
        head = "  ".join(parts)
        if self._subtitle:
            head = f"{self._subtitle}\n{head}"
        return head

    def _draw(self, lines: list[str]) -> None:
        out = sys.stdout
        buf = []
        if self._prev:
            buf.append(f"{CSI}{self._prev}F")
        for line in lines:
            buf.append(f"{CSI}2K{line}\n")
        total = max(len(lines), self._prev)
        for _ in range(total - len(lines)):
            buf.append(f"{CSI}2K\n")
        buf.append(f"{CSI}{total}F")
        out.write("".join(buf))
        out.flush()
        self._prev = total

    def close(self) -> None:
        if not self.enabled:
            return
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)
        self._render()
        if self._prev:
            sys.stdout.write(f"{CSI}{self._prev}E")
        sys.stdout.write("\n")
        sys.stdout.flush()
        self._prev = 0


__all__ = ["StatusBoard", "is_tty", "enable_ansi", "c"]
