"""Пакет страны: загрузка данных, зависящих от страны и региона.

Пакет — папка packs/<код>/ с JSON-файлами. Региональная надстройка лежит в
packs/<код>/regions/<регион>/ и повторяет имена файлов пакета: её содержимое
накладывается поверх данных страны. Ядро не содержит ни одного числа норм,
цены или текста для пользователя — только читает их отсюда.

Части пакета (каждая необязательна, отсутствующая читается как пустая):
  manifest.json      код, язык, единицы показа, валюта, источники
  glossary.json      названия ролей помещений, видов предметов, точек, листов
  rules.json         правила эргономики и норм: {"rules": [...]}
  legal.json         ограничения перепланировки и шкала согласования
  typology.json      типы и серии домов
  lifestyle.json     бытовые умолчания
  catalog.json       типовые размеры предметов и высоты установки
  brief.json         вопросы брифа
  cost.json          составы работ, нормы расхода и запаса, ориентиры цен
  docs.json          состав альбома и оформление листов
  stores.json        рецепты поиска товаров по магазинам
"""
from __future__ import annotations

import json
from pathlib import Path

PARTS = ("manifest", "glossary", "rules", "legal", "typology", "lifestyle",
         "catalog", "brief", "cost", "docs", "stores")
ROOT = Path(__file__).resolve().parents[2] / "packs"


def _read(path: Path):
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _merge(base, over):
    """Накладывает региональные данные на данные страны.

    Словари объединяются рекурсивно. Списки объектов с полем id объединяются
    по id: объект региона заменяет поля одноимённого объекта страны, новые
    добавляются в конец. Остальные значения региона заменяют значения страны.
    """
    if isinstance(base, dict) and isinstance(over, dict):
        out = dict(base)
        for key, value in over.items():
            out[key] = _merge(base[key], value) if key in base else value
        return out
    if (isinstance(base, list) and isinstance(over, list)
            and all(isinstance(x, dict) and "id" in x for x in base + over)):
        by_id = {x["id"]: dict(x) for x in base}
        order = [x["id"] for x in base]
        for x in over:
            if x["id"] in by_id:
                by_id[x["id"]] = _merge(by_id[x["id"]], x)
            else:
                by_id[x["id"]] = dict(x)
                order.append(x["id"])
        return [by_id[i] for i in order]
    return over


class Pack:
    """Данные пакета страны с наложенной региональной надстройкой."""

    def __init__(self, code: str, region: str | None = None, root: Path | None = None):
        self.code = code
        self.region = region
        self.dir = (root or ROOT) / code
        self._cache = {}

    def exists(self) -> bool:
        return self.dir.is_dir()

    def part(self, name: str) -> dict:
        """Часть пакета по имени; пустой словарь, если файла нет."""
        if name not in self._cache:
            data = _read(self.dir / f"{name}.json") or {}
            if self.region:
                over = _read(self.dir / "regions" / self.region / f"{name}.json")
                if over is not None:
                    data = _merge(data, over)
            self._cache[name] = data
        return self._cache[name]

    def term(self, group: str, key: str, default: str | None = None) -> str:
        """Название из словаря: term('roles', 'kitchen') -> 'Кухня'."""
        return self.part("glossary").get(group, {}).get(key, default if default is not None else key)

    def text(self, key: str, default: str | None = None) -> str:
        """Строка интерфейса из словаря по ключу."""
        return self.part("glossary").get("ui", {}).get(key, default if default is not None else key)


def for_model(model: dict, root: Path | None = None) -> Pack:
    meta = model.get("meta", {})
    return Pack(meta.get("country_pack", "ru"), meta.get("region"), root)


def available(root: Path | None = None) -> list[str]:
    base = root or ROOT
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir() and (p / "manifest.json").exists())
