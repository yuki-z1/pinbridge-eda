"""板级接口初筛的离线回归。合成用例只描述受检网络，不模拟实际封装。"""

import unittest
from copy import deepcopy
from pathlib import Path

from pinbridge_eda.eprj3_parser import parse_eprj3_project
from pinbridge_eda.topology.interface_rules import run_interface_checks
from pinbridge_eda.topology.netlist_builder import build_project_topology


def part(ref, name, *pins, **attrs):
    return {
        "designator": ref, "name": name, "attributes": attrs,
        "pins": [{"pin_name": label, "net": net} for label, net in pins],
    }


def passive(ref, value, a, b="GND", **attrs):
    comp = part(ref, value, ("1", a), ("2", b), **attrs)
    for pin in comp["pins"]:
        pin["pin_num"] = pin["pin_name"]
    return comp


def netlist(parts):
    nets = {}
    for comp in parts:
        for pin in comp["pins"]:
            net = pin["net"]
            if net:
                entry = nets.setdefault(net, {"name": net, "auto": False, "pins": []})
                entry["pins"].append({"designator": comp["designator"], **pin})
    return nets


def audit(*parts, mcu=None):
    return run_interface_checks(list(parts), netlist(parts), mcu=mcu)


class InterfaceTest(unittest.TestCase):
    def check_one(self, code, *parts):
        issues = audit(*parts)
        self.assertEqual([i["code"] for i in issues], [code])
        issue = issues[0]
        self.assertEqual(set(issue), {"code", "severity", "targets", "message", "fix_hint_zh"})
        self.assertEqual(issue["severity"], "warning")
        self.assertIsInstance(issue["targets"], list)
        self.assertTrue(issue["targets"])
        self.assertRegex(issue["message"], "[一-鿿]")
        self.assertRegex(issue["fix_hint_zh"], "[一-鿿]")
        return issue


class TypeCTests(InterfaceTest):
    code = "USBC_CC_RESISTOR_ISSUE"
    port = part("J1", "USB-C", ("A5/CC1", "A"), ("B5/CC2", "B"))
    rd = passive("R1", "5K1", "A")

    def test_values_and_inclusive_limits(self):
        for value in ("5.1k", "5.1K", "5K1", "5.1kΩ", "5100", "5.1kR", "4K7", "5600", "?"):
            with self.subTest(value=value):
                self.assertEqual(audit(self.port, self.rd, passive("R2", "R", "AGND", "B", Value=value)), [])

    def test_controller_and_non_connector(self):
        pd = part("U1", "Type-C PD", ("CC1", "A"), ("CC2", "B"))
        self.assertEqual(audit(pd), [])
        self.assertEqual(audit(self.port, pd, passive("R2", "10k", "B")), [])
        self.assertEqual(audit(part("IC1", "CC Controller", ("CC1", "A"), ("CC2", "B"))), [])

    def test_shared_rd(self):
        port = part("USB1", "Type-C", ("CC1", "A"), ("CC2", "A"))
        issue = self.check_one(self.code, port, self.rd)
        for word in ("短接", "共用"):
            self.assertIn(word, issue["message"])
        self.assertIn("USB1", issue["targets"])

    def test_x_designator_usb_is_not_a_crystal(self):
        self.check_one(self.code, part("X1", "USB-C", ("CC1", "A"), ("CC2", "B")))

    def test_missing_and_unconnected(self):
        issue = self.check_one(self.code, self.port, self.rd)
        self.assertIn("CC2", issue["message"])
        self.assertNotIn("CC1", issue["message"])
        self.check_one(self.code, part("CN1", "TYPE-C", ("CC1", None), ("CC2", None)))

    def test_wrong_values_aggregate(self):
        issue = self.check_one(self.code, self.port, passive("R1", "10k", "A"), passive("R2", "1k", "B"))
        for word in ("10k", "1k", "阻值"):
            self.assertIn(word, issue["message"])
        self.assertTrue({"R1", "R2"} <= set(issue["targets"]))

    def test_esd_is_neither_controller_nor_resistor(self):
        esd = passive("D1", "ESD", "B")
        self.assertEqual(audit(self.port, self.rd, esd, passive("R2", "5K1", "B")), [])
        self.check_one(self.code, self.port, self.rd, esd)

    def test_reserved_or_wrong_termination(self):
        for comp in (passive("R2", "5100", "B", DNP=True), passive("R2", "NC", "B"),
                     passive("R2", "5K1", "B", "3V3"), part("TPA", "TEST", ("CC", "B"))):
            with self.subTest(comp=comp):
                self.check_one(self.code, self.port, self.rd, comp)

    def test_split_units_merge_before_checking(self):
        parts = [part("J1", "", ("CC1", "A")), part("J1", "TYPE-C", ("CC2", "B")),
                 part("R1", "", ("1", "A")), part("R1", "R", ("2", "GND"), Value="5.1k")]
        parts[1]["footprint"] = "USB_C"
        nets = netlist(parts)
        before = deepcopy((parts, nets))
        issues = run_interface_checks(dict(enumerate(parts)), nets)
        self.assertEqual(len(issues), 1)
        self.assertIn("CC2", issues[0]["message"])
        self.assertNotIn("CC1", issues[0]["message"])
        self.assertEqual((parts, nets), before)


