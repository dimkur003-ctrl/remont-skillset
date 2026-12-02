"""Проверка модели квартиры на соответствие контракту docs/MODEL.md.

Возвращает список проблем. Уровень error означает, что остальные инструменты
могут работать неверно; warning — что данные стоит уточнить.
"""
from __future__ import annotations

from . import model as M

WALL_LAYERS = {"bearing", "partition"}
WALL_KINDS = {"facade", "interapartment", "inner"}
STATUSES = {"existing", "demolish", "new"}
ITEM_STATUSES = {"existing", "new", "remove"}
OPENING_TYPES = {"door", "window", "opening"}
ROLES = {"living", "bedroom", "kids", "study", "kitchen", "kitchen_living", "hall",
         "corridor", "bath", "wc", "bath_combined", "laundry", "storage", "wardrobe",
         "balcony", "other"}
FIXED_KINDS = {"riser_drain", "riser_water", "vent", "gas_inlet", "radiator", "panel", "column"}
POINT_KINDS = {"socket", "socket_power", "switch", "light_ceiling", "light_wall", "light_strip",
               "water_cold", "water_hot", "drain", "gas", "vent_out", "data", "tv",
               "ac_indoor", "ac_outdoor", "floor_heating_sensor", "thermostat"}
MATERIAL_KINDS = {"floor", "wall", "ceiling", "baseboard"}
BASES = {"measured", "document", "told", "assumed", "unknown"}


def _issue(level, code, obj, text):
    return {"level": level, "code": code, "id": obj, "text": text}


def _is_pt(value):
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(isinstance(v, (int, float)) for v in value))


