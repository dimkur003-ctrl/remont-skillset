"""Отрисовка листов альбома в SVG без сторонних пакетов.

Все листы — один и тот же план с разными фильтрами и легендой. Единицы SVG —
миллиметры бумаги: лист A3 имеет viewBox 0 0 420 297. Модель переводится в бумагу
делением на масштаб. Всё, что зависит от страны (названия листов, формат, штамп,
условные знаки, тексты примечаний), читается из части пакета docs.json; если её
нет, лист строится с ключами вместо подписей и нейтральными знаками.

Главные функции:
  available(model, pack)            какие листы-планы выпускаются и почему пропущены условные
  render(model, pack, kind, ...)    один лист: {"svg": ..., "title": ..., "warnings": [...]}
  Canvas, table                     страница с рамкой и штампом и таблица — для album.py
"""
from __future__ import annotations

import datetime
import math
import re
from xml.sax.saxutils import escape

from . import model as M

PLAN_KINDS = ("survey", "demolition", "construction", "furniture", "doors", "plumbing", "sockets",
              "lighting", "switches", "floor_heating", "floors", "ceilings", "wall_finish")
TABLE_KINDS = ("t_rooms", "t_doors", "t_items", "t_finishes")
DEFAULT_ORDER = ("cover",) + PLAN_KINDS + TABLE_KINDS
CONDITIONAL = ("demolition", "construction", "floor_heating")

PAPERS = {"A4": (297.0, 210.0), "A3": (420.0, 297.0), "A2": (594.0, 420.0),
          "Letter": (279.4, 215.9), "Legal": (355.6, 215.9), "Tabloid": (431.8, 279.4)}
DEFAULT_SCALES = (20, 25, 40, 50, 75, 100, 150, 200)
DEFAULT_COLORS = {
    "ink": "#1c1c1c", "bearing": "#4d4d4d", "partition": "#c4c4c4", "demolish": "#d62828",
    "new": "#1f8a4c", "infill": "#1f8a4c", "dim": "#333333", "ghost": "#b5b5b5", "accent": "#b3261e",
    "link": "#6a3fb5", "heating": "#d1495b", "riser_water": "#1f6fd1", "riser_drain": "#6b4a2b",
    "radiator": "#b3261e", "panel": "#d62828", "vent": "#555555", "unconfirmed": "#e07b00",
    "palette": ["#e9c46a", "#8ecae6", "#b7e4c7", "#f4a261", "#cdb4db", "#ffb4a2", "#a3b18a", "#90e0ef"],
    "lines": ["#e76f51", "#2a9d8f", "#8338ec", "#e09f3e", "#3a86ff", "#d62828", "#588157", "#b5179e"],
}
DEFAULT_SYMBOLS = {
    "socket": {"shape": "socket_arc"}, "socket_power": {"shape": "socket_arc", "fill": True},
    "switch": {"shape": "switch_tick"}, "light_ceiling": {"shape": "light_cross"},
    "light_wall": {"shape": "light_half"}, "light_strip": {"shape": "strip"},
    "water_cold": {"shape": "disc", "color": "#1f6fd1"}, "water_hot": {"shape": "disc", "color": "#d62828"},
    "drain": {"shape": "ring", "color": "#6b4a2b"}, "gas": {"shape": "diamond", "fill": True},
    "vent_out": {"shape": "square_x"}, "data": {"shape": "triangle", "fill": True},
    "tv": {"shape": "square"}, "ac_indoor": {"shape": "square"}, "ac_outdoor": {"shape": "square_x"},
    "floor_heating_sensor": {"shape": "ring"}, "thermostat": {"shape": "diamond"},
}
DEFAULT_STAMP_ROWS = [["project"], ["sheet_title"], ["code", "sheet_no", "sheets_total", "scale"],
                      ["variant", "revision", "date"]]

SOCKET_KINDS = ("socket", "socket_power", "data", "tv", "ac_indoor", "ac_outdoor", "thermostat")
LIGHT_KINDS = ("light_ceiling", "light_wall", "light_strip")
WATER_KINDS = ("water_cold", "water_hot", "drain", "gas", "vent_out")
HEATING_KINDS = ("thermostat", "floor_heating_sensor")
FREE_KINDS = ("light_ceiling", "floor_heating_sensor")
WET_ITEMS = ("sink_kitchen", "dishwasher", "washer", "dryer", "toilet", "bidet", "sink_bath",
             "bathtub", "shower", "towel_rail", "boiler")
FIXED_SIZE = {"riser_drain": (110, 110), "riser_water": (50, 50), "vent": (300, 300),
              "gas_inlet": (40, 40), "radiator": (800, 100), "panel": (300, 120), "column": (400, 400)}
UNCONFIRMED = ("assumed", "unknown")

_Q = {'"': "&quot;"}


# ---------- мелкие помощники SVG ----------

def _f(v) -> str:
    if isinstance(v, float):
        s = f"{v:.2f}".rstrip("0").rstrip(".")
        return "0" if s in ("", "-0") else s
    return str(v)


def _tag(name, text=None, **a) -> str:
    parts = [name]
    for k, v in a.items():
        if v is None:
            continue
        key = "class" if k == "cls" else k.replace("_", "-")
        parts.append(f'{key}="{escape(_f(v), _Q)}"')
    head = " ".join(parts)
    if text is None:
        return f"<{head}/>"
    return f"<{head}>{escape(str(text))}</{name}>"


def _g(items, **a) -> str:
    head = _tag("g", "", **a)
    return head[:-4] + "".join(items) + "</g>"


def _txt(x, y, s, size, anchor="middle", bold=False, fill=None, rot=None, halo=False) -> str:
    """Текст с вертикальным центром в y."""
    a = {"x": float(x), "y": float(y) + size * 0.35, "font_size": float(size)}
    if anchor != "start":
        a["text_anchor"] = anchor
    if bold:
        a["font_weight"] = "bold"
    if fill:
        a["fill"] = fill
    if halo:
        a["cls"] = "halo"
    if rot:
        a["transform"] = f"rotate({_f(float(rot))} {_f(float(x))} {_f(float(y))})"
    return _tag("text", s, **a)


def _line(x1, y1, x2, y2, **a) -> str:
    return _tag("line", x1=float(x1), y1=float(y1), x2=float(x2), y2=float(y2), **a)


def _rect(x, y, w, h, **a) -> str:
    return _tag("rect", x=float(x), y=float(y), width=float(max(w, 0)), height=float(max(h, 0)), **a)


def _tw(s, size) -> float:
    """Оценка ширины строки без метрик шрифта (гротеск вроде Arial)."""
    w = 0.0
    for ch in str(s):
        if ch in " .,:;'|!il()[]":
            w += 0.3
        elif ch.isdigit():
            w += 0.56
        elif ch in "мшщжюыфМШЩЖЮЫФmwMW@%":
            w += 0.86
        elif ch.isupper():
            w += 0.69
        else:
            w += 0.55
    return w * size


def _wrap(text, size, width) -> list:
    lines, cur = [], ""
    for word in str(text).split():
        trial = f"{cur} {word}".strip()
        if cur and _tw(trial, size) > width:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def _clip_text(text, size, width) -> str:
    text = str(text)
    if _tw(text, size) <= width:
        return text
    while len(text) > 1 and _tw(text + "…", size) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def _mix(color, t) -> str:
    """Осветляет цвет #rrggbb: t = 0 — исходный, 1 — белый."""
    try:
        r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    except (ValueError, TypeError, IndexError):
        return "#eeeeee"
    return "#" + "".join(f"{int(v + (255 - v) * t):02x}" for v in (r, g, b))


def _nat(obj_id):
    m = re.match(r"([^\d]*)(\d+)", str(obj_id))
    return (m.group(1), int(m.group(2))) if m else (str(obj_id), 0)


def _status(obj) -> str:
    return obj.get("status", obj.get("state", "existing"))


# ---------- пакет ----------

class Docs:
    """Доступ к части пакета docs.json с запасными значениями."""

    def __init__(self, pack):
        self.pack = pack
        self.d = pack.part("docs") or {}
        self.manifest = pack.part("manifest") or {}

    def get(self, path, default=None):
        cur = self.d
        for key in path.split("."):
            if not isinstance(cur, dict) or key not in cur:
                return default
            cur = cur[key]
        return cur

    def t(self, path, default=None) -> str:
        value = self.get(path)
        if isinstance(value, str):
            return value
        return default if default is not None else path.rsplit(".", 1)[-1]

    def fmt(self, path, default, **kw) -> str:
        pattern = self.get(path)
        if not isinstance(pattern, str):
            pattern = default
        try:
            return pattern.format(**kw)
        except (KeyError, IndexError, ValueError):
            return default.format(**kw)

    def paper(self):
        p = self.get("paper") or {}
        name = p.get("name") or self.manifest.get("paper") or "A3"
        w, h = PAPERS.get(name, PAPERS["A3"])
        margins = {"left": 10, "top": 10, "right": 10, "bottom": 10}
        margins.update(p.get("margins") or {})
        return name, float(p.get("w", w)), float(p.get("h", h)), margins

    def color(self, name) -> str:
        value = self.get(f"colors.{name}")
        return value if isinstance(value, str) else DEFAULT_COLORS.get(name, "#1c1c1c")

    def palette(self, name="palette") -> list:
        value = self.get(f"colors.{name}")
        return value if isinstance(value, list) and value else DEFAULT_COLORS[name]

    def num(self, value, digits=2) -> str:
        return f"{float(value):.{digits}f}".replace(".", str(self.get("format.decimal", ".")))

    def area(self, m2) -> str:
        unit = self.pack.term("units", "m2", "m²")
        return self.fmt("format.area", "{v} " + unit, v=self.num(m2))

    def mark(self, key, default, **kw) -> str:
        return self.fmt(f"marks.{key}", default, **kw)

    def sheet(self, kind) -> dict:
        value = self.get(f"sheets.{kind}")
        return value if isinstance(value, dict) else {}

    def title(self, kind) -> str:
        return self.sheet(kind).get("title") or kind

    def code(self, kind) -> str:
        return self.sheet(kind).get("code") or kind

    def order(self) -> list:
        value = self.get("album.order")
        if isinstance(value, list) and value:
            return [k for k in value if k in DEFAULT_ORDER]
        return list(DEFAULT_ORDER)

    def symbol(self, kind) -> dict:
        spec = self.get(f"symbols.{kind}")
        return spec if isinstance(spec, dict) else DEFAULT_SYMBOLS.get(kind, {"shape": "ring"})

    def table(self, name) -> dict:
        spec = self.get(f"tables.{name}")
        return spec if isinstance(spec, dict) else {}

    def date(self, date) -> str:
        try:
            return date.strftime(str(self.get("format.date", "%Y-%m-%d")))
        except (ValueError, TypeError):
            return date.isoformat()


# ---------- расстановка подписей ----------

class Placer:
    """Занятые прямоугольники листа и выбор свободного места для подписи."""

    WEIGHT = {"item": 0.3, "swing": 0.15, "ghost": 0.08, "line": 0.5}

    def __init__(self):
        self.boxes = []

    def add(self, x1, y1, x2, y2, tag="text"):
        self.boxes.append((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2), tag))

    def cost(self, x1, y1, x2, y2, skip=()) -> float:
        total = 0.0
        for bx1, by1, bx2, by2, tag in self.boxes:
            if tag in skip:
                continue
            ox = min(x2, bx2) - max(x1, bx1)
            oy = min(y2, by2) - max(y1, by1)
            if ox > 0 and oy > 0:
                total += ox * oy * self.WEIGHT.get(tag, 1.0)
        return total

    def best(self, cands, w, h, skip=()):
        """Первый свободный центр из cands или центр с наименьшим наложением: (cx, cy, цена)."""
        best = None
        for cx, cy in cands:
            c = self.cost(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, skip)
            if c <= 1e-6:
                return cx, cy, 0.0
            if best is None or c < best[2]:
                best = (cx, cy, c)
        return best


# ---------- страница ----------

