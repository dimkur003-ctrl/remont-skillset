"""Сборка альбома: один HTML-файл, где каждый лист — страница формата из пакета.

Листы-планы рисует draw.py; здесь — состав альбома, титул, страницы таблиц,
HTML с правилами печати и реестр out/album.json, по которому видно, что альбом
устарел. Всё, что зависит от страны, берётся из части пакета docs.json.

Место расширения: список EXTRAS. Каждая функция в нём получает (project, model, pack,
number, total, date) и возвращает список листов {"kind", "code", "title", "pages": [svg]}.
Так в следующих версиях подключаются бриф, смета и отчёт проверок; сейчас список пуст,
а найденные рядом файлы только перечисляются в выводе как не включённые.
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path
from xml.sax.saxutils import escape

from . import draw as D
from . import model as M

SCHEMA = "remont-album/0.1"
REGISTRY = "album.json"
EXTRAS = []  # функции-поставщики дополнительных листов, см. описание модуля
NEIGHBOURS = ("brief.md", "brief.json", "estimate.json", "out/check.json", "out/check.md", "out/report.md")


# ---------- объёмы ----------

def finishes(model, pack):
    """Строки ведомости отделки из модуля объёмов: (по помещениям, по материалам, причина отсутствия)."""
    try:
        from . import quantities as Q
    except ImportError:
        return [], [], "модуль quantities не найден"
    try:
        surfaces = list(Q.surfaces(model, pack))
        try:
            totals = list(Q.by_material(model, pack, surfaces))
        except TypeError:
            totals = list(Q.by_material(model, pack))
    except Exception as exc:  # чужой модуль: альбом обязан собраться и без него
        return [], [], f"модуль quantities завершился ошибкой: {exc}"
    if not surfaces and not totals:
        return [], [], "в модели не назначена отделка"
    return surfaces, totals, None


def _fin_rows(rows, model, pack, docs) -> list:
    rooms = {r.get("id"): r for r in model.get("rooms", [])}
    out = []
    for row in rows:
        unit = row.get("unit", "")
        waste = row.get("waste")
        cells = {
            "room": row.get("room", ""), "room_name": row.get("room_name", ""),
            "surface": pack.term("surfaces", row.get("surface", ""), row.get("surface", "")),
            "kind": docs.t(f"text.kind_{row.get('kind')}", str(row.get("kind", ""))) if row.get("kind") else "",
            "material": row.get("material") or "", "code": row.get("code") or "—", "name": row.get("name") or "—",
            "unit": pack.term("units", "lm" if unit == "m" else unit, unit),
            "net": docs.num(row["net"]) if isinstance(row.get("net"), (int, float)) else "—",
            "waste": (docs.fmt("format.percent", "{v}%", v=docs.num(waste * 100, 0))
                      if isinstance(waste, (int, float)) else "—"),
            "gross": docs.num(row["gross"]) if isinstance(row.get("gross"), (int, float)) else "—",
            "rooms": ", ".join(str(r) for r in row.get("rooms") or []),
        }
        if not cells["room_name"] and cells["room"] in rooms:
            cells["room_name"] = rooms[cells["room"]].get("name", "")
        out.append(cells)
    return out


# ---------- состав ----------

def compose(model, pack) -> dict:
    """Состав альбома в порядке пакета: {"sheets": [...], "skipped": [...], "finishes": (...)}."""
    docs = D.Docs(pack)
    plans = {s["kind"]: s for s in D.available(model, pack)}
    fin = finishes(model, pack)
    doors = D.doors_rows(model, pack)
    items_overflow = False
    if "t_items" in docs.order() and "furniture" in plans:
        try:
            items_overflow = "items" in D.render(model, pack, "furniture")["overflow"]
        except Exception:
            items_overflow = False
    sheets, skipped = [], []

    def add(kind, typ):
        sheets.append({"kind": kind, "type": typ, "code": docs.code(kind), "title": docs.title(kind)})

    def skip(kind, reason):
        skipped.append({"kind": kind, "code": docs.code(kind), "title": docs.title(kind), "reason": reason})

    for kind in docs.order():
        if kind == "cover":
            add(kind, "cover")
        elif kind in plans:
            if plans[kind]["skip"]:
                skip(kind, plans[kind]["skip"])
            else:
                add(kind, "plan")
        elif kind == "t_rooms":
            add(kind, "table")
        elif kind == "t_doors":
            if doors:
                add(kind, "table")
            else:
                skip(kind, docs.sheet(kind).get("skip") or "в модели нет дверей")
        elif kind == "t_items":
            if items_overflow:
                add(kind, "table")
        elif kind == "t_finishes":
            if fin[2] is None:
                add(kind, "table")
            else:
                skip(kind, f"{docs.sheet(kind).get('skip') or 'нет данных об объёмах'} ({fin[2]})")
    for n, sheet in enumerate(sheets, 1):
        sheet["number"] = n
    return {"sheets": sheets, "skipped": skipped, "finishes": fin}


# ---------- страницы таблиц и титул ----------

def _table_pages(model, pack, sheet, total, date, blocks, notes=()) -> list:
    """Раскладывает таблицы по страницам. blocks — [(имя формы в пакете, строки, итог)]."""
    docs = D.Docs(pack)
    queue = [[name, list(rows), total_row] for name, rows, total_row in blocks]
    pages, guard = [], 0
    notes = list(notes)
    while (queue or notes) and guard < 200:
        guard += 1
        title = sheet["title"] if not pages else docs.fmt("text.continued", "{title} ({n})", title=sheet["title"],
                                                             n=len(pages) + 1)
        c = D.Canvas(model, pack, sheet["kind"], number=sheet["number"], total=total, date=date, title=title, plan=False)
        x, y = c.fx1 + 6, c.fy1 + c.title_s * 1.9 + 7
        left_w = c.px1 - c.fx1 - 12
        full_w = c.fx2 - c.fx1 - 12
        stamp_top = c.fy2 - c.stamp_height() - 4
        fresh = True
        size, grow = c.ts * 1.25, 1.25  # на отдельном листе таблицы крупнее, чем на панели плана
        while queue:
            name, rows, total_row = queue[0]
            spec = docs.table(name)
            need = (sum(float(col.get("w", 20)) for col in spec.get("columns") or []) or left_w) * grow
            width, max_y = (min(need, left_w), c.fy2 - 6) if need <= left_w else (full_w, stamp_top)
            if y + 22 > max_y and not fresh:
                break
            if len(blocks) > 1 or spec.get("title") != sheet["title"]:
                c.body.append(D._txt(x, y, spec.get("title", name), size + 0.6, anchor="start", bold=True))
                y += size * 1.9
            svg, h, drawn = D.table(docs, x, y, width, spec, rows, size, max_y=max_y, total_row=total_row,
                                    fit=True)
            if drawn == 0 and rows and fresh:  # строка не помещается даже на пустой странице
                drawn = 1
            c.body.append(svg)
            y += h + 7
            fresh = False
            if drawn < len(rows):
                queue[0][1] = rows[drawn:]
                break
            queue.pop(0)
        if not queue and notes:
            lh = size * 1.35
            lines = [line for i, note in enumerate(notes, 1) for line in D._wrap(f"{i}. {note}", size, left_w)]
            if y + lh * len(lines) <= c.fy2 - 6 or fresh:
                for line in lines:
                    c.body.append(D._txt(x, y, line, size, anchor="start"))
                    y += lh
                notes = []
        pages.append(c.svg())
    return pages


def _cover(model, pack, comp, sheet, total, date, notices) -> str:
    docs = D.Docs(pack)
    c = D.Canvas(model, pack, "cover", number=sheet["number"], total=total, date=date, title=sheet["title"], plan=False)
    meta = model.get("meta", {})
    inner = c.fx2 - c.fx1
    lx, lw = c.fx1 + 10, inner * 0.40
    y = c.fy1 + c.title_s * 1.9 + 16
    big = c.title_s * 1.7
    for line in D._wrap(docs.t("album.title", "Album"), big, lw):
        c.body.append(D._txt(lx, y, line, big, anchor="start", bold=True))
        y += big * 1.25
    y += 3
    mid = c.title_s * 1.05
    for line in D._wrap(meta.get("name", ""), mid, lw):
        c.body.append(D._txt(lx, y, line, mid, anchor="start"))
        y += mid * 1.3
    y += 6
    rooms, total_row = D.rooms_rows(model, pack)
    variant = str(meta.get("variant", ""))
    facts = [
        (docs.t("text.cover_area"), docs.area(sum(M.room_area_m2(r) for r in model.get("rooms", [])
                                                  if len(r.get("polygon") or []) >= 3))),
        (docs.t("text.cover_rooms"), str(len(rooms))),
        (docs.t("stamp.labels.variant", "variant"), (docs.get("stamp.variants") or {}).get(variant, variant)),
        (docs.t("stamp.labels.revision", "revision"), str(meta.get("revision", ""))),
        (docs.t("stamp.labels.date", "date"), docs.date(date)),
    ]
    size, lh = c.ts + 0.6, (c.ts + 0.6) * 1.5
    for label, value in facts:
        c.body.append(D._txt(lx, y, f"{label}: {value}", size, anchor="start"))
        y += lh
    y += 6
    box_top = y - 3
    c.body.append(D._txt(lx + 3, y + 1, docs.t("text.cover_disclaimer"), size, anchor="start", bold=True,
                         fill=c.col("accent")))
    y += lh + 1
    texts = [str(docs.manifest.get("disclaimer", ""))] + list(notices)
    for text in texts:
        if not text:
            continue
        for line in D._wrap(text, c.ts + 0.2, lw - 6):
            c.body.append(D._txt(lx + 3, y, line, c.ts + 0.2, anchor="start"))
            y += (c.ts + 0.2) * 1.35
        y += 1.5
    c.body.append(D._rect(lx, box_top, lw, y - box_top, fill="none", stroke=c.col("accent"), stroke_width=0.3))
    y += 7
    general = list(docs.get("notes.general") or [])
    if general:
        c.body.append(D._txt(lx, y, docs.t("notes.title"), size, anchor="start", bold=True))
        y += lh
        for i, note in enumerate(general, 1):
            for line in D._wrap(f"{i}. {note}", c.ts + 0.2, lw):
                c.body.append(D._txt(lx, y, line, c.ts + 0.2, anchor="start"))
                y += (c.ts + 0.2) * 1.35
    rx = lx + lw + 12
    rw = c.fx2 - 8 - rx
    ry = c.fy1 + c.title_s * 1.9 + 10
    max_y = c.fy2 - c.stamp_height() - 5
    spec = docs.table("contents")
    c.body.append(D._txt(rx, ry, spec.get("title", "contents"), c.ts + 0.8, anchor="start", bold=True))
    ry += 5
    rows = [{"number": s["number"], "code": s["code"], "title": s["title"], "note": s.get("note", "")}
            for s in comp["sheets"]]
    svg, h, drawn = D.table(docs, rx, ry, rw, spec, rows, c.ts, max_y=max_y, fit=False)
    c.body.append(svg)
    ry += h + 8
    if comp["skipped"] and ry + 20 < max_y:
        spec = docs.table("skipped")
        c.body.append(D._txt(rx, ry, spec.get("title", "skipped"), c.ts + 0.8, anchor="start", bold=True))
        ry += 5
        rows = [{"code": s["code"], "title": s["title"], "note": s["reason"]} for s in comp["skipped"]]
        svg, h, drawn = D.table(docs, rx, ry, rw, spec, rows, c.ts, max_y=max_y, fit=False)
        c.body.append(svg)
    return c.svg()


# ---------- выпуск ----------

def render_all(model, pack, base=None, date=None, project=None, only=None) -> dict:
    """Строит листы альбома в памяти. only — множество видов листов (по умолчанию все)."""
    date = date or datetime.date.today()
    docs = D.Docs(pack)
    comp = compose(model, pack)
    total = len(comp["sheets"])
    refs = {"items": next((s["number"] for s in comp["sheets"] if s["kind"] == "t_items"), None)}
    surfaces, totals, fin_reason = comp["finishes"]
    notices = []
    unconfirmed = D.unconfirmed(model)
    if unconfirmed:
        notices.append(docs.fmt("text.cover_unconfirmed", "unconfirmed: {ids}", ids=", ".join(map(str, unconfirmed))))
    if fin_reason:
        notices.append(docs.t("text.no_quantities"))
    warnings = []
    for sheet in comp["sheets"]:
        kind = sheet["kind"]
        if only is not None and kind not in only:
            continue
        if sheet["type"] == "plan":
            r = D.render(model, pack, kind, number=sheet["number"], total=total, date=date, base=base, refs=refs)
            sheet["pages"] = [r["svg"]]
            sheet["scale"] = r["scale"]
            sheet["note"] = docs.fmt("format.scale", "1:{n}", n=r["scale"])
            warnings += [f"{sheet['code']}: {w}" for w in r["warnings"]]
        elif kind == "t_rooms":
            rows, total_row = D.rooms_rows(model, pack)
            sheet["pages"] = _table_pages(model, pack, sheet, total, date, [("rooms_full", rows, total_row)])
        elif kind == "t_doors":
            sheet["pages"] = _table_pages(model, pack, sheet, total, date, [("doors_full", D.doors_rows(model, pack), None)])
        elif kind == "t_items":
            sheet["pages"] = _table_pages(model, pack, sheet, total, date, [("items_full", D.items_rows(model, pack), None)])
        elif kind == "t_finishes":
            blocks = [("finishes_total", _fin_rows(totals, model, pack, docs), None),
                      ("finishes_rooms", _fin_rows(surfaces, model, pack, docs), None)]
            sheet["pages"] = _table_pages(model, pack, sheet, total, date, blocks,
                                          notes=docs.sheet(kind).get("notes") or [])
    for extra in EXTRAS:
        for sheet in extra(project, model, pack, len(comp["sheets"]) + 1, total, date) or []:
            sheet.setdefault("type", "extra")
            sheet["number"] = len(comp["sheets"]) + 1
            comp["sheets"].append(sheet)
    for sheet in comp["sheets"]:
        if sheet["type"] == "cover" and (only is None or "cover" in only):
            sheet["pages"] = [_cover(model, pack, comp, sheet, total, date, notices)]
    comp["warnings"] = warnings
    comp["date"] = date
    comp["unconfirmed"] = unconfirmed
    return comp


def html(model, pack, comp) -> str:
    docs = D.Docs(pack)
    paper, w, h, _ = docs.paper()
    w, h = D._f(w), D._f(h)
    meta = model.get("meta", {})
    title = f"{docs.t('album.file_title', 'Album')} — {meta.get('name', '')}"
    font = docs.get("font") or "Arial, Helvetica, sans-serif"
    css = f"""
