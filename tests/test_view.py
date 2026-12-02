"""Тесты визуализации: 3D-вид одним HTML-файлом и пакет для рендера."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

from remont import edit as E  # noqa: E402
from remont import model as M  # noqa: E402
from remont import pack as P  # noqa: E402
from remont import render as R  # noqa: E402
from remont import view3d as V3  # noqa: E402

FIXTURE = ROOT / "fixtures" / "demo-flat"
TOOL = ROOT / "core" / "remont.py"
SVG = "{http://www.w3.org/2000/svg}"


def project_copy(pack_code=None) -> Path:
    """Копия тестовой квартиры во временной папке; при необходимости с другим пакетом."""
    tmp = Path(tempfile.mkdtemp(prefix="remont-view-")) / "flat"
    shutil.copytree(FIXTURE, tmp)
    if pack_code:
        path = tmp / "apartment.json"
        model = json.loads(path.read_text(encoding="utf-8"))
        model["meta"]["country_pack"] = pack_code
        model["meta"]["region"] = None
        path.write_text(json.dumps(model, ensure_ascii=False, indent=1), encoding="utf-8")
        project = json.loads((tmp / "project.json").read_text(encoding="utf-8"))
        project["pack"], project["region"] = pack_code, None
        (tmp / "project.json").write_text(json.dumps(project, ensure_ascii=False, indent=1), encoding="utf-8")
    return tmp


def run(*args):
    return subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True, text=True)


class TempProjects(unittest.TestCase):
    def setUp(self):
        self._dirs = []

    def tearDown(self):
        for path in self._dirs:
            shutil.rmtree(path.parent, ignore_errors=True)

    def project(self, pack_code=None) -> Path:
        path = project_copy(pack_code)
        self._dirs.append(path)
        return path


class View3dTest(TempProjects):
    def build(self, pack_code):
        project = self.project(pack_code)
        model = M.load(project / "apartment.json")
        info = V3.write(model, P.for_model(model), project / "out" / "view3d.html")
        page = (project / "out" / "view3d.html").read_text(encoding="utf-8")
        return model, info, page

    def test_builds_for_both_packs(self):
        for code in ("ru", "_test"):
            with self.subTest(pack=code):
                model, info, page = self.build(code)
                self.assertTrue(page.startswith("<!DOCTYPE html>"))
                self.assertEqual(info["items"], len(M.active(model["items"])))
                self.assertEqual(info["rooms"], len(model["rooms"]))
                self.assertTrue(info["has_ui"])
                self.assertEqual(info["skipped"], [])
                self.assertLess(info["bytes"], 400_000)

    def test_no_external_resources(self):
        for code in ("ru", "_test"):
            with self.subTest(pack=code):
                _, _, page = self.build(code)
                self.assertNotIn("http://", page)
                self.assertNotIn("https://", page)
                self.assertNotIn("//cdn", page)
                self.assertIsNone(re.search(r"\bsrc\s*=", page), "в странице не должно быть подгружаемых ресурсов")
                self.assertIsNone(re.search(r"<link\b", page))
                self.assertIsNone(re.search(r"@import|url\(", page))
                self.assertIsNone(re.search(r"\bfetch\(|XMLHttpRequest|WebSocket|importScripts", page))

    def test_embedded_scene_has_all_active_items(self):
        for code in ("ru", "_test"):
            with self.subTest(pack=code):
                model, _, page = self.build(code)
                scene = V3.extract_scene(page)
                want = {i["id"]: i for i in M.active(model["items"])}
                got = {i["id"]: i for i in scene["items"]}
                self.assertEqual(set(got), set(want))
                for item_id, item in want.items():
                    self.assertEqual(got[item_id]["rect"], item["rect"])
                    self.assertEqual(got[item_id]["front"], item["front"])
                    self.assertEqual(got[item_id]["z"], item["z"])
                self.assertEqual({r["id"] for r in scene["rooms"]}, {r["id"] for r in model["rooms"]})
                self.assertEqual(scene["meta"]["revision"], model["meta"]["revision"])
                self.assertTrue(all(r["tris"] and r["views"] for r in scene["rooms"]))

    def test_texts_colors_and_snap_come_from_pack(self):
        _, _, ru = self.build("ru")
        _, _, en = self.build("_test")
        ru, en = V3.extract_scene(ru), V3.extract_scene(en)
        self.assertEqual(ru["ui"]["view_top"], "Сверху")
        self.assertEqual(en["ui"]["view_top"], "Top")
        self.assertNotEqual(ru["snap"], en["snap"])
        self.assertEqual(ru["unit"]["code"], "cm")
        self.assertEqual(en["unit"]["code"], "in")
        bed = lambda scene: next(i for i in scene["items"] if i["kind"] == "bed")  # noqa: E731
        self.assertNotEqual(bed(ru)["color"], bed(en)["color"])
        self.assertEqual(bed(ru)["kind_name"], "Кровать")
        self.assertEqual(bed(en)["kind_name"], "Bed")
        self.assertEqual(bed(ru)["shape"], "bed")

    def test_walls_have_openings_cut_and_demolished_hidden(self):
        project = self.project()
        model = M.load(project / "apartment.json")
        M.get(model, "W8")["status"] = "demolish"
        M.get(model, "W7")["status"] = "new"
        walls, skipped = V3.wall_parts(model)
        by_id = {w["id"]: w for w in walls}
        self.assertNotIn("W8", by_id)
        self.assertTrue(by_id["W7"]["new"])
        self.assertEqual(skipped, [])
        w1 = by_id["W1"]  # два окна: стекло и куски стены под и над каждым
        self.assertEqual(len(w1["glass"]), 2)
        sill = [b for b in w1["boxes"] if b[2] == 0 and b[5] == 800]
        head = [b for b in w1["boxes"] if b[2] == 2200 and b[5] == 2700]
        self.assertEqual((len(sill), len(head)), (2, 2))
        self.assertEqual((sill[0][0], sill[0][3]), (1500, 3300))
        w5 = by_id["W5"]  # две двери: над каждой перемычка, под ними пусто
        self.assertEqual(len(w5["glass"]), 0)
        self.assertFalse(any(b[2] == 0 and b[0] < 3800 < b[3] for b in w5["boxes"]))
        self.assertTrue(any(b[2] == 2100 and b[0] == 3400 and b[3] == 4200 for b in w5["boxes"]))

    def test_triangulation_keeps_area(self):
        poly = [[0, 0], [4000, 0], [4000, 2000], [2000, 2000], [2000, 5000], [0, 5000]]
        tris = V3.triangulate(poly)
        area = sum(M.poly_area(t) for t in tris)
        self.assertAlmostEqual(area, M.poly_area(poly))

    def test_links_are_scrubbed_from_scene(self):
        project = self.project()
        model = M.load(project / "apartment.json")
        M.get(model, "F1")["product"] = {"name": "Диван https://example.com/sofa", "url": "https://example.com/sofa"}
        page = V3.build_html(model, P.for_model(model))
        self.assertNotIn("https://", page)
        self.assertNotIn("http://", page)

    def test_works_without_render_part(self):
        project = self.project()
        model = M.load(project / "apartment.json")
        empty_root = project.parent / "packs"
        (empty_root / "bare").mkdir(parents=True)
        (empty_root / "bare" / "manifest.json").write_text('{"code": "bare"}', encoding="utf-8")
        bare = P.Pack("bare", root=empty_root)
        scene = V3.extract_scene(V3.build_html(model, bare))
        self.assertEqual(len(scene["items"]), len(M.active(model["items"])))
        self.assertEqual(scene["ui"], {})
        info = R.build(model, bare, "R1", project / "out" / "render" / "bare", project=project)
        self.assertIn("F1", (Path(info["dir"]) / "prompt.md").read_text(encoding="utf-8"))

    def test_command_writes_default_file(self):
        project = self.project()
        result = run("view3d", project)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((project / "out" / "view3d.html").exists())
        self.assertEqual(M.load(project / "apartment.json")["meta"]["revision"], 1, "просмотрщик модель не меняет")


class PatchTest(TempProjects):
    def test_viewer_patch_format_applies_with_edit(self):
        """Операции в том виде, в каком их отдаёт просмотрщик, принимает команда edit."""
        project = self.project()
        patch = [{"op": "rotate", "id": "F3", "front": "E"},
                 {"op": "move", "id": "F3", "x": 3250, "y": 1350},
                 {"op": "move", "id": "F4", "x": 7050, "y": 1100}]
        (project / "patch.json").write_text(json.dumps(patch, indent=1) + "\n", encoding="utf-8")
        result = run("edit", project, "--ops-file", project / "patch.json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        model = M.load(project / "apartment.json")
        self.assertEqual(M.get(model, "F3")["rect"], [3250, 1350, 800, 1400])
        self.assertEqual(M.get(model, "F3")["front"], "E")
        self.assertEqual(M.get(model, "F4")["rect"], [7050, 1100, 1600, 2100])
        self.assertEqual(model["meta"]["revision"], 2)

    def test_patch_outside_room_is_rejected(self):
        model = M.load(FIXTURE / "apartment.json")
        with self.assertRaises(E.EditError):
            E.apply(model, [{"op": "move", "id": "F6", "x": 8700, "y": 150}])


class RenderPackTest(TempProjects):
    def test_pack_has_all_files_for_both_packs(self):
        for code in ("ru", "_test"):
            with self.subTest(pack=code):
                project = self.project(code)
                model = M.load(project / "apartment.json")
                for room in model["rooms"]:
                    out = R.next_dir(project, room["id"])
                    info = R.build(model, P.for_model(model), room["id"], out, project=project)
                    self.assertEqual(Path(info["dir"]), project / "out" / "render" / f"{room['id']}-1")
                    for name in R.FILES:
                        path = out / name
                        self.assertTrue(path.exists(), name)
                        self.assertGreater(path.stat().st_size, 0, name)

    def test_scene_svg_is_xml_with_item_boxes(self):
        project = self.project()
        model = M.load(project / "apartment.json")
        for room in model["rooms"]:
            for view in ("NW", "SE", None):
                with self.subTest(room=room["id"], view=view):
                    out = project / "out" / "render" / f"{room['id']}-{view}"
                    R.build(model, P.for_model(model), room["id"], out, project=project, spec=view)
                    root = ET.parse(out / "scene.svg").getroot()
                    self.assertEqual(root.tag, f"{SVG}svg")
                    self.assertGreater(len(root.findall(f".//{SVG}polygon")), 3)
                    cam = json.loads((out / "camera.json").read_text(encoding="utf-8"))
                    self.assertEqual(root.get("width"), str(cam["image"]["width"]))
        out = project / "out" / "render" / "R2-SE"
        ids = {g.get("id") for g in ET.parse(out / "scene.svg").getroot().findall(f"{SVG}g")}
        self.assertTrue({"F4", "F5"} <= ids, ids)

    def test_prompt_mentions_every_item_of_room(self):
        for code in ("ru", "_test"):
            project = self.project(code)
            model = M.load(project / "apartment.json")
            for room in model["rooms"]:
                with self.subTest(pack=code, room=room["id"]):
                    out = project / "out" / "render" / f"{room['id']}-p"
                    R.build(model, P.for_model(model), room["id"], out, project=project)
                    text = (out / "prompt.md").read_text(encoding="utf-8")
                    for item in M.items_in(model, room["id"]):
                        self.assertRegex(text, rf"\b{item['id']}\b")
                        self.assertIn(item["name"], text)
                    self.assertNotIn("{", text, "в тексте не должно остаться незаполненных шаблонов")

    def test_prompt_facts(self):
        project = self.project()
        model = M.load(project / "apartment.json")
        (project / "brief.json").write_text(json.dumps(
            {"slots": {"style_note": {"kind": "note", "status": "answered", "answer": "скандинавский, светлое дерево",
                                      "quote": "хочу как в Икее, но теплее"},
                       "sleep": {"kind": "core", "status": "open", "answer": None, "quote": ""}},
             "requirements": [{"id": "REQ-02", "need": "В гостиной без открытых полок", "room": "R1", "status": "open"},
                              {"id": "REQ-03", "need": "Ванна обязательна", "room": "R5", "status": "open"}]},
            ensure_ascii=False), encoding="utf-8")
        out = project / "out" / "render" / "R1-facts"
        info = R.build(model, P.for_model(model), "R1", out, project=project, spec="S")
        text = (out / "prompt.md").read_text(encoding="utf-8")
        self.assertEqual(info["view"], "S")
        self.assertIn("## English", text)
        self.assertIn("## Русский", text)
        self.assertIn("475 × 330", text)               # размеры помещения в сантиметрах
        self.assertIn("Стена напротив камеры: длина 475 см; окно N1 шириной 180 см", text)
        self.assertIn("Стена слева: длина 330 см, глухая", text)
        self.assertIn("дверь D2", text)
        self.assertIn("Ламинат", text)
        self.assertIn("скандинавский, светлое дерево", text)
        self.assertIn("REQ-02: В гостиной без открытых полок", text)
        self.assertNotIn("REQ-03", text)
        self.assertIn("Не добавляй мебель", text)
        self.assertIn("do not move, add or remove walls", text)
        self.assertRegex(text, r"F1 — sofa .*220 × 95 cm footprint, 85 cm tall; on the left of the frame")
        readme = (out / "README.md").read_text(encoding="utf-8")
        self.assertIn("иллюстрация", readme)
        self.assertIn("ревизии 1", readme)

    def test_camera_and_views(self):
        project = self.project()
        model = M.load(project / "apartment.json")
        room = M.get(model, "R1")
        pack = P.for_model(model)
        keys = [v["key"] for v in R.room_views(model, room, pack)]
        self.assertEqual(keys[0], "D2")
        for key in ("NW", "NE", "SE", "SW", "N1", "N", "E", "S", "W", "C"):
            self.assertIn(key, keys)
        for vp in R.room_views(model, room, pack):
            self.assertTrue(M.point_in_poly(vp["pos"], room["polygon"]), vp)
        cam = R.camera(model, room, R.pick_view(model, room, pack, "S"), pack)
        self.assertEqual(cam["azimuth_deg"], 0)
        self.assertLess(cam["direction"][1], 0)          # смотрит к верху плана
        self.assertEqual(cam["model"]["sha"], M.sha(model))
        custom = R.pick_view(model, room, pack, "90")
        self.assertEqual((custom["kind"], custom["az"]), ("custom", 90.0))
        with self.assertRaises(KeyError):
            R.pick_view(model, room, pack, "нет такого")

    def test_products_from_item_and_estimate(self):
        project = self.project()
        path = project / "apartment.json"
        model = json.loads(path.read_text(encoding="utf-8"))
        for item in model["items"]:
            if item["id"] == "F1":
                item["product"] = {"name": "Диван Тест 220", "url": "https://example.com/sofa", "size": [2200, 950, 850]}
            if item["id"] == "F2":
                item["product"] = "P-17"
        path.write_text(json.dumps(model, ensure_ascii=False, indent=1), encoding="utf-8")
        (project / "estimate.json").write_text(json.dumps({"lines": [
            # строка в том виде, в каком её пишет смета: выбран второй кандидат
            {"id": "P-17", "type": "product", "title": "Тумба под телевизор", "rule": {"measure": "items", "refs": ["F2"]},
             "url": "https://example.com/tv", "store": "Магазин", "price": 9990, "chosen": 2,
             "candidates": [{"title": "Тумба Другая", "url": "https://example.com/other"},
                            {"title": "Тумба Тест 180", "url": "https://example.com/tv", "dims": {"w": 1800, "d": 450, "h": 500}}]},
            # строка без выбора: товара у предмета нет, хотя строка на него ссылается
            {"id": "item-F3", "type": "product", "title": "Обеденный стол", "rule": {"measure": "items", "refs": ["F3"]},
             "url": None, "store": None, "price": None, "chosen": None,
             "candidates": [{"title": "Стол Кандидат", "url": "https://example.com/table"}]}]},
            ensure_ascii=False), encoding="utf-8")
        model = M.load(path)
        out = project / "out" / "render" / "R1-prod"
        R.build(model, P.for_model(model), "R1", out, project=project)
        text = (out / "products.md").read_text(encoding="utf-8")
        self.assertIn("Диван Тест 220", text)
        self.assertIn("https://example.com/sofa", text)
        self.assertIn("220 × 95 × 85 см", text)
        self.assertIn("Тумба Тест 180 (Магазин)", text)
        self.assertIn("180 × 45 × 50 см", text)
        self.assertNotIn("Тумба Другая", text)
        self.assertNotIn("Стол Кандидат", text)
        self.assertIn("| F3 | Обеденный стол | 140 × 80 × 75 см | не выбран |", text)
        self.assertIn("Диван Тест 220", (out / "prompt.md").read_text(encoding="utf-8"))

    def test_command_list_build_and_stale(self):
        project = self.project()
        listed = run("renderpack", project, "--list")
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        self.assertIn("--from D2", listed.stdout)
        built = run("renderpack", project, "--room", "R1", "--from", "NE", "--json")
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        info = json.loads(built.stdout)
        self.assertEqual(Path(info["dir"]).name, "R1-1")
        self.assertEqual(run("renderpack", project, "--room", "R1").returncode, 0)
        self.assertTrue((project / "out" / "render" / "R1-2" / "prompt.md").exists())
        self.assertEqual(run("renderpack", project, "--room", "R9").returncode, 2)
        self.assertEqual(run("renderpack", project, "--room", "R1", "--from", "ZZ").returncode, 2)
        self.assertEqual(run("renderpack", project).returncode, 2)
        model = M.load(project / "apartment.json")
        self.assertEqual({e["status"] for e in R.existing(project, model)}, {"fresh"})
        edit = run("edit", project, "--ops", '{"op":"move","id":"F3","dx":100,"dy":0}')
        self.assertEqual(edit.returncode, 0, edit.stdout + edit.stderr)
        model = M.load(project / "apartment.json")
        self.assertEqual({e["status"] for e in R.existing(project, model)}, {"stale"})


if __name__ == "__main__":
    unittest.main()