class Canvas:
    """Страница формата из пакета: рамка, заголовок, штамп и, для планов, поле чертежа с масштабом."""

    def __init__(self, model, pack, kind, number=None, total=None, date=None, title=None,
                 plan=True, stamp_model=None):
        self.m = model
        self.pack = pack
        self.docs = Docs(pack)
        self.kind = kind
        self.number, self.total = number, total
        self.date = date or datetime.date.today()
        self.title = title or self.docs.title(kind)
        self.stamp_model = stamp_model or model
        self.paper, self.W, self.H, mg = self.docs.paper()
        lay = self.docs.get("layout") or {}
        self.fx1, self.fy1 = float(mg["left"]), float(mg["top"])
        self.fx2, self.fy2 = self.W - float(mg["right"]), self.H - float(mg["bottom"])
        self.panel_w = min(float(lay.get("panel", 100)), (self.fx2 - self.fx1) * 0.42)
        self.ts = float(lay.get("text", 2.6))
        self.ds = float(lay.get("dim", 2.3))
        self.ss = float(lay.get("small", 2.1))
        self.title_s = float(lay.get("title", 6.0))
        self.margin = float(lay.get("plan_margin", 21))
        self.px1 = self.fx2 - self.panel_w
        self.plan = plan
        self.body, self.defs, self.legend, self.tables, self.warnings = [], [], [], [], []
        self.notes = list(self.docs.sheet(kind).get("notes") or []) + list(self.docs.get("notes.general") or [])
        self.refs = {}
        self.pl = Placer()
        self.overlaps = 0
        self.overflow = {}
        self.scale = None
        self.sym_r = 1.5
        if plan:
            self._fit()

    # --- масштаб и перевод координат ---

    def _fit(self):
        self.ax1, self.ay1 = self.fx1 + 2, self.fy1 + self.title_s * 1.9 + 2
        self.ax2, self.ay2 = self.px1 - 2, self.fy2 - 10
        aw, ah = self.ax2 - self.ax1, self.ay2 - self.ay1
        x, y, w, d = _drawn_bbox(self.m)
        self.bb = (x, y, x + w, y + d)
        ex = _extents(self.m, self.bb)
        scales = sorted(self.docs.get("scales") or DEFAULT_SCALES)
        extra = [max(scales[-1], 50) + 50 * i for i in range(1, 400)]
        chosen = None
        for s in list(scales) + extra:
            sides = [max(self.margin, (self.bb[0] - ex[0]) / s + 3), max(self.margin, (self.bb[1] - ex[1]) / s + 3),
                     max(self.margin, (ex[2] - self.bb[2]) / s + 3), max(self.margin, (ex[3] - self.bb[3]) / s + 3)]
            if w / s + sides[0] + sides[2] <= aw and d / s + sides[1] + sides[3] <= ah:
                chosen = (s, sides)
                break
        if chosen is None:
            chosen = (extra[-1], [self.margin] * 4)
        self.scale, sides = chosen
        cw = w / self.scale + sides[0] + sides[2]
        ch = d / self.scale + sides[1] + sides[3]
        self.ox = self.ax1 + (aw - cw) / 2 + sides[0]
        self.oy = self.ay1 + (ah - ch) / 2 + sides[1]

    def X(self, x) -> float:
        return self.ox + (x - self.bb[0]) / self.scale

    def Y(self, y) -> float:
        return self.oy + (y - self.bb[1]) / self.scale

    def L(self, v) -> float:
        return v / self.scale

    def P(self, pt):
        return self.X(pt[0]), self.Y(pt[1])

    def out_row(self, ax, n, k) -> float:
        """Бумажная координата наружного ряда размеров k у стороны габарита."""
        off = 5 + 5 * k
        if ax == "h":
            return self.Y(self.bb[1]) - off if n > 0 else self.Y(self.bb[3]) + off
        return self.X(self.bb[0]) - off if n > 0 else self.X(self.bb[2]) + off

    def col(self, name) -> str:
        return self.docs.color(name)

    def uid(self, name) -> str:
        return f"{self.kind}-{name}"

    def warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)

    # --- штамп ---

    def stamp_values(self) -> dict:
        meta = self.stamp_model.get("meta", {})
        variant = str(meta.get("variant", ""))
        scale = self.docs.fmt("format.scale", "1:{n}", n=self.scale) if self.scale else "—"
        return {
            "project": meta.get("name", ""),
            "sheet_title": self.title,
            "code": self.docs.code(self.kind),
            "sheet_no": "—" if self.number is None else self.docs.fmt("format.sheet_no", "{n}", n=self.number),
            "sheets_total": "—" if self.total is None else str(self.total),
            "scale": scale,
            "variant": (self.docs.get("stamp.variants") or {}).get(variant, variant),
            "revision": str(meta.get("revision", "")),
            "date": self.docs.date(self.date),
        }

    def stamp_height(self) -> float:
        rows = self.docs.get("stamp.rows") or DEFAULT_STAMP_ROWS
        return sum(9.5 if ("project" in r or "sheet_title" in r) else 8.0 for r in rows)

    def stamp(self) -> str:
        rows = self.docs.get("stamp.rows") or DEFAULT_STAMP_ROWS
        values = self.stamp_values()
        x1, x2 = self.px1, self.fx2
        y = self.fy2 - self.stamp_height()
        ink = self.col("ink")
        out = [_rect(x1, y, x2 - x1, self.fy2 - y, fill="#fff", stroke=ink, stroke_width=0.35)]
        for row in rows:
            h = 9.5 if ("project" in row or "sheet_title" in row) else 8.0
            cw = (x2 - x1) / max(len(row), 1)
            for i, key in enumerate(row):
                cx = x1 + i * cw
                out.append(_rect(cx, y, cw, h, fill="none", stroke=ink, stroke_width=0.18))
                out.append(_txt(cx + 1.2, y + 1.9, self.docs.t(f"stamp.labels.{key}", key), 1.7,
                                anchor="start", fill="#666"))
                big = key in ("sheet_title", "project")
                size = 3.0 if big else 2.8
                value = str(values.get(key, ""))
                if big and _tw(value, size) > cw - 2.4:
                    lines = _wrap(value, 2.3, cw - 2.4)[:2]
                    if len(lines) == 2:
                        lines[1] = _clip_text(lines[1], 2.3, cw - 2.4)
                    for j, text in enumerate(lines):
                        out.append(_txt(cx + 1.2, y + 4.6 + j * 2.8, text, 2.3, anchor="start",
                                        bold=key == "sheet_title"))
                else:
                    out.append(_txt(cx + 1.2, y + h - 2.7, _clip_text(value, size, cw - 2.4), size, anchor="start",
                                    bold=key in ("sheet_title", "sheet_no")))
            y += h
        return _g(out, cls="stamp")

    # --- боковая панель: легенда, таблицы, примечания ---

    def panel(self) -> str:
        x1, x2 = self.px1 + 3, self.fx2 - 3
        width = x2 - x1
        y = self.fy1 + 5
        y_max = self.fy2 - self.stamp_height() - 3
        out = [_line(self.px1, self.fy1, self.px1, self.fy2, stroke=self.col("ink"), stroke_width=0.35)]
        ts, lh = self.ss + 0.2, (self.ss + 0.2) * 1.3
        # примечания считаем заранее: они важнее хвоста таблиц
        note_lines = []
        for i, note in enumerate(self.notes, 1):
            lines = _wrap(f"{i}. {note}", ts, width)
            note_lines.append(lines)
        notes_h = (sum(len(n) for n in note_lines) * lh + len(note_lines) * 0.8 + 6) if note_lines else 0
        if self.legend:
            out.append(_txt(x1, y, self.docs.t("legend.title"), self.ts, anchor="start", bold=True))
            y += 4.6
            for swatch, label in self.legend:
                lines = _wrap(label, ts, width - 13) or [""]
                h = max(5.0, len(lines) * lh + 1.2)
                if y + h > y_max - notes_h:
                    self.warn("легенда не поместилась на панели целиком")
                    break
                out.append(swatch(x1, y + (h - 4.5) / 2))
                for j, text in enumerate(lines):
                    out.append(_txt(x1 + 12.5, y + h / 2 + (j - (len(lines) - 1) / 2) * lh, text, ts, anchor="start"))
                y += h
            y += 2.5
        for name, rows, total in self.tables:
            spec = self.docs.table(name)
            if y + 22 > y_max - notes_h:
                self.overflow[name] = len(rows)
                self.warn(f"таблица «{spec.get('title', name)}» не поместилась на панели")
                continue
            out.append(_txt(x1, y, spec.get("title", name), self.ts, anchor="start", bold=True))
            y += 3.4
            svg, h, drawn = table(self.docs, x1, y, width, spec, rows, ts, max_y=y_max - notes_h - 9,
                                  total_row=total, fit=True)
            out.append(svg)
            y += h
            if drawn < len(rows):
                left = len(rows) - drawn
                self.overflow[name] = left
                ref = self.refs.get(name)
                more = (self.docs.fmt("format.more_rows", "… +{n} → {sheet}", n=left, sheet=ref) if ref
                        else self.docs.fmt("format.more_rows_plain", "… +{n}", n=left))
                out.append(_txt(x1, y + 2.2, more, ts, anchor="start", fill=self.col("accent")))
                y += 4
                self.warn(f"таблица «{spec.get('title', name)}» обрезана: не показано строк {left}")
            y += 4
        if note_lines:
            if y + notes_h > y_max + 0.5:
                self.warn("примечания не поместились на панели целиком")
            out.append(_txt(x1, y, self.docs.t("notes.title"), self.ts, anchor="start", bold=True))
            y += 4.4
            for lines in note_lines:
                for text in lines:
                    if y + lh > y_max + 0.5:
                        break
                    out.append(_txt(x1, y, text, ts, anchor="start"))
                    y += lh
                y += 0.8
        return _g(out, cls="panel")

    def scale_bar(self) -> str:
        unit = self.pack.term("units", "m", "m")
        n = max(1, min(5, int(60 * self.scale / 1000)))
        seg = 1000 / self.scale
        x, y = self.ax1 + 1, self.fy2 - 5
        out = [_txt(x, y, self.docs.fmt("format.scale", "1:{n}", n=self.scale), self.ts, anchor="start", bold=True)]
        x += _tw(self.docs.fmt("format.scale", "1:{n}", n=self.scale), self.ts) + 6
        for i in range(n):
            out.append(_rect(x + i * seg, y - 0.6, seg, 1.2, fill=self.col("ink") if i % 2 == 0 else "#fff",
                             stroke=self.col("ink"), stroke_width=0.15))
        for i in range(n + 1):
            label = str(i) if i < n else f"{i} {unit}"
            out.append(_txt(x + i * seg, y - 2.6, label, self.ss, anchor="middle" if i < n else "start"))
        return _g(out, cls="scalebar")

    # --- сборка ---

    def svg(self) -> str:
        font = self.docs.get("font") or "Arial, Helvetica, sans-serif"
        ink = self.col("ink")
        style = (f"svg.sheet text{{font-family:{font}}}svg.sheet text:not([fill]){{fill:{ink}}}"
                 "svg.sheet .halo{paint-order:stroke;stroke:#fff;stroke-width:0.8;stroke-linejoin:round}")
        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" class="sheet" data-sheet="{escape(self.kind, _Q)}" '
            f'viewBox="0 0 {_f(self.W)} {_f(self.H)}" width="{_f(self.W)}mm" height="{_f(self.H)}mm">',
            f"<title>{escape(self.title)}</title>",
            f"<style>{style}</style>",
            "<defs>" + "".join(self.defs) + "</defs>",
            _rect(0, 0, self.W, self.H, fill="#fff"),
            _txt(self.fx1 + 4, self.fy1 + self.title_s * 0.95, self.title, self.title_s, anchor="start"),
        ]
        parts += self.body
        if self.plan:
            parts.append(self.scale_bar())
            parts.append(self.panel())
        parts.append(self.stamp())
        parts.append(_rect(self.fx1, self.fy1, self.fx2 - self.fx1, self.fy2 - self.fy1, fill="none",
                           stroke=ink, stroke_width=0.5))
        parts.append("</svg>")
        return "".join(parts)


def table(docs, x, y, width, spec, rows, size, max_y=None, total_row=None, fit=True):
    """Таблица в SVG: (svg, высота, сколько строк поместилось)."""
    cols = spec.get("columns") or []
    if not cols:
        keys = list(rows[0].keys()) if rows else []
        cols = [{"key": k, "title": k, "w": 20} for k in keys]
    if not cols:
        return "", 0.0, 0
    ws = [float(col.get("w", 20)) for col in cols]
    k = width / sum(ws) if (fit or sum(ws) > width) else 1.0
    ws = [w * k for w in ws]
    pad, lh = size * 0.5, size * 1.25
    ink = docs.color("ink")
    out = []
    yy = y

    def draw_row(cells, bold=False, fill=None):
        nonlocal yy
        wrapped = [_wrap(cell, size, w - 2 * pad) or [""] for cell, w in zip(cells, ws)]
        h = max(len(lines) for lines in wrapped) * lh + pad * 1.3
        cx = x
        for col, lines, w in zip(cols, wrapped, ws):
            out.append(_rect(cx, yy, w, h, fill=fill or "none", stroke=ink, stroke_width=0.15))
            align = col.get("align", "l")
            for j, text in enumerate(lines):
                ty = yy + h / 2 + (j - (len(lines) - 1) / 2) * lh
                if align == "r":
                    out.append(_txt(cx + w - pad, ty, text, size, anchor="end", bold=bold))
                elif align == "c":
                    out.append(_txt(cx + w / 2, ty, text, size, bold=bold))
                else:
                    out.append(_txt(cx + pad, ty, text, size, anchor="start", bold=bold))
            cx += w
        yy += h

    def height_of(cells):
        return max(len(_wrap(cell, size, w - 2 * pad) or [""]) for cell, w in zip(cells, ws)) * lh + pad * 1.3

    draw_row([str(col.get("title", col.get("key", ""))) for col in cols], bold=True, fill="#ececec")
    drawn = 0
    reserve = (lh + pad * 1.3) if total_row else 0
    for row in rows:
        cells = [str(row.get(col.get("key"), "")) for col in cols]
        if max_y is not None and yy + height_of(cells) + reserve > max_y:
            break
        draw_row(cells)
        drawn += 1
    if total_row and drawn == len(rows):
        draw_row([str(total_row.get(col.get("key"), "")) for col in cols], bold=True)
    return _g(out, cls="table"), yy - y, drawn


# ---------- геометрия плана ----------

def _wall_rects(walls) -> dict:
    """Прямоугольники стен для показа: углы достроены, примыкания подрезаны до грани."""
    out = {}
    for w in walls:
        ax = M.wall_axis(w)
        if ax is None:
            continue
        ext = []
        for end in (w["a"], w["b"]):
            found = []
            for o in walls:
                if o is w or M.wall_axis(o) in (None, ax):
                    continue
                if ax == "h":
                    if abs(o["a"][0] - end[0]) > 1:
                        continue
                    lo, hi = sorted((o["a"][1], o["b"][1]))
                    cc = end[1]
                else:
                    if abs(o["a"][1] - end[1]) > 1:
                        continue
                    lo, hi = sorted((o["a"][0], o["b"][0]))
                    cc = end[0]
                if lo - 1 <= cc <= hi + 1:
                    half = o.get("t", 100) / 2
                    corner = abs(cc - lo) <= 1 or abs(cc - hi) <= 1
                    found.append(half if corner else -half)
            pos = [v for v in found if v > 0]
            ext.append(max(pos) if pos else (min(found) if found else 0))
        t = w.get("t", 100)
        (x1, y1), (x2, y2) = w["a"], w["b"]
        if ax == "h":
            ea, eb = (ext[0], ext[1]) if x1 <= x2 else (ext[1], ext[0])
            lo, hi = min(x1, x2) - ea, max(x1, x2) + eb
            out[w["id"]] = [lo, y1 - t / 2, max(hi - lo, 0), t]
        else:
            ea, eb = (ext[0], ext[1]) if y1 <= y2 else (ext[1], ext[0])
            lo, hi = min(y1, y2) - ea, max(y1, y2) + eb
            out[w["id"]] = [x1 - t / 2, lo, t, max(hi - lo, 0)]
    return out


def _drawn_bbox(model):
    """Габарит стен так, как они нарисованы: [x, y, w, d]. model_bbox шире на полтолщины у торцов."""
    walls = model.get("walls", [])
    rects = _wall_rects(walls)
    xs, ys = [], []
    for w in walls:
        r = rects.get(w.get("id"))
        if r is not None:
            xs += [r[0], r[0] + r[2]]
            ys += [r[1], r[1] + r[3]]
        else:
            t = w.get("t", 100) / 2
            for px, py in (w["a"], w["b"]):
                xs += [px - t, px + t]
                ys += [py - t, py + t]
    if not xs:
        return M.model_bbox(model)
    return [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]


def _pt(ax, along, across):
    return (along, across) if ax == "h" else (across, along)


def _op_geo(model, op):
    """Проём на осевой стене: ось, пределы вдоль стены, координата оси, толщина, край с петлями."""
    wall = M.get(model, op.get("wall"))
    if wall is None or M.wall_axis(wall) is None:
        return None
    ax = M.wall_axis(wall)
    (x1, y1), (x2, y2) = M.opening_span(model, op)
    if ax == "h":
        lo, hi, cc = min(x1, x2), max(x1, x2), wall["a"][1]
        a_first = wall["a"][0] <= wall["b"][0]
    else:
        lo, hi, cc = min(y1, y2), max(y1, y2), wall["a"][0]
        a_first = wall["a"][1] <= wall["b"][1]
    hinge = None
    if op.get("hinge") in ("start", "end"):
        hinge = lo if (op["hinge"] == "start") == a_first else hi
    return {"wall": wall, "ax": ax, "lo": lo, "hi": hi, "c": cc, "t": wall.get("t", 100), "hinge": hinge}


def _door_side(model, op, g):
    """Знак стороны (+1 — к большим координатам поперёк стены), куда открывается полотно."""
    target = op.get("opens_to")
    mid = (g["lo"] + g["hi"]) / 2
    if target and target != "out":
        room = M.get(model, target)
        if room and room.get("polygon"):
            cx, cy = M.centroid(room["polygon"])
            return 1 if (cy if g["ax"] == "h" else cx) > g["c"] else -1
        return None
    if target == "out":
        for s in (1, -1):
            if M.room_at(model, _pt(g["ax"], mid, g["c"] + s * (g["t"] / 2 + 100))) is not None:
                return -s
        x, y, w, d = M.model_bbox(model)
        center = (y + d / 2) if g["ax"] == "h" else (x + w / 2)
        return 1 if g["c"] > center else -1
    return None


