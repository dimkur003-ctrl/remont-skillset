"""Команды брифа: brief init, next, set, req, add, deferred, check, render, sync, confirm."""
from __future__ import annotations

import json

from . import brief as B
from . import edit as E


def _open(args):
    """Папка проекта, бриф, определения из пакета и активная модель."""
    project = B.project_dir(args.target)
    model = B.load_model(project)
    pk = B.pack_for(project, model)
    return project, B.load(project), B.Defs(pk.part("brief")), model


def _json_arg(raw: str, what: str) -> dict:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise B.BriefError(f"{what} должно быть корректным JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise B.BriefError(f"{what} должно быть объектом JSON")
    return data


def _guard(fn):
    """Ошибки брифа и правки модели — код 2 с понятным текстом."""
    def run(args) -> int:
        try:
            return fn(args)
        except (B.BriefError, E.EditError) as exc:
            print(f"Не выполнено: {exc}")
            return 2
    return run


def _dump(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=1))


# ---------- init ----------

@_guard
def cmd_init(args) -> int:
    project = B.project_dir(args.target)
    if not project.is_dir():
        print(f"Не выполнено: папки проекта {project} нет.")
        return 2
    model = B.load_model(project)
    pk = B.pack_for(project, model)
    defs = B.Defs(pk.part("brief"))
    path = project / B.FILE
    if path.exists() and not args.refresh:
        print(f"В {project} уже есть {B.FILE}. Продолжить бриф: brief next. "
              "Перечитать план, не трогая ответы: brief init --refresh.")
        return 2
    if path.exists():
        brief = B.load(project)
        filled = B.refresh(brief, model, pk)
        verb = "Сведения из плана перечитаны"
    else:
        brief, filled = B.create(project, model, pk)
        verb = "Бриф создан"
    B.save(project, brief)
    if args.json:
        _dump({"file": str(path), "facts": brief["facts"], "inferred_slots": filled,
               "core": len(defs.slots)})
        return 0
    print(f"{verb}: {path.name}. Пакет вопросов: {pk.code}, пунктов ядра {len(defs.slots)}.")
    if not defs.slots:
        print("В пакете нет части brief: спрашивать нечего, бриф останется пустым.")
    if brief["facts"]:
        print("Из плана известно (не спрашивать):")
        for name, fact in brief["facts"].items():
            if name != "room_list":
                print(f"  {B.fmt_fact(defs, name, fact['value'])}")
    else:
        print("Плана с помещениями пока нет: всё, что выводится из плана, осталось открытым. "
              "После оцифровки плана выполните brief init --refresh.")
    if filled:
        print(f"Пункты, заполненные из плана (статус inferred): {', '.join(filled)}.")
    print("Дальше: brief next — какой вопрос задать первым.")
    return 0


# ---------- next ----------

def _block(brief, defs, steps):
    if not steps:
        return None
    first = steps[0]
    group = next((g for g in defs.part.get("blocks", [])
                  if first["def"]["id"] in g["slots"]), None)
    selected = [first]
    if group and first["kind"] == "core":
        selected = [s for s in steps if s["kind"] == "core" and s["def"]["id"] in group["slots"]]
    elif first["branch"]:
        selected = [s for s in steps if s["branch"] == first["branch"]]
    questions = []
    for step in selected[:3]:
        row = B.describe(brief, defs, step)
        fields = []
        spec = step["def"].get("answer", {})
        for field in spec.get("fields", [spec]):
            if field.get("derive"):
                continue
            options = field.get("options", [])
            if field.get("type") == "bool":
                options = [{"id": True, "label": defs.t("yes")}, {"id": False, "label": defs.t("no")}]
            if 0 < len(options) <= 4:
                fields.append({"field": field.get("label", ""), "multiple": field.get("type") == "multi",
                               "options": options, "custom": defs.part.get("custom_label", "Other")})
        questions.append({"id": row["id"], "ask": row["ask"], "choices": fields, "hints": row["hints"]})
    return {"title": group["title"] if group else (first["branch"] or first["def"]).get("title", ""),
            "questions": questions}


