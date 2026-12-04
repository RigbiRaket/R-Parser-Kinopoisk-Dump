#!/usr/bin/env python3
"""R-Parser-Kinopoisk-Dump — точка входа (код — в пакете `rpkd`).

Запуск: python kinopoisk_dump.py [аргументы]  (см. README)
"""
import sys

from rpkd.cli import main


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    raise SystemExit(main())
