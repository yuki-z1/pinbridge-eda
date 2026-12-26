"""Offline regressions built from synthetic document records, nets and display labels."""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from pinbridge_eda import epro2_loader as loader
from pinbridge_eda.eprj3_parser import parse_eprj3_project
from pinbridge_eda.l4_pin_constraints import evaluate_l4_pin_constraints
from pinbridge_eda.pinout_preview import build_pinout_preview
from pinbridge_eda.topology.diagnostics_rules import run_schematic_diagnostics
from pinbridge_eda.topology.mcu_classifier import extract_mcu_pinmap
from pinbridge_eda.topology.signal_rules import _classify_signal_role, _is_software_gpio


def record(kind, ticket=None, **data):
    outer = {"type": kind}
    if ticket is not None:
        outer["ticket"] = ticket
    return json.dumps(outer) + "||" + json.dumps(data) + "|\n"


def head(kind, ticket, **changes):
    fields = dict(docType=kind, uuid=kind.lower(), client="synthetic", version="1", updateTime=7)
    return record("DOCHEAD", ticket, **{**fields, **changes})


class SnapshotTests(unittest.TestCase):
    def test_incrementing_headers_resolve_one_page_and_library(self):
        stream = head("SCH", 3) + head("SCH", 4) + record("META", 5, title="Root")
        for kind in ("SYMBOL", "FOOTPRINT", "DEVICE"):
            stream += head(kind, 1) + head(kind, 2)
            stream += record("DOCHEAD", docType=kind, uuid=kind.lower(), client="0123456789abcdef")
            stream += record("META", title=kind, attributes={"Symbol": "symbol", "Footprint": "footprint"})
        stream += head("SCH_PAGE", 6) + head("SCH_PAGE", 7)
        stream += record("META", 8, schematic="sch", title="Child")
        stream += record("DOCHEAD", docType="SCH_PAGE", uuid="sch_page", client="fedcba9876543210", version="1", updateTime=7)
        stream += record("COMPONENT", 9, designator="R1", attrs={"Device": "device"})
        stream += head("PCB", 1) + head("PCB", 2) + record("META", 3, title="Layout")
        stream += record("DOCHEAD", docType="BLOB", uuid="BLOB", client="1111222233334444", version="1")
        stream += record("BLOB", 1, id="b1", content="data:image/svg+xml;base64,AA==")
        stream += record("DOCHEAD", 10, docType="BLOB", uuid="BLOB", client="synthetic", version="2")
        stream += record("BLOB", 11, id="b2", content="data:image/png;base64,BB==")
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "test.epro2"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("test.epru", stream)
            with loader.open_epro2_as_eprj3_dir(archive) as root:
                page, = (root / "sch").glob("*/*.esch2")
                self.assertEqual((page.parent.name, page.stem), ("Root", "Child"))
                self.assertEqual(page.read_text(encoding="utf-8").count('"DOCHEAD"'), 4)
            parsed = parse_eprj3_project(archive)
            sheet, = parsed["schematics"]
            self.assertEqual([c["designator"] for c in sheet["components"]], ["R1"])
            self.assertEqual(len(parsed["pcbs"]), 1)
            self.assertFalse(parsed["warnings"])

    def test_matching_snapshot_keeps_latest_header_and_body(self):
        stream = head("SCH", 1) + record("META", 2, title="Root")
        stream += head("SCH", 3) + record("META", 4, title="Root") + head("SCH", 5)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            loader.unpack_epru_text_to_eprj3_dir(stream, root)
            config, = (root / "sch").glob("*/*.ecfg")
            self.assertEqual(config.read_text(encoding="utf-8"), head("SCH", 5) + record("META", 4, title="Root"))

    def test_conflicting_or_ambiguous_documents_still_rejected(self):
        first = head("SCH", 2)
        cases = [first + head("SCH", t) for t in (2, 1, None, "3", 3.0)]
        cases += [first + head("SCH", 3, **{key: "changed"})
                  for key in ("client", "version", "updateTime")]
        cases += [
            head("SCH", False) + head("SCH", 1),
            head("SCH", None) * 2,
            first + record("META", 3, board="a") + head("SCH", 4) + record("META", 5, board="b"),
            head("SCH_PAGE", 1) + record("META", 2, schematic="a")
            + head("SCH_PAGE", 3) + record("META", 4, schematic="b"),
            head("SCH_PAGE", 1) + record("COMPONENT", 2, designator="R1")
            + head("SCH_PAGE", 3) + record("COMPONENT", 4, designator="R2"),
            first + "broken\n" + head("SCH", 3) + record("META", 4, board="a"),
            head("SYMBOL", 1) + head("SYMBOL", 2) + head("SYMBOL", None, client="other"),
            head("SYMBOL", 1) + head("SYMBOL", 2) + head("SYMBOL", None) * 2,
            head("DEVICE", None) * 2,
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for i, stream in enumerate(cases):
                with self.subTest(case=i), self.assertRaises(loader.Epro2FormatError) as error:
                    loader.unpack_epru_text_to_eprj3_dir(stream, Path(tmp))
                self.assertEqual(error.exception.code, "EPRO2_CORRUPTED")


def topology(*parts):
    components, nets = {}, {}
    for des, name, contacts in parts:
        pins = []
        components[des] = dict(id=des, designator=des, name=name, pins=pins)
        for i, (label, net) in enumerate(contacts, 1):
            pin = dict(pin_num=str(i), pin_name=label, net=net, comp_id=des, designator=des, comp_name=name)
            pins.append(pin)
            nets.setdefault(net, dict(name=net, pins=[]))["pins"].append(pin)
    return dict(components=components, nets=nets)


class SignalTests(unittest.TestCase):
    def test_matrix_lines_have_no_led_or_button_polarity(self):
        topo = topology(
            ("U1", "Controller", [("GP0", "COL11"), ("GP1", "ROW6"), ("P0.01", "COL0"), ("GP2", "ROW0")]),
            ("S1", "Key switch", [("COL", "COL11"), ("ROW", "ROW6")]),
            ("D1", "Diode", [("A", "ROW6"), ("K", "COL11")]),
            ("Keyboard", "FPC", [("1", "COL0"), ("2", "ROW0"), ("3", "GND"), ("4", "VDD")]),
            ("SW2", "Switch", [("A", "ROW0"), ("B", "COL0"), ("Shield", "GND")]),
        )
        for pin in extract_mcu_pinmap(topo, "U1")["pins"]:
            with self.subTest(net=pin["net"]):
                self.assertEqual(pin["role"], "GPIO")
                self.assertEqual(pin["active_polarity"], "UNKNOWN")
                self.assertFalse(pin["drive_hints"])
                self.assertNotRegex(pin["polarity_summary"], "有效|接地|内部上拉|驱动")
                if pin["net"] in {"COL0", "ROW0"}:
                    self.assertIn("连至 Keyboard", pin["polarity_summary"])
        self.assertEqual(_classify_signal_role("GP1", "COLOR_SELECT", []), "GPIO")

    def test_true_led_and_single_key_keep_their_roles(self):
        topo = topology(
            ("U1", "Controller", [("GP1", "LED_R"), ("GP2", "DATA"), ("GP3", "KEY_USER")]),
            ("LED1", "Red", [("A", "LED_R"), ("K", "GND")]),
            ("LED2", "RGB", [("DIN", "DATA"), ("VDD", "VDD"), ("GND", "GND")]),
            ("KEY1", "Switch", [("A", "KEY_USER"), ("B", "GND")]),
        )
        led, rgb, key = extract_mcu_pinmap(topo, "U1")["pins"]
        self.assertEqual((led["role"], led["active_polarity"]), ("LED", "ACTIVE_HIGH"))
        self.assertEqual(rgb["role"], "LED")
        self.assertEqual((key["role"], key["active_polarity"]), ("BUTTON", "ACTIVE_LOW"))
        self.assertEqual(_classify_signal_role("GP1", "LED_ROW1", ["LED1"]), "LED")
        led_peer = dict(designator="D2", name="LED red")
        self.assertEqual(_classify_signal_role("GP1", "ROW1", ["D2"], [led_peer]), "LED")

    def test_can_bus_and_usb_protection(self):
        topo = topology(("U1", "STM32", [("PA11", "CAN_RX"), ("PA12", "CAN_TX")]))
        mcu = extract_mcu_pinmap(topo, "U1")
        self.assertEqual([p["role"] for p in mcu["pins"]], ["CAN", "CAN"])
        self.assertEqual(evaluate_l4_pin_constraints(mcu)["warnings"], [])
        self.assertEqual(build_pinout_preview({"mcu": mcu})["stats"]["bus_count"], 2)
        wrong = dict(mcu, pins=[dict(mcu["pins"][0], role="GPIO")])
        warning, = evaluate_l4_pin_constraints(wrong)["warnings"]
        self.assertEqual(warning["code"], "CAN_GPIO_CONFLICT")
        for net in ("CAN1_RX", "fdcan2-txd", "CANRXD"):
            self.assertEqual(_classify_signal_role("PB8", net, []), "CAN")
        self.assertEqual(_classify_signal_role("PA11", "UART1_RX", []), "UART")
        for net in ("SCAN_TX", "CAN_TXEN"):
            self.assertNotEqual(_classify_signal_role("PA11", net, []), "CAN")
        for pin, net in (("PA11", "USB_DM"), ("PA12", "USB_DP"), ("PA11/USB_DM", "N$1")):
            role = _classify_signal_role(pin, net, [])
            self.assertEqual(role, "USB")
            self.assertFalse(_is_software_gpio(pin, net, role))

    def test_spi_clock_on_x_connector_and_real_crystal(self):
        topo = topology(("U1", "Controller", [("PB3", "LCD_SCK")]), ("X1", "LCD FPC", [("SCK", "LCD_SCK")]))
        mcu = extract_mcu_pinmap(topo, "U1")
        pin, = mcu["pins"]
        self.assertEqual(pin["role"], "SPI")
        self.assertTrue(pin["software_gpio"])
        self.assertEqual(build_pinout_preview({"mcu": mcu})["items"][0]["category"], "bus")
        h7 = build_pinout_preview({"mcu": dict(mcu, name="STM32H7")})["items"][0]
        self.assertEqual(h7["category"], "warning")
        self.assertIn("JTAG_DEFAULT_PIN_REMAP_REQUIRED", h7["detail_zh"])
        for net, peer in (("OSC32_IN", {}), ("XIN", {}), ("CLK", {"designator": "X1"}),
                          ("MCLK", {"designator": "Y1"}), ("LCD_SCK", {"designator": "X2", "name": "Crystal"})):
            role = _classify_signal_role("PB3", net, [], [peer])
            self.assertEqual(role, "CLOCK", net)
            self.assertFalse(_is_software_gpio("PB3", net, role, [peer]))

    def test_passive_fanout_and_active_rail_decoupling(self):
        contacts = [(str(i), "VCC50") for i in range(36)]
        passive = ("J1", "Header", contacts)
        load = [("IN", "VCC50")]
        for des, expected in (("SW1", False), ("R1", False), ("D1", False),
                              ("U1", True), ("LED1", True), ("Z1", True)):
            with self.subTest(peer=des):
                topo = topology(passive, (des, "Part", load + [("OUT", "GND")]))
                issues = run_schematic_diagnostics({}, topo)["issues"]
                self.assertEqual(any(i["code"] == "POWER_RAIL_NO_DECOUPLING" for i in issues), expected)


class PreviewTests(unittest.TestCase):
    @staticmethod
    def text_width(node):
        # Independently check the rendered text, including the separator or ellipsis.
        return float(node.get("font-size")) * sum(.744 if c.isascii() else 1.1 for c in node.text or "")

    def test_model_and_strapping_labels_fit_in_full(self):
        model = "ESP32-S31_QFN80(8*8)"
        switches = ("SW_USER", "SW_BOOT")
        pins = [dict(pin_num=str(i), pin_name="IO", net=ref, role="BUTTON",
                     peers=[dict(designator=ref)], drive_hints=["external_pullup:VDD"])
                for i, ref in enumerate(switches, 1)]
        warnings = [dict(pin_num=p["pin_num"], code="STRAPPING_PIN_BOOT_SENSITIVE") for p in pins]
        svg = build_pinout_preview(dict(mcu=dict(name=model, pins=pins), l4_constraints=dict(warnings=warnings)))["svg"]
        root = ET.fromstring(svg)
        center = next(t for t in root.findall("{*}text") if t.text == model)
        self.assertLessEqual(self.text_width(center), 164)
        cards = root.findall(".//{*}g[@class='pb-pin-node']")
        self.assertEqual(len(cards), 2)
        for card, ref in zip(cards, switches):
            summary = card.findall("{*}text")[-1]
            self.assertEqual(summary.text, "Strapping 启动敏感脚 · 上拉输入按键 " + ref)
            self.assertLessEqual(self.text_width(summary), 292)
            self.assertGreaterEqual(float(summary.get("font-size")), 10)

    def test_large_previews_have_clear_cards_and_safe_svg(self):
        label = "混合宽字符_LONG_" * 8
        for count in (64, 67, 80, 100, 144):
            with self.subTest(signals=count):
                pins = [dict(pin_num=str(i), pin_name=label, net=f"NET_{i}", role=label, software_gpio=i % 2 == 0)
                        for i in range(1, count + 1)]
                mcu = dict(designator=label, name=label, footprint=label, pins=pins)
                svg = build_pinout_preview({"mcu": mcu, "l4_constraints": {}})["svg"]
                self.assertNotRegex(svg, r"(?i)NaN|Infinity|\b(?:id|on\w+|href|src)\s*=|<script|url\(")
                root = ET.fromstring(svg)
                height = int(root.get("viewBox").split()[-1])
                self.assertEqual(height, 148 + 54 * ((count + 1) // 2))
                for text in root.findall("{*}text"):
                    x = int(text.get("x"))
                    width = self.text_width(text)
                    if x == 520:
                        self.assertLessEqual(width, 164)
                    else:
                        self.assertLessEqual(x + width, 1040)
                nodes = root.findall(".//{*}g[@class='pb-pin-node']")
                self.assertEqual(len(nodes), count)
                bottoms = {}
                for node in nodes:
                    rect = node.find("{*}rect[@class='pb-pin-card']")
                    x, y = int(rect.get("x")), int(rect.get("y"))
                    self.assertGreater(y, bottoms.get(x, 76))
                    bottoms[x] = y + int(rect.get("height"))
                    self.assertLess(bottoms[x], height - 48)
                    badge, title, summary = node.findall("{*}text")
                    self.assertLessEqual(self.text_width(badge), 40)
                    lock = node.find("{*}g[@class='pb-lock']")
                    right = x + int(rect.get("width")) - 12
                    if lock is not None:
                        right = int(lock.get("transform").split("(")[1].split()[0]) - 8
                    for text in (title, summary):
                        self.assertLessEqual(float(text.get("x")) + self.text_width(text), right)
                    self.assertIn(label, node.find("{*}title").text)
                self.assertEqual(len(bottoms), 2)
