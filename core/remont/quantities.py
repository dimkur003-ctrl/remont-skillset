"""Объёмы из геометрии модели: поверхности, материалы, плитка, перегородки, точки, двери, предметы.

Контракт строк surfaces() и by_material() описан в docs/DEV.md. Геометрия берётся
из model.py. Запасы, правила откосов и вычета проёмов читаются из части пакета
cost.json; если её нет, считается чистая геометрия без запаса.

Соглашения:
  площади в м², длины в м, округление до двух знаков «половина вверх»;
  площадь стен = периметр контура × высота помещения − проёмы + откосы (если в пакете
  задано правило откосов);
  плинтус = периметр − ширина дверей и проёмов без полотна, начинающихся от пола;
  gross = net × (1 + запас), запас — из материала, иначе из пакета по виду материала.
"""
from __future__ import annotations

import math
from decimal import Decimal, ROUND_HALF_UP

from . import model as M

EDGE_TOL = 30  # мм: допуск на слой отделки между контуром помещения и гранью стены
SURFACES = ("floor", "walls", "ceiling", "baseboard")
SURFACE_UNIT = {"floor": "m2", "walls": "m2", "ceiling": "m2", "baseboard": "m"}
SURFACE_KIND = {"floor": "floor", "walls": "wall", "ceiling": "ceiling", "baseboard": "baseboard"}
ELECTRIC_FRAMES = ("socket", "socket_power", "switch", "data", "tv")


# ---------- общие помощники ----------

def r2(value, digits: int = 2) -> float:
    """Округление «половина вверх» без сюрпризов двоичной дроби (4750 × 3300 мм → 15,68 м²)."""
    quant = Decimal(1).scaleb(-digits)
    return float(Decimal(format(float(value), ".6f")).quantize(quant, rounding=ROUND_HALF_UP))


def ceil_safe(value: float) -> int:
    """Округление вверх с защитой от хвоста двоичной дроби (6.0000000001 → 6)."""
    return int(math.ceil(round(float(value), 6)))


def cost_part(pack) -> dict:
    """Часть пакета cost.json; пустой словарь, если пакета или части нет."""
    if pack is None:
        return {}
    try:
        data = pack.part("cost")
    except Exception:  # пакет повреждён — считаем чистую геометрию
        return {}
    return data if isinstance(data, dict) else {}


def _num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def waste_for(material: dict | None, kind: str, cost: dict) -> tuple[float, str]:
    """Доля запаса и откуда она взята: 'material', 'pack' или 'none'."""
    if material and _num(material.get("waste")):
        return float(material["waste"]), "material"
    rules = cost.get("waste") or {}
    if material and material.get("tile") and _num(rules.get("tile")):
        return float(rules["tile"]), "pack"
    by_kind = (rules.get("by_kind") or {}).get(kind)
    if _num(by_kind):
        return float(by_kind), "pack"
    if _num(rules.get("default")):
        return float(rules["default"]), "pack"
    return 0.0, "none"


def room_height(model: dict, room: dict) -> float:
    return room.get("height") or model.get("meta", {}).get("ceiling_height") or 2700


def room_name(room: dict, pack) -> str:
    if room.get("name"):
        return room["name"]
    if pack is not None:
        return pack.term("roles", room.get("role", "other"))
    return room.get("id", "")


# ---------- проёмы помещения ----------

def _overlap(edge, span, reach: float) -> float:
    """Длина участка стороны контура, на которую приходится проём; 0, если проём не на этой стороне."""
    (px, py), (qx, qy) = edge
    length = math.hypot(qx - px, qy - py)
    if length == 0:
        return 0.0
    ux, uy = (qx - px) / length, (qy - py) / length
    ts = []
    for sx, sy in span:
        if abs((sx - px) * uy - (sy - py) * ux) > reach:
            return 0.0
        ts.append((sx - px) * ux + (sy - py) * uy)
    lo, hi = max(0.0, min(ts)), min(length, max(ts))
    return max(0.0, hi - lo)


