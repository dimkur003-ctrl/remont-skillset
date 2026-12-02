"""Бриф: что известно о жизни семьи до планировки.

Контракт файла brief.json описан в docs/BRIEF.md. Вопросы, варианты ответов,
условия веток и все тексты для человека лежат в пакете страны (часть `brief`);
здесь только механика: что выводится из модели, какой вопрос следующий, какие
ветки сработали, готов ли бриф к планировке, как собрать документ и перенести
требования в модель. Модуль не содержит ни одного вопроса и ни одного порога.
"""
from __future__ import annotations

import copy
import datetime
import json
import re
from pathlib import Path

from . import edit as E
from . import model as M
from . import pack as P

SCHEMA = "remont-brief/0.1"
FILE = "brief.json"
DOC = "brief.md"
STATUSES = ("answered", "inferred", "assumed", "open")
PRIORITIES = ("must", "want", "never")
SOURCES = ("question", "story", "model", "default", "reported")
CHECK_TYPES = ("exists", "min_size", "count", "adjacent", "not_adjacent",
               "behind_door", "not_in_room", "clear_path", "manual")
LISTS = {"conflict": ("conflicts", "C-"), "question": ("open_questions", "Q-"),
         "assumption": ("assumptions", "A-"), "scenario": ("scenarios", "S")}
_COMPACT = {"id", "kind", "name", "size", "qty", "age", "relation"}


class BriefError(Exception):
    """Команду брифа выполнить нельзя; текст объясняет почему."""


def now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


# ---------- файлы проекта ----------

def project_dir(target) -> Path:
    """Папка проекта по аргументу команды: папка проекта или файл внутри неё."""
    target = Path(target)
    if target.is_dir():
        return target
    if (target.parent / "project.json").exists():
        return target.parent
    if (target.parent.parent / "project.json").exists():
        return target.parent.parent
    return target.parent


def load_model(project: Path):
    """Активная модель проекта или None, если её ещё нет."""
    try:
        path = M.active_model_path(project)
    except FileNotFoundError:
        path = project / "apartment.json"
    return M.load(path) if path.exists() else None


def pack_for(project: Path, model: dict | None = None) -> P.Pack:
    if model is not None and model.get("meta", {}).get("country_pack"):
        return P.for_model(model)
    try:
        info = M.load_project(project)
    except FileNotFoundError:
        info = {}
    return P.Pack(info.get("pack", "ru"), info.get("region"))


def load(project: Path) -> dict:
    path = Path(project) / FILE
    if not path.exists():
        raise BriefError(f"в {project} нет {FILE}: сначала выполните brief init")
    with open(path, encoding="utf-8") as fh:
        brief = json.load(fh)
    for key in ("requirements", "conflicts", "assumptions", "open_questions", "scenarios", "deferred"):
        brief.setdefault(key, [])
    for key in ("meta", "facts", "slots", "household", "horizon", "budget"):
        brief.setdefault(key, {})
    return brief


def save(project: Path, brief: dict) -> None:
    brief["meta"]["updated"] = now()
    text = json.dumps(brief, ensure_ascii=False, indent=1)
    (Path(project) / FILE).write_text(text + "\n", encoding="utf-8")


# ---------- определения из пакета ----------

class Defs:
    """Вопросы брифа из пакета страны; отсутствующие части читаются как пустые."""

    def __init__(self, part: dict | None):
        part = part or {}
        self.part = part
        self.slots = [s for s in part.get("slots", []) if s.get("id")]
        self.branches = [b for b in part.get("branches", []) if b.get("id")]
        self.notes = [n for n in part.get("notes", []) if n.get("id")]
        self.intro = part.get("intro") if (part.get("intro") or {}).get("id") else None
        self.closing = part.get("closing") if (part.get("closing") or {}).get("id") else None
        self.deferred = part.get("deferred", {}) or {}
        self.limits = part.get("limits", {}) or {}
        self.texts = part.get("texts", {}) or {}
        self.fact_defs = part.get("facts", {}) or {}
        self._index = {}
        for s in self.slots:
            self._index[s["id"]] = ("core", s, None)
        for b in self.branches:
            for q in b.get("questions", []):
                self._index[q["id"]] = ("branch", q, b)
        for n in self.notes:
            self._index[n["id"]] = ("note", n, None)
        if self.intro:
            self._index[self.intro["id"]] = ("intro", self.intro, None)
        if self.closing:
            self._index[self.closing["id"]] = ("closing", self.closing, None)
        for stage, items in self.deferred.items():
            for q in items:
                self._index.setdefault(q["id"], ("deferred", q, {"id": stage}))

    def find(self, qid: str):
        """(вид, определение, родитель) или None. Вид: core, branch, note, intro, closing, deferred."""
        return self._index.get(qid)

    def branch(self, bid: str):
        for b in self.branches:
            if b["id"] == bid:
                return b
        return None

    def title(self, qid: str) -> str:
        hit = self.find(qid)
        return (hit[1].get("title") or qid) if hit else qid

    def t(self, key: str, default: str | None = None) -> str:
        """Текст для человека из пакета; без пакета — нейтральный ключ."""
        return self.texts.get(key, default if default is not None else key)

    def per_person(self, qid: str) -> bool:
        hit = self.find(qid)
        if not hit:
            return False
        kind, defn, parent = hit
        return bool(defn.get("per_person") or (kind == "branch" and parent.get("per_person")))


# ---------- что выводится из модели ----------

def facts_from_model(model: dict | None) -> dict:
    """Сведения о квартире, которые видны из плана и о которых не надо спрашивать."""
    if not model:
        return {}
    rooms = [r for r in model.get("rooms", [])
             if isinstance(r.get("polygon"), list) and len(r["polygon"]) >= 3]
    if not rooms:
        return {}
    meta = model.get("meta", {})
    building = meta.get("building", {}) or {}
    roles = [r.get("role") for r in rooms]
    inside = [r for r in rooms if r.get("role") != "balcony"]
    items = M.active(model.get("items", []))
    kinds = {i.get("kind") for i in items}
    kitchens = [r for r in rooms if r.get("role") in M.KITCHEN_ROLES]
    combined, baths, wcs = roles.count("bath_combined"), roles.count("bath"), roles.count("wc")
    if combined and (baths or wcs):
        bath_type = "mixed"
    elif combined:
        bath_type = "combined"
    elif baths or wcs:
        bath_type = "separate"
    else:
        bath_type = "none"
    facts = {
        "area_m2": round(sum(M.room_area_m2(r) for r in inside), 1),
        "rooms_total": len(inside),
        "living_rooms": sum(1 for r in rooms if r.get("role") in M.LIVING_ROLES),
        "room_list": [{"id": r.get("id"), "name": r.get("name"), "role": r.get("role"),
                       "area_m2": M.room_area_m2(r)} for r in rooms],
        "windows": sum(1 for o in M.active(model.get("openings", [])) if o.get("type") == "window"),
        "balcony": "balcony" in roles,
        "gas": building.get("gas"),
        "stove": building.get("stove"),
        "wet_zones": [{"id": r.get("id"), "name": r.get("name")} for r in rooms
                      if r.get("role") in M.WET_ROLES or r.get("wet_original")],
        "bathrooms": combined + max(baths, wcs),
        "toilets": combined + wcs,
        "bath_type": bath_type,
        "kitchen_type": kitchens[0].get("role") if kitchens else "none",
        "kitchen_area_m2": M.room_area_m2(kitchens[0]) if kitchens else None,
        "ceiling_height_mm": meta.get("ceiling_height"),
        "floor": building.get("floor"),
        "floors_total": building.get("floors_total"),
        "structure": building.get("structure"),
        "below": building.get("below"),
        "bearing_walls": sum(1 for w in M.active(model.get("walls", [])) if w.get("layer") == "bearing"),
        "bathtub": "bathtub" in kinds,
        "shower": "shower" in kinds,
        "washer": "washer" in kinds,
        "dryer": "dryer" in kinds,
        "storage_rooms": sum(1 for r in rooms if r.get("role") in ("storage", "wardrobe")),
        "keep_items": [i.get("name") or i.get("kind") for i in items if i.get("keep")],
    }
    return {k: v for k, v in facts.items() if v is not None}


