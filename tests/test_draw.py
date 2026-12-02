"""Тесты отрисовки листов и сборки альбома."""
import contextlib
import copy
import io
import json
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

import remont as remont_pkg  # noqa: E402
from remont import album as A  # noqa: E402
from remont import draw as D  # noqa: E402
from remont import edit as E  # noqa: E402
from remont import model as M  # noqa: E402
from remont import pack as P  # noqa: E402

FIXTURE = ROOT / "fixtures" / "demo-flat"
SVG = "{http://www.w3.org/2000/svg}"


def load(pack="ru"):
    model = M.load(FIXTURE / "apartment.json")
    if pack != "ru":
        model["meta"]["country_pack"] = pack
        model["meta"]["region"] = None
    return model


def data_ids(svg):
    return {el.get("data-id") for el in ET.fromstring(svg).iter() if el.get("data-id")}


def run_cli(*argv):
    import importlib.util
    spec = importlib.util.spec_from_file_location("remont_cli", ROOT / "core" / "remont.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli.main(list(argv))
    return code, buf.getvalue()


class SheetsTest(unittest.TestCase):
    def test_all_sheets_build_with_both_packs(self):
        for code in ("ru", "_test"):
            model = load(code)
            pack = P.for_model(model)
            self.assertTrue(pack.part("docs"), code)
            sheets = D.available(model, pack)
            self.assertEqual({s["kind"] for s in sheets}, set(D.PLAN_KINDS))
            for sheet in sheets:
                if sheet["skip"]:
                    continue
                with self.subTest(pack=code, sheet=sheet["kind"]):
                    result = D.render(model, pack, sheet["kind"], number=2, total=14)
                    root = ET.fromstring(result["svg"])
                    self.assertEqual(root.tag, SVG + "svg")
                    self.assertIn(sheet["title"], result["svg"])
                    self.assertGreater(result["scale"], 0)

    def test_paper_and_order_come_from_pack(self):
        ru, test = P.Pack("ru"), P.Pack("_test")
        svg_ru = D.render(load("ru"), ru, "furniture")["svg"]
        svg_test = D.render(load("_test"), test, "furniture")["svg"]
        self.assertEqual(ET.fromstring(svg_ru).get("viewBox"), "0 0 420 297")
        self.assertEqual(ET.fromstring(svg_test).get("viewBox"), "0 0 279.4 215.9")
        self.assertIn("План расстановки мебели", svg_ru)
        self.assertIn("Furniture plan", svg_test)
        self.assertNotIn("План", svg_test)
        order_ru = [s["kind"] for s in D.available(load("ru"), ru)]
        order_test = [s["kind"] for s in D.available(load("_test"), test)]
        self.assertEqual(order_ru[0], "survey")
        self.assertEqual(order_test[0], "furniture")
        self.assertEqual(D.resolve(load("ru"), ru, "МБ"), "furniture")
        self.assertEqual(D.resolve(load("_test"), test, "i-1"), "furniture")

    def test_pack_without_docs_does_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bare").mkdir()
            (root / "bare" / "manifest.json").write_text('{"code": "bare", "paper": "A4"}', encoding="utf-8")
            pack = P.Pack("bare", root=root)
            model = load("ru")
            for sheet in D.available(model, pack):
                if not sheet["skip"]:
                    ET.fromstring(D.render(model, pack, sheet["kind"])["svg"])

    def test_objects_have_data_id(self):
        model = load()
        pack = P.for_model(model)
        ids = data_ids(D.render(model, pack, "furniture")["svg"])
        for it in model["items"]:
            self.assertIn(it["id"], ids)
        for section in ("walls", "openings", "rooms", "fixed"):
            for obj in model[section]:
                self.assertIn(obj["id"], ids, section)
        root = ET.fromstring(D.render(model, pack, "furniture")["svg"])
        labels = {el.get("data-id"): "".join(t.text or "" for t in el.iter(SVG + "text"))
                  for el in root.iter(SVG + "g") if "item" in (el.get("class") or "")}
        self.assertEqual(labels["F4"], "F4")
        sockets = data_ids(D.render(model, pack, "sockets")["svg"])
        self.assertIn("E3", sockets)
        self.assertNotIn("E1", sockets)
        self.assertIn("E1", data_ids(D.render(model, pack, "lighting")["svg"]))
        self.assertIn("E10", data_ids(D.render(model, pack, "plumbing")["svg"]))

    def test_survey_has_dimensions(self):
        model = load()
        svg = D.render(model, P.for_model(model), "survey")["svg"]
        texts = [t.text for t in ET.fromstring(svg).iter(SVG + "text")]
        for value in ("4750", "3300", "1800", "1350", "2700".join(("H=", ""))):
            self.assertIn(value, texts, value)

    def test_door_hinge_side(self):
        model = load()
        self.assertEqual(D.door_hinge_side(model, M.get(model, "D2")), "right")
        self.assertEqual(D.door_hinge_side(model, M.get(model, "D3")), "left")
        rows = D.doors_rows(model, P.for_model(model))
        self.assertEqual([r["id"] for r in rows], ["D1", "D2", "D3", "D4", "D5"])

    def test_conditional_sheets(self):
        model = load()
        pack = P.for_model(model)
        skipped = {s["kind"] for s in D.available(model, pack) if s["skip"]}
        self.assertEqual(skipped, {"demolition", "construction", "floor_heating"})
        for s in D.available(model, pack):
            if s["skip"]:
                self.assertTrue(s["conditional"])
        edited, _, _ = E.apply(model, [{"op": "remove_wall", "id": "W7"}])
        skipped = {s["kind"] for s in D.available(edited, pack) if s["skip"]}
        self.assertEqual(skipped, {"construction", "floor_heating"})
        svg = D.render(edited, pack, "demolition")["svg"]
        ET.fromstring(svg)
        self.assertIn("W7", data_ids(svg))
        self.assertIn("2350", [t.text for t in ET.fromstring(svg).iter(SVG + "text")])
        self.assertNotIn("W7", data_ids(D.render(edited, pack, "furniture")["svg"]))
        self.assertIn("W7", data_ids(D.render(edited, pack, "survey")["svg"]))

        edited, _, _ = E.apply(edited, [
            {"op": "add_wall", "wall": {"a": [3000, 3500], "b": [3000, 4700], "t": 100, "material": "gypsum_block"}},
            {"op": "set", "id": "R5", "fields": {"floor_heating": {
                "polygon": [[6900, 4300], [8200, 4300], [8200, 5150], [6900, 5150]], "source": "electric"}}},
        ])
        self.assertEqual([s["kind"] for s in D.available(edited, pack) if s["skip"]], [])
        new_id = next(w["id"] for w in edited["walls"] if w.get("status") == "new")
        svg = D.render(edited, pack, "construction")["svg"]
        self.assertIn(new_id, data_ids(svg))
        self.assertIn("1150", [t.text for t in ET.fromstring(svg).iter(SVG + "text")])
        self.assertNotIn(new_id, data_ids(D.render(edited, pack, "survey")["svg"]))
        ET.fromstring(D.render(edited, pack, "floor_heating")["svg"])
        self.assertEqual(model["meta"]["revision"] + 2, edited["meta"]["revision"])


class AlbumTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.project = self.tmp / "flat"
        shutil.copytree(FIXTURE, self.project)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def build(self, pack="ru"):
        model = M.load(self.project / "apartment.json")
        if pack != "ru":
            model["meta"]["country_pack"] = pack
            model["meta"]["region"] = None
            M.save(model, self.project / "apartment.json")
        out = self.project / "out"
        comp = A.build(model, P.for_model(model), out / "album.html", sheets_dir=out / "sheets",
                       registry_dir=out, project=self.project)
        return model, comp

    def check_html(self, comp, paper_css):
        text = (self.project / "out" / "album.html").read_text(encoding="utf-8")
        self.assertIn("@page", text)
        self.assertIn(paper_css, text)
        self.assertNotIn("<script", text)
        self.assertNotIn("http://", text.replace("http://www.w3.org/2000/svg", ""))
        self.assertNotIn("https://", text)
        self.assertEqual(text.count('<section class="page"'), comp["pages"])
        body = text[text.index("<body>"):text.index("</html>")]
        ET.fromstring(body)
        return text

    def test_album_builds_ru(self):
        model, comp = self.build()
        text = self.check_html(comp, "size: 420mm 297mm")
        kinds = [s["kind"] for s in comp["sheets"]]
        self.assertEqual(kinds[0], "cover")
        self.assertEqual([s["number"] for s in comp["sheets"]], list(range(1, len(kinds) + 1)))
        for kind in ("survey", "furniture", "doors", "plumbing", "sockets", "lighting", "switches", "floors",
                     "ceilings", "wall_finish", "t_rooms", "t_doors"):
            self.assertIn(kind, kinds)
        self.assertEqual({s["kind"] for s in comp["skipped"]} & set(D.CONDITIONAL), set(D.CONDITIONAL))
        self.assertIn(P.Pack("ru").part("manifest")["disclaimer"].split(".")[0][:40], text)
        self.assertIn("Состав альбома", text)
        self.assertIn("Экспликация помещений", text)
        self.assertIn("15,68", text)
        total = sum(M.room_area_m2(r) for r in model["rooms"])
        self.assertIn(D.Docs(P.Pack("ru")).num(total), text)
        for kind in kinds:
            if kind in D.PLAN_KINDS:
                self.assertTrue((self.project / "out" / "sheets" / f"{kind}.svg").exists(), kind)
        reg = json.loads((self.project / "out" / "album.json").read_text(encoding="utf-8"))
        self.assertEqual(reg["album"]["revision"], model["meta"]["revision"])
        self.assertEqual(len(reg["album"]["sheets"]), len(kinds))
        if comp["finishes"][2] is None:
            self.assertIn("t_finishes", kinds)
            self.assertIn("Ламинат", text)

    def test_album_builds_test_pack(self):
        model, comp = self.build("_test")
        text = self.check_html(comp, "size: 279.4mm 215.9mm")
        self.assertEqual([s["kind"] for s in comp["sheets"]][:2], ["cover", "furniture"])
        self.assertIn("Index of drawings", text)
        self.assertIn("Test pack.", text)
        self.assertNotIn("Примечания", text)
        self.assertNotIn("Условные обозначения", text)

    def test_album_without_quantities(self):
        with mock.patch.dict(sys.modules, {"remont.quantities": None}), \
                mock.patch.object(remont_pkg, "quantities", None, create=True):
            model, comp = self.build()
        self.check_html(comp, "@page")
        self.assertNotIn("t_finishes", [s["kind"] for s in comp["sheets"]])
        reason = next(s["reason"] for s in comp["skipped"] if s["kind"] == "t_finishes")
        self.assertIn("quantities", reason)
        text = (self.project / "out" / "album.html").read_text(encoding="utf-8")
        self.assertIn(D.Docs(P.Pack("ru")).t("text.no_quantities"), text.replace("\n", " "))

    def test_album_survives_broken_quantities(self):
        from remont import quantities as Q
        with mock.patch.object(Q, "surfaces", side_effect=RuntimeError("boom")):
            model, comp = self.build()
        self.assertNotIn("t_finishes", [s["kind"] for s in comp["sheets"]])

    def test_stale_after_edit(self):
        model, comp = self.build()
        pack = P.for_model(model)
        out = self.project / "out"
        st = A.status(out, model, pack)
        self.assertEqual((st["state"], st["album"]), ("fresh", "fresh"))
        edited, _, _ = E.apply(model, [{"op": "move", "id": "F4", "dx": -100, "dy": 0}])
        st = A.status(out, edited, pack)
        self.assertEqual((st["state"], st["album"]), ("stale", "stale"))
        self.assertIn("furniture", st["stale"])
        edited, _, _ = E.apply(edited, [{"op": "remove_wall", "id": "W7"}])
        self.assertIn("demolition", A.status(out, edited, pack)["absent"])
        self.assertEqual(A.status(self.tmp / "nowhere", model, pack)["state"], "missing")

    def test_long_item_table_goes_to_own_sheet(self):
        model = M.load(self.project / "apartment.json")
        for i in range(60):
            item = copy.deepcopy(model["items"][2])
            item["id"] = f"F{100 + i}"
            model["items"].append(item)
        comp = A.render_all(model, P.for_model(model))
        self.assertIn("t_items", [s["kind"] for s in comp["sheets"]])
        for sheet in comp["sheets"]:
            for svg in sheet["pages"]:
                ET.fromstring(svg)

    def test_cli(self):
        code, text = run_cli("draw", str(self.project), "--list")
        self.assertEqual(code, 0)
        self.assertIn("survey", text)
        self.assertIn("пропущен", text)
        code, text = run_cli("draw", str(self.project), "--sheet", "МБ")
        self.assertEqual(code, 0, text)
        self.assertTrue((self.project / "out" / "sheets" / "furniture.svg").exists())
        self.assertFalse((self.project / "out" / "sheets" / "survey.svg").exists())
        code, text = run_cli("draw", str(self.project), "--sheet", "demolition")
        self.assertEqual(code, 2)
        code, text = run_cli("draw", str(self.project))
        self.assertEqual(code, 0, text)
        self.assertTrue((self.project / "out" / "sheets" / "survey.svg").exists())
        code, text = run_cli("album", str(self.project), "--status")
        self.assertEqual(code, 1)
        code, text = run_cli("album", str(self.project))
        self.assertEqual(code, 0, text)
        self.assertTrue((self.project / "out" / "album.html").exists())
        code, text = run_cli("album", str(self.project), "--status")
        self.assertEqual(code, 0, text)
        code, _ = run_cli("edit", str(self.project), "--ops", '{"op": "move", "id": "F4", "dx": -100, "dy": 0}')
        self.assertEqual(code, 0)
        code, text = run_cli("album", str(self.project), "--status")
        self.assertEqual(code, 1)
        self.assertIn("устарел", text)
        other = self.tmp / "elsewhere"
        code, text = run_cli("draw", str(self.project), "--sheet", "survey", "--out", str(other))
        self.assertEqual(code, 0, text)
        self.assertTrue((other / "survey.svg").exists())


if __name__ == "__main__":
    unittest.main()
