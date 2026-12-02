"""Операции правки модели.

Модель меняется только через apply(): операция применяется к копии, копия
проходит проверку схемы, и только потом записывается. Каждая операция — словарь
{"op": "<имя>", ...}. Имена и параметры перечислены в OPS.
"""
from __future__ import annotations

import copy
import datetime
import json
from pathlib import Path

from . import model as M
from . import validate as V


class EditError(Exception):
    """Операцию нельзя применить; текст объясняет почему."""


def _need(model, obj_id, section=None):
    hit = M.index(model).get(obj_id)
    if hit is None:
        raise EditError(f"объект {obj_id} не найден")
    if section and hit[0] != section:
        raise EditError(f"{obj_id} — это не объект раздела {section}")
    return hit[1]


def _room_of_rect(model, rect):
    room = M.room_at(model, M.rect_center(rect))
    return room["id"] if room else None


# ---------- предметы ----------

def op_move(model, o):
    """Сдвинуть предмет: {"op":"move","id":"F1","dx":0,"dy":-600} или {"x":..,"y":..}."""
    it = _need(model, o["id"], "items")
    x, y, w, d = it["rect"]
    if "x" in o or "y" in o:
        x, y = o.get("x", x), o.get("y", y)
    else:
        x, y = x + o.get("dx", 0), y + o.get("dy", 0)
    it["rect"] = [x, y, w, d]
    room = _room_of_rect(model, it["rect"])
    if room:
        it["room"] = room
    return f"{it['id']} перемещён в [{x}, {y}]"


def op_move_to_wall(model, o):
    """Придвинуть предмет к стене: {"op":"move_to_wall","id":"F1","wall":"W3","gap":0,"along":500}.

    Предмет встаёт вплотную к внутренней грани стены со стороны своего помещения
    и разворачивается лицом от стены. along — отступ вдоль стены от её начала
    (ближнего к началу координат); без него положение вдоль стены сохраняется.
    """
    it = _need(model, o["id"], "items")
    wall = _need(model, o["wall"], "walls")
    axis = M.wall_axis(wall)
    if axis is None:
        raise EditError("придвинуть можно только к стене, параллельной осям")
    room = _need(model, o.get("room", it["room"]), "rooms")
    cx, cy = M.centroid(room["polygon"])
    gap = o.get("gap", 0)
    half = wall.get("t", 100) / 2
    x, y, w, d = it["rect"]
    old_front = it.get("front", "S")
    if axis == "h":
        wy = wall["a"][1]
        new_front = "S" if cy > wy else "N"
        if (old_front in ("W", "E")):
            w, d = d, w
        y = wy + half + gap if cy > wy else wy - half - gap - d
        if "along" in o:
            x = min(wall["a"][0], wall["b"][0]) + o["along"]
    else:
        wx = wall["a"][0]
        new_front = "E" if cx > wx else "W"
        if (old_front in ("N", "S")):
            w, d = d, w
        x = wx + half + gap if cx > wx else wx - half - gap - w
        if "along" in o:
            y = min(wall["a"][1], wall["b"][1]) + o["along"]
    it["rect"] = [int(round(x)), int(round(y)), w, d]
    it["front"] = new_front
    it["room"] = room["id"]
    return f"{it['id']} придвинут к стене {wall['id']}, лицом на {new_front}"


def op_rotate(model, o):
    """Развернуть предмет: {"op":"rotate","id":"F1","front":"E"}. Центр сохраняется."""
    it = _need(model, o["id"], "items")
    new = o["front"]
    if new not in M.SIDES:
        raise EditError("front должен быть N, E, S или W")
    old = it.get("front", "S")
    x, y, w, d = it["rect"]
    if (old in ("N", "S")) != (new in ("N", "S")):
        cx, cy = x + w / 2, y + d / 2
        w, d = d, w
        x, y = int(round(cx - w / 2)), int(round(cy - d / 2))
    it["rect"] = [x, y, w, d]
    it["front"] = new
    return f"{it['id']} развёрнут лицом на {new}"


