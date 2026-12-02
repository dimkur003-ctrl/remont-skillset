"""Движок проверок планировки.

Ядро знает только типы проверок. Числа, тексты и источники лежат в пакете
страны: части ``rules`` и ``legal`` (в каждой — ``{"rules": [...]}``),
региональная надстройка накладывается по идентификатору правила.

Правило пакета::

    {"id": "KIT-03", "type": "front_clear", "title": "...",
     "severity": "law" | "safety" | "comfort",
     "applies": {"roles": [...], "kinds": [...], "item": {...}, "when": {...}},
     "params": {"depth": {"min": 1000, "recommended": 1200}, ...},
     "source": "документ и пункт",
     "confidence": "primary" | "secondary" | "memory"   (или по уровням: {"min": .., "recommended": ..}),
     "approval": 0..3, "outcome": "violation" | "notice",
     "text": "шаблон сообщения: {name} {id} {room} {value} {limit} {other} {other_name}"}

Длины в правилах — миллиметры, площади — м². Уровень ``min`` — жёсткая граница,
``recommended`` — мягкая. Нарушение ``min`` у ``law`` и ``safety`` даёт ``fail``,
у ``comfort`` — ``warn``; значение между ``min`` и ``recommended`` — ``warn``.
Правило с ``confidence`` не ``primary`` не может дать ``fail``.

Первая версия работает со стенами, параллельными осям, и прямоугольными
предметами. Всё остальное попадает в ``not_run`` с причиной.

Типы проверок и их параметры (пороги — число или {"min": .., "recommended": ..}):

  inside          предмет внутри своего помещения; tolerance
  overlap         предметы не пересекаются с учётом высот z; gap, ignore_pairs
  front_clear     свободная зона перед лицевой стороной; depth, ignore_kinds, headroom
  side_clear      зазор сбоку; gap, sides (1 или 2), from: "axis"
  door_swing      сектор двери свободен, двери не бьют друг в друга; check, tolerance
  door_direction  дверь помещения открывается наружу либо за ней есть inward_clear
  passage         путь от входной двери по сетке; width или any, step, group_by_room,
                  targets: {"rooms": true | "inside", "kinds": [...], "access", "windows": true}
  room_min        area, width, length, height, volume; existing: "warn"
  room_window     окно есть (presence) и отношение площади окон к полу (ratio)
  passthrough     помещение не проходное; except_roles
  near, distance  расстояние до объектов to: {"kinds" | "fixed" | "points" | "openings"};
                  distance, scope: "room" | "flat", from — если меряют не от предметов
  triangle        рабочий треугольник; kinds (три вида), side, side_max, sum_max
  count           число объектов; kinds, fixed, points, rooms, at_least, at_most, scope,
                  unknown_if_none — если таких объектов нет во всей модели, это «нет данных»
  capacity        норма на человека или квартиру; measure (front_length, seats, area, count),
                  per: "person", need; число жильцов берётся из brief.json
  placement       допустимые роли помещения; allowed_roles, forbidden_roles, fixed
  attr            свойство объекта; what, attr, at_least, at_most, forbidden, allowed, checks
  overlay         наложение на помещения базы; over: {"roles", "wet_original"}, kinds
  connection      связь помещений a и b проёмом вида via; merged_roles
  room_changed    контур или роль помещения отличаются от базы
  bearing_wall    несущая стена снесена или изменена
  bearing_opening проём в несущей стене; change: new, resized, closed
  fixed_changed   стояк, вентканал, колонна изменены относительно базы; kinds
  walls_changed   снос и возведение стен слоя layer; status, materials, openings
  items_changed   предметы видов kinds переставлены относительно базы

Общие поля правила: enabled: false — выключить; max_level: "warn" — правило-условие,
которое не блокирует вариант; outcome: "notice" — не замечание, а факт для уровня
согласования (попадает в notices).

Главные функции: ``check(model, pack)``, ``diff(before, after)``, ``metrics(model)``.
"""
from __future__ import annotations

import json
import math
from collections import deque
from pathlib import Path

from . import model as M
from . import pack as P

SEVERITIES = ("law", "safety", "comfort")
LEVELS = ("min", "recommended")
EPS = 1            # мм: допуск совпадения координат
TOL = 10           # мм: допуск пересечения фигур
STEP = 50          # мм: шаг сетки проходов по умолчанию
PROBE = 100        # мм: на сколько от грани стены ищем помещение за проёмом
HALLWAY_ROLES = {"corridor", "hall"}
STORAGE_KINDS = {"wardrobe", "storage"}
SOLID_FIXED = {"column", "vent"}
_MISSING = object()


# ---------- геометрия, которой нет в model.py ----------

def _valid_poly(room) -> bool:
    poly = room.get("polygon")
    return isinstance(poly, list) and len(poly) >= 3


def _valid_rect(item) -> bool:
    rect = item.get("rect")
    return (isinstance(rect, list) and len(rect) == 4
            and all(isinstance(v, (int, float)) for v in rect) and rect[2] > 0 and rect[3] > 0)


def _edges(poly):
    return [(poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly))]


def _rectilinear(poly) -> bool:
    return all(a[0] == b[0] or a[1] == b[1] for a, b in _edges(poly))


def _rect_in_room(rect, poly, tol=EPS) -> bool:
    """Прямоугольник целиком внутри прямоугольного (в т. ч. невыпуклого) контура."""
    x, y, w, d = rect
    x1, y1, x2, y2 = x + tol, y + tol, x + w - tol, y + d - tol
    if x1 >= x2 or y1 >= y2:
        return M.point_in_poly((x + w / 2, y + d / 2), poly)
    if not all(M.point_in_poly(p, poly) for p in ((x1, y1), (x2, y1), (x2, y2), (x1, y2))):
        return False
    for (ax, ay), (bx, by) in _edges(poly):
        if ay == by and y1 < ay < y2 and min(max(ax, bx), x2) - max(min(ax, bx), x1) > 0:
            return False
        if ax == bx and x1 < ax < x2 and min(max(ay, by), y2) - max(min(ay, by), y1) > 0:
            return False
    return True


def _overlap_depth(a, b) -> float:
    """Глубина взаимного проникновения двух прямоугольников, 0 если не пересекаются."""
    ox = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    oy = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return min(ox, oy) if ox > 0 and oy > 0 else 0.0


def _z_overlap(a, b) -> bool:
    """Пересекаются ли предметы по высоте; без данных о высоте считаем, что да."""
    za, zb = a.get("z"), b.get("z")
    if not (isinstance(za, list) and isinstance(zb, list) and len(za) == 2 and len(zb) == 2):
        return True
    return za[0] < zb[1] and zb[0] < za[1]


def _poly_rects(poly):
    """Разбивает прямоугольный контур на прямоугольники [x, y, w, d] по горизонтальным полосам."""
    ys = sorted({p[1] for p in poly})
    out = []
    for y1, y2 in zip(ys, ys[1:]):
        ym = (y1 + y2) / 2
        xs = sorted(a[0] for a, b in _edges(poly) if a[0] == b[0] and (a[1] > ym) != (b[1] > ym))
        for xa, xb in zip(xs[::2], xs[1::2]):
            out.append([xa, y1, xb - xa, y2 - y1])
    return out


def _overlap_area(rects_a, rects_b, tol=TOL) -> float:
    """Площадь наложения двух наборов прямоугольников, мм²; полоски тоньше tol не считаются."""
    total = 0.0
    for a in rects_a:
        for b in rects_b:
            ox = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
            oy = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
            if ox > tol and oy > tol:
                total += ox * oy
    return total


def _room_width(poly) -> float:
    """Ширина помещения: сторона наибольшего вписанного квадрата (для прямоугольника — короткая сторона)."""
    _, _, bw, bd = M.bbox(poly)
    if len(poly) == 4:
        return min(bw, bd)
    best = 0.0
    for x in sorted({p[0] for p in poly}):
        for y in sorted({p[1] for p in poly}):
            lo, hi = best, float(min(bw, bd))
            if hi - lo < 1 or not _rect_in_room([x, y, lo + 1, lo + 1], poly, 0.5):
                continue
            for _ in range(24):
                mid = (lo + hi) / 2
                if _rect_in_room([x, y, mid, mid], poly, 0.5):
                    lo = mid
                else:
                    hi = mid
            best = max(best, lo)
    return float(round(best))


def _free_run(rect, side, poly, obstacles, skip=0.0):
    """Свободное расстояние от стороны side прямоугольника до препятствия или границы помещения.

    Возвращает (расстояние, идентификатор препятствия или "wall"); (None, None), если
    впереди нет ни препятствий, ни границы (предмет стоит вне контура).
    """
    x, y, w, d = rect
    along_y = side in ("N", "S")
    lo, hi = (x, x + w) if along_y else (y, y + d)
    sign = 1 if side in ("S", "E") else -1
    face = {"N": y, "S": y + d, "W": x, "E": x + w}[side]
    best, who = None, None
    for oid, r, _room in obstacles:
        a, b = (r[0], r[0] + r[2]) if along_y else (r[1], r[1] + r[3])
        if min(hi, b) - max(lo, a) <= EPS:
            continue
        near, far = (r[1], r[1] + r[3]) if along_y else (r[0], r[0] + r[2])
        dist = (near - face) if sign > 0 else (face - far)
        beyond = (far - face) if sign > 0 else (face - near)
        if beyond <= EPS:
            continue
        dist = max(dist, 0.0)
        if best is None or dist < best:
            best, who = dist, oid
    for p1, p2 in _edges(poly):
        if along_y and p1[1] == p2[1]:
            a, b, pos = min(p1[0], p2[0]), max(p1[0], p2[0]), p1[1]
        elif not along_y and p1[0] == p2[0]:
            a, b, pos = min(p1[1], p2[1]), max(p1[1], p2[1]), p1[0]
        else:
            continue
        if min(hi, b) - max(lo, a) <= EPS:
            continue
        dist = (pos - face) * sign
        if dist < skip - EPS:
            continue
        dist = max(dist, 0.0)
        if best is None or dist < best:
            best, who = dist, "wall"
    return best, who