def fact_value(brief: dict, name: str):
    return (brief.get("facts", {}).get(name) or {}).get("value")


def fmt_fact(defs: Defs, name: str, value) -> str:
    """Строка «название: значение» для сведений из плана."""
    info = defs.fact_defs.get(name, {})
    label = info.get("label", name)
    if isinstance(value, bool):
        shown = defs.t("yes") if value else defs.t("no")
    elif isinstance(value, list):
        shown = ", ".join(str(v.get("name") or v.get("id")) if isinstance(v, dict) else str(v) for v in value)
        shown = shown or defs.t("empty", "—")
    else:
        shown = info.get("values", {}).get(str(value), str(value))
    unit = info.get("unit")
    return f"{label}: {shown}{' ' + unit if unit else ''}"


# ---------- создание ----------

def _blank_entry(kind: str = "core") -> dict:
    return {"kind": kind, "status": "open", "answer": None, "quote": "", "source": None,
            "by": None, "at": None, "voices": {}}


def entry(brief: dict, qid: str) -> dict:
    """Запись ответа; для незаданного вопроса — пустая со статусом open."""
    return brief.get("slots", {}).get(qid) or _blank_entry()


def _apply_facts(brief: dict, defs: Defs, model: dict | None) -> list[str]:
    """Обновляет сведения из плана и пункты, которые из них заполняются."""
    filled = []
    facts = facts_from_model(model)
    stamp = now()
    revision = (model or {}).get("meta", {}).get("revision")
    brief["facts"] = {name: {"value": value, "status": "inferred", "source": "model",
                             "revision": revision, "at": stamp}
                      for name, value in facts.items()}
    for slot in defs.slots:
        for rule in slot.get("from_model", []) or []:
            if rule.get("use") != "answer" or rule.get("fact") not in facts:
                continue
            item = brief["slots"].setdefault(slot["id"], _blank_entry("core"))
            if item["status"] not in ("open", "inferred"):
                continue
            value = facts[rule["fact"]]
            if rule.get("field"):
                answer = item["answer"] if isinstance(item.get("answer"), dict) else {}
                answer[rule["field"]] = value
                item["answer"] = answer
                continue  # часть ответа известна, остальное спросят
            item.update({"status": "inferred", "answer": value, "source": "model",
                         "quote": "", "at": stamp})
            filled.append(slot["id"])
    return filled


def create(project: Path, model: dict | None, pk: P.Pack) -> tuple[dict, list[str]]:
    """Новый бриф: пункты ядра пустые, сведения из плана — со статусом inferred."""
    defs = Defs(pk.part("brief"))
    meta = (model or {}).get("meta", {})
    try:
        info = M.load_project(project)
    except FileNotFoundError:
        info = {}
    brief = {
        "schema": SCHEMA,
        "meta": {"version": 1, "status": "draft", "created": now(), "updated": now(),
                 "confirmed_at": None, "confirmed_by": [],
                 "pack": pk.code, "region": pk.region, "lang": meta.get("lang"),
                 "currency": meta.get("currency"),
                 "name": meta.get("name") or info.get("name"),
                 "model": info.get("active_model", "apartment.json"),
                 "session": None},
        "facts": {},
        "household": {"members": [], "pets": []},
        "horizon": {},
        "scenarios": [],
        "slots": {s["id"]: _blank_entry("core") for s in defs.slots},
        "requirements": [],
        "conflicts": [],
        "budget": {},
        "assumptions": [],
        "open_questions": [],
        "deferred": [],
    }
    filled = _apply_facts(brief, defs, model)
    _merge_deferred(brief, defs)
    return brief, filled


def refresh(brief: dict, model: dict | None, pk: P.Pack) -> list[str]:
    """Перечитывает план, не трогая ответы человека."""
    defs = Defs(pk.part("brief"))
    for slot in defs.slots:
        brief["slots"].setdefault(slot["id"], _blank_entry("core"))
    filled = _apply_facts(brief, defs, model)
    _merge_deferred(brief, defs)
    return filled


def _merge_deferred(brief: dict, defs: Defs) -> None:
    known = {d["id"] for d in brief["deferred"]}
    for stage, items in defs.deferred.items():
        for q in items:
            if q["id"] not in known:
                brief["deferred"].append({"id": q["id"], "stage": stage, "asked": False,
                                          "asked_at": None, "answer": None})


# ---------- условия веток ----------

def _walk(value, path: str | None) -> list:
    """Значения по пути вида `members[].age`; `[]` разворачивает список."""
    current = [value]
    for part in (path.split(".") if path else []):
        spread = part.endswith("[]")
        key = part[:-2] if spread else part
        found = []
        for item in current:
            if key:
                if not isinstance(item, dict) or key not in item:
                    continue
                item = item[key]
            if spread:
                if isinstance(item, list):
                    found.extend(item)
            else:
                found.append(item)
        current = found
    return current


def _compare(op: str, left, right) -> bool:
    try:
        if op == "eq":
            return left == right
        if op == "ne":
            return left != right
        if op == "in":
            return left in right
        if op == "nin":
            return left not in right
        if op == "exists":
            return left not in (None, "", [], {})
        if isinstance(left, bool) or left is None:
            return False
        if op == "lt":
            return left < right
        if op == "le":
            return left <= right
        if op == "gt":
            return left > right
        if op == "ge":
            return left >= right
        if op == "in_range":
            return right[0] <= left <= right[1]
    except (TypeError, IndexError, KeyError):
        return False
    raise BriefError(f"неизвестная операция условия: {op}")


def _match(values: list, cond: dict) -> bool:
    where = cond.get("where")
    if where:
        values = [v for v in values
                  if _match(_walk(v, where.get("path")), {k: where[k] for k in where if k != "path"})]
    op = cond.get("op", "exists")
    if cond.get("count"):
        return _compare(op, len(values), cond.get("value"))
    flat = []
    for v in values:
        flat.extend(v) if isinstance(v, list) and op != "exists" else flat.append(v)
    return any(_compare(op, v, cond.get("value")) for v in flat)


def holds(cond, brief: dict) -> bool:
    """Выполняется ли условие из пакета на данных брифа. Пустое условие истинно."""
    if not cond:
        return True
    if "all" in cond:
        return all(holds(c, brief) for c in cond["all"])
    if "any" in cond:
        return any(holds(c, brief) for c in cond["any"])
    if "not" in cond:
        return not holds(cond["not"], brief)
    if "fact" in cond:
        return _match(_walk(fact_value(brief, cond["fact"]), cond.get("path")), cond)
    if "slot" in cond:
        item = entry(brief, cond["slot"])
        if "status" in cond:
            wanted = cond["status"] if isinstance(cond["status"], list) else [cond["status"]]
            return item["status"] in wanted
        if "filled" in cond:
            return (item["status"] != "open") == bool(cond["filled"])
        if item["status"] == "open":
            return False
        answers = [item.get("answer")] + [v.get("answer") for v in (item.get("voices") or {}).values()]
        values = []
        for answer in answers:
            values.extend(_walk(answer, cond.get("path")))
        return _match(values, cond)
    raise BriefError(f"условие не понято: {json.dumps(cond, ensure_ascii=False)}")


