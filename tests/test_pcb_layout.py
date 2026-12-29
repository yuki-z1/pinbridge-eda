"""Synthetic, self-contained PCB log fixtures."""
import contextlib
import io
import json
import math
import shutil
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from xml.etree import ElementTree as ET

from pinbridge_eda.cli import main
from pinbridge_eda.firmware_gen import generate_firmware_bundle, render_markdown_report
from pinbridge_eda.llm_client import NON_MULTIMODAL_NOTICE_ZH, resolve_model_vision_capability
from pinbridge_eda.pcb_layout import (
    check_pcb_layout, extract_pcb_layout, inspect_and_render_pcb_layout, render_pcb_views,
)

ROOT = Path(__file__).resolve().parents[1]


def row(kind, ident, **data):
    return json.dumps(dict(type=kind, id=ident, ticket=1)) + "||" + json.dumps(data) + "|"


def head(kind, key):
    return row("DOCHEAD", key, docType=kind, uuid=key)


def pad(key, x, y, **kwargs):
    return row("PAD", key, num=key, centerX=x, centerY=y, layerId=1,
               defaultPad=dict(padType="RECT", width=30, height=20), **kwargs)


def footprint(key="f", span=80, *extra):
    return [head("FOOTPRINT", key), row("CANVAS","c",originX=10, originY=5),
            row("META","name",title="part"), pad("1",20,25,padAngle=90),
            pad("2",20+span,25), *extra]


def part(key, x=0, y=0, layer=1, angle=0, fp="f"):
    return row("COMPONENT",key,designator=key,x=x,y=y,layerId=layer,angle=angle,attrs={"Footprint":fp})


def line(layer, y, x=0, end=120):
    return row("LINE",str(layer),layerId=layer,startX=x,startY=y,endX=end,endY=y,width=2)


def slim_footprint(width=100, height=12, **shape):
    return [head("FOOTPRINT", "f"),
            row("PAD", "1", num="1", layerId=1, centerX=0, centerY=0,
                defaultPad=dict(width=width, height=height, **shape)),
            row("PAD", "2", num="2", layerId=1, centerX=width/2+10, centerY=0,
                defaultPad=dict(width=6, height=6))]


