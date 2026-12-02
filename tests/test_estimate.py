"""Тесты объёмов и сметы: quantities.py, estimate.py, cmd_estimate.py."""
import copy
import datetime
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

from remont import edit as E  # noqa: E402
from remont import estimate as S  # noqa: E402
from remont import model as M  # noqa: E402
from remont import pack as P  # noqa: E402
from remont import quantities as Q  # noqa: E402

FIXTURE = ROOT / "fixtures" / "demo-flat"
TOOL = ROOT / "core" / "remont.py"


def load(pack_code="ru"):
    model = M.load(FIXTURE / "apartment.json")
    if pack_code != "ru":
        model["meta"]["country_pack"] = pack_code
        model["meta"]["region"] = None
    return model


def row(rows, room, surface):
    return next(r for r in rows if r["room"] == room and r["surface"] == surface)


def line(est, line_id):
    return next(l for l in est["lines"] if l["id"] == line_id)


class SurfacesTest(unittest.TestCase):
    def setUp(self):
        self.model = load()
        self.pack = P.for_model(self.model)
        self.rows = Q.surfaces(self.model, self.pack)

    def test_contract_fields(self):
        need = {"room", "room_name", "surface", "material", "code", "name", "unit", "net", "waste", "gross"}
        for r in self.rows:
            self.assertTrue(need <= set(r), r)
            self.assertIn(r["surface"], ("floor", "walls", "ceiling", "baseboard"))
            self.assertIn(r["unit"], ("m2", "m"))
        self.assertEqual(len(self.rows), 5 * 4)

    def test_floor_and_ceiling_match_hand_calculation(self):
        # ручной расчёт: контуры помещений в мм
        hand = {"R1": 4750 * 3300, "R2": 3800 * 3300, "R3": 3100 * 2350, "R4": 2800 * 2350, "R5": 2650 * 2350}
        expected = {"R1": 15.68, "R2": 12.54, "R3": 7.29, "R4": 6.58, "R5": 6.23}
        for room, mm2 in hand.items():
            self.assertAlmostEqual(mm2 / 1e6, expected[room], delta=0.006)
            self.assertEqual(row(self.rows, room, "floor")["net"], expected[room])
            self.assertEqual(row(self.rows, room, "ceiling")["net"], expected[room])
        self.assertEqual(row(self.rows, "R1", "floor")["room_name"], "Гостиная")

    def test_walls_minus_openings(self):
        # гостиная: периметр 16,1 м × 2,7 м − окно 1,8 × 1,4 − дверь 0,8 × 2,1
        r1 = row(self.rows, "R1", "walls")
        self.assertEqual(r1["area_full"], 43.47)
        self.assertEqual(r1["openings"], 4.2)
        self.assertEqual(r1["net"], 39.27)
        # прихожая: пять дверей 0,9 + 0,8 × 3 + 0,7 м шириной, высота 2,1
        r3 = row(self.rows, "R3", "walls")
        self.assertEqual(r3["openings"], 8.4)
        self.assertEqual(r3["net"], 21.03)
        # кухня: окно 1,3 × 1,3 и дверь 0,8 × 2,1
        self.assertEqual(row(self.rows, "R4", "walls")["net"], 24.44)
        # санузел: одна дверь 0,7 × 2,1
        self.assertEqual(row(self.rows, "R5", "walls")["net"], 25.53)
        for r in self.rows:
            if r["surface"] == "walls":
                self.assertLess(r["net"], r["area_full"])

    def test_demolished_opening_is_not_deducted(self):
        model = load()
        M.get(model, "D2")["status"] = "demolish"
        rows = Q.surfaces(model, P.for_model(model))
        self.assertEqual(row(rows, "R1", "walls")["net"], 40.95)  # 43,47 − только окно 2,52
        self.assertEqual(row(rows, "R1", "baseboard")["net"], 16.1)

    def test_baseboard_minus_doors(self):
        self.assertEqual(row(self.rows, "R1", "baseboard")["net"], 15.3)   # 16,1 − 0,8
        self.assertEqual(row(self.rows, "R3", "baseboard")["net"], 6.9)    # 10,9 − 4,0
        self.assertEqual(row(self.rows, "R1", "baseboard")["unit"], "m")
        self.assertIsNone(row(self.rows, "R1", "baseboard")["material"])

    def test_waste_from_material(self):
        r = row(self.rows, "R1", "floor")
        self.assertEqual((r["waste"], r["gross"], r["waste_from"]), (0.07, 16.78, "material"))

    def test_waste_from_pack_by_kind(self):
        for code, expected in (("ru", 0.05), ("_test", 0.2)):
            model = load(code)
            del M.get(model, "M1")["waste"]
            pack = P.for_model(model)
            r = row(Q.surfaces(model, pack), "R1", "floor")
            self.assertEqual(r["waste"], expected, code)
            self.assertEqual(r["waste_from"], "pack")
            self.assertEqual(r["gross"], Q.r2(15.68 * (1 + expected)))

    def test_no_pack_means_pure_geometry(self):
        model = load()
        del M.get(model, "M1")["waste"]
        r = row(Q.surfaces(model, None), "R1", "floor")
        self.assertEqual((r["net"], r["waste"], r["gross"], r["waste_from"]), (15.68, 0.0, 15.68, "none"))

    def test_by_material(self):
        mats = {g["material"]: g for g in Q.by_material(self.model, self.pack)}
        self.assertEqual(set(mats), {"M1", "M2", "M3", "M4", "M5"})
        m1 = mats["M1"]
        self.assertEqual((m1["net"], m1["gross"], m1["kind"], m1["rooms"]), (28.22, 30.2, "floor", ["R1", "R2"]))
        for key in ("room", "room_name", "surface"):
            self.assertNotIn(key, m1)
        self.assertEqual(mats["M3"]["net"], Q.r2(39.27 + 34.56 + 21.03 + 24.44))
        self.assertEqual(mats["M5"]["net"], 48.32)

    def test_tiles(self):
        # пол прихожей 3100 × 2350, плитка 600 × 600, шов 2: 6 × 4 плитки с подрезкой
        self.assertEqual(row(self.rows, "R3", "floor")["tiles"], 24)
        tile = next(g for g in Q.by_material(self.model, self.pack) if g["material"] == "M2")["tile"]
        self.assertEqual(tile["pieces_layout"], 64)
        self.assertEqual(tile["pieces_area"], 62)     # 22,11 м² ÷ (0,602 × 0,602)
        self.assertEqual((tile["pieces"], tile["method"]), (64, "layout"))
        self.assertIsNone(tile["packs"])
        model = load()
        M.get(model, "M2")["pack"] = {"pieces": 4}
        tile = next(g for g in Q.by_material(model, self.pack) if g["material"] == "M2")["tile"]
        self.assertEqual(tile["packs"], 16)
        self.assertEqual(Q.tiles_floor([[0, 0], [1202, 0], [1202, 602], [0, 602]], {"w": 600, "h": 600, "joint": 2}), 2)

    def test_test_pack_reveals_and_min_width(self):
        model = load("_test")
        rows = Q.surfaces(model, P.for_model(model))
        r1 = row(rows, "R1", "walls")
        self.assertEqual(r1["reveals"], 0.92)                 # 0,2 × (2 × 1,4 + 1,8)
        self.assertEqual(r1["net"], Q.r2(43.47 - 4.2 + 0.92))
        self.assertEqual(row(rows, "R5", "walls")["openings"], 0.0)  # дверь 700 уже порога 750