def bus(*names, refs=("U1", "U2")):
    return [part(ref, "", *((n, n) for n in names)) for ref in refs]


class I2CTests(InterfaceTest):
    code = "I2C_PULLUP_MISSING"
    lines = ("I2C1_SDA", "I2C1_SCL")
    devices = bus(*lines)

    def test_power_rail_names(self):
        for rail in ("3V3", "VCC_3V3", "VCC_I2C", "V_PULLUP", "IOVDD", "5V", "VDDIO"):
            with self.subTest(rail=rail):
                self.assertEqual(audit(*self.devices, passive("R1", "4K7", rail, self.lines[0]),
                                       passive("R2", "4K7", self.lines[1], rail)), [])

    def test_custom_supply_evidence(self):
        parts = bus("SDA") + [passive("R1", "10k", "SDA", "CUSTOM")]
        self.check_one(self.code, *parts)
        self.assertEqual(audit(*parts, part("U3", "Sensor", ("VDD", "CUSTOM"))), [])
        self.assertEqual(audit(*parts, part("U3", "LDO", ("OUT", "CUSTOM"))), [])
        nets = netlist(parts)
        nets["CUSTOM"]["is_global_power"] = True
        self.assertEqual(run_interface_checks(parts, nets), [])

    def test_network_resistors(self):
        pins = (("1", "3V3"), ("2", self.lines[0]), ("3", self.lines[1]))
        for ref, name in (("RN1", "Resistor Array"), ("RP1", "4K7"), ("RN2", "排阻"), ("RP2", "R_Array")):
            with self.subTest(ref=ref, name=name):
                array = part(ref, name, *pins)
                self.assertEqual(audit(*self.devices, array), [])
        self.check_one(self.code, *self.devices, part("RN1", "Capacitor Array", *pins))
        self.check_one(self.code, *self.devices, part("RP1", "排阻", *pins, DNP=True))

    def test_group_and_separate_buses(self):
        issue = self.check_one(self.code, *self.devices)
        self.assertCountEqual(issue["targets"], self.lines)
        for pair in (("SDA", "SCL"), ("IIC0SDA", "IIC0SCL"), ("aux_sda", "aux_scl")):
            with self.subTest(pair=pair):
                issues = audit(*bus(*self.lines, *pair))
                self.assertEqual({frozenset(i["targets"]) for i in issues},
                                 {frozenset(self.lines), frozenset(pair)})

    def test_only_missing_line(self):
        for bad in (passive("R2", "4K7", self.lines[1]),
                    passive("R2", "4K7", self.lines[1], "VCC", DNP="yes")):
            with self.subTest(bad=bad):
                issue = self.check_one(self.code, *self.devices, passive("R1", "4K7", self.lines[0], "5V"), bad)
                self.assertEqual(issue["targets"], [self.lines[1]])

    def test_auto_unrelated_single_and_headers(self):
        nets = netlist(self.devices)
        for entry in nets.values():
            entry["auto"] = True
        self.assertEqual(run_interface_checks(self.devices, nets), [])
        self.assertEqual(audit(*bus("SD_CLK", "SDCARD", "SCLK", "SPI_SCLK", "SDAUX", "N$2")), [])
        for refs in (("U1",), ("TP1",), ("J1", "P1", "TP1"), ("U1", "TP1")):
            with self.subTest(refs=refs):
                self.assertEqual(audit(*bus("SDA", refs=refs)), [])
        self.check_one(self.code, *bus("SDA", refs=("U1", "J1")))


