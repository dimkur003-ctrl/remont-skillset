"""3D-вид квартиры одним самодостаточным HTML-файлом.

Модуль читает модель и пакет страны, собирает сцену (стены с вырезами проёмов,
полы, предметы, точки обзора) и встраивает её как JSON в страницу с собственным
небольшим рендером на WebGL (запасной путь — Canvas 2D с сортировкой граней).
Сторонних библиотек и обращений в сеть нет: файл открывается двойным щелчком.

Просмотрщик модель не меняет. Перетаскивание и поворот предметов в виде сверху
копятся в браузере и выгружаются списком операций команды edit (move, rotate).

Подписи интерфейса, цвета и шаг привязки берутся из части пакета render.json;
названия видов предметов и ролей помещений — из глоссария.
"""
from __future__ import annotations

import html
import json
import math
import re
from pathlib import Path

from . import model as M

# Узнаваемые формы сверх коробки. Это способ рисования, а не данные страны.
SHAPES = {
    "bed": "bed", "crib": "bed",
    "sofa": "sofa", "armchair": "sofa",
    "toilet": "toilet", "bidet": "toilet",
    "bathtub": "bathtub",
    "dining_table": "table", "desk": "table", "coffee_table": "table",
    "kitchen_base": "counter", "kitchen_island": "counter",
}

# Миллиметров в единице показа и число знаков после запятой.
UNITS = {"mm": (1.0, 0), "cm": (10.0, 1), "m": (1000.0, 2), "in": (25.4, 1), "ft": (304.8, 2)}
AREA_UNITS = {"m2": 1e6, "ft2": 92903.04}

# Запасные значения на случай, когда в пакете нет render.json. Текстов здесь нет.
DEFAULTS = {
    "snap_mm": 50,
    "eye_height_mm": 1500,
    "wall_cut_mm": 300,
    "decimal": ".",
    "camera": {"fov_h_deg": 90, "eye_height_mm": 1400, "target_height_mm": 1000,
               "inset_mm": 300, "image": [1600, 1200]},
    "viewer_fov": {"orbit": 30, "top": 12, "room": 62},
    "colors": {
        "background": "#e9edf1", "base": "#cfc9bf",
        "walls": {"existing": "#f3f1ec", "new": "#f2c078", "top": "#5b6470",
                  "glass": "#7fc4e8", "glass_alpha": 0.4},
        "floor_default": "#d9cdb8", "materials": [], "palette": [],
        "items": {"default": "#a9adb3"}, "fixed": {"default": "#7d848c"},
        "front": "#22262c", "selected": "#ff8a00", "moved": "#2e9e5b",
        "warning": "#d64545", "soft": "#fbfaf7", "water": "#bfe0ee",
    },
    "fixed_sizes": {},
}
FIXED_FALLBACK = {"size": [150, 150], "z": [0, None]}
CORNERS = ("NW", "NE", "SE", "SW")


# ---------- настройки и форматирование ----------

def _deep(base, over):
    if isinstance(base, dict) and isinstance(over, dict):
        out = dict(base)
        for key, value in over.items():
            out[key] = _deep(base[key], value) if key in base else value
        return out
    return over


def config(pack) -> dict:
    """Часть пакета render.json поверх запасных значений."""
    part = pack.part("render") if pack is not None else {}
    return _deep(DEFAULTS, part or {})


def fill(template, **values) -> str:
    """Подставляет {ключи} в шаблон; неизвестные ключи оставляет как есть."""
    def repl(match):
        key = match.group(1)
        return str(values[key]) if key in values else match.group(0)
    return re.sub(r"\{(\w+)\}", repl, str(template))


def unit_info(pack, cfg=None) -> dict:
    """Единица показа длины из манифеста пакета."""
    cfg = cfg or config(pack)
    code = pack.part("manifest").get("display_units", "cm") if pack is not None else "cm"
    if code not in UNITS:
        code = "cm"
    factor, digits = UNITS[code]
    label = pack.term("units", code, code) if pack is not None else code
    return {"code": code, "factor": factor, "digits": digits, "label": label,
            "decimal": cfg.get("decimal", ".")}


def area_info(pack) -> dict:
    code = pack.part("manifest").get("area_units", "m2") if pack is not None else "m2"
    if code not in AREA_UNITS:
        code = "m2"
    label = pack.term("units", code, code) if pack is not None else code
    return {"code": code, "factor": AREA_UNITS[code], "label": label}


def fmt_num(value: float, digits: int, decimal: str = ".") -> str:
    text = f"{value:.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", decimal)


def fmt_len(mm: float, unit: dict, decimal: str | None = None) -> str:
    """Длина в единицах показа без подписи единицы."""
    return fmt_num(mm / unit["factor"], unit["digits"], decimal or unit.get("decimal", "."))


def rgb(value, default=(0.66, 0.68, 0.7)) -> list:
    """'#rrggbb' -> [r, g, b] в долях единицы."""
    try:
        text = str(value).lstrip("#")
        if len(text) == 3:
            text = "".join(ch * 2 for ch in text)
        return [round(int(text[i:i + 2], 16) / 255, 4) for i in (0, 2, 4)]
    except (ValueError, IndexError):
        return list(default)


def _scrub(value):
    """Убирает из строк схемы адресов: в файле просмотрщика нет ни одной ссылки наружу."""
    if isinstance(value, str):
        return re.sub(r"(?i)\b(?:https?|ftp):/+", "", value)
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    return value


# ---------- геометрия сцены ----------

def _valid_room(room) -> bool:
    poly = room.get("polygon")
    return (isinstance(poly, list) and len(poly) >= 3
            and all(isinstance(p, (list, tuple)) and len(p) == 2 for p in poly))


def _valid_item(item) -> bool:
    rect = item.get("rect")
    return (isinstance(rect, list) and len(rect) == 4
            and all(isinstance(v, (int, float)) for v in rect) and rect[2] > 0 and rect[3] > 0)


def _axis_walls(model):
    return [w for w in M.active(model.get("walls", [])) if M.wall_axis(w) is not None]


def _end_extension(walls, wall, point) -> float:
    """На сколько продлить торец стены, чтобы в углу не было выемки.

    Торец продлевается на половину толщины перпендикулярной стены, в тело
    которой он упирается. Свободный торец не продлевается.
    """
    axis = M.wall_axis(wall)
    best = 0.0
    px, py = point
    for other in walls:
        if other is wall or M.wall_axis(other) == axis:
            continue
        x, y, w, d = M.wall_rect(other)
        if x - 1 <= px <= x + w + 1 and y - 1 <= py <= y + d + 1:
            best = max(best, other.get("t", 100) / 2)
    return best


def _wall_box(axis, pos, t, s0, s1, z0, z1):
    if axis == "h":
        return [s0, pos - t / 2, z0, s1, pos + t / 2, z1]
    return [pos - t / 2, s0, z0, pos + t / 2, s1, z1]


def wall_parts(model: dict):
    """Стены как наборы коробок с вырезами проёмов.

    Возвращает (стены, пропущенные идентификаторы). Коробка — [x0, y0, z0, x1, y1, z1].
    Стены под снос не входят; косые стены первая версия не рисует.
    """
    walls = _axis_walls(model)
    skipped = [w.get("id") for w in M.active(model.get("walls", [])) if M.wall_axis(w) is None]
    out = []
    for wall in walls:
        axis = M.wall_axis(wall)
        t = wall.get("t", 100)
        h = M.wall_height(model, wall)
        (ax, ay), (bx, by) = wall["a"], wall["b"]
        if axis == "h":
            lo, hi, pos = min(ax, bx), max(ax, bx), ay
            ext_lo = _end_extension(walls, wall, (lo, pos))
            ext_hi = _end_extension(walls, wall, (hi, pos))
        else:
            lo, hi, pos = min(ay, by), max(ay, by), ax
            ext_lo = _end_extension(walls, wall, (pos, lo))
            ext_hi = _end_extension(walls, wall, (pos, hi))
        spans = []
        for op in M.openings_of(model, wall["id"]):
            (x1, y1), (x2, y2) = M.opening_span(model, op)
            s0, s1 = (min(x1, x2), max(x1, x2)) if axis == "h" else (min(y1, y2), max(y1, y2))
            s0, s1 = max(s0, lo), min(s1, hi)
            if s1 > s0:
                spans.append((s0, s1, op))
        spans.sort(key=lambda s: (s[0], s[1]))
        boxes, glass = [], []
        cur = lo - ext_lo
        for s0, s1, op in spans:
            s0 = max(s0, cur)
            if s1 <= s0:
                continue
            if s0 > cur:
                boxes.append(_wall_box(axis, pos, t, cur, s0, 0, h))
            sill = min(max(op.get("sill") or 0, 0), h)
            head = op.get("head")
            head = h if head is None else min(max(head, sill), h)
            if sill > 0:
                boxes.append(_wall_box(axis, pos, t, s0, s1, 0, sill))
            if head < h:
                boxes.append(_wall_box(axis, pos, t, s0, s1, head, h))
            if op.get("type") == "window" and head > sill:
                glass.append(_wall_box(axis, pos, min(40, t), s0, s1, sill, head))
            cur = s1
        if hi + ext_hi > cur:
            boxes.append(_wall_box(axis, pos, t, cur, hi + ext_hi, 0, h))
        out.append({"id": wall.get("id"), "axis": axis, "pos": pos, "lo": lo, "hi": hi, "t": t, "h": h,
                    "new": wall.get("status") == "new", "boxes": boxes, "glass": glass})
    return out, skipped


def triangulate(poly) -> list:
    """Разбивает простой многоугольник на треугольники (отрезание ушей)."""
    pts = [(p[0], p[1]) for p in poly]
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    if len(pts) < 3:
        return []
    signed = sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]
                 for i in range(len(pts)))
    sign = 1 if signed > 0 else -1

    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    def inside(p, a, b, c):
        d1, d2, d3 = cross(a, b, p) * sign, cross(b, c, p) * sign, cross(c, a, p) * sign
        return d1 >= 0 and d2 >= 0 and d3 >= 0

    idx = list(range(len(pts)))
    tris = []
    guard = 0
    while len(idx) > 3 and guard < 10000:
        guard += 1
        for k in range(len(idx)):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % len(idx)]
            a, b, c = pts[i0], pts[i1], pts[i2]
            turn = cross(a, b, c) * sign
            if turn == 0:
                idx.pop(k)
                break
            if turn < 0:
                continue
            if any(inside(pts[j], a, b, c) for j in idx if j not in (i0, i1, i2)
                   and pts[j] not in (a, b, c)):
                continue
            tris.append([list(a), list(b), list(c)])
            idx.pop(k)
            break
        else:
            break
    if len(idx) == 3:
        tris.append([list(pts[idx[0]]), list(pts[idx[1]]), list(pts[idx[2]])])
    elif len(idx) > 3:
        for k in range(1, len(idx) - 1):
            tris.append([list(pts[idx[0]]), list(pts[idx[k]]), list(pts[idx[k + 1]])])
    return tris