def op_resize(model, o):
    """Изменить размер: {"op":"resize","id":"F1","width":1600,"depth":2000,"height":450}.

    width — вдоль лицевой стороны, depth — от неё вглубь. Левый верхний угол сохраняется.
    """
    it = _need(model, o["id"], "items")
    x, y, w, d = it["rect"]
    along_x = it.get("front", "S") in ("N", "S")
    width, depth = (w, d) if along_x else (d, w)
    width, depth = o.get("width", width), o.get("depth", depth)
    it["rect"] = [x, y, width, depth] if along_x else [x, y, depth, width]
    if "height" in o:
        z0 = (it.get("z") or [0, 0])[0]
        it["z"] = [z0, z0 + o["height"]]
    return f"{it['id']}: размер {width}×{depth}"


def op_add_item(model, o):
    """Добавить предмет: {"op":"add_item","item":{"kind":"bed","name":"Кровать","rect":[..],"front":"S"}}."""
    it = dict(o["item"])
    it.setdefault("id", M.next_id(model, "F"))
    if M.get(model, it["id"]) is not None:
        raise EditError(f"идентификатор {it['id']} уже занят")
    it.setdefault("status", "new")
    it.setdefault("front", "S")
    it.setdefault("z", [0, 800])
    if "room" not in it:
        room = _room_of_rect(model, it["rect"])
        if room is None:
            raise EditError("центр предмета не попадает ни в одно помещение")
        it["room"] = room
    model["items"].append(it)
    return f"добавлен {it['id']} ({it.get('name', it.get('kind'))})"


def op_remove_item(model, o):
    """Убрать предмет: {"op":"remove_item","id":"F1"}. Существующий помечается remove, новый удаляется."""
    it = _need(model, o["id"], "items")
    if it.get("keep"):
        raise EditError(f"{it['id']} отмечен как вещь хозяев (keep): сначала снимите отметку операцией set")
    if it.get("status", "existing") == "new":
        model["items"] = [i for i in model["items"] if i["id"] != it["id"]]
        for p in model.get("points", []):
            if p.get("item") == it["id"]:
                p["item"] = None
        return f"{it['id']} удалён"
    it["status"] = "remove"
    return f"{it['id']} помечен на вынос"


def op_replace(model, o):
    """Заменить предмет другим на том же месте: {"op":"replace","id":"F1","with":{"name":..,"width":..,"depth":..,"product":..}}."""
    it = _need(model, o["id"], "items")
    new = o["with"]
    for key in ("name", "kind", "product", "needs", "keep"):
        if key in new:
            it[key] = new[key]
    if "width" in new or "depth" in new or "height" in new:
        op_resize(model, {"id": it["id"], **{k: new[k] for k in ("width", "depth", "height") if k in new}})
    if it.get("status") == "existing":
        it["status"] = "new"
    return f"{it['id']} заменён: {it.get('name')}"


# ---------- стены и проёмы ----------

def op_add_wall(model, o):
    """Построить перегородку: {"op":"add_wall","wall":{"a":[..],"b":[..],"t":100,"material":"gypsum_block"}}."""
    w = dict(o["wall"])
    w.setdefault("id", M.next_id(model, "W"))
    if M.get(model, w["id"]) is not None:
        raise EditError(f"идентификатор {w['id']} уже занят")
    if w.get("layer", "partition") != "partition":
        raise EditError("построить можно только перегородку")
    w.update({"layer": "partition", "status": "new"})
    w.setdefault("kind", "inner")
    w.setdefault("t", 100)
    w.setdefault("basis", "assumed")
    model["walls"].append(w)
    return f"добавлена перегородка {w['id']}; контуры помещений обновите операцией set_room"


