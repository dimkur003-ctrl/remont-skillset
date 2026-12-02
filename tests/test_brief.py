"""Тесты брифа: создание, порядок вопросов, ветки, полнота, документ, перенос требований.

Запуск из корня набора: python3 -m unittest discover -s tests -p "test_brief.py"
"""
import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

from remont import brief as B  # noqa: E402
from remont import cmd_brief  # noqa: E402
from remont import cmd_core  # noqa: E402
from remont import model as M  # noqa: E402
from remont import pack as P  # noqa: E402

FIXTURE = ROOT / "fixtures" / "demo-flat"

# Вымышленная семья для пакета ru.
FAMILY = {"members": [{"name": "Марина", "age": 35}, {"name": "Илья", "age": 37}, {"name": "Варя", "age": 6}],
          "pets": [{"kind": "cat"}]}
COUPLE = {"members": [{"name": "Марина", "age": 35}, {"name": "Илья", "age": 37}], "pets": []}


def run(*argv):
    """Запускает команду инструмента; возвращает (код выхода, вывод)."""
    import argparse
    parser = argparse.ArgumentParser(prog="remont")
    sub = parser.add_subparsers(dest="command")
    cmd_core.register(sub)
    cmd_brief.register(sub)
    args = parser.parse_args([str(a) for a in argv])
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = int(args.func(args) or 0)
    return code, out.getvalue()


def brief(*argv):
    return run("brief", *argv)


class BriefCase(unittest.TestCase):
    pack = "ru"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="remont-brief-"))
        self.dir = self.tmp / "flat"
        shutil.copytree(FIXTURE, self.dir)
        if self.pack != "ru":
            ops = {"op": "set", "id": "meta", "fields": {"country_pack": self.pack, "region": None, "lang": "en"}}
            code, out = run("edit", self.dir, "--ops", json.dumps(ops))
            self.assertEqual(code, 0, out)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def data(self):
        return json.loads((self.dir / "brief.json").read_text(encoding="utf-8"))

    def defs(self):
        return B.Defs(P.Pack(self.pack).part("brief"))

    def next_id(self, *extra):
        code, out = brief("next", self.dir, "--json", *extra)
        self.assertEqual(code, 0, out)
        question = json.loads(out)["question"]
        return question["id"] if question else None

    def set(self, slot, answer=None, *extra):
        argv = ["set", self.dir, "--slot", slot]
        if answer is not None:
            argv += ["--answer", answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)]
        code, out = brief(*argv, *extra)
        self.assertEqual(code, 0, out)
        return out


class TestPackRu(unittest.TestCase):
    """Данные пакета ru согласованы сами с собой."""

    def setUp(self):
        self.part = P.Pack("ru").part("brief")
        self.defs = B.Defs(self.part)

    def test_shape(self):
        self.assertEqual(len(self.defs.slots), 15)
        self.assertEqual([s["n"] for s in self.defs.slots], list(range(1, 16)))
        self.assertEqual(len(self.part["forgotten_items"]), 25)
        self.assertEqual(set(self.defs.deferred), {"survey", "layout", "furnish", "detail", "render", "estimate", "album"})
        ids = [s["id"] for s in self.defs.slots] + [q["id"] for b in self.defs.branches for q in b["questions"]]
        ids += [q["id"] for items in self.defs.deferred.values() for q in items]
        self.assertEqual(len(ids), len(set(ids)), "идентификаторы вопросов повторяются")
        for slot in self.defs.slots:
            for key in ("ask", "title", "answer", "changes", "from_model"):
                self.assertIn(key, slot, slot["id"])

    def test_conditions_refer_to_known_things(self):
        facts = set(B.facts_from_model(M.load(FIXTURE / "apartment.json")))

        def walk(cond, where):
            if not cond:
                return
            for key in ("all", "any"):
                for part in cond.get(key, []):
                    walk(part, where)
            if "not" in cond:
                walk(cond["not"], where)
            if "slot" in cond:
                self.assertIsNotNone(self.defs.find(cond["slot"]), f"{where}: нет пункта {cond['slot']}")
            if "fact" in cond:
                self.assertIn(cond["fact"], facts, where)

        for branch in self.defs.branches:
            self.assertIn("when", branch, branch["id"])
            walk(branch["when"], branch["id"])
            for q in branch["questions"]:
                walk(q.get("when"), q["id"])
        for items in self.defs.deferred.values():
            for q in items:
                walk(q.get("when"), q["id"])
        for slot in self.defs.slots:
            for rule in slot["from_model"]:
                self.assertIn(rule["fact"], facts, slot["id"])

    def test_voice_three_options(self):
        """На слух — не больше трёх вариантов: длинный выбор разбит на реплики."""
        limit = self.part["limits"]["voice_options_max"]
        questions = self.defs.slots + [q for b in self.defs.branches for q in b["questions"]]
        for q in questions:
            spec = q.get("answer", {})
            asked = [spec] if spec.get("options") else [f for f in spec.get("fields", []) if not f.get("derive")]
            for field in asked:
                if field.get("type") in ("choice", "multi") and len(field.get("options", [])) > limit:
                    self.assertTrue(q.get("voice"), f"{q['id']}: больше {limit} вариантов и нет разбивки для голоса")


