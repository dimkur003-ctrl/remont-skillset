"""Команды визуализации: view3d (3D-вид одним HTML-файлом) и renderpack (пакет для рендера)."""
from __future__ import annotations

import json
from pathlib import Path

from . import model as M
from . import pack as P
from . import references as refs
from . import render as R
from . import validate as V
from . import view3d as V3


def _resolve(args) -> tuple[Path, Path | None]:
    """Путь к модели и к папке проекта. Аргумент — файл модели или папка проекта."""
    target = Path(args.target)
    if target.is_dir():
        return M.active_model_path(target), target
    project = target.parent if (target.parent / "project.json").exists() else None
    if project is None and (target.parent.parent / "project.json").exists():
        project = target.parent.parent
    return target, project


def _schema_errors(model) -> int:
    try:
        return sum(1 for i in V.validate(model) if i["level"] == "error")
    except Exception:  # схема сломана настолько, что проверка не отработала
        return -1


def _warn_schema(model) -> None:
    errors = _schema_errors(model)
    if errors > 0:
        print(f"Внимание: в модели ошибок схемы: {errors} (команда validate покажет список). "
              f"Вид построен по тому, что удалось прочитать.")
    elif errors < 0:
        print("Внимание: проверка схемы не запустилась. Вид построен по тому, что удалось прочитать.")


def cmd_view3d(args) -> int:
    model_path, project = _resolve(args)
    model = M.load(model_path)
    pack = P.for_model(model)
    base = project if project else model_path.parent
    out = Path(args.out) if args.out else base / "out" / "view3d.html"
    try:
        info = V3.write(model, pack, out)
    except (KeyError, TypeError, ValueError) as exc:
        print(f"3D-вид не построен: модель не читается ({exc!r}). Запустите validate и исправьте ошибки.")
        return 2
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=1))
        return 0
    print(f"3D-вид записан: {info['path']} ({info['bytes'] / 1024:.0f} КБ)")
    print(f"  ревизия {info['revision']}, помещений {info['rooms']}, предметов {info['items']}, стен {info['walls']}")
    _warn_schema(model)
    if info["skipped"]:
        print(f"  не показаны (косые стены или объекты без геометрии): {', '.join(map(str, info['skipped']))}")
    if not info["has_ui"]:
        print(f"  в пакете {pack.code} нет render.json: подписи показаны ключами, цвета запасные.")
    print("Дальше: откройте файл в браузере двойным щелчком, сеть и сервер не нужны. "
          "Правки из просмотрщика приходят списком операций: edit <проект> --ops-file patch.json, затем check.")
    return 0


def _room_or_none(model, room_id):
    if room_id and M.section_of(model, room_id) == "rooms":
        return M.get(model, room_id)
    return None


def _review(project, model, current=None, accept=None):
    """Подтверждения пользователя переживают перезапуск и относятся к конкретным входным данным."""
    rooms = [r for r in model.get("rooms", []) if V3._valid_room(r)]
    state = M.load_project(project) if project else {}
    accepted = state.get("accepted_renders", {})
    sha = M.sha(model)

    def signature(room):
        rows = refs.for_room(project, model, room)
        return refs.digest(refs.encoded([sha, rows]))

    if accept:
        if not project:
            raise ValueError("Для подтверждения нужна папка проекта")
        camera = json.loads((Path(accept) / "camera.json").read_text(encoding="utf-8"))
        current = camera["room"]
        if (not any(r["id"] == current for r in rooms) or camera["model"]["sha"] != sha
                or camera.get("references", []) != refs.for_room(project, model, current)):
            raise ValueError("Модель или референсы изменились. Соберите актуальный пакет.")
        accepted[current] = signature(current)
        state["accepted_renders"] = accepted
        refs.publish(Path(project) / "project.json", refs.encoded(state))
    pending = [r for r in rooms if accepted.get(r["id"]) != signature(r["id"])]
    remaining = [r for r in pending if r["id"] != current]
    following = remaining[0] if remaining else None
    early = state.get("stage") == "furnish"
    destination = ("detail" if early else "estimate")
    label = "перейти к детализации" if early else "перейти к смете"
    action = "перейти к комнате «" + (following.get("name") or following["id"]) + "»" if following else label
    return {"pending": [r["id"] for r in pending], "next_room": following["id"] if following else None,
            "next_stage": None if following else destination, "action": action}