def _extents(model, bb):
    """Габарит того, что рисуется: стены, контуры помещений и полотна дверей, открытых наружу."""
    x1, y1, x2, y2 = bb
    for room in model.get("rooms", []):
        for px, py in room.get("polygon") or []:
            x1, y1, x2, y2 = min(x1, px), min(y1, py), max(x2, px), max(y2, py)
    for op in model.get("openings", []):
        if op.get("type") != "door":
            continue
        g = _op_geo(model, op)
        if g is None:
            continue
        s = _door_side(model, op, g)
        if s is None:
            continue
        tip = g["c"] + s * (g["t"] / 2 + op.get("width", 0))
        for along in (g["lo"], g["hi"]):
            px, py = _pt(g["ax"], along, tip)
            x1, y1, x2, y2 = min(x1, px), min(y1, py), max(x2, px), max(y2, py)
    return x1, y1, x2, y2


def _edges(room) -> list:
    """Осевые стороны контура помещения с направлением внутрь."""
    poly = room.get("polygon") or []
    out = []
    for i, ((x1, y1), (x2, y2)) in enumerate(M.room_edges(room)):
        if y1 == y2 and x1 != x2:
            ax, cc, lo, hi = "h", y1, min(x1, x2), max(x1, x2)
        elif x1 == x2 and y1 != y2:
            ax, cc, lo, hi = "v", x1, min(y1, y2), max(y1, y2)
        else:
            continue
        mid = (lo + hi) / 2
        for s in (1, -1):
            if M.point_in_poly(_pt(ax, mid, cc + s * 15), poly):
                out.append({"i": i, "ax": ax, "c": cc, "lo": lo, "hi": hi, "n": s, "room": room})
                break
    return out


def _edge_walls(e, walls) -> list:
    """Стены, внутренняя грань которых совпадает со стороной помещения."""
    out = []
    for w in walls:
        if M.wall_axis(w) != e["ax"]:
            continue
        t = w.get("t", 100)
        if e["ax"] == "h":
            wc, (wlo, whi) = w["a"][1], sorted((w["a"][0], w["b"][0]))
        else:
            wc, (wlo, whi) = w["a"][0], sorted((w["a"][1], w["b"][1]))
        d = (e["c"] - wc) * e["n"]
        if abs(d - t / 2) > max(30, t / 2):
            continue
        if min(whi, e["hi"]) - max(wlo, e["lo"]) <= 1:
            continue
        out.append(w)
    return out


def _edge_breaks(model, e, walls, openings) -> list:
    """Проёмы на стороне помещения: [(начало, конец, проём)], обрезанные по стороне."""
    ids = {w["id"] for w in walls}
    out = []
    for op in openings:
        if op.get("wall") not in ids:
            continue
        g = _op_geo(model, op)
        if g is None:
            continue
        lo, hi = max(g["lo"], e["lo"]), min(g["hi"], e["hi"])
        if hi - lo > 1:
            out.append((lo, hi, op))
    return sorted(out, key=lambda b: b[0])


def _edge_outside(c, e, walls) -> bool:
    """Сторона лежит на наружной стене габарита: размеры можно вынести наружу."""
    if not walls:
        return False
    w = max(walls, key=lambda w: w.get("t", 100))
    wc = w["a"][1] if e["ax"] == "h" else w["a"][0]
    outer = wc - e["n"] * w.get("t", 100) / 2
    if e["ax"] == "h":
        lim = c.bb[1] if e["n"] > 0 else c.bb[3]
    else:
        lim = c.bb[0] if e["n"] > 0 else c.bb[2]
    return abs(outer - lim) <= 2


def _area_centroid(poly):
    a = cx = cy = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        cross = x1 * y2 - x2 * y1
        a += cross
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    if abs(a) < 1e-9:
        return M.centroid(poly)
    return cx / (3 * a), cy / (3 * a)


def _fixed_rect(model, fx):
    """Прямоугольник неизменяемого объекта [x, y, w, d]; at — центр."""
    w, d = fx.get("size") or FIXED_SIZE.get(fx.get("kind"), (100, 100))
    if not fx.get("size") and fx.get("kind") in ("panel", "radiator"):
        room = M.get(model, fx.get("room")) if fx.get("room") else M.room_at(model, fx["at"])
        best = None
        for e in _edges(room) if room else []:
            along, across = (fx["at"][0], fx["at"][1]) if e["ax"] == "h" else (fx["at"][1], fx["at"][0])
            if e["lo"] <= along <= e["hi"]:
                dist = abs(across - e["c"])
                if best is None or dist < best[0]:
                    best = (dist, e["ax"])
        if best and best[1] == "v":
            w, d = d, w
    return [fx["at"][0] - w / 2, fx["at"][1] - d / 2, w, d]


def _room_height(model, room):
    return room.get("height") or model.get("meta", {}).get("ceiling_height")


def _zones(room) -> list:
    fh = room.get("floor_heating")
    if isinstance(fh, dict):
        fh = [fh]
    return [z for z in (fh or []) if isinstance(z, dict) and isinstance(z.get("polygon"), list)
            and len(z["polygon"]) >= 3]


# ---------- условные знаки ----------

SHAPE_BASE = {"socket_arc": 0.5, "socket_circle": 1.0, "switch_tick": 0.85, "light_half": 0.8,
              "triangle": 0.6, "strip": 0.3}


def _symbol(spec, cx, cy, r, n=(0, -1), count=1, ink="#1c1c1c") -> str:
    """Условный знак с центром (cx, cy); n — направление от стены в помещение."""
    shape = spec.get("shape", "ring")
    col = spec.get("color") or ink
    fill = col if spec.get("fill") else "#fff"
    sw = 0.25
    ang = math.degrees(math.atan2(n[0], -n[1]))
    out, plain = [], []
    if shape == "socket_arc":
        out.append(_tag("path", d=f"M {_f(-r)} {_f(r * 0.5)} A {_f(r)} {_f(r)} 0 0 1 {_f(r)} {_f(r * 0.5)} Z",
                        fill=fill, stroke=col, stroke_width=sw))
        out.append(_line(0, -r * 0.5, 0, -r, stroke=col, stroke_width=sw))
        out.append(_line(-r * 0.45, -r, r * 0.45, -r, stroke=col, stroke_width=sw))
    elif shape == "socket_circle":
        out.append(_line(-r * 0.3, -r * 0.8, -r * 0.3, r, stroke=col, stroke_width=sw))
        out.append(_line(r * 0.3, -r * 0.8, r * 0.3, r, stroke=col, stroke_width=sw))
        out.append(_tag("circle", cx=0, cy=0, r=r * 0.7, fill=fill, stroke=col, stroke_width=sw))
    elif shape == "switch_tick":
        out.append(_line(r * 0.2, r * 0.2, r * 0.85, -r * 0.9, stroke=col, stroke_width=sw))
        for i in range(max(1, min(int(count or 1), 3))):
            k = 1 - i * 0.28
            bx, by = r * 0.2 + (r * 0.65) * k, r * 0.2 - (r * 1.1) * k
            out.append(_line(bx, by, bx + r * 0.42, by + r * 0.25, stroke=col, stroke_width=sw))
        out.append(_tag("circle", cx=0, cy=r * 0.45, r=r * 0.38, fill=fill, stroke=col, stroke_width=sw))
    elif shape == "light_cross":
        k = r * 0.9 * 0.7071
        out.append(_tag("circle", cx=0, cy=0, r=r * 0.9, fill="#fff", stroke=col, stroke_width=sw))
        out.append(_line(-k, -k, k, k, stroke=col, stroke_width=sw))
        out.append(_line(-k, k, k, -k, stroke=col, stroke_width=sw))
    elif shape == "light_rays":
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            out.append(_line(dx * r * 0.55, dy * r * 0.55, dx * r, dy * r, stroke=col, stroke_width=sw))
        out.append(_tag("circle", cx=0, cy=0, r=r * 0.55, fill="#fff", stroke=col, stroke_width=sw))
        out.append(_tag("circle", cx=0, cy=0, r=r * 0.15, fill=col))
    elif shape == "light_half":
        q = r * 0.8
        out.append(_tag("circle", cx=0, cy=0, r=q, fill="#fff", stroke=col, stroke_width=sw))
        out.append(_tag("path", d=f"M {_f(-q)} 0 A {_f(q)} {_f(q)} 0 0 0 {_f(q)} 0 Z", fill=col))
    elif shape == "strip":
        out.append(_line(-r, 0, r, 0, stroke=col, stroke_width=0.6, stroke_dasharray="0.9 0.5"))
    elif shape == "disc":
        out.append(_tag("circle", cx=0, cy=0, r=r * 0.7, fill=col, stroke=col, stroke_width=sw))
    elif shape == "triangle":
        out.append(_tag("path", d=f"M {_f(-r * 0.8)} {_f(r * 0.6)} L {_f(r * 0.8)} {_f(r * 0.6)} L 0 {_f(-r * 0.8)} Z",
                        fill=fill, stroke=col, stroke_width=sw))
    elif shape in ("square", "square_x"):
        q = r * 0.7
        out.append(_rect(-q, -q, 2 * q, 2 * q, fill=fill, stroke=col, stroke_width=sw))
        if shape == "square_x":
            out.append(_line(-q, -q, q, q, stroke=col, stroke_width=sw))
            out.append(_line(-q, q, q, -q, stroke=col, stroke_width=sw))
    elif shape == "diamond":
        out.append(_tag("path", d=f"M 0 {_f(-r * 0.9)} L {_f(r * 0.9)} 0 L 0 {_f(r * 0.9)} L {_f(-r * 0.9)} 0 Z",
                        fill=fill, stroke=col, stroke_width=sw))
    elif shape == "letter":
        plain.append(_tag("circle", cx=float(cx), cy=float(cy), r=r, fill="#fff", stroke=col, stroke_width=sw))
        text = str(spec.get("text", ""))
        plain.append(_txt(cx, cy, text, r * (1.15 if len(text) <= 1 else 0.95), bold=True, fill=col))
    elif shape == "letter_plain":
        plain.append(_txt(cx, cy, str(spec.get("text", "?")), r * 1.9, bold=True, fill=col, halo=True))
    else:  # ring
        out.append(_tag("circle", cx=0, cy=0, r=r * 0.7, fill="#fff", stroke=col, stroke_width=sw))
        out.append(_tag("circle", cx=0, cy=0, r=r * 0.2, fill=col))
    svg = ""
    if out:
        svg = _g(out, transform=f"translate({_f(float(cx))} {_f(float(cy))}) rotate({_f(float(ang))})")
    return svg + "".join(plain)


def _fixed_svg(kind, x, y, w, h, docs) -> str:
    """Неизменяемый объект в бумажном прямоугольнике."""
    col = docs.color(kind if kind in ("riser_water", "riser_drain", "radiator", "panel", "vent") else "ink")
    cx, cy = x + w / 2, y + h / 2
    if kind in ("riser_drain", "riser_water", "gas_inlet"):
        r = max(min(w, h) / 2, 1.0)
        k = r * 0.7071
        out = [_tag("circle", cx=float(cx), cy=float(cy), r=r, fill="#fff", stroke=col, stroke_width=0.3)]
        if kind == "gas_inlet":
            out.append(_tag("circle", cx=float(cx), cy=float(cy), r=r * 0.35, fill=col))
        else:
            out.append(_line(cx - k, cy - k, cx + k, cy + k, stroke=col, stroke_width=0.2))
            out.append(_line(cx - k, cy + k, cx + k, cy - k, stroke=col, stroke_width=0.2))
        return "".join(out)
    if kind == "vent":
        return (_rect(x, y, w, h, fill="#fff", stroke=col, stroke_width=0.3)
                + _line(x, y, x + w, y + h, stroke=col, stroke_width=0.18)
                + _line(x, y + h, x + w, y, stroke=col, stroke_width=0.18))
    if kind == "radiator":
        out = [_rect(x, y, w, h, fill="#fff", stroke=col, stroke_width=0.3)]
        if w >= h:
            n = max(2, int(w / 1.2))
            out += [_line(x + w * i / n, y, x + w * i / n, y + h, stroke=col, stroke_width=0.15) for i in range(1, n)]
        else:
            n = max(2, int(h / 1.2))
            out += [_line(x, y + h * i / n, x + w, y + h * i / n, stroke=col, stroke_width=0.15) for i in range(1, n)]
        return "".join(out)
    if kind == "panel":
        return _rect(x, y, w, h, fill=col, stroke=col, stroke_width=0.2)
    return _rect(x, y, w, h, fill=docs.color("bearing"), stroke=docs.color("ink"), stroke_width=0.3)


# образцы для легенды: функция (x, y) -> svg в поле 10 × 4.5 мм

def _sw_rect(fill, stroke, dash=None, pattern=None):
    def draw(x, y):
        out = _rect(x, y, 10, 4.5, fill=fill, stroke=stroke, stroke_width=0.3, stroke_dasharray=dash)
        if pattern:
            out += _rect(x, y, 10, 4.5, fill=f"url(#{pattern})", stroke="none")
        return out
    return draw


def _sw_line(color, width=0.4, dash=None):
    return lambda x, y: _line(x, y + 2.25, x + 10, y + 2.25, stroke=color, stroke_width=width, stroke_dasharray=dash)


def _sw_sym(spec, ink):
    return lambda x, y: _symbol(spec, x + 5, y + 2.25, 1.6, ink=ink)


def _sw_text(text, color=None, size=2.3):
    return lambda x, y: _txt(x + 5, y + 2.25, _clip_text(text, size, 11.5), size, bold=True, fill=color)


def _sw_fixed(kind, docs):
    box = {"radiator": (0.5, 1.5, 9, 1.5), "panel": (2, 1.25, 6, 2), "vent": (3, 0.25, 4, 4)}.get(kind, (3.4, 0.65, 3.2, 3.2))
    return lambda x, y: _fixed_svg(kind, x + box[0], y + box[1], box[2], box[3], docs)


def _sw_window(ink):
    def draw(x, y):
        return (_rect(x, y + 1, 10, 2.5, fill="#fff", stroke=ink, stroke_width=0.2)
                + _line(x, y + 2.25, x + 10, y + 2.25, stroke=ink, stroke_width=0.2))
    return draw


def _sw_door(ink):
    def draw(x, y):
        return (_line(x + 2, y + 4.3, x + 2, y + 0.3, stroke=ink, stroke_width=0.35)
                + _tag("path", d=f"M {_f(x + 2)} {_f(y + 0.3)} A 4 4 0 0 1 {_f(x + 6)} {_f(y + 4.3)}",
                       fill="none", stroke=ink, stroke_width=0.15))
    return draw


def _sw_item(ink):
    def draw(x, y):
        return (_rect(x + 1, y + 0.3, 8, 3.9, fill="#fff", stroke=ink, stroke_width=0.25)
                + _tag("path", d=f"M {_f(x + 4.2)} {_f(y + 3.2)} L {_f(x + 5.8)} {_f(y + 3.2)} L {_f(x + 5)} {_f(y + 4.2)} Z",
                       fill=ink))
    return draw


def _sw_dim(color):
    def draw(x, y):
        return (_line(x, y + 3.4, x + 10, y + 3.4, stroke=color, stroke_width=0.13)
                + _line(x + 0.4, y + 4, x + 1.6, y + 2.8, stroke=color, stroke_width=0.2)
                + _line(x + 8.4, y + 4, x + 9.6, y + 2.8, stroke=color, stroke_width=0.2)
                + _txt(x + 5, y + 1.6, "1200", 2.1))
    return draw


# ---------- размеры и подписи ----------