class TestBriefRu(BriefCase):
    pack = "ru"

    def fill_core(self, household=None):
        """Проходит ядро семьёй без детей и животных, с минимумом сработавших веток."""
        self.set("household", household or {"members": [{"name": "Марина", "age": 35}], "pets": []})
        self.set("horizon", None, "--status", "assumed")
        self.set("weekday", {"story": "Встала в семь, завтракала на кухне", "same_morning": False})
        self.set("work_home", {"mode": "none", "people": 0, "calls_door": False})
        self.set("cooking", {"frequency": "few", "cooks_together": False, "eat_at": "kitchen"})
        self.set("guests", {"frequency": "rare", "max_people": 2, "overnight": False})
        self.set("bulky", {"items": [{"kind": "suitcase", "qty": 2}], "enough_storage": True})
        self.set("keep", {"moving": [], "must_stay": []})
        self.set("bathing", {"wash": "shower", "toilet": "any"})
        self.set("laundry", None, "--status", "assumed")
        self.set("special", None, "--status", "assumed")
        self.set("annoy", {"items": ["темно в прихожей"], "topics": ["dark"]})
        self.set("must_never", {"must": ["большой стол"], "never": []})
        self.set("intervention", "cosmetic")
        self.set("budget", {"min": 1500000, "max": 2000000, "includes": ["works", "materials"]})

    def test_init_infers_from_model(self):
        code, out = brief("init", self.dir)
        self.assertEqual(code, 0, out)
        data = self.data()
        facts = data["facts"]
        self.assertEqual(facts["living_rooms"]["value"], 2)
        self.assertEqual(facts["windows"]["value"], 3)
        self.assertEqual(facts["balcony"]["value"], False)
        self.assertEqual(facts["gas"]["value"], False)
        self.assertEqual(facts["bathrooms"]["value"], 1)
        self.assertEqual([z["id"] for z in facts["wet_zones"]["value"]], ["R4", "R5"])
        self.assertAlmostEqual(facts["area_m2"]["value"], 48.3, places=1)
        self.assertTrue(all(f["status"] == "inferred" for f in facts.values()))
        self.assertEqual(len(data["slots"]), 15)
        self.assertTrue(all(s["status"] == "open" for s in data["slots"].values()))
        code, _ = brief("init", self.dir)
        self.assertEqual(code, 2, "повторный init не должен затирать бриф")
        code, _ = brief("init", self.dir, "--refresh")
        self.assertEqual(code, 0)

    def test_commands_need_init(self):
        for argv in (["next"], ["check"], ["render"], ["sync"]):
            code, _ = brief(*argv, self.dir)
            self.assertEqual(code, 2, argv)

    def test_next_goes_in_order_and_skips_filled(self):
        brief("init", self.dir)
        self.assertEqual(self.next_id(), "story")
        self.set("story", "Двушка, живу одна, хочу светлую прихожую", "--source", "story")
        self.assertEqual(self.next_id(), "household")
        # ответ из рассказа закрывает пункт не по порядку — next его пропускает
        self.set("horizon", None, "--status", "assumed")
        self.assertEqual(self.next_id(), "household")
        self.set("household", {"members": [{"name": "Марина", "age": 35}], "pets": []})
        self.assertEqual(self.next_id(), "weekday")
        self.set("weekday", {"story": "Встала в семь"})
        self.assertEqual(self.next_id(), "work_home")
        code, out = brief("next", self.dir)
        self.assertEqual(code, 0)
        self.assertIn("Кто-нибудь работает или учится из дома", out)
        self.assertIn("Из плана уже известно", out)

    def test_bad_choice_is_rejected(self):
        brief("init", self.dir)
        code, out = brief("set", self.dir, "--slot", "intervention", "--answer", "everything")
        self.assertEqual(code, 2)
        self.assertIn("partitions", out)
        code, _ = brief("set", self.dir, "--slot", "no_such_slot", "--answer", "x")
        self.assertEqual(code, 2)
        self.assertEqual(self.data()["slots"]["intervention"]["status"], "open")

    def test_child_switches_branch_on(self):
        brief("init", self.dir)
        defs = self.defs()
        self.set("household", COUPLE)
        on = {b["id"] for b in B.triggered(self.data(), defs)}
        self.assertNotIn("kids", on)
        self.assertIn("sleep", on)
        self.assertIn("voices", on)
        self.assertNotIn("balcony", on, "в тестовой квартире балкона нет")
        out = self.set("household", FAMILY, "--quote", "Нас трое и кошка")
        self.assertIn("kids", out)
        data = self.data()
        on = {b["id"] for b in B.triggered(data, defs)}
        self.assertTrue({"kids", "pets", "morning_bath"} <= on)
        kids = [q["id"] for q in B.branch_questions(data, defs.branch("kids"))]
        self.assertIn("kids.study", kids)       # Варе шесть: уроки спрашиваем
        self.assertNotIn("kids.crib", kids)     # кроватка — только для малышей
        self.assertNotIn("kids.rooms", kids)    # ребёнок один: делить комнату не с кем
        self.assertEqual([m["id"] for m in data["household"]["members"]], ["M1", "M2", "M3"])
        self.assertEqual(data["slots"]["household"]["quote"], "Нас трое и кошка")
        # ветки идут после ядра
        self.fill_rest_after_household()
        self.assertEqual(self.next_id(), "kids.horizon")

    def fill_rest_after_household(self):
        for slot in self.defs().slots:
            if self.data()["slots"][slot["id"]]["status"] == "open":
                self.set(slot["id"], None, "--status", "assumed")

    def test_dont_know_is_assumption_not_stop(self):
        brief("init", self.dir)
        out = self.set("horizon", None, "--status", "assumed")
        self.assertIn("Скажите человеку о допущении", out)
        data = self.data()
        self.assertEqual(data["slots"]["horizon"]["status"], "assumed")
        self.assertEqual(data["slots"]["horizon"]["answer"], {"changes": []})
        self.assertEqual(len(data["assumptions"]), 1)
        # у суммы умолчания нет: число не выдумывается, вопрос уходит в открытые
        self.set("budget", None, "--status", "assumed")
        data = self.data()
        self.assertIsNone(data["slots"]["budget"]["answer"])
        self.assertEqual([q["slot"] for q in data["open_questions"]], ["budget"])
        self.assertNotIn("budget", [s["def"]["id"] for s in B.pending(data, self.defs())])
        self.assertEqual(self.next_id("--revisit"), "budget")
        # настоящий ответ снимает допущение и закрывает вопрос
        self.set("budget", {"min": 1, "max": 2})
        data = self.data()
        self.assertEqual(data["open_questions"][0]["status"], "closed")
        self.assertEqual(data["budget"]["max"], 2)

    def test_check_tells_ready_from_not_ready(self):
        brief("init", self.dir)
        code, out = brief("check", self.dir)
        self.assertEqual(code, 1, out)
        self.assertIn("пункты ядра без ответа (15)", out)
        self.fill_core()
        code, out = brief("check", self.dir)
        self.assertEqual(code, 1, "без требований бриф не готов")
        code, out = brief("req", self.dir, "--add", json.dumps({"said": "большой стол"}, ensure_ascii=False))
        self.assertEqual(code, 0, out)
        code, out = brief("check", self.dir, "--json")
        self.assertEqual(code, 1)
        result = json.loads(out)
        self.assertEqual(result["requirements"]["no_priority"], ["REQ-01"])
        self.assertEqual(result["requirements"]["no_quote"], ["REQ-01"])
        self.assertEqual(result["requirements"]["no_need"], ["REQ-01"])
        code, out = brief("confirm", self.dir)
        self.assertEqual(code, 1, "неготовый бриф подтвердить нельзя")
        update = {"id": "REQ-01", "need": "Усадить шестерых, когда приезжают родственники",
                  "priority": "must", "quote": "Нужен большой стол, нас на праздники шестеро"}
        code, out = brief("req", self.dir, "--update", json.dumps(update, ensure_ascii=False))
        self.assertEqual(code, 0, out)
        code, out = brief("check", self.dir)
        self.assertEqual(code, 0, out)
        self.assertIn("готов к планировке", out)
        # сработавшая и не пройденная ветка снова делает бриф неготовым
        self.set("guests", {"frequency": "often", "max_people": 4, "overnight": True})
        code, out = brief("check", self.dir, "--json")
        self.assertEqual(code, 1)
        branch = next(b for b in json.loads(out)["branches"] if b["id"] == "overnight")
        self.assertEqual(branch["open"], ["overnight.who", "overnight.where"])
        self.set("overnight", None, "--status", "assumed")   # ветка целиком: «не знаю»
        code, _ = brief("check", self.dir)
        self.assertEqual(code, 0)

    def test_second_adult_and_conflict(self):
        brief("init", self.dir)
        self.set("household", COUPLE)
        self.set("cooking", {"frequency": "daily", "cooks_together": False, "eat_at": "kitchen"}, "--by", "M1")
        self.set("kitchen_life.open", "closed", "--by", "M1")
        self.assertEqual(self.next_id("--by", "M2"), "weekday")
        code, out = brief("next", self.dir, "--by", "M2")
        self.assertNotIn("closed", out.split("Варианты")[0], "ответ первого второму не показываем")
        self.set("kitchen_life.open", "open", "--by", "M2", "--quote", "Хочу видеть гостей, пока готовлю")
        data = self.data()
        item = data["slots"]["kitchen_life.open"]
        self.assertEqual(item["answer"], "closed")
        self.assertEqual(item["voices"]["M2"]["answer"], "open")
        result = B.check(data, self.defs())
        self.assertTrue(any("расходятся" in w and "kitchen_life.open" in w for w in result["warnings"]))
        conflict = {"topic": "открытая или закрытая кухня", "slots": ["kitchen_life.open"],
                    "a": {"who": "M1", "need": "Запах еды не доходит до спальни"},
                    "b": {"who": "M2", "need": "Готовить и разговаривать с гостями"},
                    "question_for_layout": "Как открыть кухню вечером и закрыть на ночь"}
        code, out = brief("add", self.dir, "--kind", "conflict", "--item", json.dumps(conflict, ensure_ascii=False))
        self.assertEqual(code, 0, out)
        result = B.check(self.data(), self.defs())
        self.assertFalse(any("расходятся" in w for w in result["warnings"]))
        self.assertEqual(result["conflicts"], ["C-01"])

    def test_render_writes_document(self):
        brief("init", self.dir)
        self.fill_core(FAMILY)
        self.set("style_note", "не люблю открытые полки на кухне", "--source", "story")
        req = {"need": "Рабочее место за закрывающейся дверью", "said": "кабинет", "priority": "must",
               "quote": "Я на звонках по четыре часа", "by": "M1", "slot": "work_home"}
        brief("req", self.dir, "--add", json.dumps(req, ensure_ascii=False))
        never = {"need": "Жилые комнаты не должны быть проходными", "priority": "never",
                 "quote": "Только не проходная комната", "by": "M1"}
        brief("req", self.dir, "--add", json.dumps(never, ensure_ascii=False))
        code, out = brief("render", self.dir)
        self.assertEqual(code, 0, out)
        text = (self.dir / "brief.md").read_text(encoding="utf-8")
        for piece in ("# Бриф:", "## Коротко", "Марина (35)", "кошка", "## Как проходит день", "## Требования",
                      "REQ-01", "кабинет", "обязательно", "## Чего быть не должно", "REQ-02",
                      "## Что я решил по умолчанию", "## Что я взял из плана", "## О чём спрошу позже",
                      "не люблю открытые полки", "1 500 000"):
            self.assertIn(piece, text)
        self.assertNotIn("## В чём вы не согласны", text, "разногласий не было — раздела нет")

    def test_sync_moves_requirements_without_duplicates(self):
        brief("init", self.dir)
        first = {"need": "Одеваться утром, не будя спящего", "said": "гардеробная", "priority": "want",
                 "quote": "Он открывает шкаф в шесть утра, и я уже не сплю"}
        second = {"need": "Ванна, чтобы купать ребёнка", "priority": "must", "quote": "Без ванны никак"}
        for req in (first, second):
            code, out = brief("req", self.dir, "--add", json.dumps(req, ensure_ascii=False))
            self.assertEqual(code, 0, out)
        before = M.load(self.dir / "apartment.json")["meta"]["revision"]
        code, out = brief("sync", self.dir)
        self.assertEqual(code, 0, out)
        model = M.load(self.dir / "apartment.json")
        self.assertEqual([r["id"] for r in model["requirements"]], ["REQ-01", "REQ-02"])
        self.assertEqual(model["requirements"][0]["text"],
                         "Одеваться утром, не будя спящего. Названное решение: гардеробная")
        self.assertEqual(model["requirements"][0]["priority"], "want")
        self.assertEqual(model["requirements"][0]["source"], "brief")
        self.assertEqual(model["requirements"][0]["status"], "open")
        self.assertEqual(model["meta"]["revision"], before + 1)
        self.assertTrue((self.dir / "journal.jsonl").exists())
        # повторный перенос ничего не меняет
        code, out = brief("sync", self.dir)
        self.assertEqual(code, 0, out)
        again = M.load(self.dir / "apartment.json")
        self.assertEqual(len(again["requirements"]), 2)
        self.assertEqual(again["meta"]["revision"], before + 1)
        # отметка этапа планировки в модели переживает перенос; правка брифа доезжает
        run("edit", self.dir, "--ops", json.dumps({"op": "requirement", "req": {"id": "REQ-02", "status": "met", "met_by": "F10"}}))
        brief("req", self.dir, "--update", json.dumps({"id": "REQ-01", "priority": "must"}))
        third = {"said": "остров на кухне"}
        brief("req", self.dir, "--add", json.dumps(third, ensure_ascii=False))
        code, out = brief("sync", self.dir)
        self.assertEqual(code, 1, "требование без приоритета в модель не переносится")
        final = M.load(self.dir / "apartment.json")
        self.assertEqual([r["id"] for r in final["requirements"]], ["REQ-01", "REQ-02"])
        self.assertEqual(final["requirements"][0]["priority"], "must")
        self.assertEqual(final["requirements"][1]["status"], "met")
        self.assertEqual(final["requirements"][1]["met_by"], "F10")
        code, out = run("validate", self.dir)
        self.assertEqual(code, 0, out)

    def test_deferred_by_stage(self):
        brief("init", self.dir)
        code, out = brief("deferred", self.dir, "--stage", "layout", "--json")
        ids = [q["id"] for q in json.loads(out)]
        self.assertIn("layout.budget", ids, "сумма не названа — спросим при выборе планировки")
        self.set("budget", {"min": 1, "max": 2})
        code, out = brief("deferred", self.dir, "--stage", "layout", "--json")
        ids = [q["id"] for q in json.loads(out)]
        self.assertEqual(ids, ["layout.rooms", "layout.tradeoff", "layout.conflict"])
        code, out = brief("deferred", self.dir, "--stage", "layout", "--done", "layout.rooms")
        self.assertEqual(code, 0, out)
        self.set("layout.tradeoff", "Ванну не отдам")
        code, out = brief("deferred", self.dir, "--stage", "layout", "--json")
        self.assertEqual([q["id"] for q in json.loads(out)], ["layout.conflict"])
        code, out = brief("deferred", self.dir, "--stage", "survey", "--json")
        ids = [q["id"] for q in json.loads(out)]
        self.assertNotIn("survey.gas", ids, "плита видна из модели — не спрашиваем")
        code, out = brief("deferred", self.dir, "--stage", "furnish")
        self.assertIn("чемоданы", out, "список забытых вещей показывается на этапе хранения")

    def test_confirm_and_new_version(self):
        brief("init", self.dir)
        self.fill_core()
        req = {"need": "Светлая прихожая", "priority": "want", "quote": "В прихожей вечно темно"}
        brief("req", self.dir, "--add", json.dumps(req, ensure_ascii=False))
        code, out = brief("confirm", self.dir, "--by", "M1")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.data()["meta"]["status"], "confirmed")
        out = self.set("bathing", {"wash": "bath", "toilet": "any"})
        self.assertIn("версия 2", out)
        meta = self.data()["meta"]
        self.assertEqual((meta["status"], meta["version"]), ("draft", 2))