def op_remove_wall(model, o):
    """Снести перегородку: {"op":"remove_wall","id":"W7"}. Несущую снести нельзя."""
    w = _need(model, o["id"], "walls")
    if w.get("layer") == "bearing":
        raise EditError(f"{w['id']} — несущая стена, снос запрещён")
    if w.get("status") == "new":
        model["walls"] = [x for x in model["walls"] if x["id"] != w["id"]]
        model["openings"] = [x for x in model["openings"] if x.get("wall") != w["id"]]
        return f"новая перегородка {w['id']} удалена"
    w["status"] = "demolish"
    for op in model.get("openings", []):
        if op.get("wall") == w["id"]:
            op["status"] = "demolish"
    return f"{w['id']} помечена под снос вместе с проёмами; контуры помещений обновите операцией set_room"


def op_add_opening(model, o):
    """Добавить проём: {"op":"add_opening","opening":{"wall":"W5","type":"door","offset":300,"width":800,"hinge":"start","opens_to":"R2"}}."""
    op = dict(o["opening"])
    _need(model, op["wall"], "walls")
    op.setdefault("id", M.next_id(model, "N" if op.get("type") == "window" else "D"))
    if M.get(model, op["id"]) is not None:
        raise EditError(f"идентификатор {op['id']} уже занят")
    op.setdefault("status", "new")
    if op.get("type") == "window":
        op.setdefault("sill", 800)
        op.setdefault("head", 2200)
    else:
        op.setdefault("sill", 0)
        op.setdefault("head", 2100)
    model["openings"].append(op)
    return f"добавлен проём {op['id']} в стене {op['wall']}"


def op_move_opening(model, o):
    """Сдвинуть или изменить проём: {"op":"move_opening","id":"D3","offset":500,"width":900}."""
    op = _need(model, o["id"], "openings")
    if op.get("type") == "window":
        raise EditError("окна относятся к неизменяемому слою")
    for key in ("offset", "width", "hinge", "opens_to", "sill", "head"):
        if key in o:
            op[key] = o[key]
    return f"проём {op['id']} изменён"


def op_remove_opening(model, o):
    """Заложить проём: {"op":"remove_opening","id":"D3"}."""
    op = _need(model, o["id"], "openings")
    if op.get("type") == "window":
        raise EditError("окна относятся к неизменяемому слою")
    if op.get("entrance"):
        raise EditError("входную дверь убрать нельзя")
    if op.get("status") == "new":
        model["openings"] = [x for x in model["openings"] if x["id"] != op["id"]]
        return f"новый проём {op['id']} удалён"
    op["status"] = "demolish"
    return f"проём {op['id']} помечен на закладку"


# ---------- помещения, материалы, точки ----------

def op_set_room(model, o):
    """Создать или изменить помещение: {"op":"set_room","room":{"id":"R2","name":..,"role":..,"polygon":[..]}}."""
    data = dict(o["room"])
    rid = data.get("id")
    if rid and M.get(model, rid) is not None:
        room = _need(model, rid, "rooms")
        if "polygon" in data and data["polygon"] != room.get("polygon") and "doc_area_m2" not in data:
            room.pop("doc_area_m2", None)  # площадь по документу относилась к прежнему контуру
        room.update(data)
        return f"помещение {rid} изменено"
    data.setdefault("id", M.next_id(model, "R"))
    for key in ("name", "role", "polygon"):
        if key not in data:
            raise EditError(f"у нового помещения не задано поле {key}")
    model["rooms"].append(data)
    return f"добавлено помещение {data['id']}"


def op_remove_room(model, o):
    """Удалить помещение (после объединения): {"op":"remove_room","id":"R4","move_to":"R3"}."""
    room = _need(model, o["id"], "rooms")
    target = o.get("move_to")
    if target:
        _need(model, target, "rooms")
    for section in ("items", "points", "fixed"):
        for obj in model.get(section, []):
            if obj.get("room") == room["id"]:
                if not target:
                    raise EditError(f"в помещении остались объекты ({obj['id']}): укажите move_to")
                obj["room"] = target
    for op in model.get("openings", []):
        if op.get("opens_to") == room["id"]:
            op["opens_to"] = target
    model["rooms"] = [r for r in model["rooms"] if r["id"] != room["id"]]
    return f"помещение {room['id']} удалено"