class WorksAndCountsTest(unittest.TestCase):
    def test_partitions(self):
        model = load()
        M.get(model, "W7")["status"] = "demolish"
        M.get(model, "D4")["status"] = "demolish"
        model["walls"].append({"id": "W9", "a": [3000, 3500], "b": [3000, 5000], "t": 100, "layer": "partition",
                               "kind": "inner", "status": "new", "material": "drywall"})
        M.get(model, "D5")["status"] = "demolish"
        part = Q.partitions(model, None)
        demolish = next(w for w in part["walls"] if w["wall"] == "W7")
        self.assertEqual((demolish["length"], demolish["area_full"], demolish["openings"], demolish["net"]),
                         (2.5, 6.75, 1.68, 5.07))
        self.assertEqual(part["totals"]["build"]["area"], 4.05)       # 1,5 × 2,7
        self.assertEqual(part["totals"]["fill"], {"count": 1, "area": 1.47, "ids": ["D5"]})

    def test_points_doors_items(self):
        model = load()
        pack = P.for_model(model)
        pts = {(k["kind"], k["state"]): k for k in Q.points(model, pack)["by_kind"]}
        self.assertEqual((pts[("socket", "new")]["points"], pts[("socket", "new")]["count"]), (4, 6))
        self.assertEqual(pts[("light_ceiling", "new")]["count"], 5)
        self.assertEqual(pts[("water_cold", "new")]["points"], 2)
        self.assertEqual(pts[("drain", "new")]["points"], 2)
        frames = {(f["kind"], f["posts"]): f["frames"] for f in Q.points(model, pack)["frames"]}
        self.assertEqual(frames[("socket", 3)], 1)
        doors = {(d["width"], d["height"], d["entrance"]): d["count"] for d in Q.doors(model, pack)}
        self.assertEqual(doors, {(900, 2100, True): 1, (800, 2100, False): 3, (700, 2100, False): 1})
        items = {i["kind"]: i for i in Q.items(model, pack)}
        self.assertEqual(items["wardrobe"]["count"], 2)
        self.assertEqual(Q.item_dims(M.get(model, "F1")), {"w": 2200, "d": 950, "h": 850})

    def test_summary_works_with_both_packs_and_without(self):
        for code in ("ru", "_test"):
            model = load(code)
            data = Q.summary(model, P.for_model(model))
            self.assertEqual(len(data["surfaces"]), 20, code)
            json.dumps(data)
        self.assertIn("no_cost_part", Q.summary(load(), None)["notes"])