class CrystalTests(InterfaceTest):
    code = "XTAL_LOAD_CAP_ISSUE"
    signals = (("XI", "A"), ("XO", "B"))
    crystal = part("Y1", "8MHz", *signals)
    ca = passive("C1", "20pF", "A")
    cb = passive("C2", "12pF", "GND", "B")

    def test_two_and_four_pin_loads(self):
        for extra in ((), (("CASE", "GND"), ("GND", "AGND")), (("2", None), ("4", None)),
                      (("SHIELD", "CASE_NET"), ("NC", "FLOAT"))):
            with self.subTest(extra=extra):
                xtal = part("X1", "32.768kHz", *self.signals, *extra)
                self.assertEqual(audit(xtal, self.ca, self.cb), [])
                self.check_one(self.code, xtal)

    def test_missing_one_or_both(self):
        self.check_one(self.code, self.crystal)
        issue = self.check_one(self.code, self.crystal, self.ca)
        self.assertEqual(issue["targets"], ["Y1", "B"])
        for cap in (passive("C2", "12p", "B", DNP=True), passive("C2", "NC", "B"),
                    passive("C2", "20p", "B", "A")):
            self.check_one(self.code, self.crystal, self.ca, cap)

    def test_units_parallel_unknown_and_limits(self):
        for value in ("5p", "47pF", "22P", "20p", "0.012nF", "?", ""):
            with self.subTest(value=value):
                self.assertEqual(audit(self.crystal, self.ca, passive("C2", value, "B")), [])
        for value in ("4.9pF", "48p", "100nF", "100 nF", "0.1uF", "1μF", "1µF", "1F"):
            with self.subTest(value=value):
                large = passive("C3", value, "B")
                issue = self.check_one(self.code, self.crystal, self.ca, large)
                self.assertIn("超出", issue["message"])
                self.assertEqual(audit(self.crystal, self.ca, large, self.cb), [])

    def test_active_and_ambiguous_pins(self):
        for label in ("VCC", "OE", "OUT", "CLKOUT", "EN", "TRI", "ST", "VDD", "VDD_1"):
            with self.subTest(label=label):
                self.assertEqual(audit(part("Y1", "8MHz", (label, "A"), ("2", "B"))), [])
        self.assertEqual(audit(part("Y1", "8MHz", *self.signals, ("3", "C"), ("4", "D"))), [])

    def test_inductors_and_ferrite_beads(self):
        for comp in (
            passive("L6", "BLM18KG601SN1D", "VCC", "AVCC", Description="阻抗600Ω@100MHz"),
            passive("L4", "24nH", "XTAL_P", "A", **{"LCSC Part Name": "24nH 100MHz"}),
            passive("L2", "2nH", "A", "B", Description="自谐振频率 100MHz"),
        ):
            with self.subTest(ref=comp["designator"]):
                self.assertEqual(audit(comp), [])

    def test_filter_evidence_and_frequency_sources(self):
        for ref in ("l3", "FB1", "Bead_1", "ind2"):
            with self.subTest(ref=ref):
                self.assertEqual(audit(part(ref, "100MHz", *self.signals)), [])
        for marker in ("Ferrite", "bead", "磁珠", "Inductor", "电感", "阻抗@", "BLM18", "SDCL", "600Ω@100MHz"):
            with self.subTest(marker=marker):
                self.assertEqual(audit(part("X4", "100MHz", *self.signals, Description=marker)), [])
        for key in ("Description", "LCSC Part Name"):
            with self.subTest(key=key):
                self.assertEqual(audit(part("Z1", "2nH", *self.signals, **{key: "100MHz"})), [])

    def test_crystal_identity_and_explicit_names(self):
        for comp in (
            self.crystal, part("X4", "32.768kHz", *self.signals),
            part("CRYSTAL1", "16MHz", *self.signals),
            part("Z1", "", *self.signals, Value="8MHz"),
            part("Z1", "", *self.signals, DeviceName="32.768kHz"),
            {**part("Z1", "", *self.signals), "footprint": "SMD_8MHz"},
            part("Z1", "", *self.signals, Description="无源晶振"),
            part("L1", "XTAL", *self.signals), part("FB1", "Crystal", *self.signals),
        ):
            with self.subTest(comp=comp):
                self.check_one(self.code, comp)

    def test_excluded_parts(self):
        for ref, name in (("BZ1", "2kHz"), ("Y1", "OSC 8MHz"), ("Y1", "TCXO"), ("X1", "排针"),
                          ("X1", "JST-PH"), ("X1", "CON2"),
                          ("X1", "Header"), ("Y1", "CSTCE8M"), ("Y1", "MEMS"), ("Y1", "有源"),
                          ("U1", "8MHz"), ("LED1", "XTAL"), ("C1", "XTAL"), ("R2", "XTAL"),
                          ("Y1", "陶瓷谐振器 内置电容"), ("SW1", "XTAL"), ("D1", "XTAL")):
            with self.subTest(ref=ref, name=name):
                self.assertEqual(audit(part(ref, name, *self.signals)), [])


