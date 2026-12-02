"""Команды проверок планировки: check, compare, explain."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import model as M
from . import pack as P
from . import rules as R


def _resolve(args) -> tuple[Path, Path | None]:
    """Путь к модели и к папке проекта. Аргумент — файл модели или папка проекта."""
    target = Path(args.target)
    if target.is_dir():
        return M.active_model_path(target), target
    project = target.parent if (target.parent / "project.json").exists() else None
    if project is None and (target.parent.parent / "project.json").exists():
        project = target.parent.parent
    return target, project


def _report_path(project: Path, result: dict) -> Path:
    name = re.sub(r"[^\w.-]+", "_", str(result["model"].get("variant") or "as_is"))
    return project / "out" / f"check-{name}.json"


def _scale(pack) -> dict:
    return pack.part("legal").get("approval_scale") or {}


def _approval_line(pack, level) -> str:
    title = (_scale(pack).get(str(level)) or {}).get("title", "")
    return f"{level}" + (f" — {title}" if title else "")


def _pct(value) -> str:
    return "—" if value is None else f"{value * 100:.0f} %"


def _metrics_line(m: dict) -> str:
    isolated = "—" if m.get("isolated_rooms") is None else m["isolated_rooms"]
    return (f"площадь {m.get('area_m2')} м² · коридоры {_pct(m.get('corridor_share'))} · "
            f"фронт хранения {m.get('storage_front_m')} м · изолированных комнат {isolated} · "
            f"снос перегородок {m.get('demolish_m')} м ({m.get('demolish_m2')} м²) · "
            f"новые перегородки {m.get('new_m')} м ({m.get('new_m2')} м²)")


def _print_diff(title: str, d: dict) -> None:
    if not (d["fixed"] or d["new"] or d["changed"]) and d["approval"]["before"] == d["approval"]["after"]:
        print(f"{title}: без изменений.")
        return
    print(f"{title}: исправлено {len(d['fixed'])}, появилось {len(d['new'])}, изменилось {len(d['changed'])}.")
    for mark, items in (("−", d["fixed"]), ("+", d["new"])):
        for i in items[:12]:
            print(f"  {mark} {i['level']:4} {i['rule']} {i['id']}: {i['text']}")
        if len(items) > 12:
            print(f"  … и ещё {len(items) - 12}")
    for c in d["changed"][:8]:
        a, b = c["before"], c["after"]
        print(f"  ~ {b['rule']} {b['id']}: {a['level']} {a.get('value')} → {b['level']} {b.get('value')}")
    if d["approval"]["before"] != d["approval"]["after"]:
        print(f"  уровень согласования: {d['approval']['before']} → {d['approval']['after']}")


def _print_report(result: dict, pack, model_path: Path) -> None:
    s, info = result["summary"], result["model"]
    st = s["rules"]
    region = f"/{info['region']}" if info.get("region") else ""
    print(f"{model_path.name}: вариант {info.get('variant')}, ревизия {info.get('revision')}, "
          f"пакет {info.get('pack')}{region}")
    print(f"Правил {st['total']}: сработало на объектах {st['run']}, нет подходящих объектов {st['idle']}, "
          f"условие не выполнено {st['inactive']}, не запущено {st['not_run']}.")
    print(f"Итог: fail {s['fail']}, warn {s['warn']}, принятых отступлений {s['waived']}, "
          f"не запущено проверок {s['not_run']}.")
    line = f"Уровень согласования: {_approval_line(pack, result['approval_level'])}"
    if result["approval_basis"]:
        line += f" (основание: {', '.join(result['approval_basis'][:6])})"
    if result.get("approval_unverified"):
        line += " — по несверенной норме"
    print(line)
    for level, head in (("fail", "FAIL — вариант не проходит"), ("warn", "WARN — замечания")):
        rows = [i for i in result["issues"] if i["level"] == level]
        if rows:
            print(f"{head}:")
        for i in rows:
            print(f"  {i['rule']:8} {str(i['id']):5} {i['severity']:7} {i['text']}  [{i['source']}]")
    if result["notices"]:
        print("Что требует согласования:")
        for n in result["notices"]:
            print(f"  {n['rule']:8} {str(n['id']):5} уровень {n.get('approval')}: {n['text']}  [{n['source']}]")
    if result["waived"]:
        print("Принятые отступления:")
        for w in result["waived"]:
            print(f"  {w['rule']:8} {str(w['id']):5} {w['level']}: {w.get('reason')}")
    if result["not_run"]:
        print("Не запущено (это не «прошло»):")
        for n in result["not_run"]:
            where = f" {n['id']}" if n.get("id") else ""
            print(f"  {n.get('rule') or '—'}{where}: {n['reason']}")
    print(f"Метрики: {_metrics_line(result['metrics'])}")


def cmd_check(args) -> int:
    model_path, project = _resolve(args)
    model = M.load(model_path)
    pack = P.for_model(model)
    if not pack.exists():
        print(f"Пакет {pack.code} не найден: проверки не запущены.")
        return 2
    if args.only and args.only not in R.SEVERITIES:
        print(f"--only принимает одно из значений: {', '.join(R.SEVERITIES)}")
        return 2
    result = R.check_file(model_path, project, against=args.against, only=args.only)
    if result["summary"]["rules"]["total"] == 0:
        print(f"В пакете {pack.code} нет правил" + (f" с severity {args.only}" if args.only else "")
              + ": проверки не запущены.")
        return 2
    base_path = Path(args.against) if args.against else \
        (project / model["meta"]["base"] if project and model["meta"].get("base") else None)
    if base_path and base_path.exists() and base_path.resolve() != model_path.resolve():
        base_result = R.check_file(base_path, project, only=args.only)
        result["vs_base"] = R.diff(base_result, result)
    report = _report_path(project, result) if project and not args.only and not args.no_save else None
    if report and report.exists():
        try:
            previous = json.loads(report.read_text(encoding="utf-8"))
            result["vs_previous"] = R.diff(previous, result)
            result["vs_previous"]["revision"] = {"before": (previous.get("model") or {}).get("revision"),
                                                 "after": result["model"].get("revision")}
        except (ValueError, OSError):
            previous = None
    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        _print_report(result, pack, model_path)
        if "vs_base" in result:
            _print_diff(f"Относительно базы {base_path.name}", result["vs_base"])
        if "vs_previous" in result:
            rev = result["vs_previous"]["revision"]
            _print_diff(f"С прошлого прогона (ревизия {rev['before']} → {rev['after']})", result["vs_previous"])
        if report:
            print(f"Отчёт: {report.relative_to(project)}")
        elif args.no_save:
            print("Отчёт не сохранён (--no-save).")
        elif args.only:
            print("Показаны только правила одной severity: отчёт в out/ не перезаписан.")
        else:
            print("Модель вне папки проекта: отчёт не сохранён.")
        if result["summary"]["fail"]:
            print("Дальше: исправьте замечания FAIL правками через edit и запустите check снова; "
                  "правило с источником покажет команда explain.")
        else:
            print("Дальше: разберите замечания WARN — исправить или осознанно принять (операция waive); "
                  "список «не запущено» проверьте глазами.")
    return 1 if result["summary"]["fail"] else 0


def cmd_compare(args) -> int:
    root = Path(args.dir)
    project = M.load_project(root)
    base_path = root / "apartment.json"
    paths = ([base_path] if base_path.exists() else []) + sorted((root / "variants").glob("*.json"))
    if not paths:
        print("В проекте нет ни базы apartment.json, ни вариантов.")
        return 2
    active = (root / project.get("active_model", "apartment.json")).resolve()
    rows, pack = [], None
    for path in paths:
        model = M.load(path)
        pack = P.for_model(model)
        if not pack.exists():
            print(f"Пакет {pack.code} не найден: сравнение не выполнено.")
            return 2
        result = R.check_file(path, root)
        rows.append({"name": result["model"].get("variant") or path.stem, "file": str(path.relative_to(root)),
                     "base": path == base_path, "active": path.resolve() == active,
                     "approval_level": result["approval_level"], "approval_basis": result["approval_basis"],
                     "fail": result["summary"]["fail"], "warn": result["summary"]["warn"],
                     "waived": result["summary"]["waived"], "not_run": result["summary"]["not_run"],
                     "rules_total": result["summary"]["rules"]["total"],
                     "metrics": result["metrics"], "thesis": result["model"].get("thesis") or "",
                     "fails": [f"{i['rule']} {i['id']}" for i in result["issues"] if i["level"] == "fail"]})
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    if any(r["rules_total"] == 0 for r in rows):
        print("В пакете нет правил: сравнение по проверкам не выполнено.")
        return 2
    head = ("вариант", "согл.", "fail", "warn", "не зап.", "коридоры", "хранение", "изол. комнат",
            "снос", "новые перегородки", "тезис")
    table = [head]
    for r in rows:
        m = r["metrics"]
        name = r["name"] + (" (база)" if r["base"] else "") + (" *" if r["active"] else "")
        table.append((name, str(r["approval_level"]), str(r["fail"]), str(r["warn"]), str(r["not_run"]),
                      _pct(m.get("corridor_share")), f"{m.get('storage_front_m')} м",
                      "—" if m.get("isolated_rooms") is None else str(m["isolated_rooms"]),
                      f"{m.get('demolish_m')} м / {m.get('demolish_m2')} м²",
                      f"{m.get('new_m')} м / {m.get('new_m2')} м²", r["thesis"] or "—"))
    widths = [max(len(row[c]) for row in table) for c in range(len(head) - 1)]
    for row in table:
        print("  ".join(cell.ljust(widths[c]) for c, cell in enumerate(row[:-1])) + "  " + row[-1])
    print("* — активная модель. Уровни согласования:")
    for level, entry in sorted(_scale(pack).items()):
        print(f"  {level} — {entry.get('title', '')}")
    for r in rows:
        if r["fails"]:
            print(f"{r['name']}: не проходит — {', '.join(r['fails'][:8])}")
    if len(rows) < 2:
        print("Вариантов нет: создайте их командой variant.")
    return 0


def _explain(pack, rule) -> None:
    region = f"/{pack.region}" if pack.region else ""
    print(f"{rule.get('id')} — {rule.get('title', '')}  (пакет {pack.code}{region})")
    print(f"  тип проверки: {rule.get('type')}; жёсткость: {rule.get('severity')}"
          + (f"; не выше {rule['max_level']}" if rule.get("max_level") else ""))
    if isinstance(rule.get("approval"), int):
        kind = "факт для согласования" if rule.get("outcome") == "notice" else "нарушение"
        print(f"  уровень согласования при срабатывании: {_approval_line(pack, rule['approval'])} ({kind})")
    if rule.get("applies"):
        print(f"  применяется: {json.dumps(rule['applies'], ensure_ascii=False)}")
    if rule.get("params"):
        print(f"  параметры (длины в мм, площади в м²): {json.dumps(rule['params'], ensure_ascii=False)}")
    print(f"  источник: {rule.get('source', '—')}")
    conf = rule.get("confidence", "memory")
    legend = pack.part("rules").get("confidence") or {}
    if isinstance(conf, dict):
        text = "; ".join(f"{k}: {v}" + (f" ({legend[v]})" if v in legend else "") for k, v in conf.items())
        hard = conf.get("min", "memory") == "primary"
    else:
        text = conf + (f" ({legend[conf]})" if conf in legend else "")
        hard = conf == "primary"
    print(f"  достоверность: {text}")
    if not hard and rule.get("severity") in ("law", "safety"):
        print("  норма не сверена с первоисточником: правило даёт только warn, не fail")
    if rule.get("note"):
        print(f"  примечание: {rule['note']}")
    print(f"  текст замечания: {rule.get('text', '—')}")


def cmd_explain(args) -> int:
    packs = []
    if args.target:
        model_path, _project = _resolve(args)
        packs = [P.for_model(M.load(model_path))]
    elif args.pack:
        packs = [P.Pack(args.pack, args.region)]
    else:
        for code in P.available():
            regions = P.Pack(code).part("manifest").get("regions") or []
            packs += [P.Pack(code)] + [P.Pack(code, r) for r in regions]
    found, shown = 0, set()
    for pack in packs:
        rule = R.find_rule(pack, args.rule)
        if rule is None:
            continue
        mark = json.dumps(rule, ensure_ascii=False, sort_keys=True)
        if (pack.code, mark) in shown:
            continue
        shown.add((pack.code, mark))
        if found:
            print()
        _explain(pack, rule)
        found += 1
    if not found:
        where = ", ".join(sorted({p.code for p in packs})) or "нет пакетов"
        print(f"Правило {args.rule} не найдено (пакеты: {where}).")
        return 2
    return 0


def register(sub) -> None:
    p = sub.add_parser("check", help="проверить планировку по правилам пакета страны")
    p.add_argument("target", help="файл модели или папка проекта")
    p.add_argument("--json", action="store_true", help="вывести отчёт в JSON")
    p.add_argument("--against", help="база для сравнения; по умолчанию meta.base модели")
    p.add_argument("--only", help="только правила одной жёсткости: law, safety или comfort")
    p.add_argument("--no-save", action="store_true", help="не записывать отчёт в out/")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("compare", help="таблица вариантов планировки: согласование, замечания, метрики")
    p.add_argument("dir", help="папка проекта")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("explain", help="показать правило пакета с источником")
    p.add_argument("rule", help="идентификатор правила, например KIT-03")
    p.add_argument("target", nargs="?", help="файл модели или папка проекта: взять её пакет и регион")
    p.add_argument("--pack", help="код пакета; без него правило ищется во всех пакетах")
    p.add_argument("--region", help="региональная надстройка пакета")
    p.set_defaults(func=cmd_explain)
