"""Смета проекта: файл estimate.json.

Контракт файла описан в docs/ESTIMATE.md. Строки сметы порождаются из модели
(объёмы — quantities.py) по составам из части пакета cost.json; цены в ядре не
живут. Цена неизвестна — значит None, а не ноль: строка без цены в итог не
входит, итог честно называется неполным.

Партнёрских ссылок нет: у строки одна чистая ссылка на товар.
"""
from __future__ import annotations

import datetime
import fnmatch
import html
import json
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import model as M
from . import quantities as Q

SCHEMA = "remont-estimate/0.1"
SECTIONS = ("works", "rough_materials", "finish_materials", "doors", "plumbing",
            "electrical", "lighting", "furniture", "appliances")
TYPES = ("work", "material", "product")
STATUSES = ("draft", "candidate", "chosen", "stale")
PRIORITIES = ("must", "want", "later")
MAX_CANDIDATES = 3

# Раздел сметы по виду предмета; чего нет в словаре — мебель. Пакет может переопределить (cost.item_sections).
ITEM_SECTION = {
    "toilet": "plumbing", "bidet": "plumbing", "sink_bath": "plumbing", "bathtub": "plumbing",
    "shower": "plumbing", "towel_rail": "plumbing", "boiler": "plumbing", "sink_kitchen": "plumbing",
    "fridge": "appliances", "stove": "appliances", "oven": "appliances", "dishwasher": "appliances",
    "washer": "appliances", "dryer": "appliances", "tv": "appliances",
}
LIGHT_KINDS = ("light_ceiling", "light_wall", "light_strip")
MECHANISM_KINDS = ("socket", "socket_power", "switch", "data", "tv", "thermostat", "floor_heating_sensor")
APPLIANCE_POINTS = ("ac_indoor",)

# Поля, которые принадлежат пользователю и переживают пересборку сметы.
KEEP = ("price", "price_unit", "price_source", "price_date", "city", "url", "store", "candidates",
        "chosen", "pack", "priority", "note", "accepted", "net_override", "override_note",
        "price_ref", "price_ref_url")
CANDIDATE_FIELDS = ("title", "price", "price_unit", "url", "dims", "store", "date", "city", "pack", "sku", "note")


class EstimateError(Exception):
    """Действие со сметой выполнить нельзя; текст объясняет почему."""


# ---------- файлы и общие помощники ----------

def load(path) -> dict:
    with open(path, encoding="utf-8") as fh:
        est = json.load(fh)
    est.setdefault("lines", [])
    return est


