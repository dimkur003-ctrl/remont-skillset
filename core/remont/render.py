"""Пакет для рендера: всё, что нужно модели генерации изображений.

Для помещения и ракурса собирает папку с описанием сцены (prompt.md), камерой
(camera.json), перспективным каркасным видом с той же камеры (scene.svg),
списком товаров (products.md) и пояснением (README.md). Сам рендер не
запускается: внешних сервисов и ключей в этой версии нет.

Тексты и шаблоны фраз берутся из части пакета render.json. Если шаблона нет,
факт выводится в сыром виде «ключ: значения» — пакет остаётся полным.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from xml.sax.saxutils import escape

from . import references as refs
from . import model as M
from . import view3d as V3

FILES = ("prompt.md", "camera.json", "scene.svg", "products.md", "README.md")
WALL_LABELS = ("ahead", "ahead_right", "right", "behind_right", "behind",
               "behind_left", "left", "ahead_left")
NAME_KEYS = ("name", "title", "product", "model")
URL_KEYS = ("url", "link", "href")
SIZE_KEYS = ("size", "dims", "dimensions", "size_mm")
REF_KEYS = ("id", "sku", "ref", "code")
ITEM_KEYS = ("item", "item_id", "for", "object", "model_id")


# ---------- выбор вида и камера ----------

def room_views(model: dict, room: dict, pack) -> list:
    """Точки обзора помещения с подписями из пакета."""
    cfg = V3.config(pack)
    out = []
    for vp in V3.viewpoints(model, room, cfg):
        vp = dict(vp)
        vp["label"] = V3.viewpoint_label(vp, cfg)
        out.append(vp)
    return out


def pick_view(model: dict, room: dict, pack, spec=None) -> dict:
    """Точка обзора по параметру --from: ключ вида, число градусов или ничего.

    Без параметра берётся первый вид, место которого не занято мебелью.
    Число — азимут взгляда: 0 — к верху плана, по часовой стрелке; камера
    отходит от середины помещения назад до стены.
    """
    views = room_views(model, room, pack)
    if spec is None or str(spec).strip() == "":
        for vp in views:
            if not vp["blocked"]:
                return vp
        return views[0]
    text = str(spec).strip()
    for vp in views:
        if vp["key"].lower() == text.lower():
            return vp
    try:
        az = float(text.replace(",", ".")) % 360
    except ValueError:
        raise KeyError(text) from None
    cfg = V3.config(pack)
    inset = cfg["camera"].get("inset_mm", 300)
    poly = room["polygon"]
    spot = V3.free_spot(model, room)
    dx, dy = math.sin(math.radians(az)), -math.cos(math.radians(az))
    x, y = spot
    step = 100
    for _ in range(400):
        nx, ny = x - dx * step, y - dy * step
        probe = (nx - dx * inset, ny - dy * inset)
        if not M.point_in_poly(probe, poly) or V3._blocked(model, (nx, ny)):
            break
        x, y = nx, ny
    vp = {"key": V3.fmt_num(az, 1), "kind": "custom", "ref": V3.fmt_num(az, 1),
          "pos": [int(round(x)), int(round(y))], "az": round(az, 1), "blocked": False}
    vp["label"] = f"{vp['key']}°"
    return vp


def camera(model: dict, room: dict, vp: dict, pack) -> dict:
    """Камера в координатах модели: положение, цель, направление, углы обзора."""
    cfg = V3.config(pack)["camera"]
    eye = cfg.get("eye_height_mm", 1400)
    target_z = cfg.get("target_height_mm", eye)
    width, height = (cfg.get("image") or [1600, 1200])[:2]
    fov_h = float(cfg.get("fov_h_deg", 90))
    fov_v = math.degrees(2 * math.atan(math.tan(math.radians(fov_h) / 2) * height / width))
    x, y = vp["pos"]
    az = math.radians(vp["az"])
    dx, dy = math.sin(az), -math.cos(az)
    reach = max((p[0] - x) * dx + (p[1] - y) * dy for p in room["polygon"])
    reach = max(reach * 0.6, 1000)
    target = [x + dx * reach, y + dy * reach, target_z]
    vec = (target[0] - x, target[1] - y, target[2] - eye)
    length = math.sqrt(sum(v * v for v in vec))
    meta = model.get("meta", {})
    return {
        "schema": "remont-camera/0.1",
        "units": "mm",
        "axes": "x right, y down the plan, z up from the floor; azimuth 0 looks to the plan top (-y), clockwise",
        "room": room.get("id"), "view": vp["key"], "kind": vp["kind"],
        "position": [x, y, eye],
        "target": [round(v, 1) for v in target],
        "direction": [round(v / length, 5) for v in vec],
        "azimuth_deg": vp["az"],
        "pitch_deg": round(math.degrees(math.asin(vec[2] / length)), 2),
        "fov_h_deg": fov_h, "fov_v_deg": round(fov_v, 2),
        "image": {"width": int(width), "height": int(height)},
        "blocked": bool(vp.get("blocked")),
        "model": {"name": meta.get("name"), "variant": meta.get("variant"),
                  "revision": meta.get("revision"), "sha": M.sha(model)},
    }


class Projector:
    """Перспективная проекция точек модели на плоскость кадра."""

    def __init__(self, cam: dict, near: float = 60):
        self.eye = tuple(cam["position"])
        dx, dy, dz = cam["direction"]
        flat = math.hypot(dx, dy) or 1e-9
        self.f = (dx, dy, dz)
        self.r = (-dy / flat, dx / flat, 0.0)
        # вверх = right × forward в правой системе (x, высота, y); здесь записано в осях модели
        self.u = (-dz * dx / flat, -dz * dy / flat, flat)
        self.w, self.h = cam["image"]["width"], cam["image"]["height"]
        self.k = (self.w / 2) / math.tan(math.radians(cam["fov_h_deg"]) / 2)
        self.near = near

    def cam(self, p):
        x, y, z = p[0] - self.eye[0], p[1] - self.eye[1], p[2] - self.eye[2]
        return (x * self.r[0] + y * self.r[1] + z * self.r[2],
                x * self.u[0] + y * self.u[1] + z * self.u[2],
                x * self.f[0] + y * self.f[1] + z * self.f[2])

    def screen(self, q):
        return (self.w / 2 + q[0] / q[2] * self.k, self.h / 2 - q[1] / q[2] * self.k)

    def polygon(self, pts):
        """Многоугольник в кадре после отсечения по ближней плоскости; пустой, если не виден."""
        q = [self.cam(p) for p in pts]
        out = []
        for i, a in enumerate(q):
            b = q[(i + 1) % len(q)]
            ina, inb = a[2] > self.near, b[2] > self.near
            if ina:
                out.append(a)
            if ina != inb:
                t = (self.near - a[2]) / (b[2] - a[2])
                out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, self.near))
        return [self.screen(v) for v in out] if len(out) >= 3 else []

    def point(self, p):
        q = self.cam(p)
        return self.screen(q) if q[2] > self.near else None


# ---------- факты о сцене ----------

def _wall_label(n, look, right) -> str:
    """Где стена относительно взгляда: впереди, слева, справа, за камерой и их сочетания."""
    ahead = -(n[0] * look[0] + n[1] * look[1])
    side = -(n[0] * right[0] + n[1] * right[1])
    angle = math.degrees(math.atan2(side, ahead))
    return WALL_LABELS[int(((angle + 22.5) % 360) // 45) % len(WALL_LABELS)]


def _room_boxes(model, room, pack):
    """Коробки предметов и неизменяемых объектов помещения: (вид, объект, [x0,y0,z0,x1,y1,z1])."""
    cfg = V3.config(pack)
    out = []
    for item in M.items_in(model, room.get("id")):
        if not V3._valid_item(item):
            continue
        x, y, w, d = item["rect"]
        z = item.get("z") or [0, 800]
        out.append(("item", item, [x, y, z[0], x + w, y + d, z[1]]))
    for obj in model.get("fixed", []):
        at = obj.get("at")
        if obj.get("room") != room.get("id") or not (isinstance(at, (list, tuple)) and len(at) == 2):
            continue
        out.append(("fixed", obj, V3._fixed_box(model, obj, cfg)))
    return out


def _placement(box, cam, room, edges, look, right):
    """Положение коробки в кадре и стены, к которым она примыкает."""
    x0, y0, _, x1, y1, _ = box
    ex, ey = cam["position"][0], cam["position"][1]
    half = math.radians(cam["fov_h_deg"]) / 2
    pts = [((x0 + x1) / 2, (y0 + y1) / 2), (x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    seen = []
    for px, py in pts:
        fwd = (px - ex) * look[0] + (py - ey) * look[1]
        lat = (px - ex) * right[0] + (py - ey) * right[1]
        if fwd > 0 and abs(math.atan2(lat, fwd)) <= half:
            seen.append((fwd, lat))
    pos = None
    if seen:
        fwd = sum(s[0] for s in seen) / len(seen)
        lat = sum(s[1] for s in seen) / len(seen)
        angle = math.atan2(lat, fwd)
        horiz = "left" if angle < -half / 3 else ("right" if angle > half / 3 else "center")
        reach = max((p[0] - ex) * look[0] + (p[1] - ey) * look[1] for p in room["polygon"]) or 1
        share = fwd / reach
        pos = {"h": horiz, "depth": "near" if share < 0.34 else ("mid" if share < 0.67 else "far")}
    walls = []
    for edge in edges:
        (ax, ay), (bx, by) = edge["a"], edge["b"]
        if ax == bx:
            near = min(abs(x0 - ax), abs(x1 - ax)) <= 60
            overlap = min(y1, max(ay, by)) - max(y0, min(ay, by)) > 0
        elif ay == by:
            near = min(abs(y0 - ay), abs(y1 - ay)) <= 60
            overlap = min(x1, max(ax, bx)) - max(x0, min(ax, bx)) > 0
        else:
            continue
        if near and overlap and edge["label"] not in walls:
            walls.append(edge["label"])
    return pos, walls


def _flatten(value) -> list:
    if value is None or value == "" or value == [] or value == {}:
        return []
    if isinstance(value, dict):
        out = []
        for key, inner in value.items():
            for text in _flatten(inner):
                out.append(f"{key}: {text}")
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for inner in value:
            out += _flatten(inner)
        return out
    return [str(value)]


def brief_style(project, model: dict, room: dict, keys) -> list:
    """Требования к стилю из brief.json и требования модели, относящиеся к помещению."""
    keys = {str(k).lower() for k in keys}
    out = []

    def requirement(req):
        if not isinstance(req, dict) or req.get("status") == "dropped":
            return
        text = req.get("text") or req.get("need") or req.get("said") or req.get("quote")
        if not text:
            return
        topic = {str(req.get(k, "")).lower() for k in ("topic", "category", "tag", "group", "about")}
        tags = {str(t).lower() for t in req.get("tags", []) if isinstance(t, str)} if isinstance(req.get("tags"), list) else set()
        rooms = req.get("rooms") if isinstance(req.get("rooms"), list) else [req.get("room")]
        if (topic | tags) & keys or room.get("id") in rooms:
            line = str(text)
            if req.get("id"):
                line = f"{req['id']}: {line}"
            out.append(line)

    def walk(node, depth=0):
        if depth > 6:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                if str(key).lower() in keys:
                    if isinstance(value, dict) and ("answer" in value or "quote" in value):
                        # запись ответа брифа: берём ответ, а если его нет — слова человека
                        if value.get("status") != "open":
                            out.extend(_flatten(value.get("answer")) or _flatten(value.get("quote")))
                    else:
                        out.extend(_flatten(value))
                elif str(key).lower() == "requirements" and isinstance(value, list):
                    for req in value:
                        requirement(req)
                else:
                    walk(value, depth + 1)
        elif isinstance(node, list):
            for value in node:
                walk(value, depth + 1)

    path = Path(project) / "brief.json" if project else None
    if path and path.exists():
        try:
            walk(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, OSError):
            pass
    for req in model.get("requirements", []):
        requirement(req)
    unique = []
    for line in out:
        if line not in unique:
            unique.append(line)
    return unique[:20]


def _first(data: dict, keys):
    for key in keys:
        if data.get(key) not in (None, "", [], {}):
            return data[key]
    return None


def _size_text(value, unit=None) -> str:
    """Размеры товара текстом; числа в миллиметрах переводятся в единицы показа."""
    if value is None:
        return ""
    if isinstance(value, dict):
        ordered = [value[k] for k in ("w", "d", "h") if value.get(k) is not None]
        if ordered and len(ordered) == len([v for v in value.values() if v is not None]):
            value = ordered
        else:
            return ", ".join(f"{k} {v}" for k, v in value.items() if v is not None)
    if isinstance(value, (list, tuple)):
        if unit and value and all(isinstance(v, (int, float)) for v in value):
            return " × ".join(V3.fmt_len(v, unit) for v in value) + f" {unit['label']}"
        return " × ".join(str(v) for v in value)
    return str(value)


def _estimate_choice(entry: dict):
    """Выбранный товар строки сметы или None, если по строке ещё ничего не выбрано.

    Строка сметы: {"id", "title", "rule": {"refs": [...]}, "candidates": [...],
    "chosen": номер кандидата с единицы, "url", "store", "dims"}.
    """
    if "candidates" not in entry and "chosen" not in entry:
        return entry
    cands = entry.get("candidates") or []
    chosen = entry.get("chosen")
    cand = cands[chosen - 1] if isinstance(chosen, int) and 1 <= chosen <= len(cands) else None
    if cand is None and entry.get("price") is None and not entry.get("url"):
        return None
    cand = cand or {}
    return {"name": cand.get("title") or cand.get("name") or entry.get("title"),
            "url": entry.get("url") or cand.get("url"), "store": entry.get("store") or cand.get("store"),
            "size": cand.get("dims") or entry.get("dims"), "sku": cand.get("sku")}


def _estimate_entries(project) -> list:
    path = Path(project) / "estimate.json" if project else None
    if not (path and path.exists()):
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return []
    found = []

    def walk(node, depth=0):
        if depth > 8:
            return
        if isinstance(node, dict):
            if any(k in node for k in NAME_KEYS) and (any(k in node for k in REF_KEYS + ITEM_KEYS + URL_KEYS)
                                                      or isinstance(node.get("items"), list)):
                found.append(node)
            for key, value in node.items():
                if key != "candidates":  # кандидаты читаются только через выбор своей строки
                    walk(value, depth + 1)
        elif isinstance(node, list):
            for value in node:
                walk(value, depth + 1)

    walk(data)
    return found


def product_rows(model: dict, project, room: dict) -> list:
    """Предметы помещения с товарами из items[].product и estimate.json."""
    entries = _estimate_entries(project)
    rows = []
    for item in M.items_in(model, room.get("id")):
        product = item.get("product")
        hit = None
        if isinstance(product, dict):
            hit = dict(product)
            ref = _first(product, REF_KEYS)
        else:
            ref = product if isinstance(product, str) and product.strip() else None
        matched = False
        for entry in entries:
            linked = entry.get("items") if isinstance(entry.get("items"), list) else []
            refs = (entry.get("rule") or {}).get("refs") if isinstance(entry.get("rule"), dict) else None
            same_item = (_first(entry, ITEM_KEYS) == item.get("id") or item.get("id") in linked
                         or (isinstance(refs, list) and item.get("id") in refs))
            same_ref = ref is not None and _first(entry, REF_KEYS) == ref
            if same_item or same_ref:
                matched = True
                choice = _estimate_choice(entry)
                if choice is not None:
                    hit = {**choice, **(hit or {})}
                break
        if hit is None and ref is not None and not matched:
            hit = {"name": ref}
        info = None
        if hit:
            name = _first(hit, NAME_KEYS)
            if isinstance(name, dict):
                name = _first(name, NAME_KEYS)
            info = {"name": str(name) if name else str(ref or ""), "url": _first(hit, URL_KEYS),
                    "size": _first(hit, SIZE_KEYS), "store": _first(hit, ("store", "shop", "vendor"))}
        rows.append({"item": item, "product": info})
    return rows


def scene_facts(model: dict, room: dict, cam: dict, pack, project=None) -> dict:
    """Факты о сцене без привязки к языку: помещение, стены, предметы, отделка, стиль."""
    cfg = V3.config(pack)
    az = math.radians(cam["azimuth_deg"])
    look = (math.sin(az), -math.cos(az))
    right = (-look[1], look[0])
    poly = room["polygon"]
    bx, by, bw, bd = M.bbox(poly)
    edges = V3.room_edges_info(model, room)
    walls = []
    for edge in edges:
        edge["label"] = _wall_label(edge["n"], look, right)
        n = edge["n"]
        wall_right = (n[1], -n[0])  # правая рука, если стоять в помещении лицом к стене
        a_is_left = (edge["a"][0] * wall_right[0] + edge["a"][1] * wall_right[1]
                     <= edge["b"][0] * wall_right[0] + edge["b"][1] * wall_right[1])
        ops = []
        for op in edge["openings"]:
            off = op["from"] if a_is_left else edge["len"] - op["to"]
            head = op["head"] if op["head"] is not None else (room.get("height") or model["meta"].get("ceiling_height", 2700))
            ops.append({"id": op["id"], "type": op["type"], "w": op["to"] - op["from"],
                        "sill": op["sill"], "head": head, "off": off})
        ops.sort(key=lambda o: o["off"])
        walls.append({"label": edge["label"], "len": edge["len"], "openings": ops})
    walls.sort(key=lambda w: WALL_LABELS.index(w["label"]))

    products = {row["item"].get("id"): row["product"] for row in product_rows(model, project, room)}
    items, fixed = [], []
    for kind, obj, box in _room_boxes(model, room, pack):
        pos, at_walls = _placement(box, cam, room, edges, look, right)
        ex, ey = cam["position"][0], cam["position"][1]
        dist = math.hypot((box[0] + box[3]) / 2 - ex, (box[1] + box[4]) / 2 - ey)
        if kind == "item":
            product = products.get(obj.get("id"))
            items.append({"id": obj.get("id"), "name": obj.get("name") or "", "kind": obj.get("kind", "other"),
                          "w": M.item_width(obj), "d": M.item_depth(obj), "h": box[5] - box[2], "z0": box[2],
                          "pos": pos, "walls": at_walls, "dist": dist, "box": box,
                          "product": product["name"] if product else None})
        else:
            fixed.append({"id": obj.get("id"), "kind": obj.get("kind", ""), "pos": pos, "walls": at_walls,
                          "dist": dist, "box": box})
    items.sort(key=lambda i: (i["pos"] is None, i["dist"]))
    fixed.sort(key=lambda i: (i["pos"] is None, i["dist"]))

    materials = {}
    for surface in ("floor", "walls", "ceiling"):
        materials[surface] = M.get(model, (room.get("finish") or {}).get(surface) or "")
    meta = model.get("meta", {})
    return {
        "room": {"id": room.get("id"), "name": room.get("name") or "", "role": room.get("role", "other"),
                 "w": bw, "d": bd, "h": room.get("height") or meta.get("ceiling_height", 2700),
                 "area_mm2": M.poly_area(poly)},
        "camera": cam, "walls": walls, "items": items, "fixed": fixed, "materials": materials,
        "style": brief_style(project, model, room, cfg.get("brief_style_keys", [])),
        "revision": meta.get("revision"), "sha": M.sha(model),
    }


# ---------- prompt.md ----------

def _say(lang: dict, path: str, **values) -> str:
    """Фраза по шаблону пакета; без шаблона — сырой факт «ключ: значения»."""
    node = lang
    for key in path.split("."):
        node = node.get(key) if isinstance(node, dict) else None
    if isinstance(node, str):
        return V3.fill(node, **values)
    raw = ", ".join(f"{k}={v}" for k, v in values.items() if v not in ("", None))
    return f"{path}: {raw}" if raw else path


def _prompt_block(facts: dict, lang: dict, pack) -> list:
    unit = V3.unit_info(pack)
    area = V3.area_info(pack)
    decimal = lang.get("decimal", unit["decimal"])
    units = lang.get("units", {})
    unit_label = units.get(unit["code"], unit["label"])
    area_label = units.get(area["code"], area["label"])

    def ln(mm):
        return V3.fmt_len(mm, unit, decimal)

    def kind_name(group, key):
        return lang.get(group, {}).get(key) or pack.term("items" if group == "kinds" else group, key)

    def label(name, kind):
        """Название с видом; без повтора, когда они совпадают («Диван», а не «Диван (Диван)»)."""
        name, kind = str(name or "").strip(), str(kind or "").strip()
        if not name or name.lower() == kind.lower():
            return kind or name
        if not kind:
            return name
        return _say(lang, "name_kind", name=name, kind=kind)

    room, cam = facts["room"], facts["camera"]
    role = label(room["name"], kind_name("roles", room["role"]))
    lines = [f"### {_say(lang, 'title', role=role, room_id=room['id'])}", "",
             _say(lang, "intro"), "",
             _say(lang, "room", role=role, w=ln(room["w"]), d=ln(room["d"]), h=ln(room["h"]),
                  unit=unit_label, area=V3.fmt_num(room["area_mm2"] / area["factor"], 1, decimal),
                  area_unit=area_label),
             _say(lang, "camera", where=_say(lang, f"where.{cam['kind']}", id=cam["view"]),
                  eye=ln(cam["position"][2]), unit=unit_label, fov=V3.fmt_num(cam["fov_h_deg"], 0, decimal)),
             "", f"**{_say(lang, 'walls_title')}**", ""]
    for wall in facts["walls"]:
        name = _say(lang, f"wall_names.{wall['label']}")
        if wall["openings"]:
            parts = [_say(lang, f"opening.{op['type']}", id=op["id"], w=ln(op["w"]), sill=ln(op["sill"]),
                          head=ln(op["head"]), off=ln(op["off"]), unit=unit_label) for op in wall["openings"]]
            lines.append("- " + _say(lang, "wall_open", wall=name, len=ln(wall["len"]), unit=unit_label,
                                     openings="; ".join(parts)))
        else:
            lines.append("- " + _say(lang, "wall_blank", wall=name, len=ln(wall["len"]), unit=unit_label))

    def where(entry):
        if entry["pos"] is None:
            pos = _say(lang, "pos.out")
        else:
            pos = _say(lang, "pos.join", h=_say(lang, f"pos.{entry['pos']['h']}"),
                       depth=_say(lang, f"pos.{entry['pos']['depth']}"))
        wall = ""
        if entry["walls"]:
            wall = _say(lang, "at_wall", walls=", ".join(_say(lang, f"wall_refs.{w}") for w in entry["walls"]))
        return pos, wall

    lines += ["", f"**{_say(lang, 'items_title')}**", ""]
    if not facts["items"]:
        lines.append(_say(lang, "items_none"))
    for item in facts["items"]:
        pos, wall = where(item)
        raised = _say(lang, "item_raised", z0=ln(item["z0"]), unit=unit_label) if item["z0"] > 0 else ""
        text = _say(lang, "item", id=item["id"], label=label(item["name"], kind_name("kinds", item["kind"])),
                    w=ln(item["w"]), d=ln(item["d"]), h=ln(item["h"]), unit=unit_label,
                    raised=raised, pos=pos, wall=wall)
        if item["product"]:
            text += _say(lang, "item_product", product=item["product"])
        lines.append("- " + text)
    if facts["fixed"]:
        lines += ["", f"**{_say(lang, 'fixed_title')}**", ""]
        for obj in facts["fixed"]:
            pos, wall = where(obj)
            name = lang.get("fixed", {}).get(obj["kind"]) or pack.term("fixed", obj["kind"])
            lines.append("- " + _say(lang, "fixed_item", id=obj["id"], kind=name, pos=pos, wall=wall))

    lines += ["", f"**{_say(lang, 'materials_title')}**", ""]
    for surface in ("floor", "walls", "ceiling"):
        material = facts["materials"].get(surface)
        if material:
            name = str(material.get("name", material.get("id", "")))
            tile = material.get("tile")
            if isinstance(tile, dict) and tile.get("w") and tile.get("h"):
                name_tail = _say(lang, "tile", w=tile["w"], h=tile["h"])
            else:
                name_tail = ""
            lines.append("- " + _say(lang, surface, name=name) + name_tail)
        else:
            lines.append("- " + _say(lang, surface, name=_say(lang, "material_none")))

    lines += ["", f"**{_say(lang, 'style_title')}**", ""]
    if facts["style"]:
        lines += [f"- {text}" for text in facts["style"]]
    else:
        lines.append(_say(lang, "style_none"))

    lines += ["", f"**{_say(lang, 'rules_title')}**", ""]
    rules = lang.get("rules")
    if isinstance(rules, list) and rules:
        lines += [f"{n}. {text}" for n, text in enumerate(rules, 1)]
    else:
        lines.append(_say(lang, "rules"))
    lines += ["", _say(lang, "source", revision=facts["revision"], sha=facts["sha"])]
    return lines


def prompt_md(facts: dict, pack) -> str:
    """Описание сцены на всех языках, которые даёт пакет."""
    cfg = V3.config(pack)
    prompt = cfg.get("prompt", {}) if isinstance(cfg.get("prompt"), dict) else {}
    order = [code for code in prompt.get("order", []) if isinstance(prompt.get(code), dict)]
    order = order or [code for code, value in prompt.items() if isinstance(value, dict)]
    texts = cfg.get("texts", {})
    out = ["# prompt", ""]
    if texts.get("prompt_note"):
        out += [f"> {texts['prompt_note']}", ""]
    if not order:
        out += _prompt_block(facts, {}, pack)
    for code in order:
        lang = prompt[code]
        out += [f"## {lang.get('lang_title', code)}", ""]
        out += _prompt_block(facts, lang, pack)
        out.append("")
    return "\n".join(out).rstrip() + "\n"


# ---------- scene.svg ----------

FACES = (  # (индексы вершин, нормаль наружу) для коробки [x0,y0,z0,x1,y1,z1]
    ((4, 5, 6, 7), (0, 0, 1)), ((0, 1, 2, 3), (0, 0, -1)),
    ((0, 1, 5, 4), (0, -1, 0)), ((3, 2, 6, 7), (0, 1, 0)),
    ((0, 3, 7, 4), (-1, 0, 0)), ((1, 2, 6, 5), (1, 0, 0)),
)


def _corners(box):
    x0, y0, z0, x1, y1, z1 = box
    return [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
            (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]


def _behind(a, b, eye):
    """True — коробку a рисуем раньше b; False — позже; None — порядок не важен."""
    for axis in (0, 1, 2):
        a0, a1, b0, b1, e = a[axis], a[axis + 3], b[axis], b[axis + 3], eye[axis]
        if a1 <= b0:
            if e >= b0:
                return True
            if e <= a1:
                return False
        elif b1 <= a0:
            if e >= a0:
                return False
            if e <= b1:
                return True
    return None


def _paint_order(boxes, eye):
    """Порядок рисования коробок от дальних к ближним."""
    left = list(boxes)
    out = []

    def far(entry):
        box = entry[2]
        return sum(((box[i] + box[i + 3]) / 2 - eye[i]) ** 2 for i in range(3))

    while left:
        free = [a for a in left if not any(b is not a and _behind(b[2], a[2], eye) is True for b in left)]
        pick = max(free or left, key=far)
        out.append(pick)
        left.remove(pick)
    return out


def _tint(color, share=0.72):
    r, g, b = V3.rgb(color)
    return "#" + "".join(f"{int(round((c + (1 - c) * share) * 255)):02x}" for c in (r, g, b))


def _clip_frame(poly, w, h):
    """Часть многоугольника внутри кадра (отсечение по четырём сторонам)."""
    for axis, limit, keep_less in ((0, 0, False), (0, w, True), (1, 0, False), (1, h, True)):
        out = []
        for i, a in enumerate(poly):
            b = poly[(i + 1) % len(poly)]
            ina = a[axis] <= limit if keep_less else a[axis] >= limit
            inb = b[axis] <= limit if keep_less else b[axis] >= limit
            if ina:
                out.append(a)
            if ina != inb:
                t = (limit - a[axis]) / (b[axis] - a[axis])
                out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
        poly = out
        if len(poly) < 3:
            return []
    return poly


def _area_centroid(poly):
    """Площадь и центр тяжести многоугольника на экране."""
    area = cx = cy = 0.0
    for i, a in enumerate(poly):
        b = poly[(i + 1) % len(poly)]
        cross = a[0] * b[1] - b[0] * a[1]
        area += cross
        cx += (a[0] + b[0]) * cross
        cy += (a[1] + b[1]) * cross
    if abs(area) < 1e-6:
        return 0.0, None
    return abs(area) / 2, (cx / (3 * area), cy / (3 * area))


def _label(spot, text, size) -> str:
    return (f'<text x="{spot[0]:.1f}" y="{spot[1]:.1f}" font-size="{size}" font-weight="bold" '
            f'text-anchor="middle" dominant-baseline="middle" fill="#111111" stroke="#ffffff" '
            f'stroke-width="5" paint-order="stroke">{escape(text)}</text>')


def _path(points) -> str:
    return " ".join(f"{x:.1f},{y:.1f}" for x, y in points)


def scene_svg(model: dict, room: dict, cam: dict, pack) -> str:
    """Перспективный каркасный вид помещения с камеры: стены, проёмы, коробки предметов."""
    cfg = V3.config(pack)
    colors = cfg["colors"]
    proj = Projector(cam)
    eye = proj.eye
    w, h = proj.w, proj.h
    meta = model.get("meta", {})
    height = room.get("height") or meta.get("ceiling_height", 2700)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
           f'font-family="sans-serif" stroke-linejoin="round" stroke-linecap="round">',
           f"<title>{escape(str(room.get('name') or room.get('id')))} — {escape(str(cam['view']))}</title>",
           f"<desc>room {escape(str(room.get('id')))}, view {escape(str(cam['view']))}, "
           f"model revision {meta.get('revision')} ({M.sha(model)}), units mm</desc>",
           f'<rect width="{w}" height="{h}" fill="#ffffff"/>']

    floor = proj.polygon([(p[0], p[1], 0) for p in room["polygon"]])
    if floor:
        out.append(f'<polygon points="{_path(floor)}" fill="{_tint(colors.get("floor_default"), 0.55)}" '
                   f'stroke="#222222" stroke-width="2"/>')

    edges = V3.room_edges_info(model, room)

    def depth(edge):
        mx, my = (edge["a"][0] + edge["b"][0]) / 2, (edge["a"][1] + edge["b"][1]) / 2
        return (mx - eye[0]) ** 2 + (my - eye[1]) ** 2

    labels = []
    for edge in sorted(edges, key=depth, reverse=True):
        (ax, ay), (bx, by) = edge["a"], edge["b"]
        if (eye[0] - ax) * edge["n"][0] + (eye[1] - ay) * edge["n"][1] <= 0:
            continue  # внутренняя грань отвёрнута от камеры
        quad = proj.polygon([(ax, ay, 0), (bx, by, 0), (bx, by, height), (ax, ay, height)])
        if quad:
            out.append(f'<polygon points="{_path(quad)}" fill="#fbfbfa" stroke="#222222" stroke-width="2"/>')
        ux, uy = (bx - ax) / edge["len"], (by - ay) / edge["len"]
        for op in edge["openings"]:
            head = op["head"] if op["head"] is not None else height
            p0 = (ax + ux * op["from"], ay + uy * op["from"])
            p1 = (ax + ux * op["to"], ay + uy * op["to"])
            rect = [(p0[0], p0[1], op["sill"]), (p1[0], p1[1], op["sill"]),
                    (p1[0], p1[1], head), (p0[0], p0[1], head)]
            shape = proj.polygon(rect)
            if not shape:
                continue
            window = op["type"] == "window"
            fill = _tint(colors.get("walls", {}).get("glass", "#7fc4e8"), 0.55) if window else "#e9e2d6"
            out.append(f'<polygon points="{_path(shape)}" fill="{fill}" stroke="#222222" stroke-width="2.5"/>')
            mid_z = (op["sill"] + head) / 2
            mid = ((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)
            if window:
                for seg in ([(mid[0], mid[1], op["sill"]), (mid[0], mid[1], head)],
                            [(p0[0], p0[1], mid_z), (p1[0], p1[1], mid_z)]):
                    a, b = proj.point(seg[0]), proj.point(seg[1])
                    if a and b:
                        out.append(f'<line x1="{a[0]:.1f}" y1="{a[1]:.1f}" x2="{b[0]:.1f}" y2="{b[1]:.1f}" '
                                   f'stroke="#222222" stroke-width="1.5"/>')
            spot = proj.point((mid[0], mid[1], mid_z))
            if spot:
                labels.append((spot, str(op["id"]), 20))

    first_box = len(out)  # подписи проёмов встают перед коробками: предметы их закрывают
    boxes = _room_boxes(model, room, pack)
    for kind, obj, box in _paint_order(boxes, eye):
        pts = _corners(box)
        if kind == "item":
            base = colors.get("items", {}).get(obj.get("kind"), colors.get("items", {}).get("default", "#a9adb3"))
        else:
            base = colors.get("fixed", {}).get(obj.get("kind"), colors.get("fixed", {}).get("default", "#7d848c"))
        fill = _tint(base)
        group = [f'<g id="{escape(str(obj.get("id")))}">']
        best_area, best_spot = 0.0, None
        for idx, normal in FACES:
            face = [pts[i] for i in idx]
            cx = sum(p[0] for p in face) / 4
            cy = sum(p[1] for p in face) / 4
            cz = sum(p[2] for p in face) / 4
            if (eye[0] - cx) * normal[0] + (eye[1] - cy) * normal[1] + (eye[2] - cz) * normal[2] <= 0:
                continue
            shape = proj.polygon(face)
            if shape:
                group.append(f'<polygon points="{_path(shape)}" fill="{fill}" stroke="#111111" stroke-width="2.5"/>')
                area, spot = _area_centroid(_clip_frame(shape, w, h))
                if spot and area > best_area:
                    best_area, best_spot = area, spot
        # Подпись стоит на самой крупной видимой грани и рисуется вместе с коробкой:
        # более близкий предмет закроет её так же, как саму коробку.
        if best_spot and best_area > 900:
            group.append(_label(best_spot, str(obj.get("id")), 24 if kind == "item" else 16))
        group.append("</g>")
        if len(group) > 2:
            out += group

    for (x, y), text, size in labels:
        if 0 <= x <= w and 0 <= y <= h:
            out.insert(first_box, _label((x, y), text, size))
    out.append("</svg>")
    return "\n".join(out) + "\n"


# ---------- products.md и README.md ----------

def products_md(model: dict, project, room: dict, pack) -> str:
    cfg = V3.config(pack)
    texts = cfg.get("texts", {})
    unit = V3.unit_info(pack, cfg)
    rows = product_rows(model, project, room)
    name = room.get("name") or room.get("id")
    lines = [f"# {V3.fill(texts.get('products_title', '{room}'), room=name, room_id=room.get('id'))}", ""]
    chosen = [r for r in rows if r["product"]]
    lines += [texts.get("products_intro" if chosen else "products_none", ""), ""]
    head = texts.get("products_head")
    if not (isinstance(head, list) and len(head) == 6):
        head = ["id", "name", "size", "product", "product size", "link"]
    lines.append("| " + " | ".join(str(h) for h in head) + " |")
    lines.append("|" + "---|" * 6)
    for row in rows:
        item, product = row["item"], row["product"]
        z = item.get("z") or [0, 0]
        size = (f"{V3.fmt_len(M.item_width(item), unit)} × {V3.fmt_len(M.item_depth(item), unit)} × "
                f"{V3.fmt_len(z[1] - z[0], unit)} {unit['label']}")
        cells = [str(item.get("id")), str(item.get("name") or pack.term("items", item.get("kind", "other"))), size]
        if product:
            store = f" ({product['store']})" if product.get("store") else ""
            cells += [product["name"] + store, _size_text(product.get("size"), unit), product.get("url") or ""]
        else:
            cells += [texts.get("products_no_product", "—"), "", ""]
        lines.append("| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in cells) + " |")
    return "\n".join(lines).rstrip() + "\n"


def readme_md(model: dict, room: dict, cam: dict, pack, view_label: str) -> str:
    cfg = V3.config(pack)
    texts = cfg.get("texts", {})
    meta = model.get("meta", {})
    values = {"room": room.get("name") or room.get("id"), "room_id": room.get("id"),
              "view": view_label, "revision": meta.get("revision"), "sha": M.sha(model),
              "disclaimer": texts.get("disclaimer") or pack.part("manifest").get("disclaimer", "")}
    lines = [f"# {V3.fill(texts.get('readme_title', '{room} — {view}'), **values)}", ""]
    body = texts.get("readme")
    if isinstance(body, list) and body:
        lines += [V3.fill(line, **values) for line in body]
    else:
        lines += [", ".join(FILES), "", values["disclaimer"], "",
                  f"revision {values['revision']} ({values['sha']}), {values['room_id']}, {view_label}"]
    return "\n".join(lines).rstrip() + "\n"


# ---------- сборка ----------

def next_dir(project, room_id: str) -> Path:
    """Следующая свободная папка out/render/<помещение>-<n>."""
    base = Path(project) / "out" / "render"
    n = 1
    while (base / f"{room_id}-{n}").exists():
        n += 1
    return base / f"{room_id}-{n}"


def existing(project, model: dict) -> list:
    """Уже собранные пакеты и их свежесть относительно текущей модели."""
    base = Path(project) / "out" / "render" if project else None
    if not (base and base.is_dir()):
        return []
    sha = M.sha(model)
    out = []
    for path in sorted(base.glob("*/camera.json")):
        try:
            cam = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        info = cam.get("model") or {}
        out.append({"dir": str(path.parent), "room": cam.get("room"), "view": cam.get("view"),
                    "revision": info.get("revision"),
                    "status": "fresh" if info.get("sha") == sha and cam.get("references", []) == refs.for_room(project, model, cam.get("room")) else "stale"})
    return out


def build(model: dict, pack, room_id: str, out_dir, project=None, spec=None) -> dict:
    """Собирает пакет для рендера в папку out_dir и возвращает сводку.

    Бросает KeyError, если помещение или вид не найдены.
    """
    room = M.get(model, room_id) if M.section_of(model, room_id) == "rooms" else None
    if room is None or not V3._valid_room(room):
        raise KeyError(room_id)
    vp = pick_view(model, room, pack, spec)
    cam = camera(model, room, vp, pack)
    facts = scene_facts(model, room, cam, pack, project)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = refs.for_room(project, model, room_id)
    cam["references"] = rows
    files = {
        "prompt.md": prompt_md(facts, pack),
        "camera.json": json.dumps(cam, ensure_ascii=False, indent=1) + "\n",
        "scene.svg": scene_svg(model, room, cam, pack),
        "products.md": products_md(model, project, room, pack),
        "README.md": readme_md(model, room, cam, pack, vp["label"]),
    }
    if rows:
        attachment = refs.attach(project, rows, out_dir)
        files["references.md"] = attachment
        files["prompt.md"] += "\n" + attachment
        files["README.md"] += "\nAttach the local images listed in references.md together with scene.svg.\n"
    for name, text in files.items():
        (out_dir / name).write_text(text, encoding="utf-8")
    return {"dir": str(out_dir), "files": list(files), "room": room.get("id"), "view": vp["key"],
            "view_label": vp["label"], "blocked": bool(vp.get("blocked")),
            "items": [i["id"] for i in facts["items"]],
            "out_of_frame": [i["id"] for i in facts["items"] if i["pos"] is None],
            "revision": facts["revision"], "sha": facts["sha"],
            "has_templates": bool(V3.config(pack).get("prompt"))}