def _chain(c, ax, pts, line, base=None, side=-1, color=None, min_val=1):
    """Размерная цепочка. pts — [(бумажная координата, модельная координата)] вдоль оси ax;
    line — бумажная координата размерной линии поперёк; base — откуда вести выносные линии."""
    color = color or c.col("dim")
    uniq = []
    for p in sorted(pts, key=lambda p: p[1]):
        if not uniq or abs(p[1] - uniq[-1][1]) >= 1:
            uniq.append(p)
    if len(uniq) < 2:
        return
    swap = (lambda a, b: (a, b)) if ax == "h" else (lambda a, b: (b, a))
    lines, texts = [], []
    x1, y1 = swap(uniq[0][0] - 0.8, line)
    x2, y2 = swap(uniq[-1][0] + 0.8, line)
    lines.append(_line(x1, y1, x2, y2, stroke_width=0.13))
    for p, _ in uniq:
        if base is not None and abs(base - line) > 0.3:
            d = 1 if line > base else -1
            xa, ya = swap(p, base + d * 0.5)
            xb, yb = swap(p, line + d * 0.9)
            lines.append(_line(xa, ya, xb, yb, stroke_width=0.1))
        xa, ya = swap(p - 0.6, line + 0.6)
        xb, yb = swap(p + 0.6, line - 0.6)
        lines.append(_line(xa, ya, xb, yb, stroke_width=0.22))
    segs = sorted(zip(uniq, uniq[1:]), key=lambda s: -(s[1][0] - s[0][0]))
    h = c.ds
    for (pa, ma), (pb, mb) in segs:
        value = abs(mb - ma)
        if value < min_val:
            continue
        s = M.fmt_mm(value)
        w = _tw(s, h)
        mid = (pa + pb) / 2
        offs = [side * (h / 2 + 0.45), -side * (h / 2 + 0.45), side * (1.5 * h + 0.8), -side * (1.5 * h + 0.8)]
        cands = [swap(mid, line + o) for o in offs]
        if w > pb - pa - 0.4:  # не помещается над своим отрезком: пробуем ещё и сдвиг вдоль
            shift = (pb - pa) / 2 + w / 2 + 0.5
            cands += [swap(mid + shift, line + offs[0]), swap(mid - shift, line + offs[0])]
        bw, bh = (w, h) if ax == "h" else (h, w)
        cx, cy, cost = c.pl.best(cands, bw + 0.4, bh + 0.2, skip=("item", "ghost", "swing", "line"))
        if cost > 0.4:
            c.overlaps += 1
        c.pl.add(cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2, "dim")
        texts.append(_txt(cx, cy, s, h, rot=-90 if ax == "v" else None, halo=True, fill=color))
    c.pl.add(x1 - 0.2, y1 - 0.2, x2 + 0.2, y2 + 0.2, "line")
    c.body.append(_g([_g(lines, stroke=color, fill="none")] + texts, cls="dim"))


def _block(c, cx, cy, lines, rot=False, halo=True, box=None) -> str:
    """Несколько строк по центру (cx, cy). lines — [(текст, размер, жирный, цвет)]."""
    total = sum(size * 1.25 for _, size, _, _ in lines)
    out = []
    pos = -total / 2
    for text, size, bold, fill in lines:
        off = pos + size * 1.25 / 2
        if rot:
            out.append(_txt(cx + off, cy, text, size, bold=bold, fill=fill, rot=-90, halo=halo))
        else:
            out.append(_txt(cx, cy + off, text, size, bold=bold, fill=fill, halo=halo))
        pos += size * 1.25
    if box:
        w, h = _block_size(lines)
        out.insert(0, _rect(cx - w / 2 - 0.6, cy - h / 2 - 0.3, w + 1.2, h + 0.6, fill="#fff", stroke=box,
                            stroke_width=0.2))
    return "".join(out)


def _block_size(lines):
    return (max((_tw(t, s) for t, s, _, _ in lines), default=0.0),
            sum(s * 1.25 for _, s, _, _ in lines))


def _place_block(c, cands, lines, rot=False, tag="text", skip=(), box=None, data_id=None) -> tuple:
    w, h = _block_size(lines)
    if rot:
        w, h = h, w
    pad = 1.6 if box else 0.6
    cx, cy, cost = c.pl.best(cands, w + pad, h + pad * 0.6, skip=skip)
    if cost > 0.6:
        c.overlaps += 1
    c.pl.add(cx - w / 2 - pad / 2, cy - h / 2 - pad * 0.3, cx + w / 2 + pad / 2, cy + h / 2 + pad * 0.3, tag)
    c.body.append(_g([_block(c, cx, cy, lines, rot=rot, box=box)], cls="label", data_for=data_id))
    return cx, cy


def _room_label(c, room, lines, box=None):
    """Подпись помещения в свободном месте, ближайшем к центру контура."""
    poly = room.get("polygon") or []
    if len(poly) < 3 or not lines:
        return
    w, h = _block_size(lines)
    w, h = w + 1.5, h + 1.0
    xs, ys = [c.X(p[0]) for p in poly], [c.Y(p[1]) for p in poly]
    ccx, ccy = c.P(_area_centroid(poly))
    step = 3.0
    cands = []
    y = min(ys) + h / 2 + 1
    while y <= max(ys) - h / 2 - 1:
        x = min(xs) + w / 2 + 1
        while x <= max(xs) - w / 2 - 1:
            corners = [(x - w / 2, y - h / 2), (x + w / 2, y - h / 2), (x + w / 2, y + h / 2), (x - w / 2, y + h / 2)]
            if all(M.point_in_poly((c.bb[0] + (px - c.ox) * c.scale, c.bb[1] + (py - c.oy) * c.scale), poly)
                   for px, py in corners):
                cands.append((x, y))
            x += step
        y += step
    cands.sort(key=lambda p: (p[0] - ccx) ** 2 + (p[1] - ccy) ** 2)
    if not cands:
        cands = [(ccx, ccy)]
        c.warn(f"подпись помещения {room.get('id')} не помещается в контур")
    cx, cy, cost = c.pl.best(cands, w, h)
    if cost > 1.0:
        c.overlaps += 1
        c.warn(f"подпись помещения {room.get('id')} наложена на другие объекты: свободного места нет")
    c.pl.add(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, "text")
    c.body.append(_g([_block(c, cx, cy, lines, box=box)], cls="room-label", data_id=room.get("id")))


# ---------- основа плана: стены, проёмы, неизменяемые объекты ----------

def _views(model, view) -> dict:
    """Какие стены и проёмы показывает лист и в каком качестве."""
    v = {"plain": [], "demo": [], "new": [], "ops": [], "ops_demo": [], "ops_new": [], "infill": []}
    wst = {}
    for w in model.get("walls", []):
        s = _status(w)
        wst[w.get("id")] = s
        if view == "asis":
            if s != "new":
                v["plain"].append(w)
        elif view == "demolition":
            if s == "existing":
                v["plain"].append(w)
            elif s == "demolish":
                v["demo"].append(w)
        elif view == "construction":
            if s == "existing":
                v["plain"].append(w)
            elif s == "new":
                v["new"].append(w)
        elif s != "demolish":
            v["plain"].append(w)
    for o in model.get("openings", []):
        s, ws = _status(o), wst.get(o.get("wall"))
        if ws is None:
            continue
        if view == "asis":
            if s != "new" and ws != "new":
                v["ops"].append(o)
        elif view == "demolition":
            if s == "new" or ws == "new":
                continue
            v["ops_demo" if (s == "demolish" or ws == "demolish") else "ops"].append(o)
        elif view == "construction":
            if ws == "demolish":
                continue
            v["infill" if s == "demolish" else ("ops_new" if s == "new" else "ops")].append(o)
        elif s != "demolish" and ws != "demolish":
            v["ops"].append(o)
    return v


def _hatch(c, name, color, step=1.3, angle=45, width=0.18, bg=None, cross=False) -> str:
    pid = c.uid(name)
    if not any(f'id="{pid}"' in d for d in c.defs):
        inner = (_rect(0, 0, step, step, fill=bg) if bg else "") + _line(0, 0, 0, step, stroke=color, stroke_width=width)
        if cross:
            inner += _line(0, 0, step, 0, stroke=color, stroke_width=width)
        c.defs.append(f'<pattern id="{pid}" patternUnits="userSpaceOnUse" width="{_f(float(step))}" '
                      f'height="{_f(float(step))}" patternTransform="rotate({angle})">{inner}</pattern>')
    return pid


def _wall_shape(c, w, rects, **a) -> str:
    r = rects.get(w.get("id"))
    if r is not None:
        return _rect(c.X(r[0]), c.Y(r[1]), c.L(r[2]), c.L(r[3]), **a)
    (ax, ay), (bx, by) = w["a"], w["b"]
    length = math.hypot(bx - ax, by - ay) or 1
    nx, ny = -(by - ay) / length * w.get("t", 100) / 2, (bx - ax) / length * w.get("t", 100) / 2
    pts = [(ax + nx, ay + ny), (bx + nx, by + ny), (bx - nx, by - ny), (ax - nx, ay - ny)]
    return _tag("polygon", points=" ".join(f"{_f(c.X(x))},{_f(c.Y(y))}" for x, y in pts), **a)


def _base(c, view, door_color=None) -> dict:
    """Рисует стены и проёмы; возвращает наборы объектов вида и прямоугольники стен."""
    m = c.m
    v = _views(m, view)
    ink = c.col("ink")
    shown = v["plain"] + v["demo"] + v["new"]
    rects = _wall_rects(shown)
    v["rects"] = rects
    plain = sorted(v["plain"], key=lambda w: w.get("layer") == "bearing")
    out = [_wall_shape(c, w, rects, fill="none", stroke=ink, stroke_width=0.5) for w in plain]
    for w in plain:
        layer = "bearing" if w.get("layer") == "bearing" else "partition"
        out.append(_wall_shape(c, w, rects, fill=c.col(layer), cls=f"wall {layer}", data_id=w.get("id")))
    for key, color, dash in (("demo", c.col("demolish"), "1.6 0.9"), ("new", c.col("new"), None)):
        if not v[key]:
            continue
        pid = _hatch(c, f"h-{key}", color, bg="#fff")
        for w in v[key]:
            out.append(_wall_shape(c, w, rects, fill=f"url(#{pid})", stroke=color, stroke_width=0.35,
                                   stroke_dasharray=dash, cls=f"wall {key}", data_id=w.get("id")))
    c.body.append(_g(out, cls="walls"))
    for w in shown:
        r = rects.get(w.get("id"))
        if r is not None:
            c.pl.add(c.X(r[0]), c.Y(r[1]), c.X(r[0] + r[2]), c.Y(r[1] + r[3]), "wall")
    for key, mode in (("ops", "normal"), ("ops_demo", "demo"), ("ops_new", "new"), ("infill", "infill")):
        for op in v[key]:
            _opening(c, op, mode, door_color)
    for room in m.get("rooms", []):
        poly = room.get("polygon") or []
        if len(poly) >= 3:
            c.body.append(_tag("polygon", points=" ".join(f"{_f(c.X(x))},{_f(c.Y(y))}" for x, y in poly),
                               fill="none", stroke="none", cls="room", data_id=room.get("id")))
    return v


def _opening(c, op, mode="normal", door_color=None):
    g = _op_geo(c.m, op)
    if g is None:
        return
    ax = g["ax"]
    swap = (lambda a, b: (a, b)) if ax == "h" else (lambda a, b: (b, a))
    conv, cross = (c.X, c.Y) if ax == "h" else (c.Y, c.X)
    lo, hi, cc, ht = conv(g["lo"]), conv(g["hi"]), cross(g["c"]), c.L(g["t"]) / 2
    kind = op.get("type", "opening")
    col = {"demo": c.col("demolish"), "new": c.col("new"), "infill": c.col("infill")}.get(mode, c.col("ink"))
    if mode == "normal" and door_color and kind != "window":
        col = door_color
    dash = "1.2 0.7" if mode == "demo" else None
    x, y = swap(lo, cc - ht - 0.35)
    w, h = swap(hi - lo, 2 * ht + 0.7)
    out = [_rect(x, y, w, h, fill="#fff")]
    fx, fy = swap(lo, cc - ht)
    fw, fh = swap(hi - lo, 2 * ht)
    if mode == "infill":
        pid = _hatch(c, "h-infill", col, bg="#fff", angle=-45)
        out.append(_rect(fx, fy, fw, fh, fill=f"url(#{pid})", stroke=col, stroke_width=0.35))
        c.body.append(_g(out, cls="opening infill", data_id=op.get("id")))
        return
    for p in (lo, hi):
        xa, ya = swap(p, cc - ht)
        xb, yb = swap(p, cc + ht)
        out.append(_line(xa, ya, xb, yb, stroke=col, stroke_width=0.3))
    if kind == "window":
        out.append(_rect(fx, fy, fw, fh, fill="#fff", stroke=col, stroke_width=0.2, stroke_dasharray=dash))
        xa, ya = swap(lo, cc)
        xb, yb = swap(hi, cc)
        out.append(_line(xa, ya, xb, yb, stroke=col, stroke_width=0.2))
    elif kind == "door":
        side = _door_side(c.m, op, g)
        if side is not None and g["hinge"] is not None:
            hp = conv(g["hinge"])
            other = hi if abs(hp - lo) < abs(hp - hi) else lo
            r = hi - lo
            face = cc + side * ht
            hx, hy = swap(hp, face)
            tx, ty = swap(hp, face + side * r)
            jx, jy = swap(other, face)
            sweep = 1 if (tx - hx) * (jy - hy) - (ty - hy) * (jx - hx) > 0 else 0
            out.append(_tag("path", d=f"M {_f(tx)} {_f(ty)} A {_f(r)} {_f(r)} 0 0 {sweep} {_f(jx)} {_f(jy)}",
                            fill="none", stroke=col, stroke_width=0.15, stroke_dasharray=dash))
            out.append(_line(hx, hy, tx, ty, stroke=col, stroke_width=0.45, stroke_dasharray=dash))
            x1, y1 = swap(lo, face)
            x2, y2 = swap(hi, face + side * r)
            c.pl.add(x1, y1, x2, y2, "swing")
        else:
            xa, ya = swap(lo, cc)
            xb, yb = swap(hi, cc)
            out.append(_line(xa, ya, xb, yb, stroke=col, stroke_width=0.45, stroke_dasharray=dash))
    else:
        for s in (-1, 1):
            xa, ya = swap(lo, cc + s * ht)
            xb, yb = swap(hi, cc + s * ht)
            out.append(_line(xa, ya, xb, yb, stroke=col, stroke_width=0.15, stroke_dasharray="0.8 0.6"))
    c.body.append(_g(out, cls=f"opening {kind}", data_id=op.get("id")))


def _fixed(c, ids=False):
    labels = []
    for fx in c.m.get("fixed", []):
        at = fx.get("at")
        if not (isinstance(at, (list, tuple)) and len(at) == 2):
            continue
        r = _fixed_rect(c.m, fx)
        x, y, w, h = c.X(r[0]), c.Y(r[1]), c.L(r[2]), c.L(r[3])
        low = 2.0 if fx.get("kind") in ("riser_drain", "riser_water", "gas_inlet") else 1.2
        if w < low:
            x, w = x - (low - w) / 2, low
        if h < low:
            y, h = y - (low - h) / 2, low
        c.body.append(_g([_fixed_svg(fx.get("kind"), x, y, w, h, c.docs)], cls=f"fixed {fx.get('kind')}",
                         data_id=fx.get("id")))
        c.pl.add(x, y, x + w, y + h, "fixed")
        labels.append((fx, x, y, w, h))
    if ids:
        for fx, x, y, w, h in labels:
            lines = [(str(fx.get("id")), c.ss, False, "#555")]
            bw, bh = _block_size(lines)
            cx, cy = x + w / 2, y + h / 2
            cands = [(cx, y - bh / 2 - 0.5), (cx, y + h + bh / 2 + 0.5), (x - bw / 2 - 0.6, cy), (x + w + bw / 2 + 0.6, cy),
                     (x - bw / 2 - 0.6, y - bh / 2 - 0.3), (x + w + bw / 2 + 0.6, y - bh / 2 - 0.3)]
            _place_block(c, cands, lines, data_id=fx.get("id"))