def triggered(brief: dict, defs: Defs) -> list[dict]:
    """Ветки, условия которых выполнены."""
    return [b for b in defs.branches if holds(b.get("when"), brief)]


def branch_questions(brief: dict, branch: dict) -> list[dict]:
    """Вопросы ветки, применимые к этой семье."""
    return [q for q in branch.get("questions", []) if holds(q.get("when"), brief)]


# ---------- какой вопрос следующий ----------

def _has_voice(item: dict, by: str) -> bool:
    return item.get("by") == by or by in (item.get("voices") or {})


def _human_answers(brief: dict) -> int:
    return sum(1 for item in brief["slots"].values()
               if item.get("kind") in ("core", "branch") and item["status"] in ("answered", "assumed"))


def _unknown(item: dict) -> bool:
    """На вопрос ответили «не знаю», а умолчания не нашлось."""
    return item["status"] == "assumed" and item.get("answer") is None


def pending(brief: dict, defs: Defs, by: str | None = None, revisit: bool = False) -> list[dict]:
    """Незаданные вопросы по порядку: рассказ, ядро, сработавшие ветки, завершение.

    С параметром by — отдельный проход второго взрослого: только личные пункты,
    на которые этот человек ещё не отвечал. С revisit — вопросы, на которые
    прозвучало «не знаю» без умолчания: с них начинается следующий заход.
    """
    out = []
    if revisit:
        for slot in defs.slots:
            if _unknown(entry(brief, slot["id"])):
                out.append({"kind": "core", "def": slot, "branch": None})
        for branch in triggered(brief, defs):
            for q in branch_questions(brief, branch):
                if _unknown(entry(brief, q["id"])):
                    out.append({"kind": "branch", "def": q, "branch": branch})
        return out
    if by:
        for slot in defs.slots:
            if slot.get("per_person") and not _has_voice(entry(brief, slot["id"]), by):
                out.append({"kind": "core", "def": slot, "branch": None})
        for branch in triggered(brief, defs):
            if not branch.get("per_person"):
                continue
            for q in branch_questions(brief, branch):
                if not _has_voice(entry(brief, q["id"]), by):
                    out.append({"kind": "branch", "def": q, "branch": branch})
        return out
    if defs.intro and entry(brief, defs.intro["id"])["status"] == "open" and _human_answers(brief) == 0:
        out.append({"kind": "intro", "def": defs.intro, "branch": None})
    for slot in defs.slots:
        if entry(brief, slot["id"])["status"] == "open":
            out.append({"kind": "core", "def": slot, "branch": None})
    for branch in triggered(brief, defs):
        for q in branch_questions(brief, branch):
            if entry(brief, q["id"])["status"] == "open":
                out.append({"kind": "branch", "def": q, "branch": branch})
    if defs.closing and entry(brief, defs.closing["id"])["status"] == "open":
        out.append({"kind": "closing", "def": defs.closing, "branch": None})
    return out


def answer_template(answer_def: dict | None) -> str:
    """Подсказка агенту, в каком виде передавать ответ в brief set."""
    spec = answer_def or {"type": "text"}
    kind = spec.get("type", "text")
    if kind in ("record", "people"):
        parts = [f'"{f["id"]}": {answer_template(f)}' for f in spec.get("fields", [])]
        return "{" + ", ".join(parts) + "}"
    if kind == "choice":
        ids = [o["id"] for o in spec.get("options", [])]
        return '"' + "|".join(ids) + '"' if ids else '"…"'
    if kind == "multi":
        return "[" + ", ".join(f'"{o["id"]}"' for o in spec.get("options", [])) + "]"
    if kind == "bool":
        return "true|false"
    if kind == "number":
        return "0"
    if kind == "list":
        item = spec.get("item")
        return "[" + (answer_template({"type": "record", **item}) if item else '"…"') + ", …]"
    return '"…"'


def hints(brief: dict, defs: Defs, defn: dict) -> list[str]:
    """Что уже видно из плана по этому пункту — чтобы не спрашивать."""
    out = []
    for rule in defn.get("from_model", []) or []:
        value = fact_value(brief, rule.get("fact"))
        if value is not None:
            out.append(fmt_fact(defs, rule["fact"], value))
    return out


def describe(brief: dict, defs: Defs, step: dict) -> dict:
    """Полное описание вопроса для агента."""
    defn = step["def"]
    spec = defn.get("answer")
    options = []

    def collect(node, prefix=""):
        for f in (node or {}).get("fields", []):
            collect_one(f, prefix + f["id"])

    def collect_one(node, name):
        if node.get("options"):
            options.append({"field": name, "derive": bool(node.get("derive")),
                            "options": [{"id": o["id"], "label": o.get("label", o["id"])}
                                        for o in node["options"]]})
        collect(node, name + ".")
        if node.get("item"):
            collect(node["item"], name + "[].")

    if spec:
        if spec.get("options"):
            collect_one(spec, "")
        else:
            collect(spec)
            if spec.get("item"):
                collect(spec["item"], "[].")
    derived = [f["id"] for f in (spec or {}).get("fields", []) if f.get("derive")]
    return {
        "id": defn["id"], "kind": step["kind"],
        "branch": step["branch"]["id"] if step["branch"] else None,
        "branch_title": step["branch"].get("title") if step["branch"] else None,
        "n": defn.get("n"), "title": defn.get("title", defn["id"]),
        "intro": defn.get("text"), "ask": defn.get("ask", ""),
        "voice": defn.get("voice", []), "options": options, "derived": derived,
        "default": defn.get("default"), "skippable": bool(defn.get("skippable")),
        "per_person": defs.per_person(defn["id"]),
        "hints": hints(brief, defs, defn),
        "changes": defn.get("changes") or (step["branch"] or {}).get("changes"),
        "answer_template": answer_template(spec) if step["kind"] not in ("intro", "closing") else '"…"',
    }


def progress(brief: dict, defs: Defs) -> dict:
    core_open = [s["id"] for s in defs.slots if entry(brief, s["id"])["status"] == "open"]
    branch_open = []
    for branch in triggered(brief, defs):
        branch_open += [q["id"] for q in branch_questions(brief, branch)
                        if entry(brief, q["id"])["status"] == "open"]
    return {"core_total": len(defs.slots), "core_open": core_open, "branch_open": branch_open}


# ---------- время разговора ----------

def _minutes(start: str, end: str) -> float:
    try:
        a = datetime.datetime.fromisoformat(start)
        b = datetime.datetime.fromisoformat(end)
    except (TypeError, ValueError):
        return 0.0
    return max((b - a).total_seconds() / 60, 0.0)