def validate(model: dict, base: dict | None = None) -> list[dict]:
    """Проверяет модель. Если передана база, сверяет с ней неизменяемый слой."""
    out = []
    meta = model.get("meta", {})
    if meta.get("schema") != M.SCHEMA:
        out.append(_issue("error", "meta.schema", "meta", f"ожидается schema = {M.SCHEMA}"))
    if meta.get("units") != "mm":
        out.append(_issue("error", "meta.units", "meta", "единицы модели должны быть mm"))
    if not isinstance(meta.get("ceiling_height"), (int, float)):
        out.append(_issue("warning", "meta.ceiling_height", "meta", "не задана высота потолка"))

    seen = {}
    for section in ("walls", "openings", "rooms", "fixed", "items", "points", "materials"):
        for obj in model.get(section, []):
            oid = obj.get("id")
            if not oid:
                out.append(_issue("error", "id.missing", section, "объект без идентификатора"))
            elif oid in seen:
                out.append(_issue("error", "id.duplicate", oid,
                                  f"идентификатор повторяется в {seen[oid]} и {section}"))
            else:
                seen[oid] = section

    walls = {w.get("id"): w for w in model.get("walls", [])}
    rooms = {r.get("id"): r for r in model.get("rooms", [])}
    materials = {m.get("id"): m for m in model.get("materials", [])}
    items = {i.get("id"): i for i in model.get("items", [])}
    points = {p.get("id"): p for p in model.get("points", [])}

    if not walls:
        out.append(_issue("error", "walls.empty", "walls", "в модели нет стен"))
    if not rooms:
        out.append(_issue("error", "rooms.empty", "rooms", "в модели нет помещений"))

    for wid, w in walls.items():
        if not (_is_pt(w.get("a")) and _is_pt(w.get("b"))):
            out.append(_issue("error", "wall.ends", wid, "концы оси a и b должны быть точками [x, y]"))
            continue
        if M.wall_len(w) == 0:
            out.append(_issue("error", "wall.zero", wid, "стена нулевой длины"))
        if M.wall_axis(w) is None:
            out.append(_issue("warning", "wall.oblique", wid,
                              "косая стена: проверки и чертежи первой версии её не поддерживают"))
        if not isinstance(w.get("t"), (int, float)) or w.get("t", 0) <= 0:
            out.append(_issue("error", "wall.t", wid, "не задана толщина стены"))
        if w.get("layer") not in WALL_LAYERS:
            out.append(_issue("error", "wall.layer", wid, "layer должен быть bearing или partition"))
        if w.get("kind") not in WALL_KINDS:
            out.append(_issue("warning", "wall.kind", wid, "не задан kind: facade, interapartment или inner"))
        if w.get("status", "existing") not in STATUSES:
            out.append(_issue("error", "wall.status", wid, "недопустимый status"))
        if w.get("layer") == "bearing" and w.get("status") == "demolish":
            out.append(_issue("error", "wall.bearing_demolish", wid, "несущая стена помечена под снос"))
        if w.get("basis", "unknown") not in BASES:
            out.append(_issue("error", "wall.basis", wid, "недопустимое значение basis"))
        if w.get("basis", "unknown") in ("assumed", "unknown"):
            out.append(_issue("warning", "wall.unconfirmed", wid,
                              "несущесть и положение стены не подтверждены: перепланировку на неё опирать нельзя"))

    entrances = 0
    for o in model.get("openings", []):
        oid = o.get("id")
        wall = walls.get(o.get("wall"))
        if wall is None:
            out.append(_issue("error", "opening.wall", oid, "проём ссылается на несуществующую стену"))
            continue
        if o.get("type") not in OPENING_TYPES:
            out.append(_issue("error", "opening.type", oid, "type должен быть door, window или opening"))
        off, width = o.get("offset"), o.get("width")
        if not isinstance(off, (int, float)) or not isinstance(width, (int, float)) or width <= 0:
            out.append(_issue("error", "opening.size", oid, "не заданы offset и width"))
            continue
        if off < 0 or off + width > M.wall_len(wall) + 1:
            out.append(_issue("error", "opening.outside", oid, "проём выходит за пределы стены"))
        if o.get("status", "existing") != "demolish" and wall.get("status") == "demolish":
            out.append(_issue("error", "opening.in_demolished", oid, "проём стоит в стене под снос"))
        if o.get("type") == "door":
            if o.get("entrance"):
                entrances += 1
            target = o.get("opens_to")
            if target not in (None, "out") and target not in rooms:
                out.append(_issue("error", "door.opens_to", oid, "opens_to ссылается на несуществующее помещение"))
            if target is None:
                out.append(_issue("warning", "door.no_swing", oid, "не задано, куда открывается дверь"))
            if o.get("hinge") not in ("start", "end", None):
                out.append(_issue("error", "door.hinge", oid, "hinge должен быть start или end"))
        if o.get("status", "existing") == "new" and wall.get("layer") == "bearing":
            out.append(_issue("warning", "opening.new_in_bearing", oid,
                              "новый проём в несущей стене: нужен проект и согласование"))
    by_wall = {}
    for o in M.active(model.get("openings", [])):
        if isinstance(o.get("offset"), (int, float)) and isinstance(o.get("width"), (int, float)):
            by_wall.setdefault(o.get("wall"), []).append(o)
    for wid, group in by_wall.items():
        group.sort(key=lambda o: o["offset"])
        for first, second in zip(group, group[1:]):
            if first["offset"] + first["width"] > second["offset"]:
                out.append(_issue("error", "opening.overlap", second.get("id"),
                                  f"проём пересекается с {first.get('id')} в стене {wid}"))
    if entrances == 0:
        out.append(_issue("warning", "door.no_entrance", "openings", "не отмечена входная дверь (entrance: true)"))

    for rid, r in rooms.items():
        poly = r.get("polygon")
        if not (isinstance(poly, list) and len(poly) >= 3 and all(_is_pt(p) for p in poly)):
            out.append(_issue("error", "room.polygon", rid, "контур помещения должен содержать минимум три точки"))
            continue
        if r.get("role") not in ROLES:
            out.append(_issue("error", "room.role", rid, "неизвестная роль помещения"))
        area = M.room_area_m2(r)
        doc = r.get("doc_area_m2")
        if isinstance(doc, (int, float)) and doc > 0 and abs(area - doc) / doc > 0.05:
            out.append(_issue("warning", "room.area_mismatch", rid,
                              f"площадь по контуру {area} м² расходится с документом {doc} м² больше чем на 5 %"))
        for key, mid in (r.get("finish") or {}).items():
            if mid is not None and mid not in materials:
                out.append(_issue("error", "room.finish", rid, f"отделка {key} ссылается на несуществующий материал {mid}"))

    for f in model.get("fixed", []):
        if f.get("kind") not in FIXED_KINDS:
            out.append(_issue("error", "fixed.kind", f.get("id"), "неизвестный вид неизменяемого объекта"))
        if not _is_pt(f.get("at")):
            out.append(_issue("error", "fixed.at", f.get("id"), "не задано положение at"))

    for iid, it in items.items():
        rect = it.get("rect")
        if not (isinstance(rect, list) and len(rect) == 4 and all(isinstance(v, (int, float)) for v in rect)
                and rect[2] > 0 and rect[3] > 0):
            out.append(_issue("error", "item.rect", iid, "rect должен быть [x, y, w, d] с положительными размерами"))
            continue
        if it.get("front", "S") not in M.SIDES:
            out.append(_issue("error", "item.front", iid, "front должен быть N, E, S или W"))
        if it.get("status", "existing") not in ITEM_STATUSES:
            out.append(_issue("error", "item.status", iid, "недопустимый status предмета"))
        room = rooms.get(it.get("room"))
        if room is None:
            out.append(_issue("error", "item.room", iid, "предмет ссылается на несуществующее помещение"))
        elif it.get("status") != "remove" and isinstance(room.get("polygon"), list) \
                and not M.rect_in_poly(rect, room["polygon"]):
            out.append(_issue("error", "item.outside", iid, "предмет выходит за контур своего помещения"))

    for pid, p in points.items():
        if p.get("kind") not in POINT_KINDS:
            out.append(_issue("error", "point.kind", pid, "неизвестный вид инженерной точки"))
        if not _is_pt(p.get("at")):
            out.append(_issue("error", "point.at", pid, "не задано положение at"))
        if p.get("room") not in rooms:
            out.append(_issue("error", "point.room", pid, "точка ссылается на несуществующее помещение"))
        if p.get("wall") is not None and p.get("wall") not in walls:
            out.append(_issue("error", "point.wall", pid, "точка ссылается на несуществующую стену"))
        if p.get("item") is not None and p.get("item") not in items:
            out.append(_issue("error", "point.item", pid, "точка ссылается на несуществующий предмет"))
        for target in p.get("controls", []) or []:
            if target not in points:
                out.append(_issue("error", "point.controls", pid, f"выключатель управляет несуществующей точкой {target}"))
        if not isinstance(p.get("z"), (int, float)):
            out.append(_issue("warning", "point.z", pid, "не задана высота точки"))

    for mid, m in materials.items():
        if m.get("kind") not in MATERIAL_KINDS:
            out.append(_issue("error", "material.kind", mid, "kind материала: floor, wall, ceiling или baseboard"))

    for key in model.get("waivers", {}):
        if ":" not in key:
            out.append(_issue("error", "waiver.key", key, "ключ отступления должен иметь вид <правило>:<объект>"))

    if base is not None:
        out += _against_base(model, base)
    return out