def _legend_base(c, v, fixed=False):
    d, ink = c.docs, c.col("ink")
    layers = {("bearing" if w.get("layer") == "bearing" else "partition") for w in v["plain"]}
    for layer in ("bearing", "partition"):
        if layer in layers:
            c.legend.append((_sw_rect(c.col(layer), ink), d.t(f"legend.{layer}", c.pack.term("walls", layer))))
    types = {o.get("type") for o in v["ops"] + v["ops_new"] + v["ops_demo"]}
    if "window" in types:
        c.legend.append((_sw_window(ink), d.t("legend.window", c.pack.term("openings", "window"))))
    if "door" in types:
        c.legend.append((_sw_door(ink), d.t("legend.door", c.pack.term("openings", "door"))))
    if fixed:
        seen = []
        for fx in c.m.get("fixed", []):
            if fx.get("kind") not in seen:
                seen.append(fx.get("kind"))
                c.legend.append((_sw_fixed(fx.get("kind"), d), c.pack.term("fixed", fx.get("kind"))))


def _room_name(c, room) -> str:
    return room.get("name") or c.pack.term("roles", room.get("role", "other"))


def _rooms_small(c):
    for room in c.m.get("rooms", []):
        _room_label(c, room, [(_room_name(c, room), c.ss + 0.2, False, "#666")])


# ---------- предметы ----------

def _item(c, it, mode="full", show_id=True):
    rect = it.get("rect")
    if not (isinstance(rect, list) and len(rect) == 4):
        return
    x, y, w, d = rect
    px, py, pw, ph = c.X(x), c.Y(y), c.L(w), c.L(d)
    ink = c.col("ink")
    col = {"ghost": c.col("ghost"), "remove": c.col("demolish")}.get(mode, ink)
    thin = c.col("ghost") if mode == "ghost" else _mix(col, 0.45)
    front = it.get("front", "S")
    W, D = (w, d) if front in ("N", "S") else (d, w)

    def to(u, v):
        if front == "S":
            mx, my = x + u, y + v
        elif front == "N":
            mx, my = x + W - u, y + D - v
        elif front == "E":
            mx, my = x + v, y + W - u
        else:
            mx, my = x + D - v, y + u
        return c.X(mx), c.Y(my)

    def lrect(u1, v1, u2, v2, rx=0.0):
        (ax, ay), (bx, by) = to(u1, v1), to(u2, v2)
        return _rect(min(ax, bx), min(ay, by), abs(bx - ax), abs(by - ay), fill="none", stroke=thin,
                     stroke_width=0.15, rx=float(rx) if rx else None)

    def lell(cu, cv, ru, rv):
        cx, cy = to(cu, cv)
        rx, ry = (ru, rv) if front in ("N", "S") else (rv, ru)
        return _tag("ellipse", cx=float(cx), cy=float(cy), rx=float(c.L(rx)), ry=float(c.L(ry)), fill="none",
                    stroke=thin, stroke_width=0.15)

    def lline(u1, v1, u2, v2):
        (ax, ay), (bx, by) = to(u1, v1), to(u2, v2)
        return _line(ax, ay, bx, by, stroke=thin, stroke_width=0.15)

    out = [_rect(px, py, pw, ph, fill="#fff" if mode != "ghost" else "none", stroke=col,
                 stroke_width=0.3 if mode != "ghost" else 0.18, stroke_dasharray="1.2 0.7" if mode == "remove" else None)]
    kind = it.get("kind")
    if kind in ("bed", "crib"):
        ph_ = min(450, D * 0.25)
        if W >= 1300:
            out += [lrect(W * 0.06, 80, W * 0.47, 80 + ph_, 0.6), lrect(W * 0.53, 80, W * 0.94, 80 + ph_, 0.6)]
        else:
            out.append(lrect(W * 0.12, 80, W * 0.88, 80 + ph_, 0.6))
        out.append(lline(0, 80 + ph_ + 150, W, 80 + ph_ + 150))
    elif kind in ("sofa", "armchair", "office_chair", "chair", "bench"):
        back = min(200, D * 0.25)
        out.append(lline(0, back, W, back))
        if W >= 1000:
            arm = min(160, W * 0.12)
            out += [lline(arm, back, arm, D), lline(W - arm, back, W - arm, D)]
    elif kind in ("toilet", "bidet"):
        out.append(lline(0, D * 0.28, W, D * 0.28))
        out.append(lell(W / 2, D * 0.64, W * 0.4, D * 0.32))
    elif kind == "bathtub":
        out.append(lrect(60, 60, W - 60, D - 60, 1.5))
        out.append(lell(min(250, W * 0.15), D / 2, 35, 35))
    elif kind == "shower":
        out += [lline(0, 0, W, D), lline(0, D, W, 0), lell(W / 2, D / 2, 45, 45)]
    elif kind in ("sink_bath", "sink_kitchen"):
        out.append(lell(W / 2, D * 0.55, W * 0.34, D * 0.3))
        out.append(lell(W / 2, D * 0.14, 25, 25))
    elif kind in ("washer", "dryer", "dishwasher"):
        out.append(lell(W / 2, D / 2, min(W, D) * 0.32, min(W, D) * 0.32))
    elif kind in ("fridge", "boiler"):
        out.append(lline(0, 0, W, D))
    elif kind in ("stove", "oven"):
        for cu, cv in ((0.28, 0.28), (0.72, 0.28), (0.28, 0.72), (0.72, 0.72)):
            out.append(lell(W * cu, D * cv, min(W, D) * 0.13, min(W, D) * 0.13))
    elif kind in ("wardrobe", "storage", "bookcase", "coat_rack"):
        out.append(lline(60, D / 2, W - 60, D / 2))
        n = max(2, int(W / 250))
        out += [lline(W * i / n, D * 0.25, W * i / n, D * 0.75) for i in range(1, n)]
    elif kind in ("kitchen_base", "kitchen_island"):
        out.append(lline(0, D - 40, W, D - 40))
    if mode == "full":
        b = min(1.3, c.L(D) * 0.28) * c.scale
        a = b * 0.7
        tri = [to(W / 2 - a, D - b), to(W / 2 + a, D - b), to(W / 2, D)]
        out.append(_tag("path", d="M " + " L ".join(f"{_f(tx)} {_f(ty)}" for tx, ty in tri) + " Z", fill=ink,
                        cls="front"))
        (ax, ay), (bx, by) = to(0, D), to(W, D)
        out.append(_line(ax, ay, bx, by, stroke=ink, stroke_width=0.55))
    c.pl.add(px, py, px + pw, py + ph, "ghost" if mode == "ghost" else "item")
    if show_id:
        label = str(it.get("id", ""))
        size = c.ts if mode != "ghost" else c.ss
        fit = min((pw - 0.6) / max(_tw(label, 1.0), 0.1), ph - 0.5)
        size = max(1.5, min(size, fit))
        cx, cy = px + pw / 2, py + ph / 2
        if mode == "full" and c.L(D) < 3 * size:  # узкий предмет: сдвигаем номер от знака лицевой стороны
            bx_, by_ = to(W / 2, D * 0.38)
            cx, cy = bx_, by_
        out.append(_txt(cx, cy, label, size, bold=mode != "ghost", fill=col if mode != "full" else None, halo=True))
        tw_ = _tw(label, size)
        c.pl.add(cx - tw_ / 2 - 0.2, cy - size / 2 - 0.1, cx + tw_ / 2 + 0.2, cy + size / 2 + 0.1,
                 "text" if mode != "ghost" else "ghost")
    c.body.append(_g(out, cls=f"item {mode}", data_id=it.get("id"), data_kind=kind))


def _item_size(c, it) -> str:
    w, d = M.item_width(it), M.item_depth(it)
    z = it.get("z")
    if isinstance(z, (list, tuple)) and len(z) == 2 and z[1] > z[0]:
        return c.docs.fmt("format.size3", "{w}×{d}×{h}", w=M.fmt_mm(w), d=M.fmt_mm(d), h=M.fmt_mm(z[1] - z[0]))
    return c.docs.fmt("format.size2", "{w}×{d}", w=M.fmt_mm(w), d=M.fmt_mm(d))


# ---------- инженерные точки ----------

def _point_edge(room, p):
    """Сторона помещения, на которой стоит настенная точка, или None для потолочной и свободной."""
    if p.get("kind") in FREE_KINDS:
        return None
    best = None
    for e in _edges(room):
        along, across = (p["at"][0], p["at"][1]) if e["ax"] == "h" else (p["at"][1], p["at"][0])
        if e["lo"] - 1 <= along <= e["hi"] + 1:
            dist = abs(across - e["c"])
            if best is None or dist < best[0]:
                best = (dist, e)
    if best and best[0] <= (400 if p.get("wall") else 150):
        return best[1]
    return None


def _point_lines(c, p, extra=None, height=True) -> list:
    lines = [(str(p.get("id")), c.ss + 0.2, True, None)]
    parts = []
    if height and isinstance(p.get("z"), (int, float)) and p.get("kind") not in FREE_KINDS:
        parts.append(c.docs.mark("h", "h={v}", v=M.fmt_mm(p["z"])))
    if isinstance(p.get("count"), (int, float)) and p["count"] > 1:
        parts.append(c.docs.mark("count", "×{n}", n=int(p["count"])))
    if extra:
        parts.append(extra)
    if parts:
        lines.append((" ".join(parts), c.ss, False, None))
    return lines


def _room_span(room, ax, fixed, lo, hi):
    """Ближайшие стороны помещения слева и справа (сверху и снизу) от отрезка [lo, hi] на линии fixed."""
    before = after = None
    for e in _edges(room):
        if e["ax"] == ax or not (e["lo"] - 1 <= fixed <= e["hi"] + 1):
            continue
        if e["c"] <= lo + 1 and (before is None or e["c"] > before):
            before = e["c"]
        if e["c"] >= hi - 1 and (after is None or e["c"] < after):
            after = e["c"]
    return before, after


def _points(c, pts, dims=True, label=None, mark_remove=False) -> dict:
    """Рисует точки: знак, подпись, привязки. Возвращает центры знаков по идентификатору."""
    m, r, ink = c.m, c.sym_r, c.col("ink")
    rooms = {room.get("id"): room for room in m.get("rooms", [])}
    label = label or (lambda p: _point_lines(c, p))
    anchored, edge_of, free = {}, {}, []
    for p in pts:
        at = p.get("at")
        if not (isinstance(at, (list, tuple)) and len(at) == 2):
            continue
        room = rooms.get(p.get("room")) or M.room_at(m, at)
        e = _point_edge(room, p) if room else None
        if e is None:
            free.append((p, room))
            continue
        key = (room.get("id"), e["i"])
        edge_of[key] = e
        anchored.setdefault(key, []).append((at[0] if e["ax"] == "h" else at[1], p))
    jobs = []  # (p, cx, cy, n, кандидаты подписи, строки)
    for key, lst in anchored.items():
        e = edge_of[key]
        ax, n = e["ax"], e["n"]
        swap = (lambda a, b: (a, b)) if ax == "h" else (lambda a, b: (b, a))
        conv, cross = (c.X, c.Y) if ax == "h" else (c.Y, c.X)
        face = cross(e["c"])
        lst.sort(key=lambda t: (t[0], _nat(t[1].get("id"))))
        stack_base, k, reach = None, 0, 0.0
        for along, p in lst:
            pa = conv(along)
            if stack_base is not None and abs(pa - stack_base) < 2 * r + 0.4:
                k += 1
            else:
                stack_base, k = pa, 0
            spec = c.docs.symbol(p.get("kind"))
            off = SHAPE_BASE.get(spec.get("shape"), 0.9) * r + 0.15 + k * (2 * r + 0.5)
            cx, cy = swap(pa, face + n * off)
            lines = label(p)
            bw, bh = _block_size(lines)
            ext, span = (bh, bw) if ax == "h" else (bw, bh)
            mid = face + n * max(1.0 + ext / 2, off)
            step = r + 0.6 + span / 2
            cands = [swap(pa + step, mid), swap(pa - step, mid), swap(pa, face + n * (off + r + 0.5 + ext / 2))]
            far = []  # запасные места дальше от знака: к ним ведёт выноска
            for level in (0, 1, 2, 3):
                for shift in (step, -step, step + span + 0.8, -step - span - 0.8, 0.0, 2 * step + span, -2 * step - span):
                    if level or abs(shift) > step + 0.1:
                        far.append(swap(pa + shift, mid + n * level * (ext + 0.6)))
            far.sort(key=lambda q: (q[0] - cx) ** 2 + (q[1] - cy) ** 2)
            cands += far
            reach = max(reach, 1.0 + ext, off + r)
            jobs.append((p, cx, cy, swap(0, n), cands, lines))
        if dims:
            lo, hi = e["lo"], e["hi"]
            alongs = sorted({a for a, _ in lst})
            near = [a for a in alongs if a - lo <= hi - a]
            far = [a for a in alongs if a - lo > hi - a]
            line = face + n * (reach + 1.6)
            if near:
                _chain(c, ax, [(conv(lo), lo)] + [(conv(a), a) for a in near], line, base=face, side=n)
            if far:
                _chain(c, ax, [(conv(a), a) for a in far] + [(conv(hi), hi)], line, base=face, side=n)
    if dims:
        by_room = {}
        for p, room in free:
            if room is not None:
                by_room.setdefault(room.get("id"), []).append(p)
        for rid, plist in by_room.items():
            room = rooms[rid]
            for ax, ia, ic in (("h", 0, 1), ("v", 1, 0)):
                conv, cross = (c.X, c.Y) if ax == "h" else (c.Y, c.X)
                rows = {}
                for p in plist:
                    rows.setdefault(round(p["at"][ic]), []).append(p["at"][ia])
                for fixed, vals in rows.items():
                    vals = sorted(set(vals))
                    before, after = _room_span(room, ax, fixed, vals[0], vals[-1])
                    if before is not None and (after is None or vals[0] - before <= after - vals[-1]):
                        coords = [before] + vals
                    elif after is not None:
                        coords = vals + [after]
                    else:
                        continue
                    _chain(c, ax, [(conv(v), v) for v in coords], cross(fixed), side=-1)
    for p, room in free:
        cx, cy = c.P(p["at"])
        lines = label(p)
        bw, bh = _block_size(lines)
        cands = [(cx + r + 0.7 + bw / 2, cy + r + 0.3 + bh / 2), (cx - r - 0.7 - bw / 2, cy + r + 0.3 + bh / 2),
                 (cx + r + 0.7 + bw / 2, cy - r - 0.3 - bh / 2), (cx - r - 0.7 - bw / 2, cy - r - 0.3 - bh / 2),
                 (cx, cy + r + 0.6 + bh / 2 + 2.6), (cx, cy - r - 0.6 - bh / 2 - 2.6)]
        jobs.append((p, cx, cy, (0, -1), cands, lines))
    centers = {}
    for p, cx, cy, n, cands, lines in jobs:
        spec = c.docs.symbol(p.get("kind"))
        sym = [_symbol(spec, cx, cy, r, n=n, count=p.get("count") or 1, ink=ink)]
        if mark_remove:
            col = c.col("demolish")
            sym += [_line(cx - r, cy - r, cx + r, cy + r, stroke=col, stroke_width=0.35),
                    _line(cx - r, cy + r, cx + r, cy - r, stroke=col, stroke_width=0.35)]
        c.body.append(_g(sym, cls=f"point {p.get('kind')}", data_id=p.get("id")))
        c.pl.add(cx - r, cy - r, cx + r, cy + r, "sym")
        centers[p.get("id")] = (cx, cy)
    for p, cx, cy, n, cands, lines in jobs:
        if not lines:
            continue
        lx, ly = _place_block(c, cands, lines, skip=("item", "ghost", "swing", "line"), data_id=p.get("id"))
        bw, bh = _block_size(lines)
        qx = min(max(cx, lx - bw / 2), lx + bw / 2)
        qy = min(max(cy, ly - bh / 2), ly + bh / 2)
        if math.hypot(qx - cx, qy - cy) > r + 2.2:  # подпись далеко от знака: тонкая выноска
            c.body.append(_line(cx, cy, qx, qy, stroke="#777", stroke_width=0.12, cls="leader"))
    return centers


