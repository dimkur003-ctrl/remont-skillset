"""Локальная коллекция визуальных референсов для проекта."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from . import model as M


def digest(value):
    return hashlib.sha256(value).hexdigest()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2).encode()


def publish(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    Path(tmp.name).replace(path)


def add(project, model, *, file=None, url=None, price=None, note=None, room=None, item=None):
    if not (file or url):
        raise ValueError("Приложите изображение или ссылку")
    if url and (urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc):
        raise ValueError("Нужна полная ссылка http(s)")
    if room and M.section_of(model, room) != "rooms":
        raise ValueError("Комната не найдена")
    if item and (M.section_of(model, item) != "items" or
                 (room and M.get(model, item).get("room") != room)):
        raise ValueError("Проверьте идентификатор предмета и комнату")
    row = dict(url=url, price=price, note=note, room=None if item else room, item=item, image=None)
    root = Path(project) / "references"
    if file:
        source = Path(file)
        suffix = source.suffix.lower()
        if suffix not in {".png", ".jpg", ".jpeg", ".webp", ".avif", ".heic", ".gif"}:
            raise ValueError("Используйте PNG, JPEG, WebP, AVIF, HEIC или GIF")
        data = source.read_bytes()
        if not data:
            raise ValueError("Пустой файл изображения")
        row["image"] = digest(data) + suffix
        publish(root / "images" / row["image"], data)
    key = digest(encoded(row))
    publish(root / "entries" / (key + ".json"), encoded(row))
    return row


def entries(project):
    if project is None:
        return []
    return [json.loads(path.read_text(encoding="utf-8"))
            for path in sorted((Path(project) / "references" / "entries").glob("*.json"))]


def for_room(project, model, room):
    items = {i["id"] for i in M.items_in(model, room)}
    return [row for row in entries(project)
            if (row["item"] in items if row["item"] else row["room"] in (None, room))]


def attach(project, rows, out):
    lines = ["Design references provided by the client. Keep the geometry from scene.svg."]
    for row in rows:
        label = row["item"] or row["room"] or "whole apartment"
        lines.append(f"- {label}: " + (row["note"] or "visual reference"))
        if row["image"]:
            name = row["image"]
            if Path(name).name != name:
                raise ValueError("Некорректное имя файла референса")
            data = (Path(project) / "references" / "images" / name).read_bytes()
            publish(out / "references" / name, data)
            lines.append(f"  Image: references/{name}")
        if row["url"]:
            lines.append(f"  Source: {row['url']}")
        if row["price"]:
            lines.append(f"  Price supplied by client: {row['price']}")
    return "\n".join(lines) + "\n"