class TestBriefTestPack(BriefCase):
    """Ядро не зависит от языка и состава вопросов: другой пакет, другие идентификаторы."""
    pack = "_test"

    def test_full_walk(self):
        code, out = brief("init", self.dir)
        self.assertEqual(code, 0, out)
        data = self.data()
        self.assertEqual(data["meta"]["pack"], "_test")
        self.assertEqual(sorted(data["slots"]), ["t_cook", "t_keep", "t_money", "t_people", "t_rooms"])
        # пункт, который целиком виден из плана, заполнен без вопроса
        self.assertEqual(data["slots"]["t_rooms"]["status"], "inferred")
        self.assertEqual(data["slots"]["t_rooms"]["answer"], 2)
        # вступления в пакете нет — сразу первый пункт; заполненный из плана пропускается
        self.assertEqual(self.next_id(), "t_people")
        out = self.set("t_people", {"members": [{"name": "Ann", "age": 30}, {"name": "Bo", "age": 15}], "pets": []})
        self.assertIn("t_kids", out)   # порог возраста — из пакета: здесь 16, а не 18
        self.assertEqual(self.next_id(), "t_cook")
        self.set("t_cook", "d")
        self.assertEqual(self.next_id(), "t_keep")
        self.set("t_keep", ["piano"])
        self.set("t_money", None, "--status", "assumed")
        on = [b["id"] for b in B.triggered(self.data(), self.defs())]
        self.assertEqual(on, ["t_kids", "t_light"])
        self.assertEqual(self.next_id(), "t_kids.room")
        code, out = brief("next", self.dir)
        self.assertIn("Do the children share a room?", out)
        code, _ = brief("check", self.dir)
        self.assertEqual(code, 1)
        self.set("t_kids.room", "true")
        self.set("t_kids.toys", "In the living room")
        self.set("t_light.desk", "false")
        self.assertEqual(self.next_id(), "t_last")
        self.set("t_last", "Nothing")
        self.assertIsNone(self.next_id())
        req = {"need": "A desk for Bo", "priority": "must", "quote": "He studies at the kitchen table", "by": "M2"}
        code, out = brief("req", self.dir, "--add", json.dumps(req))
        self.assertEqual(code, 0, out)
        code, out = brief("check", self.dir)
        self.assertEqual(code, 0, out)
        code, out = brief("render", self.dir)
        self.assertEqual(code, 0, out)
        text = (self.dir / "brief.md").read_text(encoding="utf-8")
        self.assertIn("## In short", text)
        self.assertIn("Ann (30)", text)
        self.assertIn("A desk for Bo", text)
        self.assertNotIn("Бриф", text, "русских текстов в документе другого пакета быть не должно")
        code, out = brief("sync", self.dir)
        self.assertEqual(code, 0, out)
        code, out = brief("sync", self.dir)
        self.assertEqual(code, 0, out)
        model = M.load(self.dir / "apartment.json")
        self.assertEqual([(r["id"], r["text"], r["priority"]) for r in model["requirements"]],
                         [("REQ-01", "A desk for Bo", "must")])
        code, out = brief("deferred", self.dir, "--stage", "furnish", "--json")
        self.assertEqual([q["id"] for q in json.loads(out)], ["t_f.bed", "t_f.kids_bed"])
        code, out = brief("deferred", self.dir, "--stage", "album")
        self.assertEqual(code, 0, "этапа нет в пакете — это не ошибка")


