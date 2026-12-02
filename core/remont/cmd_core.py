"""Базовые команды: init, status, stage, validate, edit, variant, use, ops."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from . import edit as E
from . import model as M
from . import pack as P
from . import validate as V

STAGES = ["survey", "brief", "layout", "furnish", "detail", "render", "estimate", "album"]


def _print_issues(issues) -> None:
    for i in sorted(issues, key=lambda i: (i["level"] != "error", str(i["id"]))):
        mark = "ОШИБКА" if i["level"] == "error" else "внимание"
        print(f"  {mark:9} {i['id']}: {i['text']}  [{i['code']}]")


def _resolve(args) -> tuple[Path, Path | None]:
    """Путь к модели и к папке проекта. Аргумент — файл модели или папка проекта."""
    target = Path(args.target)
    if target.is_dir():
        return M.active_model_path(target), target
    project = target.parent if (target.parent / "project.json").exists() else None
    if project is None and (target.parent.parent / "project.json").exists():
        project = target.parent.parent
    return target, project


def _base_for(model: dict, project: Path | None):
    name = model["meta"].get("base")
    if name and project and (project / name).exists():
        return M.load(project / name)
    return None


def cmd_init(args) -> int:
    root = Path(args.dir)
    if (root / "project.json").exists():
        print(f"В {root} уже есть проект.")
        return 2
    root.mkdir(parents=True, exist_ok=True)
    (root / "variants").mkdir(exist_ok=True)
    (root / "out").mkdir(exist_ok=True)
    project = {"schema": "remont-project/0.1", "name": args.name, "stage": "survey",
               "active_model": "apartment.json", "pack": args.pack, "region": args.region}
    (root / "project.json").write_text(json.dumps(project, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    model = {"meta": {"schema": M.SCHEMA, "units": "mm", "name": args.name, "country_pack": args.pack,
                      "region": args.region, "lang": args.lang, "currency": args.currency,
                      "revision": 0, "variant": "as_is", "north_deg": 0, "ceiling_height": 2700,
                      "building": {"structure": "unknown", "series": "", "floor": None, "floors_total": None,
                                   "gas": False, "stove": "unknown", "below": "unknown", "slabs": "unknown"}},
             "walls": [], "openings": [], "rooms": [], "fixed": [], "items": [], "points": [],
             "materials": [], "requirements": [], "decisions": [], "waivers": {}, "artifacts": []}
    M.save(model, root / "apartment.json")
    print(f"Проект создан: {root}")
    print("Дальше: заполните apartment.json по плану «как есть» (скил плана) и запустите validate.")
    return 0


def cmd_status(args) -> int:
    root = Path(args.dir)
    project = M.load_project(root)
    model_path = root / project.get("active_model", "apartment.json")
    print(f"Проект: {project.get('name')}  |  этап: {project.get('stage')}  |  пакет: {project.get('pack')} {project.get('region') or ''}")
    print(f"Активная модель: {project.get('active_model')}")
    if model_path.exists():
        model = M.load(model_path)
        issues = V.validate(model, _base_for(model, root))
        errors = sum(1 for i in issues if i["level"] == "error")
        warnings = len(issues) - errors
        area = sum(M.room_area_m2(r) for r in model["rooms"] if isinstance(r.get("polygon"), list))
        print(f"  ревизия {model['meta'].get('revision')}, помещений {len(model['rooms'])}, площадь {area:.1f} м², "
              f"предметов {len(M.active(model['items']))}, точек {len(M.active(model['points']))}")
        print(f"  схема: ошибок {errors}, замечаний {warnings}")
        stale = [a for a in model.get("artifacts", []) if a.get("status") == "stale"]
        if stale:
            print(f"  устаревших листов: {len(stale)}")
        reqs = model.get("requirements", [])
        if reqs:
            met = sum(1 for r in reqs if r.get("status") == "met")
            print(f"  требований {len(reqs)}, выполнено {met}")
    variants = sorted(p.name for p in (root / "variants").glob("*.json")) if (root / "variants").is_dir() else []
    print(f"Варианты: {', '.join(variants) if variants else 'нет'}")
    for name, label in (("brief.json", "бриф"), ("estimate.json", "смета")):
        print(f"  {label}: {'есть' if (root / name).exists() else 'нет'}")
    return 0


def cmd_stage(args) -> int:
    root = Path(args.dir)
    project = M.load_project(root)
    if args.stage not in STAGES:
        print(f"Этап должен быть одним из: {', '.join(STAGES)}")
        return 2
    project["stage"] = args.stage
    (root / "project.json").write_text(json.dumps(project, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Этап проекта: {args.stage}")
    return 0


def cmd_validate(args) -> int:
    model_path, project = _resolve(args)
    model = M.load(model_path)
    base = M.load(args.against) if args.against else _base_for(model, project)
    issues = V.validate(model, base)
    if args.json:
        print(json.dumps(issues, ensure_ascii=False, indent=1))
    else:
        errors = sum(1 for i in issues if i["level"] == "error")
        print(f"{model_path.name}: ошибок {errors}, замечаний {len(issues) - errors}")
        _print_issues(issues)
    return 1 if V.has_errors(issues) else 0


def cmd_edit(args) -> int:
    model_path, project = _resolve(args)
    model = M.load(model_path)
    if args.ops_file:
        raw = sys.stdin.read() if args.ops_file == "-" else Path(args.ops_file).read_text(encoding="utf-8")
    else:
        raw = args.ops
    if not raw:
        print("Передайте операции: --ops '<json>' или --ops-file <файл>. Список операций: команда ops.")
        return 2
    try:
        ops = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"Операции должны быть корректным JSON: {exc}")
        return 2
    if isinstance(ops, dict):
        ops = [ops]
    try:
        new, messages, issues = E.apply(model, ops, _base_for(model, project))
    except E.EditError as exc:
        print(f"Правка не применена: {exc}")
        return 2
    for message in messages:
        print(f"  {message}")
    if args.dry_run:
        print("Пробный прогон: модель не записана.")
        return 0
    M.save(new, model_path)
    if project:
        E.journal(project / "journal.jsonl", new, ops, messages, args.note or "")
    print(f"Записано: {model_path.name}, ревизия {new['meta']['revision']}. Листы помечены устаревшими.")
    warnings = [i for i in issues if i["level"] == "warning"]
    if warnings:
        print(f"Замечаний схемы: {len(warnings)} (команда validate покажет список).")
    print("Дальше: запустите check, чтобы увидеть, что правка изменила в проверках.")
    return 0


def cmd_variant(args) -> int:
    root = Path(args.dir)
    project = M.load_project(root)
    source = root / (args.source or project.get("active_model", "apartment.json"))
    target = root / "variants" / f"{args.name}.json"
    if target.exists():
        print(f"Вариант {args.name} уже существует.")
        return 2
    model = M.load(source)
    model["meta"]["variant"] = args.name
    model["meta"]["base"] = "apartment.json"
    model["meta"]["thesis"] = args.thesis or ""
    model["artifacts"] = []
    M.save(model, target)
    print(f"Создан вариант variants/{args.name}.json из {source.name}.")
    return 0


def cmd_use(args) -> int:
    root = Path(args.dir)
    project = M.load_project(root)
    rel = args.model
    if not (root / rel).exists() and (root / "variants" / f"{rel}.json").exists():
        rel = f"variants/{rel}.json"
    if not (root / rel).exists():
        print(f"Модель {args.model} не найдена.")
        return 2
    project["active_model"] = rel
    (root / "project.json").write_text(json.dumps(project, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Активная модель: {rel}")
    return 0


def cmd_ops(args) -> int:
    for name, fn in E.OPS.items():
        doc = (fn.__doc__ or "").strip().splitlines()[0]
        print(f"{name:16} {doc}")
    return 0


def cmd_packs(args) -> int:
    for code in P.available():
        manifest = P.Pack(code).part("manifest")
        print(f"{code:8} {manifest.get('title', '')}  регионы: {', '.join(manifest.get('regions', [])) or 'нет'}")
    return 0


def register(sub) -> None:
    p = sub.add_parser("init", help="создать папку проекта")
    p.add_argument("dir")
    p.add_argument("--name", default="Квартира")
    p.add_argument("--pack", default="ru")
    p.add_argument("--region", default="ru-MOW")
    p.add_argument("--lang", default="ru")
    p.add_argument("--currency", default="RUB")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("status", help="состояние проекта")
    p.add_argument("dir")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("stage", help="записать текущий этап проекта")
    p.add_argument("dir")
    p.add_argument("stage")
    p.set_defaults(func=cmd_stage)

    p = sub.add_parser("validate", help="проверить модель на соответствие схеме")
    p.add_argument("target", help="файл модели или папка проекта")
    p.add_argument("--against", help="база для сверки неизменяемого слоя")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("edit", help="применить операции правки к модели")
    p.add_argument("target", help="файл модели или папка проекта")
    p.add_argument("--ops", help="операция или список операций в JSON")
    p.add_argument("--ops-file", help="файл с операциями; '-' читает стандартный ввод")
    p.add_argument("--note", help="пояснение для журнала: фраза пользователя")
    p.add_argument("--dry-run", action="store_true", help="показать результат, не записывая")
    p.set_defaults(func=cmd_edit)

    p = sub.add_parser("variant", help="создать вариант планировки копией модели")
    p.add_argument("dir")
    p.add_argument("name")
    p.add_argument("--source", help="откуда копировать; по умолчанию активная модель")
    p.add_argument("--thesis", help="тезис варианта одной фразой")
    p.set_defaults(func=cmd_variant)

    p = sub.add_parser("use", help="сделать модель активной")
    p.add_argument("dir")
    p.add_argument("model", help="имя варианта или путь относительно проекта")
    p.set_defaults(func=cmd_use)

    p = sub.add_parser("ops", help="список операций правки")
    p.set_defaults(func=cmd_ops)

    p = sub.add_parser("packs", help="список пакетов стран")
    p.set_defaults(func=cmd_packs)
