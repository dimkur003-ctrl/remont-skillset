"""Тесты ядра: модель, проверка схемы, операции правки, пакеты."""
import copy
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

from remont import edit as E  # noqa: E402
from remont import model as M  # noqa: E402
from remont import pack as P  # noqa: E402
from remont import validate as V  # noqa: E402

FIXTURE = ROOT / "fixtures" / "demo-flat"


def load():
    return M.load(FIXTURE / "apartment.json")


class ModelTest(unittest.TestCase):
    def test_fixture_is_valid(self):
        issues = V.validate(load())
        self.assertFalse(V.has_errors(issues), issues)

    def test_areas(self):
        model = load()
        living = M.get(model, "R1")
        self.assertAlmostEqual(M.room_area_m2(living), 15.68, places=2)
        self.assertAlmostEqual(M.poly_perimeter(living["polygon"]), 2 * (4750 + 3300))

    def test_room_at_and_opening_span(self):
        model = load()
        self.assertEqual(M.room_at(model, (7000, 1000))["id"], "R2")
        self.assertIsNone(M.room_at(model, (-500, -500)))
        (x1, y1), (x2, y2) = M.opening_span(model, M.get(model, "D1"))
        self.assertEqual((round(x1), round(x2), round(y1)), (4900, 4000, 6000))

    def test_door_swing_and_front_zone(self):
        model = load()
        swing = M.door_swing_rect(model, M.get(model, "D2"))
        self.assertEqual(swing, [3400, 2700, 800, 800])
        self.assertIsNone(M.door_swing_rect(model, M.get(model, "D1")))
        zone = M.front_zone(M.get(model, "F9"), 600)
        self.assertEqual(zone, [8250, 4600, 380, 600])

    def test_rect_helpers(self):
        self.assertTrue(M.rects_overlap([0, 0, 100, 100], [50, 50, 100, 100]))
        self.assertFalse(M.rects_overlap([0, 0, 100, 100], [100, 0, 100, 100]))
        self.assertEqual(M.rect_gap([0, 0, 100, 100], [300, 0, 100, 100]), 200)


class ValidateTest(unittest.TestCase):
    def test_detects_problems(self):
        model = load()
        M.get(model, "F1")["rect"] = [-900, 1200, 950, 2200]
        M.get(model, "D2")["offset"] = 99999
        M.get(model, "E1")["room"] = "R99"
        model["items"].append(copy.deepcopy(model["items"][0]))
        codes = {i["code"] for i in V.validate(model)}
        for code in ("item.outside", "opening.outside", "point.room", "id.duplicate"):
            self.assertIn(code, codes)

    def test_variant_must_keep_fixed_layer(self):
        base = load()
        variant = load()
        M.get(variant, "W6")["b"] = [5000, 3000]
        M.get(variant, "X1")["at"] = [8000, 5750]
        codes = [i["code"] for i in V.validate(variant, base)]
        self.assertEqual(codes.count("base.changed"), 2)


class EditTest(unittest.TestCase):
    def test_move_to_wall_and_rotate(self):
        new, _, _ = E.apply(load(), [{"op": "move_to_wall", "id": "F4", "wall": "W2", "along": 800}])
        bed = M.get(new, "F4")
        self.assertEqual(bed["rect"], [6800, 800, 2100, 1600])
        self.assertEqual(bed["front"], "W")
        self.assertEqual(new["meta"]["revision"], 2)

    def test_rejects_bearing_wall_and_out_of_room(self):
        with self.assertRaises(E.EditError):
            E.apply(load(), [{"op": "remove_wall", "id": "W6"}])
        with self.assertRaises(E.EditError):
            E.apply(load(), [{"op": "move", "id": "F1", "dx": -500}])
        with self.assertRaises(E.EditError):
            E.apply(load(), [{"op": "move_opening", "id": "N1", "offset": 100}])

    def test_batch_is_atomic(self):
        model = load()
        with self.assertRaises(E.EditError):
            E.apply(model, [{"op": "move", "id": "F6", "dx": 50}, {"op": "move", "id": "F1", "dx": -500}])
        self.assertEqual(M.get(model, "F6")["rect"][0], 7700)

    def test_merge_rooms(self):
        ops = [{"op": "remove_wall", "id": "W7"},
               {"op": "remove_room", "id": "R4", "move_to": "R3"},
               {"op": "set_room", "room": {"id": "R3", "role": "kitchen_living",
                                           "polygon": [[150, 3550], [6150, 3550], [6150, 5900], [150, 5900]]}}]
        new, _, issues = E.apply(load(), ops)
        self.assertFalse(V.has_errors(issues))
        self.assertEqual(M.get(new, "W7")["status"], "demolish")
        self.assertEqual(M.get(new, "D4")["status"], "demolish")
        self.assertEqual(M.get(new, "F7")["room"], "R3")
        self.assertNotIn("doc_area_m2", M.get(new, "R3"))

    def test_add_remove_and_artifacts_go_stale(self):
        model = load()
        model["artifacts"] = [{"id": "sheet", "path": "out/x.svg", "revision": 1, "status": "fresh"}]
        new, _, _ = E.apply(model, [
            {"op": "add_item", "item": {"kind": "armchair", "name": "Кресло", "rect": [3900, 300, 800, 800], "front": "S"}},
            {"op": "add_point", "point": {"kind": "socket", "at": [4890, 800], "z": 300, "wall": "W6"}},
            {"op": "waive", "rule": "X-1", "id": "F1", "reason": "так удобнее"},
            {"op": "decide", "text": "Кресло у окна", "quote": "хочу читать у окна"}])
        self.assertEqual(new["artifacts"][0]["status"], "stale")
        self.assertEqual(M.get(new, "F14")["room"], "R1")
        self.assertEqual(M.get(new, "E18")["room"], "R1")
        self.assertIn("X-1:F1", new["waivers"])
        self.assertEqual(new["decisions"][0]["id"], "DEC-001")
        M.get(new, "F1")["status"] = "existing"  # вещь, которая стояла до ремонта
        newer, _, _ = E.apply(new, [{"op": "remove_item", "id": "F14"}, {"op": "remove_item", "id": "F1"}])
        self.assertIsNone(M.get(newer, "F14"))
        self.assertEqual(M.get(newer, "F1")["status"], "remove")


class PackTest(unittest.TestCase):
    def test_packs_load_and_differ(self):
        ru, test = P.Pack("ru", "ru-MOW"), P.Pack("_test")
        self.assertEqual(ru.term("roles", "kitchen"), "Кухня")
        self.assertNotEqual(test.term("roles", "kitchen"), "Кухня")
        self.assertEqual(ru.part("no_such_part"), {})
        self.assertIn("ru", P.available())

    def test_region_overlay_merges_by_id(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "xx" / "regions" / "xx-1").mkdir(parents=True)
            (tmp / "xx" / "rules.json").write_text('{"rules":[{"id":"A","min":1},{"id":"B","min":2}]}', encoding="utf-8")
            (tmp / "xx" / "regions" / "xx-1" / "rules.json").write_text('{"rules":[{"id":"B","min":9},{"id":"C","min":3}]}', encoding="utf-8")
            rules = P.Pack("xx", "xx-1", root=tmp).part("rules")["rules"]
            self.assertEqual([(r["id"], r["min"]) for r in rules], [("A", 1), ("B", 9), ("C", 3)])
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