def room_openings(model: dict, room: dict) -> list[dict]:
    """Проёмы, выходящие в помещение: по одной записи на сторону контура.

    Запись: opening, wall, edge (номер стороны), overlap (мм вдоль стороны),
    height (мм, не выше потолка помещения). Проёмы под снос и проёмы в стенах
    под снос не учитываются.
    """
    walls = {w.get("id"): w for w in model.get("walls", [])}
    height = room_height(model, room)
    edges = M.room_edges(room)
    out = []
    for opening in M.active(model.get("openings", [])):
        wall = walls.get(opening.get("wall"))
        if wall is None or wall.get("status") == "demolish":
            continue
        if not _num(opening.get("offset")) or not _num(opening.get("width")):
            continue
        span = M.opening_span(model, opening)
        reach = wall.get("t", 100) / 2 + EDGE_TOL
        sill = opening.get("sill") or 0
        head = opening.get("head")
        top = min(head, height) if _num(head) else height
        for i, edge in enumerate(edges):
            over = _overlap(edge, span, reach)
            if over > 0:
                out.append({"opening": opening, "wall": wall, "edge": i,
                            "overlap": over, "height": max(0.0, top - sill)})
    return out


def _reveal_area(entry: dict, cost: dict) -> float:
    """Площадь откосов проёма со стороны помещения, мм². Ноль, если правила в пакете нет."""
    opening, wall = entry["opening"], entry["wall"]
    rule = (cost.get("reveals") or {}).get(opening.get("type"))
    if not isinstance(rule, dict):
        return 0.0
    depth = opening.get("reveal")
    if not _num(depth):
        depth = rule.get("depth")
        if depth == "wall":
            depth = wall.get("t", 100)
        elif depth == "wall_half":
            depth = wall.get("t", 100) / 2
    if not _num(depth) or depth <= 0:
        return 0.0
    sides = rule.get("sides") or ["left", "right", "top"]
    vertical = sum(1 for s in sides if s in ("left", "right"))
    horizontal = sum(1 for s in sides if s in ("top", "bottom"))
    return depth * (vertical * entry["height"] + horizontal * entry["overlap"])


def _wall_numbers(model: dict, room: dict, cost: dict) -> dict:
    """Стены помещения в мм и мм²: периметр, высота, полная площадь, проёмы, откосы, чистая площадь."""
    perimeter = M.poly_perimeter(room["polygon"])
    height = room_height(model, room)
    min_width = (cost.get("openings") or {}).get("min_deduct_width")
    deducted = reveals = 0.0
    entries = room_openings(model, room)
    for entry in entries:
        if _num(min_width) and entry["opening"].get("width", 0) < min_width:
            continue
        deducted += entry["overlap"] * entry["height"]
        reveals += _reveal_area(entry, cost)
    full = perimeter * height
    return {"perimeter": perimeter, "height": height, "full": full, "openings": deducted,
            "reveals": reveals, "net": max(0.0, full - deducted + reveals), "entries": entries}


def _baseboard_len(room: dict, entries: list[dict], cost: dict) -> float:
    rule = cost.get("baseboard") or {}
    types = rule.get("deduct") or ["door", "opening"]
    cut = sum(e["overlap"] for e in entries
              if e["opening"].get("type") in types and not (e["opening"].get("sill") or 0))
    return max(0.0, M.poly_perimeter(room["polygon"]) - cut)


# ---------- плитка ----------

def _tile_module(tile: dict):
    w, h = tile.get("w"), tile.get("h")
    if not _num(w) or not _num(h) or w <= 0 or h <= 0:
        return None
    joint = tile.get("joint") if _num(tile.get("joint")) else 0
    return float(w), float(h), float(joint)


def _along(length: float, size: float, joint: float) -> int:
    """Сколько плиток нужно в ряд на длину: шаг раскладки — плитка плюс шов, шов у стены тоже есть."""
    if length <= 0:
        return 0
    return max(1, ceil_safe(length / (size + joint)))


def tiles_floor(polygon, tile: dict) -> int | None:
    """Число плиток на пол или потолок при прямой раскладке от угла габарита.

    Каждая подрезанная плитка считается целой. Для прямоугольника расчёт точный;
    для сложного контура клетка сетки считается занятой, если в неё попадает
    хотя бы одна из пробных точек контура.
    """
    mod = _tile_module(tile)
    if mod is None:
        return None
    w, h, joint = mod
    bx, by, bw, bd = M.bbox(polygon)
    cols, rows = _along(bw, w, joint), _along(bd, h, joint)
    if abs(M.poly_area(polygon) - bw * bd) < 1:
        return cols * rows
    count = 0
    steps = (0.02, 0.26, 0.5, 0.74, 0.98)
    for i in range(cols):
        for j in range(rows):
            x0, y0 = bx + i * (w + joint), by + j * (h + joint)
            x1, y1 = min(x0 + w, bx + bw), min(y0 + h, by + bd)
            if any(M.point_in_poly((x0 + (x1 - x0) * fx, y0 + (y1 - y0) * fy), polygon)
                   for fx in steps for fy in steps):
                count += 1
    return count