def _convex_overlap(pa, pb, tol=TOL) -> bool:
    """Пересекаются ли два выпуклых многоугольника глубже допуска (теорема о разделяющей оси)."""
    for poly in (pa, pb):
        for (x1, y1), (x2, y2) in _edges(poly):
            nx, ny = y2 - y1, x1 - x2
            length = math.hypot(nx, ny)
            if length == 0:
                continue
            nx, ny = nx / length, ny / length
            pp = [px * nx + py * ny for px, py in pa]
            qq = [px * nx + py * ny for px, py in pb]
            if min(max(pp), max(qq)) - max(min(pp), min(qq)) <= tol:
                return False
    return True


def _swing_poly(model, door):
    """Сектор, который заметает полотно двери: петля и дуга. Без данных о петле — квадрат."""
    rect = M.door_swing_rect(model, door)
    if rect is None:
        return None
    x, y, w, d = rect
    hinge = door.get("hinge")
    if hinge not in ("start", "end") or w <= 0:
        return [(x, y), (x + w, y), (x + w, y + d), (x, y + d)]
    p1, p2 = M.opening_span(model, door)
    h, far = (p1, p2) if hinge == "start" else (p2, p1)
    ux, uy = (far[0] - h[0]) / w, (far[1] - h[1]) / w
    mx, my = (p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2
    cx, cy = x + w / 2, y + d / 2
    nx, ny = (0, 1 if cy > my else -1) if abs(ux) > abs(uy) else (1 if cx > mx else -1, 0)
    pts = [h]
    for deg in range(0, 91, 10):
        r = math.radians(deg)
        pts.append((h[0] + w * (math.cos(r) * ux + math.sin(r) * nx),
                    h[1] + w * (math.cos(r) * uy + math.sin(r) * ny)))
    return pts


def _fixed_rect(fixed):
    """Прямоугольник неизменяемого объекта: at — центр, size — габарит. Без size — точка."""
    at = fixed.get("at")
    if not (isinstance(at, list) and len(at) == 2):
        return None
    size = fixed.get("size")
    if isinstance(size, list) and len(size) == 2:
        return [at[0] - size[0] / 2, at[1] - size[1] / 2, size[0], size[1]]
    return [at[0], at[1], 0, 0]


def _same_poly(a, b) -> bool:
    return {tuple(p) for p in a} == {tuple(p) for p in b} and abs(M.poly_area(a) - M.poly_area(b)) < 1


# ---------- уровни и условия ----------

def _levels(spec) -> dict:
    """Пороги правила: число читается как {"min": число}."""
    if isinstance(spec, bool) or spec is None:
        return {}
    if isinstance(spec, (int, float)):
        return {"min": spec}
    if isinstance(spec, dict):
        return {k: spec[k] for k in LEVELS if isinstance(spec.get(k), (int, float)) and not isinstance(spec.get(k), bool)}
    return {}


def _band(value, levels, at_least=True):
    """Какой уровень нарушен: ("min" | "recommended" | None, порог)."""
    for name in LEVELS:
        limit = levels.get(name)
        if limit is None:
            continue
        if (value < limit - 1e-6) if at_least else (value > limit + 1e-6):
            return name, limit
    return None, None


def _confidence(rule, band="min") -> str:
    conf = rule.get("confidence", "memory")
    if isinstance(conf, dict):
        return conf.get(band) or conf.get("min") or "memory"
    return conf


def _match(have, want):
    """Сравнение факта с условием. None — данных нет."""
    if have is _MISSING or have is None:
        return None
    if isinstance(want, dict):
        if not isinstance(have, (int, float)):
            return None
        return not (("min" in want and have < want["min"]) or ("max" in want and have > want["max"]))
    if isinstance(want, list):
        if have == "unknown" and "unknown" not in want:
            return None
        return have in want
    if have == "unknown" and want != "unknown":
        return None
    return have == want


def _item_attr(item, name):
    """Вычисляемые свойства предмета для условий и проверок attr."""
    rect, z = item.get("rect"), item.get("z")
    if name in ("width", "depth", "length", "short", "area_m2") and _valid_rect(item):
        if name == "width":
            return M.item_width(item)
        if name == "depth":
            return M.item_depth(item)
        if name == "length":
            return max(rect[2], rect[3])
        if name == "short":
            return min(rect[2], rect[3])
        return rect[2] * rect[3] / 1e6
    if name in ("z_bottom", "z_top", "height"):
        if not (isinstance(z, list) and len(z) == 2):
            return None
        return {"z_bottom": z[0], "z_top": z[1], "height": z[1] - z[0]}[name]
    return _path(item, name)


def _path(obj, dotted):
    cur = obj
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


# ---------- контекст прогона ----------

class _Ctx:
    """Модель, пакет, база и всё, что из них выводится один раз на прогон."""

    def __init__(self, model, pack, base, brief):
        self.model, self.pack, self.base, self.brief = model, pack, base, brief
        self.meta = model.get("meta", {})
        self.rooms = [r for r in model.get("rooms", []) if _valid_poly(r) and "id" in r]
        self.room_by_id = {r["id"]: r for r in self.rooms}
        self.items = [i for i in M.active(model.get("items", [])) if _valid_rect(i) and "id" in i]
        self.bad_items = [i for i in M.active(model.get("items", [])) if not _valid_rect(i)]
        self.walls = {w["id"]: w for w in model.get("walls", []) if "id" in w}
        self.oblique = [w["id"] for w in M.active(model.get("walls", []))
                        if "id" in w and M.wall_axis(w) is None]
        self.manifest = pack.part("manifest") if pack else {}
        self.messages = {}
        if pack:
            self.messages.update(pack.part("legal").get("messages") or {})
            self.messages.update(pack.part("rules").get("messages") or {})
        self.cache = {}

    # --- помещения и предметы ---
    def supported(self, room) -> bool:
        return _rectilinear(room["polygon"])

    def geometry_ok(self) -> bool:
        return not self.oblique and all(self.supported(r) for r in self.rooms)

    def name(self, obj_id) -> str:
        """Название объекта для сообщения."""
        if obj_id in (None, "flat", "wall"):
            return self.messages.get(str(obj_id), "") if obj_id else ""
        hit = M.index(self.model).get(obj_id)
        if hit is None and self.base is not None:
            hit = M.index(self.base).get(obj_id)
        if hit is None:
            return str(obj_id)
        section, obj = hit
        if obj.get("name"):
            return str(obj["name"])
        group = {"items": "items", "fixed": "fixed", "points": "points"}.get(section)
        if group:
            return self.pack.term(group, obj.get("kind", ""), obj.get("kind", ""))
        if section == "openings":
            return self.pack.term("openings", obj.get("type", ""), obj.get("type", ""))
        if section == "walls":
            return self.pack.term("walls", obj.get("layer", ""), obj.get("layer", ""))
        return str(obj_id)

    def persons(self):
        brief = self.brief or {}
        household = brief.get("household") if isinstance(brief.get("household"), dict) else {}
        members = household.get("members")
        if isinstance(members, list) and members:
            return len(members)
        for value in (household.get("persons"), brief.get("persons")):
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
        return None

    def facts(self) -> dict:
        if "facts" not in self.cache:
            facts = {f"building.{k}": v for k, v in (self.meta.get("building") or {}).items()}
            for key in ("ceiling_height", "variant", "region", "country_pack"):
                facts[f"meta.{key}"] = self.meta.get(key)
            facts["flat.rooms"] = len(self.rooms)
            facts["flat.living_rooms"] = sum(1 for r in self.rooms if r.get("role") in M.LIVING_ROLES)
            facts["flat.area_m2"] = round(sum(M.poly_area(r["polygon"]) for r in self.rooms) / 1e6, 2)
            facts["brief.persons"] = self.persons()
            self.cache["facts"] = facts
        return self.cache["facts"]

    def obstacles(self, params, exclude=()):
        """Предметы и объёмные неизменяемые объекты как препятствия: (id, rect, room)."""
        ignore = set(params.get("ignore_kinds") or [])
        headroom = params.get("headroom")
        out = []
        for it in self.items:
            if it["id"] in exclude or it.get("kind") in ignore:
                continue
            z = it.get("z")
            if headroom is not None and isinstance(z, list) and z and z[0] >= headroom:
                continue
            out.append((it["id"], it["rect"], it.get("room")))
        for f in self.model.get("fixed", []):
            if f.get("kind") in SOLID_FIXED and isinstance(f.get("size"), list) and f.get("id") not in exclude:
                rect = _fixed_rect(f)
                if rect:
                    out.append((f["id"], rect, f.get("room")))
        return out

    def free(self, rect, side, room, params, exclude=(), skip=0.0):
        """Свободный ход от стороны прямоугольника; встроенное и стоящее над предметом не мешает."""
        obstacles = [o for o in self.obstacles(params, exclude) if _overlap_depth(rect, o[1]) <= TOL]
        return _free_run(rect, side, room["polygon"], obstacles, skip)

    # --- проёмы ---
    def openings(self):
        """Действующие проёмы с геометрией: прямоугольник в стене и помещения по обе стороны."""
        if "openings" in self.cache:
            return self.cache["openings"]
        out = []
        for o in M.active(self.model.get("openings", [])):
            wall = self.walls.get(o.get("wall"))
            if wall is None or wall.get("status") == "demolish" or "id" not in o:
                continue
            if not all(isinstance(o.get(k), (int, float)) for k in ("offset", "width")):
                continue
            axis = M.wall_axis(wall)
            info = {"o": o, "id": o["id"], "wall": wall, "axis": axis, "rect": None, "sides": {}}
            if axis:
                (x1, y1), (x2, y2) = M.opening_span(self.model, o)
                t = wall.get("t", 100)
                if axis == "h":
                    xa, xb, wy = min(x1, x2), max(x1, x2), wall["a"][1]
                    info["rect"] = [xa, wy - t / 2, xb - xa, t]
                    probes = {"N": ((xa + xb) / 2, wy - t / 2 - PROBE), "S": ((xa + xb) / 2, wy + t / 2 + PROBE)}
                else:
                    ya, yb, wx = min(y1, y2), max(y1, y2), wall["a"][0]
                    info["rect"] = [wx - t / 2, ya, t, yb - ya]
                    probes = {"W": (wx - t / 2 - PROBE, (ya + yb) / 2), "E": (wx + t / 2 + PROBE, (ya + yb) / 2)}
                for side, pt in probes.items():
                    room = next((r for r in self.rooms if M.point_in_poly(pt, r["polygon"])), None)
                    info["sides"][side] = room["id"] if room else None
            out.append(info)
        self.cache["openings"] = out
        return out

    def doors(self):
        return [i for i in self.openings() if i["o"].get("type") in ("door", "opening")]

    def windows_of(self, room_id):
        return [i for i in self.openings()
                if i["o"].get("type") == "window" and room_id in i["sides"].values()]

    def side_zone(self, info, side, depth):
        """Полоса глубиной depth вдоль проёма со стороны side."""
        x, y, w, d = info["rect"]
        return {"N": [x, y - depth, w, depth], "S": [x, y + d, w, depth],
                "W": [x - depth, y, depth, d], "E": [x + w, y, depth, d]}[side]

    def graph(self):
        """Связи помещений: (помещение, помещение | None, вид связи, id проёма | None)."""
        if "graph" in self.cache:
            return self.cache["graph"]
        edges = []
        for info in self.doors():
            if info["axis"] is None:
                continue
            a, b = list(info["sides"].values())
            if a == b:
                continue
            edges.append((a, b, info["o"].get("type"), info["id"]))
        rooms = [r for r in self.rooms if self.supported(r)]
        for i, ra in enumerate(rooms):
            for rb in rooms[i + 1:]:
                if self._touch(ra["polygon"], rb["polygon"]):
                    edges.append((ra["id"], rb["id"], "open", None))
        self.cache["graph"] = edges
        return edges

    @staticmethod
    def _touch(pa, pb) -> bool:
        """Контуры соприкасаются без стены между ними."""
        for a1, a2 in _edges(pa):
            for b1, b2 in _edges(pb):
                if a1[1] == a2[1] and b1[1] == b2[1] and abs(a1[1] - b1[1]) <= EPS:
                    if min(max(a1[0], a2[0]), max(b1[0], b2[0])) - max(min(a1[0], a2[0]), min(b1[0], b2[0])) > TOL:
                        return True
                if a1[0] == a2[0] and b1[0] == b2[0] and abs(a1[0] - b1[0]) <= EPS:
                    if min(max(a1[1], a2[1]), max(b1[1], b2[1])) - max(min(a1[1], a2[1]), min(b1[1], b2[1])) > TOL:
                        return True
        return False

    def entrance_rooms(self):
        return {rid for info in self.doors() if info["o"].get("entrance")
                for rid in info["sides"].values() if rid}

    def reachable(self, without=None):
        """Помещения, достижимые от входа, если убрать помещение without."""
        start = self.entrance_rooms() - {without}
        seen, queue = set(start), deque(start)
        while queue:
            cur = queue.popleft()
            for a, b, _kind, _oid in self.graph():
                for src, dst in ((a, b), (b, a)):
                    if src == cur and dst and dst != without and dst not in seen:
                        seen.add(dst)
                        queue.append(dst)
        return seen

    def base_room(self, room_id):
        if self.base is None:
            return None
        return next((r for r in self.base.get("rooms", []) if r.get("id") == room_id), None)

    def unchanged(self, room) -> bool:
        """Помещение есть в базе с тем же контуром: его недостатки существовали до ремонта."""
        other = self.base_room(room["id"])
        return bool(other and _valid_poly(other) and _same_poly(other["polygon"], room["polygon"]))

    def grid(self, step, params):
        key = ("grid", step, tuple(sorted(params.get("ignore_kinds") or [])), params.get("headroom"))
        if key not in self.cache:
            self.cache[key] = _Grid(self, step, params)
        return self.cache[key]

    # --- показ чисел ---
    def fmt(self, value, unit) -> str:
        if value is None:
            return "—"
        units = self.pack.part("glossary").get("units", {}) if self.pack else {}
        if unit == "mm":
            display = self.manifest.get("display_units", "mm")
            factor = {"cm": 10, "m": 1000, "in": 25.4, "mm": 1}.get(display, 1)
            digits = {"mm": 0, "m": 2}.get(display if factor != 1 else "mm", 1)
            text = f"{value / factor:.{digits}f}"
            if "." in text:
                text = text.rstrip("0").rstrip(".")
            return f"{text} {units.get(display, display)}"
        if unit == "m2":
            if self.manifest.get("area_units") == "ft2":
                return f"{value * 10.7639:.0f} {units.get('ft2', 'ft²')}"
            return f"{value:.1f} {units.get('m2', 'm²')}"
        if unit == "m3":
            return f"{value:.1f} {units.get('m3', units.get('m', 'm') + '³')}"
        if unit == "ratio":
            return f"{value:.2f}"
        if isinstance(value, float):
            return f"{value:g}"
        return str(value)


# ---------- сетка проходов ----------

class _Grid:
    """Сетка свободного пола. Проход шириной k клеток — путь квадрата k×k от входной двери.

    Двери считаются проходимыми: квадрат, вставший вплотную к проёму с одной
    стороны стены, переносится к проёму с другой стороны.
    """

    def __init__(self, ctx, step, params):
        self.ctx, self.s = ctx, step
        x0, y0, bw, bd = M.model_bbox(ctx.model)
        self.x0, self.y0 = x0, y0
        self.nx = max(1, int(math.ceil(bw / step)))
        self.ny = max(1, int(math.ceil(bd / step)))
        nx, ny = self.nx, self.ny
        free = bytearray(nx * ny)
        self.owner = [0] * (nx * ny)
        for idx, room in enumerate(ctx.rooms):
            poly = room["polygon"]
            for j in range(ny):
                yc = y0 + (j + 0.5) * step
                xs = sorted((b[0] - a[0]) * (yc - a[1]) / (b[1] - a[1]) + a[0]
                            for a, b in _edges(poly) if (a[1] > yc) != (b[1] > yc))
                for xa, xb in zip(xs[::2], xs[1::2]):
                    for i in range(max(self._col(xa), 0), min(self._col(xb), nx)):
                        free[j * nx + i] = 1
                        self.owner[j * nx + i] = idx + 1
        blocked = [r for _oid, r, _room in ctx.obstacles(params)]
        blocked += [M.wall_rect(w) for w in ctx.walls.values()      # стена внутри контура тоже преграда
                    if w.get("status") != "demolish" and M.wall_axis(w)]
        for r in blocked:
            for j in range(max(self._row(r[1]), 0), min(self._row(r[1] + r[3]), ny)):
                for i in range(max(self._col(r[0]), 0), min(self._col(r[0] + r[2]), nx)):
                    free[j * nx + i] = 0
        w = nx + 1
        pre = [0] * (w * (ny + 1))
        for j in range(ny):
            row = 0
            for i in range(nx):
                row += 0 if free[j * nx + i] else 1
                pre[(j + 1) * w + i + 1] = pre[j * w + i + 1] + row
        self.pre = pre
        self.doors = [d for d in ctx.doors() if d["axis"]]
        self.entrances = [n for n, d in enumerate(self.doors) if d["o"].get("entrance")]
        self._fit, self._reach, self._portals = {}, {}, {}

    def _col(self, x) -> int:
        """Первая колонка, центр которой не левее x."""
        return int(math.ceil((x - self.x0) / self.s - 0.5 - 1e-9))

    def _row(self, y) -> int:
        return int(math.ceil((y - self.y0) / self.s - 0.5 - 1e-9))

    def fit(self, k):
        """Позиции (левый верхний угол), где квадрат k×k целиком на свободном полу."""
        if k not in self._fit:
            nx, ny, pre, w = self.nx, self.ny, self.pre, self.nx + 1
            out = bytearray(nx * ny)
            for j in range(ny - k + 1):
                top, bottom = j * w, (j + k) * w
                for i in range(nx - k + 1):
                    if pre[bottom + i + k] - pre[top + i + k] - pre[bottom + i] + pre[top + i] == 0:
                        out[j * nx + i] = 1
            self._fit[k] = out
        return self._fit[k]

    def positions(self, zone, k, along=None):
        """Позиции квадрата k×k, след которого пересекает зону. along=("x"|"y", lo, hi) — где должен быть центр."""
        fit, s, nx, ny = self.fit(k), self.s, self.nx, self.ny
        zx, zy, zw, zd = zone
        i_lo = int(math.floor((zx - self.x0) / s - k + 1e-9)) + 1
        i_hi = int(math.ceil((zx + zw - self.x0) / s - 1e-9)) - 1
        j_lo = int(math.floor((zy - self.y0) / s - k + 1e-9)) + 1
        j_hi = int(math.ceil((zy + zd - self.y0) / s - 1e-9)) - 1
        out = []
        for j in range(max(j_lo, 0), min(j_hi, ny - k) + 1):
            for i in range(max(i_lo, 0), min(i_hi, nx - k) + 1):
                if not fit[j * nx + i]:
                    continue
                if along:
                    c = (self.x0 + (i + k / 2) * s) if along[0] == "x" else (self.y0 + (j + k / 2) * s)
                    if not (along[1] - s <= c <= along[2] + s):
                        continue
                out.append(j * nx + i)
        return out

    def door_positions(self, info, side, k):
        """Позиции квадрата вплотную к проёму со стороны side, центр — в пределах проёма."""
        x, y, w, d = info["rect"]
        zone = self.ctx.side_zone(info, side, 3 * self.s)
        along = ("x", x, x + w) if info["axis"] == "h" else ("y", y, y + d)
        return self.positions(zone, k, along)

    def reach(self, k):
        """Достижимые от входа позиции квадрата k×k и номера достигнутых помещений."""
        if k in self._reach:
            return self._reach[k]
        nx, ny, fit = self.nx, self.ny, self.fit(k)
        portals = [[self.door_positions(d, side, k) for side in d["sides"]] for d in self.doors]
        self._portals[k] = portals
        at_door = {}
        for n, sides in enumerate(portals):
            for m, cells in enumerate(sides):
                for idx in cells:
                    at_door.setdefault(idx, []).append((n, m))
        seen = bytearray(nx * ny)
        queue = deque()
        for n in self.entrances:
            for cells in portals[n]:
                for idx in cells:
                    if not seen[idx]:
                        seen[idx] = 1
                        queue.append(idx)
        used = set()
        while queue:
            idx = queue.popleft()
            col = idx % nx
            for nb in (idx - nx, idx + nx, idx - 1 if col else -1, idx + 1 if col < nx - 1 else -1):
                if 0 <= nb < nx * ny and fit[nb] and not seen[nb]:
                    seen[nb] = 1
                    queue.append(nb)
            for n, m in at_door.get(idx, ()):
                if (n, m) in used:
                    continue
                used.add((n, m))
                for other, cells in enumerate(portals[n]):
                    if other != m:
                        for t in cells:
                            if not seen[t]:
                                seen[t] = 1
                                queue.append(t)
        rooms = set()
        half = k // 2
        for idx in range(nx * ny):
            if seen[idx]:
                j, i = divmod(idx, nx)
                owner = self.owner[min(j + half, ny - 1) * nx + min(i + half, nx - 1)]
                if owner:
                    rooms.add(owner - 1)
        self._reach[k] = (seen, rooms)
        return self._reach[k]

    def room_reached(self, room, k, inside=False) -> bool:
        """Дошли ли до помещения: до его двери с любой стороны или, при inside, внутрь."""
        seen, rooms = self.reach(k)
        if self.ctx.rooms.index(room) in rooms:
            return True
        if inside:
            return False
        for n, d in enumerate(self.doors):
            if room["id"] in d["sides"].values() and any(seen[idx] for cells in self._portals[k][n] for idx in cells):
                return True
        return False

    def zone_reached(self, zone, k, along=None, room=None) -> bool:
        """Дошёл ли квадрат до зоны; room — помещение, в котором он должен при этом стоять."""
        seen, _ = self.reach(k)
        want = self.ctx.rooms.index(room) + 1 if room is not None else None
        half, nx, ny = k // 2, self.nx, self.ny
        for idx in self.positions(zone, k, along):
            if not seen[idx]:
                continue
            j, i = divmod(idx, nx)
            if want is None or self.owner[min(j + half, ny - 1) * nx + min(i + half, nx - 1)] == want:
                return True
        return False


# ---------- запись результатов одного правила ----------

class _Run:
    def __init__(self, ctx, rule, out):
        self.ctx, self.rule, self.out = ctx, rule, out
        self.p = rule.get("params") or {}
        self.applies = rule.get("applies") or {}
        self.checked = 0
        self.skipped = 0

    def skip(self, reason, obj=None):
        entry = {"rule": self.rule["id"], "id": obj, "reason": reason}
        if entry not in self.out["not_run"]:
            self.out["not_run"].append(entry)
        self.skipped += 1

    def rooms(self, roles=_MISSING):
        """Помещения, к которым относится правило; неподдерживаемая геометрия уходит в not_run."""
        roles = self.applies.get("roles") if roles is _MISSING else roles
        out = []
        for room in self.ctx.rooms:
            if roles and room.get("role") not in roles:
                continue
            if not self.ctx.supported(room):
                self.skip("контур помещения с косыми сторонами: проверка не поддерживается", room["id"])
                continue
            out.append(room)
        return out

    def items(self, kinds=_MISSING):
        """Пары (предмет, помещение) по условиям applies."""
        kinds = self.applies.get("kinds") if kinds is _MISSING else kinds
        roles = self.applies.get("roles")
        out = []
        for it in self.ctx.items:
            if kinds and it.get("kind") not in kinds:
                continue
            room = self.ctx.room_by_id.get(it.get("room"))
            if room is None:
                self.skip("помещение предмета не найдено", it["id"])
                continue
            if roles and room.get("role") not in roles:
                continue
            if not self._item_ok(it):
                continue
            if not self.ctx.supported(room):
                self.skip("контур помещения с косыми сторонами: проверка не поддерживается", it["id"])
                continue
            out.append((it, room))
        if not kinds or any(i.get("kind") in kinds for i in self.ctx.bad_items):
            for it in self.ctx.bad_items:
                if not kinds or it.get("kind") in kinds:
                    self.skip("у предмета нет прямоугольника rect: проверка не поддерживается", it.get("id"))
        return out

    def _item_ok(self, it) -> bool:
        for name, want in (self.applies.get("item") or {}).items():
            if _match(_item_attr(it, name), want) is not True:
                return False
        return True

    def hit(self, obj, room=None, value=None, limit=None, band="min", unit=None,
            other=None, param=None, existing=False, text_key=None):
        rule, ctx = self.rule, self.ctx
        self.checked += 1
        conf = _confidence(rule, band)
        level = "fail" if band == "min" and rule["severity"] in ("law", "safety") else "warn"
        unverified = conf != "primary"
        if unverified or rule.get("max_level") == "warn" or existing:
            level = "warn"
        key = f"{rule['id']}:{obj}" + (f"+{other}" if other and other != "wall" else "") + (f"/{param}" if param else "")
        entry = {"rule": rule["id"], "severity": rule["severity"], "level": level, "id": obj, "room": room,
                 "text": "", "value": _num(value, unit), "limit": _num(limit, unit), "source": rule.get("source", ""),
                 "band": band, "confidence": conf, "key": key}
        if other:
            entry["other"] = other
        if param:
            entry["param"] = param
        if isinstance(rule.get("approval"), int):
            entry["approval"] = rule["approval"]
        if unverified:
            entry["unverified"] = True
        if existing:
            entry["existing"] = True
        entry["text"] = self._text(entry, unit, text_key)
        if rule.get("outcome") == "notice":
            entry.pop("level")
            self.out["notices"].append(entry)
            return
        waivers = ctx.model.get("waivers") or {}
        for wkey in (f"{rule['id']}:{obj}", f"{rule['id']}:{other}", f"{rule['id']}:{obj}+{other}"):
            if wkey in waivers:
                if entry.get("level") == "fail":
                    # Провал жёсткости «закон» или «безопасность» отступлением не закрывается:
                    # это ограничение, а не рекомендация. Замечание остаётся с пометкой.
                    entry["waiver_ignored"] = wkey
                    break
                entry["reason"] = waivers[wkey]
                entry["waiver"] = wkey
                self.out["waived"].append(entry)
                return
        self.out["issues"].append(entry)

    def measure(self, obj, room, value, levels, at_least=True, unit="mm", **kw):
        """Сравнивает значение с порогами правила и записывает замечание, если порог нарушен."""
        self.checked += 1
        band, limit = _band(value, levels, at_least)
        if band:
            self.checked -= 1
            self.hit(obj, room, value, limit, band, unit, **kw)

    def _text(self, entry, unit, text_key=None) -> str:
        ctx, rule = self.ctx, self.rule
        template = (rule.get(text_key) if text_key else None) \
            or (rule.get("text_recommended") if entry["band"] == "recommended" else None) or rule.get("text") \
            or rule.get("title") or rule["id"]
        room = ctx.room_by_id.get(entry.get("room")) or ctx.base_room(entry.get("room")) or {}
        other = entry.get("other")
        fields = _Blank(id=entry["id"], name=ctx.name(entry["id"]), room=room.get("name", entry.get("room") or ""),
                        value=ctx.fmt(entry["value"], unit), limit=ctx.fmt(entry["limit"], unit),
                        other=other or "", other_name=ctx.name(other) if other else "",
                        title=rule.get("title", ""), source=rule.get("source", ""))
        try:
            text = template.format_map(fields)
        except (ValueError, IndexError):
            text = template
        notes = []
        if entry.get("unverified"):
            notes.append(ctx.messages.get(f"unverified_{entry['confidence']}")
                         or ctx.messages.get("unverified", "unverified"))
        if entry.get("existing"):
            notes.append(ctx.messages.get("existing", "existing"))
        return text + (f" ({'; '.join(notes)})" if notes else "")


class _Blank(dict):
    def __missing__(self, key):
        return ""


def _num(value, unit=None):
    """Число для отчёта: длины — целые миллиметры, остальное — до тысячных."""
    if isinstance(value, float):
        return int(round(value)) if unit == "mm" or value == int(value) else round(value, 3)
    return value


# ---------- типы проверок: предметы ----------

def t_inside(run):
    """Предмет стоит внутри своего помещения."""
    tol = run.p.get("tolerance", EPS)
    for it, room in run.items():
        run.checked += 1
        if not _rect_in_room(it["rect"], room["polygon"], tol):
            run.checked -= 1
            run.hit(it["id"], room["id"])


def t_overlap(run):
    """Предметы не пересекаются в плане с учётом высот."""
    gap = run.p.get("gap", 0)
    tol = run.p.get("tolerance", EPS)
    allowed = {frozenset(pair) for pair in run.p.get("ignore_pairs") or []}
    pairs = run.items()
    for n, (a, _ra) in enumerate(pairs):
        for b, _rb in pairs[n + 1:]:
            run.checked += 1
            if frozenset((a.get("kind"), b.get("kind"))) in allowed or not _z_overlap(a, b):
                continue
            grown = [a["rect"][0] - gap, a["rect"][1] - gap, a["rect"][2] + 2 * gap, a["rect"][3] + 2 * gap]
            depth = _overlap_depth(grown, b["rect"])
            if depth > tol:
                run.checked -= 1
                run.hit(a["id"], a.get("room"), value=depth, limit=0, unit="mm", other=b["id"])


def t_front_clear(run):
    """Перед лицевой стороной предмета есть свободная зона заданной глубины."""
    levels = _levels(run.p.get("depth"))
    if not levels:
        return run.skip("в правиле не задан параметр depth")
    for it, room in run.items():
        free, who = run.ctx.free(it["rect"], it.get("front", "S"), room, run.p, exclude=(it["id"],))
        if free is None:
            run.skip("предмет стоит вне контура помещения", it["id"])
            continue
        run.measure(it["id"], room["id"], free, levels, other=who)


def _lateral(front):
    return ("W", "E") if front in ("N", "S") else ("N", "S")


def t_side_clear(run):
    """Сбоку от предмета есть зазор: от края или от оси предмета."""
    levels = _levels(run.p.get("gap"))
    if not levels:
        return run.skip("в правиле не задан параметр gap")
    need = run.p.get("sides", 2)
    from_axis = run.p.get("from") == "axis"
    for it, room in run.items():
        values = []
        for side in _lateral(it.get("front", "S")):
            free, who = run.ctx.free(it["rect"], side, room, run.p, exclude=(it["id"],))
            if free is not None:
                values.append((free + (M.item_width(it) / 2 if from_axis else 0), who))
        if len(values) < 2:
            run.skip("предмет стоит вне контура помещения", it["id"])
            continue
        value, who = min(values, key=lambda v: v[0]) if need >= 2 else max(values, key=lambda v: v[0])
        run.measure(it["id"], room["id"], value, levels, other=who)


def t_door_swing(run):
    """Траектория двери свободна от предметов; двери не бьют друг в друга."""
    ctx = run.ctx
    tol = run.p.get("tolerance", TOL)
    parts = run.p.get("check") or ["items", "doors"]
    roles = run.applies.get("roles")
    sectors = []
    for info in ctx.doors():
        door = info["o"]
        if door.get("type") != "door" or door.get("opens_to") == "out":
            continue
        target = ctx.room_by_id.get(door.get("opens_to"))
        if door.get("opens_to") is None or target is None:
            run.skip("не задано, куда открывается дверь (opens_to)", door["id"])
            continue
        if roles and target.get("role") not in roles:
            continue
        poly = _swing_poly(ctx.model, door) if info["axis"] else None
        if poly is None:
            run.skip("дверь в косой стене: проверка не поддерживается", door["id"])
            continue
        sectors.append((door, target, poly))
        if "items" not in parts:
            continue
        head = door.get("head")
        for oid, rect, room_id in ctx.obstacles(run.p):
            run.checked += 1
            if room_id not in (None, target["id"]):
                continue
            obj = M.get(ctx.model, oid) or {}
            z = obj.get("z")
            if head is not None and isinstance(z, list) and z and z[0] >= head:
                continue
            if _convex_overlap(poly, M.rect_corners(rect), tol):
                run.checked -= 1
                run.hit(door["id"], target["id"], other=oid)
    if "doors" in parts:
        for n, (da, ra, pa) in enumerate(sectors):
            for db, _rb, pb in sectors[n + 1:]:
                run.checked += 1
                if _convex_overlap(pa, pb, tol):
                    run.checked -= 1
                    run.hit(da["id"], ra["id"], other=db["id"])


def t_door_direction(run):
    """Дверь помещения открывается наружу; внутрь — только если за ней хватает глубины."""
    ctx = run.ctx
    levels = _levels(run.p.get("inward_clear"))
    roles = run.applies.get("roles")
    for info in ctx.doors():
        door = info["o"]
        if door.get("type") != "door" or info["axis"] is None:
            continue
        for side, room_id in info["sides"].items():
            room = ctx.room_by_id.get(room_id)
            if room is None or (roles and room.get("role") not in roles) or not ctx.supported(room):
                continue
            if door.get("opens_to") is None:
                run.skip("не задано, куда открывается дверь (opens_to)", door["id"])
                continue
            run.checked += 1
            if door.get("opens_to") != room_id:
                continue
            if not levels:
                run.checked -= 1
                run.hit(door["id"], room_id)
                continue
            free, who = ctx.free(info["rect"], side, room, run.p, skip=info["wall"].get("t", 100))
            if free is None:
                run.skip("не удалось измерить глубину за дверью", door["id"])
                continue
            run.checked -= 1
            run.measure(door["id"], room_id, free, levels, other=who)


def t_passage(run):
    """От входной двери до каждой цели есть путь заданной ширины (сетка, двери проходимы).

    Цели (targets): rooms — помещения (true — дойти до двери, "inside" — войти внутрь),
    kinds — предметы, windows — окна помещений. any: true — достаточно любого пути.
    """
    ctx, p = run.ctx, run.p
    step = p.get("step", STEP)
    if not isinstance(step, (int, float)) or isinstance(step, bool) or step <= 0:
        return run.skip("шаг сетки step должен быть положительным числом")
    levels = {"min": step} if p.get("any") else _levels(p.get("width"))
    if not levels:
        return run.skip("в правиле не задан параметр width (или any: true — «есть хоть какой-то путь»)")
    if not ctx.geometry_ok():
        return run.skip("в модели есть косые стены или контуры: проходы первой версией не проверяются")
    grid = ctx.grid(step, p)
    if not grid.entrances:
        return run.skip("не отмечена входная дверь (entrance: true): путь строить не от чего")
    reach = 3 * step
    sel = p.get("targets") or {"rooms": True}
    targets = []
    if sel.get("rooms"):
        for room in run.rooms():
            inside = sel["rooms"] == "inside"
            targets.append((room["id"], room["id"],
                            lambda k, room=room, inside=inside: grid.room_reached(room, k, inside), "room"))
    if sel.get("kinds"):
        for it, room in run.items(kinds=sel["kinds"]):
            x, y, w, d = it["rect"]
            zone = M.front_zone(it, reach) if sel.get("access") == "front" \
                else [x - reach, y - reach, w + 2 * reach, d + 2 * reach]
            targets.append((it["id"], room["id"],
                            lambda k, zone=zone, room=room: grid.zone_reached(zone, k, None, room), "item"))
    if sel.get("windows"):
        for room in run.rooms():
            for info in ctx.windows_of(room["id"]):
                if info["axis"] is None:
                    continue
                side = next(s for s, rid in info["sides"].items() if rid == room["id"])
                x, y, w, d = info["rect"]
                zone = ctx.side_zone(info, side, reach)
                along = ("x", x, x + w) if info["axis"] == "h" else ("y", y, y + d)
                targets.append((info["id"], room["id"],
                                lambda k, zone=zone, along=along, room=room:
                                grid.zone_reached(zone, k, along, room), "window"))
    top = max(levels.values())
    best = {}
    for k in range(int(math.ceil(top / step - 1e-9)), 0, -1):
        pending = [t for t in targets if t[0] not in best]
        if not pending:
            break
        for obj, _room, test, _kind in pending:
            if test(k):
                best[obj] = k * step
    # Если все предметы помещения упираются в одно и то же узкое место, это одно замечание про помещение.
    shared, done = {}, set()
    if p.get("group_by_room"):
        for obj, room_id, _test, kind in targets:
            if kind == "item":
                shared.setdefault(room_id, []).append(best.get(obj, 0))
    for obj, room_id, _test, kind in targets:
        value = best.get(obj, 0)
        same = shared.get(room_id) if kind == "item" else None
        band, limit = _band(value, levels)
        if band and same and len(same) > 1 and len(set(same)) == 1:
            if room_id not in done:
                done.add(room_id)
                run.hit(room_id, room_id, value, limit, band, "mm", text_key="text_room")
            continue
        run.measure(obj, room_id, value, levels)


# ---------- типы проверок: помещения ----------

def t_room_min(run):
    """Минимальные площадь, ширина, длина, высота и объём помещения по роли."""
    ctx, p = run.ctx, run.p
    soft = p.get("existing") == "warn"
    for room in run.rooms():
        poly = room["polygon"]
        old = soft and ctx.unchanged(room)
        area = M.poly_area(poly) / 1e6
        height = room.get("height") or ctx.meta.get("ceiling_height")
        if "area" in p:
            run.measure(room["id"], room["id"], round(area, 2), _levels(p["area"]), unit="m2", param="area", existing=old)
        if "width" in p:
            run.measure(room["id"], room["id"], _room_width(poly), _levels(p["width"]), param="width", existing=old)
        if "length" in p:
            if len(poly) != 4:
                run.skip("длина считается только для прямоугольного помещения", room["id"])
            else:
                box = M.bbox(poly)
                run.measure(room["id"], room["id"], max(box[2], box[3]), _levels(p["length"]),
                            param="length", existing=old)
        if "height" in p or "volume" in p:
            if not isinstance(height, (int, float)):
                run.skip("нет данных: высота помещения", room["id"])
                continue
            if "height" in p:
                run.measure(room["id"], room["id"], height, _levels(p["height"]), param="height", existing=old)
            if "volume" in p:
                run.measure(room["id"], room["id"], round(area * height / 1000, 2), _levels(p["volume"]),
                            unit="m3", param="volume", existing=old)


def t_room_window(run):
    """У помещения есть окно; отношение площади окон к площади пола не меньше заданного."""
    ctx, p = run.ctx, run.p
    soft = p.get("existing") == "warn"
    ratio = _levels(p.get("ratio"))
    for room in run.rooms():
        windows = ctx.windows_of(room["id"])
        old = soft and ctx.unchanged(room)
        if p.get("presence", True):
            run.checked += 1
            if not windows:
                run.checked -= 1
                run.hit(room["id"], room["id"], value=0, limit=1, existing=old)
                continue
        if ratio and windows:
            glass = 0.0
            for info in windows:
                o = info["o"]
                if not all(isinstance(o.get(k), (int, float)) for k in ("sill", "head")):
                    glass = None
                    break
                glass += o["width"] * (o["head"] - o["sill"])
            if glass is None:
                run.skip("нет данных: низ и верх окна (sill, head)", room["id"])
                continue
            run.measure(room["id"], room["id"], round(glass / M.poly_area(room["polygon"]), 3), ratio,
                        unit="ratio", param="ratio", existing=old)


def t_passthrough(run):
    """Помещение не проходное: через него не лежит единственный путь в другое помещение."""
    ctx = run.ctx
    if not ctx.entrance_rooms():
        return run.skip("не отмечена входная дверь (entrance: true)")
    exempt = set(run.p.get("except_roles") or [])
    everything = ctx.reachable()
    for room in run.rooms():
        run.checked += 1
        if room["id"] in ctx.entrance_rooms():
            continue
        lost = [rid for rid in everything - ctx.reachable(without=room["id"]) - {room["id"]}
                if ctx.room_by_id[rid].get("role") not in exempt]
        if lost:
            run.checked -= 1
            run.hit(room["id"], room["id"], other=sorted(lost)[0])


# ---------- типы проверок: расстояния и количества ----------

def _geoms(run, sel, default_items=False):
    """Объекты по селектору: (id, прямоугольник, {помещения}). Точка — прямоугольник нулевого размера."""
    ctx, out = run.ctx, []
    sel = sel or {}
    if sel.get("kinds") or default_items:
        for it, room in run.items(kinds=sel.get("kinds") or _MISSING):
            out.append((it["id"], it["rect"], {room["id"]}))
    for f in ctx.model.get("fixed", []):
        if f.get("kind") in (sel.get("fixed") or ()) and _fixed_rect(f):
            out.append((f["id"], _fixed_rect(f), {f.get("room")}))
    for pt in M.active(ctx.model.get("points", [])):
        if pt.get("kind") in (sel.get("points") or ()) and isinstance(pt.get("at"), list):
            out.append((pt["id"], [pt["at"][0], pt["at"][1], 0, 0], {pt.get("room")}))
    for info in ctx.openings():
        if info["o"].get("type") in (sel.get("openings") or ()) and info["rect"]:
            out.append((info["id"], info["rect"], set(info["sides"].values()) - {None}))
    return out


def _distance(run, near):
    ctx, p = run.ctx, run.p
    levels = _levels(p.get("distance"))
    if not levels:
        return run.skip("в правиле не задан параметр distance")
    if not p.get("to"):
        return run.skip("в правиле не задано, до чего мерить (to)")
    subjects = _geoms(run, p.get("from"), default_items=not p.get("from"))
    if p.get("from"):
        roles = run.applies.get("roles")
        subjects = [s for s in subjects
                    if not roles or any((ctx.room_by_id.get(r) or {}).get("role") in roles for r in s[2])]
    targets = _geoms(_Run(ctx, {**run.rule, "applies": {}}, run.out), p["to"])
    if not subjects:
        return
    if not targets and near:
        return run.skip(f"в модели нет объектов, до которых мерить: {json.dumps(p['to'], ensure_ascii=False)}")
    whole_flat = p.get("scope") == "flat"
    for sid, srect, srooms in subjects:
        best, who = None, None
        for tid, trect, trooms in targets:
            if tid == sid or (not whole_flat and not (srooms & trooms)):
                continue
            dist = M.rect_gap(srect, trect)
            if best is None or dist < best:
                best, who = dist, tid
        room_id = next(iter(srooms), None)
        if best is None:
            if near:
                run.hit(sid, room_id, value=None, limit=levels.get("min", levels.get("recommended")),
                        band="min" if "min" in levels else "recommended", unit="mm")
            continue
        run.measure(sid, room_id, best, levels, at_least=not near, other=who)


def t_near(run):
    """Предмет стоит не дальше заданного расстояния от другого объекта."""
    _distance(run, near=True)


def t_distance(run):
    """Между предметом и другим объектом выдержано расстояние не меньше заданного."""
    _distance(run, near=False)


def _front_center(item):
    x, y, w, d = item["rect"]
    return {"N": (x + w / 2, y), "S": (x + w / 2, y + d), "W": (x, y + d / 2), "E": (x + w, y + d / 2)}[item.get("front", "S")]


def t_triangle(run):
    """Рабочий треугольник: длины сторон и их сумма между тремя видами предметов в одном помещении."""
    p = run.p
    kinds = p.get("kinds") or []
    if len(kinds) != 3:
        return run.skip("в правиле должны быть заданы три вида предметов (kinds)")
    pairs = run.items(kinds=kinds)
    for room in run.rooms():
        found = {k: [it for it, r in pairs if r["id"] == room["id"] and it.get("kind") == k] for k in kinds}
        if not any(found.values()):
            continue
        missing = [k for k in kinds if not found[k]]
        if missing:
            run.skip("в помещении нет предметов: " + ", ".join(missing), room["id"])
            continue
        best = None
        for a in found[kinds[0]]:
            for b in found[kinds[1]]:
                for c in found[kinds[2]]:
                    pts = [_front_center(i) for i in (a, b, c)]
                    sides = [math.dist(pts[0], pts[1]), math.dist(pts[1], pts[2]), math.dist(pts[0], pts[2])]
                    if best is None or sum(sides) < sum(best):
                        best = sides
        if "side" in p:
            run.measure(room["id"], room["id"], min(best), _levels(p["side"]), param="side")
        if "side_max" in p:
            run.measure(room["id"], room["id"], max(best), _levels(p["side_max"]), at_least=False, param="side_max")
        if "sum_max" in p:
            run.measure(room["id"], room["id"], sum(best), _levels(p["sum_max"]), at_least=False, param="sum_max")


def _count_in(run, room):
    ctx, p, n = run.ctx, run.p, 0
    rid = room["id"] if room else None
    kinds = p.get("kinds") or run.applies.get("kinds")
    if kinds:
        n += sum(1 for it in ctx.items if it.get("kind") in kinds and rid in (None, it.get("room")))
    if p.get("fixed"):
        n += sum(1 for f in ctx.model.get("fixed", []) if f.get("kind") in p["fixed"] and rid in (None, f.get("room")))
    if p.get("points"):
        n += sum(1 for pt in M.active(ctx.model.get("points", []))
                 if pt.get("kind") in p["points"] and rid in (None, pt.get("room")))
    if p.get("rooms") and room is None:
        n += sum(1 for r in ctx.rooms if r.get("role") in p["rooms"])
    return n


def t_count(run):
    """Число объектов в помещении или в квартире не меньше и не больше заданного."""
    p = run.p
    if not any(k in p for k in ("at_least", "at_most")):
        return run.skip("в правиле не задано ни at_least, ни at_most")
    if p.get("unknown_if_none") and _count_in(run, None) == 0:
        return run.skip("в модели нет ни одного такого объекта: похоже, они не нанесены на план")
    units = [None] if p.get("scope") == "flat" else run.rooms()
    for room in units:
        n = _count_in(run, room)
        obj = room["id"] if room else "flat"
        if "at_least" in p:
            run.measure(obj, room["id"] if room else None, n, _levels(p["at_least"]), unit="count", param="at_least")
        if "at_most" in p:
            run.measure(obj, room["id"] if room else None, n, _levels(p["at_most"]), at_least=False,
                        unit="count", param="at_most")


def _seats(run, table, room):
    """Число мест за столом: по сторонам, от которых до стены или мебели хватает места для стула."""
    p = run.p
    seat, clear = p.get("seat_width"), p.get("side_clear")
    x, y, w, d = table["rect"]
    seats = 0
    for side, length in (("N", w), ("S", w), ("W", d), ("E", d)):
        free, _ = run.ctx.free(table["rect"], side, room, p, exclude=(table["id"],))
        if free is not None and free >= clear - EPS:
            seats += int(length // seat)
    return seats


def t_capacity(run):
    """Количественная норма: фронт хранения, места за столом, площадь хранения — на человека или на квартиру."""
    ctx, p = run.ctx, run.p
    need = _levels(p.get("need"))
    measure = p.get("measure")
    if not need or measure not in ("front_length", "seats", "area", "count"):
        return run.skip("в правиле не заданы need и measure (front_length, seats, area, count)")
    factor = 1
    if p.get("per") == "person":
        factor = ctx.persons()
        if factor is None:
            return run.skip("нет brief.json рядом с моделью или в нём нет состава семьи: число жильцов неизвестно")
    pairs = run.items(kinds=p.get("kinds") or _MISSING)
    if measure == "front_length":
        value, unit = sum(M.item_width(it) for it, _ in pairs), "mm"
    elif measure == "seats":
        if not all(isinstance(p.get(k), (int, float)) and p.get(k) > 0 for k in ("seat_width", "side_clear")):
            return run.skip("в правиле не заданы seat_width и side_clear")
        value, unit = sum(_seats(run, it, room) for it, room in pairs), "count"
    elif measure == "area":
        value = sum(it["rect"][2] * it["rect"][3] for it, _ in pairs) / 1e6
        value += sum(M.poly_area(r["polygon"]) for r in ctx.rooms if r.get("role") in (p.get("rooms") or ())) / 1e6
        value, unit = round(value, 2), "m2"
    else:
        value, unit = len(pairs), "count"
    run.measure("flat", None, value, {k: v * factor for k, v in need.items()}, unit=unit)


def t_placement(run):
    """Предмет или неизменяемый объект стоит в помещении разрешённой роли."""
    ctx, p = run.ctx, run.p
    allowed, forbidden = p.get("allowed_roles"), p.get("forbidden_roles")
    if not allowed and not forbidden:
        return run.skip("в правиле не заданы allowed_roles или forbidden_roles")
    subjects = [(f["id"], ctx.room_by_id.get(f.get("room")))
                for f in ctx.model.get("fixed", []) if f.get("kind") in (p.get("fixed") or ())]
    if not p.get("fixed"):
        subjects = [(it["id"], room) for it, room in run.items()]
    for obj, room in subjects:
        if room is None:
            run.skip("помещение объекта не найдено", obj)
            continue
        run.checked += 1
        role = room.get("role")
        if (allowed and role not in allowed) or (forbidden and role in forbidden):
            run.checked -= 1
            run.hit(obj, room["id"])


def t_attr(run):
    """Свойство объекта в заданных пределах: размер, высота установки, запрещённое значение."""
    ctx, p = run.ctx, run.p
    what = p.get("what", "items")
    kinds = p.get("kinds") or run.applies.get("kinds")
    roles = run.applies.get("roles")
    where = run.applies.get("where") or {}
    objs = []
    if what == "items":
        objs = [(it, room["id"], lambda name, it=it: _item_attr(it, name)) for it, room in run.items()]
    elif what == "rooms":
        def room_attr(name, room=None):
            if name == "height":
                return room.get("height") or ctx.meta.get("ceiling_height")
            if name == "area_m2":
                return round(M.poly_area(room["polygon"]) / 1e6, 2)
            return _path(room, name)
        objs = [(r, r["id"], lambda name, r=r: room_attr(name, r)) for r in run.rooms()]
    elif what == "points":
        for pt in M.active(ctx.model.get("points", [])):
            room = ctx.room_by_id.get(pt.get("room")) or {}
            if (kinds and pt.get("kind") not in kinds) or (roles and room.get("role") not in roles):
                continue
            objs.append((pt, pt.get("room"), lambda name, pt=pt: _path(pt, name)))
    elif what == "openings":
        for info in ctx.openings():
            o = info["o"]
            if p.get("types") and o.get("type") not in p["types"]:
                continue
            rooms = [ctx.room_by_id[r] for r in info["sides"].values() if r in ctx.room_by_id]
            if roles and not any(r.get("role") in roles for r in rooms):
                continue
            objs.append((o, rooms[0]["id"] if rooms else None, lambda name, o=o: _path(o, name)))
    else:
        return run.skip(f"неизвестный вид объектов what: {what}")
    checks = p.get("checks") or [p]
    for obj, room_id, getter in objs:
        if any(obj.get(k) != v for k, v in where.items()):
            continue
        for c in checks:
            name = c.get("attr")
            if not name:
                run.skip("в правиле не задано свойство attr")
                continue
            value = getter(name)
            if value is None:
                if not c.get("optional"):
                    run.skip(f"нет данных: {name}", obj.get("id"))
                continue
            if "forbidden" in c or "allowed" in c:
                run.checked += 1
                if value in (c.get("forbidden") or ()) or ("allowed" in c and value not in c["allowed"]):
                    run.checked -= 1
                    run.hit(obj["id"], room_id, param=name)
                continue
            if not isinstance(value, (int, float)):
                run.skip(f"свойство {name} не число", obj.get("id"))
                continue
            unit = c.get("unit", "mm")
            if "at_least" in c:
                run.measure(obj["id"], room_id, value, _levels(c["at_least"]), unit=unit, param=name)
            if "at_most" in c:
                run.measure(obj["id"], room_id, value, _levels(c["at_most"]), at_least=False, unit=unit, param=name)


# ---------- типы проверок: сравнение с базой и правовые предикаты ----------

def _base_rooms(run, sel):
    """Помещения базы по селектору {"roles": [...], "wet_original": bool}. None — данных в базе нет."""
    base = run.ctx.base
    rooms = [r for r in base.get("rooms", []) if _valid_poly(r)]
    if "wet_original" in sel:
        if not any("wet_original" in r for r in rooms):
            run.skip("в базе не отмечены исходные мокрые зоны (wet_original)")
            return None
        rooms = [r for r in rooms if bool(r.get("wet_original")) == bool(sel["wet_original"])]
    if sel.get("roles"):
        rooms = [r for r in rooms if r.get("role") in sel["roles"]]
    out = []
    for r in rooms:
        if not _rectilinear(r["polygon"]):
            run.skip("контур помещения базы с косыми сторонами: наложение не проверяется", r.get("id"))
            continue
        out.append(r)
    return out


def t_overlay(run):
    """Помещение или предмет варианта накладывается на помещения базы заданного вида (план этажом ниже)."""
    ctx, p = run.ctx, run.p
    if ctx.base is None:
        return run.skip("нет базы для сравнения: передайте --against или проверьте meta.base")
    under = _base_rooms(run, p.get("over") or {})
    if under is None:
        return
    tol = p.get("tolerance", TOL)
    if p.get("kinds") or run.applies.get("kinds"):
        subjects = [(it["id"], room["id"], [it["rect"]]) for it, room in run.items(kinds=p.get("kinds") or _MISSING)]
    else:
        subjects = [(r["id"], r["id"], _poly_rects(r["polygon"])) for r in run.rooms()]
    for obj, room_id, rects in subjects:
        run.checked += 1
        worst, where = 0.0, None
        for b in under:
            if b.get("id") == obj and p.get("skip_same", False):
                continue
            area = _overlap_area(rects, _poly_rects(b["polygon"]), tol)
            if area > worst:
                worst, where = area, b.get("id")
        if worst > 0:
            run.checked -= 1
            run.hit(obj, room_id, value=round(worst / 1e6, 2), limit=0, unit="m2", other=where)


def t_connection(run):
    """Помещения двух групп ролей соединены проёмом недопустимого вида или слиты в одно."""
    ctx, p = run.ctx, run.p
    a_roles = set((p.get("a") or {}).get("roles") or [])
    b_roles = set((p.get("b") or {}).get("roles") or [])
    via = set(p.get("via") or ["opening"])
    for room in ctx.rooms:
        run.checked += 1
        if room.get("role") in (p.get("merged_roles") or ()):
            run.checked -= 1
            run.hit(room["id"], room["id"])
    for ra, rb, kind, oid in ctx.graph():
        run.checked += 1
        ra, rb = ctx.room_by_id.get(ra), ctx.room_by_id.get(rb)
        if ra is None or rb is None or kind not in via:
            continue
        for first, second in ((ra, rb), (rb, ra)):
            if first.get("role") in a_roles and second.get("role") in b_roles:
                run.checked -= 1
                run.hit(oid or first["id"], first["id"], other=second["id"])
                break


def t_room_changed(run):
    """Контур или роль помещения отличаются от базы (перенос границ мокрых зон и кухни)."""
    ctx = run.ctx
    if ctx.base is None:
        return run.skip("нет базы для сравнения: передайте --against или проверьте meta.base")
    roles = run.applies.get("roles")
    seen = set()
    for room in run.rooms():
        seen.add(room["id"])
        run.checked += 1
        old = ctx.base_room(room["id"])
        if old is None or not _valid_poly(old) or not _same_poly(old["polygon"], room["polygon"]) \
                or (run.p.get("role", True) and old.get("role") != room.get("role")):
            run.checked -= 1
            run.hit(room["id"], room["id"])
    for old in ctx.base.get("rooms", []):
        if (not roles or old.get("role") in roles) and old.get("id") not in seen:
            cur = ctx.room_by_id.get(old.get("id"))
            if cur is None or cur.get("role") != old.get("role"):
                run.hit(old.get("id"), old.get("id"))


def _wall_geom(wall):
    return (tuple(wall.get("a", ())), tuple(wall.get("b", ())), wall.get("t"), wall.get("layer"))


def t_bearing_wall(run):
    """Несущая стена снесена или изменена."""
    ctx = run.ctx
    for wall in ctx.walls.values():
        if wall.get("layer") == "bearing":
            run.checked += 1
            if wall.get("status") == "demolish":
                run.checked -= 1
                run.hit(wall["id"])
    if ctx.base is None:
        return run.skip("нет базы для сравнения: изменение геометрии несущих стен не проверено")
    for old in ctx.base.get("walls", []):
        if old.get("layer") != "bearing":
            continue
        cur = ctx.walls.get(old.get("id"))
        if cur is None or _wall_geom(cur) != _wall_geom(old):
            run.hit(old.get("id"))


def t_bearing_opening(run):
    """Новый, изменённый или заложенный проём в несущей стене."""
    ctx = run.ctx
    change = set(run.p.get("change") or ["new", "resized"])
    types = set(run.p.get("types") or ["door", "opening"])
    old_by_id = {o.get("id"): o for o in ctx.base.get("openings", [])} if ctx.base is not None else None
    if old_by_id is None:
        run.skip("нет базы для сравнения: учитываются только проёмы со status new и demolish")
    seen = set()
    for o in ctx.model.get("openings", []):
        wall = ctx.walls.get(o.get("wall"))
        if wall is None or wall.get("layer") != "bearing" or o.get("type") not in types:
            continue
        seen.add(o.get("id"))
        run.checked += 1
        old = old_by_id.get(o.get("id")) if old_by_id is not None else None
        closed = o.get("status") == "demolish"
        new = not closed and (o.get("status") == "new" or (old_by_id is not None and old is None))
        resized = bool(old) and not closed and not new and \
            (old.get("offset"), old.get("width"), old.get("wall")) != (o.get("offset"), o.get("width"), o.get("wall"))
        if ("new" in change and new) or ("resized" in change and resized) or ("closed" in change and closed):
            run.checked -= 1
            run.hit(o["id"], other=wall["id"])
    if old_by_id is not None and "closed" in change:
        base_walls = {w.get("id"): w for w in ctx.base.get("walls", [])}
        for oid, old in old_by_id.items():
            wall = base_walls.get(old.get("wall")) or {}
            if oid not in seen and wall.get("layer") == "bearing" and old.get("type") in types \
                    and old.get("status") != "demolish":
                run.hit(oid, other=wall.get("id"))


def t_fixed_changed(run):
    """Неизменяемый объект базы (стояк, вентканал, колонна) перенесён, изменён или убран."""
    ctx = run.ctx
    if ctx.base is None:
        return run.skip("нет базы для сравнения: передайте --against или проверьте meta.base")
    kinds = run.p.get("kinds") or []
    cur = {f.get("id"): f for f in ctx.model.get("fixed", [])}
    for old in ctx.base.get("fixed", []):
        if old.get("kind") not in kinds:
            continue
        run.checked += 1
        now = cur.get(old.get("id"))
        if now is None or now.get("at") != old.get("at") or now.get("size") != old.get("size") \
                or now.get("kind") != old.get("kind"):
            run.checked -= 1
            run.hit(old.get("id"), old.get("room"))


def t_walls_changed(run):
    """Стены заданного слоя сносятся или возводятся; по желанию — проёмы в них."""
    ctx, p = run.ctx, run.p
    layer = p.get("layer", "partition")
    statuses = set(p.get("status") or ["demolish", "new"])
    materials = p.get("materials")
    old_ids = {w.get("id") for w in ctx.base.get("walls", [])} if ctx.base is not None else None
    for wall in ctx.walls.values():
        if wall.get("layer") != layer:
            continue
        run.checked += 1
        status = wall.get("status", "existing")
        if status == "existing" and old_ids is not None and wall["id"] not in old_ids:
            status = "new"
        if status in statuses and (not materials or wall.get("material") in materials):
            run.checked -= 1
            run.hit(wall["id"], value=M.wall_len(wall), unit="mm")
    if p.get("openings"):
        for o in ctx.model.get("openings", []):
            wall = ctx.walls.get(o.get("wall")) or {}
            if wall.get("layer") == layer and wall.get("status", "existing") == "existing" \
                    and o.get("type") in ("door", "opening") and o.get("status") in statuses:
                run.hit(o["id"], other=wall.get("id"))


def t_items_changed(run):
    """Предметы заданных видов появились или переставлены относительно базы (перенос сантехники)."""
    ctx = run.ctx
    if ctx.base is None:
        return run.skip("нет базы для сравнения: передайте --against или проверьте meta.base")
    kinds = run.p.get("kinds") or run.applies.get("kinds") or []
    old = {i.get("id"): i for i in M.active(ctx.base.get("items", [])) if i.get("kind") in kinds}
    if not old:
        return run.skip("в базе нет предметов этих видов: перенос определить нельзя")
    for it, room in run.items(kinds=kinds):
        run.checked += 1
        before = old.get(it["id"])
        if before is None or before.get("rect") != it.get("rect"):
            run.checked -= 1
            run.hit(it["id"], room["id"])


TYPES = {
    "inside": t_inside, "overlap": t_overlap, "front_clear": t_front_clear, "side_clear": t_side_clear,
    "door_swing": t_door_swing, "door_direction": t_door_direction, "passage": t_passage,
    "room_min": t_room_min, "room_window": t_room_window, "passthrough": t_passthrough,
    "near": t_near, "distance": t_distance, "triangle": t_triangle,
    "count": t_count, "capacity": t_capacity, "placement": t_placement, "attr": t_attr,
    "overlay": t_overlay, "connection": t_connection, "room_changed": t_room_changed,
    "bearing_wall": t_bearing_wall, "bearing_opening": t_bearing_opening,
    "fixed_changed": t_fixed_changed, "walls_changed": t_walls_changed, "items_changed": t_items_changed,
}


# ---------- метрики варианта ----------

def metrics(model: dict) -> dict:
    """Сводные метрики варианта: коридоры, хранение, изолированные комнаты, демонтаж и монтаж перегородок."""
    ctx = _Ctx(model, None, None, None)
    areas = {r["id"]: M.poly_area(r["polygon"]) / 1e6 for r in ctx.rooms if r.get("role") != "balcony"}
    total = sum(areas.values())
    halls = sum(a for rid, a in areas.items() if ctx.room_by_id[rid].get("role") in HALLWAY_ROLES)
    storage = sum(M.item_width(i) for i in ctx.items if i.get("kind") in STORAGE_KINDS)
    isolated = 0
    if ctx.geometry_ok():
        everything = ctx.reachable() if ctx.entrance_rooms() else set()
        for room in ctx.rooms:
            if room.get("role") not in M.LIVING_ROLES or room.get("role") == "kitchen_living":
                continue
            links = [kind for a, b, kind, _ in ctx.graph() if room["id"] in (a, b)]
            through = bool(everything - ctx.reachable(without=room["id"]) - {room["id"]}) if everything else False
            if links and all(kind == "door" for kind in links) and not through:
                isolated += 1
    else:
        isolated = None
    out = {"area_m2": round(total, 1),
           "corridor_share": round(halls / total, 3) if total else None,
           "storage_front_m": round(storage / 1000, 2),
           "isolated_rooms": isolated,
           "living_rooms": sum(1 for r in ctx.rooms if r.get("role") in M.LIVING_ROLES)}
    for status, name in (("demolish", "demolish"), ("new", "new")):
        length = area = 0.0
        for wall in model.get("walls", []):
            if wall.get("layer") != "partition" or wall.get("status") != status:
                continue
            h = M.wall_height(model, wall)
            holes = sum(o.get("width", 0) * ((o.get("head") or 0) - (o.get("sill") or 0))
                        for o in model.get("openings", []) if o.get("wall") == wall.get("id")
                        and (status == "demolish" or o.get("status") != "demolish"))
            length += M.wall_len(wall)
            area += max(M.wall_len(wall) * h - holes, 0)
        out[f"{name}_m"] = round(length / 1000, 2)
        out[f"{name}_m2"] = round(area / 1e6, 2)
    return out


# ---------- прогон ----------

def rules_of(pack) -> list[dict]:
    """Все правила пакета: эргономика и нормы (rules) плюс правовые (legal). Одинаковый id — берётся последний."""
    by_id, order = {}, []
    for part in ("rules", "legal"):
        for rule in (pack.part(part).get("rules") or []) if pack else []:
            if not isinstance(rule, dict):
                continue
            rid = rule.get("id")
            if rid not in by_id:
                order.append(rid)
            by_id[rid] = rule
    return [by_id[r] for r in order]


def find_rule(pack, rule_id):
    return next((r for r in rules_of(pack) if r.get("id") == rule_id), None)


def load_brief(project_dir):
    """brief.json рядом с моделью или None."""
    if project_dir is None:
        return None
    path = Path(project_dir) / "brief.json"
    if not path.exists():
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def check(model: dict, pack=None, base: dict | None = None, brief: dict | None = None,
          only: str | None = None) -> dict:
    """Прогоняет правила пакета по модели.

    base — план «как есть» для сравнений (у самой базы передайте её же);
    brief — содержимое brief.json (число жильцов); only — оставить правила одной severity.
    Возвращает issues, approval_level, waived, not_run, notices, metrics, summary.
    """
    pack = pack or P.for_model(model)
    out = {"issues": [], "approval_level": 0, "waived": [], "not_run": [], "notices": []}
    ctx = _Ctx(model, pack, base, brief)
    rules = rules_of(pack)
    stats = {"total": 0, "run": 0, "idle": 0, "inactive": 0, "not_run": 0}
    for rule in rules:
        rid = rule.get("id")
        if rule.get("enabled") is False or (only and rule.get("severity") != only):
            continue
        stats["total"] += 1
        if not rid or rule.get("severity") not in SEVERITIES:
            out["not_run"].append({"rule": rid, "id": None,
                                   "reason": "у правила нет id или неизвестная severity (law, safety, comfort)"})
            stats["not_run"] += 1
            continue
        handler = TYPES.get(rule.get("type"))
        if handler is None:
            out["not_run"].append({"rule": rid, "id": None, "reason": f"неизвестный тип правила: {rule.get('type')}"})
            stats["not_run"] += 1
            continue
        active, missing = True, None
        for path, want in ((rule.get("applies") or {}).get("when") or {}).items():
            verdict = _match(ctx.facts().get(path, _MISSING), want)
            if verdict is None:
                missing = path
                break
            if verdict is False:
                active = False
                break
        if missing:
            out["not_run"].append({"rule": rid, "id": None, "reason": f"нет данных: {missing}"})
            stats["not_run"] += 1
            continue
        if not active:
            stats["inactive"] += 1
            continue
        run = _Run(ctx, rule, out)
        try:
            handler(run)
        except Exception as exc:  # проверка не должна молча пропасть
            run.skip(f"ошибка проверки: {type(exc).__name__}: {exc}")
        if run.checked:
            stats["run"] += 1
        elif run.skipped:
            stats["not_run"] += 1
        else:
            stats["idle"] += 1
    if not rules:
        out["not_run"].append({"rule": None, "id": None,
                               "reason": f"в пакете {getattr(pack, 'code', '?')} нет правил (части rules и legal)"})
    out["issues"].sort(key=lambda i: (i["level"] != "fail", SEVERITIES.index(i["severity"]), i["rule"], str(i["id"])))
    approvals = [e for e in out["issues"] + out["waived"] + out["notices"] if isinstance(e.get("approval"), int)]
    out["approval_level"] = max((e["approval"] for e in approvals), default=0)
    top = [e for e in approvals if e["approval"] == out["approval_level"]] if out["approval_level"] else []
    out["approval_basis"] = sorted({f"{e['rule']}:{e['id']}" for e in top})
    out["approval_unverified"] = bool(top) and all(e.get("unverified") for e in top)
    out["metrics"] = metrics(model)
    out["summary"] = {"fail": sum(1 for i in out["issues"] if i["level"] == "fail"),
                      "warn": sum(1 for i in out["issues"] if i["level"] == "warn"),
                      "waived": len(out["waived"]),
                      "waived_fail": sum(1 for i in out["waived"] if i["level"] == "fail"),
                      "not_run": len(out["not_run"]), "notices": len(out["notices"]), "rules": stats}
    out["model"] = {"variant": ctx.meta.get("variant"), "revision": ctx.meta.get("revision"),
                    "thesis": ctx.meta.get("thesis", ""), "sha": M.sha(model),
                    "pack": getattr(pack, "code", None), "region": getattr(pack, "region", None),
                    "persons": ctx.persons(), "only": only}
    return out


def check_file(model_path, project=None, against=None, only=None) -> dict:
    """Прогон по файлу модели: сам находит пакет, базу и бриф. База у плана «как есть» — он сам."""
    model_path = Path(model_path)
    model = M.load(model_path)
    base = None
    if against:
        base = M.load(against)
    else:
        name = model["meta"].get("base")
        if name and project and (Path(project) / name).exists():
            base = M.load(Path(project) / name)
        elif not name:
            base = model
    return check(model, P.for_model(model), base=base, brief=load_brief(project or model_path.parent), only=only)


# ---------- сравнение двух прогонов ----------

def _key(entry) -> str:
    return entry.get("key") or f"{entry.get('rule')}:{entry.get('id')}"


def diff(before: dict, after: dict) -> dict:
    """Что изменилось между двумя прогонами: исправлено, появилось, сменило уровень."""
    old = {_key(i): i for i in before.get("issues", [])}
    new = {_key(i): i for i in after.get("issues", [])}
    changed = [{"key": k, "before": old[k], "after": new[k]} for k in new
               if k in old and (old[k].get("level"), old[k].get("value")) != (new[k].get("level"), new[k].get("value"))]
    m_old, m_new = before.get("metrics") or {}, after.get("metrics") or {}
    return {"fixed": [old[k] for k in old if k not in new],
            "new": [new[k] for k in new if k not in old],
            "changed": changed,
            "approval": {"before": before.get("approval_level", 0), "after": after.get("approval_level", 0)},
            "metrics": {k: {"before": m_old.get(k), "after": m_new.get(k)}
                        for k in sorted(set(m_old) | set(m_new)) if m_old.get(k) != m_new.get(k)},
            "not_run": {"before": len(before.get("not_run", [])), "after": len(after.get("not_run", []))}}
