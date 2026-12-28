"""离线合成网表，经 MCU 引脚提取验证 STC51 关断映射。"""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda.firmware_gen import generate_firmware_bundle
from pinbridge_eda.hal_adapters import _safe_off_level_8051, render_stc51_hal_c
from pinbridge_eda.topology.polarity_analyzer import _classify_component_kind
from pinbridge_eda.topology_engine import extract_mcu_pinmap


def _component(des, name, terminals, **attrs):
    # 离散器件以符号端子名作标识，不假设具体封装的脚序。
    pins = [dict(pin_num=key, pin_name=key, net=net) for key, net in terminals]
    return dict(id=des, designator=des, name=name, pins=pins, attributes=attrs)


def _res(des, value, left, right):
    return _component(des, value, [("1", left), ("2", right)])


def _q(model, control, load, ref, names="BCE", **attrs):
    return _component("Q1", model, zip(names, (control, load, ref)), **attrs)


def _analysis(signals, *parts):
    mcu = _component("U1", "STC89C52RC", [(f"P1.{i}", net) for i, net in enumerate(signals)])
    for i, pin in enumerate(mcu["pins"], 1):
        pin["pin_num"] = str(i)
    topology = {"components": {}, "nets": {}}
    for comp in (mcu, *parts):
        des = comp["designator"]
        topology["components"][des] = comp
        for pin in comp["pins"]:
            if pin["net"]:
                net = topology["nets"].setdefault(pin["net"], {"pins": []})
                net["pins"].append(dict(pin, comp_id=des, designator=des, comp_name=comp["name"]))
    return {"project_name": "SwitchFixture", "mcu": extract_mcu_pinmap(topology, "U1")}