def save(est: dict, path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(est, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _today(today=None) -> str:
    if today is None:
        return datetime.date.today().isoformat()
    return today.isoformat() if hasattr(today, "isoformat") else str(today)


def _date(text):
    try:
        return datetime.date.fromisoformat(str(text)[:10])
    except (TypeError, ValueError):
        return None


def _part(pack, name: str) -> dict:
    if pack is None:
        return {}
    try:
        data = pack.part(name)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _fmt(template, **values) -> str:
    """Подстановка в шаблон из пакета; неизвестные поля остаются пустыми, а не роняют команду."""
    class _Safe(dict):
        def __missing__(self, key):
            return ""
    try:
        return str(template).format_map(_Safe(values))
    except (ValueError, IndexError):
        return str(template)


def text(pack, key: str, default: str | None = None, **values) -> str:
    """Строка для человека из cost.texts; без пакета — ключ."""
    template = (_part(pack, "cost").get("texts") or {}).get(key)
    if template is None:
        template = default if default is not None else key
    return _fmt(template, **values) if values else str(template)


def _title(pack, key: str, default: str, **values) -> str:
    template = (_part(pack, "cost").get("titles") or {}).get(key, default)
    return _fmt(template, **values)


def section_titles(pack) -> dict:
    out = {s: s for s in SECTIONS}
    for entry in _part(pack, "cost").get("sections") or []:
        if isinstance(entry, dict) and entry.get("id") in out:
            out[entry["id"]] = entry.get("title", entry["id"])
    return out


def unit_name(pack, unit) -> str:
    """Название единицы: сначала cost.units (кг, л, упаковка), затем общий словарь пакета."""
    if unit is None:
        return ""
    own = (_part(pack, "cost").get("units") or {}).get(unit)
    if own:
        return str(own)
    return pack.term("units", unit) if pack is not None else str(unit)


def dims_text(pack, dims: dict | None, tile: dict | None = None) -> str:
    """Габариты строкой для поиска и отчёта: предмет в сантиметрах, плитка в миллиметрах."""
    if tile:
        return _title(pack, "tile_dims", "{w}x{h} mm", w=tile.get("w"), h=tile.get("h"))
    if not dims:
        return ""
    def cm(v):
        return "" if v is None else f"{v / 10:g}"
    if dims.get("d") is None:
        return _title(pack, "tile_dims", "{w}x{h} mm", w=dims.get("w"), h=dims.get("h"))
    return _title(pack, "item_dims", "{w}x{d}x{h} cm", w=cm(dims.get("w")), d=cm(dims.get("d")), h=cm(dims.get("h")))


def line_dims_text(pack, line: dict) -> str:
    """Габариты строки для поиска и отчёта; у дверей размер уже стоит в названии."""
    if line.get("rule", {}).get("measure") == "doors":
        return ""
    return dims_text(pack, line.get("dims"), line.get("tile"))


def basis_text(pack, b: dict | None) -> str:
    """Основание выбора одной фразой: количество и габариты."""
    if not isinstance(b, dict):
        return ""
    bits = []
    if b.get("net") is not None:
        bits.append(f"{b['net']:g} {unit_name(pack, b.get('unit'))}")
    elif b.get("base") is not None:
        bits.append(f"{b['base']:g}")
    if b.get("tile"):
        bits.append(dims_text(pack, None, {"w": b["tile"][0], "h": b["tile"][1]}))
    elif b.get("dims"):
        bits.append(dims_text(pack, dict(zip(("w", "d", "h"), b["dims"]))))
    return ", ".join(x for x in bits if x)


# ---------- порождение строк из модели ----------

def _line(line_id, section, kind, title, unit, net, measure, refs, **extra) -> dict:
    line = {"id": line_id, "section": section, "type": kind, "title": title,
            "rule": {"measure": measure, "refs": list(refs)},
            "unit": unit, "net": net, "waste": 0.0, "gross": None, "pack": None, "buy": None,
            "price": None, "price_unit": None, "price_source": None, "price_date": None,
            "city": None, "url": None, "store": None, "sum": None,
            "status": "draft", "candidates": [], "chosen": None,
            "priority": "must", "note": ""}
    rule_extra = extra.pop("rule", None)
    if rule_extra:
        line["rule"].update(rule_extra)
    line.update(extra)
    return line


def _roles(spec):
    if spec in (None, "*", "all"):
        return None
    if spec == "wet":
        return set(M.WET_ROLES)
    if spec == "living":
        return set(M.LIVING_ROLES)
    if spec == "kitchen":
        return set(M.KITCHEN_ROLES)
    if isinstance(spec, str):
        return {spec}
    return set(spec)


def _new_points(model: dict, kinds=None, state="new"):
    out = []
    for p in model.get("points", []):
        if p.get("state", "existing") != state:
            continue
        if kinds is not None and p.get("kind") not in kinds:
            continue
        out.append(p)
    return out


def _posts(point: dict) -> int:
    n = point.get("count")
    return int(n) if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0 else 1


def door_is_new(opening: dict) -> bool:
    """Дверь покупается: новый проём с полотном или существующий проём с пометкой leaf: new."""
    if opening.get("type") != "door" or opening.get("status") == "demolish":
        return False
    return opening.get("status") == "new" or opening.get("leaf") == "new"


def measure(model: dict, pack, recipe: dict, q: dict) -> tuple[float | None, list, list]:
    """Значение меры состава по модели: (величина, идентификаторы объектов, помещения).

    Меры: partition_demolish, partition_build, opening_fill (м²), opening_cut (шт.),
    floor_area, walls_area, ceiling_area (м², с фильтром roles), tile_area (м²),
    baseboard_unassigned (м), points и points_remove (kinds; count: posts | points),
    items (kinds), doors, doors_remove (шт.), manual (величины в модели нет).
    """
    name = recipe.get("measure")
    totals = q["partitions"]["totals"]
    if name in ("partition_demolish", "partition_build"):
        t = totals["demolish" if name == "partition_demolish" else "build"]
        return t["area"], t["ids"], []
    if name == "opening_fill":
        return totals["fill"]["area"], totals["fill"]["ids"], []
    if name == "opening_cut":
        return totals["cut"]["count"], totals["cut"]["ids"], []
    if name in ("floor_area", "walls_area", "ceiling_area"):
        surface = name.split("_")[0]
        roles = _roles(recipe.get("roles"))
        room_role = {r.get("id"): r.get("role") for r in model.get("rooms", [])}
        rows = [r for r in q["surfaces"] if r["surface"] == surface
                and (roles is None or room_role.get(r["room"]) in roles)]
        rooms = [r["room"] for r in rows]
        return Q.r2(sum(r["net"] for r in rows)), rooms, rooms
    if name == "tile_area":
        rows = [g for g in q["by_material"] if g.get("tile")]
        rooms = sorted({room for g in rows for room in g["rooms"]})
        return Q.r2(sum(g["net"] for g in rows)), [g["material"] for g in rows], rooms
    if name == "baseboard_unassigned":
        rows = [g for g in q["unassigned"] if g["surface"] == "baseboard"]
        return (rows[0]["net"], rows[0]["rooms"], rows[0]["rooms"]) if rows else (0, [], [])
    if name in ("points", "points_remove"):
        pts = _new_points(model, recipe.get("kinds"), "remove" if name == "points_remove" else "new")
        value = sum(_posts(p) for p in pts) if recipe.get("count") == "posts" else len(pts)
        return value, [p.get("id") for p in pts], sorted({p.get("room") for p in pts if p.get("room")})
    if name == "items":
        kinds = recipe.get("kinds")
        its = [i for i in model.get("items", []) if i.get("status") == "new"
               and (kinds is None or i.get("kind") in kinds)]
        return len(its), [i.get("id") for i in its], sorted({i.get("room") for i in its if i.get("room")})
    if name == "doors":
        ids = [o.get("id") for o in model.get("openings", []) if door_is_new(o)]
        return len(ids), ids, []
    if name == "doors_remove":
        walls = {w.get("id"): w for w in model.get("walls", [])}
        ids = [o.get("id") for o in model.get("openings", []) if o.get("type") == "door" and (
            o.get("status") == "demolish" or (walls.get(o.get("wall")) or {}).get("status") == "demolish"
            or (o.get("leaf") == "new" and o.get("status", "existing") == "existing"))]
        return len(ids), ids, []
    return None, [], []


def _match(material: dict, cond: dict) -> bool:
    if "kind" in cond and material.get("kind") != cond["kind"]:
        return False
    if "tile" in cond and bool(material.get("tile")) != bool(cond["tile"]):
        return False
    words = cond.get("name_contains")
    if words:
        name = str(material.get("name", "")).lower()
        if not any(str(w).lower() in name for w in words):
            return False
    return True


def _reference(cost: dict, key):
    if isinstance(key, dict):
        return key
    ref = (cost.get("references") or {}).get(key) if key else None
    return ref if isinstance(ref, dict) else None


def generate(model: dict, pack) -> list[dict]:
    """Строки сметы, которые порождает модель. Пользовательских данных в них нет."""
    cost = _part(pack, "cost")
    q = Q.summary(model, pack)
    materials = {m.get("id"): m for m in model.get("materials", [])}
    rooms = {r.get("id"): r for r in model.get("rooms", [])}
    lines: list[dict] = []

    # --- работы по составам пакета
    for recipe in cost.get("works") or []:
        if not isinstance(recipe, dict):
            continue
        if recipe.get("measure") == "finish":
            for g in q["by_material"]:
                material = materials.get(g["material"]) or {}
                variant = next((v for v in recipe.get("variants") or [] if _match(material, v.get("match") or {})), None)
                if variant is None or not g["net"]:
                    continue
                lines.append(_line(
                    f"work-fin-{g['material']}", "works", "work",
                    _fmt(variant.get("title", "{name}"), name=g["name"], code=g["code"] or ""),
                    g["unit"], g["net"], "material", [g["material"]], rooms=g["rooms"],
                    rule={"surfaces": g["surfaces"], "what": "net"},
                    reference=_reference(cost, variant.get("reference")),
                    hint=variant.get("note", ""), priority=variant.get("priority", "must")))
            continue
        value, refs, in_rooms = measure(model, pack, recipe, q)
        if not value:
            continue
        lines.append(_line(
            f"work-{recipe.get('id')}", "works", "work", recipe.get("title", recipe.get("id")),
            recipe.get("unit", "pcs"), value, recipe.get("measure"), refs, rooms=in_rooms,
            rule={k: recipe[k] for k in ("kinds", "roles", "count") if k in recipe},
            reference=_reference(cost, recipe.get("reference")),
            assumption=bool(recipe.get("assumption")), hint=recipe.get("note", ""),
            priority=recipe.get("priority", "must")))

    # --- черновые материалы по составам пакета
    for recipe in cost.get("rough_materials") or []:
        if not isinstance(recipe, dict):
            continue
        value, refs, in_rooms = measure(model, pack, recipe, q)
        manual = recipe.get("measure") == "manual"
        if not value and not manual:
            continue
        rate = recipe.get("rate")
        has_rate = isinstance(rate, (int, float)) and not isinstance(rate, bool)
        net = Q.r2(value * rate) if (has_rate and value) else None
        waste = recipe.get("waste")
        lines.append(_line(
            f"rough-{recipe.get('id')}", "rough_materials", "material", recipe.get("title", recipe.get("id")),
            recipe.get("unit", "pcs"), net, recipe.get("measure"), refs, rooms=in_rooms,
            rule={"base": value, "rate": rate if has_rate else None,
                  **{k: recipe[k] for k in ("kinds", "roles", "count") if k in recipe}},
            waste=float(waste) if isinstance(waste, (int, float)) else 0.0,
            assumption=bool(recipe.get("assumption")), hint=recipe.get("note", ""),
            priority=recipe.get("priority", "must")))

    # --- чистовые материалы: по материалам каталога проекта
    for g in q["by_material"]:
        line = _line(f"mat-{g['material']}", "finish_materials", "material", g["name"] or g["material"],
                     g["unit"], g["net"], "material", [g["material"]], rooms=g["rooms"],
                     rule={"surfaces": g["surfaces"], "what": "net"},
                     waste=g["waste"], waste_from=g["waste_from"], code=g["code"])
        if g.get("tile"):
            line["tile"] = g["tile"]
        lines.append(line)
    if (cost.get("baseboard") or {}).get("unassigned_line"):
        for g in q["unassigned"]:
            if g["surface"] == "baseboard" and g["net"]:
                lines.append(_line("mat-baseboard", "finish_materials", "material",
                                   _title(pack, "baseboard_unassigned", "baseboard"), g["unit"], g["net"],
                                   "baseboard_unassigned", g["rooms"], rooms=g["rooms"],
                                   waste=g["waste"], waste_from=g["waste_from"]))

    # --- двери: новые по размерам
    door_groups: dict = {}
    for o in model.get("openings", []):
        if not door_is_new(o):
            continue
        top = o.get("head") if isinstance(o.get("head"), (int, float)) else None
        height = top - (o.get("sill") or 0) if top is not None else None
        door_groups.setdefault((o.get("width"), height, bool(o.get("entrance"))), []).append(o.get("id"))
    for (width, height, entrance), ids in door_groups.items():
        key = "door_entrance" if entrance else "door"
        lines.append(_line(f"door-{width}x{height}" + ("-entrance" if entrance else ""), "doors", "product",
                           _title(pack, key, key + " {w}x{h}", w=width, h=height), "pcs", len(ids),
                           "doors", ids, dims={"w": width, "d": None, "h": height}))

    # --- предметы: одинаковые собираются в одну строку
    sections = dict(ITEM_SECTION)
    sections.update(cost.get("item_sections") or {})
    item_groups: dict = {}
    for it in model.get("items", []):
        if it.get("status") != "new" or it.get("keep") or not isinstance(it.get("rect"), list):
            continue
        dims = Q.item_dims(it)
        name = it.get("name") or (pack.term("items", it.get("kind", "other")) if pack is not None else it.get("kind"))
        item_groups.setdefault((it.get("kind"), name, dims["w"], dims["d"], dims["h"]), []).append(it)
    for (kind, name, w, d, h), its in item_groups.items():
        section = sections.get(kind, "furniture")
        if section not in SECTIONS:
            section = "furniture"
        lines.append(_line(f"item-{its[0]['id']}", section, "product", name, "pcs", len(its), "items",
                           [i["id"] for i in its], rooms=sorted({i.get("room") for i in its if i.get("room")}),
                           rule={"kind": kind}, dims={"w": w, "d": d, "h": h}))

    # --- электрика и свет по точкам
    mech: dict = {}
    frames: dict = {}
    lights: dict = {}
    appl: dict = {}
    for p in _new_points(model):
        kind, room = p.get("kind"), rooms.get(p.get("room")) or {}
        if kind in LIGHT_KINDS:
            lights.setdefault((p.get("room"), kind), []).append(p)
        elif kind in MECHANISM_KINDS:
            mech.setdefault((kind, room.get("role") in M.WET_ROLES), []).append(p)
            if kind in Q.ELECTRIC_FRAMES:
                frames.setdefault(_posts(p), []).append(p)
        elif kind in APPLIANCE_POINTS:
            appl.setdefault(kind, []).append(p)
    for (kind, wet), pts in mech.items():
        name = pack.term("points", kind) if pack is not None else kind
        title = _title(pack, "mechanism_wet" if wet else "mechanism", "{name}", name=name)
        lines.append(_line(f"el-{kind}" + ("-wet" if wet else ""), "electrical", "product", title, "pcs",
                           sum(_posts(p) for p in pts), "points", [p["id"] for p in pts],
                           rooms=sorted({p.get("room") for p in pts if p.get("room")}),
                           rule={"kinds": [kind], "count": "posts", "wet": wet}))
    for posts, pts in sorted(frames.items()):
        lines.append(_line(f"el-frame-{posts}", "electrical", "product", _title(pack, "frame", "frame x{n}", n=posts),
                           "pcs", len(pts), "points", [p["id"] for p in pts],
                           rooms=sorted({p.get("room") for p in pts if p.get("room")}),
                           rule={"count": "frames", "posts": posts}))
    for (room_id, kind), pts in lights.items():
        room = rooms.get(room_id) or {}
        name = pack.term("points", kind) if pack is not None else kind
        lines.append(_line(f"light-{room_id}-{kind}", "lighting", "product",
                           _title(pack, "light", "{name}: {room}", name=name, room=Q.room_name(room, pack) if room else room_id),
                           "pcs", sum(_posts(p) for p in pts), "points", [p["id"] for p in pts],
                           rooms=[room_id] if room_id else [], rule={"kinds": [kind], "count": "posts"}))
    for kind, pts in appl.items():
        name = pack.term("points", kind) if pack is not None else kind
        lines.append(_line(f"appl-{kind}", "appliances", "product", name, "pcs", len(pts), "points",
                           [p["id"] for p in pts], rooms=sorted({p.get("room") for p in pts if p.get("room")}),
                           rule={"kinds": [kind], "count": "points"}))

    order = {s: i for i, s in enumerate(SECTIONS)}
    lines.sort(key=lambda l: order[l["section"]])
    return lines


# ---------- пересчёт строки ----------

def basis(line: dict) -> dict:
    """То, от чего зависит годность выбранного товара: количество, единица, габариты, формат плитки."""
    tile = line.get("tile") or {}
    dims = line.get("dims") or {}
    return {"net": line.get("net"), "unit": line.get("unit"),
            "dims": [dims.get("w"), dims.get("d"), dims.get("h")] if dims else None,
            "tile": [tile.get("w"), tile.get("h")] if tile else None,
            "base": line.get("rule", {}).get("base")}


def has_user_data(line: dict) -> bool:
    return bool(line.get("candidates")) or line.get("price") is not None or line.get("chosen") is not None \
        or line.get("net_override") is not None


def recompute(line: dict) -> dict:
    """Пересчитывает gross, buy и sum строки по её net, запасу, фасовке и цене."""
    override = line.get("net_override")
    net = override if override is not None else line.get("net")
    unit = line.get("unit")
    line["sum"] = None
    line["sum_problem"] = None
    if net is None:
        line["gross"] = None
        line["buy"] = None
        if line.get("price") is not None:
            line["sum_problem"] = "no_quantity"
        return line
    waste = line.get("waste") or 0.0
    if line.get("type") == "work":
        waste = 0.0
    gross = Q.r2(net * (1 + waste))
    line["gross"] = gross
    need = gross
    tile = line.get("tile") if override is None else None
    face = None
    if tile and tile.get("pieces") and tile.get("w") and tile.get("h"):
        face = tile["w"] * tile["h"] / 1e6
        need = max(need, Q.r2(tile["pieces"] * face))
    pack_info = line.get("pack") if isinstance(line.get("pack"), dict) else None
    cover = Q._pack_cover(pack_info, unit)
    per_pack = pack_info.get("pieces") if pack_info else None
    if cover is None and face and isinstance(per_pack, (int, float)) and per_pack > 0:
        cover = per_pack * face
    packs = None
    if cover:
        packs = Q.ceil_safe(need / cover)
        if tile and tile.get("pieces") and isinstance(per_pack, (int, float)) and per_pack > 0:
            packs = max(packs, Q.ceil_safe(tile["pieces"] / per_pack))
    if unit == "pcs":
        qty = float(Q.ceil_safe(need))
        if cover:
            qty = float(Q.ceil_safe(packs * cover))
    else:
        qty = Q.r2(packs * cover) if packs and cover else need
    line["buy"] = {"qty": qty, "unit": unit, "packs": packs, "spare": Q.r2(qty - net)}
    price = line.get("price")
    if price is None:
        return line
    price_unit = line.get("price_unit") or unit
    if price_unit == "pack":
        if packs:
            line["sum"] = Q.r2(packs * price)
        else:
            line["sum_problem"] = "no_pack"
    elif price_unit == unit:
        line["sum"] = Q.r2(qty * price)
    else:
        line["sum_problem"] = "unit_mismatch"
    return line


def _status(line: dict, today: str, max_age) -> tuple[str, list]:
    has_choice = line.get("price") is not None or line.get("chosen") is not None
    if not has_user_data(line):
        return "draft", []
    reasons = []
    if line.get("orphan"):
        reasons.append({"why": "orphan"})
    accepted = line.get("accepted")
    if accepted is not None and accepted != basis(line):
        reasons.append({"why": "model", "from": accepted, "to": basis(line)})
    if isinstance(max_age, (int, float)) and max_age > 0:
        now = _date(today)
        dates = [line.get("price_date")] if line.get("price") is not None else \
            [c.get("date") for c in line.get("candidates") or []]
        dates = [d for d in (_date(x) for x in dates) if d]
        if now and dates and (now - min(dates)).days > max_age:
            reasons.append({"why": "price_age", "date": min(dates).isoformat(), "max_days": max_age})
    if reasons:
        return "stale", reasons
    if has_choice:
        return "chosen", []
    return "candidate" if line.get("candidates") else "draft", []


def refresh(est: dict, pack, brief: dict | None = None, today=None) -> dict:
    """Пересчитывает суммы и статусы всех строк и итоги сметы."""
    day = _today(today)
    max_age = _part(pack, "cost").get("price_max_age_days")
    for line in est.get("lines", []):
        recompute(line)
        for cand in line.get("candidates") or []:
            if not line.get("orphan"):
                fit = fit_check(line, cand, pack)
                cand["fit"] = fit["fit"]
                cand["fit_delta"] = fit["delta"]
        line["status"], line["stale_reasons"] = _status(line, day, max_age)
    est["totals"] = totals(est, pack, brief)
    return est


# ---------- сборка и пересборка ----------

def build(model: dict, pack, old: dict | None = None, brief: dict | None = None, today=None,
          model_name: str = "apartment.json", city: str | None = None, stores: list | None = None) -> tuple[dict, list]:
    """Создаёт смету из модели или обновляет прежнюю.

    Возвращает (смета, изменения). Выбранные товары, цены, кандидаты, приоритеты и
    примечания сохраняются; количества пересчитываются. Строка, у которой после
    правки модели изменились количество или габариты, получает статус stale.
    Строка, объект которой исчез из модели, остаётся с пометкой orphan, если в ней
    были данные пользователя, иначе удаляется.
    """
    day = _today(today)
    old = old or {}
    prev_lines = {l.get("id"): l for l in old.get("lines", [])}
    changes = []
    lines = []
    for line in generate(model, pack):
        prev = prev_lines.pop(line["id"], None)
        if prev is None:
            if old.get("lines"):
                changes.append({"id": line["id"], "change": "new", "title": line["title"]})
            lines.append(line)
            continue
        for key in KEEP:
            if key in prev:
                line[key] = prev[key]
        if has_user_data(line) and line.get("accepted") is None:
            line["accepted"] = basis(prev)
        if prev.get("net") != line.get("net"):
            changes.append({"id": line["id"], "change": "quantity", "title": line["title"],
                            "from": prev.get("net"), "to": line.get("net")})
        elif basis(prev) != basis(line):
            changes.append({"id": line["id"], "change": "dims", "title": line["title"]})
        lines.append(line)
    for prev in prev_lines.values():
        if prev.get("manual"):
            lines.append(prev)
        elif has_user_data(prev):
            prev["orphan"] = True
            lines.append(prev)
            changes.append({"id": prev.get("id"), "change": "orphan", "title": prev.get("title")})
        else:
            changes.append({"id": prev.get("id"), "change": "removed", "title": prev.get("title")})
    order = {s: i for i, s in enumerate(SECTIONS)}
    lines.sort(key=lambda l: order.get(l.get("section"), len(order)))
    meta = model.get("meta", {})
    est = {"schema": SCHEMA, "project": meta.get("name"), "model": model_name,
           "model_revision": meta.get("revision"), "model_sha": M.sha(model),
           "pack": meta.get("country_pack"), "region": meta.get("region"),
           "currency": meta.get("currency") or _part(pack, "manifest").get("currency"),
           "city": city if city is not None else old.get("city"),
           "stores": stores if stores is not None else old.get("stores", []),
           "created": old.get("created", day), "built": day,
           "room_names": {r.get("id"): Q.room_name(r, pack) for r in model.get("rooms", [])},
           "lines": lines}
    refresh(est, pack, brief, day)
    for line in est["lines"]:
        if line["status"] == "stale" and not any(c["id"] == line["id"] and c["change"] == "orphan" for c in changes):
            changes.append({"id": line["id"], "change": "stale", "title": line["title"],
                            "why": [r["why"] for r in line["stale_reasons"]]})
    return est, changes


# ---------- итоги ----------

def _budget(brief: dict | None):
    if not isinstance(brief, dict):
        return None
    b = brief.get("budget")
    if not isinstance(b, dict):
        return None
    def pick(*names):
        for n in names:
            if isinstance(b.get(n), (int, float)) and not isinstance(b.get(n), bool):
                return b[n]
        return None
    low, high = pick("min", "from", "low"), pick("max", "to", "high")
    if low is None and high is None:
        return None
    return {"min": low, "max": high, "currency": b.get("currency"), "includes": b.get("includes"),
            "state": b.get("state", b.get("status"))}


def totals(est: dict, pack, brief: dict | None = None) -> dict:
    """Итоги по разделам и общий итог. Строки без суммы в итог не входят и считаются отдельно."""
    titles = section_titles(pack)
    by_section = {s: {"section": s, "title": titles[s], "lines": 0, "priced": 0, "unpriced": 0,
                      "stale": 0, "sum": 0.0} for s in SECTIONS}
    by_priority = {p: 0.0 for p in PRIORITIES}
    reference_sum, reference_lines = 0.0, 0
    stale = orphans = 0
    for line in est.get("lines", []):
        if line.get("orphan"):
            orphans += 1
            continue
        sec = by_section.get(line.get("section"))
        if sec is None:
            continue
        sec["lines"] += 1
        if line.get("status") == "stale":
            sec["stale"] += 1
            stale += 1
        if line.get("sum") is None:
            sec["unpriced"] += 1
            ref = line.get("reference")
            net = line.get("net_override") if line.get("net_override") is not None else line.get("net")
            if isinstance(ref, dict) and isinstance(ref.get("price"), (int, float)) \
                    and ref.get("unit") == line.get("unit") and net is not None:
                reference_sum += ref["price"] * net
                reference_lines += 1
            continue
        sec["priced"] += 1
        sec["sum"] += line["sum"]
        if line.get("priority") in by_priority:
            by_priority[line["priority"]] += line["sum"]
    sections = [s for s in by_section.values() if s["lines"]]
    for s in sections:
        s["sum"] = Q.r2(s["sum"])
    total = Q.r2(sum(s["sum"] for s in sections))
    count = sum(s["lines"] for s in sections)
    unpriced = sum(s["unpriced"] for s in sections)
    out = {"by_section": sections, "total": total, "lines": count, "priced": count - unpriced,
           "unpriced": unpriced, "complete": unpriced == 0 and count > 0, "stale": stale, "orphans": orphans,
           "by_priority": {k: Q.r2(v) for k, v in by_priority.items()},
           "reference": {"sum": Q.r2(reference_sum), "lines": reference_lines}, "reserve": None, "budget": None}
    reserve = _part(pack, "cost").get("reserve") or {}
    if isinstance(reserve.get("share"), (int, float)):
        out["reserve"] = {"share": reserve["share"], "sum": Q.r2(total * reserve["share"])}
    budget = _budget(brief)
    if budget:
        low, high = budget["min"], budget["max"]
        if high is not None and total > high:
            position = "above"
        elif low is not None and total < low:
            position = "below"
        else:
            position = "within"
        budget.update({"position": position, "over": Q.r2(total - high) if position == "above" else 0.0,
                       "final": out["complete"]})
        out["budget"] = budget
    return out


# ---------- правка строк ----------

def find(est: dict, line_id: str) -> dict:
    for line in est.get("lines", []):
        if line.get("id") == line_id:
            return line
    raise EstimateError(f"строки {line_id} в смете нет; список строк — команда estimate todo или estimate report")


def clean_url(url: str, pack=None) -> str:
    """Чистая ссылка: без меток кампаний и параметров отслеживания из списка пакета."""
    parts = urlsplit(str(url).strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise EstimateError(f"ссылка должна начинаться с http:// или https://: {url}")
    patterns = ["utm_*"] + [str(p).lower() for p in _part(pack, "stores").get("strip_params") or []]
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not any(fnmatch.fnmatch(k.lower(), p) for p in patterns)]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def store_list(pack) -> list[dict]:
    return [s for s in _part(pack, "stores").get("stores") or [] if isinstance(s, dict) and s.get("id")]


def store_by_url(url: str | None, pack) -> str | None:
    if not url:
        return None
    host = urlsplit(url).netloc.lower()
    for store in store_list(pack):
        domains = [store.get("domain")] + list(store.get("domains") or [])
        for domain in domains:
            if domain and (host == domain or host.endswith("." + domain)):
                return store["id"]
    return None


def _number(value, what: str):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise EstimateError(f"{what}: нужно число")
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        try:
            number = float(str(value).replace(" ", "").replace(" ", "").replace(",", "."))
        except ValueError:
            raise EstimateError(f"{what}: нужно число, получено «{value}»") from None
    if number < 0:
        raise EstimateError(f"{what}: число не может быть отрицательным")
    return number


def _norm_dims(raw):
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        raw = dict(zip(("w", "d", "h"), raw))
    if not isinstance(raw, dict):
        raise EstimateError("dims: нужен объект {\"w\":…, \"d\":…, \"h\":…} в миллиметрах")
    out = {k: _number(raw.get(k), f"dims.{k}") for k in ("w", "d", "h")}
    return out if any(v is not None for v in out.values()) else None


def _norm_pack(raw):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise EstimateError("pack: нужен объект, например {\"size\": 1.44, \"unit\": \"m2\", \"pieces\": 4}")
    out = {"size": _number(raw.get("size"), "pack.size"), "unit": raw.get("unit"),
           "pieces": _number(raw.get("pieces"), "pack.pieces"), "covers": _number(raw.get("covers"), "pack.covers")}
    return out if any(v is not None for k, v in out.items() if k != "unit") else None


def normalize_candidate(raw: dict, est: dict, line: dict, pack, today=None) -> dict:
    """Приводит кандидата к контракту: название, цена, ссылка, габариты, магазин, дата, город, фасовка."""
    if not isinstance(raw, dict):
        raise EstimateError("кандидат должен быть объектом JSON")
    if not str(raw.get("title", "")).strip():
        raise EstimateError("у кандидата нет названия (title)")
    cand = {"title": str(raw["title"]).strip(), "price": _number(raw.get("price"), "price"),
            "price_unit": raw.get("price_unit") or line.get("unit"),
            "url": clean_url(raw["url"], pack) if raw.get("url") else None,
            "dims": _norm_dims(raw.get("dims")), "store": raw.get("store"),
            "date": raw.get("date") or _today(today), "city": raw.get("city") or est.get("city"),
            "pack": _norm_pack(raw.get("pack")), "sku": raw.get("sku"), "note": raw.get("note", "")}
    if _date(cand["date"]) is None:
        raise EstimateError(f"дата кандидата должна быть в виде ГГГГ-ММ-ДД: {cand['date']}")
    if not cand["store"]:
        cand["store"] = store_by_url(cand["url"], pack)
    return cand


def fit_check(line: dict, cand: dict, pack) -> dict:
    """Сверяет габариты товара с предметом или плиткой модели.

    Возвращает {"fit": "ok" | "differs" | "unknown", "delta": {...}, "ops": [...]}:
    ops — операции правки модели, которые приведут её к товару.
    """
    dims = cand.get("dims")
    if not dims:
        return {"fit": "unknown", "delta": {}, "ops": []}
    tol = _part(pack, "cost").get("dims_tolerance_mm")
    tol = tol if isinstance(tol, (int, float)) else 0
    tile = line.get("tile")
    if tile:
        got = sorted(v for v in (dims.get("w"), dims.get("d") if dims.get("h") is None else dims.get("h")) if v)
        want = sorted([tile.get("w"), tile.get("h")])
        if len(got) != 2:
            return {"fit": "unknown", "delta": {}, "ops": []}
        delta = {"w": got[0] - want[0], "h": got[1] - want[1]}
        if all(abs(v) <= tol for v in delta.values()):
            return {"fit": "ok", "delta": delta, "ops": []}
        w, h = (dims.get("w"), dims.get("h") if dims.get("h") is not None else dims.get("d"))
        ops = [{"op": "set", "id": ref, "fields": {"tile": {"w": int(w), "h": int(h)}}}
               for ref in line.get("rule", {}).get("refs", [])]
        return {"fit": "differs", "delta": delta, "ops": ops}
    own = line.get("dims")
    if not own:
        return {"fit": "unknown", "delta": {}, "ops": []}
    delta = {k: dims[k] - own[k] for k in ("w", "d", "h") if dims.get(k) is not None and own.get(k) is not None}
    if not delta:
        return {"fit": "unknown", "delta": {}, "ops": []}
    if all(abs(v) <= tol for v in delta.values()):
        return {"fit": "ok", "delta": delta, "ops": []}
    ops = []
    if line.get("rule", {}).get("measure") == "items":
        size = {name: int(dims[k]) for k, name in (("w", "width"), ("d", "depth"), ("h", "height"))
                if dims.get(k) is not None}
        ops = [{"op": "resize", "id": ref, **size} for ref in line["rule"].get("refs", [])]
    return {"fit": "differs", "delta": delta, "ops": ops}


def add_candidate(est: dict, line_id: str, raw: dict, pack, today=None, replace: int | None = None) -> tuple[dict, dict]:
    """Записывает кандидата в строку. Возвращает (кандидат, результат сверки габаритов)."""
    line = find(est, line_id)
    if line.get("type") == "work":
        raise EstimateError("у работ кандидатов нет: задайте цену через --price или --use-reference")
    cand = normalize_candidate(raw, est, line, pack, today)
    fit = fit_check(line, cand, pack)
    cand["fit"] = fit["fit"]
    if fit["delta"]:
        cand["fit_delta"] = fit["delta"]
    cands = line.setdefault("candidates", [])
    if replace is not None:
        if not 1 <= replace <= len(cands):
            raise EstimateError(f"кандидата №{replace} у строки нет")
        cands[replace - 1] = cand
        if line.get("chosen") == replace:
            _apply_choice(line, cand)
    else:
        if len(cands) >= MAX_CANDIDATES:
            raise EstimateError(f"у строки уже {MAX_CANDIDATES} кандидата; замените один: --replace <номер>")
        cands.append(cand)
    if line.get("accepted") is None or line.get("price") is None:
        line["accepted"] = basis(line)
    return cand, fit


def _apply_choice(line: dict, cand: dict) -> None:
    for key in ("price", "price_unit", "url", "store", "city", "pack"):
        line[key] = cand.get(key)
    line["price_date"] = cand.get("date")
    line["price_source"] = "store_page" if cand.get("url") else "user"


def choose(est: dict, line_id: str, n: int) -> dict:
    """Выбирает кандидата №n (с единицы); 0 снимает выбор."""
    line = find(est, line_id)
    cands = line.get("candidates") or []
    if n == 0:
        line["chosen"] = None
        for key in ("price", "price_unit", "price_source", "price_date", "url", "store", "pack"):
            line[key] = None
        line["accepted"] = basis(line) if cands else None
        return line
    if not 1 <= n <= len(cands):
        raise EstimateError(f"кандидата №{n} у строки {line_id} нет: всего {len(cands)}")
    line["chosen"] = n
    _apply_choice(line, cands[n - 1])
    line["accepted"] = basis(line)
    return line


def set_price(est: dict, line_id: str, price, unit=None, source=None, url=None, date=None, store=None,
              city=None, pack=None, today=None) -> dict:
    """Задаёт цену вручную: смета подрядчика, цена со слов пользователя, своя ссылка."""
    line = find(est, line_id)
    line["price"] = _number(price, "price")
    line["price_unit"] = unit or line.get("price_unit") or line.get("unit")
    line["price_source"] = source or "user"
    line["price_date"] = date or _today(today)
    if _date(line["price_date"]) is None:
        raise EstimateError(f"дата цены должна быть в виде ГГГГ-ММ-ДД: {line['price_date']}")
    if url:
        line["url"] = clean_url(url, pack)
        line["store"] = store or store_by_url(line["url"], pack)
    elif store:
        line["store"] = store
    line["city"] = city or line.get("city") or est.get("city")
    line["chosen"] = None
    line["accepted"] = basis(line)
    return line


def use_reference(est: dict, line_id: str, today=None) -> dict:
    """Берёт ценой работы ориентир из пакета. Источник цены помечается как рыночный ориентир."""
    line = find(est, line_id)
    ref = line.get("reference")
    if not isinstance(ref, dict) or not isinstance(ref.get("price"), (int, float)):
        raise EstimateError(f"у строки {line_id} нет ориентира цены в пакете")
    if ref.get("unit") != line.get("unit"):
        raise EstimateError("единица ориентира не совпадает с единицей строки")
    line["price"] = float(ref["price"])
    line["price_unit"] = ref["unit"]
    line["price_source"] = "market_estimate"
    line["price_date"] = _today(today)
    line["price_ref"] = ", ".join(str(x) for x in (ref.get("source"), ref.get("year")) if x)
    line["price_ref_url"] = ref.get("url")
    line["chosen"] = None
    line["accepted"] = basis(line)
    return line


def set_fields(est: dict, line_id: str, priority=None, note=None, qty=None, qty_note=None, pack_info=None,
               confirm=False) -> dict:
    line = find(est, line_id)
    if priority is not None:
        if priority not in PRIORITIES:
            raise EstimateError(f"приоритет: {', '.join(PRIORITIES)}")
        line["priority"] = priority
    if note is not None:
        line["note"] = note
    if qty is not None:
        if str(qty).lower() in ("auto", "none", "model"):
            line["net_override"] = None
            line["override_note"] = None
        else:
            line["net_override"] = _number(qty, "qty")
            line["override_note"] = qty_note or line.get("override_note") or ""
    if pack_info is not None:
        line["pack"] = _norm_pack(pack_info)
    if confirm or qty is not None:
        line["accepted"] = basis(line)
    return line


# ---------- что осталось подобрать ----------

def todo(est: dict, pack, section: str | None = None) -> list[dict]:
    """Строки, которым нужно действие, с готовыми поисковыми запросами.

    need: quantity (нет количества — нужен расход), candidates (нет вариантов),
    choice (варианты есть, выбора нет), recheck (устарела), price (выбрано, но
    сумму посчитать нельзя), work_price (работа без цены).
    """
    cost = _part(pack, "cost")
    stores = store_list(pack)
    selected = est.get("stores") or []
    pool = [s for s in stores if s["id"] in selected] if selected else stores
    default_query = (_part(pack, "stores").get("defaults") or {}).get("query", "{title} {dims}")
    work_query = (cost.get("work_price_sources") or {}).get("query", "{title} {city}")
    city = est.get("city") or ""
    out = []
    for line in est.get("lines", []):
        if line.get("orphan") or (section and line.get("section") != section):
            continue
        status = line.get("status")
        net = line.get("net_override") if line.get("net_override") is not None else line.get("net")
        if line.get("type") == "work":
            need = "work_price" if line.get("price") is None else ("recheck" if status == "stale" else None)
        elif net is None:
            need = "quantity"
        elif status == "draft":
            need = "candidates"
        elif status == "candidate":
            need = "choice"
        elif status == "stale":
            need = "recheck"
        elif line.get("sum") is None:
            need = "price"
        else:
            need = None
        if need is None:
            continue
        dims = line_dims_text(pack, line)
        entry = {"id": line["id"], "section": line["section"], "type": line["type"], "title": line["title"],
                 "need": need, "unit": line.get("unit"), "net": net,
                 "buy": (line.get("buy") or {}).get("qty"), "dims": dims, "status": status,
                 "priority": line.get("priority"), "hint": line.get("hint", ""),
                 "problem": line.get("sum_problem"), "stale_reasons": line.get("stale_reasons", []),
                 "reference": line.get("reference"), "base": line.get("rule", {}).get("base"), "queries": []}
        if line.get("type") == "work":
            entry["queries"].append({"store": None, "title": None, "query": " ".join(_fmt(
                work_query, title=line["title"], unit=unit_name(pack, line.get("unit")), city=city).split())})
        elif need in ("candidates", "recheck", "quantity"):
            for store in pool:
                covers = store.get("sections")
                if covers and line["section"] not in covers:
                    continue
                query = _fmt(store.get("query") or default_query, title=line["title"], dims=dims, city=city,
                             domain=store.get("domain", ""), unit=unit_name(pack, line.get("unit")))
                entry["queries"].append({"store": store["id"], "title": store.get("title", store["id"]),
                                         "query": " ".join(query.split())})
        out.append(entry)
    return out


# ---------- отчёт для человека ----------

def _num_fmt(pack):
    fmt = _part(pack, "cost").get("number_format") or {}
    return fmt.get("decimal", "."), fmt.get("thousands", " ")


def fmt_qty(value, pack) -> str:
    if value is None:
        return ""
    dec, _ = _num_fmt(pack)
    s = f"{float(value):.2f}".rstrip("0").rstrip(".")
    return s.replace(".", dec)


def fmt_money(value, pack, est: dict | None = None) -> str:
    if value is None:
        return ""
    dec, thousands = _num_fmt(pack)
    whole = abs(float(value) - round(float(value))) < 0.005
    s = f"{float(value):,.0f}" if whole else f"{float(value):,.2f}"
    s = s.replace(",", "\u0001").replace(".", dec).replace("\u0001", thousands)
    sign = _part(pack, "manifest").get("currency_sign") or (est or {}).get("currency") or ""
    return f"{s} {sign}".strip()


def _line_cells(line: dict, pack, est: dict) -> dict:
    """Ячейки строки отчёта простым текстом."""
    unit = unit_name(pack, line.get("unit"))
    net = line.get("net_override") if line.get("net_override") is not None else line.get("net")
    buy = line.get("buy") or {}
    cells = {"title": line.get("title", ""), "link": line.get("url")}
    extra = []
    dims = line_dims_text(pack, line)
    if dims:
        extra.append(dims)
    if line.get("rooms") and line.get("type") != "work":
        names = est.get("room_names") or {}
        extra.append(", ".join(str(names.get(r, r)) for r in line["rooms"]))
    cells["extra"] = "; ".join(extra)
    cells["net"] = f"{fmt_qty(net, pack)} {unit}" if net is not None else text(pack, "qty_unknown")
    cells["waste"] = f"{fmt_qty((line.get('waste') or 0) * 100, pack)} %" if line.get("waste") else ""
    if buy:
        cells["buy"] = f"{fmt_qty(buy.get('qty'), pack)} {unit}"
        if buy.get("packs"):
            cells["buy"] += f" ({buy['packs']} {text(pack, 'packs')})"
    else:
        cells["buy"] = ""
    if line.get("price") is not None:
        per = "packs" if line.get("price_unit") == "pack" else None
        per_name = text(pack, per) if per else unit_name(pack, line.get("price_unit") or line.get("unit"))
        cells["price"] = f"{fmt_money(line['price'], pack, est)}/{per_name}"
    else:
        cells["price"] = text(pack, "price_unknown")
    cells["sum"] = fmt_money(line.get("sum"), pack, est) if line.get("sum") is not None else text(pack, "price_unknown")
    source = []
    stores = {s["id"]: s.get("title", s["id"]) for s in store_list(pack)}
    if line.get("price") is not None:
        if line.get("store"):
            source.append(stores.get(line["store"], str(line["store"])))
        elif line.get("price_source"):
            label = text(pack, "source_" + str(line["price_source"]), str(line["price_source"]))
            source.append(f"{label}: {line['price_ref']}" if line.get("price_ref") else label)
        if line.get("city"):
            source.append(str(line["city"]))
        if line.get("price_date"):
            source.append(text(pack, "price_on", date=line["price_date"]))
    cells["source"] = ", ".join(source)
    statuses = _part(pack, "cost").get("statuses") or {}
    status = [statuses.get(line.get("status"), str(line.get("status")))]
    for reason in line.get("stale_reasons") or []:
        if reason["why"] == "model":
            status.append(text(pack, "stale_model"))
        elif reason["why"] == "price_age":
            status.append(text(pack, "stale_price", days=reason.get("max_days")))
        elif reason["why"] == "orphan":
            status.append(text(pack, "orphan"))
    cells["status"] = "; ".join(status)
    notes = []
    priorities = _part(pack, "cost").get("priorities") or {}
    if line.get("priority") and line.get("priority") != "must":
        notes.append(priorities.get(line["priority"], line["priority"]))
    if line.get("assumption") and not line.get("hint"):
        notes.append(text(pack, "assumption"))
    if line.get("net_override") is not None:
        notes.append(text(pack, "override") + (f": {line['override_note']}" if line.get("override_note") else ""))
    if line.get("hint"):
        notes.append(line["hint"])
    ref = line.get("reference")
    if isinstance(ref, dict) and line.get("price") is None and ref.get("price") is not None:
        notes.append(text(pack, "reference", price=fmt_money(ref["price"], pack, est),
                          unit=unit_name(pack, ref.get("unit")), source=ref.get("source", ""), year=ref.get("year", "")))
    chosen = line.get("chosen")
    cands = line.get("candidates") or []
    if chosen and 1 <= chosen <= len(cands) and cands[chosen - 1].get("fit") == "differs":
        notes.append(text(pack, "dims_differs"))
    if line.get("note"):
        notes.append(line["note"])
    cells["note"] = " ".join(n.rstrip(".") + "." for n in notes if n)
    return cells


def _summary_lines(est: dict, pack) -> list[str]:
    """Абзацы под таблицей итогов: неполнота, устаревшие строки, бюджет, резерв, ориентир по работам."""
    t = est.get("totals") or {}
    out = []
    if t.get("unpriced"):
        out.append(text(pack, "incomplete", n=t["unpriced"], all=t.get("lines")))
    elif t.get("lines"):
        out.append(text(pack, "complete"))
    if t.get("stale"):
        out.append(text(pack, "stale", n=t["stale"], days=_part(pack, "cost").get("price_max_age_days", "")))
    budget = t.get("budget")
    if budget:
        rng = text(pack, "budget_range", min=fmt_money(budget.get("min"), pack, est) or "…",
                   max=fmt_money(budget.get("max"), pack, est) or "…")
        verdict = text(pack, "budget_" + budget["position"], over=fmt_money(budget.get("over"), pack, est))
        line = f"{text(pack, 'budget')}: {rng} — {verdict}."
        if not budget.get("final"):
            line += " " + text(pack, "budget_incomplete")
        out.append(line)
    else:
        out.append(text(pack, "budget_none"))
    reserve = t.get("reserve")
    if reserve and t.get("total"):
        out.append(f"{text(pack, 'reserve', pct=fmt_qty(reserve['share'] * 100, pack))}: {fmt_money(reserve['sum'], pack, est)}.")
    ref = t.get("reference") or {}
    if ref.get("lines"):
        out.append(f"{text(pack, 'reference_total')}: {fmt_money(ref['sum'], pack, est)}.")
    by_priority = t.get("by_priority") or {}
    if any(by_priority.get(p) for p in ("want", "later")):
        names = _part(pack, "cost").get("priorities") or {}
        parts = [f"{names.get(p, p)} — {fmt_money(by_priority[p], pack, est)}" for p in PRIORITIES if by_priority.get(p)]
        out.append(f"{text(pack, 'by_priority')}: " + "; ".join(parts) + ".")
    return out


def _caveats(est: dict, pack) -> list[str]:
    keys = ["caveat_prices", "caveat_stock", "caveat_works", "caveat_rough", "caveat_delivery", "caveat_replace"]
    return [text(pack, k) for k in keys]


def _header(est: dict, pack) -> str:
    stores = {s["id"]: s.get("title", s["id"]) for s in store_list(pack)}
    names = ", ".join(stores.get(s, str(s)) for s in est.get("stores") or []) or "—"
    return (f"{text(pack, 'date')}: {est.get('built', '')} · {text(pack, 'city')}: "
            f"{est.get('city') or text(pack, 'city_unknown')} · {text(pack, 'stores')}: {names} · "
            f"{text(pack, 'model')}: {est.get('model', '')}, {text(pack, 'revision')} {est.get('model_revision', '')}")


COLUMNS = ("col_n", "col_title", "col_net", "col_waste", "col_buy", "col_price", "col_sum",
           "col_source", "col_status", "col_note")


def _rows(est: dict, pack, section: str) -> list[tuple[dict, dict]]:
    return [(l, _line_cells(l, pack, est)) for l in est.get("lines", [])
            if l.get("section") == section and not l.get("orphan")]


def _candidate_text(cand: dict, n: int, line: dict, pack, est: dict) -> str:
    stores = {s["id"]: s.get("title", s["id"]) for s in store_list(pack)}
    bits = [f"{n}. {cand.get('title', '')}"]
    if cand.get("price") is not None:
        per = text(pack, "packs") if cand.get("price_unit") == "pack" else unit_name(pack, cand.get("price_unit"))
        bits.append(f"{fmt_money(cand['price'], pack, est)}/{per}")
    if cand.get("dims"):
        bits.append(f"{text(pack, 'dims')}: {dims_text(pack, cand['dims'])}")
    if cand.get("fit") == "differs":
        bits.append(text(pack, "dims_differs"))
    if cand.get("store"):
        bits.append(stores.get(cand["store"], str(cand["store"])))
    if cand.get("date"):
        bits.append(text(pack, "price_on", date=cand["date"]))
    if line.get("chosen") == n:
        bits.append(text(pack, "chosen_mark"))
    return " — ".join(bits)


def report_md(est: dict, pack) -> str:
    """Смета для человека в Markdown."""
    t = est.get("totals") or {}
    out = [f"# {text(pack, 'report_title')}: {est.get('project') or ''}".rstrip(": "), "", _header(est, pack), "",
           f"## {text(pack, 'summary')}", "",
           f"| {text(pack, 'section')} | {text(pack, 'lines')} | {text(pack, 'no_price')} | {text(pack, 'sum')} |",
           "|---|---:|---:|---:|"]
    for s in t.get("by_section", []):
        out.append(f"| {s['title']} | {s['lines']} | {s['unpriced'] or ''} | {fmt_money(s['sum'], pack, est) if s['priced'] else text(pack, 'price_unknown')} |")
    label = text(pack, "total") if t.get("complete") else text(pack, "total_incomplete")
    out += [f"| **{label}** | {t.get('lines', 0)} | {t.get('unpriced') or ''} | **{fmt_money(t.get('total', 0), pack, est)}** |", ""]
    out += [p + "\n" for p in _summary_lines(est, pack)]
    n = 0
    for s in t.get("by_section", []):
        out += [f"## {s['title']}", "", "| " + " | ".join(text(pack, c) for c in COLUMNS) + " |",
                "|---:|---|---:|---:|---:|---:|---:|---|---|---|"]
        cands_block = []
        for line, c in _rows(est, pack, s["section"]):
            n += 1
            title = c["title"].replace("|", "\\|")
            if c["link"]:
                title = f"[{title}]({c['link']})"
            if c["extra"]:
                title += f"<br>{c['extra']}"
            cells = [str(n), title, c["net"], c["waste"], c["buy"], c["price"], c["sum"], c["source"], c["status"], c["note"]]
            out.append("| " + " | ".join(x.replace("\n", " ") for x in cells) + " |")
            if line.get("candidates") and line.get("chosen") is None:
                cands_block.append(f"**{n}. {line['title']}** — {text(pack, 'candidates').lower()}:")
                for i, cand in enumerate(line["candidates"], 1):
                    entry = _candidate_text(cand, i, line, pack, est)
                    cands_block.append(f"  - {entry}" + (f" — [{text(pack, 'link')}]({cand['url']})" if cand.get("url") else ""))
        out.append("")
        if cands_block:
            out += cands_block + [""]
    out += [f"## {text(pack, 'caveats')}", ""] + [f"- {c}" for c in _caveats(est, pack)] + [""]
    return "\n".join(out)


def report_html(est: dict, pack) -> str:
    """Смета для человека одним HTML-файлом без внешних зависимостей."""
    e = html.escape
    t = est.get("totals") or {}
    lang = _part(pack, "manifest").get("lang", "en")
    title = f"{text(pack, 'report_title')}: {est.get('project') or ''}".rstrip(": ")
    css = ("body{font:15px/1.45 -apple-system,'Segoe UI',Roboto,Arial,sans-serif;color:#1b1b1b;margin:24px auto;"
           "max-width:1180px;padding:0 16px}h1{font-size:24px}h2{font-size:18px;margin-top:28px}"
           "table{border-collapse:collapse;width:100%;margin:8px 0 14px}th,td{border:1px solid #d5d5d5;"
           "padding:6px 8px;vertical-align:top;text-align:left}th{background:#f3f3f1}td.n,th.n{text-align:right;"
           "white-space:nowrap}.meta,.small{color:#555;font-size:13px}.stale{background:#fff4e0}"
           ".draft td.s{color:#8a8a8a}tfoot td{font-weight:600;background:#fafaf8}ul{padding-left:20px}"
           "@media print{body{margin:0;max-width:none}a{color:inherit;text-decoration:none}}")
    out = [f"<!doctype html><html lang=\"{e(lang)}\"><head><meta charset=\"utf-8\">",
           "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">",
           f"<title>{e(title)}</title><style>{css}</style></head><body>",
           f"<h1>{e(title)}</h1><p class=\"meta\">{e(_header(est, pack))}</p>",
           f"<h2>{e(text(pack, 'summary'))}</h2><table><thead><tr><th>{e(text(pack, 'section'))}</th>"
           f"<th class=\"n\">{e(text(pack, 'lines'))}</th><th class=\"n\">{e(text(pack, 'no_price'))}</th>"
           f"<th class=\"n\">{e(text(pack, 'sum'))}</th></tr></thead><tbody>"]
    for s in t.get("by_section", []):
        money = fmt_money(s["sum"], pack, est) if s["priced"] else text(pack, "price_unknown")
        out.append(f"<tr><td>{e(s['title'])}</td><td class=\"n\">{s['lines']}</td>"
                   f"<td class=\"n\">{s['unpriced'] or ''}</td><td class=\"n\">{e(money)}</td></tr>")
    label = text(pack, "total") if t.get("complete") else text(pack, "total_incomplete")
    out.append(f"</tbody><tfoot><tr><td>{e(label)}</td><td class=\"n\">{t.get('lines', 0)}</td>"
               f"<td class=\"n\">{t.get('unpriced') or ''}</td><td class=\"n\">{e(fmt_money(t.get('total', 0), pack, est))}</td>"
               "</tr></tfoot></table>")
    out += [f"<p>{e(p)}</p>" for p in _summary_lines(est, pack)]
    n = 0
    for s in t.get("by_section", []):
        out.append(f"<h2>{e(s['title'])}</h2><table><thead><tr>")
        for col in COLUMNS:
            numeric = col in ("col_n", "col_net", "col_waste", "col_buy", "col_price", "col_sum")
            cls = ' class="n"' if numeric else ""
            out.append(f"<th{cls}>{e(text(pack, col))}</th>")
        out.append("</tr></thead><tbody>")
        for line, c in _rows(est, pack, s["section"]):
            n += 1
            name = e(c["title"])
            if c["link"]:
                name = f"<a href=\"{e(c['link'], quote=True)}\" rel=\"noopener\">{name}</a>"
            if c["extra"]:
                name += f"<div class=\"small\">{e(c['extra'])}</div>"
            if line.get("candidates") and line.get("chosen") is None:
                items = []
                for i, cand in enumerate(line["candidates"], 1):
                    entry = e(_candidate_text(cand, i, line, pack, est))
                    if cand.get("url"):
                        entry += f" — <a href=\"{e(cand['url'], quote=True)}\" rel=\"noopener\">{e(text(pack, 'link'))}</a>"
                    items.append(f"<li>{entry}</li>")
                name += f"<div class=\"small\">{e(text(pack, 'candidates'))}:<ul>{''.join(items)}</ul></div>"
            out.append(f"<tr class=\"{e(str(line.get('status')))}\"><td class=\"n\">{n}</td><td>{name}</td>"
                       f"<td class=\"n\">{e(c['net'])}</td><td class=\"n\">{e(c['waste'])}</td>"
                       f"<td class=\"n\">{e(c['buy'])}</td><td class=\"n\">{e(c['price'])}</td>"
                       f"<td class=\"n\">{e(c['sum'])}</td><td class=\"small\">{e(c['source'])}</td>"
                       f"<td class=\"s\">{e(c['status'])}</td><td class=\"small\">{e(c['note'])}</td></tr>")
        out.append("</tbody></table>")
    out.append(f"<h2>{e(text(pack, 'caveats'))}</h2><ul>")
    out += [f"<li>{e(c)}</li>" for c in _caveats(est, pack)]
    out.append("</ul></body></html>")
    return "\n".join(out) + "\n"


# ---------- связь с моделью ----------

def link_ops(est: dict, model: dict) -> list[dict]:
    """Операции set, которые проставляют в модели items[].product и materials[].product.

    Значение product — идентификатор строки сметы с выбранным товаром. Если выбор
    у строки снят, ссылка в модели очищается.
    """
    wanted: dict = {}
    for line in est.get("lines", []):
        if line.get("orphan") or line.get("type") == "work":
            continue
        measure_name = line.get("rule", {}).get("measure")
        if measure_name not in ("items", "material"):
            continue
        picked = line.get("chosen") is not None or line.get("price") is not None
        for ref in line.get("rule", {}).get("refs", []):
            wanted[ref] = line["id"] if picked else None
    line_ids = {l.get("id") for l in est.get("lines", [])}
    ops = []
    for section in ("items", "materials"):
        for obj in model.get(section, []):
            oid, current = obj.get("id"), obj.get("product")
            if oid in wanted:
                target = wanted[oid]
            elif isinstance(current, str) and (current in line_ids or current.startswith(("item-", "mat-"))):
                target = None  # ссылка на строку, которая больше не относится к объекту
            else:
                continue
            if current != target:
                ops.append({"op": "set", "id": oid, "fields": {"product": target}})
    return ops