def room_edges_info(model: dict, room: dict, tol: float = 60) -> list:
    """Стороны контура помещения с нормалью внутрь и проёмами на них.

    Каждая сторона: {"a", "b", "n", "len", "openings"}; проём: {"id", "type",
    "from", "to" — расстояния вдоль стороны от точки a, "sill", "head", "at"}.
    """
    poly = room["polygon"]
    walls = _axis_walls(model)
    out = []
    for a, b in M.room_edges(room):
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        if length == 0:
            continue
        dx, dy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        n = (-dy, dx)
        if not M.point_in_poly((mx + n[0] * 10, my + n[1] * 10), poly):
            n = (dy, -dx)
        found = []
        eaxis = "h" if a[1] == b[1] else ("v" if a[0] == b[0] else None)
        for wall in walls if eaxis else []:
            if M.wall_axis(wall) != eaxis:
                continue
            x, y, w, d = M.wall_rect(wall)
            if eaxis == "h":
                faces, coord, axis_pos = (y, y + d), a[1], wall["a"][1]
                e0, e1, start, inward = min(a[0], b[0]), max(a[0], b[0]), a[0], n[1]
            else:
                faces, coord, axis_pos = (x, x + w), a[0], wall["a"][0]
                e0, e1, start, inward = min(a[1], b[1]), max(a[1], b[1]), a[1], n[0]
            if min(abs(coord - f) for f in faces) > tol:
                continue
            if (axis_pos - coord) * inward > 0:
                continue  # стена лежит со стороны помещения, это не его ограждение
            for op in M.openings_of(model, wall["id"]):
                (x1, y1), (x2, y2) = M.opening_span(model, op)
                s0, s1 = (min(x1, x2), max(x1, x2)) if eaxis == "h" else (min(y1, y2), max(y1, y2))
                lo, hi = max(s0, e0), min(s1, e1)
                if hi - lo < 0.5 * (s1 - s0):
                    continue
                p0, p1 = abs(lo - start), abs(hi - start)
                mid = (lo + hi) / 2
                at = (mid, coord) if eaxis == "h" else (coord, mid)
                found.append({"id": op.get("id"), "type": op.get("type", "opening"),
                              "from": min(p0, p1), "to": max(p0, p1),
                              "sill": op.get("sill") or 0, "head": op.get("head"),
                              "entrance": bool(op.get("entrance")), "at": at})
        found.sort(key=lambda o: o["from"])
        out.append({"a": tuple(a), "b": tuple(b), "n": n, "len": length, "openings": found})
    return out


def _blocked(model, pt, margin=100, min_top=900) -> bool:
    """Стоит ли в точке высокий предмет: камеру туда ставить нельзя."""
    for item in M.active(model.get("items", [])):
        if not _valid_item(item):
            continue
        x, y, w, d = item["rect"]
        top = (item.get("z") or [0, 0])[1]
        if top >= min_top and x - margin <= pt[0] <= x + w + margin and y - margin <= pt[1] <= y + d + margin:
            return True
    return False


def free_spot(model: dict, room: dict, step: int = 100, margin: int = 300):
    """Свободная точка помещения, ближайшая к его середине: не в мебели и не у стены."""
    poly = room["polygon"]
    cx, cy = M.centroid(poly)
    x, y, w, d = M.bbox(poly)
    best, best_dist = None, None
    items = [i for i in M.items_in(model, room.get("id")) if _valid_item(i)]
    gx = x + margin
    while gx <= x + w - margin:
        gy = y + margin
        while gy <= y + d - margin:
            ok = all(M.point_in_poly((gx + ox, gy + oy), poly)
                     for ox, oy in ((-margin, 0), (margin, 0), (0, -margin), (0, margin), (0, 0)))
            if ok:
                for item in items:
                    ix, iy, iw, idp = item["rect"]
                    if ix - 150 <= gx <= ix + iw + 150 and iy - 150 <= gy <= iy + idp + 150:
                        ok = False
                        break
            if ok:
                dist = (gx - cx) ** 2 + (gy - cy) ** 2
                if best is None or dist < best_dist:
                    best, best_dist = (gx, gy), dist
            gy += step
        gx += step
    if best is None:
        best = (cx, cy) if M.point_in_poly((cx, cy), poly) else tuple(poly[0])
    return [int(round(best[0])), int(round(best[1]))]


def azimuth(src, dst, default: float = 0.0) -> float:
    """Азимут направления от src к dst: 0 — к верху плана (N), по часовой стрелке."""
    dx, dy = dst[0] - src[0], dst[1] - src[1]
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return default
    return round(math.degrees(math.atan2(dx, -dy)) % 360, 1)


def _into_room(model, room, pt, toward, limit=1500, step=100):
    """Сдвигает точку к цели, пока она не окажется внутри помещения и вне высокой мебели."""
    poly = room["polygon"]
    x, y = pt
    dx, dy = toward[0] - x, toward[1] - y
    dist = math.hypot(dx, dy)
    if dist < 1:
        return [int(round(x)), int(round(y))], _blocked(model, (x, y))
    ux, uy = dx / dist, dy / dist
    moved = 0
    while moved <= min(limit, dist):
        px, py = x + ux * moved, y + uy * moved
        if M.point_in_poly((px, py), poly) and not _blocked(model, (px, py)):
            return [int(round(px)), int(round(py))], False
        moved += step
    inside = M.point_in_poly((x, y), poly)
    fallback = (x, y) if inside else (x + ux * min(step * 3, dist), y + uy * min(step * 3, dist))
    return [int(round(fallback[0])), int(round(fallback[1]))], True


def viewpoints(model: dict, room: dict, cfg: dict) -> list:
    """Разумные точки обзора помещения: от дверей, из углов, от окон, от сторон, из середины.

    Точка: {"key", "kind": door|corner|window|side|center, "ref", "pos": [x, y],
    "az": азимут взгляда, "blocked": место занято высокой мебелью}.
    Ключ — то, что принимает renderpack --from: идентификатор проёма, угол
    (NW, NE, SE, SW), сторона (N, E, S, W) или C для середины.
    """
    poly = room["polygon"]
    inset = cfg.get("camera", {}).get("inset_mm", 300)
    center = M.centroid(poly)
    if not M.point_in_poly(center, poly):
        center = tuple(free_spot(model, room))
    x, y, w, d = M.bbox(poly)
    edges = room_edges_info(model, room)
    out = []

    def add(key, kind, ref, start, look_default, normal=None):
        pos, blocked = _into_room(model, room, start, center)
        aim = center
        if normal is not None:
            # От двери и окна смотрим между «прямо от стены» и «на середину помещения»:
            # так стена с проёмом остаётся за спиной, а в кадр попадает больше помещения.
            dx, dy = center[0] - pos[0], center[1] - pos[1]
            dist = math.hypot(dx, dy)
            if dist > 1:
                aim = (pos[0] + normal[0] + dx / dist, pos[1] + normal[1] + dy / dist)
        out.append({"key": key, "kind": kind, "ref": ref, "pos": pos,
                    "az": azimuth(pos, aim, look_default), "blocked": blocked})

    doors, windows = [], []
    for edge in edges:
        for op in edge["openings"]:
            start = (op["at"][0] + edge["n"][0] * inset, op["at"][1] + edge["n"][1] * inset)
            look = azimuth((0, 0), edge["n"])
            (windows if op["type"] == "window" else doors).append((op, start, look, edge["n"]))
    doors.sort(key=lambda t: (not t[0]["entrance"], str(t[0]["id"])))
    for op, start, look, normal in doors:
        add(str(op["id"]), "door", op["id"], start, look, normal)
    corners = {"NW": (x + inset, y + inset), "NE": (x + w - inset, y + inset),
               "SE": (x + w - inset, y + d - inset), "SW": (x + inset, y + d - inset)}
    for name in CORNERS:
        add(name, "corner", name, corners[name], 0)
    for op, start, look, normal in windows:
        add(str(op["id"]), "window", op["id"], start, look, normal)
    sides = {"N": ((x + w / 2, y + inset), 180), "E": ((x + w - inset, y + d / 2), 270),
             "S": ((x + w / 2, y + d - inset), 0), "W": ((x + inset, y + d / 2), 90)}
    for name in ("N", "E", "S", "W"):
        add(name, "side", name, sides[name][0], sides[name][1])
    spot = free_spot(model, room)
    look_at = windows[0][0]["at"] if windows else (center[0] + (1 if w >= d else 0), center[1] - (0 if w >= d else 1))
    out.append({"key": "C", "kind": "center", "ref": "C", "pos": spot,
                "az": azimuth(spot, look_at, 0), "blocked": False})
    seen, unique = set(), []
    for vp in out:
        if vp["key"] not in seen:
            seen.add(vp["key"])
            unique.append(vp)
    return unique


def viewpoint_label(vp: dict, cfg: dict) -> str:
    """Подпись точки обзора по шаблонам пакета."""
    ui = cfg.get("ui", {})
    kind = vp["kind"]
    if kind == "door":
        text = fill(ui.get("from_door", "{id}"), id=vp["ref"])
    elif kind == "window":
        text = fill(ui.get("from_window", "{id}"), id=vp["ref"])
    elif kind == "corner":
        text = fill(ui.get("from_corner", "{corner}"), corner=cfg.get("corners", {}).get(vp["ref"], vp["ref"]))
    elif kind == "side":
        text = fill(ui.get("from_side", "{side}"), side=cfg.get("side_walls", {}).get(vp["ref"], vp["ref"]))
    else:
        text = ui.get("from_center", vp["key"])
    if vp.get("blocked"):
        text += f" ({ui.get('blocked', 'blocked')})"
    return text


def material_color(model: dict, material_id, colors: dict) -> list:
    """Цвет отделки: поле color материала, правило пакета по названию, палитра по порядку."""
    default = colors.get("floor_default", "#d9cdb8")
    material = M.get(model, material_id) if material_id else None
    if not material:
        return rgb(default)
    if isinstance(material.get("color"), str):
        return rgb(material["color"], rgb(default))
    name = str(material.get("name", "")).lower()
    for rule in colors.get("materials", []):
        if any(str(m).lower() in name for m in rule.get("match", [])):
            return rgb(rule.get("color"), rgb(default))
    palette = colors.get("palette") or []
    if palette:
        ids = [m.get("id") for m in model.get("materials", [])]
        return rgb(palette[ids.index(material_id) % len(palette)] if material_id in ids else palette[0])
    return rgb(default)


