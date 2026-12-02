"""Тесты движка проверок планировки, пакетов правил и команд check, compare, explain."""
import copy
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
from remont import model as M  # noqa: E402
from remont import pack as P  # noqa: E402
from remont import rules as R  # noqa: E402

FIXTURE = ROOT / "fixtures" / "demo-flat"
TOOL = [sys.executable, str(ROOT / "core" / "remont.py")]


# ---------- маленькая квартира и временный пакет ----------

def flat(left="living", right="bedroom"):
    """Две комнаты 2,85 × 3,8 м через перегородку W5; вход снизу в левую, дверь D2 открывается в правую."""
    def wall(wid, a, b, t=200, layer="bearing", kind="facade"):
        return {"id": wid, "a": a, "b": b, "t": t, "layer": layer, "kind": kind,
                "status": "existing", "material": "concrete", "basis": "document"}
    return {
        "meta": {"schema": "remont/0.1", "units": "mm", "country_pack": "tst", "region": None, "lang": "en",
                 "revision": 1, "variant": "as_is", "ceiling_height": 2700,
                 "building": {"structure": "brick", "gas": False, "stove": "electric",
                              "below": "same", "slabs": "concrete"}},
        "walls": [wall("W1", [0, 0], [6000, 0]), wall("W2", [6000, 0], [6000, 4000]),
                  wall("W3", [6000, 4000], [0, 4000]), wall("W4", [0, 4000], [0, 0]),
                  wall("W5", [3000, 0], [3000, 4000], 100, "partition", "inner")],
        "openings": [
            {"id": "D1", "wall": "W3", "type": "door", "offset": 4100, "width": 900, "sill": 0, "head": 2100,
             "hinge": "start", "opens_to": "out", "entrance": True, "status": "existing"},
            {"id": "D2", "wall": "W5", "type": "door", "offset": 1500, "width": 800, "sill": 0, "head": 2100,
             "hinge": "start", "opens_to": "R2", "status": "existing"},
            {"id": "N1", "wall": "W1", "type": "window", "offset": 800, "width": 1500, "sill": 800, "head": 2200,
             "status": "existing"},
            {"id": "N2", "wall": "W1", "type": "window", "offset": 3800, "width": 1500, "sill": 800, "head": 2200,
             "status": "existing"}],
        "rooms": [
            {"id": "R1", "name": "Left", "role": left,
             "polygon": [[100, 100], [2950, 100], [2950, 3900], [100, 3900]]},
            {"id": "R2", "name": "Right", "role": right,
             "polygon": [[3050, 100], [5900, 100], [5900, 3900], [3050, 3900]]}],
        "fixed": [], "items": [], "points": [], "materials": [], "requirements": [], "decisions": [],
        "waivers": {}, "artifacts": []}


def item(iid, kind, room, rect, front="S", z=(0, 800), **extra):
    return {"id": iid, "name": kind, "kind": kind, "room": room, "rect": list(rect), "front": front,
            "z": list(z), "status": "new", **extra}


def rule(rtype, rid="T1", severity="comfort", confidence="primary", **fields):
    out = {"id": rid, "type": rtype, "title": rid, "severity": severity, "source": "test",
           "confidence": confidence, "text": "{name} {id} {value} / {limit}"}
    out.update(fields)
    return out


_TEMP = []


def tearDownModule():
    for path in _TEMP:
        shutil.rmtree(path, ignore_errors=True)