@_guard
def cmd_next(args) -> int:
    project, brief, defs, _ = _open(args)
    if not defs.slots:
        print("Не выполнено: в пакете нет вопросов брифа (часть brief).")
        return 2
    steps = B.pending(brief, defs, args.by, args.revisit)
    prog = B.progress(brief, defs)
    pause = B.pause_state(brief, defs)
    info = B.describe(brief, defs, steps[0]) if steps else None
    if args.list:
        rows = [B.describe(brief, defs, step) for step in steps]
        if args.json:
            _dump(rows)
            return 0
        print(f"Незаполненные вопросы по порядку: {len(rows)}. Формат — для brief set --answer.")
        for row in rows:
            where = f" (ветка «{row['branch_title']}»)" if row["branch"] else ""
            print(f"  [{row['id']}] {row['title']}{where}: {row['answer_template']}")
        return 0
    block = _block(brief, defs, steps)
    invitation = defs.part.get("ref_invite") if not args.by and B.entry(brief, "reference_offer")["status"] == "open" else None
    if args.json:
        _dump({"block": block, "reference_invitation": invitation, "done": info is None, "question": info, "left": len(steps),
               "core_open": prog["core_open"], "branch_open": prog["branch_open"], "pause": pause})
        return 0
    if info is None:
        if args.by:
            print(f"У {args.by} не осталось личных вопросов. Дальше: сведите ответы — совпадения в требования, "
                  "расхождения запишите как разногласия (brief add --kind conflict).")
        elif args.revisit:
            print("Вопросов с ответом «не знаю» без умолчания не осталось.")
        else:
            print("Все пункты ядра и сработавшие ветки заполнены. Дальше: пересказ человеку, "
                  "затем brief render, brief check, brief sync.")
            unknown = B.pending(brief, defs, revisit=True)
            if unknown:
                print(f"На {len(unknown)} вопросов ответили «не знаю» без умолчания. "
                      "Вернуться к ним в следующий заход: brief next --revisit.")
        return 0
    print(block["title"])
    if info["intro"]:
        print(info["intro"])
    for i, question in enumerate(block["questions"], 1):
        print(f"{i}. {question['ask']}")
        for field in question["choices"]:
            labels = [o["label"] for o in field["options"]] + [field["custom"]]
            print("   " + field["field"] + (" (несколько)" if field["multiple"] else "") + " — " + " / ".join(labels))
        if question["hints"]:
            print("Из плана уже известно: " + ", ".join(question["hints"]))
    if invitation:
        print(invitation)
    if args.by:
        print(f"Отдельный проход {args.by}: осталось вопросов {len(steps)}. Ответы первого человека не показывать.")
    else:
        print(f"Осталось: пунктов ядра {len(prog['core_open'])} из {prog['core_total']}, "
              f"вопросов в сработавших ветках {len(prog['branch_open'])}.")
    if pause["due"]:
        print(f"Пора предложить паузу: разговор идёт {pause['minutes']:.0f} мин, записано ответов {pause['answers']}. "
              "Всё сохранено, продолжить можно позже с этого же места.")
    return 0


# ---------- set ----------

@_guard
def cmd_set(args) -> int:
    project, brief, defs, _ = _open(args)
    messages = B.set_answer(brief, defs, args.slot, B.parse_answer(args.answer), args.quote,
                            args.status, args.source, args.by)
    B.save(project, brief)
    for line in messages:
        print(line)
    voice = bool(args.by and args.by in (B.entry(brief, args.slot).get("voices") or {}))
    steps = B.pending(brief, defs, args.by if voice else None)
    if steps:
        tail = f" --by {args.by}" if voice else ""
        print(f"Дальше: brief next{tail} (следующий — {steps[0]['def']['id']}).")
    else:
        print("Вопросов не осталось. Дальше: пересказ человеку, brief render, brief check.")
    return 0


# ---------- req ----------

@_guard
def cmd_req(args) -> int:
    project, brief, defs, model = _open(args)
    if not (args.add or args.update):
        reqs = brief["requirements"]
        if args.json:
            _dump(reqs)
            return 0
        if not reqs:
            print("Требований пока нет. Добавить: brief req <проект> --add '{\"need\": …, \"said\": …, "
                  "\"priority\": \"must|want|never\", \"quote\": …}'")
        for r in reqs:
            dropped = " (снято)" if r.get("status") == "dropped" else ""
            print(f"{r['id']} [{r.get('priority') or '—'}]{dropped} {B.req_text(r, defs)}")
        return 0
    if args.add:
        req, notes = B.add_requirement(brief, _json_arg(args.add, "требование"), model)
        verb = "добавлено"
    else:
        req, notes = B.update_requirement(brief, _json_arg(args.update, "требование"))
        verb = "изменено"
    B.save(project, brief)
    print(f"Требование {req['id']} {verb}: {B.req_text(req, defs)}")
    for note in notes:
        print(f"  внимание: {note}")
    return 0


# ---------- add: разногласия, открытые вопросы, допущения, сценарии ----------