def _points_table(c, pts) -> list:
    rows = []
    for p in sorted(pts, key=lambda p: _nat(p.get("id"))):
        z = p.get("z")
        rows.append({"id": p.get("id"), "name": c.pack.term("points", p.get("kind")),
                     "z": M.fmt_mm(z) if isinstance(z, (int, float)) else "—",
                     "for": p.get("item") or "", "room": p.get("room") or "", "note": p.get("note") or ""})
    return rows


def _points_legend(c, pts, height=True, count=False):
    seen = []
    for p in pts:
        if p.get("kind") not in seen:
            seen.append(p.get("kind"))
            c.legend.append((_sw_sym(c.docs.symbol(p.get("kind")), c.col("ink")), c.pack.term("points", p.get("kind"))))
    if height and pts:
        c.legend.append((_sw_text(c.docs.mark("h", "h={v}", v=300)), c.docs.t("legend.h")))
    if count and any((p.get("count") or 1) > 1 for p in pts):
        c.legend.append((_sw_text(c.docs.mark("count", "×{n}", n=2)), c.docs.t("legend.count")))
    if pts:
        c.legend.append((_sw_dim(c.col("dim")), c.docs.t("legend.dim")))


def _light_groups(model):
    """Световые группы: светильники, управляемые одним выключателем. (группа по id, список групп)."""
    pts = M.active(model.get("points", []))
    ids = {p.get("id") for p in pts}
    group_of, groups = {}, []
    for sw in sorted((p for p in pts if p.get("kind") == "switch" and p.get("controls")),
                     key=lambda p: _nat(p.get("id"))):
        lights = [t for t in sw["controls"] if t in ids]
        if not lights:
            continue
        n = next((group_of[t] for t in lights if t in group_of), None)
        if n is None:
            groups.append({"n": len(groups) + 1, "switches": [], "lights": []})
            n = len(groups)
        groups[n - 1]["switches"].append(sw.get("id"))
        for t in lights:
            group_of[t] = n
            if t not in groups[n - 1]["lights"]:
                groups[n - 1]["lights"].append(t)
    return group_of, groups


def _groups_table(c, groups) -> list:
    by_id = {p.get("id"): p for p in c.m.get("points", [])}
    rows = []
    for g in groups:
        count = sum(int(by_id.get(t, {}).get("count") or 1) for t in g["lights"])
        rows.append({"group": c.docs.mark("group", "{n}", n=g["n"]), "switch": ", ".join(g["switches"]),
                     "lights": ", ".join(g["lights"]), "count": str(count)})
    return rows


# ---------- строки таблиц (нужны и листам, и альбому) ----------

def rooms_rows(model, pack):
    """Экспликация помещений: (строки, итоговая строка)."""
    docs = Docs(pack)
    mats = {mt.get("id"): mt for mt in model.get("materials", [])}
    rows, total = [], 0.0
    for room in model.get("rooms", []):
        poly = room.get("polygon") or []
        if len(poly) < 3:
            continue
        area = M.room_area_m2(room)
        total += area
        finish = room.get("finish") or {}
        height = _room_height(model, room)
        rows.append({
            "id": room.get("id"), "name": room.get("name") or pack.term("roles", room.get("role", "other")),
            "role": pack.term("roles", room.get("role", "other")), "area": docs.num(area),
            "height": M.fmt_mm(height) if height else "—", "perimeter": docs.num(M.poly_perimeter(poly) / 1000),
            "floor": mats.get(finish.get("floor"), {}).get("code", "—"),
            "walls": mats.get(finish.get("walls"), {}).get("code", "—"),
            "ceiling": mats.get(finish.get("ceiling"), {}).get("code", "—"),
        })
    label = docs.table("rooms").get("total") or docs.table("rooms_full").get("total") or "Σ"
    return rows, {"name": label, "area": docs.num(total)}


def items_rows(model, pack) -> list:
    docs = Docs(pack)
    rooms = {r.get("id"): r for r in model.get("rooms", [])}
    rows = []

    class _C:  # минимальный контекст для _item_size
        pass
    ctx = _C()
    ctx.docs = docs
    for it in sorted(M.active(model.get("items", [])), key=lambda i: _nat(i.get("id"))):
        if not (isinstance(it.get("rect"), list) and len(it["rect"]) == 4):
            continue
        room = rooms.get(it.get("room"), {})
        rows.append({"id": it.get("id"), "name": it.get("name") or pack.term("items", it.get("kind", "other")),
                     "kind": pack.term("items", it.get("kind", "other")), "size": _item_size(ctx, it),
                     "room": f"{room.get('id', '')} {room.get('name', '')}".strip(),
                     "status": docs.t(f"text.item_{_status(it)}", _status(it))})
    return rows


def door_hinge_side(model, op):
    """'left' или 'right' при взгляде со стороны, куда открывается полотно; None, если не определить."""
    g = _op_geo(model, op)
    if g is None or g["hinge"] is None or op.get("type") != "door":
        return None
    s = _door_side(model, op, g)
    if s is None:
        return None
    h = g["hinge"] - (g["lo"] + g["hi"]) / 2
    right = h * s > 0 if g["ax"] == "h" else h * -s > 0
    return "right" if right else "left"


def doors_rows(model, pack) -> list:
    docs = Docs(pack)
    rooms = {r.get("id"): r for r in model.get("rooms", [])}
    walls = {w.get("id"): w for w in model.get("walls", [])}
    rows = []
    for op in sorted(M.active(model.get("openings", [])), key=lambda o: _nat(o.get("id"))):
        wall = walls.get(op.get("wall"))
        if op.get("type") == "window" or wall is None or _status(wall) == "demolish":
            continue
        head, sill = op.get("head"), op.get("sill") or 0
        width = M.fmt_mm(op.get("width", 0))
        size = docs.fmt("format.size2", "{w}×{d}", w=width, d=M.fmt_mm(head - sill)) if isinstance(head, (int, float)) else width
        side = door_hinge_side(model, op)
        target = op.get("opens_to")
        if target == "out":
            opens = docs.t("text.opens_out", "out")
        elif target in rooms:
            opens = f"{target} {rooms[target].get('name', '')}".strip()
        else:
            opens = "—"
        rows.append({"id": op.get("id"), "type": pack.term("openings", op.get("type", "opening")), "size": size,
                     "wall_t": M.fmt_mm(wall.get("t", 0)),
                     "hinge": docs.t(f"text.hinge_{side}", side) if side else docs.t("text.hinge_none", "—"),
                     "opens_to": opens, "status": docs.t(f"text.status_{_status(op)}", _status(op)),
                     "note": docs.t("text.entrance", "entrance") if op.get("entrance") else ""})
    return rows


# ---------- листы ----------

def _sheet_survey(c):
    m, d = c.m, c.docs
    v = _base(c, "asis")
    walls, ops = v["plain"], v["ops"]
    _fixed(c, ids=True)
    unconfirmed = False
    for w in walls:
        r = v["rects"].get(w.get("id"))
        if r is not None and w.get("basis", "unknown") in UNCONFIRMED:
            cx, cy = c.X(r[0] + r[2] / 2), c.Y(r[1] + r[3] / 2)
            size = c.ts + 0.8
            c.body.append(_txt(cx, cy, d.mark("unconfirmed", "?"), size, bold=True, fill=c.col("unconfirmed"), halo=True))
            c.pl.add(cx - size / 2, cy - size / 2, cx + size / 2, cy + size / 2, "text")
            unconfirmed = True
    for room in m.get("rooms", []):
        infos = []
        for e in _edges(room):
            ws = _edge_walls(e, walls)
            infos.append((e, _edge_breaks(m, e, ws, ops), _edge_outside(c, e, ws)))
        groups = {}
        for i, (e, br, outside) in enumerate(infos):
            groups.setdefault((e["ax"], round(e["lo"]), round(e["hi"])), []).append(i)
        with_total = {min(g, key=lambda i: (not infos[i][2], bool(infos[i][1]))) for g in groups.values()}
        for i, (e, br, outside) in enumerate(infos):
            ax, n = e["ax"], e["n"]
            conv, cross = (c.X, c.Y) if ax == "h" else (c.Y, c.X)
            face = cross(e["c"])
            rows = []
            if br:
                coords = {e["lo"], e["hi"]}
                for lo, hi, _ in br:
                    coords |= {lo, hi}
                rows.append(sorted(coords))
            if i in with_total:
                rows.append([e["lo"], e["hi"]])
            shift = 0.0
            if rows and not outside:  # ряд у стены не должен идти по стояку или вентканалу
                swap = (lambda a, b: (a, b)) if ax == "h" else (lambda a, b: (b, a))
                for shift in (0.0, 5.0, 10.0):
                    pos = face + n * (4.5 + shift)
                    a1, a2 = sorted((pos - n * 2.8, pos + n * 0.4))
                    x1, y1 = swap(conv(e["lo"]), a1)
                    x2, y2 = swap(conv(e["hi"]), a2)
                    if c.pl.cost(x1, y1, x2, y2, skip=("wall", "swing", "dim", "line", "text", "item", "ghost")) <= 0:
                        break
            for k, coords in enumerate(rows):
                line = c.out_row(ax, n, k) if outside else face + n * (4.5 + shift + 5 * k)
                _chain(c, ax, [(conv(val), val) for val in coords], line, base=face, side=-n)
    accent = c.col("accent")
    for op in sorted(ops, key=lambda o: _nat(o.get("id"))):
        g = _op_geo(m, op)
        if g is None:
            continue
        ax = g["ax"]
        swap = (lambda a, b: (a, b)) if ax == "h" else (lambda a, b: (b, a))
        conv, cross = (c.X, c.Y) if ax == "h" else (c.Y, c.X)
        mid, cc, ht = conv((g["lo"] + g["hi"]) / 2), cross(g["c"]), c.L(g["t"]) / 2
        head, sill = op.get("head"), op.get("sill")
        if op.get("type") == "window":
            lines = [(str(op.get("id")) + ("  " + d.mark("sill", "hs={v}", v=M.fmt_mm(sill)) if isinstance(sill, (int, float)) else ""),
                      c.ss, False, accent)]
            if isinstance(head, (int, float)) and isinstance(sill, (int, float)):
                lines.append((d.mark("window_h", "hw={v}", v=M.fmt_mm(head - sill)), c.ss, False, accent))
        else:
            text = str(op.get("id"))
            if isinstance(head, (int, float)):
                text += "  " + d.mark("door_h", "h={v}", v=M.fmt_mm(head - (sill or 0)))
            lines = [(text, c.ss, False, accent)]
        bw, bh = _block_size(lines)
        rot = ax == "v"
        lo_lim, hi_lim = (c.bb[1], c.bb[3]) if ax == "h" else (c.bb[0], c.bb[2])
        out_side = -1 if abs(g["c"] - g["t"] / 2 - lo_lim) <= 2 else (1 if abs(g["c"] + g["t"] / 2 - hi_lim) <= 2 else 0)
        cands = []
        if op.get("type") == "window":
            if out_side:
                row = c.out_row(ax, -out_side, 2)
                cands.append(swap(mid, row + out_side * (bh / 2 - 0.8)))
            for s in ((-out_side,) if out_side else (1, -1)):
                cands += [swap(mid, cc + s * (ht + off + bh / 2)) for off in (11, 6.5, 15.5)]
        else:
            side = _door_side(m, op, g)
            leaf = c.L(op.get("width", 0))
            order = (-side, side) if side else (1, -1)
            for s in order:
                near = ht + (leaf + 1.2 if side and s == side else 0)
                cands += [swap(mid, cc + s * (near + off + bh / 2)) for off in (1.0, 6.2, 11.2)]
        _place_block(c, cands, lines, rot=rot, skip=("item", "ghost", "line"), data_id=op.get("id"))
    for room in m.get("rooms", []):
        lines = [(_room_name(c, room), c.ts + 0.2, True, None), (d.area(M.room_area_m2(room)), c.ts, False, accent)]
        height = _room_height(m, room)
        if height:
            lines.append((d.mark("ceiling", "H={v}", v=M.fmt_mm(height)), c.ss, False, None))
        _room_label(c, room, lines)
    _legend_base(c, v, fixed=True)
    c.legend.append((_sw_text(d.area(12.5), accent, 2.0), d.t("legend.area")))
    c.legend.append((_sw_text(d.mark("ceiling", "H={v}", v=2700), None, 2.0), d.t("legend.ceiling")))
    if any(o.get("type") == "window" for o in ops):
        c.legend.append((_sw_text(d.mark("sill", "hs={v}", v=800), accent, 2.0), d.t("legend.sill")))
        c.legend.append((_sw_text(d.mark("window_h", "hw={v}", v=1400), accent, 2.0), d.t("legend.window_h")))
    if any(o.get("type") != "window" for o in ops):
        c.legend.append((_sw_text(d.mark("door_h", "h={v}", v=2100), accent, 2.0), d.t("legend.door_h")))
    if unconfirmed:
        c.legend.append((_sw_text(d.mark("unconfirmed", "?"), c.col("unconfirmed"), 3.0), d.t("legend.unconfirmed")))
    c.legend.append((_sw_dim(c.col("dim")), d.t("legend.dim")))
    if any(M.wall_axis(w) is None for w in walls):
        c.warn("в модели есть косые стены: они нарисованы без размеров")