def _product_name(product):
    if isinstance(product, dict):
        for key in ("name", "title", "model", "sku", "id"):
            if product.get(key):
                return str(product[key])
        return None
    if isinstance(product, str) and product.strip():
        return product.strip()
    return None


def _fixed_box(model, obj, cfg):
    spec = cfg.get("fixed_sizes", {}).get(obj.get("kind"), FIXED_FALLBACK)
    size = obj.get("size") or spec.get("size") or FIXED_FALLBACK["size"]
    z = spec.get("z") or FIXED_FALLBACK["z"]
    room = M.get(model, obj.get("room")) if obj.get("room") else None
    height = (room or {}).get("height") or model["meta"].get("ceiling_height", 2700)
    z0 = z[0] or 0
    z1 = height if z[1] is None else z[1]
    x, y = obj["at"]
    return [x - size[0] / 2, y - size[1] / 2, z0, x + size[0] / 2, y + size[1] / 2, z1]


def build_scene(model: dict, pack) -> dict:
    """Сцена для просмотрщика: всё, что нужно странице, одним словарём."""
    cfg = config(pack)
    colors = cfg["colors"]
    unit = unit_info(pack, cfg)
    area = area_info(pack)
    meta = model.get("meta", {})
    walls, skipped = wall_parts(model)
    bbox = M.model_bbox(model)
    height = max([w["h"] for w in walls] + [meta.get("ceiling_height", 2700)])

    rooms = []
    for room in model.get("rooms", []):
        if not _valid_room(room):
            skipped.append(room.get("id"))
            continue
        poly = room["polygon"]
        label = M.centroid(poly)
        if not M.point_in_poly(label, poly):
            label = free_spot(model, room)
        name = room.get("name") or pack.term("roles", room.get("role", "other"))
        area_value = M.poly_area(poly) / area["factor"]
        views = []
        for vp in viewpoints(model, room, cfg):
            views.append({"key": vp["key"], "kind": vp["kind"], "pos": vp["pos"], "az": vp["az"],
                          "blocked": vp["blocked"], "label": viewpoint_label(vp, cfg)})
        rooms.append({
            "id": room.get("id"), "name": name, "poly": [[p[0], p[1]] for p in poly],
            "tris": triangulate(poly),
            "color": material_color(model, (room.get("finish") or {}).get("floor"), colors),
            "label": [label[0], label[1]],
            "area": f"{fmt_num(area_value, 1, unit['decimal'])} {area['label']}",
            "height": room.get("height") or meta.get("ceiling_height", 2700),
            "views": views,
        })

    item_colors = colors.get("items", {})
    items = []
    for item in M.active(model.get("items", [])):
        if not _valid_item(item):
            skipped.append(item.get("id"))
            continue
        kind = item.get("kind", "other")
        z = item.get("z") or [0, 800]
        items.append({
            "id": item.get("id"), "name": item.get("name") or pack.term("items", kind),
            "kind": kind, "kind_name": pack.term("items", kind),
            "shape": SHAPES.get(kind, "box"), "room": item.get("room"),
            "rect": [item["rect"][0], item["rect"][1], item["rect"][2], item["rect"][3]],
            "front": item.get("front", "S") if item.get("front", "S") in M.SIDES else "S",
            "z": [z[0], z[1]], "status": item.get("status", "existing"),
            "color": rgb(item_colors.get(kind, item_colors.get("default", "#a9adb3"))),
            "product": _product_name(item.get("product")),
        })

    fixed_colors = colors.get("fixed", {})
    fixed = []
    for obj in model.get("fixed", []):
        at = obj.get("at")
        if not (isinstance(at, (list, tuple)) and len(at) == 2):
            continue
        fixed.append({"id": obj.get("id"), "name": pack.term("fixed", obj.get("kind", "")),
                      "box": _fixed_box(model, obj, cfg),
                      "color": rgb(fixed_colors.get(obj.get("kind"), fixed_colors.get("default", "#7d848c")))})

    wall_colors = colors.get("walls", {})
    scene = {
        "meta": {"name": meta.get("name", ""), "revision": meta.get("revision", 0),
                 "variant": meta.get("variant", ""), "sha": M.sha(model), "lang": meta.get("lang", "")},
        "unit": unit,
        "snap": max(1, int(cfg.get("snap_mm", 50))),
        "eye_height": cfg.get("eye_height_mm", 1500),
        "wall_cut": cfg.get("wall_cut_mm", 300),
        "fov": cfg.get("viewer_fov", DEFAULTS["viewer_fov"]),
        "bbox": bbox, "height": height,
        "colors": {
            "background": rgb(colors.get("background")), "base": rgb(colors.get("base")),
            "wall": rgb(wall_colors.get("existing")), "wall_new": rgb(wall_colors.get("new")),
            "wall_top": rgb(wall_colors.get("top")), "glass": rgb(wall_colors.get("glass")),
            "glass_alpha": wall_colors.get("glass_alpha", 0.4),
            "front": rgb(colors.get("front")), "selected": rgb(colors.get("selected")),
            "moved": rgb(colors.get("moved")), "warning": rgb(colors.get("warning")),
            "soft": rgb(colors.get("soft")), "water": rgb(colors.get("water")),
        },
        "walls": walls, "rooms": rooms, "fixed": fixed, "items": items,
        "ui": cfg.get("ui", {}), "sides": cfg.get("sides", {}),
        "skipped": [s for s in skipped if s],
    }
    return _scrub(scene)


# ---------- страница ----------

def build_html(model: dict, pack) -> str:
    """Самодостаточная страница просмотрщика со встроенной сценой."""
    scene = build_scene(model, pack)
    data = json.dumps(scene, ensure_ascii=False, separators=(",", ":"))
    data = data.replace("</", "<\\/").replace("<!--", "<\\u0021--")
    title = scene["meta"]["name"] or "3D"
    ui_title = scene["ui"].get("title")
    if ui_title:
        title = f"{title} — {ui_title}"
    page = PAGE.replace("__LANG__", html.escape(scene["meta"]["lang"] or "en", quote=True))
    page = page.replace("__TITLE__", html.escape(title))
    return page.replace("__SCENE_JSON__", data)


def extract_scene(page: str) -> dict:
    """Достаёт встроенную сцену из страницы (нужно тестам и проверкам)."""
    match = re.search(r'<script type="application/json" id="scene-data">(.*?)</script>', page, re.S)
    if not match:
        raise ValueError("в странице нет встроенной сцены")
    return json.loads(match.group(1))


def write(model: dict, pack, out_path) -> dict:
    """Пишет просмотрщик в файл и возвращает краткую сводку."""
    page = build_html(model, pack)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(page, encoding="utf-8")
    scene = extract_scene(page)
    return {"path": str(out_path), "bytes": len(page.encode("utf-8")),
            "revision": scene["meta"]["revision"], "sha": scene["meta"]["sha"],
            "rooms": len(scene["rooms"]), "items": len(scene["items"]), "walls": len(scene["walls"]),
            "skipped": scene["skipped"], "has_ui": bool(scene["ui"])}