@_guard
def cmd_add(args) -> int:
    project, brief, defs, _ = _open(args)
    row, created = B.add_item(brief, args.kind, _json_arg(args.item, "запись"))
    B.save(project, brief)
    print(f"{row['id']}: {'добавлено' if created else 'обновлено'} ({args.kind}).")
    if args.kind == "conflict" and created:
        missing = [k for k in ("a", "b", "question_for_layout") if not row.get(k)]
        if missing:
            print(f"  внимание: в разногласии не заполнено: {', '.join(missing)}. "
                  "Записывайте потребность против потребности, а не идею против идеи.")
    return 0


# ---------- deferred ----------

@_guard
def cmd_deferred(args) -> int:
    project, brief, defs, _ = _open(args)
    stage = args.stage
    if stage not in defs.deferred:
        known = ", ".join(defs.deferred) or "нет"
        print(f"В пакете нет отложенных вопросов для этапа {stage}. Этапы с вопросами: {known}.")
        return 0 if defs.deferred else 2
    if args.done:
        done = B.mark_deferred(brief, defs, stage, [x.strip() for x in args.done.split(",") if x.strip()])
        B.save(project, brief)
        print(f"Отмечено заданными: {', '.join(done) if done else 'ничего нового'}.")
        return 0
    items = B.deferred_for(brief, defs, stage, args.all)
    B.save(project, brief)
    if args.json:
        _dump(items)
        return 0
    if not items:
        print(f"На этапе {stage} незаданных отложенных вопросов нет.")
        return 0
    print(f"Отложенные вопросы этапа {stage}: {len(items)}. Объедините связанные вопросы в короткие блоки.")
    for q in items:
        mark = " (задан)" if q["asked"] else ""
        print(f"  [{q['id']}] {q['topic']}: {q['ask']}{mark}")
        for extra in q.get("list", []):
            print(f"      - {extra.get('label', extra.get('id'))}")
    print(f"Записать ответ: brief set {args.target} --slot <id> --answer '…'. "
          f"Отметить заданными без записи: brief deferred {args.target} --stage {stage} --done <id,id|all>.")
    return 0


# ---------- check ----------

@_guard
def cmd_check(args) -> int:
    project, brief, defs, _ = _open(args)
    result = B.check(brief, defs)
    if args.json:
        _dump(result)
    if not result["ran"]:
        if not args.json:
            print("Проверка не выполнена: " + "; ".join(result["problems"]))
        return 2
    if args.json:
        return 0 if result["ready"] else 1
    filled = result["core_total"] - len(result["core_open"])
    print(f"Бриф, версия {result['version']} ({result['status']}): ядро {filled} из {result['core_total']}, "
          f"веток сработало {len(result['branches'])}, требований {result['requirements']['count']}.")
    for branch in result["branches"]:
        state = "пройдена" if not branch["open"] else f"осталось {len(branch['open'])} из {branch['questions']}"
        print(f"  ветка {branch['id']} «{branch['title']}»: {state}")
    for line in result["problems"]:
        print(f"  НЕ ГОТОВО  {line}")
    for line in result["warnings"]:
        print(f"  внимание   {line}")
    if result["ready"]:
        print("Бриф готов к планировке. Дальше: brief render, пересказ и подтверждение, brief sync.")
        return 0
    print("Бриф не готов к планировке. Дальше: brief next.")
    return 1


# ---------- render ----------

@_guard
def cmd_render(args) -> int:
    project, brief, defs, _ = _open(args)
    text = B.render(brief, defs)
    path = project / B.DOC
    path.write_text(text, encoding="utf-8")
    if args.print:
        print(text)
    print(f"Записано: {path} ({len(text.splitlines())} строк). Покажите человеку и спросите, что понято неправильно.")
    return 0


# ---------- sync ----------

@_guard
def cmd_sync(args) -> int:
    project, brief, defs, model = _open(args)
    if model is None:
        print("Не выполнено: в проекте нет модели квартиры, переносить требования некуда.")
        return 2
    skipped = [r["id"] for r in brief["requirements"] if r.get("priority") not in B.PRIORITIES]
    report = B.sync(project, brief, defs, args.all)
    if args.json:
        _dump({"models": report, "skipped": skipped})
        return 1 if skipped else 0
    for row in report:
        if row["ops"]:
            print(f"{row['model']}: перенесено или обновлено требований {row['ops']}, "
                  f"всего в модели {row['total']}, ревизия {row['revision']}.")
        else:
            print(f"{row['model']}: требования уже в модели ({row['total']}), ничего не изменено.")
    if skipped:
        print(f"Не перенесены требования без приоритета: {', '.join(skipped)}. Задайте приоритет: brief req --update.")
        return 1
    if not args.all and (project / "variants").is_dir() and any((project / "variants").glob("*.json")):
        print("В проекте есть варианты планировки: требования записаны только в активную модель. "
              "Во все модели: brief sync --all.")
    print("Дальше: подтверждение человека (brief confirm) и этап планировки.")
    return 0