def _tick(brief: dict, defs: Defs, asked: bool = True) -> None:
    """Отмечает ответ в текущем заходе; после долгого перерыва начинает новый.

    В счёт вопросов идут только заданные вопросы: ответы, разложенные из
    свободного рассказа, человека не утомляют.
    """
    stamp = now()
    session = brief["meta"].get("session")
    gap = defs.limits.get("session_gap_min")
    if not session or (gap is not None and _minutes(session.get("last"), stamp) > gap):
        session = {"started": stamp, "answers": 0}
    session["answers"] = session.get("answers", 0) + (1 if asked else 0)
    session["last"] = stamp
    brief["meta"]["session"] = session


def pause_state(brief: dict, defs: Defs) -> dict:
    """Сколько длится текущий заход и пора ли предложить паузу (пороги — из пакета)."""
    session = brief["meta"].get("session") or {}
    minutes = _minutes(session.get("started"), now()) if session else 0.0
    gap = defs.limits.get("session_gap_min")
    if session and gap is not None and _minutes(session.get("last"), now()) > gap:
        minutes, session = 0.0, {}
    answers = session.get("answers", 0)
    max_min, max_answers = defs.limits.get("pause_after_min"), defs.limits.get("pause_after_answers")
    due = bool((max_min is not None and minutes >= max_min) or
               (max_answers is not None and answers >= max_answers))
    return {"minutes": round(minutes, 1), "answers": answers, "due": due}


# ---------- запись ответа ----------

def parse_answer(raw: str | None):
    """Ответ из командной строки: JSON, а если не разбирается — текст как есть."""
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw


def _custom_choice(value):
    return isinstance(value, str) and value.startswith("custom:") and bool(value[7:].strip())


def _coerce(spec: dict | None, value, where: str, errors: list[str]):
    """Приводит ответ к типу из пакета и собирает ошибки с перечнем допустимого."""
    if value is None or not spec:
        return value
    kind = spec.get("type", "text")
    ids = [o["id"] for o in spec.get("options", [])]
    if kind == "choice":
        if ids and value not in ids and not _custom_choice(value):
            errors.append(f"{where}: «{value}» нет среди вариантов ({', '.join(ids)})")
        return value
    if kind == "multi":
        value = value if isinstance(value, list) else [value]
        bad = [v for v in value if ids and v not in ids and not _custom_choice(v)]
        if bad:
            errors.append(f"{where}: нет среди вариантов: {', '.join(map(str, bad))} ({', '.join(ids)})")
        return value
    if kind == "bool":
        if _custom_choice(value):
            return value
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return value.lower() == "true"
        if not isinstance(value, bool):
            errors.append(f"{where}: нужно true или false")
        return value
    if kind == "number":
        if isinstance(value, str):
            try:
                return float(value) if "." in value else int(value)
            except ValueError:
                errors.append(f"{where}: нужно число")
        elif isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"{where}: нужно число")
        return value
    if kind == "list":
        value = value if isinstance(value, list) else [value]
        item = spec.get("item")
        if item:
            return [_coerce({"type": "record", **item}, v, f"{where}[{i}]", errors) if isinstance(v, dict) else v
                    for i, v in enumerate(value)]
        return value
    if kind in ("record", "people"):
        if not isinstance(value, dict):
            fields = ", ".join(f["id"] for f in spec.get("fields", []))
            errors.append(f"{where}: нужен объект с полями {fields}")
            return value
        out = dict(value)
        for f in spec.get("fields", []):
            if f["id"] in out:
                out[f["id"]] = _coerce(f, out[f["id"]], f"{where}.{f['id']}" if where else f["id"], errors)
        return out
    return value


def _number_people(answer: dict) -> None:
    for key, prefix in (("members", "M"), ("pets", "P")):
        people = [p for p in answer.get(key, []) if isinstance(p, dict)]
        used = {p["id"] for p in people if p.get("id")}
        n = 1
        for person in people:
            if person.get("id"):
                continue
            while f"{prefix}{n}" in used:
                n += 1
            person["id"] = f"{prefix}{n}"
            used.add(person["id"])


def _next_id(items: list[dict], prefix: str, width: int = 2) -> str:
    numbers = [int(m.group(1)) for m in
               (re.fullmatch(re.escape(prefix) + r"(\d+)", str(i.get("id", ""))) for i in items) if m]
    n = max(numbers, default=0) + 1
    return f"{prefix}{n:0{width}d}" if prefix.endswith("-") else f"{prefix}{n}"


def _mirror(brief: dict, defn: dict, item: dict, by: str | None) -> None:
    """Раскладывает ответ пункта с ролью по разделам брифа, которые читают другие этапы."""
    role, answer = defn.get("role"), item.get("answer")
    if role == "household" and isinstance(answer, dict):
        brief["household"]["members"] = answer.get("members", [])
        brief["household"]["pets"] = answer.get("pets", [])
    elif role == "horizon" and isinstance(answer, dict):
        brief["horizon"] = dict(answer)
    elif role == "budget":
        data = dict(answer) if isinstance(answer, dict) else {}
        data.setdefault("currency", brief["meta"].get("currency"))
        data["status"] = item["status"]
        brief["budget"] = data
    elif role == "scenario" and answer is not None:
        data = answer if isinstance(answer, dict) else {"story": answer}
        found = next((s for s in brief["scenarios"]
                      if s.get("slot") == defn["id"] and s.get("by") == by), None)
        if found is None:
            found = {"id": _next_id(brief["scenarios"], "S"), "slot": defn["id"], "by": by}
            brief["scenarios"].append(found)
        found.update({"name": defn.get("title", defn["id"]), "steps": data.get("story", ""),
                      "pain": data.get("pain", ""), "quote": item.get("quote", "")})


def _track_assumption(brief: dict, defs: Defs, defn: dict, item: dict, by: str | None) -> None:
    """Допущение вместо «не знаю» видно человеку; ответ по существу его снимает."""
    if by:
        return
    qid = defn["id"]
    assumption = next((a for a in brief["assumptions"] if a.get("slot") == qid), None)
    question = next((q for q in brief["open_questions"] if q.get("slot") == qid), None)
    if item["status"] != "assumed":
        if assumption:
            assumption["status"] = "replaced"
        if question and question.get("status") == "open":
            question["status"] = "closed"
        return
    default = defn.get("default") or {}
    if item["answer"] is not None:
        text = default.get("say") or f"{defn.get('title', qid)}: {fmt_answer(defs, defn.get('answer'), item['answer'])}"
        if assumption is None:
            assumption = {"id": _next_id(brief["assumptions"], "A-"), "slot": qid}
            brief["assumptions"].append(assumption)
        assumption.update({"text": text, "reason": item.get("quote") or "", "status": "active"})
        if question and question.get("status") == "open":
            question["status"] = "closed"
    else:
        if assumption:
            assumption["status"] = "replaced"
        if question is None:
            question = {"id": _next_id(brief["open_questions"], "Q-"), "slot": qid,
                        "text": defn.get("ask") or defn.get("title", qid),
                        "owner": None, "blocks": "layout"}
            brief["open_questions"].append(question)
        question["status"] = "open"


def _reopen_version(brief: dict) -> str | None:
    """Правка подтверждённого брифа открывает новую версию, а не затирает старую молча."""
    if brief["meta"].get("status") == "confirmed":
        brief["meta"]["status"] = "draft"
        brief["meta"]["version"] = int(brief["meta"].get("version", 1)) + 1
        return (f"Бриф был подтверждён: открыта версия {brief['meta']['version']}. "
                "После правок покажите её человеку и подтвердите заново.")
    return None


