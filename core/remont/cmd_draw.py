"""Команды выпуска: draw — листы в SVG, album — альбом одним HTML-файлом."""
from __future__ import annotations

import json
from pathlib import Path

from . import album as A
from . import draw as D
from . import model as M
from . import pack as P
from . import validate as V


def _resolve(args) -> tuple[Path, Path | None]:
    """Путь к модели и к папке проекта. Аргумент — файл модели или папка проекта."""
    target = Path(args.target)
    if target.is_dir():
        return M.active_model_path(target), target
    project = target.parent if (target.parent / "project.json").exists() else None
    if project is None and (target.parent.parent / "project.json").exists():
        project = target.parent.parent
    return target, project


def _prepare(args):
    """Общая подготовка: модель, пакет, база, папка out. Возвращает словарь или код выхода."""
    model_path, project = _resolve(args)
    if not model_path.exists():
        print(f"Модель не найдена: {model_path}")
        return 2
    model = M.load(model_path)
    pack = P.for_model(model)
    if not pack.exists():
        print(f"Пакет страны «{pack.code}» не найден. Доступные: {', '.join(P.available())}.")
        return 2
    base = None
    name = model.get("meta", {}).get("base")
    if name and project and (project / name).exists() and (project / name).resolve() != model_path.resolve():
        base = M.load(project / name)
    issues = V.validate(model, base)
    errors = [i for i in issues if i["level"] == "error"]
    if errors and not getattr(args, "force", False):
        print(f"В модели ошибок схемы: {len(errors)}. Листы по такой модели не выпускаются.")
        for i in errors[:10]:
            print(f"  {i['id']}: {i['text']}  [{i['code']}]")
        print("Дальше: исправьте модель (команда validate покажет полный список) или добавьте --force.")
        return 2
    root = project or model_path.parent
    try:
        rel = str(model_path.resolve().relative_to(root.resolve()))
    except ValueError:
        rel = model_path.name
    if not pack.part("docs"):
        print(f"Внимание: в пакете «{pack.code}» нет docs.json — листы выйдут с ключами вместо подписей.")
    return {"model": model, "pack": pack, "base": base, "project": project, "root": root, "rel": rel,
            "out": root / "out", "path": model_path}


def _print_status(ctx) -> None:
    st = A.status(ctx["out"], ctx["model"], ctx["pack"], ctx["rel"])
    if st["state"] == "missing":
        print("Листы ещё не выпускались (нет out/album.json).")
        return
    if st["other_model"]:
        print(f"Внимание: листы в out/ выпущены из другой модели ({st['model']}), активная — {ctx['rel']}.")
    if st["stale"]:
        print(f"Устарели (модель изменилась, сейчас ревизия {st['revision']}): {', '.join(st['stale'])}.")
    if st["absent"]:
        print(f"Не выпущены: {', '.join(st['absent'])}.")
    if st["extra"]:
        print(f"Больше не входят в состав, файлы остались в out/sheets: {', '.join(st['extra'])}.")
    album = {"missing": "не собран", "stale": f"устарел (собран из ревизии {st.get('album_revision')})",
             "fresh": "актуален"}[st["album"]]
    print(f"Альбом: {album}.")
    if st["state"] == "fresh" and not st["absent"]:
        print("Выпущенные листы соответствуют модели.")


def _print_unconfirmed(model) -> None:
    ids = D.unconfirmed(model)
    if ids:
        print(f"Неподтверждённые сведения (допущение или неизвестно): {', '.join(map(str, ids))}. "
              "Проверьте их с пользователем до выпуска.")