def op_set_material(model, o):
    """Назначить отделку: {"op":"set_material","room":"R1","surface":"floor","material":"M2"}."""
    room = _need(model, o["room"], "rooms")
    if o["surface"] not in ("floor", "walls", "ceiling", "baseboard"):
        raise EditError("surface: floor, walls, ceiling или baseboard")
    if o.get("material") is not None:
        _need(model, o["material"], "materials")
    room.setdefault("finish", {})[o["surface"]] = o.get("material")
    return f"{room['id']}: {o['surface']} = {o.get('material')}"


def op_add_material(model, o):
    """Добавить материал в каталог проекта: {"op":"add_material","material":{"kind":"floor","code":"П2","name":..}}."""
    m = dict(o["material"])
    m.setdefault("id", M.next_id(model, "M"))
    if M.get(model, m["id"]) is not None:
        raise EditError(f"идентификатор {m['id']} уже занят")
    model["materials"].append(m)
    return f"добавлен материал {m['id']} ({m.get('name')})"


def op_add_point(model, o):
    """Добавить инженерную точку: {"op":"add_point","point":{"kind":"socket","at":[..],"z":300,"wall":"W3"}}."""
    p = dict(o["point"])
    p.setdefault("id", M.next_id(model, "E"))
    if M.get(model, p["id"]) is not None:
        raise EditError(f"идентификатор {p['id']} уже занят")
    p.setdefault("state", "new")
    if "room" not in p:
        room = M.room_at(model, p["at"])
        if room is None:
            raise EditError("точка не попадает ни в одно помещение: задайте room явно")
        p["room"] = room["id"]
    model["points"].append(p)
    return f"добавлена точка {p['id']} ({p.get('kind')})"


def op_move_point(model, o):
    """Изменить точку: {"op":"move_point","id":"E4","at":[..],"z":900}."""
    p = _need(model, o["id"], "points")
    for key in ("at", "z", "wall", "circuit", "controls", "count", "item", "note", "kind"):
        if key in o:
            p[key] = o[key]
    if "at" in o:
        room = M.room_at(model, p["at"])
        if room:
            p["room"] = room["id"]
    return f"точка {p['id']} изменена"


def op_remove_point(model, o):
    """Убрать точку: {"op":"remove_point","id":"E4"}."""
    p = _need(model, o["id"], "points")
    if p.get("state", "existing") == "new":
        model["points"] = [x for x in model["points"] if x["id"] != p["id"]]
        for other in model["points"]:
            if p["id"] in (other.get("controls") or []):
                other["controls"] = [c for c in other["controls"] if c != p["id"]]
        return f"точка {p['id']} удалена"
    p["state"] = "remove"
    return f"точка {p['id']} помечена на демонтаж"


# ---------- требования, решения, произвольные поля ----------

def op_set(model, o):
    """Изменить поля объекта или meta: {"op":"set","id":"F1","fields":{"keep":true}} или {"id":"meta",...}."""
    fields = o["fields"]
    if o["id"] == "meta":
        for key in ("schema", "units", "revision"):
            if key in fields:
                raise EditError(f"поле meta.{key} менять нельзя")
        target = model["meta"]
    else:
        target = _need(model, o["id"])
        if "id" in fields:
            raise EditError("идентификатор менять нельзя")
        if M.section_of(model, o["id"]) == "walls" and target.get("layer") == "bearing":
            if any(k in fields for k in ("a", "b", "t", "status", "layer")):
                raise EditError("геометрию и статус несущей стены менять нельзя")
    for key, value in fields.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            target[key].update(value)
        else:
            target[key] = value
    return f"{o['id']}: изменены поля {', '.join(fields)}"