@page {{ size: {w}mm {h}mm; margin: 0; }}
html, body {{ margin: 0; padding: 0; }}
body {{ background: #5f646b; font-family: {font}; }}
nav.toc {{ position: sticky; top: 0; z-index: 2; background: #23262b; color: #e8e8e8; padding: 6px 10px;
  font-size: 13px; line-height: 1.9; }}
nav.toc b {{ margin-right: 10px; }}
nav.toc a {{ color: #cfe3ff; text-decoration: none; margin-right: 12px; white-space: nowrap; }}
nav.toc a:hover {{ text-decoration: underline; }}
p.hint {{ color: #e8e8e8; font-size: 13px; margin: 10px auto 0; width: min({w}mm, calc(100vw - 16px)); }}
section.page {{ background: #fff; margin: 10px auto; box-shadow: 0 2px 10px rgba(0,0,0,.45);
  width: min({w}mm, calc(100vw - 16px)); aspect-ratio: {w} / {h}; overflow: hidden; }}
section.page {{ scroll-margin-top: 64px; }}
section.page > svg {{ display: block; width: 100%; height: 100%; }}
@media print {{
  body {{ background: none; }}
  nav.toc, p.hint {{ display: none; }}
  section.page {{ margin: 0; box-shadow: none; width: {w}mm; height: {h}mm; aspect-ratio: auto;
    break-after: page; page-break-after: always; break-inside: avoid; }}
  section.page:last-of-type {{ break-after: auto; page-break-after: auto; }}
}}
"""
    nav, pages = [], []
    for sheet in comp["sheets"]:
        if not sheet.get("pages"):
            continue
        anchor = f"sheet-{sheet['kind']}"
        nav.append(f'<a href="#{anchor}">{sheet["number"]}. {escape(str(sheet["title"]))}</a>')
        for i, svg in enumerate(sheet["pages"]):
            ident = f' id="{anchor}"' if i == 0 else ""
            pages.append(f'<section class="page"{ident} data-sheet="{escape(sheet["kind"])}" '
                         f'data-number="{sheet["number"]}">{svg}</section>')
    hint = docs.fmt("text.print_hint", "{paper}", paper=paper)
    return ("<!DOCTYPE html>\n"
            f'<html lang="{escape(str(meta.get("lang") or docs.manifest.get("lang") or "en"))}">\n<head>\n'
            '<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f'<meta name="remont-revision" content="{escape(str(meta.get("revision", "")))}">\n'
            f'<meta name="remont-sha" content="{M.sha(model)}">\n'
            f"<title>{escape(title)}</title>\n<style>{css}</style>\n</head>\n<body>\n"
            f'<nav class="toc"><b>{escape(docs.t("text.nav_title", "Sheets"))}</b>{" ".join(nav)}</nav>\n'
            f'<p class="hint">{escape(hint)}</p>\n'
            + "\n".join(pages) + "\n</body>\n</html>\n")


# ---------- реестр и устаревание ----------

def load_registry(out_dir):
    path = Path(out_dir) / REGISTRY
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _save_registry(out_dir, reg):
    path = Path(out_dir) / REGISTRY
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(reg, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _stamp_of(model, model_rel, date) -> dict:
    meta = model.get("meta", {})
    return {"model": model_rel, "variant": meta.get("variant"), "revision": meta.get("revision"),
            "sha": M.sha(model), "date": date.isoformat()}


def write_sheets(model, pack, out_dir, kinds=None, base=None, date=None, model_rel="apartment.json",
                 registry_dir=None, project=None) -> dict:
    """Пишет SVG листов-планов в out_dir. registry_dir — папка out проекта для album.json (None — не вести)."""
    out_dir = Path(out_dir)
    only = set(kinds) if kinds is not None else None
    comp = render_all(model, pack, base=base, date=date, project=project, only=only)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for sheet in comp["sheets"]:
        if sheet["type"] != "plan" or not sheet.get("pages"):
            continue
        path = out_dir / f"{sheet['kind']}.svg"
        path.write_text(sheet["pages"][0], encoding="utf-8")
        sheet["path"] = path
        written.append(sheet)
    if registry_dir is not None:
        reg = load_registry(registry_dir) or {}
        stamp = _stamp_of(model, model_rel, comp["date"])
        old = {s.get("kind"): s for s in reg.get("sheets", []) if isinstance(s, dict)}
        if reg.get("model") not in (None, model_rel):
            old = {}
        for sheet in written:
            try:
                rel = str(sheet["path"].relative_to(Path(registry_dir).parent))
            except ValueError:
                rel = str(sheet["path"])
            old[sheet["kind"]] = {"kind": sheet["kind"], "code": sheet["code"], "title": sheet["title"],
                                  "number": sheet["number"], "path": rel, "revision": stamp["revision"],
                                  "sha": stamp["sha"]}
        order = [s["kind"] for s in comp["sheets"]]
        reg.update({"schema": SCHEMA, "model": model_rel, "variant": stamp["variant"],
                    "pack": pack.code, "paper": D.Docs(pack).paper()[0],
                    "sheets": sorted(old.values(), key=lambda s: order.index(s["kind"]) if s["kind"] in order else 999)})
        reg.setdefault("album", None)
        _save_registry(registry_dir, reg)
    comp["written"] = written
    return comp


def build(model, pack, html_path, sheets_dir=None, base=None, date=None, model_rel="apartment.json",
          registry_dir=None, project=None) -> dict:
    """Собирает альбом: пишет SVG листов (если задана sheets_dir), HTML и реестр."""
    if sheets_dir is not None:
        comp = write_sheets(model, pack, sheets_dir, base=base, date=date, model_rel=model_rel,
                            registry_dir=registry_dir, project=project)
    else:
        comp = render_all(model, pack, base=base, date=date, project=project)
        comp["written"] = []
    html_path = Path(html_path)
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(html(model, pack, comp), encoding="utf-8")
    comp["html"] = html_path
    comp["pages"] = sum(len(s.get("pages") or []) for s in comp["sheets"])
    if registry_dir is not None:
        reg = load_registry(registry_dir) or {"schema": SCHEMA, "model": model_rel, "sheets": []}
        stamp = _stamp_of(model, model_rel, comp["date"])
        try:
            rel = str(html_path.relative_to(Path(registry_dir).parent))
        except ValueError:
            rel = str(html_path)
        reg["album"] = {"path": rel, "revision": stamp["revision"], "sha": stamp["sha"], "date": stamp["date"],
                        "pages": comp["pages"],
                        "sheets": [{"number": s["number"], "kind": s["kind"], "code": s["code"], "title": s["title"]}
                                   for s in comp["sheets"]],
                        "skipped": [{"kind": s["kind"], "reason": s["reason"]} for s in comp["skipped"]]}
        _save_registry(registry_dir, reg)
    if project is not None:
        comp["not_included"] = [name for name in NEIGHBOURS if (Path(project) / name).exists()]
    return comp


def status(registry_dir, model, pack, model_rel="apartment.json") -> dict:
    """Свежесть выпущенных листов и альбома относительно текущей модели."""
    reg = load_registry(registry_dir)
    revision = model.get("meta", {}).get("revision")
    if reg is None:
        return {"state": "missing", "revision": revision, "stale": [], "absent": [], "extra": [], "album": "missing"}
    sha = M.sha(model)
    other_model = reg.get("model") not in (None, model_rel)
    issued = {s.get("kind"): s for s in reg.get("sheets", []) if isinstance(s, dict)}
    now = [s["kind"] for s in D.available(model, pack) if not s["skip"]]
    stale = [k for k in now if k in issued and (other_model or issued[k].get("sha") != sha)]
    absent = [k for k in now if k not in issued]
    extra = [k for k in issued if k not in now]
    alb = reg.get("album")
    if not isinstance(alb, dict):
        album_state = "missing"
    else:
        album_state = "stale" if (other_model or alb.get("sha") != sha) else "fresh"
    state = "stale" if (stale or extra or album_state == "stale" or other_model) else "fresh"
    return {"state": state, "revision": revision, "stale": stale, "absent": absent, "extra": extra,
            "album": album_state, "album_revision": alb.get("revision") if isinstance(alb, dict) else None,
            "model": reg.get("model"), "other_model": other_model}