class TransistorDriveTests(unittest.TestCase):
    def _check(self, polarity, *parts, signal="CTRL"):
        analysis = _analysis([signal], *parts)
        pin, = analysis["mcu"]["pins"]
        self.assertEqual(pin["active_polarity"], polarity, pin)
        self.assertEqual(pin["drive_hints"], [] if polarity == "UNKNOWN" else [polarity.lower()])
        level = 0 if polarity == "ACTIVE_HIGH" else 1
        self.assertIn(f'0x01U, {level}U, "{signal}" }}', render_stc51_hal_c(analysis))
        return pin["polarity_summary"]

    def _low_side(self, model, roles, load, des, device):
        summary = self._check(
            "ACTIVE_HIGH", _res("R1", "1k", "CTRL", "BIAS"), _res("R2", "100k", "BIAS", "GND"),
            _q(model, "BIAS", load, "GND", roles), _component(des, device, [("+", "VCC"), ("-", load)]),
        )
        for token in ("R1(1k)", "R2(100k)", "下拉", model, "Q1", load, "低侧", "高电平有效"):
            self.assertIn(token, summary)
        return summary

    def test_npn_buzzer(self):
        self.assertIn("发射极直接接地", self._low_side("S8050", "BCE", "BZ_NEG", "BZ1", "Buzzer"))

    def test_lcsc_complementary_part_does_not_override_s8050(self):
        attrs = {"Manufacturer Part": "S8050-TO-92", "LCSC Part Name": "S8050 NPN 三极管，与 S8550 互补"}
        summary = self._check(
            "ACTIVE_HIGH", _res("R1", "1k", "BUZZER_CTRL", "BIAS"),
            _q("S8050-TO-92", "BIAS", "BZ_NEG", "GND", **attrs),
            _component("BZ1", "Buzzer", [("+", "VCC"), ("-", "BZ_NEG")]), signal="BUZZER_CTRL",
        )
        self.assertIn("低侧", summary)

    def test_same_tier_polarity_conflicts_remain_unknown(self):
        for attrs in ({"Value": "S8050", "Comment": "S8550", "Description": "NPN"},
                      {"LCSC Part Name": "S8050", "Description": "与 S8550 互补"}):
            with self.subTest(attrs=attrs):
                self._check("UNKNOWN", _q("Q", "CTRL", "LOAD", "GND", **attrs))

    def test_nmos_fan(self):
        self.assertIn("源极直接接地", self._low_side("IRL540N", "GDS", "FAN_NEG", "FAN1", "Fan"))

    def test_relay_and_sense_resistor(self):
        for model, roles in (("2N2222", "BCE"), ("MMBT3904", ("base", "Collector", "EMITTER")),
                             ("AO3400A", ("g1", "d1", "s1"))):
            with self.subTest(model=model):
                summary = self._check(
                    "ACTIVE_HIGH", _q(model, "CTRL", "COIL", "SENSE", roles),
                    _res("R3", "0R1", "SENSE", "GND"),
                    _component("K1", "Relay", [("A", "VCC"), ("B", "COIL")]),
                )
                self.assertIn("经 R3(0R1) 接地", summary)

    def test_pnp_high_side(self):
        for model in ("S8550", "MMBT3906"):
            with self.subTest(model=model):
                summary = self._check("ACTIVE_LOW", _q(model, "CTRL", "LOAD", "VCC"))
                self.assertIn("高侧", summary)
                self.assertIn("低电平有效", summary)

    def test_pmos_high_side_with_pullup(self):
        summary = self._check("ACTIVE_LOW", _q("AO3401", "CTRL", "LOAD", "5V", "GDS"),
                              _res("R1", "100k", "CTRL", "5V"))
        self.assertIn("源极直接接 5V", summary)
        self.assertIn("上拉至 5V", summary)
        summary = self._check("ACTIVE_LOW", _q("P-CH switch", "GATE", "LOAD", "SRC", "GDS"),
                              _res("R1", "1k", "CTRL", "GATE"), _res("R2", "100k", "GATE", "5V"),
                              _res("R3", "0R", "SRC", "5V"))
        self.assertIn("经 R3(0R) 接 5V", summary)
        self.assertIn("R2(100k) 上拉至 5V", summary)

    def test_led_sink_direct_and_series(self):
        for cathode in ("CTRL", "LED_K"):
            with self.subTest(cathode=cathode):
                parts = [_component("LED1", "Red", [("K", cathode), ("A", "VCC")])]
                if cathode != "CTRL":
                    parts.append(_res("R1", "330", "CTRL", cathode))
                self._check("ACTIVE_LOW", *parts)

    def test_wrong_rail_conflicts(self):
        for model, roles, rail in (("PNP", "BCE", "GND"), ("NPN", "BCE", "VCC"),
                                   ("P-MOS", "GDS", "GND"), ("N-Channel", "GDS", "5V")):
            with self.subTest(model=model):
                self.assertIn("冲突", self._check("UNKNOWN", _q(model, "CTRL", "LOAD", rail, roles)))

    def test_non_control_and_invalid_outputs(self):
        for model, roles, ref in (("S8050", "BCE", "GND"), ("AO3401", "GDS", "5V")):
            for nets in (("BIAS", "CTRL", ref), ("BIAS", "LOAD", "CTRL"),
                         ("CTRL", ref, ref), ("CTRL", None, ref)):
                with self.subTest(model=model, nets=nets):
                    self._check("UNKNOWN", _q(model, *nets, roles))

    def test_ambiguous_parts_and_wrong_roles(self):
        for model, roles in (("Q", "BCE"), ("PNP NPN", "BCE"), ("XS8050", "BCE"), ("80500", "BCE"),
                             ("NPN", "GDS"), ("AO3400", "GDX"), ("2N2222A", "BCC")):
            with self.subTest(model=model):
                self._check("UNKNOWN", _q(model, "CTRL", "LOAD", "GND", roles))
        self._check("UNKNOWN", _q("S8050", "CTRL", "LOAD", "GND", DNP=True))
        self._check("UNKNOWN", _q("NPN", "CTRL", "LOAD", "SENSE"),
                    _res("R1", "1k", "SENSE", "5V"), _res("R2", "1k", "SENSE", "GND"))
        self._check("UNKNOWN", _q("Q switch", "CTRL", "LOAD", "GND"))
        for des in ("R1", "U2"):
            self._check("UNKNOWN", dict(_q("NPN", "CTRL", "LOAD", "GND"), designator=des, id=des))

    def test_attribute_models_and_role_aliases(self):
        for field, value, names in (
            ("Value", "S8050-SOT23", ("B1", "C1", "E1")), ("Comment", "2N2222A", "BCE"),
            ("Description", "N_CHANNEL", ("Gate", "Drain", "Source")), ("LCSC Part Name", "NMOS", "GDS"),
            ("Manufacturer Part", "SS8050", "BCE"), ("DeviceName", "N MOSFET", "GDS"),
        ):
            with self.subTest(field=field):
                part = _q("Q", "CTRL", "LOAD", "GND", names, **{field: value})
                self.assertEqual(_classify_component_kind(part), "OTHER")
                self.assertIn(value.split("-")[0], self._check("ACTIVE_HIGH", part))

    def test_safe_off_precedence_and_legacy_hints(self):
        high = {"drive_hints": ["active_high"]}
        self.assertEqual(_safe_off_level_8051(high), 0)
        self.assertEqual(_safe_off_level_8051(dict(high, active_polarity="")), 0)
        self.assertEqual(_safe_off_level_8051(dict(high, active_polarity="UNKNOWN")), 1)
        self.assertEqual(_safe_off_level_8051(dict(high, active_polarity="ACTIVE_LOW")), 1)
        self.assertEqual(_safe_off_level_8051(dict(high, active_polarity="ACTIVE_HIGH", role="BUTTON")), 1)
        self.assertEqual(_safe_off_level_8051({"drive_hints": ["active_high", "active_low"]}), 1)
        self.assertEqual(_safe_off_level_8051({}), 1)

    def test_mixed_board_stc51_bundle(self):
        analysis = _analysis(
            ["BUZZ", "FAN", "HIGH_SIDE", "LED_RED", "SPARE"],
            _res("R1", "1k", "BUZZ", "BASE"), _q("S8050", "BASE", "BZ_NEG", "GND"),
            _component("Q2", "IRL540N", [("G", "FAN"), ("D", "FAN_NEG"), ("S", "GND")]),
            _component("Q3", "AO3401", [("G", "HIGH_SIDE"), ("D", "LOAD"), ("S", "5V")]),
            _component("LED1", "Red", [("K", "LED_RED"), ("A", "VCC")]),
        )
        with tempfile.TemporaryDirectory() as tmp, patch("pinbridge_eda.firmware_gen.analyze_project", return_value=analysis):
            out = Path(tmp) / "out"
            result = generate_firmware_bundle(tmp, out, hal_target="stc51")
            self.assertTrue(result["ok"], result.get("syntax_check"))
            source = (out / "hal" / "stc51_hal.c").read_text(encoding="utf-8")
            for i, (net, off) in enumerate((("BUZZ", 0), ("FAN", 0), ("HIGH_SIDE", 1), ("LED_RED", 1), ("SPARE", 1))):
                self.assertIn(f'1U, 0x{1 << i:02X}U, {off}U, "{net}" }}', source)
            if shutil.which("sdcc"):
                check = result["syntax_check"]["hal_verification"]
                self.assertTrue(check["compiler_checked"])
                self.assertEqual(check["compiler"], "sdcc")