# ---------- confirm ----------

@_guard
def cmd_confirm(args) -> int:
    project, brief, defs, _ = _open(args)
    result = B.check(brief, defs)
    if not result["ran"]:
        print("Не выполнено: " + "; ".join(result["problems"]))
        return 2
    if not result["ready"]:
        print("Бриф не готов, подтверждать рано:")
        for line in result["problems"]:
            print(f"  {line}")
        return 1
    B.confirm(brief, [x.strip() for x in (args.by or "").split(",") if x.strip()])
    B.save(project, brief)
    (project / B.DOC).write_text(B.render(brief, defs), encoding="utf-8")
    print(f"Бриф подтверждён: версия {brief['meta']['version']}. {B.DOC} обновлён. "
          "Любая следующая правка откроет новую версию.")
    return 0


def register(sub) -> None:
    top = sub.add_parser("brief", help="бриф: вопросы о жизни семьи, требования, документ")
    top.set_defaults(func=lambda args: (top.print_help(), 2)[1])
    cmds = top.add_subparsers(dest="brief_command", metavar="<действие>")

    p = cmds.add_parser("init", help="создать brief.json и заполнить то, что видно из плана")
    p.add_argument("target", help="папка проекта")
    p.add_argument("--refresh", action="store_true", help="перечитать план, не трогая ответы")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_init)

    p = cmds.add_parser("next", help="какой вопрос задать следующим")
    p.add_argument("target", help="папка проекта")
    p.add_argument("--by", help="отдельный проход члена семьи: его идентификатор, например M2")
    p.add_argument("--revisit", action="store_true", help="вернуться к вопросам, на которые ответили «не знаю»")
    p.add_argument("--list", action="store_true", help="все незаполненные вопросы с форматом ответа — чтобы разложить рассказ")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_next)

    p = cmds.add_parser("set", help="записать ответ на пункт, вопрос ветки, заметку или отложенный вопрос")
    p.add_argument("target", help="папка проекта")
    p.add_argument("--slot", required=True, help="идентификатор пункта; идентификатор ветки — отметить её целиком")
    p.add_argument("--answer", help="ответ: JSON в формате из brief next или просто текст")
    p.add_argument("--quote", help="точные слова человека")
    p.add_argument("--status", choices=B.STATUSES, help="answered (по умолчанию), inferred, assumed — «не знаю», open — сбросить")
    p.add_argument("--source", choices=B.SOURCES, help="откуда ответ: question (по умолчанию), story, model, default, reported")
    p.add_argument("--by", help="кто ответил: идентификатор члена семьи")
    p.set_defaults(func=cmd_set)

    p = cmds.add_parser("req", help="требования: показать, добавить, изменить")
    p.add_argument("target", help="папка проекта")
    p.add_argument("--add", help="новое требование в JSON: need, said, priority, quote, by, slot, check")
    p.add_argument("--update", help="изменение требования в JSON: id и меняемые поля")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_req)

    p = cmds.add_parser("add", help="записать разногласие, открытый вопрос, допущение или сценарий")
    p.add_argument("target", help="папка проекта")
    p.add_argument("--kind", required=True, choices=sorted(B.LISTS))
    p.add_argument("--item", required=True, help="запись в JSON; с существующим id — обновление")
    p.set_defaults(func=cmd_add)

    p = cmds.add_parser("deferred", help="отложенные вопросы этапа, которые ещё не заданы")
    p.add_argument("target", help="папка проекта")
    p.add_argument("--stage", required=True, help="этап: survey, layout, furnish, detail, render, estimate, album")
    p.add_argument("--done", help="отметить заданными: идентификаторы через запятую или all")
    p.add_argument("--all", action="store_true", help="показать и уже заданные")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_deferred)

    p = cmds.add_parser("check", help="полнота брифа; код 1, если он не готов к планировке")
    p.add_argument("target", help="папка проекта")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_check)

    p = cmds.add_parser("render", help="записать brief.md для человека")
    p.add_argument("target", help="папка проекта")
    p.add_argument("--print", action="store_true", help="показать текст в консоли")
    p.set_defaults(func=cmd_render)

    p = cmds.add_parser("sync", help="перенести требования в модель квартиры")
    p.add_argument("target", help="папка проекта")
    p.add_argument("--all", action="store_true", help="во все модели проекта, а не только в активную")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_sync)

    p = cmds.add_parser("confirm", help="отметить, что человек подтвердил бриф")
    p.add_argument("target", help="папка проекта")
    p.add_argument("--by", help="кто подтвердил: идентификаторы через запятую")
    p.set_defaults(func=cmd_confirm)