def _sheet_demolition(c):
    m, d = c.m, c.docs
    red = c.col("demolish")
    v = _base(c, "demolition")
    _fixed(c)
    rows = []
    for it in m.get("items", []):
        if _status(it) == "existing":
            _item(c, it, "ghost", show_id=False)
    for w in sorted(v["demo"], key=lambda w: _nat(w.get("id"))):
        r = v["rects"].get(w.get("id"))
        name = f"{c.pack.term('walls', 'partition')}, {c.pack.term('wall_materials', w.get('material', 'unknown'))}"
        if r is None:
            rows.append({"id": w.get("id"), "name": name, "size": M.fmt_mm(M.wall_len(w))})
            continue
        ax = M.wall_axis(w)
        length = r[2] if ax == "h" else r[3]
        rows.append({"id": w.get("id"), "name": name,
                     "size": d.fmt("format.size2", "{w}×{d}", w=M.fmt_mm(length), d=M.fmt_mm(w.get("t", 0)))})
        lines = [(str(w.get("id")), c.ts, True, red)]
        bw, bh = _block_size(lines)
        if ax == "h":
            _chain(c, "h", [(c.X(r[0]), r[0]), (c.X(r[0] + r[2]), r[0] + r[2])], c.Y(r[1]) - 4, base=c.Y(r[1]),
                   side=-1, color=red)
            cx = c.X(r[0] + r[2] / 2)
            cands = [(cx, c.Y(r[1] + r[3]) + 1 + bh / 2), (cx, c.Y(r[1]) - 8 - bh / 2)]
        else:
            _chain(c, "v", [(c.Y(r[1]), r[1]), (c.Y(r[1] + r[3]), r[1] + r[3])], c.X(r[0]) - 4, base=c.X(r[0]),
                   side=-1, color=red)
            cy = c.Y(r[1] + r[3] / 2)
            cands = [(c.X(r[0] + r[2]) + 1 + bw / 2, cy), (c.X(r[0]) - 8 - bw / 2, cy)]
        _place_block(c, cands, lines, skip=("item", "ghost", "swing", "line"), data_id=w.get("id"))
    for op in sorted(v["ops_demo"], key=lambda o: _nat(o.get("id"))):
        head, sill = op.get("head"), op.get("sill") or 0
        size = M.fmt_mm(op.get("width", 0))
        if isinstance(head, (int, float)):
            size = d.fmt("format.size2", "{w}×{d}", w=size, d=M.fmt_mm(head - sill))
        rows.append({"id": op.get("id"), "name": c.pack.term("openings", op.get("type", "opening")), "size": size})
        g = _op_geo(m, op)
        if g is not None:
            swap = (lambda a, b: (a, b)) if g["ax"] == "h" else (lambda a, b: (b, a))
            conv, cross = (c.X, c.Y) if g["ax"] == "h" else (c.Y, c.X)
            mid, cc, ht = conv((g["lo"] + g["hi"]) / 2), cross(g["c"]), c.L(g["t"]) / 2
            lines = [(str(op.get("id")), c.ss + 0.2, True, red)]
            bw, bh = _block_size(lines)
            ext = bh if g["ax"] == "h" else bw
            side = _door_side(m, op, g) or 1
            cands = [swap(mid, cc - side * (ht + 1 + ext / 2)), swap(mid, cc + side * (ht + 1 + ext / 2)),
                     swap(mid, cc - side * (ht + 6 + ext / 2))]
            _place_block(c, cands, lines, skip=("item", "ghost", "swing", "line"), data_id=op.get("id"))
    removed_items = [it for it in m.get("items", []) if _status(it) == "remove"]
    for it in sorted(removed_items, key=lambda i: _nat(i.get("id"))):
        _item(c, it, "remove")
        rows.append({"id": it.get("id"), "name": it.get("name") or c.pack.term("items", it.get("kind", "other")),
                     "size": _item_size(c, it)})
    removed_points = [p for p in m.get("points", []) if _status(p) == "remove"]
    if removed_points:
        _points(c, removed_points, dims=False, label=lambda p: [(str(p.get("id")), c.ss + 0.2, True, red)],
                mark_remove=True)
        for p in sorted(removed_points, key=lambda p: _nat(p.get("id"))):
            rows.append({"id": p.get("id"), "name": c.pack.term("points", p.get("kind")), "size": ""})
    _rooms_small(c)
    _legend_base(c, v)
    if v["demo"]:
        c.legend.append((_sw_rect("#fff", red, "1.6 0.9", c.uid("h-demo")), d.t("legend.demolish_wall")))
    if v["ops_demo"]:
        c.legend.append((_sw_line(red, 0.45, "1.2 0.7"), d.t("legend.demolish_opening")))
    if removed_items:
        c.legend.append((_sw_rect("#fff", red, "1.2 0.7"), d.t("legend.remove_item")))
    if removed_points:
        c.legend.append((_sw_text("×", red, 3.2), d.t("legend.remove_point")))
    c.legend.append((_sw_dim(red), d.t("legend.dim")))
    c.tables.append(("demolition", rows, None))


def _sheet_construction(c):
    m, d = c.m, c.docs
    green = c.col("new")
    v = _base(c, "construction")
    _fixed(c)
    rects = v["rects"]
    all_walls = v["plain"] + v["new"]
    rows = []
    for w in sorted(v["new"], key=lambda w: _nat(w.get("id"))):
        material = c.pack.term("wall_materials", w.get("material", "unknown"))
        r = rects.get(w.get("id"))
        if r is None:
            rows.append({"id": w.get("id"), "name": material, "size": M.fmt_mm(M.wall_len(w))})
            c.warn(f"косая стена {w.get('id')} нарисована без размеров")
            continue
        ax = M.wall_axis(w)
        oa = "v" if ax == "h" else "h"
        conv, cross = (c.X, c.Y) if ax == "h" else (c.Y, c.X)
        lo, hi = (r[0], r[0] + r[2]) if ax == "h" else (r[1], r[1] + r[3])
        f1, f2 = (r[1], r[1] + r[3]) if ax == "h" else (r[0], r[0] + r[2])
        rows.append({"id": w.get("id"), "name": material,
                     "size": d.fmt("format.size2", "{w}×{d}", w=M.fmt_mm(hi - lo), d=M.fmt_mm(w.get("t", 0)))})
        spans = []
        for op in v["ops_new"] + v["ops"]:
            if op.get("wall") == w.get("id"):
                g = _op_geo(m, op)
                if g is not None:
                    spans.append((g["lo"], g["hi"]))
        coords = {lo, hi}
        for a, b in spans:
            coords |= {max(lo, a), min(hi, b)}
        _chain(c, ax, [(conv(val), val) for val in sorted(coords)], cross(f1) - 4.5, base=cross(f1), side=-1, color=green)
        probe = next((lo + (hi - lo) * k for k in (0.3, 0.7, 0.15, 0.85, 0.5)
                      if not any(a - 50 <= lo + (hi - lo) * k <= b + 50 for a, b in spans)), lo + (hi - lo) * 0.3)
        before = after = None
        for o in all_walls:
            q = rects.get(o.get("id"))
            if o is w or q is None:
                continue
            qlo, qhi = (q[0], q[0] + q[2]) if ax == "h" else (q[1], q[1] + q[3])
            q1, q2 = (q[1], q[1] + q[3]) if ax == "h" else (q[0], q[0] + q[2])
            if not (qlo - 1 <= probe <= qhi + 1):
                continue
            if q2 <= f1 + 1 and (before is None or q2 > before):
                before = q2
            if q1 >= f2 - 1 and (after is None or q1 < after):
                after = q1
        cross_pts = [val for val in (before, f1, f2, after) if val is not None]
        _chain(c, oa, [(cross(val), val) for val in cross_pts], conv(probe), side=-1, color=green)
        lines = [(str(w.get("id")), c.ts, True, green),
                 (f"{material} {d.mark('thickness', 't={v}', v=M.fmt_mm(w.get('t', 0)))}", c.ss, False, green)]
        bw, bh = _block_size(lines)
        ext = bh if ax == "h" else bw
        swap = (lambda a, b: (a, b)) if ax == "h" else (lambda a, b: (b, a))
        mid = conv((lo + hi) / 2)
        cands = [swap(mid, cross(f2) + 1.2 + ext / 2), swap(conv(lo + (hi - lo) * 0.75), cross(f2) + 1.2 + ext / 2),
                 swap(mid, cross(f1) - 8.5 - ext / 2), swap(mid, cross(f2) + 6 + ext / 2)]
        _place_block(c, cands, lines, skip=("item", "ghost", "swing", "line"), data_id=w.get("id"))
    done = set()
    for op in sorted(v["ops_new"] + v["infill"], key=lambda o: _nat(o.get("id"))):
        g = _op_geo(m, op)
        infill = op in v["infill"]
        head, sill = op.get("head"), op.get("sill") or 0
        size = M.fmt_mm(op.get("width", 0))
        if isinstance(head, (int, float)):
            size = d.fmt("format.size2", "{w}×{d}", w=size, d=M.fmt_mm(head - sill))
        name = d.t("legend.infill") if infill else f"{d.t('legend.new_opening')}: {c.pack.term('openings', op.get('type', 'opening'))}"
        rows.append({"id": op.get("id"), "name": name, "size": size})
        if g is None:
            continue
        swap = (lambda a, b: (a, b)) if g["ax"] == "h" else (lambda a, b: (b, a))
        conv, cross = (c.X, c.Y) if g["ax"] == "h" else (c.Y, c.X)
        for room in m.get("rooms", []):
            hit = None
            for e in _edges(room):
                if e["ax"] != g["ax"] or (g["wall"].get("id"), e["i"], room.get("id")) in done:
                    continue
                ws = [w for w in _edge_walls(e, all_walls) if w.get("id") == g["wall"].get("id")]
                br = _edge_breaks(m, e, ws, [op])
                if br and g["wall"] not in v["new"]:
                    hit = (e, br[0])
                    break
            if hit:
                e, (blo, bhi, _) = hit
                face = cross(e["c"])
                _chain(c, e["ax"], [(conv(val), val) for val in (e["lo"], blo, bhi, e["hi"])],
                       face + e["n"] * 4.5, base=face, side=-e["n"], color=green)
                break
        mid, cc, ht = conv((g["lo"] + g["hi"]) / 2), cross(g["c"]), c.L(g["t"]) / 2
        lines = [(str(op.get("id")), c.ss + 0.2, True, green)]
        bw, bh = _block_size(lines)
        ext = bh if g["ax"] == "h" else bw
        side = _door_side(m, op, g) or 1
        cands = [swap(mid, cc - side * (ht + 6.5 + ext / 2)), swap(mid, cc + side * (ht + 6.5 + ext / 2)),
                 swap(mid, cc - side * (ht + 11 + ext / 2))]
        _place_block(c, cands, lines, skip=("item", "ghost", "swing", "line"), data_id=op.get("id"))
    _rooms_small(c)
    _legend_base(c, v)
    if v["new"]:
        c.legend.append((_sw_rect("#fff", green, None, c.uid("h-new")), d.t("legend.new_wall")))
    if v["ops_new"]:
        c.legend.append((_sw_line(green, 0.45), d.t("legend.new_opening")))
    if v["infill"]:
        c.legend.append((_sw_rect("#fff", c.col("infill"), None, c.uid("h-infill")), d.t("legend.infill")))
    c.legend.append((_sw_dim(green), d.t("legend.dim")))
    c.tables.append(("construction", rows, None))


def _sheet_furniture(c):
    m, d = c.m, c.docs
    v = _base(c, "after")
    _fixed(c)
    for it in sorted(M.active(m.get("items", [])), key=lambda i: _nat(i.get("id"))):
        _item(c, it, "full")
    for room in m.get("rooms", []):
        _room_label(c, room, [(f"{room.get('id')}  {_room_name(c, room)}", c.ts, True, None),
                              (d.area(M.room_area_m2(room)), c.ts, False, None)])
    _legend_base(c, v, fixed=True)
    c.legend.append((_sw_item(c.col("ink")), d.t("legend.front")))
    rows, total = rooms_rows(m, c.pack)
    c.tables.append(("rooms", rows, total))
    c.tables.append(("items", items_rows(m, c.pack), None))


def _ghost_items(c, ids=True, full=()):
    for it in sorted(M.active(c.m.get("items", [])), key=lambda i: _nat(i.get("id"))):
        if it.get("id") in full:
            _item(c, it, "full")
        else:
            _item(c, it, "ghost", show_id=ids)


def _sheet_doors(c):
    m, d = c.m, c.docs
    accent = c.col("accent")
    v = _base(c, "after", door_color=accent)
    _fixed(c)
    _ghost_items(c, ids=False)
    for op in sorted(v["ops"], key=lambda o: _nat(o.get("id"))):
        if op.get("type") == "window":
            continue
        g = _op_geo(m, op)
        if g is None:
            continue
        ax = g["ax"]
        swap = (lambda a, b: (a, b)) if ax == "h" else (lambda a, b: (b, a))
        conv, cross = (c.X, c.Y) if ax == "h" else (c.Y, c.X)
        mid, cc, ht = conv((g["lo"] + g["hi"]) / 2), cross(g["c"]), c.L(g["t"]) / 2
        side = _door_side(m, op, g) or 1
        _chain(c, ax, [(conv(g["lo"]), g["lo"]), (conv(g["hi"]), g["hi"])], cc - side * (ht + 2.6),
               base=cc - side * ht, side=-side, color=accent)
        lines = [(str(op.get("id")), c.ts, True, accent)]
        bw, bh = _block_size(lines)
        ext = bh if ax == "h" else bw
        cands = [swap(mid, cc - side * (ht + 7.2 + ext / 2)), swap(mid, cc + side * (ht + c.L(op.get("width", 0)) + 2 + ext / 2)),
                 swap(mid, cc - side * (ht + 11 + ext / 2))]
        _place_block(c, cands, lines, skip=("item", "ghost", "swing", "line"), box=accent, data_id=op.get("id"))
    _rooms_small(c)
    _legend_base(c, v)
    c.legend.append((_sw_text("D1", accent), d.t("legend.door_mark")))
    c.legend.append((_sw_dim(accent), d.t("legend.dim")))
    c.tables.append(("doors", doors_rows(m, c.pack), None))


def _sheet_plumbing(c):
    m = c.m
    v = _base(c, "after")
    _fixed(c)
    wet = {it.get("id") for it in m.get("items", [])
           if it.get("kind") in WET_ITEMS or {"water", "drain", "gas"} & set(it.get("needs") or [])}
    pts = [p for p in M.active(m.get("points", [])) if p.get("kind") in WATER_KINDS]
    _ghost_items(c, ids=True, full=wet)
    _points(c, pts)
    _rooms_small(c)
    seen = []
    for fx in m.get("fixed", []):
        if fx.get("kind") in ("riser_drain", "riser_water", "gas_inlet", "vent") and fx.get("kind") not in seen:
            seen.append(fx.get("kind"))
            c.legend.append((_sw_fixed(fx.get("kind"), c.docs), c.pack.term("fixed", fx.get("kind"))))
    _points_legend(c, pts)
    c.tables.append(("points", _points_table(c, pts), None))


def _sheet_sockets(c):
    m = c.m
    _base(c, "after")
    _fixed(c)
    pts = [p for p in M.active(m.get("points", [])) if p.get("kind") in SOCKET_KINDS]
    _ghost_items(c)
    _points(c, pts)
    _rooms_small(c)
    _points_legend(c, pts, count=True)
    if any(fx.get("kind") == "panel" for fx in m.get("fixed", [])):
        c.legend.append((_sw_fixed("panel", c.docs), c.pack.term("fixed", "panel")))
    c.tables.append(("points", _points_table(c, pts), None))


def _sheet_lighting(c):
    m, d = c.m, c.docs
    _base(c, "after")
    _fixed(c)
    pts = [p for p in M.active(m.get("points", [])) if p.get("kind") in LIGHT_KINDS]
    group_of, groups = _light_groups(m)
    _ghost_items(c, ids=False)

    def label(p):
        n = group_of.get(p.get("id"))
        return _point_lines(c, p, extra=d.mark("group", "{n}", n=n) if n else None)
    _points(c, pts, label=label)
    _rooms_small(c)
    _points_legend(c, pts, height=any(p.get("kind") != "light_ceiling" for p in pts))
    if groups:
        c.legend.append((_sw_text(d.mark("group", "{n}", n=1)), d.t("legend.group")))
    c.tables.append(("groups", _groups_table(c, groups), None))