class LayoutTests(unittest.TestCase):
    def test_default_board_rank_and_unbound_pcb(self):
        boards = {"a": dict(title="Zulu", zIndex=0), "b": dict(title="Alpha", zIndex=1)}
        profile = dict(boards=boards, schematics={k: dict(name=k, board=k) for k in boards},
                       pcbs={"first": dict(title="first", board="a"), "second": dict(title="second", board="b")})
        for key in boards:
            folder = self.root / "sch" / key
            folder.mkdir()
            (folder / "P1.esch2").write_text("\n".join([head("SCH_PAGE", key), part("R1")]))
        self.board(part("R1"), name="first")
        self.board(part("R2"), name="second")

        def selected(board=None):
            self.index.write_text(json.dumps(dict(profile=profile)))
            return [item["id"] for item in extract_pcb_layout(self.root, board)["components"]]

        self.assertEqual(selected(), ["R1"])
        boards["b"]["zIndex"] = 0
        self.assertEqual(selected(), ["R2"])
        boards["b"]["zIndex"] = 2
        (self.root / "sch" / "b" / "P2.esch2").write_text("\n".join([head("SCH_PAGE", "p2"), part("R3")]))
        self.assertEqual(selected(), ["R2"])
        del profile["pcbs"]["second"]
        self.assertEqual(selected(), [])
        self.assertEqual(selected("Alpha"), [])
        self.assertEqual(selected("Zulu"), ["R1"])

    def setUp(self):
        self.root = Path(tempfile.gettempdir()) / uuid.uuid4().hex
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        self.index = self.root/"demo.eprj3"
        self.index.write_text('{"profile":{}}')
        (self.root/"pcb").mkdir()
        (self.root/"sch").mkdir()
        (self.root/"sch"/"s.esch2").write_text(head("SCH","s"))
        self.out = self.root/"views"

    def board(self, *items, fp=None, name="b"):
        rows = (footprint() if fp is None else fp) + [head("PCB",name), *items]
        (self.root/"pcb"/(name+".epcb2")).write_text("\n".join(rows))

    def check(self, *items, **kwargs):
        self.board(*items, **kwargs)
        return check_pcb_layout(extract_pcb_layout(self.root))["issues"]

    def cli(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            status = main([*map(str,args),"--json"])
        self.assertEqual(status, 0, buf.getvalue()[:200])
        return json.loads(buf.getvalue())

    def test_transforms(self):
        for layer, coords in [(1, [(10,20),(-20,10),(-10,-20),(20,-10)]),
                              (2, [(10,-20),(20,10),(-10,20),(-20,-10)])]:
            for i, (x,y) in enumerate(coords):
                self.board(part("R1",100,50,layer,i*90))
                c = extract_pcb_layout(self.index)["components"][0]
                p = c["pads"][0]
                self.assertEqual((p["cx"],p["cy"],p["layer"]), (100+x,50+y,layer))
                self.assertEqual(p["angle"], i*90+(90 if layer==1 else -90))
                w,h = (15,10) if i%2 else (10,15)
                self.assertEqual(p["bbox"], dict(x1=100+x-w,y1=50+y-h,x2=100+x+w,y2=50+y+h))
                self.assertEqual(c["body_bbox"], c["pad_bbox"])

    def test_board_selection_and_deleted(self):
        self.board(row("DELETE_DOC","d"),part("X"),name="a")
        self.board(name="aa")
        self.board(part("R1"))
        self.board(part("R2"),name="c")
        self.assertEqual(extract_pcb_layout(self.root)["components"][0]["id"],"R1")
        self.index.write_text(json.dumps(dict(profile=dict(
            boards={"one":{"pcb":"b"},"two":{"pcb":"c"}},pcbs={"c":{"name":"second"}}))))
        self.assertEqual(extract_pcb_layout(self.root,"two")["components"][0]["id"],"R2")

    def test_overlap(self):
        hit, = self.check(part("R1"),part("R2",3))
        self.assertEqual(hit["code"],"PCB_COMPONENT_OVERLAP_SUSPECT")
        self.assertEqual(hit["reason"],"pad_overlap")
        self.assertFalse(self.check(part("R1"),part("R2",layer=2)))
        fp = footprint()+[head("FOOTPRINT","single"),pad("a",10,20),head("FOOTPRINT","empty")]
        self.assertFalse(self.check(part("R1"),part("H1",fp="single"),part("QRCODE",fp="empty"),
                                    part("TP1"),part("LOGO1"),fp=fp))

    def test_body_and_nesting(self):
        frame = row("POLY","shape",layerId=48,path=["R",0,70,135,100,0,0])
        hit, = self.check(part("R1"),part("R2",y=40),fp=footprint("f",80,frame))
        self.assertEqual(hit["reason"],"body_overlap")
        self.assertFalse(self.check(part("J1",fp="big"),part("C1",120),fp=footprint()+footprint("big",400)))

    def test_rotated_parallel_pads_and_crossing_area(self):
        for angle in (45, 30, 60):
            r = math.radians(angle)
            for shape in ({}, {"padType": "OVAL"}, {"radius": 4}, {"padType": "ELLIPSE"},
                          {"points": [[-50,-6], [-50,6], [50,6], [50,-6], [-50,-6]]}):
                with self.subTest(angle=angle, shape=shape):
                    self.assertFalse(self.check(part("R1", angle=angle),
                                                part("R2", -18*math.sin(r), 18*math.cos(r), angle=angle),
                                                fp=slim_footprint(**shape)))
        for shape in ({}, {"padType": "OVAL"}, {"radius": 4},
                      {"points": [[50,6], [50,-6], [0,0], [-50,-6], [-50,6]]}):
            with self.subTest(shape=shape):
                hit, = self.check(part("R1", angle=45), part("R2", angle=-45),
                                  fp=slim_footprint(**shape))
                self.assertEqual(hit["reason"], "pad_overlap")
                # Two perpendicular strips have a 9x9 intersection, with a 162 mil² AABB.
                self.assertAlmostEqual(hit["overlap_area_mil2"], 81)
                for value in hit["bbox"].values():
                    self.assertAlmostEqual(abs(value), 9/math.sqrt(2))

    def test_rotated_pad_thresholds(self):
        for height, expected in ((6.99, False), (7, True)):
            hits = self.check(part("R1", angle=45), part("R2", angle=-45),
                              fp=slim_footprint(height=height))
            self.assertEqual(bool(hits), expected)
            if hits:
                self.assertAlmostEqual(hits[0]["overlap_area_mil2"], 16)
        for offset, expected in ((6.01, False), (6, True)):
            d = offset/math.sqrt(2)
            hits = self.check(part("R1", angle=45), part("R2", -d, d, angle=45),
                              fp=slim_footprint())
            self.assertEqual(bool(hits), expected)
            if hits:
                self.assertAlmostEqual(hits[0]["overlap_area_mil2"], 3*97)

    def test_independent_pad_angle_and_custom_axes(self):
        # No package outline or component rotation. The pads define the diagonal.
        for custom in (False, True):
            fp = []
            for key, sign in (("f", 1), ("g", -1)):
                fp.append(head("FOOTPRINT", key))
                shape = dict(width=100, height=12)
                if custom:
                    shape["points"] = [[(x-y)/math.sqrt(2), sign*(x+y)/math.sqrt(2)]
                                       for x, y in ((-50,-6), (50,-6), (50,6), (-50,6))]
                for i, d in enumerate((0, 80)):
                    fp.append(row("PAD", str(i), layerId=1, centerX=d, centerY=sign*d,
                                  padAngle=0 if custom else sign*45, defaultPad=shape))
            with self.subTest(custom=custom):
                self.assertFalse(self.check(part("R1"), part("R2", -14, 14), fp=fp))
                hit, = self.check(part("R1"), part("R2", fp="g"), fp=fp)
                self.assertEqual(hit["reason"], "pad_overlap")
                self.assertAlmostEqual(hit["overlap_area_mil2"], 81)

    def test_rotated_body(self):
        fp = [head("FOOTPRINT", "f"), pad("1", -60, 0), pad("2", 60, 0),
              row("POLY", "frame", layerId=48, path=["R", -80, 20, 160, 40, 0])]
        for layer in (1, 2):
            first = part("U1", layer=layer, angle=45)
            self.assertFalse(self.check(first, part("U2", -35, 35, layer, 45), fp=fp))
            hit, = self.check(first, part("U2", layer=layer, angle=75), fp=fp)
            self.assertEqual(hit["reason"], "body_overlap")
            self.assertAlmostEqual(hit["overlap_area_mil2"], 32**2 / math.sin(math.radians(30)))

    def test_rotated_silk_core(self):
        standalone = row("PAD", "p", layerId=1, centerX=0, centerY=0, padAngle=45,
                         defaultPad=dict(width=100, height=16))
        near = row("STRING", "t", layerId=3, x=16, y=-16, text="A", fontSize=12)
        self.assertFalse(self.check(standalone, line(3, 12, -25, -10), near))
        center = row("STRING", "t", layerId=3, x=0, y=0, text="A", fontSize=12, angle=30)
        hit, = self.check(standalone, line(3, 0, -20, 20), center)
        self.assertEqual(hit["code"], "PCB_SILKSCREEN_ON_PAD")
        self.assertEqual(set(hit["silk_samples"]), {"LINE 3", "A"})

    def test_grid_wide_and_multicell_pairs(self):
        for width in (600, 250000):
            fp = slim_footprint(width=width) + footprint("small")
            hits = self.check(part("U1"), part("U2", -10, -20, fp="small"),
                              part("U3", layer=2), line(3, 0, -150000, 150000), fp=fp)
            self.assertEqual([h.get("reason") for h in hits], ["pad_overlap", None, None])
            self.assertEqual({h["target_label"] for h in hits[1:]}, {"U1", "U2"})

    def test_grid_many_pads_only_last_pair_overlaps(self):
        fp = []
        for key, shift in (("f", 0), ("g", 50)):
            fp.append(head("FOOTPRINT", key))
            for i in range(100):
                fp.append(pad(str(i), 100*(i%10) + (shift if i < 99 else 0), 100*(i//10)))
        hit, = self.check(part("U1"), part("U2", fp="g"), fp=fp)
        self.assertEqual(hit["reason"], "pad_overlap")
        self.assertAlmostEqual(hit["overlap_area_mil2"], 27*17)
        self.assertEqual(hit["bbox"]["x1"], 900-13.5)

    def test_grid_600_components(self):
        items = []
        for i in range(600):
            layer = 1 + i % 2
            # Stack opposite faces at each site. Repeat one site per face deliberately.
            site = {2: 0, 7: 2}.get(i, i//2)
            x, y = (site % 20 - 10)*160, (site // 20 - 7)*160
            angle = (0, 30, 45, 90, 60)[site % 5]
            items.append(part(f"U{i}", x, y, layer, angle))
            if layer == 1:
                sy = y if i == 14 else y+72
                items.append(row("LINE", f"l{i}", layerId=3, startX=x-15, startY=sy,
                                 endX=x+15, endY=sy))
            else:
                items.append(row("STRING", f"t{i}", layerId=4, x=x, y=y if i == 17 else y+72,
                                 text="A", fontSize=10))
        self.board(*items, fp=slim_footprint())
        layout = extract_pcb_layout(self.root)
        start = time.perf_counter()
        result = check_pcb_layout(layout)
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 1.5)
        self.assertEqual(result["stats"]["components"], 600)
        self.assertEqual(result["issue_counts"], dict(total=4, overlap=2, silkscreen_on_pad=2, silkscreen_overlap=0))
        self.assertCountEqual([(h["side"], h.get("reason", h["code"]), sorted(h["components"]))
                               for h in result["issues"]],
                              [("top", "pad_overlap", ["U0", "U2"]),
                               ("bottom", "pad_overlap", ["U5", "U7"]),
                               ("top", "PCB_SILKSCREEN_ON_PAD", ["U14"]),
                               ("bottom", "PCB_SILKSCREEN_ON_PAD", ["U17"])])

    def test_multiline_silk_text_bbox_and_svg(self):
        labels = [f"L{i}" for i in range(10)]
        text = "L0\r\n\r" + "\n".join(labels[1:])
        self.board(row("STRING", "t", layerId=3, x=0, y=0, fontSize=20,
                       origin="LEFT_TOP", text=text),
                   pad("far", 180, -10), pad("blank", 12, -35), pad("hit", 12, -210))
        layout = extract_pcb_layout(self.root)
        lines = layout["silk_texts"]
        self.assertEqual([g["text"] for g in lines], labels)
        self.assertEqual((lines[7]["id"], lines[7]["line_index"], lines[7]["cy"]), ("t", 8, -210))
        result = check_pcb_layout(layout)
        hit, = [i for i in result["issues"] if i["code"] == "PCB_SILKSCREEN_ON_PAD"]
        self.assertEqual(hit["pad_nums"], ["hit"])
        views = render_pcb_views(layout, result, self.out)
        rendered = {node.text for node in ET.parse(views["overview_svg"]).iterfind(".//{*}text")}
        self.assertTrue(set(labels) <= rendered)

    def test_device_to_footprint_fallback_and_zero_pad_footprint(self):
        self.board(row("COMPONENT", "U1", layerId=1),
                   row("ATTR", "a", parentId="U1", key="Device", value="dev"),
                   part("LOGO", x=300, fp="logo"), line(3, 20, 0, 40),
                   head("device", "dev"), row("META", "m", attributes={"Footprint": "f"}),
                   *footprint(), head("FOOTPRINT", "logo"), row("META", "l", title="Logo"), fp=[])
        layout = extract_pcb_layout(self.root)
        self.assertFalse(any("缺少封装几何" in w for w in layout["warnings"]))
        self.assertEqual([len(c["pads"]) for c in layout["components"]], [2, 0])
        hit, = [i for i in check_pcb_layout(layout)["issues"] if i["code"] == "PCB_SILKSCREEN_ON_PAD"]
        self.assertEqual((hit["target_label"], hit["pad_nums"]), ("U1", ["1"]))

    def test_bottom_silk_mirror_field_compat(self):
        fields = [dict(mirror=True), dict(isMirror=True), dict(mirror=False, isMirror=True)]
        self.board(pad("p", -100, 0),
                   *(row("STRING", str(i), layerId=4, x=i*100, y=0, text="A", **flags)
                     for i, flags in enumerate(fields)))
        self.assertEqual([g["mirror"] for g in extract_pcb_layout(self.root)["silk_texts"]],
                         [True, True, False])

    def test_silk(self):
        text = row("STRING","t",layerId=3,x=10,y=20,text="A<&",fontSize=15)
        hit, = self.check(part("R1"),text,line(3,20,65))
        self.assertEqual(hit["code"],"PCB_SILKSCREEN_ON_PAD")
        self.assertEqual(hit["pad_nums"],["1","2"])
        self.assertEqual(len(hit["silk_samples"]),2)
        self.assertFalse(self.check(part("R1"),line(9,20),line(10,20),line(4,20),line(3,34)))
        self.assertFalse(self.check(part("R1"),fp=footprint("f",80,line(3,31,0,40))))
        hit, = self.check(part("R1",layer=2),fp=footprint("f",80,line(3,25)))
        self.assertEqual(hit["side"],"bottom")

    def test_attr_and_paths(self):
        self.board(row("COMPONENT","k",isMirror=True),
                   row("ATTR","a",parentId="k",key="Footprint",value="f"),
                   row("ATTR","b",parentId="k",key="Designator",value="R7",valueVisible=True,
                       layerId=4,x=10,y=-20),
                   row("POLY","outline",layerId=11,path=["R",0,50,300,100,0,0]),
                   row("ARC","arc",layerId=15,startX=0,startY=0,endX=20,endY=0,angle=-180),
                   row("POLY","p",layerId=1,path=[0,0,"L",20,0,"ARC",180,40,0]),
                   row("VIA","v",centerX=60,centerY=10,holeDiameter=6,viaDiameter=12))
        layout = extract_pcb_layout(self.root)
        self.assertEqual(layout["board_bbox"],dict(x1=0,y1=-50,x2=300,y2=50))
        self.assertEqual(layout["vias"][0]["hole_width"],6)
        self.assertEqual(len(layout["traces"]),2)
        self.assertEqual(check_pcb_layout(layout)["issues"][0]["target_label"],"R7")

    def test_free_pads_and_side_filter(self):
        standalone = row("PAD","free",layerId=12,centerX=10,centerY=20,
                         defaultPad=dict(padType="CIRCLE",width=24,height=24))
        hits = self.check(standalone,line(3,20),line(4,20))
        self.assertEqual({h["side"] for h in hits},{"top","bottom"})
        self.assertEqual({h["target_label"] for h in hits},{"PAD_GRID_0_0"})
        self.assertFalse(self.check(standalone,line(3,20,10,14)))

    def test_no_local_identifiers(self):
        for path in (ROOT/"src/pinbridge_eda/pcb_layout.py", Path(__file__)):
            source = path.read_text(encoding="utf8")
            self.assertNotRegex(source, r"(?i)[a-z]:[\\/]Users[\\/]")
            self.assertNotRegex(source, r"(?:[零0] *幻觉|A[I] *增强)")

    def test_skip(self):
        result = inspect_and_render_pcb_layout(self.root,self.out)
        self.assertTrue(result["pcb_skipped"])
        for obj in (result, result["visual_review"]):
            self.assertIs(obj["visual_review_executed"], False)
            self.assertEqual(obj["visual_review_status"], "skipped")
        self.assertFalse(result["has_pcb"])
        self.assertIsNone(result["overview_svg"])
        self.assertEqual(result["crops"],[])
        self.assertEqual(result["issue_counts"]["total"],0)

    def test_dense_designators_and_natural_silk(self):
        self.board(part("R1001"), part("R1002"), part("R1003", x=10000),
                   row("STRING", "t", layerId=3, x=20, y=22, text="legend", fontSize=15))
        result = inspect_and_render_pcb_layout(self.root, self.out)
        overview = ET.parse(result["overview_svg"])
        crop = ET.parse(result["crops"][0]["path"])
        for ref in ("R1001", "R1002"):
            self.assertNotIn(ref, list(overview.getroot().itertext()))
            self.assertIn(ref, list(crop.getroot().itertext()))
        for svg in (overview, crop):
            self.assertIn("legend", list(svg.getroot().itertext()))
            for label in svg.findall(".//{*}text"):
                self.assertNotIn("lengthAdjust", label.attrib)
                self.assertNotIn("textLength", label.attrib)

    def test_views(self):
        self.board(part("R1"),part("R2"),line(3,20),
                   row("STRING","t",layerId=3,x=900,y=10,text="far<&"))
        result = self.cli("pcb-view","--project",self.root,"--out-dir",self.out,"--max-crops",1)
        self.assertEqual(result["total_issue_count"],3)
        crop, = result["crops"]
        self.assertEqual(crop["tag"],"overlap")
        self.assertNotIn("far",Path(crop["path"]).read_text(encoding="utf8"))
        for path in [result["overview_svg"],crop["path"]]:
            svg = Path(path).read_text(encoding="utf8")
            root = ET.fromstring(svg)
            self.assertEqual(root.tag,"{http://www.w3.org/2000/svg}svg")
            x,y,w,h = map(float,root.get("viewBox").split())
            self.assertGreaterEqual(w,220)
            self.assertIn("stroke-dasharray",svg)
            self.assertIn(" mm",svg)
            if path == crop["path"]:
                b = crop["view_bbox"]
                self.assertEqual((x,w),(b["x1"],b["x2"]-b["x1"]))
                self.assertAlmostEqual(y,-b["y2"]-.06*w)
                self.assertAlmostEqual(h,b["y2"]-b["y1"]+.12*w)

    def test_vision_capable_offline_report(self):
        self.board(part("U1"), line(3, 20))
        layout = extract_pcb_layout(self.root)
        rendered = render_pcb_views(layout, check_pcb_layout(layout), self.out)
        check = inspect_and_render_pcb_layout(self.root, self.out, explicit_supports_vision=True)
        for obj in (rendered, rendered["visual_review"], check, check["visual_review"]):
            self.assertIs(obj["visual_review_executed"], False)
            self.assertEqual(obj["visual_review_status"], "not_executed")
        self.assertIs(check["visual_review"]["supports_vision"], True)
        report = render_markdown_report({"has_pcb": True}, [], layout_check=check)
        self.assertIn("尚未执行 AI 实图视觉复核", report)
        self.assertNotIn(NON_MULTIMODAL_NOTICE_ZH, report)

    def test_cli_and_report(self):
        self.board(part("U1"),line(3,20))
        compact = self.cli("analyze",self.root,"--compact")
        self.assertNotIn("layout_check",compact)
        self.assertNotIn("visual_review",compact)
        review = self.cli("analyze",self.root,"--review")
        self.assertFalse(review["visual_review"]["visual_reviewed"])
        self.assertIs(review["visual_review"]["visual_review_executed"], False)
        self.assertEqual(review["visual_review"]["visual_review_status"], "not_executed")
        self.assertFalse(self.out.exists())
        review = self.cli("analyze",self.root,"--review","--pcb-view-dir",self.out)
        self.assertNotIn("pads",review["layout_check"])
        self.assertIn("PCB_SILKSCREEN_ON_PAD",[d["code"] for d in review["drc_zh"]])
        slim = self.cli("analyze",self.root,"--compact","--pcb-view-dir",self.out)
        self.assertEqual(slim["layout_check"]["issue_counts"]["silkscreen_on_pad"],1)
        self.assertNotIn("silk_lines",slim["layout_check"])
        result = generate_firmware_bundle(self.root,self.out,pcb_view_dir=self.out)
        self.assertTrue(Path(result["files"]["pcb_overview"]).is_file())
        report = Path(result["files"]["report"]).read_text(encoding="utf8")
        self.assertIn(NON_MULTIMODAL_NOTICE_ZH,report)
        self.assertIn("crop_1_silk.svg",report)
        self.assertIn("未执行 PCB 局部实图视觉复核",render_markdown_report({"has_pcb":True},[]))
        self.assertIn("未执行 PCB 局部实图视觉复核",(ROOT/"skills/pinbridge-eda/SKILL.md").read_text(encoding="utf8"))

    def test_models(self):
        providers = self.cli("bench","--list-providers")["providers"]
        self.assertEqual(len(providers),12)
        self.assertEqual(sum(p["supports_vision"] for p in providers),7)
        matrix = json.loads((ROOT/"benchmarks/models_matrix.example.json").read_text(encoding="utf8"))
        self.assertEqual(len(matrix["models"]),17)
        for entry in matrix["models"]:
            result = resolve_model_vision_capability(entry["provider_id"],entry["model"])
            self.assertIsInstance(entry["supports_vision"],bool)
            self.assertIs(result["supports_vision"],entry["supports_vision"])
            self.assertFalse(result["visual_reviewed"])
        self.assertEqual(resolve_model_vision_capability("openai","custom")["supports_vision"],"unknown")
        self.assertIs(resolve_model_vision_capability("deepseek","deepseek-v4",True)["supports_vision"],True)

    def test_silk_text_overlap_top_bottom_and_rotated(self):
        anchor = part("R99", x=900, y=900)
        t1 = row("STRING", "t1", layerId=3, x=100, y=100, text="R10", fontSize=40)
        t2 = row("STRING", "t2", layerId=3, x=110, y=104, text="C12", fontSize=40)
        b1 = row("STRING", "b1", layerId=4, x=100, y=100, text="R10", fontSize=40)
        # 不同面不误报
        self.assertFalse(self.check(anchor, t1, b1))
        # 同面明显互叠命中
        hits = self.check(anchor, t1, t2)
        hit, = [h for h in hits if h["code"] == "PCB_SILKSCREEN_OVERLAP"]
        self.assertEqual((hit["severity"], hit["side"]), ("warning", "top"))
        self.assertEqual(hit["silk_texts"], ["C12", "R10"])
        self.assertGreater(hit["overlap_area_mil2"], 120.0)
        # 底面旋转文本互叠
        br1 = row("STRING", "br1", layerId=4, x=200, y=200, text="U1_RX", fontSize=36, angle=45)
        br2 = row("STRING", "br2", layerId=4, x=205, y=202, text="U2_TX", fontSize=36, angle=-45)
        bhit, = [h for h in self.check(anchor, br1, br2) if h["code"] == "PCB_SILKSCREEN_OVERLAP"]
        self.assertEqual(bhit["side"], "bottom")

    def test_silk_text_overlap_exempts_blank_duplicate_multiline_and_slight_touch(self):
        anchor = part("R99", x=900, y=900)
        # 空白文字与重复图层副本
        blank = row("STRING", "blk", layerId=3, x=100, y=100, text="   ", fontSize=40)
        s1 = row("STRING", "s1", layerId=3, x=100, y=100, text="LED1", fontSize=40)
        dup = row("STRING", "s2", layerId=3, x=102, y=101, text="LED1", fontSize=40)
        self.assertFalse(self.check(anchor, blank, s1, dup))
        # 同一多行文本拆分子行
        multi = row("STRING", "m1", layerId=3, x=300, y=300, text="LINE1\nLINE2", fontSize=40)
        self.assertFalse(self.check(anchor, multi))
        # 轻微擦边（垂直穿透深度 < 10 mil，低于 0.25 * 40）
        e1 = row("STRING", "e1", layerId=3, x=500, y=100, text="R1", fontSize=40)
        e2 = row("STRING", "e2", layerId=3, x=500, y=126, text="R2", fontSize=40)
        self.assertFalse([h for h in self.check(anchor, e1, e2) if h["code"] == "PCB_SILKSCREEN_OVERLAP"])

    def test_silk_text_overlap_exempts_own_large_ic_center_only(self):
        big_fp = [
            head("FOOTPRINT", "big_ic"),
            pad("1", -150, -100), pad("2", 150, -100), pad("3", -150, 100), pad("4", 150, 100),
            row("POLY", "b", layerId=48, path=["R", -160, 120, 320, 240, 0]),
            row("STRING", "cap", layerId=3, x=0, y=0, text="MCU_TOP", fontSize=40),
        ]
        self.board(
            part("U1", x=0, y=0, fp="big_ic"),
            row("ATTR", "d1", parentId="U1", key="Designator", value="U1", valueVisible=True, layerId=3, x=0, y=0, fontSize=40),
            fp=big_fp,
        )
        layout = extract_pcb_layout(self.root)
        # 自身大芯片顶盖位号与封装丝印文字豁免
        self.assertEqual([h for h in check_pcb_layout(layout)["issues"] if h["code"] == "PCB_SILKSCREEN_OVERLAP"], [])
        # 外部独立文字压到大芯片顶盖位号仍命中
        self.board(
            part("U1", x=0, y=0, fp="big_ic"),
            row("ATTR", "d1", parentId="U1", key="Designator", value="U1", valueVisible=True, layerId=3, x=0, y=0, fontSize=40),
            row("STRING", "ext", layerId=3, x=5, y=2, text="BAD_TEXT", fontSize=40),
            fp=big_fp,
        )
        hits = [h for h in check_pcb_layout(extract_pcb_layout(self.root))["issues"] if h["code"] == "PCB_SILKSCREEN_OVERLAP"]
        self.assertGreaterEqual(len(hits), 1)
        self.assertTrue(any("BAD_TEXT" in h["silk_texts"] for h in hits))

    def test_silk_text_overlap_render_repair_brief_and_web(self):
        from pinbridge_eda.repair_brief import build_repair_brief
        from pinbridge_eda.web.services.analysis_pcb import run_layout_check
        sch_file = self.root / "sch" / "main" / "p1.esch2"
        sch_file.parent.mkdir(parents=True, exist_ok=True)
        sch_file.write_text("\n".join([
            head("SCH_PAGE", "p1"),
            row("COMPONENT", "c99", designator="R99", x=100, y=100),
        ]), encoding="utf-8")
        self.board(
            part("R99", x=900, y=900),
            row("STRING", "t1", layerId=3, x=100, y=100, text="PWR_IN", fontSize=40),
            row("STRING", "t2", layerId=3, x=112, y=105, text="GND_RT", fontSize=40),
        )
        res = inspect_and_render_pcb_layout(self.root, self.out)
        self.assertEqual(res["issue_counts"]["silkscreen_overlap"], 1)
        crop, = res["crops"]
        self.assertEqual(crop["tag"], "silktext")
        self.assertEqual(Path(crop["path"]).name, "crop_1_silktext.svg")
        self.assertIn("#fb923c", Path(crop["path"]).read_text(encoding="utf-8"))
        brief = build_repair_brief({"project_name": "demo", "component_count": 1, "project_health": {"has_schematics": True}},
                                   layout_check=res)
        self.assertEqual(brief["p0_blockers"], [])
        self.assertTrue(brief["ready_for_firmware"])
        self.assertEqual([i["code"] for i in brief["p1_warnings"]], ["PCB_SILKSCREEN_OVERLAP"])
        web_res = run_layout_check(str(self.root), kind="pcb")
        self.assertEqual(web_res["items"][0]["rule"], "PCB_SILKSCREEN_OVERLAP")
        self.assertEqual(web_res["items"][0]["name"], "丝印文字互叠")