PAGE = r"""<!DOCTYPE html>
<html lang="__LANG__">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<title>__TITLE__</title>
<style>
*{box-sizing:border-box}
html,body{margin:0;height:100%;overflow:hidden;font:14px/1.35 system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;color:#1f2328;background:#e9edf1}
[hidden]{display:none!important}
#app{display:flex;flex-direction:column;height:100%}
#bar{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;padding:7px 10px;background:#fff;border-bottom:1px solid #d0d7de;z-index:2}
#ttl{display:flex;gap:8px;align-items:baseline;margin-right:4px;max-width:100%}
#ttl b{font-weight:600;max-width:34ch;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#ttl span{color:#656d76;white-space:nowrap}
.grp{display:flex;gap:4px;align-items:center;flex-wrap:wrap}
.grp>span{color:#656d76;margin-right:2px}
button,select{font:inherit;color:inherit;background:#f6f8fa;border:1px solid #d0d7de;border-radius:6px;padding:4px 9px;cursor:pointer;min-height:30px}
button:hover{background:#eef1f4}
button.on{background:#1f2328;color:#fff;border-color:#1f2328}
button.gly{padding:4px 7px;min-width:30px}
button.pri{background:#1f6feb;border-color:#1f6feb;color:#fff}
button.pri:hover{background:#1a5fd0}
label.chk{display:flex;gap:4px;align-items:center;cursor:pointer;user-select:none}
#stage{position:relative;flex:1;min-height:0}
canvas{position:absolute;left:0;top:0;width:100%;height:100%;display:block}
#gl{touch-action:none;cursor:grab;outline:none}
#gl.drag{cursor:grabbing}
#gl.item{cursor:move}
#ov{pointer-events:none}
#hint{position:absolute;left:10px;right:10px;bottom:8px;text-align:center;pointer-events:none}
#hint span{display:inline-block;max-width:100%;background:rgba(255,255,255,.82);border-radius:8px;padding:4px 10px;color:#3d444d;font-size:12.5px}
#hint b{font-weight:400;color:#656d76;display:block}
#legend{position:absolute;left:10px;top:10px;background:rgba(255,255,255,.88);border:1px solid #d0d7de;border-radius:8px;padding:6px 9px;font-size:12px;pointer-events:none;max-width:260px}
#legend div{display:flex;gap:6px;align-items:center;margin:2px 0}
#legend i{display:inline-block;width:18px;height:8px;border-radius:2px;border:1px solid rgba(0,0,0,.25);flex:none}
.panel{position:absolute;background:#fff;border:1px solid #d0d7de;border-radius:10px;box-shadow:0 6px 24px rgba(31,35,40,.16);padding:12px 14px}
#card{right:10px;top:10px;width:290px;max-width:calc(100% - 20px)}
#card.left{right:auto;left:10px}
#card h3,#patch h3{margin:0 0 8px;font-size:15px}
#card dl{display:grid;grid-template-columns:minmax(0,auto) minmax(0,1fr);gap:3px 10px;margin:0 0 8px}
#card dt{color:#656d76}
#card dd{margin:0;text-align:right;font-variant-numeric:tabular-nums}
#card p,#patch p{margin:6px 0;font-size:12.5px;color:#3d444d}
#card p.warn,#patch li.warn{color:#b3261e}
.row{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
#patch{right:10px;top:10px;width:420px;max-width:calc(100% - 20px);max-height:calc(100% - 20px);overflow:auto}
#patch ul{margin:6px 0;padding-left:18px;font-size:13px}
#patch textarea{width:100%;height:150px;font:12px/1.35 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;border:1px solid #d0d7de;border-radius:6px;padding:6px;resize:vertical;white-space:pre}
#patch code{display:block;background:#f6f8fa;border:1px solid #d0d7de;border-radius:6px;padding:6px;font:12px/1.35 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;overflow-wrap:anywhere;user-select:all}
#badge{display:inline-block;min-width:18px;padding:0 5px;margin-left:5px;border-radius:9px;background:#d0d7de;color:#1f2328;font-size:12px;text-align:center}
#badge.on{background:#2e9e5b;color:#fff}
@media (max-width:640px){#legend{display:none}#ttl{max-width:100%}}
</style>
</head>
<body>
<div id="app">
 <div id="bar">
  <div id="ttl"></div>
  <div class="grp" id="g-views"></div>
  <div class="grp" id="g-room"></div>
  <div class="grp" id="g-opts"></div>
  <div class="grp" id="g-patch"></div>
 </div>
 <div id="stage">
  <canvas id="gl" tabindex="0"></canvas>
  <canvas id="ov"></canvas>
  <div id="legend"></div>
  <div id="hint"></div>
  <div id="card" class="panel" hidden></div>
  <div id="patch" class="panel" hidden></div>
 </div>
</div>
<script type="application/json" id="scene-data">__SCENE_JSON__</script>
<script>
(function () {
'use strict';
var S = JSON.parse(document.getElementById('scene-data').textContent);
var UI = S.ui || {}, COL = S.colors, D2R = Math.PI / 180;
function has(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }
function T(key, vars) {
  var s = has(UI, key) ? String(UI[key]) : key;
  if (vars) s = s.replace(/\{(\w+)\}/g, function (m, k) { return has(vars, k) ? vars[k] : m; });
  return s;
}
function $(id) { return document.getElementById(id); }
function mk(tag, cls, text) {
  var e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
function fmtLen(mm, bare) {
  var u = S.unit, s = (mm / u.factor).toFixed(u.digits);
  if (s.indexOf('.') >= 0) s = s.replace(/0+$/, '').replace(/\.$/, '');
  s = s.replace('.', u.decimal).replace('-', '\u2212');
  return bare ? s : s + '\u00a0' + u.label;
}
function mix(a, b, k) { return [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k]; }
function css(c, a) {
  return 'rgba(' + Math.round(c[0] * 255) + ',' + Math.round(c[1] * 255) + ',' + Math.round(c[2] * 255) + ',' + (a == null ? 1 : a) + ')';
}

// ---------- состояние ----------
var items = S.items.map(function (it) {
  return { id: it.id, name: it.name, kind: it.kind, kindName: it.kind_name, shape: it.shape, room: it.room,
    rect: it.rect.slice(), front: it.front, z: it.z.slice(), color: it.color, product: it.product,
    warn: null, o: { rect: it.rect.slice(), front: it.front, room: it.room } };
});
var roomsById = {};
S.rooms.forEach(function (r) { roomsById[r.id] = r; });
var bb = S.bbox, CX = bb[0] + bb[2] / 2, CY = bb[1] + bb[3] / 2;
var RAD = 0.5 * Math.sqrt(bb[2] * bb[2] + bb[3] * bb[3] + S.height * S.height) || 1000;
var cam = { mode: 'orbit', top: false, az: 315, el: 45, dist: RAD * 4, tx: CX, ty: CY, tz: 0,
  room: null, vp: null, ex: CX, ey: CY, raz: 0, rel: 8, rfov: S.fov.room };
var opt = { items: true, rooms: true, walls: 'auto' };
var selected = null, viewName = '';
var force2d = /(^|[#&])2d(&|$)/.test(location.hash);
var canvas = $('gl'), ov = $('ov'), og = ov.getContext('2d');
var gl = null, g2 = null, prog = null, vbuf = null, uM = null, dpr = 1, VW = 1, VH = 1;

// ---------- геометрия на плане ----------
function pointInPoly(x, y, poly) {
  var inside = false, n = poly.length;
  for (var i = 0; i < n; i++) {
    var a = poly[i], b = poly[(i + 1) % n];
    if ((a[1] > y) !== (b[1] > y)) {
      var xin = (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0];
      if (x < xin) inside = !inside;
    }
  }
  return inside;
}
function roomAt(x, y) {
  for (var i = 0; i < S.rooms.length; i++) if (pointInPoly(x, y, S.rooms[i].poly)) return S.rooms[i];
  return null;
}
function rectInPoly(rc, poly) {
  var t = 1, x = rc[0], y = rc[1], w = rc[2], d = rc[3];
  return pointInPoly(x + t, y + t, poly) && pointInPoly(x + w - t, y + t, poly) &&
    pointInPoly(x + w - t, y + d - t, poly) && pointInPoly(x + t, y + d - t, poly);
}
function changed(it) {
  return it.front !== it.o.front || it.rect[0] !== it.o.rect[0] || it.rect[1] !== it.o.rect[1];
}
function check(it) {
  // Подсказка до отправки агенту; решение принимают проверки набора.
  it.warn = null;
  if (!changed(it)) return;
  var r = roomAt(it.rect[0] + it.rect[2] / 2, it.rect[1] + it.rect[3] / 2);
  it.room = r ? r.id : it.o.room;
  var msgs = [];
  if (!r || !rectInPoly(it.rect, r.poly)) msgs.push(T('warn_outside'));
  items.forEach(function (o) {
    if (o === it) return;
    var a = it.rect, b = o.rect;
    if (a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3] &&
        it.z[0] < o.z[1] && o.z[0] < it.z[1]) msgs.push(T('warn_overlap', { other: o.id + ' ' + o.name }));
  });
  if (msgs.length) it.warn = msgs;
}

// ---------- камера ----------
function camera() {
  var room = cam.mode === 'room';
  var az = room ? cam.raz : cam.az;
  var el = room ? cam.rel : (cam.top ? 90 : cam.el);
  var fov = room ? cam.rfov : (cam.top ? S.fov.top : S.fov.orbit);
  var sa = Math.sin(az * D2R), ca = Math.cos(az * D2R), se = Math.sin(el * D2R), ce = Math.cos(el * D2R);
  var f = [sa * ce, -se, -ca * ce], r = [ca, 0, sa];
  var u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]];
  var eye, near, far;
  if (room) {
    eye = [cam.ex, S.eye_height, cam.ey]; near = 40; far = 80000;
  } else {
    var d = cam.dist;
    eye = [cam.tx - f[0] * d, cam.tz - f[1] * d, cam.ty - f[2] * d];
    var dc = Math.sqrt(Math.pow(eye[0] - CX, 2) + Math.pow(eye[1] - S.height / 2, 2) + Math.pow(eye[2] - CY, 2));
    near = Math.max(dc - RAD * 1.4, 60); far = dc + RAD * 1.4;
  }
  return { eye: eye, r: r, u: u, f: f, tf: Math.tan(fov * D2R / 2), aspect: VW / VH, near: near, far: far,
    w: VW, h: VH, fh: [sa * ce, -ca * ce], room: room };
}
function toCam(c, p) {
  var x = p[0] - c.eye[0], y = p[1] - c.eye[1], z = p[2] - c.eye[2];
  return [x * c.r[0] + y * c.r[1] + z * c.r[2], x * c.u[0] + y * c.u[1] + z * c.u[2], x * c.f[0] + y * c.f[1] + z * c.f[2]];
}
function toScreen(c, q) {
  return [(q[0] / (q[2] * c.tf * c.aspect) * 0.5 + 0.5) * c.w, (0.5 - q[1] / (q[2] * c.tf) * 0.5) * c.h];
}
function project(c, p) {
  var q = toCam(c, p);
  return q[2] <= c.near ? null : toScreen(c, q);
}
function ray(c, sx, sy) {
  var nx = (sx / c.w * 2 - 1) * c.tf * c.aspect, ny = (1 - sy / c.h * 2) * c.tf;
  return { o: c.eye, d: [c.f[0] + c.r[0] * nx + c.u[0] * ny, c.f[1] + c.r[1] * nx + c.u[1] * ny, c.f[2] + c.r[2] * nx + c.u[2] * ny] };
}
function groundPoint(c, sx, sy, z) {
  var ry = ray(c, sx, sy);
  if (Math.abs(ry.d[1]) < 1e-9) return null;
  var t = (z - ry.o[1]) / ry.d[1];
  return t > 0 ? [ry.o[0] + ry.d[0] * t, ry.o[2] + ry.d[2] * t] : null;
}
function mvp(c) {
  var r = c.r, u = c.u, f = c.f, e = c.eye;
  var V = [r[0], u[0], -f[0], 0, r[1], u[1], -f[1], 0, r[2], u[2], -f[2], 0,
    -(r[0] * e[0] + r[1] * e[1] + r[2] * e[2]), -(u[0] * e[0] + u[1] * e[1] + u[2] * e[2]), f[0] * e[0] + f[1] * e[1] + f[2] * e[2], 1];
  var a = 1 / c.tf, n = c.near, fr = c.far;
  var P = [a / c.aspect, 0, 0, 0, 0, a, 0, 0, 0, 0, (fr + n) / (n - fr), -1, 0, 0, 2 * fr * n / (n - fr), 0];
  var o = new Float32Array(16);
  for (var i = 0; i < 4; i++) for (var j = 0; j < 4; j++) {
    var s = 0;
    for (var k = 0; k < 4; k++) s += P[k * 4 + j] * V[i * 4 + k];
    o[i * 4 + j] = s;
  }
  return o;
}
function fit() {
  var c = camera();
  var t = Math.min(c.tf, c.tf * c.aspect);
  var half = cam.top ? Math.max(bb[3] / 2 / c.tf, bb[2] / 2 / (c.tf * c.aspect)) * 1.12 + S.height
    : RAD / Math.sin(Math.atan(t)) * 1.02;
  cam.dist = half; cam.tx = CX; cam.ty = CY; cam.tz = cam.top ? 0 : S.height * 0.25;
}

// ---------- грани сцены ----------
var L = [-0.342, 0.830, 0.440], faces = [];
function face(p, n, col, alpha) {
  var k = 0.62 + 0.38 * (n[0] * L[0] + n[1] * L[1] + n[2] * L[2]);
  faces.push({ p: p, c: [col[0] * k, col[1] * k, col[2] * k], a: alpha == null ? 1 : alpha });
}
function box(b, col, alpha, topCol) {
  var x0 = b[0], y0 = b[1], z0 = b[2], x1 = b[3], y1 = b[4], z1 = b[5];
  face([[x0, z1, y0], [x1, z1, y0], [x1, z1, y1], [x0, z1, y1]], [0, 1, 0], topCol || col, alpha);
  if (z0 > 0.5) face([[x0, z0, y0], [x1, z0, y0], [x1, z0, y1], [x0, z0, y1]], [0, -1, 0], col, alpha);
  face([[x0, z0, y0], [x1, z0, y0], [x1, z1, y0], [x0, z1, y0]], [0, 0, -1], col, alpha);
  face([[x0, z0, y1], [x1, z0, y1], [x1, z1, y1], [x0, z1, y1]], [0, 0, 1], col, alpha);
  face([[x0, z0, y0], [x0, z0, y1], [x0, z1, y1], [x0, z1, y0]], [-1, 0, 0], col, alpha);
  face([[x1, z0, y0], [x1, z0, y1], [x1, z1, y1], [x1, z1, y0]], [1, 0, 0], col, alpha);
}
function wallLow(w, c) {
  if (c.room || opt.walls === 'full') return false;
  if (opt.walls === 'low') return true;
  // Срезаем стену, если за ней, по направлению взгляда, лежит пол помещения.
  var d = w.axis === 'h' ? c.fh[1] : c.fh[0];
  if (Math.abs(d) < 0.15) return false;
  var s = d > 0 ? 1 : -1, off = s * (w.t / 2 + 150), ks = [0.15, 0.5, 0.85];
  for (var i = 0; i < ks.length; i++) {
    var a = w.lo + (w.hi - w.lo) * ks[i];
    if (w.axis === 'h' ? roomAt(a, w.pos + off) : roomAt(w.pos + off, a)) return true;
  }
  return false;
}
function emitItem(it) {
  var X = it.rect[0], Y = it.rect[1], fr = it.front, ns = fr === 'N' || fr === 'S';
  var W = ns ? it.rect[2] : it.rect[3], D = ns ? it.rect[3] : it.rect[2];
  var z0 = it.z[0], H = Math.max(it.z[1] - it.z[0], 1), z1 = z0 + H;
  var col = it.color;
  if (it.warn) col = mix(col, COL.warning, 0.6);
  else if (it === selected) col = mix(col, COL.selected, 0.4);
  var lite = mix(col, COL.soft, 0.5), dark = mix(col, [0, 0, 0], 0.28);
  var soft = (it.warn || it === selected) ? mix(COL.soft, col, 0.35) : COL.soft;
  function part(u0, u1, v0, v1, a, b, cl, alpha) {
    var x0, x1, y0, y1;
    if (fr === 'S') { x0 = X + u0; x1 = X + u1; y0 = Y + v0; y1 = Y + v1; }
    else if (fr === 'N') { x0 = X + W - u1; x1 = X + W - u0; y0 = Y + D - v1; y1 = Y + D - v0; }
    else if (fr === 'E') { x0 = X + v0; x1 = X + v1; y0 = Y + W - u1; y1 = Y + W - u0; }
    else { x0 = X + D - v1; x1 = X + D - v0; y0 = Y + u0; y1 = Y + u1; }
    box([x0, y0, a, x1, y1, b], cl, alpha);
  }
  var fz = z1, sh = it.shape, t, n, i;
  if (sh === 'bed') {
    var hb = Math.min(80, D * 0.06), base = z0 + H * 0.55, mat = z0 + H * 0.84;
    part(0, W, 0, hb, z0, z1, dark);
    part(0, W, hb, D, z0, base, col);
    part(30, W - 30, hb, D - 30, base, mat, soft);
    part(30, W - 30, hb + (D - hb) * 0.38, D - 30, mat, mat + H * 0.05, lite);
    n = W >= 1200 ? 2 : 1;
    var pw = (W - 60 - (n + 1) * 60) / n, pd = Math.min(420, D * 0.2);
    for (i = 0; i < n; i++) part(30 + 60 + i * (pw + 60), 30 + 60 + i * (pw + 60) + pw, hb + 50, hb + 50 + pd, mat, z1, soft);
    fz = base;
  } else if (sh === 'sofa') {
    var bk = D * 0.28, seat = z0 + H * 0.48, aw = Math.min(180, W * 0.12);
    part(0, W, 0, bk, z0, z1, col);
    part(aw, W - aw, bk, D, z0, seat, col);
    part(0, aw, bk, D, z0, z0 + H * 0.7, dark);
    part(W - aw, W, bk, D, z0, z0 + H * 0.7, dark);
    part(aw + 15, W - aw - 15, bk, D - 25, seat, seat + H * 0.09, lite);
    fz = seat;
  } else if (sh === 'toilet') {
    var tk = D * 0.28, bowl = z0 + H * 0.5;
    part(W * 0.04, W * 0.96, 0, tk, z0, z1, col);
    part(W * 0.12, W * 0.88, tk, D, z0, bowl, col);
    part(W * 0.08, W * 0.92, tk, D, bowl, bowl + H * 0.05, lite);
    fz = bowl;
  } else if (sh === 'bathtub') {
    t = Math.min(70, Math.min(W, D) * 0.12);
    part(0, W, 0, t, z0, z1, col); part(0, W, D - t, D, z0, z1, col);
    part(0, t, t, D - t, z0, z1, col); part(W - t, W, t, D - t, z0, z1, col);
    part(t, W - t, t, D - t, z0, z0 + H * 0.45, mix(COL.water, col, (it.warn || it === selected) ? 0.5 : 0.15));
  } else if (sh === 'table') {
    t = Math.min(45, H * 0.12); var lg = Math.min(60, W * 0.08, D * 0.08), m = Math.min(50, W * 0.05, D * 0.05);
    part(0, W, 0, D, z1 - t, z1, col);
    part(m, m + lg, m, m + lg, z0, z1 - t, dark); part(W - m - lg, W - m, m, m + lg, z0, z1 - t, dark);
    part(m, m + lg, D - m - lg, D - m, z0, z1 - t, dark); part(W - m - lg, W - m, D - m - lg, D - m, z0, z1 - t, dark);
  } else if (sh === 'counter') {
    t = Math.min(40, H * 0.08);
    part(0, W, 0, D - 20, z0, z1 - t, col);
    part(0, W, 0, D, z1 - t, z1, mix(dark, COL.soft, 0.25));
  } else {
    part(0, W, 0, D, z0, z1, col);
  }
  // Лицевая сторона: тёмная кромка по верхнему переднему ребру.
  part(W * 0.08, W * 0.92, D - 50, D + 8, Math.max(z0, fz - 50), fz + 8, COL.front);
}
function buildFaces(c) {
  faces = [];
  face([[bb[0], -30, bb[1]], [bb[0] + bb[2], -30, bb[1]], [bb[0] + bb[2], -30, bb[1] + bb[3]], [bb[0], -30, bb[1] + bb[3]]], [0, 1, 0], COL.base);
  S.rooms.forEach(function (r) {
    r.tris.forEach(function (t) {
      face([[t[0][0], 0, t[0][1]], [t[1][0], 0, t[1][1]], [t[2][0], 0, t[2][1]]], [0, 1, 0], r.color);
    });
  });
  S.walls.forEach(function (w) {
    var low = w.low = wallLow(w, c), col = w['new'] ? COL.wall_new : COL.wall, cut = S.wall_cut;
    w.boxes.forEach(function (b) {
      if (low) {
        if (b[2] >= cut) return;
        box([b[0], b[1], b[2], b[3], b[4], Math.min(b[5], cut)], col, 1, COL.wall_top);
      } else box(b, col, 1, b[5] >= w.h - 1 ? COL.wall_top : null);
    });
    if (!low) w.glass.forEach(function (g) { box(g, COL.glass, COL.glass_alpha); });
  });
  S.fixed.forEach(function (f) { box(f.box, f.color); });
  items.forEach(emitItem);
  items.forEach(function (it) {
    if (!changed(it)) return;
    var o = it.o.rect;
    face([[o[0], 6, o[1]], [o[0] + o[2], 6, o[1]], [o[0] + o[2], 6, o[1] + o[3]], [o[0], 6, o[1] + o[3]]], [0, 1, 0], COL.moved, 0.45);
  });
}

// ---------- вывод: WebGL и запасной Canvas 2D ----------
function initGL() {
  if (force2d) return false;
  try {
    gl = canvas.getContext('webgl', { alpha: false, antialias: true, depth: true }) ||
      canvas.getContext('experimental-webgl', { alpha: false, antialias: true, depth: true });
  } catch (e) { gl = null; }
  if (!gl) return false;
  function sh(type, src) {
    var s = gl.createShader(type);
    gl.shaderSource(s, src); gl.compileShader(s);
    return gl.getShaderParameter(s, gl.COMPILE_STATUS) ? s : null;
  }
  var vs = sh(gl.VERTEX_SHADER, 'attribute vec3 p;attribute vec4 c;uniform mat4 m;varying vec4 v;void main(){v=c;gl_Position=m*vec4(p,1.0);}');
  var fs = sh(gl.FRAGMENT_SHADER, 'precision mediump float;varying vec4 v;void main(){gl_FragColor=v;}');
  if (!vs || !fs) { gl = null; return false; }
  prog = gl.createProgram();
  gl.attachShader(prog, vs); gl.attachShader(prog, fs);
  gl.bindAttribLocation(prog, 0, 'p'); gl.bindAttribLocation(prog, 1, 'c');
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) { gl = null; return false; }
  gl.useProgram(prog);
  uM = gl.getUniformLocation(prog, 'm');
  vbuf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, vbuf);
  gl.enableVertexAttribArray(0); gl.enableVertexAttribArray(1);
  gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 28, 0);
  gl.vertexAttribPointer(1, 4, gl.FLOAT, false, 28, 12);
  gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LEQUAL);
  gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
  return true;
}
function dist2(c, fc) {
  var x = 0, y = 0, z = 0, n = fc.p.length;
  for (var i = 0; i < n; i++) { x += fc.p[i][0]; y += fc.p[i][1]; z += fc.p[i][2]; }
  x = x / n - c.eye[0]; y = y / n - c.eye[1]; z = z / n - c.eye[2];
  return x * x + y * y + z * z;
}
function drawGL(c) {
  var solid = [], clear = [], i, j, k;
  for (i = 0; i < faces.length; i++) (faces[i].a < 1 ? clear : solid).push(faces[i]);
  clear.forEach(function (fc) { fc.d = dist2(c, fc); });
  clear.sort(function (a, b) { return b.d - a.d; });
  var all = solid.concat(clear), nv = 0, nSolid = 0;
  for (i = 0; i < all.length; i++) { nv += (all[i].p.length - 2) * 3; if (i === solid.length - 1) nSolid = nv; }
  var buf = new Float32Array(nv * 7), o = 0;
  for (i = 0; i < all.length; i++) {
    var fc = all[i], p = fc.p;
    for (j = 1; j < p.length - 1; j++) {
      var tri = [p[0], p[j], p[j + 1]];
      for (k = 0; k < 3; k++) {
        buf[o++] = tri[k][0]; buf[o++] = tri[k][1]; buf[o++] = tri[k][2];
        buf[o++] = fc.c[0]; buf[o++] = fc.c[1]; buf[o++] = fc.c[2]; buf[o++] = fc.a;
      }
    }
  }
  gl.viewport(0, 0, canvas.width, canvas.height);
  gl.clearColor(COL.background[0], COL.background[1], COL.background[2], 1);
  gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
  gl.bufferData(gl.ARRAY_BUFFER, buf, gl.DYNAMIC_DRAW);
  gl.uniformMatrix4fv(uM, false, mvp(c));
  gl.disable(gl.BLEND); gl.depthMask(true);
  gl.drawArrays(gl.TRIANGLES, 0, nSolid);
  if (nv > nSolid) {
    gl.enable(gl.BLEND); gl.depthMask(false);
    gl.drawArrays(gl.TRIANGLES, nSolid, nv - nSolid);
    gl.depthMask(true);
  }
}
function clipNear(q, near) {
  var out = [], n = q.length;
  for (var i = 0; i < n; i++) {
    var a = q[i], b = q[(i + 1) % n], ina = a[2] > near, inb = b[2] > near;
    if (ina) out.push(a);
    if (ina !== inb) {
      var t = (near - a[2]) / (b[2] - a[2]);
      out.push([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, near]);
    }
  }
  return out;
}
function draw2d(c) {
  var g = g2, list = [];
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.fillStyle = css(COL.background); g.fillRect(0, 0, c.w, c.h);
  faces.forEach(function (fc) {
    var q = clipNear(fc.p.map(function (p) { return toCam(c, p); }), c.near);
    if (q.length < 3) return;
    var z = 0;
    q.forEach(function (v) { z = Math.max(z, v[0] * v[0] + v[1] * v[1] + v[2] * v[2]); });
    list.push({ s: q.map(function (v) { return toScreen(c, v); }), z: z + dist2(c, fc), c: fc.c, a: fc.a });
  });
  list.sort(function (a, b) { return b.z - a.z; });
  g.lineWidth = 0.6; g.lineJoin = 'round';
  list.forEach(function (f) {
    g.beginPath();
    f.s.forEach(function (p, i) { if (i) g.lineTo(p[0], p[1]); else g.moveTo(p[0], p[1]); });
    g.closePath();
    g.fillStyle = g.strokeStyle = css(f.c, f.a);
    g.fill();
    if (f.a >= 1) g.stroke();
  });
}

// ---------- лучи: выбор предмета и заслонённые подписи ----------
function rayBox(o, d, x0, y0, z0, x1, y1, z1) {
  // Луч в осях сцены (x, высота, y) против коробки в осях модели; расстояние вдоль луча или null.
  var lo = [x0, z0, y0], hi = [x1, z1, y1], t0 = 0, t1 = Infinity;
  for (var a = 0; a < 3; a++) {
    if (Math.abs(d[a]) < 1e-9) { if (o[a] < lo[a] || o[a] > hi[a]) return null; continue; }
    var ta = (lo[a] - o[a]) / d[a], tb = (hi[a] - o[a]) / d[a];
    if (ta > tb) { var q = ta; ta = tb; tb = q; }
    t0 = Math.max(t0, ta); t1 = Math.min(t1, tb);
    if (t0 > t1) return null;
  }
  return t0;
}
function hidden(c, pt, self) {
  var o = c.eye, d = [pt[0] - o[0], pt[1] - o[1], pt[2] - o[2]], i, j, t, b;
  for (i = 0; i < items.length; i++) {
    var it = items[i];
    if (it === self) continue;
    t = rayBox(o, d, it.rect[0], it.rect[1], it.z[0], it.rect[0] + it.rect[2], it.rect[1] + it.rect[3], it.z[1]);
    if (t != null && t < 0.995) return true;
  }
  for (i = 0; i < S.walls.length; i++) {
    var w = S.walls[i];
    for (j = 0; j < w.boxes.length; j++) {
      b = w.boxes[j];
      if (w.low && b[2] >= S.wall_cut) continue;
      t = rayBox(o, d, b[0], b[1], b[2], b[3], b[4], w.low ? Math.min(b[5], S.wall_cut) : b[5]);
      if (t != null && t < 0.995) return true;
    }
  }
  return false;
}

// ---------- подписи поверх сцены ----------
function pill(x, y, text, bg, fg, bold) {
  og.font = (bold ? '600 ' : '') + '12px system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif';
  var w = og.measureText(text).width + 10, h = 18;
  og.fillStyle = bg;
  og.beginPath();
  if (og.roundRect) og.roundRect(x - w / 2, y - h / 2, w, h, 5); else og.rect(x - w / 2, y - h / 2, w, h);
  og.fill();
  og.fillStyle = fg; og.textAlign = 'center'; og.textBaseline = 'middle';
  og.fillText(text, x, y + 0.5);
}
function drawOverlay(c) {
  og.setTransform(dpr, 0, 0, dpr, 0, 0);
  og.clearRect(0, 0, c.w, c.h);
  var p;
  if (opt.rooms && !c.room) S.rooms.forEach(function (r) {
    p = project(c, [r.label[0], 0, r.label[1]]);
    if (!p) return;
    og.font = '600 13px system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif';
    og.textAlign = 'center'; og.textBaseline = 'middle';
    og.lineWidth = 3; og.strokeStyle = 'rgba(255,255,255,.85)'; og.fillStyle = '#1f2328';
    og.strokeText(r.name, p[0], p[1] - 8); og.fillText(r.name, p[0], p[1] - 8);
    og.font = '12px system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif';
    og.strokeText(r.area, p[0], p[1] + 8); og.fillStyle = '#3d444d'; og.fillText(r.area, p[0], p[1] + 8);
  });
  if (selected) {
    var b = selected.rect, z0 = selected.z[0], z1 = selected.z[1];
    var cs = [[b[0], z0, b[1]], [b[0] + b[2], z0, b[1]], [b[0] + b[2], z0, b[1] + b[3]], [b[0], z0, b[1] + b[3]],
      [b[0], z1, b[1]], [b[0] + b[2], z1, b[1]], [b[0] + b[2], z1, b[1] + b[3]], [b[0], z1, b[1] + b[3]]].map(function (v) { return project(c, v); });
    var ed = [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]];
    og.lineWidth = 1.6; og.strokeStyle = css(selected.warn ? COL.warning : COL.selected);
    og.beginPath();
    ed.forEach(function (e) { if (cs[e[0]] && cs[e[1]]) { og.moveTo(cs[e[0]][0], cs[e[0]][1]); og.lineTo(cs[e[1]][0], cs[e[1]][1]); } });
    og.stroke();
  }
  if (opt.items) items.forEach(function (it) {
    if (c.room && it.room !== cam.room) return;
    var top = [it.rect[0] + it.rect[2] / 2, it.z[1], it.rect[1] + it.rect[3] / 2];
    p = project(c, top);
    if (!p) return;
    var bg = it.warn ? css(COL.warning, 0.95) : it === selected ? css(COL.selected, 0.95) : changed(it) ? css(COL.moved, 0.95) : 'rgba(31,35,40,.82)';
    // Подпись предмета, заслонённого стеной или другим предметом, бледнее: видно, что он позади.
    og.globalAlpha = it !== selected && hidden(c, top, it) ? 0.28 : 1;
    pill(p[0], p[1], it.id, bg, '#fff', it === selected);
    og.globalAlpha = 1;
  });
}

// ---------- кадр ----------
var dirty = false;
function render() {
  dirty = false;
  var c = camera();
  buildFaces(c);
  if (gl) drawGL(c); else draw2d(c);
  drawOverlay(c);
}
function redraw() {
  if (dirty) return;
  dirty = true;
  (window.requestAnimationFrame || function (f) { return setTimeout(f, 16); })(render);
}
function resize() {
  var st = $('stage');
  VW = Math.max(st.clientWidth, 1); VH = Math.max(st.clientHeight, 1);
  dpr = Math.min(window.devicePixelRatio || 1, 2);
  [canvas, ov].forEach(function (cv) { cv.width = Math.round(VW * dpr); cv.height = Math.round(VH * dpr); });
  redraw();
}

// ---------- виды ----------
function setView(name, arg, arg2) {
  viewName = name;
  if (name === 'room') {
    var r = roomsById[arg] || roomsById[cam.room] || S.rooms[0];
    if (!r) return;
    var vp = null;
    r.views.forEach(function (v) { if (v.key === arg2) vp = v; });
    if (!vp) r.views.forEach(function (v) { if (!vp && !v.blocked) vp = v; });
    vp = vp || r.views[0] || { key: 'C', pos: r.label, az: 0 };
    cam.mode = 'room'; cam.top = false; cam.room = r.id; cam.vp = vp.key;
    cam.ex = vp.pos[0]; cam.ey = vp.pos[1]; cam.raz = vp.az; cam.rel = 12; cam.rfov = S.fov.room;
  } else {
    cam.mode = 'orbit'; cam.top = name === 'top';
    if (cam.top) cam.az = 0;
    else { cam.az = { nw: 135, ne: 225, se: 315, sw: 45 }[arg] || 315; cam.el = 45; viewName = 'iso-' + (arg || 'se'); }
    fit();
  }
  syncUI();
  redraw();
}

// ---------- правки: перенос и поворот ----------
var CW = { N: 'E', E: 'S', S: 'W', W: 'N' };
function afterChange(it) { items.forEach(check); if (it === selected) showCard(it); refreshPatch(); redraw(); }
function rotateItem(it) {
  var x = it.rect[0], y = it.rect[1], w = it.rect[2], d = it.rect[3], cx = x + w / 2, cy = y + d / 2;
  it.front = CW[it.front] || 'S';
  it.rect = [Math.round(cx - d / 2), Math.round(cy - w / 2), d, w];
  afterChange(it);
}
function restoreItem(it) {
  it.rect = it.o.rect.slice(); it.front = it.o.front; it.room = it.o.room;
  afterChange(it);
}
function dragTo(it, start, dx, dy) {
  var s = S.snap, w = it.rect[2], d = it.rect[3];
  var x = start[0] + Math.round(dx / s) * s, y = start[1] + Math.round(dy / s) * s;
  // Привязка к сторонам помещения: предмет прилипает вплотную к стене.
  var r = roomAt(x + w / 2, y + d / 2);
  if (r) {
    var n = r.poly.length, bx = s * 0.8, by = s * 0.8, i, a, b, lo, hi, e;
    for (i = 0; i < n; i++) {
      a = r.poly[i]; b = r.poly[(i + 1) % n];
      if (a[0] === b[0]) {
        lo = Math.min(a[1], b[1]); hi = Math.max(a[1], b[1]);
        if (y + d <= lo || y >= hi) continue;
        e = a[0];
        if (Math.abs(x - e) <= bx) { bx = Math.abs(x - e) - 1e-6; x = e; }
        else if (Math.abs(x + w - e) <= bx) { bx = Math.abs(x + w - e) - 1e-6; x = e - w; }
      } else if (a[1] === b[1]) {
        lo = Math.min(a[0], b[0]); hi = Math.max(a[0], b[0]);
        if (x + w <= lo || x >= hi) continue;
        e = a[1];
        if (Math.abs(y - e) <= by) { by = Math.abs(y - e) - 1e-6; y = e; }
        else if (Math.abs(y + d - e) <= by) { by = Math.abs(y + d - e) - 1e-6; y = e - d; }
      }
    }
  }
  x = Math.round(x); y = Math.round(y);
  if (x === it.rect[0] && y === it.rect[1]) return;
  it.rect = [x, y, w, d];
  afterChange(it);
}
function buildOps() {
  var ops = [];
  items.forEach(function (it) {
    if (!changed(it)) return;
    if (it.front !== it.o.front) ops.push({ op: 'rotate', id: it.id, front: it.front });
    ops.push({ op: 'move', id: it.id, x: it.rect[0], y: it.rect[1] });
  });
  return ops;
}
function describe(it) {
  var out = [], o = it.o.rect;
  if (it.front !== it.o.front) out.push(T('patch_rotate', { id: it.id, name: it.name, front: (S.sides || {})[it.front] || it.front }));
  var dx = Math.round(it.rect[0] + it.rect[2] / 2 - o[0] - o[2] / 2), dy = Math.round(it.rect[1] + it.rect[3] / 2 - o[1] - o[3] / 2);
  var v = { id: it.id, name: it.name, dx: fmtLen(Math.abs(dx)), dy: fmtLen(Math.abs(dy)),
    dir_x: T(dx > 0 ? 'dir_e' : 'dir_w'), dir_y: T(dy > 0 ? 'dir_s' : 'dir_n') };
  if (dx && dy) out.push(T('patch_move', v)); else if (dx) out.push(T('patch_move_x', v)); else if (dy) out.push(T('patch_move_y', v));
  return out;
}
function patchText() { return JSON.stringify(buildOps(), null, 1); }

// ---------- карточка предмета ----------
function showCard(it) {
  var card = $('card');
  card.textContent = '';
  if (!it) { card.hidden = true; return; }
  $('patch').hidden = true;
  var ns = it.front === 'N' || it.front === 'S';
  var w = ns ? it.rect[2] : it.rect[3], d = ns ? it.rect[3] : it.rect[2];
  card.appendChild(mk('h3', '', it.id + ' · ' + it.name));
  var dl = mk('dl');
  function row(k, v) { dl.appendChild(mk('dt', '', T(k))); dl.appendChild(mk('dd', '', v)); }
  row('card_id', it.id);
  row('card_name', it.name);
  row('card_kind', it.kindName);
  row('card_size', fmtLen(w, true) + '\u00a0×\u00a0' + fmtLen(d, true) + '\u00a0×\u00a0' + fmtLen(it.z[1] - it.z[0]));
  if (it.z[0] > 0) row('card_raised', fmtLen(it.z[0]));
  row('card_room', (roomsById[it.room] ? roomsById[it.room].name + ' · ' : '') + it.room);
  row('card_front', (S.sides || {})[it.front] || it.front);
  if (it.product) row('card_product', it.product);
  card.appendChild(dl);
  if (changed(it)) card.appendChild(mk('p', '', T('card_changed')));
  (it.warn || []).forEach(function (m) { card.appendChild(mk('p', 'warn', m)); });
  if (!cam.top || cam.mode === 'room') card.appendChild(mk('p', '', T('card_drag_hint')));
  var rowEl = mk('div', 'row'), b;
  b = mk('button', '', T('card_rotate')); b.onclick = function () { rotateItem(it); }; rowEl.appendChild(b);
  if (changed(it)) { b = mk('button', '', T('card_undo')); b.onclick = function () { restoreItem(it); }; rowEl.appendChild(b); }
  b = mk('button', '', T('card_close')); b.onclick = function () { select(null); }; rowEl.appendChild(b);
  card.appendChild(rowEl);
  card.hidden = false;
}
function placeCard() {
  // Карточка встаёт с той стороны, где она не закрывает выбранный предмет.
  if (!selected) return;
  var p = project(camera(), [selected.rect[0] + selected.rect[2] / 2, selected.z[1], selected.rect[1] + selected.rect[3] / 2]);
  $('card').className = 'panel' + (p && p[0] > VW / 2 ? ' left' : '');
}
function select(it) { selected = it; placeCard(); showCard(it); redraw(); }

// ---------- панель изменений ----------
function refreshPatch() {
  var n = items.filter(changed).length, badge = $('badge');
  badge.textContent = n; badge.className = n ? 'on' : '';
  var lg = $('lg-ghost'); if (lg) lg.hidden = !n;
  if (!$('patch').hidden) showPatch();
}
function showPatch() {
  var box = $('patch');
  box.textContent = '';
  $('card').hidden = true;
  box.appendChild(mk('h3', '', T('patch_title')));
  box.appendChild(mk('p', '', T('patch_intro', { revision: T('revision', { n: S.meta.revision }) })));
  var list = items.filter(changed), b, row = mk('div', 'row');
  if (!list.length) box.appendChild(mk('p', '', T('patch_empty')));
  else {
    var ul = mk('ul');
    list.forEach(function (it) {
      describe(it).forEach(function (line) { ul.appendChild(mk('li', '', line)); });
      (it.warn || []).forEach(function (m) { ul.appendChild(mk('li', 'warn', it.id + ': ' + m)); });
    });
    box.appendChild(ul);
    var ta = mk('textarea'); ta.readOnly = true; ta.id = 'patch-json'; ta.value = patchText(); ta.spellcheck = false;
    box.appendChild(ta);
    box.appendChild(mk('code', '', T('patch_command')));
    b = mk('button', 'pri', T('patch_copy')); b.id = 'patch-copy';
    b.onclick = function () {
      var btn = this;
      function done(ok) { btn.textContent = T(ok ? 'patch_copied' : 'patch_copy_failed'); setTimeout(function () { btn.textContent = T('patch_copy'); }, 2500); }
      function manual() { ta.focus(); ta.select(); var ok = false; try { ok = document.execCommand('copy'); } catch (e) {} done(ok); }
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(ta.value).then(function () { done(true); }, manual);
      else manual();
    };
    row.appendChild(b);
    b = mk('button', '', T('patch_save')); b.id = 'patch-save';
    b.onclick = function () {
      var url = URL.createObjectURL(new Blob([ta.value + '\n'], { type: 'application/json' }));
      var a = mk('a'); a.href = url; a.download = 'patch.json';
      document.body.appendChild(a); a.click(); document.body.removeChild(a);
      setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    };
    row.appendChild(b);
    b = mk('button', '', T('patch_reset')); b.id = 'patch-reset';
    b.onclick = function () {
      items.forEach(function (it) { it.rect = it.o.rect.slice(); it.front = it.o.front; it.room = it.o.room; it.warn = null; });
      refreshPatch(); redraw();
    };
    row.appendChild(b);
  }
  b = mk('button', '', T('patch_close')); b.onclick = function () { box.hidden = true; };
  row.appendChild(b);
  box.appendChild(row);
  box.hidden = false;
}

// ---------- панель управления ----------
var btn = {};
function syncUI() {
  Object.keys(btn).forEach(function (k) { btn[k].className = btn[k].className.replace(/ ?\bon\b/, '') + (k === viewName ? ' on' : ''); });
  var room = cam.mode === 'room';
  $('turn-l').hidden = $('turn-r').hidden = $('vp-sel').hidden = !room;
  if (room) { $('room-sel').value = cam.room; fillViews(); $('vp-sel').value = cam.vp; }
  canvas.className = '';
  var hint = $('hint'), line = mk('span', '', T(room ? 'hint_room' : cam.top ? 'hint_top' : 'hint_orbit', { snap: fmtLen(S.snap) }));
  hint.textContent = '';
  line.appendChild(mk('b', '', (gl ? '' : T('hint_2d') + ' ') + T('note')));
  hint.appendChild(line);
  if (selected) showCard(selected);
}
function fillViews() {
  var sel = $('vp-sel'), r = roomsById[$('room-sel').value];
  sel.textContent = '';
  if (r) r.views.forEach(function (v) { var o = mk('option', '', v.label); o.value = v.key; sel.appendChild(o); });
}
function buildUI() {
  var m = S.meta, ttl = $('ttl');
  ttl.appendChild(mk('b', '', m.name || T('title')));
  ttl.appendChild(mk('span', '', T('revision', { n: m.revision }) + (m.variant && m.variant !== 'as_is' ? ' · ' + T('variant', { name: m.variant }) : '')));
  ttl.title = m.name + ' · ' + m.sha;
  var g = $('g-views'), b;
  b = btn.top = mk('button', '', T('view_top')); b.onclick = function () { setView('top'); }; g.appendChild(b);
  g.appendChild(mk('span', '', T('view_iso')));
  ['nw', 'ne', 'sw', 'se'].forEach(function (k) {
    b = btn['iso-' + k] = mk('button', 'gly', T('glyph_' + k)); b.title = T('iso_' + k);
    b.setAttribute('aria-label', T('iso_' + k));
    b.onclick = function () { setView('iso', k); }; g.appendChild(b);
  });
  g = $('g-room');
  b = btn.room = mk('button', '', T('view_room')); b.onclick = function () { setView('room', $('room-sel').value); }; g.appendChild(b);
  var rs = mk('select'); rs.id = 'room-sel';
  S.rooms.forEach(function (r) { var o = mk('option', '', r.name); o.value = r.id; rs.appendChild(o); });
  rs.onchange = function () { if (cam.mode === 'room') setView('room', rs.value); else fillViews(); };
  g.appendChild(rs);
  var vs = mk('select'); vs.id = 'vp-sel'; vs.hidden = true;
  vs.onchange = function () { setView('room', rs.value, vs.value); };
  g.appendChild(vs);
  b = mk('button', 'gly', T('glyph_left')); b.id = 'turn-l'; b.title = T('turn_left'); b.setAttribute('aria-label', T('turn_left')); b.hidden = true;
  b.onclick = function () { cam.raz = (cam.raz + 270) % 360; redraw(); }; g.appendChild(b);
  b = mk('button', 'gly', T('glyph_right')); b.id = 'turn-r'; b.title = T('turn_right'); b.setAttribute('aria-label', T('turn_right')); b.hidden = true;
  b.onclick = function () { cam.raz = (cam.raz + 90) % 360; redraw(); }; g.appendChild(b);
  if (!S.rooms.length) g.hidden = true;
  g = $('g-opts');
  [['items', 'labels_items'], ['rooms', 'labels_rooms']].forEach(function (p) {
    var lab = mk('label', 'chk'), cb = mk('input');
    cb.type = 'checkbox'; cb.checked = opt[p[0]]; cb.id = 'chk-' + p[0];
    cb.onchange = function () { opt[p[0]] = cb.checked; redraw(); };
    lab.appendChild(cb); lab.appendChild(document.createTextNode(T(p[1]))); g.appendChild(lab);
  });
  g.appendChild(mk('span', '', T('walls')));
  var ws = mk('select'); ws.id = 'walls-sel';
  ['auto', 'full', 'low'].forEach(function (k) { var o = mk('option', '', T('walls_' + k)); o.value = k; ws.appendChild(o); });
  ws.onchange = function () { opt.walls = ws.value; redraw(); };
  g.appendChild(ws);
  g = $('g-patch');
  b = mk('button', '', T('changes')); b.id = 'patch-btn';
  var badge = mk('span', '', '0'); badge.id = 'badge'; b.appendChild(badge);
  b.onclick = function () { if ($('patch').hidden) showPatch(); else $('patch').hidden = true; };
  g.appendChild(b);
  var lg = $('legend'), d;
  d = mk('div'); var sw = mk('i'); sw.style.background = css(COL.front); d.appendChild(sw); d.appendChild(document.createTextNode(T('legend_front'))); lg.appendChild(d);
  if (S.walls.some(function (w) { return w['new']; })) {
    d = mk('div'); sw = mk('i'); sw.style.background = css(COL.wall_new); d.appendChild(sw); d.appendChild(document.createTextNode(T('legend_new_wall'))); lg.appendChild(d);
  }
  d = mk('div'); d.id = 'lg-ghost'; d.hidden = true; sw = mk('i'); sw.style.background = css(COL.moved, 0.6); d.appendChild(sw); d.appendChild(document.createTextNode(T('legend_ghost'))); lg.appendChild(d);
  fillViews();
}

// ---------- мышь и касания ----------
function pick(c, sx, sy) {
  var ry = ray(c, sx, sy), best = null, bt = Infinity;
  items.forEach(function (it) {
    if (c.room && it.room !== cam.room) return;
    var t = rayBox(ry.o, ry.d, it.rect[0], it.rect[1], it.z[0], it.rect[0] + it.rect[2], it.rect[1] + it.rect[3], it.z[1]);
    if (t != null && t < bt) { bt = t; best = it; }
  });
  return best;
}
var ptrs = {}, drag = null;
function local(e) { var r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; }
function ptrList() { return Object.keys(ptrs).map(function (k) { return ptrs[k]; }); }
canvas.addEventListener('contextmenu', function (e) { e.preventDefault(); });
canvas.addEventListener('pointerdown', function (e) {
  var p = local(e);
  try { canvas.setPointerCapture(e.pointerId); } catch (x) {}
  ptrs[e.pointerId] = p;
  var list = ptrList();
  if (list.length === 2) {
    drag = { type: 'pinch', d: Math.hypot(list[0][0] - list[1][0], list[0][1] - list[1][1]) || 1,
      cx: (list[0][0] + list[1][0]) / 2, cy: (list[0][1] + list[1][1]) / 2, moved: true };
    return;
  }
  var c = camera(), hit = pick(c, p[0], p[1]);
  drag = { type: 'rotate', x: p[0], y: p[1], sx: p[0], sy: p[1], hit: hit, moved: false };
  if (cam.mode === 'room') drag.type = (e.shiftKey || e.button === 2) ? 'step' : 'look';
  else if (cam.top && hit && e.button === 0) {
    drag.type = 'item'; drag.start = hit.rect.slice(); drag.grab = groundPoint(c, p[0], p[1], hit.z[1]);
    if (selected !== hit) select(hit);
  } else if (cam.top || e.shiftKey || e.button === 2 || e.button === 1) drag.type = 'pan';
  canvas.className = drag.type === 'item' ? 'item' : 'drag';
});
canvas.addEventListener('pointermove', function (e) {
  if (!has(ptrs, e.pointerId)) {
    if (cam.top && cam.mode !== 'room' && e.pointerType === 'mouse') {
      var q = local(e);
      canvas.className = pick(camera(), q[0], q[1]) ? 'item' : '';
    }
    return;
  }
  var p = local(e);
  ptrs[e.pointerId] = p;
  if (!drag) return;
  var c = camera(), list = ptrList();
  if (drag.type === 'pinch') {
    if (list.length < 2) return;
    var d = Math.hypot(list[0][0] - list[1][0], list[0][1] - list[1][1]) || 1;
    var mx = (list[0][0] + list[1][0]) / 2, my = (list[0][1] + list[1][1]) / 2;
    if (cam.mode === 'room') cam.rfov = Math.min(100, Math.max(25, cam.rfov * drag.d / d));
    else { zoom(drag.d / d); panBy(c, mx - drag.cx, my - drag.cy); }
    drag.d = d; drag.cx = mx; drag.cy = my;
    redraw();
    return;
  }
  var dx = p[0] - drag.x, dy = p[1] - drag.y;
  if (!drag.moved && Math.hypot(p[0] - drag.sx, p[1] - drag.sy) < 4) return;
  drag.moved = true;
  drag.x = p[0]; drag.y = p[1];
  if (drag.type === 'item') {
    var g = groundPoint(c, p[0], p[1], drag.hit.z[1]);
    if (g && drag.grab) dragTo(drag.hit, drag.start, g[0] - drag.grab[0], g[1] - drag.grab[1]);
    return;
  }
  if (drag.type === 'rotate') {
    cam.az = (cam.az + dx * 0.4 + 360) % 360;
    cam.el = Math.min(89, Math.max(6, cam.el + dy * 0.3));
    if (viewName) { viewName = ''; syncUI(); }
  } else if (drag.type === 'pan') panBy(c, dx, dy);
  else if (drag.type === 'look') {
    var k = cam.rfov / c.h;
    cam.raz = (cam.raz - dx * k + 360) % 360;
    cam.rel = Math.min(70, Math.max(-60, cam.rel - dy * k));
  } else if (drag.type === 'step') {
    var s = 6, nx = cam.ex - (c.r[0] * dx - c.fh[0] * dy) * s, ny = cam.ey - (c.r[2] * dx - c.fh[1] * dy) * s;
    var rm = roomsById[cam.room];
    if (!rm || pointInPoly(nx, ny, rm.poly)) { cam.ex = nx; cam.ey = ny; }
  }
  redraw();
});
function panBy(c, dx, dy) {
  var s = 2 * cam.dist * c.tf / c.h;
  cam.tx -= (c.r[0] * dx - c.u[0] * dy) * s;
  cam.tz -= (c.r[1] * dx - c.u[1] * dy) * s;
  cam.ty -= (c.r[2] * dx - c.u[2] * dy) * s;
}
function zoom(k) { cam.dist = Math.min(RAD * 40, Math.max(RAD * 0.25, cam.dist * k)); }
function release(e) {
  var wasDrag = drag;
  delete ptrs[e.pointerId];
  if (ptrList().length === 0) drag = null;
  else if (wasDrag && wasDrag.type === 'pinch') { drag = null; ptrs = {}; }
  canvas.className = '';
  if (wasDrag && !wasDrag.moved && e.type === 'pointerup') select(wasDrag.hit || null);
  else if (wasDrag && wasDrag.type === 'item') placeCard();
}
canvas.addEventListener('pointerup', release);
canvas.addEventListener('pointercancel', release);
canvas.addEventListener('wheel', function (e) {
  e.preventDefault();
  var k = Math.exp((e.deltaMode === 1 ? e.deltaY * 30 : e.deltaY) * 0.0012);
  if (cam.mode === 'room') cam.rfov = Math.min(100, Math.max(25, cam.rfov * k)); else zoom(k);
  redraw();
}, { passive: false });
window.addEventListener('keydown', function (e) {
  if (e.key === 'Escape') { $('patch').hidden = true; select(null); return; }
  if (e.target && /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
  if ((e.key === 'r' || e.key === 'R' || e.key === 'к' || e.key === 'К') && selected) rotateItem(selected);
});
window.addEventListener('resize', resize);

// ---------- запуск ----------
if (!initGL()) { gl = null; g2 = canvas.getContext('2d'); }
buildUI();
resize();
(function () {
  var m = /view=([\w:\-]+)/.exec(location.hash), v = m ? m[1].split(':') : [];
  if (v[0] === 'top') setView('top');
  else if (v[0] === 'room') setView('room', v[1], v[2]);
  else if (v[0] && v[0].indexOf('iso-') === 0) setView('iso', v[0].slice(4));
  else setView('iso', 'se');
})();
// Точка входа для проверок и для агента: состояние и операции без щелчков мышью.
window.remontViewer = {
  scene: S, items: items, camera: cam, ops: buildOps, patchText: patchText, setView: setView, select: select,
  rotate: function (id) { items.forEach(function (it) { if (it.id === id) rotateItem(it); }); },
  moveBy: function (id, dx, dy) { items.forEach(function (it) { if (it.id === id) dragTo(it, it.rect.slice(), dx, dy); }); },
  project: function (x, y, z) { return project(camera(), [x, z || 0, y]); },
  renderer: function () { return gl ? 'webgl' : 'canvas2d'; }
};
})();
</script>
</body>
</html>
"""