class TestNoBriefPart(unittest.TestCase):
    """Пакет без части brief не роняет команды и не выдаёт пустую проверку за пройденную."""

    def test_empty_pack(self):
        defs = B.Defs({})
        model = M.load(FIXTURE / "apartment.json")
        with tempfile.TemporaryDirectory() as tmp:
            data, filled = B.create(Path(tmp), model, P.Pack("no-such-pack"))
        self.assertEqual(filled, [])
        self.assertEqual(data["slots"], {})
        self.assertEqual(B.pending(data, defs), [])
        result = B.check(data, defs)
        self.assertFalse(result["ran"])
        self.assertFalse(result["ready"])
        self.assertIn("#", B.render(data, defs))

    def test_brief_before_plan(self):
        """Бриф можно начать до плана: выводимое из плана остаётся открытым."""
        self.assertEqual(B.facts_from_model(None), {})
        self.assertEqual(B.facts_from_model({"meta": {}, "rooms": []}), {})


class TestConditions(unittest.TestCase):
    def test_operators(self):
        data = {"facts": {"n": {"value": 3}, "flag": {"value": True}},
                "slots": {"a": {"status": "answered", "voices": {},
                                "answer": {"people": [{"age": 40}, {"age": 5}], "tags": ["x", "y"], "mode": "m"}},
                          "b": {"status": "assumed", "answer": None, "voices": {}}}}
        ok = lambda cond: B.holds(cond, data)  # noqa: E731
        self.assertTrue(ok(None))
        self.assertTrue(ok({"fact": "n", "op": "ge", "value": 3}))
        self.assertFalse(ok({"fact": "n", "op": "gt", "value": 3}))
        self.assertFalse(ok({"fact": "missing", "op": "eq", "value": True}))
        self.assertTrue(ok({"slot": "a", "path": "people[].age", "op": "lt", "value": 18}))
        self.assertFalse(ok({"slot": "a", "path": "people[].age", "op": "lt", "value": 3}))
        self.assertTrue(ok({"slot": "a", "path": "people[].age", "op": "in_range", "value": [3, 6]}))
        self.assertTrue(ok({"slot": "a", "path": "people[]", "where": {"path": "age", "op": "ge", "value": 18},
                            "count": True, "op": "eq", "value": 1}))
        self.assertTrue(ok({"slot": "a", "path": "tags", "op": "in", "value": ["y", "z"]}))
        self.assertTrue(ok({"slot": "a", "path": "mode", "op": "eq", "value": "m"}))
        self.assertFalse(ok({"slot": "zzz", "path": "mode", "op": "eq", "value": "m"}))
        self.assertTrue(ok({"slot": "b", "status": ["assumed"]}))
        self.assertTrue(ok({"slot": "b", "filled": True}))
        self.assertTrue(ok({"all": [{"fact": "flag", "op": "eq", "value": True}, {"not": {"slot": "zzz", "filled": True}}]}))
        self.assertTrue(ok({"any": [{"fact": "n", "op": "eq", "value": 0}, {"fact": "n", "op": "ne", "value": 0}]}))
        with self.assertRaises(B.BriefError):
            ok({"fact": "n", "op": "almost", "value": 3})


if __name__ == "__main__":
    unittest.main()
