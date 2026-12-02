"""Модель квартиры: загрузка, сохранение, поиск и геометрия.

Контракт модели описан в docs/MODEL.md. Все длины — целые миллиметры,
x вправо, y вниз. Модуль не зависит от сторонних пакетов.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

SCHEMA = "remont/0.1"
SECTIONS = ("walls", "openings", "rooms", "fixed", "items", "points", "materials",
            "requirements", "decisions", "artifacts")
WET_ROLES = {"bath", "wc", "bath_combined", "laundry"}
LIVING_ROLES = {"living", "bedroom", "kids", "study", "kitchen_living"}
KITCHEN_ROLES = {"kitchen", "kitchen_living"}
SIDES = {"N": (0, -1), "S": (0, 1), "W": (-1, 0), "E": (1, 0)}
OPPOSITE = {"N": "S", "S": "N", "W": "E", "E": "W"}


# ---------- файлы ----------

def load(path) -> dict:
    """Читает модель и дополняет отсутствующие разделы пустыми."""
    with open(path, encoding="utf-8") as fh:
        model = json.load(fh)
    for name in SECTIONS:
        model.setdefault(name, [])
    model.setdefault("waivers", {})
    model.setdefault("meta", {})
    return model


def save(model: dict, path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(model, ensure_ascii=False, indent=1)
    path.write_text(text + "\n", encoding="utf-8")


def sha(model: dict) -> str:
    """Короткий отпечаток содержимого модели без реестра листов."""
    core = {k: v for k, v in model.items() if k != "artifacts"}
    raw = json.dumps(core, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def load_project(project_dir) -> dict:
    path = Path(project_dir) / "project.json"
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def active_model_path(project_dir) -> Path:
    project = load_project(project_dir)
    return Path(project_dir) / project.get("active_model", "apartment.json")


# ---------- поиск ----------

def index(model: dict) -> dict:
    """Словарь id -> (раздел, объект) по всем разделам с идентификаторами."""
    out = {}
    for name in ("walls", "openings", "rooms", "fixed", "items", "points", "materials"):
        for obj in model.get(name, []):
            if "id" in obj:
                out[obj["id"]] = (name, obj)
    return out


def get(model: dict, obj_id: str):
    """Объект по идентификатору или None."""
    hit = index(model).get(obj_id)
    return hit[1] if hit else None


def section_of(model: dict, obj_id: str):
    hit = index(model).get(obj_id)
    return hit[0] if hit else None


def active(objs, removed=("demolish", "remove")):
    """Объекты, которые существуют после ремонта."""
    return [o for o in objs if o.get("status", o.get("state", "existing")) not in removed]


def next_id(model: dict, prefix: str) -> str:
    used = set(index(model))
    n = 1
    while f"{prefix}{n}" in used:
        n += 1
    return f"{prefix}{n}"


# ---------- стены и проёмы ----------

def wall_len(wall: dict) -> float:
    (ax, ay), (bx, by) = wall["a"], wall["b"]
    return math.hypot(bx - ax, by - ay)


def wall_dir(wall: dict):
    """Единичный вектор оси от a к b."""
    length = wall_len(wall)
    if length == 0:
        return (0.0, 0.0)
    (ax, ay), (bx, by) = wall["a"], wall["b"]
    return ((bx - ax) / length, (by - ay) / length)


def wall_axis(wall: dict):
    """'h' для горизонтальной, 'v' для вертикальной, None для косой."""
    (ax, ay), (bx, by) = wall["a"], wall["b"]
    if ay == by and ax != bx:
        return "h"
    if ax == bx and ay != by:
        return "v"
    return None


def wall_rect(wall: dict):
    """Прямоугольник стены в плане [x, y, w, d] для осевой стены."""
    t = wall.get("t", 100)
    (ax, ay), (bx, by) = wall["a"], wall["b"]
    if wall_axis(wall) == "h":
        return [min(ax, bx), ay - t / 2, abs(bx - ax), t]
    if wall_axis(wall) == "v":
        return [ax - t / 2, min(ay, by), t, abs(by - ay)]
    return None


def wall_height(model: dict, wall: dict) -> int:
    return wall.get("h") or model["meta"].get("ceiling_height", 2700)


def opening_span(model: dict, opening: dict):
    """Концы проёма на оси стены: ((x1, y1), (x2, y2))."""
    wall = get(model, opening["wall"])
    dx, dy = wall_dir(wall)
    ax, ay = wall["a"]
    o, w = opening["offset"], opening["width"]
    return ((ax + dx * o, ay + dy * o), (ax + dx * (o + w), ay + dy * (o + w)))


def opening_center(model: dict, opening: dict):
    (x1, y1), (x2, y2) = opening_span(model, opening)
    return ((x1 + x2) / 2, (y1 + y2) / 2)


def openings_of(model: dict, wall_id: str, include_removed=False):
    out = [o for o in model.get("openings", []) if o.get("wall") == wall_id]
    return out if include_removed else active(out)


def door_swing_rect(model: dict, door: dict):
    """Квадрат, который заметает полотно двери, [x, y, w, d]; None, если не определён."""
    if door.get("type") != "door" or door.get("opens_to") in (None, "out"):
        return None
    wall = get(model, door["wall"])
    room = get(model, door["opens_to"])
    if wall is None or room is None or wall_axis(wall) is None:
        return None
    (x1, y1), (x2, y2) = opening_span(model, door)
    w = door["width"]
    cx, cy = centroid(room["polygon"])
    if wall_axis(wall) == "h":
        y = wall["a"][1]
        top = y if cy > y else y - w
        return [min(x1, x2), top, w, w]
    x = wall["a"][0]
    left = x if cx > x else x - w
    return [left, min(y1, y2), w, w]


# ---------- многоугольники ----------

def poly_area(poly) -> float:
    """Площадь в мм²."""
    s = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2


def poly_perimeter(poly) -> float:
    return sum(math.hypot(poly[(i + 1) % len(poly)][0] - poly[i][0],
                          poly[(i + 1) % len(poly)][1] - poly[i][1])
               for i in range(len(poly)))


def centroid(poly):
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return (sum(xs) / len(xs), sum(ys) / len(ys))


def bbox(poly):
    """[x, y, w, d] габарита многоугольника."""
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]


def point_in_poly(pt, poly) -> bool:
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xin = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < xin:
                inside = not inside
    return inside


def room_area_m2(room: dict) -> float:
    return round(poly_area(room["polygon"]) / 1e6, 2)


def room_at(model: dict, pt):
    """Помещение, в котором лежит точка, или None."""
    for room in model.get("rooms", []):
        if point_in_poly(pt, room["polygon"]):
            return room
    return None


def room_edges(room: dict):
    """Стороны контура помещения: список ((x1, y1), (x2, y2))."""
    poly = room["polygon"]
    return [(tuple(poly[i]), tuple(poly[(i + 1) % len(poly)])) for i in range(len(poly))]


# ---------- прямоугольники ----------

def rect_center(rect):
    x, y, w, d = rect
    return (x + w / 2, y + d / 2)


def rect_corners(rect):
    x, y, w, d = rect
    return [(x, y), (x + w, y), (x + w, y + d), (x, y + d)]


def rects_overlap(a, b, gap=0) -> bool:
    """Пересекаются ли прямоугольники; gap > 0 требует зазора между ними."""
    ax, ay, aw, ad = a
    bx, by, bw, bd = b
    return (ax < bx + bw + gap and bx < ax + aw + gap and
            ay < by + bd + gap and by < ay + ad + gap)


def rect_gap(a, b) -> float:
    """Кратчайшее расстояние между прямоугольниками, 0 при пересечении."""
    ax, ay, aw, ad = a
    bx, by, bw, bd = b
    dx = max(bx - (ax + aw), ax - (bx + bw), 0)
    dy = max(by - (ay + ad), ay - (by + bd), 0)
    return math.hypot(dx, dy)


def rect_in_poly(rect, poly, tol=1) -> bool:
    """Лежит ли прямоугольник внутри многоугольника с допуском tol."""
    x, y, w, d = rect
    inner = [(x + tol, y + tol), (x + w - tol, y + tol),
             (x + w - tol, y + d - tol), (x + tol, y + d - tol)]
    return all(point_in_poly(p, poly) for p in inner)


def front_zone(item: dict, depth: float):
    """Прямоугольник свободной зоны глубиной depth перед лицевой стороной предмета."""
    x, y, w, d = item["rect"]
    side = item.get("front", "S")
    if side == "N":
        return [x, y - depth, w, depth]
    if side == "S":
        return [x, y + d, w, depth]
    if side == "W":
        return [x - depth, y, depth, d]
    return [x + w, y, depth, d]


def item_width(item: dict) -> float:
    """Размер предмета вдоль лицевой стороны."""
    _, _, w, d = item["rect"]
    return w if item.get("front", "S") in ("N", "S") else d


def item_depth(item: dict) -> float:
    """Размер предмета от лицевой стороны вглубь."""
    _, _, w, d = item["rect"]
    return d if item.get("front", "S") in ("N", "S") else w


def items_in(model: dict, room_id: str, include_removed=False):
    out = [i for i in model.get("items", []) if i.get("room") == room_id]
    return out if include_removed else active(out)


def points_in(model: dict, room_id: str, include_removed=False):
    out = [p for p in model.get("points", []) if p.get("room") == room_id]
    return out if include_removed else active(out)


def model_bbox(model: dict):
    """Габарит квартиры по стенам с учётом толщины, [x, y, w, d]."""
    xs, ys = [], []
    for wall in model.get("walls", []):
        t = wall.get("t", 100) / 2
        for px, py in (wall["a"], wall["b"]):
            xs += [px - t, px + t]
            ys += [py - t, py + t]
    if not xs:
        return [0, 0, 0, 0]
    return [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]


def fmt_mm(value: float) -> str:
    """Миллиметры для чертежа: целое число без единиц."""
    return str(int(round(value)))


def fmt_cm(value: float) -> str:
    """Сантиметры для разговора с человеком."""
    cm = value / 10
    return f"{cm:.0f} см" if abs(cm - round(cm)) < 0.05 else f"{cm:.1f} см"