def tiles_walls(room: dict, numbers: dict, tile: dict) -> int | None:
    """Число плиток на стены: каждая сторона контура раскладывается отдельно от угла и от пола.

    Ширина плитки идёт вдоль стены, высота — по вертикали. Подрезанная плитка
    считается целой; из проёма вычитаются только плитки, целиком попавшие в него.
    """
    mod = _tile_module(tile)
    if mod is None:
        return None
    w, h, joint = mod
    rows = _along(numbers["height"], h, joint)
    total = 0
    for edge in M.room_edges(room):
        length = math.hypot(edge[1][0] - edge[0][0], edge[1][1] - edge[0][1])
        total += _along(length, w, joint) * rows
    for entry in numbers["entries"]:
        total -= int(entry["overlap"] // (w + joint)) * int(entry["height"] // (h + joint))
    return max(0, total)


# ---------- поверхности и материалы ----------

def surfaces(model: dict, pack=None) -> list[dict]:
    """Строки объёмов по помещениям и поверхностям (контракт docs/DEV.md).

    Кроме полей контракта строка несёт: waste_from ('material' | 'pack' | 'none'),
    для стен — perimeter, height, area_full, openings, reveals; для плитки — tiles
    (число плиток по раскладке). Поверхность без материала получает material: null.
    """
    cost = cost_part(pack)
    materials = {m.get("id"): m for m in model.get("materials", [])}
    rows = []
    for room in model.get("rooms", []):
        poly = room.get("polygon")
        if not isinstance(poly, list) or len(poly) < 3:
            continue
        finish = room.get("finish") or {}
        area = M.poly_area(poly)
        numbers = _wall_numbers(model, room, cost)
        values = {"floor": area / 1e6, "ceiling": area / 1e6, "walls": numbers["net"] / 1e6,
                  "baseboard": _baseboard_len(room, numbers["entries"], cost) / 1e3}
        for surface in SURFACES:
            material = materials.get(finish.get(surface))
            kind = (material or {}).get("kind") or SURFACE_KIND[surface]
            waste, origin = waste_for(material, kind, cost)
            net = r2(values[surface])
            row = {"room": room.get("id"), "room_name": room_name(room, pack), "surface": surface,
                   "material": material.get("id") if material else None,
                   "code": material.get("code") if material else None,
                   "name": material.get("name") if material else None,
                   "unit": SURFACE_UNIT[surface], "net": net, "waste": waste,
                   "gross": r2(net * (1 + waste)), "waste_from": origin}
            if surface == "walls":
                row.update({"perimeter": r2(numbers["perimeter"] / 1e3), "height": r2(numbers["height"] / 1e3),
                            "area_full": r2(numbers["full"] / 1e6), "openings": r2(numbers["openings"] / 1e6),
                            "reveals": r2(numbers["reveals"] / 1e6)})
            tile = material.get("tile") if material else None
            if isinstance(tile, dict):
                if surface in ("floor", "ceiling"):
                    row["tiles"] = tiles_floor(poly, tile)
                elif surface == "walls":
                    row["tiles"] = tiles_walls(room, numbers, tile)
            rows.append(row)
    return rows


def _pack_cover(pack_info: dict | None, unit: str):
    """Сколько единиц строки закрывает одна упаковка; None, если фасовка неизвестна."""
    if not isinstance(pack_info, dict):
        return None
    if _num(pack_info.get("covers")) and pack_info["covers"] > 0:
        return float(pack_info["covers"])
    if _num(pack_info.get("size")) and pack_info["size"] > 0 and pack_info.get("unit", unit) == unit:
        return float(pack_info["size"])
    return None


def tile_summary(tile: dict, net: float, gross: float, layout: int | None, pack_info: dict | None = None) -> dict | None:
    """Плитка штуками: по раскладке, по площади и к закупке.

    pieces_layout — раскладка (подрезка считается целой плиткой, запас не добавлен);
    pieces_area   — площадь с запасом ÷ площадь плитки со швом;
    pieces        — к закупке: большее из двух; method говорит, какое число победило;
    packs         — упаковок, если известно число плиток в упаковке (pack.pieces).
    """
    mod = _tile_module(tile)
    if mod is None:
        return None
    w, h, joint = mod
    module_m2 = (w + joint) * (h + joint) / 1e6
    by_area = ceil_safe(gross / module_m2) if gross > 0 else 0
    pieces = max(by_area, layout or 0)
    out = {"w": tile.get("w"), "h": tile.get("h"), "joint": tile.get("joint", 0),
           "pieces_net_area": ceil_safe(net / module_m2) if net > 0 else 0,
           "pieces_layout": layout, "pieces_area": by_area, "pieces": pieces,
           "method": "layout" if layout is not None and layout >= by_area else "area",
           "per_pack": None, "packs": None}
    per_pack = pack_info.get("pieces") if isinstance(pack_info, dict) else None
    if _num(per_pack) and per_pack > 0:
        out["per_pack"] = per_pack
        out["packs"] = ceil_safe(pieces / per_pack)
    return out


def by_material(model: dict, pack=None, rows: list[dict] | None = None) -> list[dict]:
    """Сумма по материалам (контракт docs/DEV.md): поля строки без room, room_name и surface,
    плюс kind и rooms. Дополнительно: surfaces (список поверхностей), tile (штуки плитки),
    packs (число упаковок, если у материала задана фасовка в поле pack).
    Поверхности без материала сюда не попадают — см. unassigned().
    """
    rows = surfaces(model, pack) if rows is None else rows
    materials = {m.get("id"): m for m in model.get("materials", [])}
    groups: dict = {}
    for row in rows:
        if row["material"] is None:
            continue
        key = (row["material"], row["unit"])
        g = groups.setdefault(key, {"material": row["material"], "code": row["code"], "name": row["name"],
                                    "kind": (materials.get(row["material"]) or {}).get("kind"),
                                    "unit": row["unit"], "net": 0.0, "waste": row["waste"], "gross": 0.0,
                                    "waste_from": row["waste_from"], "rooms": [], "surfaces": [], "_tiles": None})
        g["net"] += row["net"]
        if row["room"] not in g["rooms"]:
            g["rooms"].append(row["room"])
        if row["surface"] not in g["surfaces"]:
            g["surfaces"].append(row["surface"])
        if row.get("tiles") is not None:
            g["_tiles"] = (g["_tiles"] or 0) + row["tiles"]
    out = []
    for g in groups.values():
        material = materials.get(g["material"]) or {}
        g["net"] = r2(g["net"])
        g["gross"] = r2(g["net"] * (1 + g["waste"]))
        layout = g.pop("_tiles")
        pack_info = material.get("pack") if isinstance(material.get("pack"), dict) else None
        if isinstance(material.get("tile"), dict):
            g["tile"] = tile_summary(material["tile"], g["net"], g["gross"], layout, pack_info)
        cover = _pack_cover(pack_info, g["unit"])
        if cover:
            g["packs"] = ceil_safe(g["gross"] / cover)
        out.append(g)
    return out


def unassigned(model: dict, pack=None, rows: list[dict] | None = None) -> list[dict]:
    """Поверхности без материала, суммой по виду поверхности: surface, unit, net, rooms."""
    rows = surfaces(model, pack) if rows is None else rows
    groups: dict = {}
    for row in rows:
        if row["material"] is not None:
            continue
        g = groups.setdefault(row["surface"], {"surface": row["surface"], "unit": row["unit"], "net": 0.0,
                                               "waste": row["waste"], "waste_from": row["waste_from"], "rooms": []})
        g["net"] += row["net"]
        g["rooms"].append(row["room"])
    for g in groups.values():
        g["net"] = r2(g["net"])
        g["gross"] = r2(g["net"] * (1 + g["waste"]))
    return list(groups.values())


# ---------- перегородки и проёмы: объёмы работ ----------

def _opening_area(model: dict, wall: dict, opening: dict) -> float:
    height = M.wall_height(model, wall)
    head = opening.get("head")
    top = min(head, height) if _num(head) else height
    return max(0.0, top - (opening.get("sill") or 0)) * (opening.get("width") or 0)


def partitions(model: dict, pack=None) -> dict:
    """Работы по стенам: снос и возведение (площадь за вычетом проёмов, длина), закладка и пробивка проёмов.

    walls:    wall, action ('demolish' | 'build'), material, t, length (м), height (м),
              area_full, openings, net (м²)
    openings: opening, wall, action ('fill' | 'cut'), type, width, height (мм), net (м²)
    totals:   суммы по действиям
    """
    walls_out, openings_out = [], []
    by_wall: dict = {}
    for opening in model.get("openings", []):
        by_wall.setdefault(opening.get("wall"), []).append(opening)
    for wall in model.get("walls", []):
        status = wall.get("status", "existing")
        own = by_wall.get(wall.get("id"), [])
        if status in ("demolish", "new"):
            holes = [o for o in own if (status == "demolish" and o.get("status") != "new")
                     or (status == "new" and o.get("status") != "demolish")]
            length, height = M.wall_len(wall), M.wall_height(model, wall)
            full = length * height
            cut = min(full, sum(_opening_area(model, wall, o) for o in holes))
            walls_out.append({"wall": wall.get("id"), "action": "demolish" if status == "demolish" else "build",
                              "material": wall.get("material", "unknown"), "t": wall.get("t"),
                              "length": r2(length / 1e3), "height": r2(height / 1e3),
                              "area_full": r2(full / 1e6), "openings": r2(cut / 1e6),
                              "net": r2((full - cut) / 1e6), "unit": "m2"})
            continue
        for opening in own:
            action = {"demolish": "fill", "new": "cut"}.get(opening.get("status"))
            if action is None or opening.get("type") == "window":
                continue
            top = opening.get("head") if _num(opening.get("head")) else M.wall_height(model, wall)
            openings_out.append({"opening": opening.get("id"), "wall": wall.get("id"), "action": action,
                                 "type": opening.get("type"), "width": opening.get("width"),
                                 "height": max(0, top - (opening.get("sill") or 0)),
                                 "material": wall.get("material", "unknown"),
                                 "net": r2(_opening_area(model, wall, opening) / 1e6), "unit": "m2"})
    totals = {}
    for action in ("demolish", "build"):
        rows = [w for w in walls_out if w["action"] == action]
        totals[action] = {"count": len(rows), "length": r2(sum(w["length"] for w in rows)),
                          "area": r2(sum(w["net"] for w in rows)), "ids": [w["wall"] for w in rows]}
    for action in ("fill", "cut"):
        rows = [o for o in openings_out if o["action"] == action]
        totals[action] = {"count": len(rows), "area": r2(sum(o["net"] for o in rows)),
                          "ids": [o["opening"] for o in rows]}
    return {"walls": walls_out, "openings": openings_out, "totals": totals}


# ---------- точки, двери, предметы ----------

def _state(obj: dict) -> str:
    return obj.get("state", obj.get("status", "existing"))


def points(model: dict, pack=None) -> dict:
    """Инженерные точки.

    rows:    по помещению, виду и состоянию: room, room_name, kind, name, state,
             points (число точек), count (сумма постов или ламп), ids
    by_kind: по виду и состоянию на всю квартиру
    frames:  рамки электроустановки по числу постов: kind, posts, state, frames, ids
    """
    rooms = {r.get("id"): r for r in model.get("rooms", [])}
    rows: dict = {}
    kinds: dict = {}
    frames: dict = {}
    for p in model.get("points", []):
        kind, state, room_id = p.get("kind"), _state(p), p.get("room")
        n = p.get("count") if _num(p.get("count")) and p.get("count") > 0 else 1
        name = pack.term("points", kind) if pack is not None else kind
        room = rooms.get(room_id) or {}
        row = rows.setdefault((room_id, kind, state), {
            "room": room_id, "room_name": room_name(room, pack) if room else None, "kind": kind,
            "name": name, "state": state, "points": 0, "count": 0, "ids": []})
        total = kinds.setdefault((kind, state), {"kind": kind, "name": name, "state": state,
                                                 "points": 0, "count": 0, "rooms": [], "ids": []})
        for target in (row, total):
            target["points"] += 1
            target["count"] += n
            target["ids"].append(p.get("id"))
        if room_id not in total["rooms"]:
            total["rooms"].append(room_id)
        if kind in ELECTRIC_FRAMES:
            frame = frames.setdefault((kind, n, state), {"kind": kind, "name": name, "posts": n,
                                                         "state": state, "frames": 0, "ids": []})
            frame["frames"] += 1
            frame["ids"].append(p.get("id"))
    return {"rows": list(rows.values()), "by_kind": list(kinds.values()), "frames": list(frames.values())}


def doors(model: dict, pack=None) -> list[dict]:
    """Двери и проёмы без полотна по размерам: type, width, height, entrance, status, count, ids."""
    groups: dict = {}
    walls = {w.get("id"): w for w in model.get("walls", [])}
    for o in model.get("openings", []):
        if o.get("type") not in ("door", "opening"):
            continue
        wall = walls.get(o.get("wall")) or {}
        top = o.get("head") if _num(o.get("head")) else None
        height = (top - (o.get("sill") or 0)) if top is not None else None
        status = "demolish" if wall.get("status") == "demolish" else o.get("status", "existing")
        key = (o.get("type"), o.get("width"), height, bool(o.get("entrance")), status)
        g = groups.setdefault(key, {"type": o.get("type"), "width": o.get("width"), "height": height,
                                    "entrance": bool(o.get("entrance")), "status": status,
                                    "name": pack.term("openings", o.get("type")) if pack is not None else o.get("type"),
                                    "count": 0, "ids": []})
        g["count"] += 1
        g["ids"].append(o.get("id"))
    return list(groups.values())


def windows(model: dict, pack=None) -> list[dict]:
    """Окна по размерам: width, height, sill, count, ids."""
    groups: dict = {}
    for o in M.active(model.get("openings", [])):
        if o.get("type") != "window":
            continue
        height = (o.get("head") - (o.get("sill") or 0)) if _num(o.get("head")) else None
        key = (o.get("width"), height, o.get("sill"))
        g = groups.setdefault(key, {"width": o.get("width"), "height": height, "sill": o.get("sill"),
                                    "count": 0, "ids": []})
        g["count"] += 1
        g["ids"].append(o.get("id"))
    return list(groups.values())


def item_dims(item: dict) -> dict:
    """Габариты предмета: w — вдоль лицевой стороны, d — вглубь, h — высота (мм)."""
    z = item.get("z") or [0, 0]
    return {"w": int(round(M.item_width(item))), "d": int(round(M.item_depth(item))),
            "h": int(round(z[1] - z[0])) if len(z) == 2 else None}


def items(model: dict, pack=None) -> list[dict]:
    """Предметы по видам: kind, name, count (остаются после ремонта), new, existing, remove, ids, rooms."""
    groups: dict = {}
    for it in model.get("items", []):
        kind = it.get("kind", "other")
        g = groups.setdefault(kind, {"kind": kind, "name": pack.term("items", kind) if pack is not None else kind,
                                     "count": 0, "new": 0, "existing": 0, "remove": 0, "ids": [], "rooms": []})
        status = it.get("status", "existing")
        g[status if status in ("new", "existing", "remove") else "existing"] += 1
        if status != "remove":
            g["count"] += 1
        g["ids"].append(it.get("id"))
        if it.get("room") not in g["rooms"]:
            g["rooms"].append(it.get("room"))
    return list(groups.values())


def summary(model: dict, pack=None) -> dict:
    """Все объёмы одним словарём. notes — что посчитать не удалось или чего не хватает в пакете."""
    cost = cost_part(pack)
    rows = surfaces(model, pack)
    notes = []
    if not cost:
        notes.append("no_cost_part")
    if any(r["waste_from"] == "none" and r["material"] for r in rows):
        notes.append("waste_missing")
    reveals = cost.get("reveals") or {}
    if not any(isinstance(v, dict) for v in reveals.values()):
        notes.append("no_reveal_rule")
    if any(M.wall_axis(w) is None for w in model.get("walls", [])):
        notes.append("skew_walls")
    return {"surfaces": rows, "by_material": by_material(model, pack, rows),
            "unassigned": unassigned(model, pack, rows), "partitions": partitions(model, pack),
            "points": points(model, pack), "doors": doors(model, pack), "windows": windows(model, pack),
            "items": items(model, pack), "notes": notes}
