"""针对改版语义 Diff 引擎与 Unified Diff 固件补丁生成的单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pinbridge_eda.firmware_gen import render_board_pins_h
from pinbridge_eda.l4_pin_constraints import evaluate_l4_pin_constraints
from pinbridge_eda.diff_engine import (
    _load_snapshot,
    _aggregate_components_by_designator,
    _diff_mcu_and_pins,
    diff_projects,
    render_diff_markdown,
    write_diff_bundle,
)


def _write_eprj3_variant(
    root: Path,
    *,
    name: str = "DemoBoard",
    coord_shift: int = 0,
    ticket_offset: int = 0,
    led_pin: str = "PA0",
    led_footprint: str = "0603",
    led_lcsc_id: str = "C2286",
    add_pullup: bool = False,
) -> Path:
    """构造可控制坐标噪音或真实电气改版的合成 .eprj3 工程。"""
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{name}.eprj3").write_text(
        json.dumps({"name": name, "format": "folder"}, ensure_ascii=False),
        encoding="utf-8",
    )
    sch_dir = root / "sch" / "Schematic1"
    sch_dir.mkdir(parents=True, exist_ok=True)

    t = ticket_offset
    dx = coord_shift
    dy = coord_shift

    # PA0 在符号坐标 (-40, 20)，PA1 在 (-40, 10)
    led_y = 220 + dy if led_pin == "PA0" else 210 + dy
    mcu_x, mcu_y = 200 + dx, 200 + dy
    led_x = 60 + dx

    lines = [
        f'{{"type":"DOCHEAD","ticket":{t + 1}}}||{{"docType":"SYMBOL","uuid":"sym_mcu"}}|',
        f'{{"type":"META","ticket":{t + 2},"id":"META"}}||{{"docType":2}}|',
        f'{{"type":"PIN","ticket":{t + 3},"id":"mp1"}}||{{"x":-40,"y":20,"partId":"u.1"}}|',
        f'{{"type":"ATTR","ticket":{t + 4},"id":"ma1"}}||{{"parentId":"mp1","key":"Pin Number","value":"1"}}|',
        f'{{"type":"ATTR","ticket":{t + 5},"id":"ma2"}}||{{"parentId":"mp1","key":"Pin Name","value":"PA0"}}|',
        f'{{"type":"PIN","ticket":{t + 6},"id":"mp2"}}||{{"x":-40,"y":10,"partId":"u.1"}}|',
        f'{{"type":"ATTR","ticket":{t + 7},"id":"ma3"}}||{{"parentId":"mp2","key":"Pin Number","value":"2"}}|',
        f'{{"type":"ATTR","ticket":{t + 8},"id":"ma4"}}||{{"parentId":"mp2","key":"Pin Name","value":"PA1"}}|',
        f'{{"type":"PIN","ticket":{t + 9},"id":"mp3"}}||{{"x":-40,"y":0,"partId":"u.1"}}|',
        f'{{"type":"ATTR","ticket":{t + 10},"id":"ma5"}}||{{"parentId":"mp3","key":"Pin Number","value":"3"}}|',
        f'{{"type":"ATTR","ticket":{t + 11},"id":"ma6"}}||{{"parentId":"mp3","key":"Pin Name","value":"VCC"}}|',
        f'{{"type":"PIN","ticket":{t + 12},"id":"mp4"}}||{{"x":-40,"y":-10,"partId":"u.1"}}|',
        f'{{"type":"ATTR","ticket":{t + 13},"id":"ma7"}}||{{"parentId":"mp4","key":"Pin Number","value":"4"}}|',
        f'{{"type":"ATTR","ticket":{t + 14},"id":"ma8"}}||{{"parentId":"mp4","key":"Pin Name","value":"GND"}}|',
        f'{{"type":"PIN","ticket":{t + 15},"id":"mp5"}}||{{"x":40,"y":20,"partId":"u.1"}}|',
        f'{{"type":"ATTR","ticket":{t + 16},"id":"ma9"}}||{{"parentId":"mp5","key":"Pin Number","value":"5"}}|',
        f'{{"type":"ATTR","ticket":{t + 17},"id":"ma10"}}||{{"parentId":"mp5","key":"Pin Name","value":"PB6"}}|',
        f'{{"type":"PIN","ticket":{t + 18},"id":"mp6"}}||{{"x":40,"y":10,"partId":"u.1"}}|',
        f'{{"type":"ATTR","ticket":{t + 19},"id":"ma11"}}||{{"parentId":"mp6","key":"Pin Number","value":"6"}}|',
        f'{{"type":"ATTR","ticket":{t + 20},"id":"ma12"}}||{{"parentId":"mp6","key":"Pin Name","value":"PB7"}}|',
        f'{{"type":"PIN","ticket":{t + 21},"id":"mp7"}}||{{"x":40,"y":0,"partId":"u.1"}}|',
        f'{{"type":"ATTR","ticket":{t + 22},"id":"ma13"}}||{{"parentId":"mp7","key":"Pin Number","value":"7"}}|',
        f'{{"type":"ATTR","ticket":{t + 23},"id":"ma14"}}||{{"parentId":"mp7","key":"Pin Name","value":"PA9"}}|',
        f'{{"type":"PIN","ticket":{t + 24},"id":"mp8"}}||{{"x":40,"y":-10,"partId":"u.1"}}|',
        f'{{"type":"ATTR","ticket":{t + 25},"id":"ma15"}}||{{"parentId":"mp8","key":"Pin Number","value":"8"}}|',
        f'{{"type":"ATTR","ticket":{t + 26},"id":"ma16"}}||{{"parentId":"mp8","key":"Pin Name","value":"PA10"}}|',
        f'{{"type":"DOCHEAD","ticket":{t + 30}}}||{{"docType":"SYMBOL","uuid":"sym_2pin"}}|',
        f'{{"type":"META","ticket":{t + 31},"id":"META"}}||{{"docType":2}}|',
        f'{{"type":"PIN","ticket":{t + 32},"id":"tp1"}}||{{"x":-20,"y":0}}|',
        f'{{"type":"ATTR","ticket":{t + 33},"id":"ta1"}}||{{"parentId":"tp1","key":"Pin Number","value":"1"}}|',
        f'{{"type":"ATTR","ticket":{t + 34},"id":"ta2"}}||{{"parentId":"tp1","key":"Pin Name","value":"1"}}|',
        f'{{"type":"PIN","ticket":{t + 35},"id":"tp2"}}||{{"x":20,"y":0}}|',
        f'{{"type":"ATTR","ticket":{t + 36},"id":"ta3"}}||{{"parentId":"tp2","key":"Pin Number","value":"2"}}|',
        f'{{"type":"ATTR","ticket":{t + 37},"id":"ta4"}}||{{"parentId":"tp2","key":"Pin Name","value":"2"}}|',
        f'{{"type":"DOCHEAD","ticket":{t + 40}}}||{{"docType":"SCH_PAGE"}}|',
        f'{{"type":"META","ticket":{t + 41},"id":"META"}}||{{"title":"P1"}}|',
        f'{{"type":"COMPONENT","ticket":{t + 42},"id":"c_u1_{t}"}}||{{"x":{mcu_x},"y":{mcu_y},"rotation":0,"isMirror":false}}|',
        f'{{"type":"ATTR","ticket":{t + 43},"id":"cu1_1"}}||{{"parentId":"c_u1_{t}","key":"Designator","value":"U1"}}|',
        f'{{"type":"ATTR","ticket":{t + 44},"id":"cu1_2"}}||{{"parentId":"c_u1_{t}","key":"Manufacturer Part","value":"STM32F103C8T6"}}|',
        f'{{"type":"ATTR","ticket":{t + 45},"id":"cu1_3"}}||{{"parentId":"c_u1_{t}","key":"CPU Core","value":"ARM Cortex-M3"}}|',
        f'{{"type":"ATTR","ticket":{t + 46},"id":"cu1_4"}}||{{"parentId":"c_u1_{t}","key":"Symbol","value":"sym_mcu"}}|',
        f'{{"type":"ATTR","ticket":{t + 47},"id":"cu1_5"}}||{{"parentId":"c_u1_{t}","key":"Supplier Footprint","value":"LQFP-48"}}|',
        f'{{"type":"ATTR","ticket":{t + 48},"id":"cu1_6"}}||{{"parentId":"c_u1_{t}","key":"Supplier Part","value":"C8734"}}|',
        f'{{"type":"COMPONENT","ticket":{t + 50},"id":"c_led_{t}"}}||{{"x":{led_x},"y":{led_y},"rotation":0}}|',
        f'{{"type":"ATTR","ticket":{t + 51},"id":"cl_1"}}||{{"parentId":"c_led_{t}","key":"Designator","value":"LED1"}}|',
        f'{{"type":"ATTR","ticket":{t + 52},"id":"cl_2"}}||{{"parentId":"c_led_{t}","key":"Value","value":"RED_LED"}}|',
        f'{{"type":"ATTR","ticket":{t + 53},"id":"cl_3"}}||{{"parentId":"c_led_{t}","key":"Symbol","value":"sym_2pin"}}|',
        f'{{"type":"ATTR","ticket":{t + 54},"id":"cl_4"}}||{{"parentId":"c_led_{t}","key":"Supplier Footprint","value":"{led_footprint}"}}|',
        f'{{"type":"ATTR","ticket":{t + 55},"id":"cl_5"}}||{{"parentId":"c_led_{t}","key":"Supplier Part","value":"{led_lcsc_id}"}}|',
        f'{{"type":"WIRE","ticket":{t + 60},"id":"w_led"}}||{{"zIndex":1}}|',
        f'{{"type":"LINE","ticket":{t + 61},"id":"l_led"}}||{{"startX":{led_x + 20},"startY":{led_y},"endX":{mcu_x - 40},"endY":{led_y},"lineGroup":"w_led"}}|',
        f'{{"type":"ATTR","ticket":{t + 62},"id":"wa_led"}}||{{"parentId":"w_led","key":"NET","value":"LED_STATUS"}}|',
    ]

    if add_pullup:
        rx = mcu_x + 100
        ry = mcu_y + 20
        lines.extend(
            [
                f'{{"type":"COMPONENT","ticket":{t + 70},"id":"c_rpu"}}||{{"x":{rx},"y":{ry},"rotation":0}}|',
                f'{{"type":"ATTR","ticket":{t + 71},"id":"rp_1"}}||{{"parentId":"c_rpu","key":"Designator","value":"R_PU"}}|',
                f'{{"type":"ATTR","ticket":{t + 72},"id":"rp_2"}}||{{"parentId":"c_rpu","key":"Value","value":"10k"}}|',
                f'{{"type":"ATTR","ticket":{t + 73},"id":"rp_3"}}||{{"parentId":"c_rpu","key":"Symbol","value":"sym_2pin"}}|',
                f'{{"type":"ATTR","ticket":{t + 74},"id":"rp_4"}}||{{"parentId":"c_rpu","key":"Supplier Footprint","value":"0402"}}|',
                f'{{"type":"ATTR","ticket":{t + 75},"id":"rp_5"}}||{{"parentId":"c_rpu","key":"Supplier Part","value":"C25744"}}|',
                f'{{"type":"WIRE","ticket":{t + 76},"id":"w_scl"}}||{{"zIndex":1}}|',
                f'{{"type":"LINE","ticket":{t + 77},"id":"l_scl"}}||{{"startX":{mcu_x + 40},"startY":{ry},"endX":{rx - 20},"endY":{ry},"lineGroup":"w_scl"}}|',
                f'{{"type":"ATTR","ticket":{t + 78},"id":"wa_scl"}}||{{"parentId":"w_scl","key":"NET","value":"I2C_SCL"}}|',
            ]
        )

    (sch_dir / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


class TestDiffEngine(unittest.TestCase):
    def test_passive_nets_pin_metadata_and_value(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old, new = [_write_eprj3_variant(Path(tmp) / v, add_pullup=True) for v in ("old", "new")]
            page = Path("sch/Schematic1/P1.esch2")
            original = (old / page).read_text("utf8")
            (new / page).write_text(original.replace("PA0", "PA3"), "utf8")
            result = diff_projects(old, new)
            self.assertTrue(result["has_semantic_changes"])
            self.assertEqual(result["pin_changes"][0]["change"], "pin_metadata_changed")
            self.assertIn("PA3", result["header_patch"])

            (new / page).write_text(original.replace("10k", "4.7k"), "utf8")
            result = diff_projects(old, new)
            self.assertTrue(result["has_semantic_changes"])
            self.assertEqual(result["component_changes"][0]["fields"]["value"],
                             {"before": "10k", "after": "4.7k"})

            (new / page).write_text(original.replace("PA0", "PA3").replace("R_PU", "LED1"), "utf8")
            result = diff_projects(old, new)
            self.assertIn("DUPLICATE_DESIGNATOR", {w["code"] for w in result["warnings"]})
            self.assertFalse(result["header_patch"])

            passive = (_write_eprj3_variant(old) / page).read_text("utf8")
            passive = passive.replace("U1", "J1").replace("STM32F103C8T6", "Connector").replace("CPU Core", "Note")
            for auto in (False, True):
                text = "\n".join(line for line in passive.splitlines() if not auto or "wa_led" not in line)
                (old / page).write_text(text, "utf8")
                (new / page).write_text(text.replace("220", "210"), "utf8")
                result = diff_projects(old, new)
                self.assertTrue(result["has_semantic_changes"])
                self.assertFalse(result["pin_changes"])
                if auto:
                    self.assertIn("J1", result["highlight_targets"]["components"])
                    self.assertEqual(len(result["auto_net_changes"]), 2)
                else:
                    self.assertEqual(result["net_changes"], [{"net": "LED_STATUS", "change": "modified",
                                      "added_pins": ["J1.2"], "removed_pins": ["J1.1"]}])
                    self.assertIn("LED_STATUS", result["highlight_targets"]["nets"])

    def test_board_isolation_and_orphan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old, new = [_write_eprj3_variant(Path(tmp) / v) for v in ("old", "new")]
            for root in (old, new):
                profile = {"boards": {"a": {"title": "BoardA"}, "b": {"title": "BoardB"}},
                           "schematics": {"1": {"name": "Schematic1", "board": "a"},
                                          "2": {"name": "Schematic2", "board": "b"}}}
                (root / "DemoBoard.eprj3").write_text(json.dumps({"profile": profile}), "utf8")
                other = root / "sch/Schematic2/P1.esch2"
                other.parent.mkdir()
                text = (root / "sch/Schematic1/P1.esch2").read_text("utf8")
                other.write_text(text if root == old else text.replace("PA0", "PA3"), "utf8")
            result = diff_projects(old, new, board="BoardA")
            self.assertEqual(result["v1_selected_board"], "BoardA")
            self.assertFalse(result["has_semantic_changes"])
            self.assertTrue(diff_projects(old, new, board="BoardB")["header_patch"])
            profile["boards"]["a"]["title"] = "RenamedA"
            profile["boards"]["b"]["title"] = "RenamedB"
            (new / "DemoBoard.eprj3").write_text(json.dumps({"profile": profile}), "utf8")
            result = diff_projects(old, new)
            self.assertIn("BOARD_MISMATCH", {w["code"] for w in result["warnings"]})
            self.assertEqual(result["header_patch"], "")
            orphan = Path(tmp) / "empty/demo.eprj3"
            orphan.parent.mkdir()
            orphan.write_text("{}", "utf8")
            with self.assertRaises(ValueError):
                diff_projects(old, orphan)

    def test_noise_only_changes_produce_zero_semantic_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            v1 = _write_eprj3_variant(Path(tmp) / "v1", name="NoiseBoard", coord_shift=0, ticket_offset=0)
            v2 = _write_eprj3_variant(Path(tmp) / "v2", name="NoiseBoard", coord_shift=350, ticket_offset=5000)

            res = diff_projects(v1, v2)
            self.assertFalse(res["has_semantic_changes"])
            self.assertEqual(res["component_changes"], [])
            self.assertEqual(res["pin_changes"], [])
            self.assertEqual(res["remapped_signals"], [])
            self.assertEqual(res["net_changes"], [])
            self.assertEqual(res["header_patch"], "")
            self.assertEqual(res["highlight_targets"], {"components": [], "nets": []})

    def test_semantic_pin_remap_bom_change_and_patch_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            v1 = _write_eprj3_variant(root / "v1", name="RevBoard", led_pin="PA0", led_footprint="0603")
            v2 = _write_eprj3_variant(
                root / "v2",
                name="RevBoard",
                coord_shift=120,
                ticket_offset=900,
                led_pin="PA1",
                led_footprint="0805",
                add_pullup=True,
            )
            out_dir = root / "diff_out"
            res = write_diff_bundle(v1, v2, out_dir)

            self.assertTrue(res["has_semantic_changes"])
            self.assertEqual(len(res["remapped_signals"]), 1)
            remap = res["remapped_signals"][0]
            self.assertEqual(remap["net"], "LED_STATUS")
            self.assertEqual(remap["from_pin"], "1")
            self.assertEqual(remap["to_pin"], "2")

            comp_map = {c["designator"]: c for c in res["component_changes"]}
            self.assertEqual(comp_map["R_PU"]["change"], "added")
            self.assertEqual(comp_map["LED1"]["change"], "modified")
            self.assertEqual(comp_map["LED1"]["fields"]["footprint"], {"before": "0603", "after": "0805"})

            self.assertIn("U1", res["highlight_targets"]["components"])
            self.assertIn("LED1", res["highlight_targets"]["components"])
            self.assertIn("R_PU", res["highlight_targets"]["components"])
            self.assertIn("LED_STATUS", res["highlight_targets"]["nets"])
            self.assertIn("I2C_SCL", res["highlight_targets"]["nets"])

            self.assertIn("--- a/board_pins.h", res["header_patch"])
            self.assertIn("+++ b/board_pins.h", res["header_patch"])
            self.assertIn("PIN_LED_STATUS_NUM", res["header_patch"])
            self.assertIn("声明：当前对比基于原理图提取的符号脚号与网络拓扑", res["header_patch"])
            self.assertGreater(res["patch_lines_added"], 0)
            self.assertGreater(res["patch_lines_removed"], 0)

            self.assertTrue((out_dir / "diff_report.md").is_file())
            self.assertTrue((out_dir / "diff_summary.json").is_file())
            self.assertTrue((out_dir / "board_pins.patch").is_file())

            md_text = render_diff_markdown(res)
            self.assertIn("信号换脚清单", md_text)
            self.assertIn("LED_STATUS", md_text)
            self.assertIn("FOOTPRINT_LCSC_MISMATCH", md_text)
            self.assertEqual(len(res["warnings"]), 1)
            self.assertEqual(res["warnings"][0]["code"], "FOOTPRINT_LCSC_MISMATCH")
            self.assertEqual(res["warnings"][0]["designator"], "LED1")

            # 若同步更换了立创 C 码，不应误报 FOOTPRINT_LCSC_MISMATCH
            v2_synced = _write_eprj3_variant(
                root / "v2_synced",
                name="RevBoard",
                led_pin="PA1",
                led_footprint="0805",
                led_lcsc_id="C84256",
            )
            synced_res = diff_projects(v1, v2_synced)
            self.assertEqual(synced_res["warnings"], [])

            report_only_dir = root / "diff_report_only"
            ro_res = write_diff_bundle(v1, v2, report_only_dir, report_only=True)
            self.assertTrue(ro_res["report_only"])
            self.assertEqual(ro_res["header_patch"], "")
            self.assertNotIn("patch", ro_res["files"])
            self.assertFalse((report_only_dir / "board_pins.patch").exists())
            self.assertTrue((report_only_dir / "diff_report.md").is_file())
            self.assertTrue((report_only_dir / "diff_summary.json").is_file())
            self.assertIn("--report-only", (report_only_dir / "diff_report.md").read_text(encoding="utf-8"))


class TestRevisionAccuracy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.old, self.new = [_write_eprj3_variant(Path(tmp.name) / v, add_pullup=True) for v in ("v1", "v2")]
        self.page = Path("sch/Schematic1/P1.esch2")
        self.original = (self.old / self.page).read_text("utf8")

    def compare(self, text):
        (self.new / self.page).write_text(text, "utf8")
        return diff_projects(self.old, self.new)

    def test_json_contract_and_legacy_render(self):
        result = self.compare(self.original)
        self.assertEqual(set(result), set("""
            v1_selected_board v2_selected_board auto_net_changes v1_project v2_project has_semantic_changes
            summary_counts mcu_change component_changes warnings pin_changes remapped_signals net_changes
            highlight_targets report_only header_patch patch_lines_added patch_lines_removed
        """.split()))
        legacy = ("component_changes", "pin_changes", "remapped_signals", "net_changes", "warnings")
        result["summary_counts"] = {k: result["summary_counts"][k] for k in legacy}
        self.assertIn("变更总览", render_diff_markdown(result))

    def test_shift_counts_once_per_designator(self):
        _write_eprj3_variant(self.new, add_pullup=True, coord_shift=200, ticket_offset=100)
        result = diff_projects(self.old, self.new)
        self.assertFalse(result["has_semantic_changes"])
        self.assertEqual(result["summary_counts"]["ignored_movements"], 3)
        self.assertIn("纯位移忽略", render_diff_markdown(result))

    def test_ticket_changes_alone_are_not_motion(self):
        _write_eprj3_variant(self.new, add_pullup=True, ticket_offset=100)
        result = diff_projects(self.old, self.new)
        self.assertEqual(result["summary_counts"]["ignored_movements"], 0)
        self.assertFalse(result["has_semantic_changes"])

    def test_value_change_does_not_create_phantom_pin_change(self):
        result = self.compare(self.original.replace("10k", "4.7k"))
        self.assertEqual(result["pin_changes"], [])
        self.assertEqual(result["highlight_targets"]["components"], ["R_PU"])
        self.assertEqual(result["header_patch"], "")
        self.assertEqual(result["warnings"][0]["code"], "VALUE_LCSC_MISMATCH")
        self.assertEqual(result["summary_counts"]["passive_value_changes"], 1)
        self.assertEqual(result["summary_counts"]["lcsc_mismatches"], 1)
        self.assertIn("阻容值变更", render_diff_markdown(result))

    def test_explicit_header_retains_peer_comment_diff(self):
        header = self.old.parent / "old.h"
        header.write_text(render_board_pins_h(_load_snapshot(self.old)["analysis"]), "utf8")
        self.compare(self.original.replace("10k", "1k"))
        result = diff_projects(self.old, self.new, v1_header_path=header)
        self.assertIn("R_PU.1(1k)", result["header_patch"])

    def test_i2c_pullup_from_schematic_reaches_l4(self):
        rail = (
            '{"type":"WIRE","ticket":90,"id":"w_pwr"}||{}|\n'
            '{"type":"LINE","ticket":91,"id":"l_pwr"}||'
            '{"startX":320,"startY":220,"endX":350,"endY":220,"lineGroup":"w_pwr"}|\n'
            '{"type":"ATTR","ticket":92,"id":"w_attr"}||{"parentId":"w_pwr","key":"NET","value":"+5V"}|\n'
        )
        (self.new / self.page).write_text(self.original + rail, "utf8")
        mcu = _load_snapshot(self.new)["analysis"]["mcu"]
        warning, = evaluate_l4_pin_constraints(mcu)["warnings"]
        self.assertEqual(warning["rule_id"], "L4_STM32F1_I2C_5V_PULLUP")
        self.assertEqual(warning["net"], "I2C_SCL")

    def test_synced_batch_changes_with_motion(self):
        _write_eprj3_variant(self.new, add_pullup=True, coord_shift=200,
                             led_footprint="0805", led_lcsc_id="C84256")
        text = (self.new / self.page).read_text("utf8").replace("10k", "4.7k").replace("C25744", "C123")
        result = self.compare(text)
        counts = result["summary_counts"]
        self.assertEqual((counts["lcsc_changes"], counts["footprint_changes"], counts["ignored_movements"]), (2, 1, 1))
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["pin_changes"], [])

    def test_simultaneous_package_and_value_mismatch_once(self):
        result = self.compare(self.original.replace("0402", "0603").replace("10k", "1k"))
        warning, = result["warnings"]
        self.assertEqual(warning["code"], "FOOTPRINT_LCSC_MISMATCH")
        self.assertEqual(result["summary_counts"]["lcsc_mismatches"], 1)
        self.assertEqual(result["component_changes"][0]["severity"], "warning")

    def test_lcsc_only_change_and_case_noise(self):
        result = self.compare(self.original.replace("C25744", "c25744"))
        self.assertFalse(result["has_semantic_changes"])
        result = self.compare(self.original.replace("C25744", "C123"))
        self.assertEqual(result["summary_counts"]["lcsc_changes"], 1)
        self.assertEqual(result["warnings"], [])

    def test_resistor_units_and_case_sensitive_prefixes(self):
        result = self.compare(self.original.replace("10k", "10000 Ω"))
        self.assertFalse(result["has_semantic_changes"])
        (self.old / self.page).write_text(self.original.replace("10k", "1M"), "utf8")
        result = self.compare(self.original.replace("10k", "1m"))
        self.assertEqual(result["summary_counts"]["passive_value_changes"], 1)

    def test_capacitor_units_and_actual_value_change(self):
        text = self.original.replace("R_PU", "C1").replace("10k", "100nF")
        (self.old / self.page).write_text(text, "utf8")
        self.assertFalse(self.compare(text.replace("100nF", "0.1µF"))["has_semantic_changes"])
        result = self.compare(text.replace("100nF", "10nF"))
        self.assertEqual(result["summary_counts"]["passive_value_changes"], 1)

    def test_sheet_order_and_local_ids_do_not_matter(self):
        first = self.original
        second = first.replace("U1", "J2").replace("STM32F103C8T6", "Connector").replace("CPU Core", "Note")
        second = second.replace("LED1", "LED2").replace("R_PU", "R2").replace("P1", "P2")
        second = "\n".join(line for line in second.splitlines() if "wa_led" not in line)
        for root, pages in ((self.old, (first, second)), (self.new, (second, first))):
            for page, data in zip(("P1", "P2"), pages):
                (root / self.page).with_name(page + ".esch2").write_text(data, "utf8")
        result = diff_projects(self.old, self.new)
        self.assertFalse(result["has_semantic_changes"], result)
        self.assertEqual(result["summary_counts"]["ignored_movements"], 0)
        result = self.compare(second.replace("10k", "1k"))
        self.assertEqual([ch["designator"] for ch in result["component_changes"]], ["R2"])
        self.assertEqual(result["pin_changes"], [])

    def test_multi_unit_field_order_and_late_change(self):
        def aggregate(names):
            return _aggregate_components_by_designator({
                "components": {n: {"designator": "U2", "name": name} for n, name in enumerate(names)}
            })
        self.assertEqual(aggregate(["A", "B"]), aggregate(["B", "A"]))
        self.assertNotEqual(aggregate(["A", "B"]), aggregate(["A", "C"]))

    def remaps(self, before, after):
        def snapshot(numbers):
            pins = [{"pin_num": str(n), "pin_name": f"IO{n}", "role": "GPIO", "net": "BUS"} for n in numbers]
            return {"analysis": {"mcu": {"name": "Custom", "designator": "U1", "pins": pins}},
                    "topology": {"nets": {"BUS": {}}}}
        return _diff_mcu_and_pins(snapshot(before), snapshot(after))[2]

    def test_shared_signal_reorder_fanout_or_ambiguous(self):
        for after in ([2, 1], [2], [3, 1, 2], [3, 4]):
            self.assertEqual(self.remaps([1, 2], after), [])

    def test_shared_signal_unique_remap(self):
        change, = self.remaps([1, 2], [1, 3])
        self.assertEqual((change["from_pin"], change["to_pin"], change["severity"]), ("2", "3", "high"))

    def test_remap_not_counted_as_movement(self):
        _write_eprj3_variant(self.new, add_pullup=True, coord_shift=100, led_pin="PA1")
        result = diff_projects(self.old, self.new)
        self.assertEqual(result["summary_counts"]["high_risk_remaps"], 1)
        self.assertEqual(result["summary_counts"]["ignored_movements"], 1)
        self.assertIn("高危换脚", render_diff_markdown(result))


if __name__ == "__main__":
    unittest.main()