def make_pack(rules, legal=()):
    root = Path(tempfile.mkdtemp(prefix="remont-pack-"))
    _TEMP.append(root)
    folder = root / "tst"
    folder.mkdir()
    parts = {"manifest": {"code": "tst", "lang": "en", "display_units": "mm"},
             "rules": {"rules": list(rules), "messages": {"unverified": "UNVERIFIED", "existing": "EXISTING"}},
             "legal": {"rules": list(legal),
                       "approval_scale": {str(n): {"title": f"level {n}"} for n in range(4)}}}
    for name, data in parts.items():
        (folder / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
    return P.Pack("tst", root=root)


def run(model, *rules, base=None, brief=None):
    return R.check(model, make_pack(rules), base=model if base is None else base, brief=brief)


def keys(result):
    return [i["key"] for i in result["issues"]]


# ---------- типы проверок на маленьких моделях ----------

class ItemChecksTest(unittest.TestCase):
    def test_inside(self):
        m = flat()
        m["items"] = [item("F1", "sofa", "R1", [100, 100, 2000, 900]),
                      item("F2", "sofa", "R1", [2000, 2000, 1500, 900])]
        res = run(m, rule("inside", severity="safety"))
        self.assertEqual(keys(res), ["T1:F2"])
        self.assertEqual(res["issues"][0]["level"], "fail")

    def test_inside_concave_room(self):
        m = flat()
        m["rooms"][0]["polygon"] = [[100, 100], [2950, 100], [2950, 2000], [1500, 2000], [1500, 3900], [100, 3900]]
        m["items"] = [item("F1", "sofa", "R1", [1000, 1500, 1500, 1000])]   # углы внутри, середина в вырезе
        self.assertEqual(keys(run(m, rule("inside", severity="safety"))), ["T1:F1"])
        self.assertEqual(R._room_width(m["rooms"][0]["polygon"]), 1900)

    def test_overlap_respects_height(self):
        m = flat()
        m["items"] = [item("F1", "dresser", "R1", [100, 100, 1000, 500], z=(0, 800)),
                      item("F2", "shelf", "R1", [100, 100, 1000, 300], z=(1500, 1800)),
                      item("F3", "sofa", "R1", [900, 400, 1500, 900]),
                      item("F4", "chair", "R1", [2000, 2500, 500, 500]),
                      item("F5", "dining_table", "R1", [1800, 2400, 900, 900])]
        res = run(m, rule("overlap", severity="safety", params={"ignore_pairs": [["chair", "dining_table"]]}))
        self.assertEqual(keys(res), ["T1:F1+F3"])          # полка над тумбой и стул под столом — не конфликт
        self.assertEqual(res["issues"][0]["value"], 200)

    def test_front_clear_levels_and_confidence(self):
        m = flat()
        m["items"] = [item("F1", "wardrobe", "R1", [100, 100, 1200, 600]),
                      item("F2", "bed", "R1", [100, 1300, 1200, 2000])]
        params = {"depth": {"min": 500, "recommended": 700}}
        res = run(m, rule("front_clear", applies={"kinds": ["wardrobe"]}, params=params))
        issue = res["issues"][0]
        self.assertEqual((issue["level"], issue["band"], issue["value"], issue["limit"], issue["other"]),
                         ("warn", "recommended", 600, 700, "F2"))
        m["items"][1]["rect"][1] = 1100                     # до кровати остаётся 40 см
        comfort = run(m, rule("front_clear", applies={"kinds": ["wardrobe"]}, params=params))
        safety = run(m, rule("front_clear", severity="safety", applies={"kinds": ["wardrobe"]}, params=params))
        unsure = run(m, rule("front_clear", severity="safety", confidence="secondary",
                             applies={"kinds": ["wardrobe"]}, params=params))
        self.assertEqual((comfort["issues"][0]["level"], comfort["issues"][0]["band"]), ("warn", "min"))
        self.assertEqual(safety["issues"][0]["level"], "fail")
        self.assertEqual(unsure["issues"][0]["level"], "warn")   # несверенная норма не даёт fail
        self.assertTrue(unsure["issues"][0]["unverified"])
        self.assertIn("UNVERIFIED", unsure["issues"][0]["text"])
        self.assertEqual(safety["summary"]["fail"], 1)

    def test_front_clear_room_edge_and_builtin(self):
        m = flat()
        m["items"] = [item("F1", "kitchen_base", "R1", [100, 3300, 2000, 600], front="N"),
                      item("F2", "sink_kitchen", "R1", [300, 3300, 600, 600], front="N"),
                      item("F3", "kitchen_wall", "R1", [100, 3550, 2000, 350], front="N", z=(1400, 2100))]
        res = run(m, rule("front_clear", applies={"kinds": ["kitchen_base", "sink_kitchen"]},
                          params={"depth": {"min": 3300}}))
        self.assertEqual([(i["id"], i["value"], i["other"]) for i in res["issues"]],
                         [("F1", 3200, "wall"), ("F2", 3200, "wall")])   # встроенное и навесное не мешает

    def test_side_clear_axis(self):
        m = flat(right="bath_combined")
        m["items"] = [item("F1", "toilet", "R2", [3160, 100, 380, 650])]   # ось в 30 см от стены
        both = run(m, rule("side_clear", applies={"kinds": ["toilet"]},
                           params={"gap": {"min": 380}, "sides": 2, "from": "axis"}))
        one = run(m, rule("side_clear", applies={"kinds": ["toilet"]},
                          params={"gap": {"min": 380}, "sides": 1, "from": "axis"}))
        self.assertEqual((both["issues"][0]["value"], both["issues"][0]["other"]), (300, "wall"))
        self.assertEqual(one["issues"], [])

    def test_door_swing_items_and_doors(self):
        m = flat()
        m["items"] = [item("F1", "dresser", "R2", [3300, 1700, 400, 400]),     # в секторе двери D2
                      item("F2", "dresser", "R2", [3650, 2150, 150, 150])]     # в углу квадрата, вне дуги
        res = run(m, rule("door_swing", severity="safety"))
        self.assertEqual(keys(res), ["T1:D2+F1"])
        m = flat()
        m["openings"][1].update(offset=2900, hinge="end")
        m["openings"].append({"id": "D3", "wall": "W3", "type": "door", "offset": 2100, "width": 800, "sill": 0,
                              "head": 2100, "hinge": "end", "opens_to": "R2", "status": "existing"})
        self.assertEqual(keys(run(m, rule("door_swing", severity="safety"))), ["T1:D2+D3"])
        m["openings"][1]["opens_to"] = None
        res = run(m, rule("door_swing", severity="safety"))
        self.assertEqual(res["not_run"][0]["id"], "D2")      # нет данных — не «прошло»

    def test_door_direction(self):
        m = flat(right="bath_combined")
        m["items"] = [item("F1", "bathtub", "R2", [4000, 100, 700, 3800], front="W")]
        r = rule("door_direction", severity="safety", applies={"roles": ["bath_combined"]},
                 params={"inward_clear": {"min": 1200}})
        res = run(m, r)                                        # открывается внутрь, до ванны 95 см
        self.assertEqual((keys(res), res["issues"][0]["value"]), (["T1:D2+F1"], 950))
        m["openings"][1]["opens_to"] = "R1"
        self.assertEqual(run(m, r)["issues"], [])


class PassageTest(unittest.TestCase):
    RULE = dict(params={"width": {"min": 850, "recommended": 1000}, "targets": {"rooms": True}},
                applies={"roles": ["bedroom"]})

    def test_clear_path_passes_through_narrow_door(self):
        res = run(flat(), rule("passage", **self.RULE))       # дверь 80 см уже нормы, но проходима
        self.assertEqual(res["issues"], [])
        self.assertEqual(res["not_run"], [])

    def test_furniture_narrows_the_path(self):
        m = flat()
        m["items"] = [item("F1", "storage", "R1", [100, 2500, 2250, 500])]   # остаётся щель 60 см у перегородки
        res = run(m, rule("passage", **self.RULE))
        self.assertEqual((keys(res), res["issues"][0]["value"], res["issues"][0]["band"]), (["T1:R2"], 600, "min"))
        m["items"][0]["z"] = [2200, 2600]                      # антресоль над головой не мешает
        r = rule("passage", applies=self.RULE["applies"], params={**self.RULE["params"], "headroom": 2100})
        self.assertEqual(run(m, r)["issues"], [])

    def test_blocked_door_and_items_and_windows(self):
        m = flat()
        m["items"] = [item("F1", "wardrobe", "R1", [2350, 1400, 600, 1000], front="W"),   # закрывает дверь D2
                      item("F2", "bed", "R2", [3050, 100, 1600, 2000])]
        any_path = rule("passage", severity="safety", params={"any": True, "targets": {"rooms": "inside"}})
        to_items = rule("passage", rid="T2", params={"width": {"min": 500}, "targets": {"kinds": ["bed"]}})
        res = run(m, any_path, to_items)
        self.assertEqual(keys(res), ["T1:R2", "T2:F2"])
        self.assertEqual(res["issues"][0]["level"], "fail")
        m["items"] = [item("F2", "bed", "R2", [3600, 100, 1900, 2000])]                     # кровать под окном
        to_window = rule("passage", params={"width": {"min": 750}, "targets": {"windows": True}},
                         applies={"roles": ["bedroom"]})
        self.assertEqual(keys(run(m, to_window)), ["T1:N2"])

    def test_no_entrance_is_not_run(self):
        m = flat()
        m["openings"][0]["entrance"] = False
        res = run(m, rule("passage", **self.RULE))
        self.assertEqual(res["issues"], [])
        self.assertIn("входная дверь", res["not_run"][0]["reason"])


class RoomChecksTest(unittest.TestCase):
    def test_room_min(self):
        m = flat()
        res = run(m, rule("room_min", severity="law", applies={"roles": ["bedroom"]},
                          params={"area": {"min": 12}, "width": {"min": 3000}, "height": {"min": 2800}}))
        self.assertEqual(sorted((i["param"], i["value"], i["limit"], i["level"]) for i in res["issues"]),
                         [("area", 10.83, 12, "fail"), ("height", 2700, 2800, "fail"), ("width", 2850, 3000, "fail")])

    def test_existing_room_only_warns(self):
        m = flat()
        r = rule("room_min", severity="law", applies={"roles": ["bedroom"]},
                 params={"area": {"min": 12}, "existing": "warn"})
        same = run(m, r)
        self.assertEqual((same["issues"][0]["level"], same["issues"][0]["existing"]), ("warn", True))
        self.assertIn("EXISTING", same["issues"][0]["text"])
        variant = copy.deepcopy(m)
        variant["rooms"][1]["polygon"] = [[3050, 100], [5900, 100], [5900, 3000], [3050, 3000]]
        self.assertEqual(run(variant, r, base=m)["issues"][0]["level"], "fail")   # вариант сам уменьшил комнату

    def test_missing_height_is_not_run(self):
        m = flat()
        del m["meta"]["ceiling_height"]
        res = run(m, rule("room_min", severity="law", params={"height": {"min": 2500}}))
        self.assertEqual(res["issues"], [])
        self.assertEqual({n["id"] for n in res["not_run"]}, {"R1", "R2"})

    def test_room_window(self):
        m = flat()
        r = rule("room_window", severity="law", applies={"roles": ["bedroom"]},
                 params={"presence": True, "ratio": {"min": 0.25}}, approval=3)
        res = run(m, r)
        self.assertEqual((res["issues"][0]["param"], res["issues"][0]["value"]), ("ratio", 0.194))
        m["openings"] = [o for o in m["openings"] if o["id"] != "N2"]
        res = run(m, r)
        self.assertEqual((keys(res), res["issues"][0]["level"], res["approval_level"]), (["T1:R2"], "fail", 3))

    def test_passthrough(self):
        m = flat(left="bedroom", right="living")
        res = run(m, rule("passthrough", applies={"roles": ["living", "bedroom"]}))
        self.assertEqual(res["issues"], [])                   # комната у входа проходной не считается
        m["walls"].append({"id": "W6", "a": [3000, 2000], "b": [6000, 2000], "t": 100, "layer": "partition",
                           "kind": "inner", "status": "new", "material": "drywall", "basis": "assumed"})
        m["rooms"][1]["polygon"] = [[3050, 100], [5900, 100], [5900, 1950], [3050, 1950]]
        m["rooms"].append({"id": "R3", "name": "Far", "role": "study",
                           "polygon": [[3050, 2050], [5900, 2050], [5900, 3900], [3050, 3900]]})
        m["openings"].append({"id": "D3", "wall": "W6", "type": "door", "offset": 500, "width": 800, "sill": 0,
                              "head": 2100, "hinge": "start", "opens_to": "R3", "status": "new"})
        res = run(m, rule("passthrough", applies={"roles": ["living"]}))
        self.assertEqual((keys(res), res["metrics"]["isolated_rooms"]), (["T1:R2+R3"], 1))

    def test_oblique_room_is_not_run(self):
        m = flat()
        m["rooms"][1]["polygon"] = [[3050, 100], [5900, 100], [5900, 3900], [4000, 3000]]
        res = run(m, rule("room_min", params={"area": {"min": 50}}), rule("passage", rid="T2", **PassageTest.RULE))
        self.assertEqual(keys(res), ["T1:R1/area"])
        self.assertEqual({(n["rule"], n["id"]) for n in res["not_run"]}, {("T1", "R2"), ("T2", None)})


class DistanceAndCountTest(unittest.TestCase):
    def test_near_and_distance(self):
        m = flat(right="bath_combined")
        m["fixed"] = [{"id": "X1", "kind": "riser_drain", "at": [3150, 200], "room": "R2", "basis": "measured"}]
        m["items"] = [item("F1", "toilet", "R2", [5000, 3250, 380, 650], front="N"),
                      item("F2", "shower", "R2", [5000, 1500, 900, 900], front="W")]
        m["points"] = [{"id": "E1", "kind": "socket", "room": "R2", "at": [5800, 2000], "z": 1000, "state": "new"},
                       {"id": "E2", "kind": "socket", "room": "R2", "at": [3100, 3800], "z": 300, "state": "new"}]
        near = rule("near", applies={"kinds": ["toilet"]},
                    params={"to": {"fixed": ["riser_drain"]}, "distance": {"min": 1000}, "scope": "flat"})
        far = rule("distance", rid="T2", severity="safety", applies={"roles": ["bath_combined"]},
                   params={"from": {"points": ["socket"]}, "to": {"kinds": ["shower"]}, "distance": {"min": 600}})
        res = run(m, near, far)
        self.assertEqual(keys(res), ["T2:E1+F2", "T1:F1+X1"])
        self.assertEqual((res["issues"][0]["level"], res["issues"][0]["value"]), ("fail", 0))
        self.assertEqual(res["issues"][1]["value"], 3567)
        m["fixed"] = []
        res = run(m, near)
        self.assertEqual(res["issues"], [])
        self.assertEqual(res["not_run"][0]["rule"], "T1")     # мерить не до чего — не «прошло»

    def test_distance_to_door_and_window(self):
        m = flat()
        m["items"] = [item("F1", "wardrobe", "R2", [3050, 2300, 600, 1000], front="E"),   # вплотную к проёму D2
                      item("F2", "desk", "R2", [4500, 2000, 1200, 600], front="S")]       # 190 см от окна
        door = rule("distance", applies={"kinds": ["wardrobe"]},
                    params={"to": {"openings": ["door"]}, "distance": {"min": 100}})
        window = rule("near", rid="T2", applies={"kinds": ["desk"]},
                      params={"to": {"openings": ["window"]}, "distance": {"min": 1000}})
        res = run(m, door, window)
        self.assertEqual([(i["key"], i["value"]) for i in res["issues"]], [("T1:F1+D2", 0), ("T2:F2+N2", 1900)])

    def test_triangle(self):
        m = flat(left="kitchen")
        m["items"] = [item("F1", "stove", "R1", [1300, 100, 600, 600]),
                      item("F2", "fridge", "R1", [100, 3200, 600, 600], front="N", z=(0, 2000))]
        r = rule("triangle", applies={"roles": ["kitchen"]},
                 params={"kinds": ["sink_kitchen", "stove", "fridge"], "side": {"min": 1220},
                         "side_max": {"min": 2740}, "sum_max": {"min": 7920}})
        res = run(m, r)
        self.assertEqual(res["issues"], [])
        self.assertIn("sink_kitchen", res["not_run"][0]["reason"])
        m["items"].append(item("F3", "sink_kitchen", "R1", [100, 100, 600, 600]))
        res = run(m, r)
        self.assertEqual([(i["param"], i["value"]) for i in res["issues"]], [("side", 1200), ("side_max", 2773)])

    def test_count_and_placement_and_attr(self):
        m = flat()
        m["items"] = [item("F1", "bed", "R2", [3050, 100, 900, 2000]), item("F2", "bed", "R2", [4000, 100, 900, 1800]),
                      item("F3", "crib", "R2", [5000, 100, 600, 1200]), item("F4", "washer", "R2", [5300, 3300, 600, 600])]
        m["points"] = [{"id": "E1", "kind": "switch", "room": "R2", "at": [3100, 1400], "z": 1200, "state": "new"},
                       {"id": "E2", "kind": "switch", "room": "R1", "at": [900, 3890], "state": "new"}]
        res = run(m,
                  rule("count", rid="C", applies={"roles": ["bedroom"]},
                       params={"kinds": ["bed", "crib"], "at_most": {"min": 2}}),
                  rule("count", rid="V", severity="safety", applies={"roles": ["bedroom"]},
                       params={"fixed": ["vent"], "points": ["vent_out"], "at_least": {"min": 1}}),
                  rule("placement", rid="P", applies={"kinds": ["washer"]}, params={"allowed_roles": ["bath"]}),
                  rule("attr", rid="A", applies={"kinds": ["bed"]}, params={"attr": "length", "at_least": {"min": 2000}}),
                  rule("attr", rid="H", params={"what": "points", "kinds": ["switch"], "attr": "z",
                                                "at_most": {"min": 1000, "recommended": 900}}))
        self.assertEqual(sorted(keys(res)), ["A:F2/length", "C:R2/at_most", "H:E1/z", "P:F4", "V:R2/at_least"])
        self.assertEqual(res["not_run"], [{"rule": "H", "id": "E2", "reason": "нет данных: z"}])

    def test_capacity_needs_brief(self):
        m = flat()
        m["items"] = [item("F1", "wardrobe", "R2", [3050, 3300, 2000, 600], front="N"),
                      item("F2", "dining_table", "R1", [1000, 1500, 1400, 800]),
                      item("F3", "chair", "R1", [1400, 1000, 450, 450])]
        front = rule("capacity", rid="S", applies={"kinds": ["wardrobe"]},
                     params={"measure": "front_length", "per": "person", "need": {"min": 800}})
        seats = rule("capacity", rid="D", applies={"kinds": ["dining_table"]},
                     params={"measure": "seats", "per": "person", "need": {"min": 1}, "seat_width": 600,
                             "side_clear": 600, "ignore_kinds": ["chair"]})
        area = rule("capacity", rid="K", applies={"kinds": ["wardrobe"]},
                    params={"measure": "area", "rooms": ["storage"], "need": {"min": 1.5}})
        res = run(m, front, seats, area)
        self.assertEqual(keys(res), ["K:flat"])                # без жильцов считается только норма на квартиру
        self.assertEqual({n["rule"] for n in res["not_run"]}, {"S", "D"})
        self.assertTrue(all("brief.json" in n["reason"] for n in res["not_run"]))
        people = {"household": {"members": [{"id": f"M{n}"} for n in range(1, 7)]}}
        res = run(m, front, seats, brief=people)
        self.assertEqual([(i["key"], i["value"], i["limit"]) for i in res["issues"]],
                         [("D:flat", 5, 6), ("S:flat", 2000, 4800)])
        self.assertEqual(res["not_run"], [])
        self.assertEqual(run(m, seats, brief={"household": {"members": [{}] * 5}})["issues"], [])


# ---------- правовые предикаты ----------

class LegalTest(unittest.TestCase):
    def test_wet_room_over_living(self):
        base = flat(left="bath_combined", right="bedroom")
        base["rooms"][0]["wet_original"] = True
        variant = copy.deepcopy(base)
        variant["meta"]["variant"] = "b"
        variant["rooms"][0]["polygon"] = [[100, 100], [4000, 100], [4000, 3900], [100, 3900]]
        ban = rule("overlay", rid="L13", severity="law", approval=3,
                   applies={"roles": ["bath_combined"], "when": {"building.below": ["same", "unknown"]}},
                   params={"over": {"roles": ["bedroom", "living"]}})
        grow = rule("overlay", rid="L16", severity="law", approval=2, outcome="notice",
                    applies={"roles": ["bath_combined"]}, params={"over": {"wet_original": False}})
        moved = rule("room_changed", rid="L16C", severity="law", approval=2, outcome="notice",
                     applies={"roles": ["bath_combined"]})
        res = run(variant, ban, grow, moved, base=base)
        self.assertEqual((keys(res), res["issues"][0]["level"], res["issues"][0]["value"]), (["L13:R1+R2"], "fail", 3.61))
        self.assertEqual(sorted(n["rule"] for n in res["notices"]), ["L16", "L16C"])
        self.assertEqual(res["approval_level"], 3)
        self.assertEqual(run(base, ban, grow, moved)["approval_level"], 0)      # сама база чиста
        variant["meta"]["building"]["below"] = "non_residential"
        res = run(variant, ban, grow, base=base)
        self.assertEqual((res["issues"], res["approval_level"]), ([], 2))       # над нежилым запрета нет, проект нужен
        del variant["meta"]["building"]["below"]
        self.assertEqual(run(variant, ban, base=base)["not_run"][0]["reason"], "нет данных: building.below")
        for room in base["rooms"]:
            room.pop("wet_original", None)
        self.assertIn("wet_original", run(variant, grow, base=base)["not_run"][0]["reason"])
        self.assertIn("нет базы", R.check(variant, make_pack([grow]), base=None)["not_run"][0]["reason"])

    def test_kitchen_over_living(self):
        base = flat(left="kitchen", right="living")
        variant = copy.deepcopy(base)
        variant["rooms"][1]["role"] = "kitchen"
        variant["items"] = [item("F1", "kitchen_base", "R2", [3050, 100, 2000, 600]),
                            item("F2", "washer", "R2", [5300, 100, 600, 600])]
        rules = [rule("overlay", rid="L15", severity="law", approval=3, applies={"roles": ["kitchen"]},
                      params={"over": {"roles": ["living"]}}),
                 rule("overlay", rid="L15B", severity="law", approval=3,
                      params={"kinds": ["kitchen_base"], "over": {"roles": ["living"]}}),
                 rule("overlay", rid="L14", severity="law", approval=3,
                      params={"kinds": ["washer"], "over": {"roles": ["living"]}})]
        res = run(variant, *rules, base=base)
        self.assertEqual(sorted(keys(res)), ["L14:F2+R2", "L15:R2+R2", "L15B:F1+R2"])
        self.assertEqual(run(base, *rules)["issues"], [])

    def test_gas_kitchen_needs_a_door(self):
        m = flat(left="kitchen", right="living")
        m["meta"]["building"].update(gas=True, stove="gas")
        r = rule("connection", severity="law", approval=3, applies={"when": {"building.stove": ["gas"]}},
                 params={"a": {"roles": ["kitchen"]}, "b": {"roles": ["living"]}, "via": ["opening", "open"],
                         "merged_roles": ["kitchen_living"]})
        self.assertEqual(run(m, r)["issues"], [])              # дверь есть
        m["openings"][1]["type"] = "opening"
        self.assertEqual(keys(run(m, r)), ["T1:D2+R2"])
        m["openings"][1]["type"] = "door"
        m["rooms"][1]["role"] = "kitchen_living"
        self.assertEqual(keys(run(m, r)), ["T1:R2"])
        m["meta"]["building"]["stove"] = "unknown"
        res = run(m, r)
        self.assertEqual((res["issues"], res["not_run"][0]["reason"]), ([], "нет данных: building.stove"))
        m["meta"]["building"]["stove"] = "electric"
        res = run(m, r)
        self.assertEqual((res["issues"], res["not_run"], res["summary"]["rules"]["inactive"]), ([], [], 1))

    def test_bearing_walls_and_openings(self):
        base = flat()
        variant = copy.deepcopy(base)
        variant["openings"].append({"id": "D9", "wall": "W2", "type": "opening", "offset": 1000, "width": 900,
                                    "sill": 0, "head": 2100, "status": "new"})
        by_project = rule("bearing_opening", rid="L11", severity="law", approval=2, outcome="notice",
                          applies={"when": {"building.structure": ["brick", "monolith"]}})
        panel = rule("bearing_opening", rid="L11P", severity="law", approval=3,
                     applies={"when": {"building.structure": ["panel_cross"]}})
        wall = rule("bearing_wall", rid="L10", severity="law", approval=3)
        res = run(variant, by_project, panel, wall, base=base)
        self.assertEqual((res["issues"], [n["key"] for n in res["notices"]], res["approval_level"]),
                         ([], ["L11:D9+W2"], 2))
        variant["meta"]["building"]["structure"] = "panel_cross"
        res = run(variant, by_project, panel, wall, base=base)
        self.assertEqual((keys(res), res["issues"][0]["level"], res["approval_level"]), (["L11P:D9+W2"], "fail", 3))
        variant["walls"][0]["status"] = "demolish"
        variant["walls"][1]["a"] = [6000, 500]
        self.assertEqual(sorted(keys(run(variant, wall, base=base))), ["L10:W1", "L10:W2"])

    def test_vent_riser_and_partitions(self):
        base = flat(right="bath_combined")
        base["fixed"] = [{"id": "X1", "kind": "vent", "at": [5750, 250], "size": [300, 300], "room": "R2"},
                         {"id": "X2", "kind": "riser_drain", "at": [5800, 3800], "room": "R2"}]
        base["items"] = [item("F1", "toilet", "R2", [5300, 3200, 380, 650], front="N")]
        variant = copy.deepcopy(base)
        variant["fixed"][0]["at"] = [5000, 250]
        variant["fixed"].pop()
        variant["walls"][4]["status"] = "demolish"
        variant["walls"].append({"id": "W6", "a": [3500, 0], "b": [3500, 4000], "t": 100, "layer": "partition",
                                 "kind": "inner", "status": "new", "material": "brick", "basis": "assumed"})
        variant["items"][0]["rect"] = [4000, 3200, 380, 650]
        rules = [rule("fixed_changed", rid="L18", severity="law", approval=3, params={"kinds": ["vent", "riser_drain"]}),
                 rule("walls_changed", rid="L02", severity="law", approval=1, outcome="notice"),
                 rule("walls_changed", rid="L27", severity="law", approval=2, outcome="notice",
                      params={"status": ["new"], "materials": ["brick"]}),
                 rule("items_changed", rid="L01", severity="law", approval=1, outcome="notice",
                      params={"kinds": ["toilet"]})]
        res = run(variant, *rules, base=base)
        self.assertEqual(sorted(keys(res)), ["L18:X1", "L18:X2"])
        self.assertEqual(sorted(n["key"] for n in res["notices"]), ["L01:F1", "L02:W5", "L02:W6", "L27:W6"])
        self.assertEqual((res["metrics"]["demolish_m"], res["metrics"]["new_m"]), (4.0, 4.0))
        clean = run(base, *rules)
        self.assertEqual((clean["issues"], clean["notices"], clean["approval_level"]), ([], [], 0))

    def test_wc_entry_from_kitchen(self):
        m = flat(left="kitchen", right="wc")
        r = rule("connection", params={"a": {"roles": ["wc"]}, "b": {"roles": ["kitchen", "living"]},
                                       "via": ["door", "opening"]})
        res = run(m, r)
        self.assertEqual((keys(res), res["issues"][0]["level"]), (["T1:D2+R1"], "warn"))


# ---------- отступления, not_run, сравнение прогонов ----------

class EngineTest(unittest.TestCase):
    def test_waiver_moves_issue_to_waived(self):
        m = flat()
        m["items"] = [item("F1", "wardrobe", "R1", [100, 100, 1200, 600]), item("F2", "bed", "R1", [100, 1100, 1200, 2000])]
        r = rule("front_clear", applies={"kinds": ["wardrobe"]}, params={"depth": {"min": 500}})
        self.assertEqual(keys(run(m, r)), ["T1:F1+F2"])
        m["waivers"] = {"T1:F1": "нам так удобно"}
        res = run(m, r)
        self.assertEqual((res["issues"], res["summary"]["warn"], res["summary"]["waived"]), ([], 0, 1))
        self.assertEqual(res["waived"][0]["reason"], "нам так удобно")

    def test_unknown_type_and_broken_rule_are_not_run(self):
        res = run(flat(), rule("teleport"), rule("front_clear", rid="T2", applies={"kinds": ["bed"]}),
                  {"id": "T3", "type": "inside", "severity": "critical"})
        self.assertEqual(res["issues"], [])
        self.assertEqual([n["rule"] for n in res["not_run"]], ["T1", "T2", "T3"])
        self.assertIn("неизвестный тип", res["not_run"][0]["reason"])
        self.assertIn("depth", res["not_run"][1]["reason"])     # правило без порога — тоже не «прошло»
        self.assertEqual(res["summary"]["rules"]["not_run"], 3)

    def test_empty_pack_is_not_a_pass(self):
        res = R.check(flat(), P.Pack("no-such-pack"))
        self.assertEqual(res["summary"]["rules"]["total"], 0)
        self.assertEqual(len(res["not_run"]), 1)

    def test_only_filters_by_severity(self):
        m = flat()
        m["items"] = [item("F1", "sofa", "R1", [2000, 2000, 1500, 900])]
        pack = make_pack([rule("inside", severity="safety"), rule("room_min", rid="T2", params={"area": {"min": 50}})])
        self.assertEqual({i["rule"] for i in R.check(m, pack, base=m)["issues"]}, {"T1", "T2"})
        self.assertEqual({i["rule"] for i in R.check(m, pack, base=m, only="comfort")["issues"]}, {"T2"})

    def test_diff_of_two_runs(self):
        m = flat()
        m["items"] = [item("F1", "wardrobe", "R1", [100, 100, 1200, 600]), item("F2", "bed", "R1", [100, 1100, 1200, 2000])]
        rules = [rule("front_clear", applies={"kinds": ["wardrobe"]}, params={"depth": {"min": 500}}),
                 rule("room_window", rid="T2", severity="law", approval=3, applies={"roles": ["bedroom"]})]
        before = run(m, *rules)
        after_model = copy.deepcopy(m)
        after_model["items"][1]["rect"][1] = 1500
        after_model["openings"] = [o for o in after_model["openings"] if o["id"] != "N2"]
        d = R.diff(before, run(after_model, *rules))
        self.assertEqual(([i["key"] for i in d["fixed"]], [i["key"] for i in d["new"]]), (["T1:F1+F2"], ["T2:R2"]))
        self.assertEqual(d["approval"], {"before": 0, "after": 3})

    def test_metrics(self):
        m = flat(left="hall", right="living")
        m["items"] = [item("F1", "wardrobe", "R1", [100, 100, 1500, 600]), item("F2", "storage", "R2", [3050, 100, 600, 900], front="E")]
        got = R.metrics(m)
        self.assertEqual((got["corridor_share"], got["storage_front_m"], got["isolated_rooms"]), (0.5, 2.4, 1))


# ---------- пакеты и тестовая квартира ----------

class PackTest(unittest.TestCase):
    PACKS = [("ru", None), ("ru", "ru-MOW"), ("_test", None)]

    def test_rules_are_well_formed(self):
        for code, region in self.PACKS:
            rules = R.rules_of(P.Pack(code, region))
            ids = [r.get("id") for r in rules]
            self.assertEqual(len(ids), len(set(ids)), (code, region))
            for r in rules:
                where = (code, region, r.get("id"))
                self.assertIn(r.get("type"), R.TYPES, where)
                self.assertIn(r.get("severity"), R.SEVERITIES, where)
                conf = r.get("confidence")
                for value in (conf.values() if isinstance(conf, dict) else [conf]):
                    self.assertIn(value, ("primary", "secondary", "memory"), where)
                for field in ("title", "source", "text"):
                    self.assertTrue(r.get(field), where + (field,))
                if "approval" in r:
                    self.assertIn(r["approval"], (0, 1, 2, 3), where)
            scale = P.Pack(code, region).part("legal").get("approval_scale")
            self.assertEqual(sorted(scale), ["0", "1", "2", "3"], (code, region))

    def test_ru_pack_size_and_coverage(self):
        rules = R.rules_of(P.Pack("ru", "ru-MOW"))
        self.assertTrue(60 <= len(rules) <= 100, len(rules))
        used = {r["type"] for r in rules}
        for rtype in ("inside", "overlap", "front_clear", "side_clear", "door_swing", "passage", "room_min",
                      "room_window", "near", "distance", "count", "capacity", "overlay", "connection",
                      "bearing_wall", "bearing_opening", "fixed_changed"):
            self.assertIn(rtype, used)

    def test_region_overrides_country(self):
        federal, moscow = P.Pack("ru"), P.Pack("ru", "ru-MOW")
        self.assertEqual((R.find_rule(federal, "LAW-02")["approval"], R.find_rule(moscow, "LAW-02")["approval"]), (2, 1))
        self.assertEqual(R.find_rule(moscow, "LAW-02")["type"], "walls_changed")
        self.assertIsNone(R.find_rule(federal, "LAW-22"))
        self.assertIsNotNone(R.find_rule(moscow, "LAW-22"))

    def test_catalog_agrees_with_rules(self):
        pack = P.Pack("ru")
        catalog = pack.part("catalog")

        def numbers(obj):
            if isinstance(obj, dict):
                return set().union(*[numbers(v) for v in obj.values()]) if obj else set()
            if isinstance(obj, list):
                return set().union(*[numbers(v) for v in obj]) if obj else set()
            return {obj} if isinstance(obj, (int, float)) and not isinstance(obj, bool) else set()

        entries = [s for it in catalog["items"].values() for s in it.get("service", [])]
        entries += catalog["heights"] + list(catalog["doors"].values())
        checked = 0
        for entry in entries:
            if "rule" not in entry:
                continue
            found = R.find_rule(pack, entry["rule"])
            self.assertIsNotNone(found, entry)
            have = numbers(found.get("params"))
            for key in ("min", "recommended", "max"):
                if isinstance(entry.get(key), (int, float)):
                    self.assertIn(entry[key], have, entry)
                    checked += 1
        self.assertGreater(checked, 30)


class DemoFlatTest(unittest.TestCase):
    def check(self, code, region):
        model = M.load(FIXTURE / "apartment.json")
        model["meta"].update(country_pack=code, region=region)
        return R.check(model, P.for_model(model), base=model)

    def test_ru_pack_finds_real_issues(self):
        res = self.check("ru", "ru-MOW")
        self.assertEqual([n for n in res["not_run"] if "ошибка проверки" in n["reason"]], [])
        self.assertTrue(5 <= len(res["issues"]) <= 60, len(res["issues"]))
        found = set(keys(res))
        for key in ("GEO-03:R2", "DOR-03:D3+F5", "DOR-03:D4+F8", "KIT-03:F7+F8", "STO-05:F5+F4", "BED-03:F4+N2"):
            self.assertIn(key, found)
        self.assertEqual((res["summary"]["fail"], res["approval_level"]), (1, 0))
        self.assertEqual({n["rule"] for n in res["not_run"]}, {"KIT-01", "DIN-07", "STO-01"})
        for issue in res["issues"]:
            for field in ("rule", "severity", "level", "id", "room", "text", "value", "limit", "source"):
                self.assertIn(field, issue)
            self.assertIn(issue["level"], ("fail", "warn"))
            self.assertNotIn("{", issue["text"])
            if issue["confidence"] != "primary":
                self.assertEqual(issue["level"], "warn")
        m = res["metrics"]
        self.assertEqual((m["corridor_share"], m["storage_front_m"], m["isolated_rooms"], m["demolish_m"]),
                         (0.151, 3.4, 2, 0.0))

    def test_test_pack_gives_other_numbers_and_language(self):
        res = self.check("_test", None)
        self.assertEqual([n for n in res["not_run"] if "ошибка проверки" in n["reason"]], [])
        front = next(i for i in res["issues"] if i["rule"] == "T-FRONT")
        self.assertEqual((front["level"], front["value"], front["limit"]), ("fail", 750, 1500))
        self.assertIn("required", front["text"])
        self.assertIn("in clear", front["text"])              # единицы показа берутся из пакета
        ru = next(i for i in self.check("ru", None)["issues"] if i["rule"] == "KIT-03")
        self.assertEqual((ru["level"], ru["limit"]), ("warn", 1000))
        self.assertEqual({n["rule"] for n in res["not_run"]}, {"T-CAP"})

    def test_edit_changes_the_result(self):
        model = M.load(FIXTURE / "apartment.json")
        pack = P.for_model(model)
        before = R.check(model, pack, base=model)
        freed, _, _ = E.apply(model, [{"op": "move", "id": "F5", "x": 6900, "y": 2850}])   # шкаф от двери спальни
        after = R.check(freed, pack, base=model)
        d = R.diff(before, after)
        self.assertIn("GEO-03:R2", [i["key"] for i in d["fixed"]])
        self.assertIn("DOR-03:D3+F5", [i["key"] for i in d["fixed"]])
        self.assertEqual(after["summary"]["fail"], 0)
        blocked, _, _ = E.apply(freed, [{"op": "add_item", "item": {
            "id": "F99", "kind": "storage", "name": "Стеллаж", "rect": [3050, 5300, 2500, 600], "front": "N",
            "z": [0, 2000]}}])                                                               # стеллаж поперёк входа
        worse = R.diff(after, R.check(blocked, pack, base=model))
        self.assertTrue({"GEO-03:R1", "GEO-03:R3", "GEO-03:R4"} <= {i["key"] for i in worse["new"]})

    def test_region_changes_approval_level(self):
        base = M.load(FIXTURE / "apartment.json")
        variant, _, _ = E.apply(base, [
            {"op": "remove_wall", "id": "W7"},
            {"op": "add_opening", "opening": {"id": "D9", "wall": "W6", "type": "opening", "offset": 500, "width": 900}}])
        moscow = R.check(variant, P.Pack("ru", "ru-MOW"), base=base)
        panel = next(i for i in moscow["issues"] if i["rule"] == "LAW-11P")
        self.assertEqual((panel["level"], moscow["approval_level"]), ("warn", 2))
        self.assertEqual(next(n for n in moscow["notices"] if n["key"] == "LAW-02:W7")["approval"], 1)
        federal = R.check(variant, P.Pack("ru"), base=base)
        panel = next(i for i in federal["issues"] if i["rule"] == "LAW-11P")
        self.assertEqual((panel["level"], federal["approval_level"]), ("fail", 3))
        self.assertEqual(next(n for n in federal["notices"] if n["key"] == "LAW-02:W7")["approval"], 2)
        self.assertEqual(moscow["metrics"]["demolish_m"], 2.5)


# ---------- команды ----------

class CommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="remont-check-"))
        self.project = self.tmp / "flat"
        shutil.copytree(FIXTURE, self.project)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def tool(self, *args):
        done = subprocess.run(TOOL + [str(a) for a in args], capture_output=True, text=True, encoding="utf-8")
        return done.returncode, done.stdout + done.stderr

    def test_check_saves_report_and_shows_difference(self):
        code, out = self.tool("check", self.project)
        self.assertEqual(code, 1, out)
        self.assertIn("GEO-03", out)
        self.assertIn("Не запущено", out)
        report = json.loads((self.project / "out" / "check-as_is.json").read_text(encoding="utf-8"))
        self.assertEqual(report["summary"]["fail"], 1)
        self.tool("edit", self.project, "--ops", '{"op":"move","id":"F5","x":6900,"y":2850}')
        code, out = self.tool("check", self.project)
        self.assertEqual(code, 0, out)
        self.assertIn("С прошлого прогона", out)
        self.assertIn("− fail GEO-03 R2", out)
        code, out = self.tool("check", self.project, "--json", "--only", "law")
        self.assertEqual(code, 0, out)
        self.assertEqual({i["severity"] for i in json.loads(out)["issues"]}, {"law"})

    def test_check_with_brief_and_test_pack(self):
        (self.project / "brief.json").write_text(
            json.dumps({"household": {"members": [{"id": "M1"}, {"id": "M2"}, {"id": "M3"}]}}), encoding="utf-8")
        code, out = self.tool("check", self.project, "--json")
        result = json.loads(out)
        self.assertEqual(result["model"]["persons"], 3)
        self.assertEqual({n["rule"] for n in result["not_run"]}, {"KIT-01"})
        self.tool("edit", self.project, "--ops", '{"op":"set","id":"meta","fields":{"country_pack":"_test","region":null}}')
        code, out = self.tool("check", self.project)
        self.assertEqual(code, 1, out)
        self.assertIn("T-FRONT", out)
        self.assertIn("Forbidden"[:0] + "No permit", out)

    def test_compare_and_explain(self):
        self.tool("variant", self.project, "a-min", "--thesis", "Стены на месте")
        self.tool("edit", self.project / "variants" / "a-min.json", "--ops", '{"op":"move","id":"F5","x":6900,"y":2850}')
        self.tool("variant", self.project, "b-open", "--source", "apartment.json", "--thesis", "Кухня открыта")
        self.tool("edit", self.project / "variants" / "b-open.json", "--ops", '{"op":"remove_wall","id":"W7"}')
        code, out = self.tool("compare", self.project)
        self.assertEqual(code, 0, out)
        for text in ("as_is (база)", "a-min", "b-open", "Стены на месте", "Кухня открыта", "2.5 м"):
            self.assertIn(text, out)
        code, out = self.tool("compare", self.project, "--json")
        rows = {r["name"]: r for r in json.loads(out)}
        self.assertEqual((rows["as_is"]["fail"], rows["a-min"]["fail"]), (1, 0))
        self.assertEqual((rows["a-min"]["approval_level"], rows["b-open"]["approval_level"]), (0, 1))
        code, out = self.tool("check", self.project / "variants" / "a-min.json")
        self.assertIn("Относительно базы apartment.json", out)
        code, out = self.tool("explain", "KIT-03")
        self.assertEqual(code, 0, out)
        self.assertIn("СП 31-107-2004 п. 6.1.12", out)
        code, out = self.tool("explain", "LAW-02", self.project)
        self.assertIn("508-ПП", out)
        self.assertEqual(self.tool("explain", "NO-SUCH-RULE")[0], 2)


if __name__ == "__main__":
    unittest.main()