class RegulatorTests(InterfaceTest):
    code = "REGULATOR_DECOUPLING_MISSING"
    io = (("VIN", "RAW"), ("VOUT", "3V3"), ("GND", "GND"))
    ldo = part("U2", "AMS1117-3.3", *io)
    cin = passive("C1", "10uF", "RAW")
    cout = passive("C2", "10uF", "3V3")

    def test_ldo_both_caps(self):
        self.assertEqual(audit(self.ldo, self.cin, self.cout), [])

    def test_regulator_designators(self):
        for ref in ("VR1", "REG1", "LDO1"):
            with self.subTest(ref=ref):
                self.check_one(self.code, part(ref, "AMS1117-3.3", *self.io))

    def test_missing_sides(self):
        for caps, sides in (((self.cin,), ("输出",)), ((self.cout,), ("输入",)), ((), ("输入", "输出"))):
            with self.subTest(sides=sides):
                issue = self.check_one(self.code, self.ldo, *caps)
                for side in ("输入", "输出"):
                    self.assertEqual(side in issue["message"], side in sides)
        self.check_one(self.code, self.ldo, self.cin, passive("C2", "1uF", "3V3", DNP=1))

    def test_switch_output_after_inductor(self):
        for label in ("SW", "LX", "VSW"):
            with self.subTest(label=label):
                buck = part("U1", "SY8089", ("IN", "RAW"), (label, "PHASE"))
                coil = passive("L1", "2.2uH", "PHASE", "3V3")
                self.assertEqual(audit(buck, self.cin, coil, self.cout), [])
                self.check_one(self.code, buck, self.cin, coil, passive("C3", "20p", "PHASE"))
                self.check_one(self.code, buck, self.cin, self.cout)

    def test_one_hop_links(self):
        for ref, value in (("FB1", "600R"), ("L1", "1uH"), ("F1", "1A"), ("R1", "0R")):
            with self.subTest(ref=ref):
                link = passive(ref, value, "5V", "RAW")
                cap = passive("C3", "1uF", "5V")
                self.assertEqual(audit(self.ldo, link, cap, self.cout), [])
                self.check_one(self.code, self.ldo, link, passive("FB2", "Bead", "5V", "VCC"),
                               passive("C3", "1uF", "VCC"), self.cout)
        self.assertEqual(audit(self.ldo, self.cin, passive("FB1", "Bead", "3V3", "VCC"),
                               passive("C3", "1uF", "VCC")), [])

    def test_resistor_dnp_and_non_ground_caps(self):
        for link in (passive("R1", "10k", "RAW", "5V"), passive("FB1", "Bead", "RAW", "5V", DNP=True)):
            self.check_one(self.code, self.ldo, link, passive("C3", "1uF", "5V"), self.cout)
        self.check_one(self.code, self.ldo, passive("C1", "10uF", "RAW", "3V3"))

    def test_zero_ohm_link_is_input_only(self):
        issue = self.check_one(self.code, self.ldo, self.cin, passive("R1", "0Ω", "3V3", "VCC"),
                               passive("C3", "1uF", "VCC"))
        self.assertIn("输出", issue["message"])

    def test_mcu_passive_connector_and_charger(self):
        self.assertEqual(audit(self.ldo, mcu={"designator": "U2"}), [])
        for ref, name in (("D1", "LDO"), ("Q1", "BUCK"), ("R1", "BOOST"), ("J1", "AMS1117"),
                          ("U1", "BUCK CONNECTOR"),
                          ("U1", "LM1117 MOSFET"), ("U1", "TP4056 LDO"), ("U1", "BQ24000 BUCK"),
                          ("U1", "MCP73831 LDO"), ("U1", "BETA")):
            with self.subTest(ref=ref, name=name):
                self.assertEqual(audit(part(ref, name, *self.io)), [])
        self.assertEqual(audit(part("U1", "CHARGER BUCK", *self.io, ("BAT", "VBAT"))), [])

    def test_unusable_or_incomplete_pins(self):
        for net in (None, "", "GND", "NC"):
            with self.subTest(net=net):
                self.assertEqual(audit(part("U2", "AP2112", ("IN", "RAW"), ("OUT", net))), [])
        self.assertEqual(audit(part("U1", "BUCK", ("LX", "PHASE"))), [])

    def test_attributes_and_pin_aliases(self):
        for label in ("IN", "AVIN", "PVIN", "VDD_IN"):
            with self.subTest(label=label):
                self.check_one(self.code, part("U3", "", (label, "RAW"), ("OUT", "3V3"), Description="LDO"))


class RegressionTests(InterfaceTest):
    def test_public_example(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "01_normal_stm32_board"
        topology = build_project_topology(parse_eprj3_project(path))
        self.assertIn("I2C1_SDA", topology["nets"])
        self.assertEqual(run_interface_checks(topology["components"], topology["nets"]), [])

    def test_stable_order_without_input_mutation(self):
        parts = [TypeCTests.port, CrystalTests.crystal, RegulatorTests.ldo, *bus("SDA", "SCL", refs=("U3", "U4"))]
        before = deepcopy(parts)
        issues = audit(*parts)
        self.assertEqual([i["code"] for i in issues],
                         [TypeCTests.code, I2CTests.code, CrystalTests.code, RegulatorTests.code])
        self.assertEqual(issues, audit(*reversed(parts)))
        self.assertEqual(parts, before)


if __name__ == "__main__":
    unittest.main()