def set_answer(brief: dict, defs: Defs, qid: str, answer=None, quote: str | None = None,
               status: str | None = None, source: str | None = None, by: str | None = None) -> list[str]:
    """Записывает ответ на пункт ядра, вопрос ветки, заметку или отложенный вопрос."""
    status = status or "answered"
    if status not in STATUSES:
        raise BriefError(f"статус должен быть одним из: {', '.join(STATUSES)}")
    if source and source not in SOURCES:
        raise BriefError(f"происхождение должно быть одним из: {', '.join(SOURCES)}")
    branch = defs.branch(qid)
    if branch is not None:  # вся ветка сразу: только «не знаю» или сброс
        if status not in ("assumed", "open") or answer is not None:
            raise BriefError("по идентификатору ветки можно только отметить все её вопросы "
                             "допущением (--status assumed) или сбросить (--status open)")
        messages = []
        for q in branch_questions(brief, branch):
            if status == "open" or entry(brief, q["id"])["status"] == "open":
                messages += set_answer(brief, defs, q["id"], None, quote, status, source, by)
        return messages or [f"В ветке «{branch.get('title', qid)}» нет незаданных вопросов."]
    hit = defs.find(qid)
    if hit is None:
        known = [s["id"] for s in defs.slots] + [n["id"] for n in defs.notes]
        raise BriefError(f"пункта {qid} нет в пакете. Пункты ядра и заметки: {', '.join(known)}; "
                         "вопросы веток показывает brief next и brief check")
    kind, defn, parent = hit
    messages = []
    before = {b["id"] for b in triggered(brief, defs)}
    default = defn.get("default") or {}
    if status == "assumed" and answer is None and "value" in default:
        answer = copy.deepcopy(default["value"])
        source = source or "default"
    errors = []
    answer = _coerce(defn.get("answer"), answer, "", errors)
    if errors:
        raise BriefError("ответ не подходит к пункту — " + "; ".join(e.lstrip(": ") for e in errors)
                         + f". Ожидается: {answer_template(defn.get('answer'))}")
    if status == "answered" and answer in (None, "", [], {}):
        raise BriefError("пустой ответ: передайте --answer или отметьте допущение (--status assumed)")
    if status == "open":
        answer = None
    if defn.get("answer", {}).get("type") == "people" and isinstance(answer, dict):
        _number_people(answer)
    if kind == "deferred":
        row = next((d for d in brief["deferred"] if d["id"] == qid), None)
        if row is None:
            row = {"id": qid, "stage": parent["id"]}
            brief["deferred"].append(row)
        row.update({"asked": status != "open", "asked_at": now() if status != "open" else None,
                    "answer": answer, "quote": quote or "", "status": status, "by": by})
        return [f"Отложенный вопрос {qid}: записано."]
    item = brief["slots"].setdefault(qid, _blank_entry(kind))
    item["kind"] = kind
    if kind == "branch":
        item["branch"] = parent["id"]
    record = {"status": status, "answer": answer, "quote": quote or "",
              "source": None if status == "open" else (source or "question"), "by": by,
              "at": None if status == "open" else now()}
    # Личный пункт, на который уже ответил другой человек: ответ ложится рядом, а не поверх.
    as_voice = bool(by and defs.per_person(qid) and item["status"] != "open"
                    and (by in (item.get("voices") or {}) or item.get("by") != by))
    if as_voice:
        item.setdefault("voices", {})[by] = record
        messages.append(f"{qid}: записан отдельный ответ {by}.")
        if defn.get("role") == "scenario":
            _mirror(brief, defn, record, by)
    else:
        item.update(record)
        messages.append(f"{qid}: {status}.")
        _mirror(brief, defn, item, by)
        _track_assumption(brief, defs, defn, item, None)
    if status == "assumed":
        if answer is None:
            messages.append("Умолчания для этого пункта нет: значение не выдумано, вопрос добавлен в открытые.")
        elif default.get("say"):
            messages.append(f"Скажите человеку о допущении: {default['say']}")
    if status != "open":
        _tick(brief, defs, asked=record["source"] in ("question", "default"))
    for b in triggered(brief, defs):
        if b["id"] not in before:
            questions = branch_questions(brief, b)
            messages.append(f"Сработала ветка «{b.get('title', b['id'])}» [{b['id']}]: вопросов {len(questions)}.")
    note = _reopen_version(brief)
    if note:
        messages.append(note)
    return messages


# ---------- требования и списки ----------

def req_text(req: dict, defs: Defs | None = None) -> str:
    """Формулировка требования для модели: потребность, а названное решение — как пояснение."""
    if req.get("text"):
        return req["text"]
    need, said = (req.get("need") or "").strip(), (req.get("said") or "").strip()
    if need and said:
        label = defs.texts.get("named_solution") if defs else None
        return f"{need.rstrip('.')}. {label}: {said}" if label else f"{need} ({said})"
    return need or said


def _check_req(data: dict) -> list[str]:
    notes = []
    if data.get("priority") and data["priority"] not in PRIORITIES:
        raise BriefError(f"приоритет должен быть одним из: {', '.join(PRIORITIES)}")
    check = data.get("check")
    if isinstance(check, str):
        data["check"] = check = {"type": "manual", "hint": check}
    if check and check.get("type") not in CHECK_TYPES:
        raise BriefError(f"способ проверки (check.type) должен быть одним из: {', '.join(CHECK_TYPES)}")
    if not data.get("priority"):
        notes.append("нет приоритета (must, want или never)")
    if not data.get("quote") and data.get("state") != "assumed":
        notes.append("нет цитаты — слов человека")
    if data.get("said") and not data.get("need"):
        notes.append("записано пожелание, но не выяснена потребность за ним (need)")
    return notes


def add_requirement(brief: dict, data: dict, model: dict | None = None) -> tuple[dict, list[str]]:
    data = dict(data)
    if not (data.get("need") or data.get("said") or data.get("text")):
        raise BriefError("у требования нет содержания: задайте need (потребность), said (что сказали) или text")
    pool = brief["requirements"] + list((model or {}).get("requirements", []))
    if data.get("id"):
        if any(r.get("id") == data["id"] for r in brief["requirements"]):
            raise BriefError(f"требование {data['id']} уже есть: используйте --update")
    else:
        data["id"] = _next_id(pool, "REQ-")
    notes = _check_req(data)
    data.setdefault("priority", None)
    data.setdefault("quote", "")
    data.setdefault("said", "")
    data.setdefault("need", "")
    data.setdefault("check", {"type": "manual"})
    data.setdefault("state", "answered")
    data.setdefault("status", "open")
    data["added"] = now()
    brief["requirements"].append(data)
    _reopen_version(brief)
    return data, notes


def update_requirement(brief: dict, data: dict) -> tuple[dict, list[str]]:
    req = next((r for r in brief["requirements"] if r.get("id") == data.get("id")), None)
    if req is None:
        raise BriefError(f"требования {data.get('id')} нет в брифе")
    merged = {**req, **data}
    notes = _check_req(merged)
    req.clear()
    req.update(merged)
    req["changed"] = now()
    _reopen_version(brief)
    return req, notes


