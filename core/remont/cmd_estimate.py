"""Команды объёмов и сметы: quantities, estimate build | set | todo | report | link."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import edit as E
from . import estimate as S
from . import model as M
from . import pack as P
from . import quantities as Q

SURFACE_ORDER = {s: i for i, s in enumerate(Q.SURFACES)}
NOTE_TEXT = {
    "no_cost_part": "в пакете нет части cost.json: запас берётся только из материалов, откосы не считаются",
    "waste_missing": "у части материалов запас не задан ни в материале, ни в пакете — посчитано без запаса",
    "no_reveal_rule": "правило откосов в пакете не задано — откосы в площадь стен не входят",
    "skew_walls": "в модели есть косые стены: проёмы в них сопоставлены с помещениями приближённо",
}
NEED_TEXT = {
    "quantity": "нет количества: возьмите расход из технического листа и задайте --qty",
    "candidates": "нужны 2–3 варианта товара",
    "choice": "варианты есть — нужен выбор пользователя",
    "recheck": "перепроверить: изменилась модель или устарела цена",
    "price": "товар выбран, но сумму посчитать нельзя",
    "work_price": "нужна цена работы: смета подрядчика или открытые прайсы",
}
PROBLEM_TEXT = {
    "no_pack": "цена за упаковку, а фасовка не задана — добавьте pack кандидату или --pack строке",
    "unit_mismatch": "единица цены не совпадает с единицей строки — задайте фасовку (pack.covers) или цену за единицу строки",
    "no_quantity": "цена есть, количества нет — задайте --qty",
}


def _resolve(args) -> tuple[Path, Path | None]:
    """Путь к модели и к папке проекта. Аргумент — файл модели или папка проекта."""
    target = Path(args.target)
    if target.is_dir():
        return M.active_model_path(target), target
    project = target.parent if (target.parent / "project.json").exists() else None
    if project is None and (target.parent.parent / "project.json").exists():
        project = target.parent.parent
    return target, project


def _context(args):
    """Модель, пакет, папка проекта, путь к смете, имя модели относительно проекта, бриф."""
    model_path, project = _resolve(args)
    model = M.load(model_path)
    pack = P.for_model(model)
    home = project if project is not None else model_path.parent
    try:
        name = str(model_path.relative_to(home))
    except ValueError:
        name = model_path.name
    brief = None
    brief_path = home / "brief.json"
    if brief_path.exists():
        try:
            brief = json.loads(brief_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            print("Внимание: brief.json не читается — сравнение с бюджетом пропущено.")
    return model_path, model, pack, home, home / "estimate.json", name, brief


def _load_estimate(path: Path):
    if not path.exists():
        print(f"Сметы ещё нет: {path}. Сначала выполните estimate build.")
        return None
    try:
        return S.load(path)
    except json.JSONDecodeError as exc:
        print(f"Файл сметы повреждён: {exc}")
        return None


def _table(rows: list[list], header: list[str], right: set[int] = frozenset()) -> None:
    rows = [[("" if c is None else str(c)) for c in r] for r in rows]
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) if rows else len(header[i]) for i in range(len(header))]
    def fmt(r):
        return "  ".join(r[i].rjust(widths[i]) if i in right else r[i].ljust(widths[i]) for i in range(len(r))).rstrip()
    print("  " + fmt(header))
    for r in rows:
        print("  " + fmt(r))


def _n(value) -> str:
    return "" if value is None else f"{value:.2f}".rstrip("0").rstrip(".")


# ---------- quantities ----------

def cmd_quantities(args) -> int:
    model_path, project = _resolve(args)
    model = M.load(model_path)
    pack = P.for_model(model)
    data = Q.summary(model, pack)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=1))
        return 0
    unit = lambda u: pack.term("units", u)
    surf = lambda s: pack.term("surfaces", s)
    print(f"Объёмы: {model_path.name}, ревизия {model['meta'].get('revision')}, пакет {pack.code}")
    print("\nПоверхности по помещениям (чистое → с запасом):")
    rows = []
    for r in sorted(data["surfaces"], key=lambda r: (r["room"], SURFACE_ORDER[r["surface"]])):
        rows.append([r["room"], r["room_name"], surf(r["surface"]), r["code"] or "—", r["name"] or "не назначен",
                     _n(r["net"]), f"{r['waste'] * 100:.0f} %" if r["waste"] else "", _n(r["gross"]), unit(r["unit"]),
                     f"{r['tiles']} пл." if r.get("tiles") is not None else ""])
    _table(rows, ["№", "Помещение", "Поверхность", "Код", "Материал", "Чистое", "Запас", "С запасом", "Ед.", "Плитка"], {5, 6, 7})
    print("\nСтены: периметр × высота − проёмы + откосы:")
    rows = [[r["room"], r["room_name"], _n(r["perimeter"]), _n(r["height"]), _n(r["area_full"]), _n(r["openings"]),
             _n(r["reveals"]), _n(r["net"])] for r in data["surfaces"] if r["surface"] == "walls"]
    _table(rows, ["№", "Помещение", "Периметр, м", "Высота, м", "Полная, м²", "Проёмы, м²", "Откосы, м²", "Чистая, м²"],
           {2, 3, 4, 5, 6, 7})
    print("\nПо материалам:")
    rows = []
    for g in data["by_material"]:
        tile = g.get("tile")
        tiles = ""
        if tile:
            tiles = f"{tile['pieces']} шт. ({'раскладка' if tile['method'] == 'layout' else 'площадь с запасом'})"
            if tile.get("packs"):
                tiles += f", {tile['packs']} упак."
        rows.append([g["material"], g["code"] or "—", g["name"], _n(g["net"]),
                     f"{g['waste'] * 100:.0f} %" if g["waste"] else ("нет" if g["waste_from"] == "none" else "0 %"),
                     _n(g["gross"]), unit(g["unit"]), ", ".join(g["rooms"]), tiles])
    _table(rows, ["Id", "Код", "Материал", "Чистое", "Запас", "С запасом", "Ед.", "Помещения", "Плитка к закупке"], {3, 4, 5})
    for g in data["unassigned"]:
        print(f"  Без материала: {surf(g['surface'])} — {_n(g['net'])} {unit(g['unit'])} ({', '.join(g['rooms'])})")
    part = data["partitions"]
    if part["walls"] or part["openings"]:
        print("\nПерегородки и проёмы (работы):")
        names = {"demolish": "снос", "build": "возведение", "fill": "закладка проёма", "cut": "устройство проёма"}
        rows = [[w["wall"], names[w["action"]], pack.term("wall_materials", w["material"]), _n(w["length"]),
                 _n(w["height"]), _n(w["openings"]), _n(w["net"])] for w in part["walls"]]
        rows += [[o["opening"], names[o["action"]], pack.term("wall_materials", o["material"]),
                  _n(o["width"] / 1000 if o["width"] else None), _n(o["height"] / 1000), "", _n(o["net"])]
                 for o in part["openings"]]
        _table(rows, ["Id", "Работа", "Материал стены", "Длина, м", "Высота, м", "Проёмы, м²", "Площадь, м²"], {3, 4, 5, 6})
    else:
        print("\nПерегородки: сноса и возведения нет.")
    print("\nИнженерные точки (новые / остаются / демонтаж):")
    kinds: dict = {}
    for k in data["points"]["by_kind"]:
        entry = kinds.setdefault(k["kind"], {"name": k["name"], "new": [0, 0], "existing": [0, 0], "remove": [0, 0], "rooms": []})
        state = k["state"] if k["state"] in ("new", "existing", "remove") else "existing"
        entry[state][0] += k["points"]
        entry[state][1] += k["count"]
        entry["rooms"] += [r for r in k["rooms"] if r not in entry["rooms"]]
    cell = lambda v: "" if not v[0] else (str(v[0]) if v[0] == v[1] else f"{v[0]} ({v[1]} постов)")
    rows = [[e["name"], cell(e["new"]), cell(e["existing"]), cell(e["remove"]), ", ".join(str(r) for r in e["rooms"])]
            for e in kinds.values()]
    _table(rows, ["Вид", "Новые", "Остаются", "Демонтаж", "Помещения"])
    frames = [f for f in data["points"]["frames"] if f["state"] == "new"]
    if frames:
        by_posts: dict = {}
        for f in frames:
            by_posts[f["posts"]] = by_posts.get(f["posts"], 0) + f["frames"]
        print("  Рамки: " + ", ".join(f"на {p} пост. — {n} шт." for p, n in sorted(by_posts.items())))
    print("\nДвери и проёмы:")
    rows = [[d["name"] + (" входная" if d["entrance"] else ""), f"{d['width']}×{d['height']}", d["count"],
             pack.term("walls", d["status"]), ", ".join(d["ids"])] for d in data["doors"]]
    _table(rows, ["Тип", "Размер, мм", "Шт.", "Статус", "Id"], {2})
    print("\nПредметы:")
    rows = [[i["name"], i["count"], i["new"] or "", i["existing"] or "", i["remove"] or "", ", ".join(i["ids"])]
            for i in data["items"]]
    _table(rows, ["Вид", "Всего", "Новые", "Остаются", "Выносятся", "Id"], {1, 2, 3, 4})
    for note in data["notes"]:
        print(f"Примечание: {NOTE_TEXT.get(note, note)}.")
    print("Дальше: estimate build <папка> соберёт смету из этих объёмов.")
    return 0


# ---------- estimate ----------

def _split(value):
    if value is None:
        return None
    return [v.strip() for v in value.split(",") if v.strip()]


def _print_totals(est: dict, pack) -> None:
    t = est["totals"]
    for s in t["by_section"]:
        money = S.fmt_money(s["sum"], pack, est) if s["priced"] else "—"
        print(f"  {s['title']:<22} строк {s['lines']:>3}, без цены {s['unpriced']:>3}, сумма {money}")
    state = "полный" if t["complete"] else f"НЕПОЛНЫЙ: без цены {t['unpriced']} из {t['lines']} строк"
    print(f"  Итого по строкам с ценой: {S.fmt_money(t['total'], pack, est)} — итог {state}.")
    if t["stale"]:
        print(f"  Перепроверить (stale): {t['stale']} строк.")
    if t["orphans"]:
        print(f"  Строк, объекта которых больше нет в модели: {t['orphans']} (в итог не входят).")
    b = t.get("budget")
    if b:
        word = {"below": "ниже коридора", "within": "в коридоре", "above": "выше коридора"}[b["position"]]
        tail = "" if b["final"] else " (предварительно: итог неполный)"
        print(f"  Бюджет из брифа {S.fmt_money(b['min'], pack, est) or '…'} – {S.fmt_money(b['max'], pack, est) or '…'}: сумма {word}{tail}.")
    else:
        print("  Бюджета в brief.json нет — сравнение пропущено.")


def cmd_build(args) -> int:
    model_path, model, pack, home, est_path, name, brief = _context(args)
    old = None
    if est_path.exists():
        try:
            old = S.load(est_path)
        except json.JSONDecodeError as exc:
            print(f"Файл сметы повреждён, пересобрать поверх него нельзя: {exc}")
            return 2
    if not pack.part("cost"):
        print(f"Внимание: в пакете {pack.code} нет части cost.json — работы и черновые материалы пропущены, запасы только из материалов.")
    est, changes = S.build(model, pack, old, brief, model_name=name, city=args.city, stores=_split(args.stores))
    S.save(est, est_path)
    print(f"Смета {'обновлена' if old else 'создана'}: {est_path}")
    print(f"  модель {name}, ревизия {est['model_revision']}; город: {est.get('city') or 'не указан'}; "
          f"магазины: {', '.join(est.get('stores') or []) or 'не выбраны'}")
    _print_totals(est, pack)
    labels = {"new": "новая строка", "removed": "строка убрана", "quantity": "количество изменилось",
              "dims": "изменились размеры", "stale": "нужно перепроверить", "orphan": "объекта больше нет в модели"}
    for c in changes:
        extra = f": {_n(c['from'])} → {_n(c['to'])}" if c["change"] == "quantity" else ""
        print(f"  {c['id']}: {labels.get(c['change'], c['change'])}{extra} — {c.get('title')}")
    if not est.get("city") or not est.get("stores"):
        print("Дальше: спросите город и магазины и запишите: estimate set <папка> --city <город> --stores <id,id>.")
    print("Дальше: estimate todo <папка> — строки, которым нужен подбор товара.")
    return 0


def cmd_set(args) -> int:
    model_path, model, pack, home, est_path, name, brief = _context(args)
    est = _load_estimate(est_path)
    if est is None:
        return 2
    done = []
    try:
        if args.city is not None and not args.line:
            est["city"] = args.city
            done.append(f"город: {args.city}")
        if args.stores is not None:
            ids = _split(args.stores)
            known = {s["id"] for s in S.store_list(pack)}
            unknown = [i for i in ids if i not in known]
            if unknown:
                print(f"Внимание: магазинов {', '.join(unknown)} нет в пакете — рецептов поиска для них не будет. "
                      f"Известные: {', '.join(sorted(known)) or 'нет'}.")
            est["stores"] = ids
            done.append(f"магазины: {', '.join(ids)}")
        if args.line:
            line = S.find(est, args.line)
            if args.candidate:
                raw = json.loads(sys.stdin.read() if args.candidate == "-" else args.candidate)
                cand, fit = S.add_candidate(est, args.line, raw, pack, replace=args.replace)
                done.append(f"кандидат №{args.replace or len(line['candidates'])}: {cand['title']}"
                            + (f", {S.fmt_money(cand['price'], pack, est)}" if cand["price"] is not None else ", цена не указана"))
                if fit["fit"] == "differs":
                    names = {"w": "ширина", "d": "глубина", "h": "высота"}
                    delta = ", ".join(f"{names.get(k, k)} {v:+.0f} мм" for k, v in fit["delta"].items() if v)
                    print(f"Внимание: габариты товара не совпадают с моделью ({delta}).")
                    if fit["ops"]:
                        print("  Если пользователь выберет этот товар, предложите правку модели:")
                        print(f"  edit <папка> --ops '{json.dumps(fit['ops'], ensure_ascii=False)}'")
                elif fit["fit"] == "unknown" and (line.get("dims") or line.get("tile")):
                    print("Внимание: у кандидата нет габаритов (dims) — сверить с моделью нельзя.")
            if args.choose is not None:
                S.choose(est, args.line, args.choose)
                done.append("выбор снят" if args.choose == 0 else f"выбран кандидат №{args.choose}")
                if args.choose:
                    cand = line["candidates"][args.choose - 1]
                    if cand.get("fit") == "differs":
                        fit = S.fit_check(line, cand, pack)
                        print("Внимание: у выбранного товара другие габариты. Правка модели под товар:")
                        print(f"  edit <папка> --ops '{json.dumps(fit['ops'], ensure_ascii=False)}'")
            if args.use_reference:
                S.use_reference(est, args.line)
                done.append("ценой взят ориентир из пакета (рыночная оценка, не цена подрядчика)")
            if args.price is not None:
                S.set_price(est, args.line, args.price, unit=args.price_unit, source=args.source, url=args.url,
                            date=args.date, store=args.store, city=args.city, pack=pack)
                done.append(f"цена задана вручную: {S.fmt_money(line['price'], pack, est)}")
            pack_info = json.loads(args.pack) if args.pack else None
            if any(v is not None for v in (args.priority, args.note, args.qty, pack_info)) or args.confirm:
                S.set_fields(est, args.line, priority=args.priority, note=args.note, qty=args.qty,
                             qty_note=args.qty_note, pack_info=pack_info, confirm=args.confirm)
                done.append("поля строки обновлены" + (" и строка подтверждена" if args.confirm else ""))
    except S.EstimateError as exc:
        print(f"Не записано: {exc}")
        return 2
    except json.JSONDecodeError as exc:
        print(f"Не записано: параметр должен быть корректным JSON: {exc}")
        return 2
    if not done:
        print("Нечего записывать. Примеры: --line <id> --candidate '<json>'; --line <id> --choose 2; "
              "--line <id> --price 1500; --city Москва --stores lemanapro,hoff.")
        return 2
    S.refresh(est, pack, brief)
    S.save(est, est_path)
    for d in done:
        print(f"  {d}")
    if args.line:
        line = S.find(est, args.line)
        buy = line.get("buy") or {}
        qty = f"{_n(buy.get('qty'))} {S.unit_name(pack, line['unit'])}" if buy else "количество не задано"
        if buy.get("packs"):
            qty += f" ({buy['packs']} упак.)"
        total = S.fmt_money(line["sum"], pack, est) if line.get("sum") is not None else "—"
        print(f"  {line['id']} «{line['title']}»: статус {line['status']}, к закупке {qty}, сумма {total}")
        if line.get("sum_problem"):
            print(f"  Сумма не посчитана: {PROBLEM_TEXT.get(line['sum_problem'], line['sum_problem'])}.")
    t = est["totals"]
    print(f"Записано: {est_path.name}. Итог {S.fmt_money(t['total'], pack, est)}, без цены {t['unpriced']} из {t['lines']} строк.")
    return 0


def cmd_todo(args) -> int:
    model_path, model, pack, home, est_path, name, brief = _context(args)
    est = _load_estimate(est_path)
    if est is None:
        return 2
    S.refresh(est, pack, brief)
    items = S.todo(est, pack, args.section)
    if args.limit:
        items = items[:args.limit]
    if args.json:
        print(json.dumps(items, ensure_ascii=False, indent=1))
        return 0
    if est.get("model_sha") != M.sha(model):
        print("Внимание: модель изменилась после сборки сметы — сначала выполните estimate build.")
    if not items:
        print("Все строки сметы с ценой и выбором. Дальше: estimate report <папка>.")
        return 0
    titles = S.section_titles(pack)
    stores = {s["id"]: s for s in S.store_list(pack)}
    print(f"Нужно действие по {len(items)} строкам. Город: {est.get('city') or 'НЕ УКАЗАН'}; "
          f"магазины: {', '.join(est.get('stores') or []) or 'не выбраны — показаны все из пакета'}.")
    current = None
    for it in items:
        if it["section"] != current:
            current = it["section"]
            print(f"\n== {titles.get(current, current)} ==")
        unit = S.unit_name(pack, it["unit"])
        qty = f"{_n(it['buy'] if it['buy'] is not None else it['net'])} {unit}" if it["net"] is not None else "количество не задано"
        dims = f", {it['dims']}" if it["dims"] else ""
        print(f"{it['id']}: {it['title']} — {qty}{dims}")
        print(f"    что нужно: {NEED_TEXT.get(it['need'], it['need'])}")
        if it["need"] == "quantity" and it.get("base"):
            print(f"    база для расчёта: {_n(it['base'])} (расход × база → --qty)")
        if it.get("problem"):
            print(f"    {PROBLEM_TEXT.get(it['problem'], it['problem'])}")
        for reason in it.get("stale_reasons") or []:
            if reason["why"] == "model":
                print(f"    было: {S.basis_text(pack, reason['from'])}; стало: {S.basis_text(pack, reason['to'])}. "
                      f"Если выбор годится — estimate set … --line {it['id']} --confirm")
            elif reason["why"] == "price_age":
                print(f"    цена от {reason['date']}, срок годности {reason['max_days']} дн.")
        if it.get("hint"):
            print(f"    {it['hint']}")
        ref = it.get("reference")
        if ref and it["need"] == "work_price":
            print(f"    ориентир: {S.fmt_money(ref.get('price'), pack, est)} за {S.unit_name(pack, ref.get('unit'))} — "
                  f"{ref.get('source')}, {ref.get('year')}. {ref.get('quality', '')} Взять ценой: estimate set … --use-reference")
        for q in it["queries"]:
            where = f"{q['title']}: " if q.get("title") else "поиск: "
            print(f"    {where}{q['query']}")
    used = sorted({q["store"] for it in items for q in it["queries"] if q.get("store")})
    if used:
        print("\nКак читать карточку товара (рецепты из пакета):")
        for sid in used:
            s = stores[sid]
            print(f"  {s.get('title', sid)} ({s.get('domain', '')}): цена — {s.get('price', '—')} Фасовка — {s.get('pack', '—')} "
                  f"Габариты — {s.get('dims', '—')}")
            for w in s.get("watch") or []:
                print(f"    ! {w}")
    print("\nЗаписать вариант: estimate set <папка> --line <id> --candidate "
          "'{\"title\":…,\"price\":…,\"url\":…,\"dims\":{\"w\":…,\"d\":…,\"h\":…},\"pack\":{\"size\":…,\"unit\":…}}'")
    return 0


def cmd_report(args) -> int:
    model_path, model, pack, home, est_path, name, brief = _context(args)
    est = _load_estimate(est_path)
    if est is None:
        return 2
    S.refresh(est, pack, brief)
    S.save(est, est_path)
    body = S.report_html(est, pack) if args.format == "html" else S.report_md(est, pack)
    out = home / "out" / f"estimate.{args.format}"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(body, encoding="utf-8")
    print(f"Смета для человека: {out}")
    _print_totals(est, pack)
    if est.get("model_sha") != M.sha(model):
        print("Внимание: модель изменилась после сборки сметы — количества могли устареть. Выполните estimate build и повторите отчёт.")
        return 1
    if not pack.part("cost").get("texts"):
        print(f"Внимание: в пакете {pack.code} нет текстов сметы (cost.texts) — подписи в отчёте служебные.")
    return 0


def cmd_link(args) -> int:
    model_path, model, pack, home, est_path, name, brief = _context(args)
    est = _load_estimate(est_path)
    if est is None:
        return 2
    ops = S.link_ops(est, model)
    if not ops:
        print("Связи с моделью актуальны: править нечего.")
        return 0
    base = None
    base_name = model["meta"].get("base")
    if base_name and (home / base_name).exists():
        base = M.load(home / base_name)
    try:
        new, messages, _ = E.apply(model, ops, base)
    except E.EditError as exc:
        print(f"Связи не записаны: {exc}")
        return 2
    for o in ops:
        print(f"  {o['id']}: product = {o['fields']['product']}")
    if args.dry_run:
        print("Пробный прогон: модель не записана.")
        return 0
    M.save(new, model_path)
    if (home / "project.json").exists():
        E.journal(home / "journal.jsonl", new, ops, messages, "estimate link")
    est["model_revision"] = new["meta"].get("revision")
    est["model_sha"] = M.sha(new)
    S.save(est, est_path)
    print(f"Записано: {model_path.name}, ревизия {new['meta']['revision']}; связей обновлено: {len(ops)}. Листы помечены устаревшими.")
    return 0


def register(sub) -> None:
    p = sub.add_parser("quantities", help="таблица объёмов из модели: площади, плитка, точки, двери, предметы")
    p.add_argument("target", help="файл модели или папка проекта")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_quantities)

    est = sub.add_parser("estimate", help="смета: build, set, todo, report, link")
    est.set_defaults(func=lambda args: (est.print_help(), 2)[1])
    esub = est.add_subparsers(dest="estimate_command", metavar="<действие>")

    p = esub.add_parser("build", help="создать или обновить estimate.json из модели")
    p.add_argument("target", help="папка проекта или файл модели")
    p.add_argument("--city", help="город, для которого берутся цены")
    p.add_argument("--stores", help="идентификаторы магазинов через запятую")
    p.set_defaults(func=cmd_build)

    p = esub.add_parser("set", help="записать кандидата, выбрать товар, задать цену, город, магазины")
    p.add_argument("target", help="папка проекта или файл модели")
    p.add_argument("--line", help="идентификатор строки сметы")
    p.add_argument("--candidate", help="кандидат в JSON; '-' читает стандартный ввод")
    p.add_argument("--replace", type=int, help="заменить кандидата с этим номером")
    p.add_argument("--choose", type=int, help="выбрать кандидата по номеру (с 1); 0 снимает выбор")
    p.add_argument("--price", help="цена за единицу вручную")
    p.add_argument("--price-unit", help="единица цены: единица строки или pack")
    p.add_argument("--source", help="источник цены: user, contractor, store_page, market_estimate")
    p.add_argument("--url", help="ссылка на товар или прайс")
    p.add_argument("--store", help="идентификатор магазина")
    p.add_argument("--date", help="дата цены ГГГГ-ММ-ДД; по умолчанию сегодня")
    p.add_argument("--use-reference", action="store_true", help="взять ценой работы ориентир из пакета")
    p.add_argument("--qty", help="количество вручную (расход по техническому листу); auto — вернуть расчёт")
    p.add_argument("--qty-note", help="откуда взято количество")
    p.add_argument("--pack", help="фасовка в JSON: {\"size\": 1.44, \"unit\": \"m2\", \"pieces\": 4, \"covers\": …}")
    p.add_argument("--priority", choices=S.PRIORITIES)
    p.add_argument("--note", help="примечание к строке")
    p.add_argument("--confirm", action="store_true", help="подтвердить, что выбор годится после правки модели")
    p.add_argument("--city", help="город сметы (без --line) или город цены (с --price)")
    p.add_argument("--stores", help="магазины сметы через запятую")
    p.set_defaults(func=cmd_set)

    p = esub.add_parser("todo", help="строки, которым нужен подбор, с поисковыми запросами")
    p.add_argument("target", help="папка проекта или файл модели")
    p.add_argument("--section", choices=S.SECTIONS)
    p.add_argument("--limit", type=int)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_todo)

    p = esub.add_parser("report", help="смета для человека в out/estimate.md или .html")
    p.add_argument("target", help="папка проекта или файл модели")
    p.add_argument("--format", choices=("md", "html"), default="md")
    p.set_defaults(func=cmd_report)

    p = esub.add_parser("link", help="проставить в модели product у предметов и материалов по выбранным строкам")
    p.add_argument("target", help="папка проекта или файл модели")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_link)