def _sheet_switches(c):
    m, d = c.m, c.docs
    _base(c, "after")
    _fixed(c)
    active = M.active(m.get("points", []))
    lights = [p for p in active if p.get("kind") in LIGHT_KINDS]
    switches = [p for p in active if p.get("kind") == "switch"]
    group_of, groups = _light_groups(m)
    sw_group = {sid: g["n"] for g in groups for sid in g["switches"]}
    _ghost_items(c, ids=False)
    link_at = len(c.body)
    centers = _points(c, lights, dims=False, label=lambda p: [(str(p.get("id")), c.ss, False, "#555")])

    def label(p):
        n = sw_group.get(p.get("id"))
        return _point_lines(c, p, extra=d.mark("group", "{n}", n=n) if n else None)
    centers.update(_points(c, switches, label=label))
    links = []
    for sw in switches:
        for target in sw.get("controls") or []:
            if sw.get("id") in centers and target in centers:
                (x1, y1), (x2, y2) = centers[sw["id"]], centers[target]
                length = math.hypot(x2 - x1, y2 - y1) or 1
                qx = (x1 + x2) / 2 - (y2 - y1) / length * length * 0.16
                qy = (y1 + y2) / 2 + (x2 - x1) / length * length * 0.16
                links.append(_tag("path", d=f"M {_f(x1)} {_f(y1)} Q {_f(qx)} {_f(qy)} {_f(x2)} {_f(y2)}",
                                  data_from=sw.get("id"), data_to=target))
    if links:
        c.body.insert(link_at, _g(links, cls="links", fill="none", stroke=c.col("link"), stroke_width=0.25,
                                  stroke_dasharray="1.4 0.8"))
    _rooms_small(c)
    _points_legend(c, switches + lights)
    if links:
        c.legend.append((_sw_line(c.col("link"), 0.25, "1.4 0.8"), d.t("legend.link")))
    if groups:
        c.legend.append((_sw_text(d.mark("group", "{n}", n=1)), d.t("legend.group")))
    c.tables.append(("groups", _groups_table(c, groups), None))


def _sheet_floor_heating(c):
    m, d = c.m, c.docs
    col = c.col("heating")
    pid = _hatch(c, "h-heat", col, step=2.2, bg=_mix(col, 0.85), cross=True)
    rows, total, fills, zones = [], 0.0, [], []
    for room in m.get("rooms", []):
        for i, z in enumerate(_zones(room)):
            poly = z["polygon"]
            fills.append(_tag("polygon", points=" ".join(f"{_f(c.X(x))},{_f(c.Y(y))}" for x, y in poly),
                              fill=f"url(#{pid})", stroke=col, stroke_width=0.3, cls="heating",
                              data_id=f"{room.get('id')}.fh{i + 1}"))
            area = round(M.poly_area(poly) / 1e6, 2)
            total += area
            zones.append((room, poly, area))
            rows.append({"room": f"{room.get('id')} {_room_name(c, room)}",
                         "source": d.t(f"text.heating_{z.get('source')}", str(z.get("source", ""))), "area": d.num(area)})
    c.body.append(_g(fills, cls="heating-zones"))
    v = _base(c, "after")
    _fixed(c)
    _ghost_items(c, ids=False)
    for room, poly, area in zones:
        x, y, w, h = M.bbox(poly)
        c.pl.add(c.X(x), c.Y(y), c.X(x + w), c.Y(y + h), "item")
        # цепочки идут не через центр зоны, чтобы их числа не встречались друг с другом и с площадью
        cx, cy = x + w * 0.28, y + h * 0.28
        before, after = _room_span(room, "h", cy, x, x + w)
        _chain(c, "h", [(c.X(val), val) for val in (before, x, x + w, after) if val is not None], c.Y(cy), side=-1, color=col)
        before, after = _room_span(room, "v", cx, y, y + h)
        _chain(c, "v", [(c.Y(val), val) for val in (before, y, y + h, after) if val is not None], c.X(cx), side=-1, color=col)
        lines = [(d.area(area), c.ts, True, col)]
        bw, bh = _block_size(lines)
        px, py = c.X(x + w * 0.64), c.Y(y + h * 0.66)
        _place_block(c, [(px, py), (px, py + bh + 1), (px - bw / 2, py), (c.X(x + w / 2), c.Y(y + h) + bh / 2 + 1)], lines,
                     skip=("item", "ghost", "swing", "line"))
    pts = [p for p in M.active(m.get("points", [])) if p.get("kind") in HEATING_KINDS]
    _points(c, pts)
    _rooms_small(c)
    c.legend.append((_sw_rect(_mix(col, 0.85), col, None, pid), d.t("legend.heating_zone")))
    _points_legend(c, pts)
    if not pts:
        c.legend.append((_sw_dim(col), d.t("legend.dim")))
    c.tables.append(("heating", rows, {"room": d.table("heating").get("total", "Σ"), "area": d.num(total)}))


def _sheet_surface(c, surface, mat_kind, table_name):
    """Общая часть планов полов и потолков: заливка по материалу, код, площадь."""
    m, d = c.m, c.docs
    mats = [mt for mt in m.get("materials", []) if mt.get("kind") == mat_kind]
    by_id = {mt.get("id"): (i, mt) for i, mt in enumerate(mats)}
    palette = d.palette()
    fills, areas, pattern_of = [], {}, {}
    for room in m.get("rooms", []):
        poly = room.get("polygon") or []
        hit = by_id.get((room.get("finish") or {}).get(surface))
        if len(poly) < 3 or hit is None:
            continue
        i, mt = hit
        color = palette[i % len(palette)]
        if mt.get("id") not in pattern_of:
            tile = mt.get("tile") if isinstance(mt.get("tile"), dict) else None
            if surface == "ceiling":
                pattern_of[mt.get("id")] = (_mix(color, 0.6), None)
            elif tile and tile.get("w") and tile.get("h"):
                pid = c.uid(f"m-{mt.get('id')}")
                tw_ = max(c.L(tile["w"] + tile.get("joint", 0)), 0.9)
                th_ = max(c.L(tile["h"] + tile.get("joint", 0)), 0.9)
                c.defs.append(f'<pattern id="{pid}" patternUnits="userSpaceOnUse" width="{_f(tw_)}" height="{_f(th_)}">'
                              + _rect(0, 0, tw_, th_, fill=_mix(color, 0.72))
                              + _tag("path", d=f"M 0 0 H {_f(tw_)} M 0 0 V {_f(th_)}", fill="none", stroke=_mix(color, 0.05),
                                     stroke_width=0.18) + "</pattern>")
                pattern_of[mt.get("id")] = (f"url(#{pid})", pid)
            else:
                pid = _hatch(c, f"m-{mt.get('id')}", _mix(color, 0.1), step=2.4, angle=(45, 135, 0, 90)[i % 4],
                             width=0.14, bg=_mix(color, 0.72))
                pattern_of[mt.get("id")] = (f"url(#{pid})", pid)
        fills.append(_tag("polygon", points=" ".join(f"{_f(c.X(x))},{_f(c.Y(y))}" for x, y in poly),
                          fill=pattern_of[mt.get("id")][0], stroke="none", cls=f"surface {surface}",
                          data_id=room.get("id"), data_material=mt.get("id")))
        areas[mt.get("id")] = areas.get(mt.get("id"), 0.0) + M.room_area_m2(room)
    c.body.append(_g(fills, cls="surfaces"))
    v = _base(c, "after")
    _fixed(c)
    accent = c.col("accent")
    for room in m.get("rooms", []):
        hit = by_id.get((room.get("finish") or {}).get(surface))
        lines = [(hit[1].get("code") or hit[1].get("id") if hit else "—", c.ts + 0.4, True, accent),
                 (_room_name(c, room), c.ss + 0.2, False, None), (d.area(M.room_area_m2(room)), c.ts, False, None)]
        if surface == "ceiling":
            height = _room_height(m, room)
            if height:
                lines.append((d.mark("ceiling", "H={v}", v=M.fmt_mm(height)), c.ss + 0.2, False, None))
        _room_label(c, room, lines, box="#888")
    rows, total = [], 0.0
    for mt in mats:
        if mt.get("id") not in areas:
            continue
        fill, pid = pattern_of[mt.get("id")]
        swatch = _sw_rect(fill if pid is None else "#fff", c.col("ink"), None, pid)
        c.legend.append((swatch, f"{mt.get('code') or mt.get('id')} — {mt.get('name', '')}"))
        rows.append({"code": mt.get("code") or mt.get("id"), "name": mt.get("name", ""), "area": d.num(areas[mt["id"]])})
        total += areas[mt["id"]]
    if surface == "ceiling":
        c.legend.append((_sw_text(d.mark("ceiling", "H={v}", v=2700), None, 2.0), d.t("legend.ceiling")))
    c.legend.append((_sw_text(d.area(12.5), None, 2.0), d.t("legend.area")))
    c.tables.append((table_name, rows, {"name": d.table(table_name).get("total", "Σ"), "area": d.num(total)}))
    return v


def _sheet_floors(c):
    _sheet_surface(c, "floor", "floor", "floors")


def _sheet_ceilings(c):
    _sheet_surface(c, "ceiling", "ceiling", "ceilings")


def _sheet_wall_finish(c):
    m, d = c.m, c.docs
    v = _base(c, "after")
    _fixed(c)
    mats = [mt for mt in m.get("materials", []) if mt.get("kind") == "wall"]
    by_id = {mt.get("id"): (i, mt) for i, mt in enumerate(mats)}
    colors = d.palette("lines")
    inset = 1.3
    lengths, segs = {}, []
    for room in m.get("rooms", []):
        hit = by_id.get((room.get("finish") or {}).get("walls"))
        poly = room.get("polygon") or []
        if len(poly) < 3:
            continue
        color = colors[hit[0] % len(colors)] if hit else None
        doors = 0.0
        for e in _edges(room):
            ax, n = e["ax"], e["n"]
            swap = (lambda a, b: (a, b)) if ax == "h" else (lambda a, b: (b, a))
            conv, cross = (c.X, c.Y) if ax == "h" else (c.Y, c.X)
            ws = _edge_walls(e, v["plain"])
            gaps = [(lo, hi) for lo, hi, op in _edge_breaks(m, e, ws, v["ops"]) if op.get("type") != "window"]
            doors += sum(hi - lo for lo, hi in gaps)
            if color is None:
                continue
            line = cross(e["c"]) + n * inset
            pos = conv(e["lo"]) + inset
            for lo, hi in gaps + [(None, None)]:
                end = conv(lo) if lo is not None else conv(e["hi"]) - inset
                if end - pos > 0.3:
                    x1, y1 = swap(pos, line)
                    x2, y2 = swap(end, line)
                    segs.append(_line(x1, y1, x2, y2, stroke=color, stroke_width=0.9, stroke_linecap="square",
                                      data_id=room.get("id"), data_material=hit[1].get("id")))
                if hi is not None:
                    pos = conv(hi)
        if hit:
            lengths[hit[1].get("id")] = lengths.get(hit[1].get("id"), 0.0) + (M.poly_perimeter(poly) - doors) / 1000
    c.body.append(_g(segs, cls="wall-finish"))
    for room in m.get("rooms", []):
        hit = by_id.get((room.get("finish") or {}).get("walls"))
        color = colors[hit[0] % len(colors)] if hit else None
        _room_label(c, room, [(hit[1].get("code") or hit[1].get("id") if hit else "—", c.ts + 0.4, True, color),
                              (_room_name(c, room), c.ss + 0.2, False, None)], box=color or "#888")
    rows = []
    for i, mt in enumerate(mats):
        if mt.get("id") not in lengths:
            continue
        c.legend.append((_sw_line(colors[i % len(colors)], 0.9), f"{mt.get('code') or mt.get('id')} — {mt.get('name', '')}"))
        rows.append({"code": mt.get("code") or mt.get("id"), "name": mt.get("name", ""), "length": d.num(lengths[mt["id"]])})
    c.tables.append(("wall_finish", rows, None))


SHEETS = {
    "survey": _sheet_survey, "demolition": _sheet_demolition, "construction": _sheet_construction,
    "furniture": _sheet_furniture, "doors": _sheet_doors, "plumbing": _sheet_plumbing,
    "sockets": _sheet_sockets, "lighting": _sheet_lighting, "switches": _sheet_switches,
    "floor_heating": _sheet_floor_heating, "floors": _sheet_floors, "ceilings": _sheet_ceilings,
    "wall_finish": _sheet_wall_finish,
}


# ---------- внешний интерфейс ----------

def conditions(model) -> dict:
    """Есть ли в модели объекты для условных листов."""
    wst = {w.get("id"): _status(w) for w in model.get("walls", [])}
    ops = model.get("openings", [])
    return {
        "demolition": (any(s == "demolish" for s in wst.values())
                       or any(_status(o) == "demolish" for o in ops)
                       or any(_status(i) == "remove" for i in model.get("items", []))
                       or any(_status(p) == "remove" for p in model.get("points", []))),
        "construction": (any(s == "new" for s in wst.values())
                         or any(_status(o) == "new" for o in ops)
                         or any(_status(o) == "demolish" and wst.get(o.get("wall")) != "demolish" for o in ops)),
        "floor_heating": any(_zones(r) for r in model.get("rooms", [])),
    }


def available(model, pack) -> list:
    """Листы-планы в порядке пакета. У пропущенного условного листа заполнено поле skip."""
    docs = Docs(pack)
    cond = conditions(model)
    out = []
    for kind in docs.order():
        if kind not in PLAN_KINDS:
            continue
        skip = None
        if kind in CONDITIONAL and not cond[kind]:
            skip = docs.sheet(kind).get("skip") or "в модели нет объектов для этого листа"
        out.append({"kind": kind, "code": docs.code(kind), "title": docs.title(kind),
                    "conditional": kind in CONDITIONAL, "skip": skip})
    return out


def resolve(model, pack, token):
    """Вид листа по коду пакета, внутреннему имени или порядковому номеру в списке available()."""
    token = str(token).strip()
    sheets = available(model, pack)
    for s in sheets:
        if token.lower() in (s["kind"].lower(), str(s["code"]).lower()):
            return s["kind"]
    if token.isdigit() and 1 <= int(token) <= len(sheets):
        return sheets[int(token) - 1]["kind"]
    return None


def unconfirmed(model) -> list:
    """Идентификаторы объектов, сведения о которых — допущение или неизвестны."""
    out = []
    for section in ("walls", "fixed"):
        for obj in model.get(section, []):
            if obj.get("basis", "unknown" if section == "walls" else "measured") in UNCONFIRMED:
                out.append(obj.get("id"))
    return out


def render(model, pack, kind, number=None, total=None, date=None, base=None, refs=None) -> dict:
    """Строит один лист-план. base — базовая модель «как есть» для обмерного плана варианта."""
    if kind not in SHEETS:
        raise ValueError(f"неизвестный лист: {kind}")
    source = base if (kind == "survey" and base is not None) else model
    c = Canvas(source, pack, kind, number=number, total=total, date=date, stamp_model=model)
    c.refs = dict(refs or {})
    if source is not model:
        c.notes.append(c.docs.fmt("text.survey_base", "base: {file}, rev. {rev}", file=model.get("meta", {}).get("base", ""),
                                  rev=source.get("meta", {}).get("revision", "")))
    SHEETS[kind](c)
    svg = c.svg()
    if c.overlaps:
        c.warn(f"подписей и размеров, которые не удалось развести без наложения: {c.overlaps}")
    return {"kind": kind, "code": c.docs.code(kind), "title": c.title, "svg": svg, "scale": c.scale,
            "paper": c.paper, "warnings": list(c.warnings), "overflow": dict(c.overflow)}