def add_item(brief: dict, kind: str, data: dict) -> tuple[dict, bool]:
    """Добавляет или обновляет запись в списке: conflict, question, assumption, scenario."""
    if kind not in LISTS:
        raise BriefError(f"вид записи должен быть одним из: {', '.join(LISTS)}")
    key, prefix = LISTS[kind]
    data = dict(data)
    rows = brief[key]
    found = next((r for r in rows if data.get("id") and r.get("id") == data["id"]), None)
    if found is not None:
        found.update(data)
        _reopen_version(brief)
        return found, False
    data.setdefault("id", _next_id(rows, prefix))
    data.setdefault("status", "active" if kind == "assumption" else "open")
    if kind == "scenario":
        data.pop("status", None)
    rows.append(data)
    _reopen_version(brief)
    return data, True


# ---------- отложенные вопросы ----------

def deferred_for(brief: dict, defs: Defs, stage: str, include_asked: bool = False) -> list[dict]:
    """Отложенные вопросы этапа, применимые к семье и ещё не заданные."""
    _merge_deferred(brief, defs)
    state = {d["id"]: d for d in brief["deferred"]}
    out = []
    for q in defs.deferred.get(stage, []):
        row = state.get(q["id"], {})
        if row.get("asked") and not include_asked:
            continue
        if not holds(q.get("when"), brief):
            continue
        item = {"id": q["id"], "stage": stage, "topic": q.get("topic", ""), "ask": q.get("ask", ""),
                "asked": bool(row.get("asked"))}
        if q.get("list"):
            item["list"] = defs.part.get(q["list"], [])
        out.append(item)
    return out


def mark_deferred(brief: dict, defs: Defs, stage: str, ids: list[str]) -> list[str]:
    _merge_deferred(brief, defs)
    wanted = None if ids == ["all"] else set(ids)
    done = []
    for row in brief["deferred"]:
        if row.get("stage") != stage or row.get("asked"):
            continue
        if wanted is None or row["id"] in wanted:
            row["asked"], row["asked_at"] = True, now()
            done.append(row["id"])
    unknown = sorted((wanted or set()) - {r["id"] for r in brief["deferred"] if r.get("stage") == stage})
    if unknown:
        raise BriefError(f"на этапе {stage} нет отложенных вопросов: {', '.join(unknown)}")
    return done


# ---------- полнота ----------

def _choice_view(spec: dict | None, answer):
    """Часть ответа из закрытых вариантов — её можно сравнивать у разных людей."""
    spec = spec or {}
    if spec.get("type") in ("choice", "bool", "multi"):
        return answer
    if spec.get("type") == "record" and isinstance(answer, dict):
        return {f["id"]: answer.get(f["id"]) for f in spec.get("fields", [])
                if f.get("type") in ("choice", "bool") and f["id"] in answer}
    return None


def check(brief: dict, defs: Defs) -> dict:
    """Готов ли бриф к планировке. problems блокируют, warnings — нет."""
    problems, warnings = [], []
    if not defs.slots:
        return {"ran": False, "ready": False, "problems": ["в пакете нет вопросов брифа (часть brief)"],
                "warnings": [], "core_open": [], "branches": [], "requirements": {}}
    core_open = [s["id"] for s in defs.slots if entry(brief, s["id"])["status"] == "open"]
    if core_open:
        problems.append(f"пункты ядра без ответа ({len(core_open)}): {', '.join(core_open)}")
    branches = []
    for branch in triggered(brief, defs):
        questions = branch_questions(brief, branch)
        left = [q["id"] for q in questions if entry(brief, q["id"])["status"] == "open"]
        branches.append({"id": branch["id"], "title": branch.get("title", branch["id"]),
                         "questions": len(questions), "open": left})
        if left:
            problems.append(f"ветка «{branch.get('title', branch['id'])}» сработала и не пройдена: {', '.join(left)}")
    reqs = [r for r in brief["requirements"] if r.get("status") != "dropped"]
    no_priority = [r["id"] for r in reqs if r.get("priority") not in PRIORITIES]
    no_quote = [r["id"] for r in reqs if not r.get("quote") and r.get("state") != "assumed"]
    no_need = [r["id"] for r in reqs if r.get("said") and not r.get("need")]
    if not reqs:
        problems.append("в брифе нет ни одного требования: разложите ответы на требования (brief req --add)")
    if no_priority:
        problems.append(f"требования без приоритета: {', '.join(no_priority)}")
    if no_quote:
        problems.append(f"требования без цитаты: {', '.join(no_quote)}")
    if no_need:
        warnings.append(f"потребность за пожеланием не выяснена: {', '.join(no_need)}")
    assumed = [qid for qid, item in brief["slots"].items() if item["status"] == "assumed"]
    inferred = [qid for qid, item in brief["slots"].items() if item["status"] == "inferred"]
    if assumed:
        warnings.append(f"допущения вместо ответа ({len(assumed)}): {', '.join(assumed)} — назовите их в пересказе")
    if inferred:
        warnings.append(f"заполнено из плана, человек не подтверждал: {', '.join(inferred)}")
    open_questions = [q for q in brief["open_questions"] if q.get("status", "open") == "open"]
    if open_questions:
        warnings.append(f"открытых вопросов: {len(open_questions)} ({', '.join(q['id'] for q in open_questions)}) "
                        "— следующий заход начинается с них")
    open_conflicts = [c for c in brief["conflicts"] if c.get("status", "open") == "open"]
    if open_conflicts:
        warnings.append(f"разногласий записано: {len(open_conflicts)} — они уходят в варианты планировки, "
                        "в брифе их решать не нужно")
    covered = {s for c in brief["conflicts"] for s in c.get("slots", [])}
    differ = []
    for qid, item in brief["slots"].items():
        hit = defs.find(qid)
        if not hit or not item.get("voices") or qid in covered:
            continue
        mine = _choice_view(hit[1].get("answer"), item.get("answer"))
        for who, voice in item["voices"].items():
            theirs = _choice_view(hit[1].get("answer"), voice.get("answer"))
            if isinstance(mine, dict) and isinstance(theirs, dict):
                same = all(mine[k] == theirs[k] for k in mine if k in theirs)
            else:
                same = mine is None or theirs is None or mine == theirs
            if not same:
                differ.append(f"{qid} ({item.get('by') or 'первый'} и {who})")
    if differ:
        warnings.append("ответы разных людей расходятся, а разногласие не записано: " + ", ".join(differ)
                        + " — добавьте brief add --kind conflict или убедитесь, что это не конфликт")
    if defs.closing and entry(brief, defs.closing["id"])["status"] == "open":
        warnings.append("завершающий вопрос не задан")
    if brief["meta"].get("status") != "confirmed":
        warnings.append("бриф не подтверждён человеком (brief confirm после пересказа)")
    return {"ran": True, "ready": not problems, "problems": problems, "warnings": warnings,
            "core_total": len(defs.slots), "core_open": core_open, "branches": branches,
            "requirements": {"count": len(reqs), "no_priority": no_priority,
                             "no_quote": no_quote, "no_need": no_need},
            "assumed": assumed, "inferred": inferred,
            "open_questions": [q["id"] for q in open_questions],
            "conflicts": [c.get("id") for c in open_conflicts],
            "status": brief["meta"].get("status"), "version": brief["meta"].get("version")}


def confirm(brief: dict, by: list[str] | None = None) -> None:
    brief["meta"].update({"status": "confirmed", "confirmed_at": now(), "confirmed_by": by or []})


# ---------- документ для человека ----------