def _fixed_signature(model: dict) -> dict:
    sig = {}
    for w in model.get("walls", []):
        if w.get("layer") == "bearing":
            sig[w["id"]] = ("wall", tuple(w["a"]), tuple(w["b"]), w.get("t"))
    for o in model.get("openings", []):
        if o.get("type") == "window":
            sig[o["id"]] = ("window", o.get("wall"), o.get("offset"), o.get("width"))
    for f in model.get("fixed", []):
        if f.get("kind") in ("riser_drain", "riser_water", "vent", "gas_inlet", "column"):
            sig[f["id"]] = ("fixed", f.get("kind"), tuple(f.get("at", ())))
    return sig


def _against_base(model: dict, base: dict) -> list[dict]:
    """Несущее, окна, стояки и вентканалы варианта должны совпадать с базой."""
    out = []
    mine, theirs = _fixed_signature(model), _fixed_signature(base)
    for oid, sig in theirs.items():
        if oid not in mine:
            out.append(_issue("error", "base.removed", oid, "в варианте пропал неизменяемый объект базы"))
        elif mine[oid] != sig:
            out.append(_issue("error", "base.changed", oid, "в варианте изменён неизменяемый объект базы"))
    for oid in mine:
        if oid not in theirs:
            out.append(_issue("warning", "base.added", oid, "в варианте появился неизменяемый объект, которого нет в базе"))
    return out


def has_errors(issues) -> bool:
    return any(i["level"] == "error" for i in issues)