def op_decide(model, o):
    """Записать решение пользователя: {"op":"decide","text":..,"quote":..,"refs":["REQ-01"]}."""
    n = len(model["decisions"]) + 1
    entry = {"id": f"DEC-{n:03d}", "date": datetime.date.today().isoformat(),
             "text": o["text"], "quote": o.get("quote", ""), "refs": o.get("refs", [])}
    model["decisions"].append(entry)
    return f"записано решение {entry['id']}"


def op_waive(model, o):
    """Принять отступление от правила: {"op":"waive","rule":"KIT-03","id":"F7","reason":"со слов пользователя"}."""
    if not o.get("reason"):
        raise EditError("у отступления должна быть причина со слов пользователя")
    model["waivers"][f"{o['rule']}:{o['id']}"] = o["reason"]
    return f"принято отступление {o['rule']} для {o['id']}"


def op_requirement(model, o):
    """Добавить или обновить требование: {"op":"requirement","req":{"id":"REQ-03","status":"met","met_by":..}}."""
    data = dict(o["req"])
    if "priority" in data and data["priority"] not in ("must", "want", "never"):
        raise EditError("priority требования: must, want или never")
    if "status" in data and data["status"] not in ("open", "met", "dropped"):
        raise EditError("status требования: open, met или dropped")
    for req in model["requirements"]:
        if req.get("id") == data.get("id"):
            req.update(data)
            return f"требование {req['id']} обновлено"
    if "id" not in data:
        data["id"] = f"REQ-{len(model['requirements']) + 1:02d}"
    data.setdefault("status", "open")
    model["requirements"].append(data)
    return f"добавлено требование {data['id']}"


OPS = {
    "move": op_move, "move_to_wall": op_move_to_wall, "rotate": op_rotate, "resize": op_resize,
    "add_item": op_add_item, "remove_item": op_remove_item, "replace": op_replace,
    "add_wall": op_add_wall, "remove_wall": op_remove_wall,
    "add_opening": op_add_opening, "move_opening": op_move_opening, "remove_opening": op_remove_opening,
    "set_room": op_set_room, "remove_room": op_remove_room,
    "set_material": op_set_material, "add_material": op_add_material,
    "add_point": op_add_point, "move_point": op_move_point, "remove_point": op_remove_point,
    "set": op_set, "decide": op_decide, "waive": op_waive, "requirement": op_requirement,
}


def apply(model: dict, ops: list[dict], base: dict | None = None) -> tuple[dict, list[str], list[dict]]:
    """Применяет операции к копии модели.

    Возвращает (новая модель, сообщения, проблемы схемы). Бросает EditError,
    если операция неприменима или результат содержит новые ошибки схемы.
    """
    before = {(i["code"], i["id"]) for i in V.validate(model, base) if i["level"] == "error"}
    new = copy.deepcopy(model)
    messages = []
    for o in ops:
        fn = OPS.get(o.get("op"))
        if fn is None:
            raise EditError(f"неизвестная операция {o.get('op')}; доступны: {', '.join(sorted(OPS))}")
        try:
            messages.append(fn(new, o))
        except KeyError as exc:
            raise EditError(f"операции {o.get('op')} не хватает параметра {exc}") from exc
    issues = V.validate(new, base)
    fresh = [i for i in issues if i["level"] == "error" and (i["code"], i["id"]) not in before]
    if fresh:
        text = "; ".join(f"{i['id']}: {i['text']}" for i in fresh)
        raise EditError(f"правка отклонена, она ломает модель: {text}")
    new["meta"]["revision"] = int(model["meta"].get("revision", 0)) + 1
    for art in new.get("artifacts", []):
        art["status"] = "stale"
    return new, messages, issues


def journal(path, model: dict, ops: list[dict], messages: list[str], note: str = "") -> None:
    """Дописывает строку в журнал правок рядом с моделью."""
    path = Path(path)
    entry = {"time": datetime.datetime.now().isoformat(timespec="seconds"),
             "model": model["meta"].get("variant", "as_is"),
             "revision": model["meta"].get("revision"), "ops": ops,
             "result": messages, "note": note}
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