def fmt_answer(defs: Defs, spec: dict | None, value) -> str:
    """Ответ словами: идентификаторы вариантов заменяются подписями из пакета."""
    spec = spec or {}
    if value in (None, "", [], {}):
        return defs.t("empty", "—")
    if isinstance(value, bool):
        return defs.t("yes") if value else defs.t("no")
    labels = {o["id"]: o.get("label", o["id"]) for o in spec.get("options", [])}
    if isinstance(value, list):
        item = spec.get("item") or {}
        return ", ".join(fmt_answer(defs, {"type": "record", **item} if isinstance(v, dict) else {"options": spec.get("options", [])}, v)
                         for v in value)
    if isinstance(value, dict):
        fields = {f["id"]: f for f in spec.get("fields", [])}
        if set(value) <= _COMPACT and (value.get("kind") or value.get("name")):
            # человек, животное или вещь одной строкой: «Марина (35)», «кошка», «велосипед × 2»
            kind = fmt_answer(defs, fields.get("kind"), value["kind"]) if value.get("kind") else ""
            name = str(value.get("name") or "")
            head = name if (name and value.get("kind") == "other") else " ".join(x for x in (kind, name) if x)
            if value.get("qty") not in (None, 1):
                head = f"{head} × {value['qty']}"
            if value.get("age") is not None:
                head = f"{head} ({value['age']})"
            tail = [fmt_answer(defs, fields.get(k), value[k]) for k in ("relation", "size") if value.get(k)]
            return head + (f" — {', '.join(tail)}" if tail else "")
        parts = []
        for key, val in value.items():
            if key == "id" or val in (None, "", [], {}):
                continue
            f = fields.get(key, {})
            parts.append(f"{f.get('label', key)}: {fmt_answer(defs, f, val)}")
        return "; ".join(parts) or defs.t("empty", "—")
    return value[7:] if _custom_choice(value) else str(labels.get(value, value))


def _who(brief: dict, member_id) -> str:
    for m in brief.get("household", {}).get("members", []):
        if m.get("id") == member_id:
            return m.get("name") or member_id
    return member_id or ""


def _cell(text) -> str:
    return str(text or "").replace("|", "/").replace("\n", " ").strip()


def render(brief: dict, defs: Defs) -> str:
    """Текст brief.md: одна-две страницы, которые человек читает и правит."""
    t = defs.t
    meta = brief["meta"]
    members = brief["household"].get("members", [])
    pets = brief["household"].get("pets", [])
    household_def = next((s for s in defs.slots if s.get("role") == "household"), {})
    hfields = {f["id"]: f for f in household_def.get("answer", {}).get("fields", [])}
    status = t("status_confirmed", "confirmed") if meta.get("status") == "confirmed" else t("status_draft", "draft")
    out = [f"# {t('title', 'Brief')}: {meta.get('name') or ''} ({t('version', 'v')} {meta.get('version', 1)}, {status})", ""]

    # коротко
    out += [f"## {t('h_short')}"]
    people = fmt_answer(defs, hfields.get("members"), members) if members else t("empty", "—")
    animals = fmt_answer(defs, hfields.get("pets"), pets) if pets else ""
    out.append(people + (f"; {animals}" if animals else "") + ".")
    flat = [fmt_fact(defs, name, fact_value(brief, name)) for name in ("living_rooms", "area_m2")
            if fact_value(brief, name) is not None]
    if flat:
        out.append("; ".join(flat) + ".")
    quotes, seen = [], set()
    for r in brief["requirements"]:
        if r.get("quote") and r["quote"] not in seen and r.get("status") != "dropped":
            seen.add(r["quote"])
            quotes.append(f"«{r['quote']}»" + (f" — {_who(brief, r.get('by'))}" if r.get("by") else ""))
    out += quotes[:3] + [""]

    # кто живёт и что изменится
    horizon_def = next((s for s in defs.slots if s.get("role") == "horizon"), None)
    if horizon_def and entry(brief, horizon_def["id"])["status"] != "open":
        out += [f"## {t('h_people')}"]
        changes = brief.get("horizon", {}).get("changes") or []
        cfields = {f["id"]: f for f in horizon_def.get("answer", {}).get("fields", [])}
        if changes:
            item_def = (cfields.get("changes") or {}).get("item") or {}
            for change in changes:
                out.append("- " + fmt_answer(defs, {"type": "record", **item_def}, change))
        else:
            out.append(t("no_changes"))
        if entry(brief, horizon_def["id"])["status"] == "assumed":
            out.append(f"({t('assumed_mark')})")
        out.append("")

    # день
    if brief["scenarios"]:
        out += [f"## {t('h_day')}"]
        for s in brief["scenarios"]:
            who = f" ({_who(brief, s['by'])})" if s.get("by") else ""
            out.append(f"**{s.get('name', s.get('id'))}{who}.** {s.get('steps', '')}".rstrip())
            if s.get("pain"):
                out.append(f"{t('pain')}: {s['pain']}")
            if s.get("quote"):
                out.append(f"«{s['quote']}»")
        out.append("")

    # требования
    reqs = [r for r in brief["requirements"] if r.get("status") != "dropped"]
    out += [f"## {t('h_requirements')}"]
    positive = [r for r in reqs if r.get("priority") != "never"]
    if positive:
        out.append(f"| {t('col_no')} | {t('col_req')} | {t('col_said')} | {t('col_priority')} | {t('col_from')} | {t('col_check')} |")
        out.append("|---|---|---|---|---|---|")
        for r in positive:
            need = r.get("need") or r.get("text") or t("need_unknown")
            origin = ", ".join(x for x in (defs.title(r["slot"]) if r.get("slot") else "", _who(brief, r.get("by"))) if x)
            how = (r.get("check") or {}).get("hint") or ""
            if not how:
                kind = (r.get("check") or {}).get("type") or "manual"
                how = t(f"check_{kind}", kind)
            priority = t(f"priority_{r['priority']}", r["priority"]) if r.get("priority") else t("priority_none")
            out.append(f"| {r['id']} | {_cell(need)} | {_cell(r.get('said'))} | {priority} | {_cell(origin)} | {_cell(how)} |")
    else:
        out.append(t("no_requirements"))
    out.append("")
    never = [r for r in reqs if r.get("priority") == "never"]
    if never:
        out += [f"## {t('h_never')}"]
        out += [f"- {r['id']}. {req_text(r, defs)}" + (f" — «{r['quote']}»" if r.get("quote") else "") for r in never]
        out.append("")

    # вещи и рамки
    for role, heading in (("things", "h_things"), ("frame", "h_frame")):
        lines = []
        for slot in defs.slots:
            item = entry(brief, slot["id"])
            if slot.get("role") == role and item["status"] != "open":
                mark = f" ({t('assumed_mark')})" if item["status"] == "assumed" else ""
                lines.append(f"- {slot.get('title', slot['id'])}: {fmt_answer(defs, slot.get('answer'), item['answer'])}{mark}")
        if role == "frame":
            budget = brief.get("budget") or {}
            if budget.get("min") is not None and budget.get("max") is not None:
                lines.append("- " + t("budget_line", "{min}–{max} {currency}").format(
                    min=f"{budget['min']:,}".replace(",", " "), max=f"{budget['max']:,}".replace(",", " "),
                    currency=budget.get("currency") or ""))
                budget_def = next((s for s in defs.slots if s.get("role") == "budget"), {})
                inc = next((f for f in budget_def.get("answer", {}).get("fields", []) if f["id"] == "includes"), None)
                if budget.get("includes") and inc:
                    lines.append(f"  {t('budget_includes')}: {fmt_answer(defs, inc, budget['includes'])}")
            elif any(s.get("role") == "budget" for s in defs.slots):
                lines.append("- " + t("budget_open"))
        if lines:
            out += [f"## {t(heading)}"] + lines + [""]

    # разногласия
    conflicts = [c for c in brief["conflicts"] if c.get("status", "open") != "dropped"]
    if conflicts:
        out += [f"## {t('h_conflicts')}"]
        for c in conflicts:
            out.append(f"**{c.get('id')}. {c.get('topic', '')}**")
            for side in ("a", "b"):
                part = c.get(side) or {}
                need = part.get("need")
                if not need and part.get("requirement"):
                    ref = next((r for r in brief["requirements"] if r.get("id") == part["requirement"]), {})
                    need = f"{ref.get('need') or req_text(ref, defs)} ({part['requirement']})"
                if need:
                    quote = f" «{part['quote']}»" if part.get("quote") else ""
                    out.append("- " + t("conflict_side", "{who}: {need}").format(
                        who=_who(brief, part.get("who")), need=need) + quote)
            for key, label in (("agree_on", "conflict_agree"), ("differ", "conflict_differ"),
                               ("question_for_layout", "conflict_question")):
                if c.get(key):
                    out.append(f"- {t(label)}: {c[key]}")
        out += [t("conflict_note"), ""]

    # допущения и план
    active = [a for a in brief["assumptions"] if a.get("status", "active") == "active"]
    if active:
        out += [f"## {t('h_assumptions')}"] + [f"- {a['id']}. {a.get('text', '')}" for a in active] + [""]
    plan = [fmt_fact(defs, name, fact["value"]) for name, fact in brief["facts"].items()
            if name in defs.fact_defs and name != "room_list"]
    if plan:
        out += [f"## {t('h_from_plan')}", "; ".join(plan) + ".", ""]

    # открытые вопросы
    questions = [q for q in brief["open_questions"] if q.get("status", "open") == "open"]
    if questions:
        out += [f"## {t('h_open')}"]
        grouped = {}
        for q in questions:
            hit = defs.find(q["slot"]) if q.get("slot") else None
            if hit and hit[0] == "branch":
                grouped.setdefault(hit[2]["id"], []).append(q)
        for q in questions:
            hit = defs.find(q["slot"]) if q.get("slot") else None
            tail = []
            if q.get("owner"):
                tail.append(f"{t('owner')}: {_who(brief, q['owner'])}")
            if q.get("blocks"):
                tail.append(f"{t('blocks')}: {t('stage_' + q['blocks'], q['blocks'])}")
            tail = f" ({'; '.join(tail)})" if tail else ""
            if hit and hit[0] == "branch":
                group = grouped.pop(hit[2]["id"], None)
                if group:  # первая запись ветки выводит всю ветку
                    ids = ", ".join(g["id"] for g in group)
                    titles = "; ".join(defs.title(g["slot"]) for g in group)
                    out.append(f"- {ids}. {hit[2].get('title', hit[2]['id'])}: {titles}{tail}")
                continue
            text = defs.title(q["slot"]) if hit else q.get("text", "")
            out.append(f"- {q['id']}. {text}{tail}")
        out.append("")

    # ответы по пунктам
    rows = []
    shown_roles = ("household", "horizon", "scenario", "things", "frame", "budget")
    ordered = [s["id"] for s in defs.slots if s.get("role") not in shown_roles]
    ordered += [q["id"] for b in defs.branches for q in b.get("questions", [])]
    for qid in ordered:
        item = entry(brief, qid)
        if item["status"] == "open" or (item["status"] == "assumed" and item.get("answer") is None):
            continue
        defn = defs.find(qid)[1]
        mark = {"assumed": t("assumed_mark"), "inferred": t("inferred_mark")}.get(item["status"], "")
        if item.get("source") == "reported":
            mark = t("reported_mark")
        line = f"- {defn.get('title', qid)}: {fmt_answer(defs, defn.get('answer'), item['answer'])}"
        line += f" ({mark})" if mark else ""
        rows.append(line)
        for who, voice in (item.get("voices") or {}).items():
            rows.append(f"  - {_who(brief, who)}: {fmt_answer(defs, defn.get('answer'), voice.get('answer'))}")
    if rows:
        out += [f"## {t('h_answers')}"] + rows + [""]

    # стиль — только сказанное самим человеком
    notes = [(n, entry(brief, n["id"])) for n in defs.notes]
    said = [f"- {n.get('title', n['id'])}: {fmt_answer(defs, None, item['answer'])}"
            for n, item in notes if item["status"] != "open" and item.get("answer")]
    if said:
        out += [f"## {t('h_style')}"] + said + [""]
    if defs.closing and entry(brief, defs.closing["id"]).get("answer"):
        out += [f"**{defs.closing.get('title', '')}.** {fmt_answer(defs, None, entry(brief, defs.closing['id'])['answer'])}", ""]

    # позже
    later = []
    for stage in defs.deferred:
        items = deferred_for(brief, defs, stage)
        if items:
            topics = []
            for q in items:
                if q["topic"] and q["topic"] not in topics:
                    topics.append(q["topic"])
            later.append("- " + t("later_line", "{stage}: {n} — {topics}").format(
                stage=t("stage_" + stage, stage), n=len(items), topics=", ".join(topics)))
    if later:
        out += [f"## {t('h_later')}"] + later + [""]
    if "footer" in defs.texts:
        out += [t("footer"), ""]
    return "\n".join(out).rstrip() + "\n"