def cmd_draw(args) -> int:
    ctx = _prepare(args)
    if isinstance(ctx, int):
        return ctx
    model, pack = ctx["model"], ctx["pack"]
    sheets = D.available(model, pack)
    if args.list:
        if args.json:
            st = A.status(ctx["out"], model, pack, ctx["rel"])
            print(json.dumps({"sheets": sheets, "status": st}, ensure_ascii=False, indent=1))
            return 0
        print(f"Листы-планы, пакет «{pack.code}», формат {D.Docs(pack).paper()[0]}:")
        for s in sheets:
            mark = "условный" if s["conditional"] else ""
            state = f"пропущен: {s['skip']}" if s["skip"] else "выпускается"
            print(f"  {s['kind']:14} {str(s['code']):6} {s['title']}  [{', '.join(x for x in (mark, state) if x)}]")
        _print_status(ctx)
        return 0
    if args.sheet in (None, "all"):
        kinds = [s["kind"] for s in sheets if not s["skip"]]
    else:
        kind = D.resolve(model, pack, args.sheet)
        if kind is None:
            print(f"Лист «{args.sheet}» не найден. Список: draw <проект> --list.")
            return 2
        skip = next(s["skip"] for s in sheets if s["kind"] == kind)
        if skip:
            print(f"Лист «{kind}» не выпускается: {skip}.")
            return 2
        kinds = [kind]
    custom = bool(args.out)
    out_dir = Path(args.out) if custom else ctx["out"] / "sheets"
    comp = A.write_sheets(model, pack, out_dir, kinds=kinds, base=ctx["base"], model_rel=ctx["rel"],
                          registry_dir=None if custom else ctx["out"], project=ctx["project"])
    if args.json:
        print(json.dumps({"written": [{"kind": s["kind"], "code": s["code"], "number": s["number"],
                                       "title": s["title"], "path": str(s["path"])} for s in comp["written"]],
                          "skipped": comp["skipped"], "warnings": comp["warnings"]}, ensure_ascii=False, indent=1))
        return 0
    print(f"Выпущено листов: {len(comp['written'])}, ревизия модели {model['meta'].get('revision')}, папка {out_dir}")
    for s in comp["written"]:
        print(f"  {s['number']:>2}. {s['title']}  → {s['path'].name}")
    if args.sheet in (None, "all"):
        for s in comp["skipped"]:
            print(f"  пропущен: {s['title']} — {s['reason']}")
    for w in comp["warnings"]:
        print(f"  внимание: {w}")
    _print_unconfirmed(model)
    print("Дальше: посмотрите листы и соберите альбом командой album.")
    return 0


def cmd_album(args) -> int:
    ctx = _prepare(args)
    if isinstance(ctx, int):
        return ctx
    model, pack = ctx["model"], ctx["pack"]
    if args.status:
        st = A.status(ctx["out"], model, pack, ctx["rel"])
        if args.json:
            print(json.dumps(st, ensure_ascii=False, indent=1))
        else:
            _print_status(ctx)
        return 0 if st["state"] == "fresh" and st["album"] == "fresh" else 1
    custom = bool(args.out)
    html_path = Path(args.out) if custom else ctx["out"] / "album.html"
    comp = A.build(model, pack, html_path, sheets_dir=None if custom else ctx["out"] / "sheets", base=ctx["base"],
                   model_rel=ctx["rel"], registry_dir=None if custom else ctx["out"], project=ctx["project"])
    if args.json:
        print(json.dumps({"html": str(html_path), "pages": comp["pages"],
                          "sheets": [{"number": s["number"], "kind": s["kind"], "code": s["code"], "title": s["title"]}
                                     for s in comp["sheets"]],
                          "skipped": comp["skipped"], "warnings": comp["warnings"],
                          "not_included": comp.get("not_included", [])}, ensure_ascii=False, indent=1))
        return 0
    print(f"Альбом собран: {html_path}")
    print(f"Листов {len(comp['sheets'])}, страниц {comp['pages']}, формат {D.Docs(pack).paper()[0]}, "
          f"ревизия модели {model['meta'].get('revision')}.")
    for s in comp["sheets"]:
        print(f"  {s['number']:>2}. {s['title']}")
    for s in comp["skipped"]:
        print(f"  не вошёл: {s['title']} — {s['reason']}")
    for w in comp["warnings"]:
        print(f"  внимание: {w}")
    if comp.get("not_included"):
        print(f"Рядом есть {', '.join(comp['not_included'])}: в альбом этой версии они не включаются.")
    _print_unconfirmed(model)
    print("Дальше: откройте файл в браузере; PDF — «Печать» → «Сохранить как PDF», поля «Нет», масштаб 100 %.")
    print("После любой правки модели альбом устаревает: проверка — album <проект> --status.")
    return 0


def register(sub) -> None:
    p = sub.add_parser("draw", help="выпустить листы-планы в SVG")
    p.add_argument("target", help="файл модели или папка проекта")
    p.add_argument("--sheet", default="all", help="код листа из пакета, его имя (survey, furniture, …) или all")
    p.add_argument("--out", help="папка для SVG; по умолчанию <проект>/out/sheets")
    p.add_argument("--list", action="store_true", help="показать листы, условные пропуски и что устарело")
    p.add_argument("--force", action="store_true", help="рисовать, даже если в модели есть ошибки схемы")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_draw)

    p = sub.add_parser("album", help="собрать альбом в один HTML-файл для печати в PDF")
    p.add_argument("target", metavar="dir", help="папка проекта или файл модели")
    p.add_argument("--out", help="файл альбома; по умолчанию <проект>/out/album.html")
    p.add_argument("--status", action="store_true", help="только проверить, не устарел ли альбом (код 1 — устарел)")
    p.add_argument("--force", action="store_true", help="собирать, даже если в модели есть ошибки схемы")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_album)
