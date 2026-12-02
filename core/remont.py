#!/usr/bin/env python3
"""Командный инструмент набора. Запуск: python3 core/remont.py <команда> [параметры].

Команды живут в модулях core/remont/cmd_*.py. Каждый такой модуль объявляет
функцию register(subparsers) и добавляет в неё свои подкоманды. Обработчик
подкоманды получает разобранные аргументы и возвращает код выхода:
0 — успех, 1 — найдены проблемы, 2 — команду выполнить не удалось.
"""
import argparse
import importlib
import pkgutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import remont  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="remont", description="Инструменты набора для дизайн-проекта ремонта")
    sub = parser.add_subparsers(dest="command", metavar="<команда>")
    for info in sorted(pkgutil.iter_modules(remont.__path__), key=lambda i: i.name):
        if info.name.startswith("cmd_"):
            module = importlib.import_module(f"remont.{info.name}")
            module.register(sub)
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    try:
        return int(args.func(args) or 0)
    except FileNotFoundError as exc:
        print(f"Файл не найден: {exc.filename}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())