def _list(model, pack, project, as_json) -> int:
    unit = V3.unit_info(pack)
    rooms = []
    for room in model.get("rooms", []):
        if not V3._valid_room(room):
            continue
        _, _, w, d = M.bbox(room["polygon"])
        rooms.append({"id": room.get("id"), "name": room.get("name") or pack.term("roles", room.get("role", "other")),
                      "size": f"{V3.fmt_len(w, unit)} × {V3.fmt_len(d, unit)} {unit['label']}",
                      "items": len(M.items_in(model, room.get("id"))),
                      "views": [{"from": vp["key"], "kind": vp["kind"], "label": vp["label"],
                                 "blocked": vp["blocked"]} for vp in R.room_views(model, room, pack)]})
    packs = R.existing(project, model) if project else []
    review = _review(project, model)
    if as_json:
        print(json.dumps({"rooms": rooms, "packs": packs, "review": review}, ensure_ascii=False, indent=1))
        return 0
    if not rooms:
        print("В модели нет помещений с контуром: пакет для рендера собрать не из чего.")
        return 2
    for room in rooms:
        print(f"{room['id']}  {room['name']}  {room['size']}, предметов {room['items']}")
        for view in room["views"]:
            print(f"    --from {view['from']:<4} {view['label']}")
    if packs:
        print("Собранные пакеты:")
        for entry in packs:
            mark = "актуален" if entry["status"] == "fresh" else "УСТАРЕЛ, соберите заново"
            print(f"  {entry['dir']}  {entry['room']} {entry['view']}, ревизия {entry['revision']} — {mark}")
    print("Продолжение: " + review["action"])
    print("Ракурс: renderpack <проект> --room <id> [--from <вид>]. Без --from берётся первый вид, "
          "где место камеры свободно.")
    return 0


def cmd_renderpack(args) -> int:
    model_path, project = _resolve(args)
    model = M.load(model_path)
    pack = P.for_model(model)
    if args.accept:
        try:
            review = _review(project, model, accept=args.accept)
        except (ValueError, KeyError) as exc:
            print(exc)
            return 2
        print(json.dumps(review, ensure_ascii=False) if args.json else "Принято. Дальше: " + review["action"])
        return 0
    if args.list:
        return _list(model, pack, project, args.json)
    if not args.room:
        print("Укажите помещение: --room <id>. Список помещений и видов: renderpack <проект> --list.")
        return 2
    room = _room_or_none(model, args.room)
    if room is None or not V3._valid_room(room):
        ids = ", ".join(str(r.get("id")) for r in model.get("rooms", []))
        print(f"Помещение {args.room} не найдено. Есть: {ids or 'нет помещений'}.")
        return 2
    base = project if project else model_path.parent
    out = Path(args.out) if args.out else R.next_dir(base, room.get("id"))
    try:
        info = R.build(model, pack, room.get("id"), out, project=project, spec=getattr(args, "from"))
    except KeyError as exc:
        keys = ", ".join(vp["key"] for vp in R.room_views(model, room, pack))
        print(f"Вид {exc.args[0]} не найден. Для {room.get('id')} доступны: {keys}, либо число градусов "
              f"(0 — взгляд к верху плана, по часовой стрелке).")
        return 2
    info["review"] = _review(project, model, current=room["id"])
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=1))
        return 0
    print(f"Пакет для рендера собран: {info['dir']}")
    print(f"  помещение {info['room']}, вид {info['view']} ({info['view_label']}), ревизия {info['revision']}")
    print(f"  файлы: {', '.join(info['files'])}")
    _warn_schema(model)
    if info["blocked"]:
        print("  Внимание: место камеры занято высокой мебелью, вид может быть закрыт. Выберите другой: --list.")
    if info["out_of_frame"]:
        print(f"  За камерой, в кадр не попадают: {', '.join(info['out_of_frame'])}. "
              f"Чтобы показать их, соберите ещё один пакет с другой стороны.")
    if not info["has_templates"]:
        print(f"  в пакете {pack.code} нет шаблонов фраз (render.json): prompt.md содержит сырые факты.")
    print("Дальше: покажите пользователю README.md из папки. Картинку набор не рисует: "
          "prompt.md и scene.svg отдают в модель генерации изображений, которая есть у пользователя. "
          "После правки модели пакет устаревает.")
    print("После показа: принять и " + info["review"]["action"] + ", внести правку или добавить референс.")
    return 0


def register(sub) -> None:
    p = sub.add_parser("view3d", help="3D-вид квартиры одним HTML-файлом")
    p.add_argument("target", help="файл модели или папка проекта")
    p.add_argument("--out", help="куда записать файл; по умолчанию <проект>/out/view3d.html")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_view3d)

    p = sub.add_parser("renderpack", help="пакет для рендера: описание сцены, камера, каркас, товары")
    p.add_argument("target", help="файл модели или папка проекта")
    p.add_argument("--room", help="идентификатор помещения")
    p.add_argument("--from", help="откуда смотреть: сторона N|E|S|W, угол NW|NE|SE|SW, идентификатор двери "
                                  "или окна, C — из середины, либо азимут взгляда в градусах")
    p.add_argument("--out", help="папка пакета; по умолчанию <проект>/out/render/<помещение>-<n>")
    p.add_argument("--accept", metavar="ПАПКА_ПАКЕТА", help="записать подтверждение показанного рендера")
    p.add_argument("--list", action="store_true", help="показать помещения и разумные виды")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_renderpack)
