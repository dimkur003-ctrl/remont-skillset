"""Приём изображений, ссылок и названных пользователем цен."""
import json
from pathlib import Path

from . import brief as B
from . import references as refs


def run(args):
    project = Path(args.target)
    if not project.is_dir():
        print("Укажите существующую папку проекта")
        return 2
    if args.list:
        result = refs.entries(project)
    else:
        try:
            result = refs.add(project, B.load_model(project) or {}, file=args.file, url=args.url,
                              price=args.price, note=args.note, room=args.room, item=args.item)
        except ValueError as exc:
            print(exc)
            return 2
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


def register(sub):
    p = sub.add_parser("reference", help="сохранить референс в проекте или посмотреть коллекцию")
    p.add_argument("target")
    for option in ("file", "url", "price", "note", "room", "item"):
        p.add_argument("--" + option)
    p.add_argument("--list", action="store_true")
    p.set_defaults(func=run)