# ---------- перенос требований в модель ----------

def sync_ops(brief: dict, model: dict, defs: Defs) -> list[dict]:
    """Операции `requirement` для требований, которых в модели нет или которые изменились."""
    have = {r.get("id"): r for r in model.get("requirements", [])}
    ops = []
    for r in brief["requirements"]:
        if r.get("priority") not in PRIORITIES:
            continue  # модель принимает только требования с приоритетом; о пропуске скажет команда
        want = {"id": r["id"], "text": req_text(r, defs), "priority": r.get("priority"),
                "quote": r.get("quote", ""), "source": "brief"}
        old = have.get(r["id"])
        if r.get("status") == "dropped":
            if old is None or old.get("status") == "dropped":
                continue
            want["status"] = "dropped"
        if old is not None and all(old.get(k) == v for k, v in want.items()):
            continue
        ops.append({"op": "requirement", "req": want})
    return ops


def sync(project: Path, brief: dict, defs: Defs, every: bool = False) -> list[dict]:
    """Переносит требования в активную модель (или во все модели проекта) через edit.apply."""
    project = Path(project)
    paths = [M.active_model_path(project)]
    if every:
        paths = [project / "apartment.json"] + sorted((project / "variants").glob("*.json")) + paths
    report, seen = [], set()
    for path in paths:
        if path in seen or not path.exists():
            continue
        seen.add(path)
        model = M.load(path)
        ops = sync_ops(brief, model, defs)
        row = {"model": str(path.relative_to(project)), "ops": len(ops), "revision": model["meta"].get("revision"),
               "total": len(model.get("requirements", []))}
        if ops:
            base_name = model["meta"].get("base")
            base = M.load(project / base_name) if base_name and (project / base_name).exists() else None
            new, messages, _ = E.apply(model, ops, base)
            M.save(new, path)
            E.journal(project / "journal.jsonl", new, ops, messages, "brief sync")
            row.update({"revision": new["meta"]["revision"], "total": len(new["requirements"]),
                        "messages": messages})
        report.append(row)
    return report