class EstimateTest(unittest.TestCase):
    def build(self, code="ru", **kw):
        model = load(code)
        pack = P.for_model(model)
        est, changes = S.build(model, pack, **kw)
        return model, pack, est, changes

    def test_builds_with_both_packs(self):
        for code in ("ru", "_test"):
            model, pack, est, _ = self.build(code)
            self.assertEqual(est["schema"], S.SCHEMA)
            self.assertGreater(len(est["lines"]), 20, code)
            ids = [l["id"] for l in est["lines"]]
            self.assertEqual(len(ids), len(set(ids)))
            for l in est["lines"]:
                self.assertIn(l["section"], S.SECTIONS)
                self.assertIn(l["type"], S.TYPES)
                self.assertEqual(l["status"], "draft")
                self.assertIsNone(l["price"])
                self.assertIsNone(l["sum"])
                self.assertIn(l["priority"], S.PRIORITIES)
                self.assertTrue(l["rule"]["measure"])
                self.assertNotIn("url_affiliate", l)
            t = est["totals"]
            self.assertEqual((t["total"], t["complete"], t["unpriced"]), (0.0, False, len(est["lines"])))
            json.dumps(est)
            self.assertTrue(S.report_md(est, pack).startswith("# "))
            self.assertIn("<table>", S.report_html(est, pack))
        sections = {l["section"] for l in self.build("ru")[2]["lines"]}
        self.assertTrue({"works", "rough_materials", "finish_materials", "plumbing", "electrical",
                         "lighting", "furniture", "appliances"} <= sections)

    def test_builds_without_cost_part(self):
        model = load()
        est, _ = S.build(model, None)
        self.assertTrue(any(l["id"] == "mat-M1" for l in est["lines"]))
        self.assertFalse(any(l["type"] == "work" for l in est["lines"]))
        self.assertIn("report_title", S.report_md(est, None))

    def test_lines_reference_model_objects(self):
        _, _, est, _ = self.build()
        self.assertEqual(line(est, "mat-M1")["rule"]["refs"], ["M1"])
        self.assertEqual((line(est, "mat-M1")["net"], line(est, "mat-M1")["waste"], line(est, "mat-M1")["gross"]),
                         (28.22, 0.07, 30.2))
        sofa = line(est, "item-F1")
        self.assertEqual((sofa["rule"]["refs"], sofa["section"], sofa["type"], sofa["net"]),
                         (["F1"], "furniture", "product", 1))
        self.assertEqual(sofa["dims"], {"w": 2200, "d": 950, "h": 850})
        self.assertEqual(line(est, "item-F9")["section"], "plumbing")
        self.assertEqual(line(est, "item-F8")["section"], "appliances")
        self.assertEqual(line(est, "el-socket")["net"], 5)        # посты обычных розеток вне мокрых помещений
        self.assertEqual(line(est, "el-socket-wet")["net"], 1)
        self.assertEqual(line(est, "el-frame-3")["net"], 1)
        self.assertEqual(line(est, "light-R1-light_ceiling")["section"], "lighting")
        self.assertEqual(line(est, "work-water_points")["net"], 2)
        self.assertEqual(line(est, "work-fin-M2")["reference"]["price"], 2021)
        self.assertIsNone(line(est, "work-fin-M1")["reference"])
        self.assertIsNone(line(est, "rough-tile_adhesive")["net"])  # расхода в пакете нет — количество пусто

    def test_pack_rounding(self):
        _, pack, est, _ = self.build()
        S.add_candidate(est, "mat-M1", {"title": "Ламинат А", "price": 2100, "price_unit": "pack",
                                        "url": "https://lemanapro.ru/p/a/?utm_source=x&erid=1&color=oak",
                                        "pack": {"size": 2.13, "unit": "m2"}}, pack)
        S.choose(est, "mat-M1", 1)
        S.refresh(est, pack)
        l = line(est, "mat-M1")
        self.assertEqual(l["buy"]["packs"], 15)                    # 30,2 ÷ 2,13 = 14,18 → 15
        self.assertEqual(l["buy"]["qty"], 31.95)
        self.assertEqual(l["sum"], 31500.0)
        self.assertEqual(l["url"], "https://lemanapro.ru/p/a/?color=oak")   # ссылка чистая
        self.assertEqual(l["store"], "lemanapro")
        self.assertEqual(l["status"], "chosen")
        # плитка: к закупке не меньше раскладки (64 шт. = 23,04 м²), упаковка 1,44 м² / 4 шт.
        S.set_price(est, "mat-M2", 1890, unit="m2", pack=pack)
        S.set_fields(est, "mat-M2", pack_info={"size": 1.44, "unit": "m2", "pieces": 4})
        S.refresh(est, pack)
        l = line(est, "mat-M2")
        self.assertEqual((l["buy"]["packs"], l["buy"]["qty"]), (16, 23.04))
        self.assertEqual(l["sum"], Q.r2(23.04 * 1890))

    def test_price_per_pack_without_pack_is_not_summed(self):
        _, pack, est, _ = self.build()
        S.set_price(est, "mat-M1", 2100, unit="pack", pack=pack)
        S.refresh(est, pack)
        l = line(est, "mat-M1")
        self.assertIsNone(l["sum"])
        self.assertEqual(l["sum_problem"], "no_pack")
        self.assertEqual(est["totals"]["total"], 0.0)

    def test_unpriced_lines_are_not_in_total(self):
        _, pack, est, _ = self.build()
        S.set_price(est, "item-F1", 50000, pack=pack)
        S.add_candidate(est, "item-F4", {"title": "Кровать Б", "price": 30000}, pack)   # кандидат без выбора
        S.refresh(est, pack)
        t = est["totals"]
        self.assertEqual(t["total"], 50000.0)
        self.assertFalse(t["complete"])
        self.assertEqual(t["unpriced"], len(est["lines"]) - 1)
        self.assertEqual(line(est, "item-F4")["status"], "candidate")
        self.assertIsNone(line(est, "item-F4")["sum"])
        md = S.report_md(est, pack)
        self.assertIn("итог неполный", md)
        self.assertIn(f"строк без цены — {t['unpriced']} из {t['lines']}", md)
        furniture = next(s for s in t["by_section"] if s["section"] == "furniture")
        self.assertEqual((furniture["sum"], furniture["priced"]), (50000.0, 1))

    def test_rebuild_keeps_choice_and_marks_stale(self):
        model, pack, est, _ = self.build()
        S.add_candidate(est, "item-F1", {"title": "Диван В", "price": 54990, "url": "https://hoff.ru/divan-v/",
                                         "dims": {"w": 2200, "d": 950, "h": 850}}, pack)
        S.choose(est, "item-F1", 1)
        S.set_price(est, "mat-M3", 700, pack=pack)
        S.set_price(est, "item-F2", 9000, pack=pack)
        S.refresh(est, pack)
        self.assertEqual(line(est, "item-F1")["status"], "chosen")
        new_model, _, _ = E.apply(model, [{"op": "resize", "id": "F1", "width": 2000},
                                          {"op": "set", "id": "R1", "fields": {"height": 2600}},
                                          {"op": "remove_item", "id": "F2"}])
        est2, changes = S.build(new_model, pack, old=est)
        sofa = line(est2, "item-F1")
        self.assertEqual((sofa["chosen"], sofa["price"], sofa["candidates"][0]["title"]), (1, 54990.0, "Диван В"))
        self.assertEqual(sofa["status"], "stale")
        self.assertEqual(sofa["stale_reasons"][0]["why"], "model")
        self.assertEqual(sofa["candidates"][0]["fit"], "differs")
        paint = line(est2, "mat-M3")
        self.assertEqual((paint["price"], paint["status"]), (700.0, "stale"))
        self.assertLess(paint["net"], 119.3)
        self.assertEqual(paint["sum"], Q.r2(paint["buy"]["qty"] * 700))      # количество пересчитано
        gone = line(est2, "item-F2")
        self.assertTrue(gone["orphan"])
        self.assertEqual(gone["status"], "stale")
        self.assertEqual(est2["totals"]["orphans"], 1)
        self.assertEqual(est2["totals"]["total"], Q.r2(54990 + paint["sum"]))  # строка без объекта в итог не входит
        self.assertEqual(line(est2, "mat-M1")["status"], "draft")            # неизменившаяся строка без данных
        kinds = {(c["id"], c["change"]) for c in changes}
        self.assertTrue({("item-F1", "stale"), ("mat-M3", "quantity"), ("item-F2", "orphan")} <= kinds)
        S.set_fields(est2, "item-F1", confirm=True)
        S.refresh(est2, pack)
        self.assertEqual(line(est2, "item-F1")["status"], "chosen")
        # повторная сборка без правок ничего не портит
        est3, changes3 = S.build(new_model, pack, old=est2)
        self.assertEqual(line(est3, "item-F1")["status"], "chosen")
        self.assertFalse([c for c in changes3 if c["change"] in ("quantity", "dims", "new")])

    def test_old_price_is_stale(self):
        _, pack, est, _ = self.build()
        max_age = pack.part("cost")["price_max_age_days"]
        old = (datetime.date.today() - datetime.timedelta(days=max_age + 1)).isoformat()
        S.set_price(est, "item-F1", 50000, date=old, pack=pack)
        S.set_price(est, "item-F4", 30000, pack=pack)
        S.refresh(est, pack)
        self.assertEqual(line(est, "item-F1")["status"], "stale")
        self.assertEqual(line(est, "item-F1")["stale_reasons"][0]["why"], "price_age")
        self.assertEqual(line(est, "item-F4")["status"], "chosen")
        self.assertEqual(est["totals"]["stale"], 1)

    def test_candidates_limit_and_dims_check(self):
        _, pack, est, _ = self.build()
        for i in range(3):
            S.add_candidate(est, "item-F4", {"title": f"Кровать {i}", "price": 1000 + i}, pack)
        with self.assertRaises(S.EstimateError):
            S.add_candidate(est, "item-F4", {"title": "Кровать 4", "price": 1}, pack)
        S.add_candidate(est, "item-F4", {"title": "Кровать 4", "price": 1}, pack, replace=2)
        self.assertEqual(line(est, "item-F4")["candidates"][1]["title"], "Кровать 4")
        cand, fit = S.add_candidate(est, "item-F1", {"title": "Диван Г", "price": 1,
                                                     "dims": {"w": 2400, "d": 950, "h": 850}}, pack)
        self.assertEqual(fit["fit"], "differs")
        self.assertEqual(fit["ops"], [{"op": "resize", "id": "F1", "width": 2400, "depth": 950, "height": 850}])
        cand, fit = S.add_candidate(est, "item-F1", {"title": "Диван Д", "price": 1,
                                                     "dims": {"w": 2210, "d": 950, "h": 850}}, pack)
        self.assertEqual(fit["fit"], "ok")
        with self.assertRaises(S.EstimateError):
            S.add_candidate(est, "item-F1", {"title": "", "price": 1}, pack)
        with self.assertRaises(S.EstimateError):
            S.add_candidate(est, "item-F1", {"title": "x", "url": "ftp://shop/x"}, pack)
        with self.assertRaises(S.EstimateError):
            S.add_candidate(est, "work-el_points", {"title": "x", "price": 1}, pack)

    def test_work_reference_is_not_in_total_until_accepted(self):
        _, pack, est, _ = self.build()
        self.assertGreater(est["totals"]["reference"]["sum"], 0)
        self.assertEqual(est["totals"]["total"], 0.0)
        S.use_reference(est, "work-fin-M2")
        S.refresh(est, pack)
        l = line(est, "work-fin-M2")
        self.assertEqual((l["price"], l["price_source"], l["status"]), (2021.0, "market_estimate", "chosen"))
        self.assertEqual(est["totals"]["total"], Q.r2(20.1 * 2021))
        with self.assertRaises(S.EstimateError):
            S.use_reference(est, "work-fin-M1")

    def test_budget_from_brief(self):
        model = load()
        pack = P.for_model(model)
        est, _ = S.build(model, pack, brief={"budget": {"min": 1000, "max": 40000, "currency": "RUB"}})
        self.assertEqual(est["totals"]["budget"]["position"], "below")
        self.assertFalse(est["totals"]["budget"]["final"])
        S.set_price(est, "item-F1", 50000, pack=pack)
        S.refresh(est, pack, {"budget": {"min": 1000, "max": 40000}})
        self.assertEqual((est["totals"]["budget"]["position"], est["totals"]["budget"]["over"]), ("above", 10000.0))
        S.refresh(est, pack, None)
        self.assertIsNone(est["totals"]["budget"])

    def test_todo_queries(self):
        model, pack, est, _ = self.build(city="Москва", stores=["hoff", "lemanapro"])
        items = {t["id"]: t for t in S.todo(est, pack)}
        sofa = items["item-F1"]
        self.assertEqual(sofa["need"], "candidates")
        self.assertEqual([q["store"] for q in sofa["queries"]], ["hoff"])
        self.assertIn("site:hoff.ru", sofa["queries"][0]["query"])
        self.assertIn("Диван", sofa["queries"][0]["query"])
        self.assertEqual(items["mat-M2"]["queries"][0]["store"], "lemanapro")
        self.assertEqual(items["rough-tile_adhesive"]["need"], "quantity")
        self.assertEqual(items["work-el_points"]["need"], "work_price")
        self.assertIn("Москва", items["work-el_points"]["queries"][0]["query"])
        tmodel, tpack, test, _ = self.build("_test")
        tq = {t["id"]: t for t in S.todo(test, tpack)}
        self.assertIn("brickville.example", tq["item-F1"]["queries"][0]["query"])

    def test_link_ops(self):
        model, pack, est, _ = self.build()
        S.set_price(est, "item-F1", 50000, pack=pack)
        S.set_price(est, "mat-M1", 900, pack=pack)
        ops = S.link_ops(est, model)
        self.assertEqual(ops, [{"op": "set", "id": "F1", "fields": {"product": "item-F1"}},
                               {"op": "set", "id": "M1", "fields": {"product": "mat-M1"}}])
        new, _, _ = E.apply(model, ops)
        self.assertEqual(M.get(new, "F1")["product"], "item-F1")
        self.assertEqual(S.link_ops(est, new), [])
        S.choose(est, "item-F1", 0)
        self.assertEqual(S.link_ops(est, new), [{"op": "set", "id": "F1", "fields": {"product": None}}])

    def test_manual_quantity_goes_stale_when_base_changes(self):
        model, pack, est, _ = self.build()
        S.set_fields(est, "rough-tile_adhesive", qty="230", qty_note="5 кг/м²")
        S.set_price(est, "rough-tile_adhesive", 450, unit="pack", pack=pack)
        S.set_fields(est, "rough-tile_adhesive", pack_info={"size": 25, "unit": "kg"})
        S.refresh(est, pack)
        l = line(est, "rough-tile_adhesive")
        self.assertEqual((l["buy"]["packs"], l["buy"]["qty"], l["sum"], l["status"]), (10, 250.0, 4500.0, "chosen"))
        new_model, _, _ = E.apply(model, [{"op": "set_material", "room": "R4", "surface": "floor", "material": "M1"}])
        est2, _ = S.build(new_model, pack, old=est)
        l = line(est2, "rough-tile_adhesive")
        self.assertEqual((l["net_override"], l["status"]), (230.0, "stale"))
        self.assertLess(l["rule"]["base"], 45.63)

    def test_new_door_goes_to_estimate(self):
        model = load()
        M.get(model, "D2")["leaf"] = "new"
        est, _ = S.build(model, P.for_model(model))
        self.assertEqual(line(est, "door-800x2100")["net"], 1)
        self.assertEqual(line(est, "work-door_install")["net"], 1)


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="remont-estimate-"))
        self.dir = self.tmp / "flat"
        shutil.copytree(FIXTURE, self.dir)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_tool(self, *args, code=0):
        res = subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(res.returncode, code, res.stdout + res.stderr)
        return res.stdout

    def use_pack(self, code):
        model = json.loads((self.dir / "apartment.json").read_text(encoding="utf-8"))
        model["meta"]["country_pack"] = code
        model["meta"]["region"] = None
        (self.dir / "apartment.json").write_text(json.dumps(model, ensure_ascii=False), encoding="utf-8")

    def test_quantities(self):
        out = self.run_tool("quantities", str(self.dir))
        self.assertIn("15.68", out)
        self.assertIn("39.27", out)
        data = json.loads(self.run_tool("quantities", str(self.dir / "apartment.json"), "--json"))
        self.assertEqual(row(data["surfaces"], "R1", "floor")["net"], 15.68)
        self.assertEqual(len(data["by_material"]), 5)

    def test_full_cycle(self):
        d = str(self.dir)
        out = self.run_tool("estimate", "build", d, "--city", "Москва", "--stores", "lemanapro,hoff")
        self.assertIn("НЕПОЛНЫЙ", out)
        self.assertTrue((self.dir / "estimate.json").exists())
        self.assertIn("site:hoff.ru", self.run_tool("estimate", "todo", d, "--section", "furniture"))
        todo = json.loads(self.run_tool("estimate", "todo", d, "--json"))
        self.assertTrue(any(t["id"] == "item-F1" for t in todo))
        cand = json.dumps({"title": "Диван В", "price": 54990, "url": "https://hoff.ru/divan-v/?utm_medium=x",
                           "dims": {"w": 2200, "d": 950, "h": 850}}, ensure_ascii=False)
        self.run_tool("estimate", "set", d, "--line", "item-F1", "--candidate", cand)
        self.run_tool("estimate", "set", d, "--line", "item-F1", "--choose", "1")
        self.run_tool("estimate", "set", d, "--line", "work-el_points", "--price", "600", "--source", "contractor")
        self.run_tool("estimate", "set", d, "--line", "nope", "--choose", "1", code=2)
        self.run_tool("estimate", "set", d, "--line", "item-F1", "--choose", "3", code=2)
        est = S.load(self.dir / "estimate.json")
        self.assertEqual(line(est, "item-F1")["url"], "https://hoff.ru/divan-v/")
        self.assertEqual(est["totals"]["total"], 54990 + 11 * 600)
        self.assertFalse(est["totals"]["complete"])
        self.run_tool("estimate", "report", d)
        md = (self.dir / "out" / "estimate.md").read_text(encoding="utf-8")
        self.assertIn("(https://hoff.ru/divan-v/)", md)
        self.assertIn("итог неполный", md)
        self.assertIn("Наличие товаров не проверялось", md)
        self.run_tool("estimate", "report", d, "--format", "html")
        self.assertIn("<table>", (self.dir / "out" / "estimate.html").read_text(encoding="utf-8"))
        self.run_tool("estimate", "link", d)
        model = M.load(self.dir / "apartment.json")
        self.assertEqual(M.get(model, "F1")["product"], "item-F1")
        self.assertEqual(model["meta"]["revision"], 2)
        # правка модели → повторная сборка: выбор сохранён, строка помечена
        self.run_tool("edit", d, "--ops", json.dumps([{"op": "resize", "id": "F1", "width": 2000}]))
        self.run_tool("estimate", "report", d, code=1)      # модель новее сметы
        out = self.run_tool("estimate", "build", d)
        self.assertIn("item-F1: нужно перепроверить", out)
        est = S.load(self.dir / "estimate.json")
        self.assertEqual((line(est, "item-F1")["status"], line(est, "item-F1")["chosen"]), ("stale", 1))
        self.assertEqual(est["city"], "Москва")
        self.run_tool("estimate", "set", d, "--line", "item-F1", "--confirm")
        self.assertEqual(line(S.load(self.dir / "estimate.json"), "item-F1")["status"], "chosen")

    def test_test_pack_cycle(self):
        self.use_pack("_test")
        d = str(self.dir)
        self.run_tool("quantities", d)
        self.run_tool("estimate", "build", d, "--stores", "brickville")
        self.assertIn("brickville.example", self.run_tool("estimate", "todo", d))
        self.run_tool("estimate", "set", d, "--line", "item-F1", "--price", "120")
        self.run_tool("estimate", "report", d, "--format", "md")
        md = (self.dir / "out" / "estimate.md").read_text(encoding="utf-8")
        self.assertIn("# Estimate", md)
        self.assertIn("Incomplete total", md)

    def test_commands_without_estimate(self):
        self.run_tool("estimate", "todo", str(self.dir), code=2)
        self.run_tool("estimate", "report", str(self.dir), code=2)
        self.run_tool("estimate", code=2)


if __name__ == "__main__":
    unittest.main()
