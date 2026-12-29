"""针对确定性网表拓扑恢复、MCU 引脚映射与假连接体检的单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pinbridge_eda.eprj3_parser import parse_eprj3_project
from pinbridge_eda.firmware_gen import generate_firmware_bundle
from pinbridge_eda.topology_engine import _detect_pcb_layers, analyze_project, build_project_topology, transform_pin_tip


def _build_synthetic_board(root: Path, include_faults: bool = False) -> Path:
    """构造带真实内嵌 SYMBOL、PIN、WIRE/LINE 与电源标志的干净合成工程。"""
    (root / "TestMcuBoard.eprj3").write_text(
        json.dumps({"name": "TestMcuBoard", "format": "folder"}, ensure_ascii=False),
        encoding="utf-8",
    )
    sch_dir = root / "sch" / "Schematic1"
    sch_dir.mkdir(parents=True, exist_ok=True)

    lines = [
        # 1. MCU 符号 (10 pins，含多单元测试支持)
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_mcu"}|',
        '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
        '{"type":"PIN","ticket":3,"id":"mp1"}||{"x":-40,"y":20,"partId":"u.1"}|',
        '{"type":"ATTR","ticket":4,"id":"ma1"}||{"parentId":"mp1","key":"Pin Number","value":"1"}|',
        '{"type":"ATTR","ticket":5,"id":"ma2"}||{"parentId":"mp1","key":"Pin Name","value":"PA0"}|',
        '{"type":"PIN","ticket":6,"id":"mp2"}||{"x":-40,"y":10,"partId":"u.1"}|',
        '{"type":"ATTR","ticket":7,"id":"ma3"}||{"parentId":"mp2","key":"Pin Number","value":"2"}|',
        '{"type":"ATTR","ticket":8,"id":"ma4"}||{"parentId":"mp2","key":"Pin Name","value":"PA1"}|',
        '{"type":"PIN","ticket":9,"id":"mp3"}||{"x":-40,"y":0,"partId":"u.1"}|',
        '{"type":"ATTR","ticket":10,"id":"ma5"}||{"parentId":"mp3","key":"Pin Number","value":"3"}|',
        '{"type":"ATTR","ticket":11,"id":"ma6"}||{"parentId":"mp3","key":"Pin Name","value":"VCC"}|',
        '{"type":"PIN","ticket":12,"id":"mp4"}||{"x":-40,"y":-10,"partId":"u.1"}|',
        '{"type":"ATTR","ticket":13,"id":"ma7"}||{"parentId":"mp4","key":"Pin Number","value":"4"}|',
        '{"type":"ATTR","ticket":14,"id":"ma8"}||{"parentId":"mp4","key":"Pin Name","value":"GND"}|',
        '{"type":"PIN","ticket":15,"id":"mp5"}||{"x":40,"y":20,"partId":"u.1"}|',
        '{"type":"ATTR","ticket":16,"id":"ma9"}||{"parentId":"mp5","key":"Pin Number","value":"5"}|',
        '{"type":"ATTR","ticket":17,"id":"ma10"}||{"parentId":"mp5","key":"Pin Name","value":"PB6"}|',
        '{"type":"PIN","ticket":18,"id":"mp6"}||{"x":40,"y":10,"partId":"u.1"}|',
        '{"type":"ATTR","ticket":19,"id":"ma11"}||{"parentId":"mp6","key":"Pin Number","value":"6"}|',
        '{"type":"ATTR","ticket":20,"id":"ma12"}||{"parentId":"mp6","key":"Pin Name","value":"PB7"}|',
        '{"type":"PIN","ticket":21,"id":"mp7"}||{"x":40,"y":0,"partId":"u.1"}|',
        '{"type":"ATTR","ticket":22,"id":"ma13"}||{"parentId":"mp7","key":"Pin Number","value":"7"}|',
        '{"type":"ATTR","ticket":23,"id":"ma14"}||{"parentId":"mp7","key":"Pin Name","value":"PA9"}|',
        '{"type":"PIN","ticket":24,"id":"mp8"}||{"x":40,"y":-10,"partId":"u.1"}|',
        '{"type":"ATTR","ticket":25,"id":"ma15"}||{"parentId":"mp8","key":"Pin Number","value":"8"}|',
        '{"type":"ATTR","ticket":26,"id":"ma16"}||{"parentId":"mp8","key":"Pin Name","value":"PA10"}|',
        # 2. 2-pin 外设符号（电阻/LED/按键共用简单两脚符号）
        '{"type":"DOCHEAD","ticket":30}||{"docType":"SYMBOL","uuid":"sym_2pin"}|',
        '{"type":"META","ticket":31,"id":"META"}||{"docType":2}|',
        '{"type":"PIN","ticket":32,"id":"tp1"}||{"x":-20,"y":0}|',
        '{"type":"ATTR","ticket":33,"id":"ta1"}||{"parentId":"tp1","key":"Pin Number","value":"1"}|',
        '{"type":"ATTR","ticket":34,"id":"ta2"}||{"parentId":"tp1","key":"Pin Name","value":"1"}|',
        '{"type":"PIN","ticket":35,"id":"tp2"}||{"x":20,"y":0}|',
        '{"type":"ATTR","ticket":36,"id":"ta3"}||{"parentId":"tp2","key":"Pin Number","value":"2"}|',
        '{"type":"ATTR","ticket":37,"id":"ta4"}||{"parentId":"tp2","key":"Pin Name","value":"2"}|',
        # 3. 主原理图
        '{"type":"DOCHEAD","ticket":40}||{"docType":"SCH_PAGE"}|',
        '{"type":"META","ticket":41,"id":"META"}||{"title":"P1"}|',
        # MCU U1 位于 (200, 200)
        '{"type":"COMPONENT","ticket":42,"id":"c_u1"}||{"x":200,"y":200,"rotation":0,"isMirror":false}|',
        '{"type":"ATTR","ticket":43,"id":"cu1_1"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":44,"id":"cu1_2"}||{"parentId":"c_u1","key":"Manufacturer Part","value":"STM32F103C8T6"}|',
        '{"type":"ATTR","ticket":45,"id":"cu1_3"}||{"parentId":"c_u1","key":"CPU Core","value":"ARM Cortex-M3"}|',
        '{"type":"ATTR","ticket":46,"id":"cu1_4"}||{"parentId":"c_u1","key":"Symbol","value":"sym_mcu"}|',
        '{"type":"ATTR","ticket":47,"id":"cu1_5"}||{"parentId":"c_u1","key":"Supplier Footprint","value":"LQFP-48"}|',
        '{"type":"ATTR","ticket":48,"id":"cu1_6"}||{"parentId":"c_u1","key":"Supplier Part","value":"C8734"}|',
        '{"type":"ATTR","ticket":49,"id":"cu1_7"}||{"parentId":"c_u1","key":"JLCPCB Part Class","value":"Extended Part"}|',
        # LED1 位于 (60, 220): pin1=(40,220), pin2=(80,220)
        '{"type":"COMPONENT","ticket":50,"id":"c_led"}||{"x":60,"y":220,"rotation":0}|',
        '{"type":"ATTR","ticket":51,"id":"cl_1"}||{"parentId":"c_led","key":"Designator","value":"LED1"}|',
        '{"type":"ATTR","ticket":52,"id":"cl_2"}||{"parentId":"c_led","key":"Value","value":"RED_LED"}|',
        '{"type":"ATTR","ticket":53,"id":"cl_3"}||{"parentId":"c_led","key":"Symbol","value":"sym_2pin"}|',
        '{"type":"ATTR","ticket":54,"id":"cl_4"}||{"parentId":"c_led","key":"Supplier Footprint","value":"0603"}|',
        '{"type":"ATTR","ticket":55,"id":"cl_5"}||{"parentId":"c_led","key":"Supplier Part","value":"C2286"}|',
        '{"type":"ATTR","ticket":56,"id":"cl_6"}||{"parentId":"c_led","key":"JLCPCB Part Class","value":"Basic Part"}|',
        # 按键 SW1 位于 (60, 210): pin1=(40,210), pin2=(80,210)
        '{"type":"COMPONENT","ticket":57,"id":"c_sw"}||{"x":60,"y":210,"rotation":0}|',
        '{"type":"ATTR","ticket":58,"id":"cs_1"}||{"parentId":"c_sw","key":"Designator","value":"SW1"}|',
        '{"type":"ATTR","ticket":59,"id":"cs_2"}||{"parentId":"c_sw","key":"Value","value":"KEY_USER"}|',
        '{"type":"ATTR","ticket":60,"id":"cs_3"}||{"parentId":"c_sw","key":"Symbol","value":"sym_2pin"}|',
        '{"type":"ATTR","ticket":61,"id":"cs_4"}||{"parentId":"c_sw","key":"Supplier Footprint","value":"SMD-4P"}|',
        '{"type":"ATTR","ticket":62,"id":"cs_5"}||{"parentId":"c_sw","key":"Supplier Part","value":"C318884"}|',
        # 连线：U1.1 PA0(160,220) -> LED1.2(80,220)
        '{"type":"WIRE","ticket":70,"id":"w_led"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":71,"id":"l_led"}||{"startX":80,"startY":220,"endX":160,"endY":220,"lineGroup":"w_led"}|',
        '{"type":"ATTR","ticket":72,"id":"wa_led"}||{"parentId":"w_led","key":"NET","value":"LED_STATUS"}|',
        # 连线：U1.2 PA1(160,210) -> SW1.2(80,210)
        '{"type":"WIRE","ticket":73,"id":"w_key"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":74,"id":"l_key"}||{"startX":80,"startY":210,"endX":160,"endY":210,"lineGroup":"w_key"}|',
        '{"type":"ATTR","ticket":75,"id":"wa_key"}||{"parentId":"w_key","key":"NET","value":"KEY_MODE"}|',
        # 电源 VCC_3V3 连到 U1.3(160, 200)
        '{"type":"COMPONENT","ticket":76,"id":"pwr_vcc"}||{"x":140,"y":200}|',
        '{"type":"ATTR","ticket":77,"id":"pv_1"}||{"parentId":"pwr_vcc","key":"Global Net Name","value":"VCC_3V3"}|',
        '{"type":"WIRE","ticket":78,"id":"w_vcc"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":79,"id":"l_vcc"}||{"startX":140,"startY":200,"endX":160,"endY":200,"lineGroup":"w_vcc"}|',
        '{"type":"ATTR","ticket":80,"id":"wa_vcc"}||{"parentId":"w_vcc","key":"NET","value":"VCC_3V3"}|',
        # 合法成对、编号与左右对称通道（SCL1/SCL2、USB_DP/USB_DM、LROW0/RROW0），绝不应被误报
        '{"type":"WIRE","ticket":81,"id":"w_scl1"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":82,"id":"l_scl1"}||{"startX":240,"startY":220,"endX":280,"endY":220,"lineGroup":"w_scl1"}|',
        '{"type":"ATTR","ticket":83,"id":"wa_scl1"}||{"parentId":"w_scl1","key":"NET","value":"SCL1"}|',
        '{"type":"WIRE","ticket":84,"id":"w_scl2"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":85,"id":"l_scl2"}||{"startX":240,"startY":210,"endX":280,"endY":210,"lineGroup":"w_scl2"}|',
        '{"type":"ATTR","ticket":86,"id":"wa_scl2"}||{"parentId":"w_scl2","key":"NET","value":"SCL2"}|',
        '{"type":"WIRE","ticket":87,"id":"w_dp"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":88,"id":"l_dp"}||{"startX":240,"startY":200,"endX":280,"endY":200,"lineGroup":"w_dp"}|',
        '{"type":"ATTR","ticket":89,"id":"wa_dp"}||{"parentId":"w_dp","key":"NET","value":"USB_DP"}|',
        '{"type":"WIRE","ticket":90,"id":"w_dm"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":91,"id":"l_dm"}||{"startX":240,"startY":190,"endX":280,"endY":190,"lineGroup":"w_dm"}|',
        '{"type":"ATTR","ticket":92,"id":"wa_dm"}||{"parentId":"w_dm","key":"NET","value":"USB_DM"}|',
        '{"type":"WIRE","ticket":93,"id":"w_lrow"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":94,"id":"l_lrow"}||{"startX":300,"startY":200,"endX":320,"endY":200,"lineGroup":"w_lrow"}|',
        '{"type":"ATTR","ticket":95,"id":"wa_lrow"}||{"parentId":"w_lrow","key":"NET","value":"LROW0"}|',
        '{"type":"WIRE","ticket":96,"id":"w_rrow"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":97,"id":"l_rrow"}||{"startX":300,"startY":190,"endX":320,"endY":190,"lineGroup":"w_rrow"}|',
        '{"type":"ATTR","ticket":98,"id":"wa_rrow"}||{"parentId":"w_rrow","key":"NET","value":"RROW0"}|',
    ]

    if include_faults:
        lines.extend(
            [
                # 故障 1：大小写假连接 Vcc_3V3 (vs VCC_3V3)
                '{"type":"COMPONENT","ticket":100,"id":"c_r_bad1"}||{"x":500,"y":300}|',
                '{"type":"ATTR","ticket":101,"id":"rb1_1"}||{"parentId":"c_r_bad1","key":"Designator","value":"R99"}|',
                '{"type":"ATTR","ticket":102,"id":"rb1_2"}||{"parentId":"c_r_bad1","key":"Symbol","value":"sym_2pin"}|',
                '{"type":"WIRE","ticket":103,"id":"w_case"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":104,"id":"l_case"}||{"startX":480,"startY":300,"endX":460,"endY":300,"lineGroup":"w_case"}|',
                '{"type":"ATTR","ticket":105,"id":"wa_case"}||{"parentId":"w_case","key":"NET","value":"Vcc_3V3"}|',
                # 故障 2 & 3：拼写换位假连接 UART_TX vs URAT_TX
                '{"type":"COMPONENT","ticket":110,"id":"c_r_dup"}||{"x":500,"y":200}|',
                '{"type":"ATTR","ticket":111,"id":"rd_1"}||{"parentId":"c_r_dup","key":"Designator","value":"R99"}|',
                '{"type":"ATTR","ticket":112,"id":"rd_2"}||{"parentId":"c_r_dup","key":"Symbol","value":"sym_2pin"}|',
                '{"type":"WIRE","ticket":113,"id":"w_uart1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":114,"id":"l_uart1"}||{"startX":480,"startY":200,"endX":460,"endY":200,"lineGroup":"w_uart1"}|',
                '{"type":"ATTR","ticket":115,"id":"wa_uart1"}||{"parentId":"w_uart1","key":"NET","value":"UART_TX"}|',
                '{"type":"WIRE","ticket":116,"id":"w_uart2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":117,"id":"l_uart2"}||{"startX":520,"startY":200,"endX":540,"endY":200,"lineGroup":"w_uart2"}|',
                '{"type":"ATTR","ticket":118,"id":"wa_uart2"}||{"parentId":"w_uart2","key":"NET","value":"URAT_TX"}|',
            ]
        )

    (sch_dir / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


class TestTopologyEngine(unittest.TestCase):
    def test_dedicated_chip_pins_are_not_software_gpio(self):
        from pinbridge_eda.firmware_gen import _is_pin_software_gpio
        from pinbridge_eda.topology_engine import _classify_signal_role, _is_software_gpio

        cases = {
            "RESET_BOOT": ("XRSn", "XRSN", "CHIP_PU", "nRST", "NRST", "MCU_XRSn", "PA0/nRST", "GPIO1/CHIP_PU"),
            "RF": ("ANT", "RF_ANT"),
            "POWER": ("VSW", "VFBSW"),
            "ANALOG": ("VREF_ADC", "VREFHI", "VREFLO"),
        }
        for expected, names in cases.items():
            self.assertFalse(_is_pin_software_gpio({"role": expected}))
            for name in names:
                with self.subTest(pin=name):
                    role = _classify_signal_role(name, "N$1", ["SW1"])
                    self.assertEqual(role, expected)
                    self.assertIs(_is_software_gpio(name, "N$1", role), False)

    def test_vcap_power_pins_preserve_gpio_aliases_and_signal_names(self):
        from pinbridge_eda.topology_engine import _classify_signal_role, _is_software_gpio

        for name in ("VCAP", "VCAP1", "VCAP2", "VCAP_1", "VCAP_2", "vcap_12"):
            with self.subTest(pin=name):
                role = _classify_signal_role(name, "N$1", [])
                self.assertEqual(role, "POWER")
                self.assertIs(_is_software_gpio(name, "N$1", role), False)

        for name in ("PA1/VCAP", "VCAP_2/GPIO4", "VCAP_MON", "VCAP_ADC", "VCAP_EN",
                     "VCAP_LED", "VCAP1_MON", "ADC_VCAP"):
            with self.subTest(pin=name):
                role = _classify_signal_role(name, "N$1", [])
                self.assertNotEqual(role, "POWER")
                self.assertIs(_is_software_gpio(name, "N$1", role), True)

    def test_vcl_md_swc_roles_and_gpio_aliases(self):
        from pinbridge_eda.topology_engine import _classify_signal_role, _is_software_gpio

        for name, net, expected, gpio in (
            ("VCL", "s0:P1:N$1", "POWER", False),
            ("PA0/VCL", "LED_CTRL", "LED", True),
            ("MD", "N$1", "RESET_BOOT", False),
            ("P201/MD", "MD", "RESET_BOOT", False),
            ("P201/MD", "BOOT", "RESET_BOOT", False),
            ("P201/MD", "BOOT0", "RESET_BOOT", False),
            ("P201/MD", "LED_CTRL", "LED", True),
            ("P201/MD", "MD_LED", "LED", True),
            ("P201/MD", "REBOOT_LED", "LED", True),
            ("P201/MD", "BOOT1", "GPIO", True),
            ("P201/MD", "CMD_TX", "UART", True),
            ("P201/MD", None, "UNCONNECTED", True),
            ("SWC", "SWC", "SWD", False),
            ("SWC", "N$1", "SWD", False),
            ("PA1/SWC", "SWC", "SWD", False),
            ("PA1/OSC_IN", "SWC", "SWD", False),
            ("GPIO4", "SWC", "SWD", False),
            ("PA1/SWC", "SWC_LED", "LED", True),
            ("GPIO4", "SW_BTN", "BUTTON", True),
            ("CMD_TX", "N$1", "UART", True),
            ("MD_LED", "N$1", "LED", True),
            ("SWC_LED", "N$1", "LED", True),
            ("VCL_STATUS", "N$1", "GPIO", True),
        ):
            with self.subTest(pin=name, net=net):
                role = _classify_signal_role(name, net, [])
                self.assertEqual(role, expected)
                self.assertIs(_is_software_gpio(name, net, role), gpio)

    def test_dedicated_pin_tokens_preserve_general_purpose_signals(self):
        from pinbridge_eda.topology_engine import _classify_signal_role, _is_software_gpio

        for name, net, expected in (
            ("ANTENNA_LED", "N$1", "LED"),
            ("CONSTANT_IO", "N$1", "GPIO"),
            ("PLANT", "N$1", "GPIO"),
            ("SW_BTN", "N$1", "BUTTON"),
            ("SW1", "N$1", "GPIO"),
            ("GPIO20", "USB_VBUS_PRESENT_N", "GPIO"),
            ("PA0/VREF_ADC", "ADC_IN", "GPIO"),
            ("GPIO3/VREFHI", "VREFLO", "GPIO"),
            ("PA1/VSW", "SW_BTN", "BUTTON"),
            ("VFBSW/GPIO4", "N$1", "GPIO"),
        ):
            with self.subTest(pin=name, net=net):
                role = _classify_signal_role(name, net, [])
                self.assertEqual(role, expected)
                self.assertIs(_is_software_gpio(name, net, role), True)

    def test_pcb_mismatch_display_limit_and_warning(self):
        from pinbridge_eda.topology_engine import _check_pcb_net_consistency, run_schematic_diagnostics

        for count in (14, 10, 1):
            with self.subTest(count=count):
                numbers = [str(i) for i in range(1, count + 1)]
                pins = [{"pin_num": p, "net": f"SCH_{p}"} for p in numbers]
                topology = {"components": {"u": {"designator": "U1", "pins": pins}}}
                pcb = {
                    "components": [{"id": "u", "designator": "U1"}],
                    "records": {
                        p: {"type": "PAD_NET", "id": ["PAD_NET", "u", p], "data": {"padNet": f"PCB_{p}"}}
                        for p in numbers
                    },
                }
                parsed = {"pcbs": [pcb]}
                result = _check_pcb_net_consistency(parsed, topology)
                self.assertEqual(result["mismatch_count"], count)
                self.assertEqual(result["mismatches_total"], count)
                self.assertEqual(result["mismatches_shown"], min(count, 10))
                self.assertIs(result["mismatches_truncated"], count > 10)
                self.assertEqual([m["pin_num"] for m in result["mismatches"]], numbers[:10])
                diagnostics = run_schematic_diagnostics(parsed, topology, pcb_consistency=result)
                warning, = [i for i in diagnostics["issues"] if i["code"] == "PCB_NET_MISMATCH"]
                self.assertEqual(warning["message"], result["summary_zh"])
                self.assertIn(f"引脚网络不匹配 {count} 处", result["summary_zh"])
                if count > 10:
                    self.assertIn("已截断，展示前 10 处", result["summary_zh"])
                else:
                    self.assertNotIn("截断", result["summary_zh"])

    def test_pcb_merge_uses_distinct_schematic_groups(self):
        from pinbridge_eda.topology_engine import _check_pcb_net_consistency

        pcb = {
            "components": [{"id": "u", "designator": "U1"}],
            "records": {
                p: {"type": "PAD_NET", "id": ["PAD_NET", "u", p], "data": {"padNet": "ONE"}}
                for p in ("1", "2")
            },
        }
        nets = {"N0": {"auto": True}, "N1": {"auto": True}, "A": {"aliases": ["A", "ONE"]}}
        for first, second in (("N0", "N1"), ("N0", "A"), ("A", "A")):
            pins = [{"pin_num": "1", "net": first}, {"pin_num": "2", "net": second}]
            topology = {"nets": nets, "components": {"u": {"designator": "U1", "pins": pins}}}
            result = _check_pcb_net_consistency({"pcbs": [pcb]}, topology)
            if first == second:
                self.assertTrue(result["ok"], result)
            else:
                self.assertFalse(result["ok"])
                mismatch, = result["mismatches"]
                self.assertEqual(mismatch["pcb_net"], "ONE")
                self.assertIn("疑似错误合并", mismatch["reason"])
                self.assertIn("AUTO:N0", mismatch["schematic_net"])

    def test_pin_transform_rotation_and_mirror(self) -> None:
        self.assertEqual(transform_pin_tip(20, 0, 100, 100, 90, False), (100.0, 120.0))
        self.assertEqual(transform_pin_tip(20, 0, 100, 100, 0, True), (80.0, 100.0))
        self.assertEqual(transform_pin_tip(20, 10, 100, 100, 180, False), (80.0, 90.0))

    def test_normal_mcu_topology_and_no_false_typo_positives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = _build_synthetic_board(Path(tmp), include_faults=False)
            res = analyze_project(proj)

            self.assertEqual(res["parse_warnings"], [])
            self.assertEqual(res["component_count"], 3)
            mcu = res["mcu"]
            self.assertIsNotNone(mcu)
            self.assertEqual(mcu["designator"], "U1")
            self.assertEqual(mcu["name"], "STM32F103C8T6")

            pins = {p["pin_name"]: p for p in mcu["pins"]}
            self.assertEqual(pins["PA0"]["net"], "LED_STATUS")
            self.assertEqual(pins["PA0"]["role"], "LED")
            self.assertEqual(pins["PA0"]["peers"][0]["designator"], "LED1")

            self.assertEqual(pins["PA1"]["net"], "KEY_MODE")
            self.assertEqual(pins["PA1"]["role"], "BUTTON")
            self.assertEqual(pins["PA1"]["peers"][0]["designator"], "SW1")

            self.assertEqual(pins["VCC"]["net"], "VCC_3V3")
            self.assertEqual(pins["VCC"]["role"], "POWER")

            # SCL1/SCL2 与 USB_DP/USB_DM 绝不应误报为拼写假连接
            codes = {item["code"] for item in res["diagnostics"]["issues"]}
            self.assertNotIn("NET_CASE_MISMATCH", codes)
            self.assertNotIn("NET_TYPO_SUSPECT", codes)

    def test_faulty_project_catches_case_typo_single_pin_and_duplicate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = _build_synthetic_board(Path(tmp), include_faults=True)
            res = analyze_project(proj)

            issues = res["diagnostics"]["issues"]
            by_code = {item["code"]: item for item in issues}

            self.assertIn("NET_CASE_MISMATCH", by_code)
            self.assertEqual(set(by_code["NET_CASE_MISMATCH"]["targets"]), {"VCC_3V3", "Vcc_3V3"})

            self.assertIn("NET_TYPO_SUSPECT", by_code)
            self.assertEqual(set(by_code["NET_TYPO_SUSPECT"]["targets"]), {"UART_TX", "URAT_TX"})

            self.assertIn("SINGLE_PIN_NET", by_code)
            self.assertIn("DUPLICATE_DESIGNATOR", by_code)
            self.assertEqual(by_code["DUPLICATE_DESIGNATOR"]["targets"], ["R99"])

    def test_detect_pcb_layers_ignores_unused_inner_and_non_copper_layers(self) -> None:
        fake_parsed = {
            "pcbs": [
                {
                    "records": {
                        'LAYER:["LAYER",1]': {"data": {"layerType": "TOP", "layerName": "Top Layer", "use": True}},
                        'LAYER:["LAYER",2]': {"data": {"layerType": "BOTTOM", "layerName": "Bottom Layer", "use": True}},
                        'LAYER:["LAYER",3]': {"data": {"layerType": "TOP_SILK", "layerName": "Top Silkscreen Layer", "use": True}},
                        'LAYER:["LAYER",54]': {"data": {"layerType": "3D_SHELL_TOP", "layerName": "3D Top Layer", "use": True}},
                        'LAYER:["LAYER",15]': {"data": {"layerType": "SIGNAL", "layerName": "Inner1", "use": True}},
                        'LAYER:["LAYER",16]': {"data": {"layerType": "SIGNAL", "layerName": "Inner2", "use": True}},
                        **{
                            f'LAYER:["LAYER",{16 + i}]': {
                                "data": {"layerType": "SIGNAL", "layerName": f"Inner{2 + i}", "use": False}
                            }
                            for i in range(1, 9)
                        },
                    }
                }
            ]
        }
        self.assertEqual(_detect_pcb_layers(fake_parsed), 4)

    def test_polarity_summary_and_compact_layout_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "PolarityBoard.eprj3").write_text(
                json.dumps({"name": "PolarityBoard", "format": "folder"}, ensure_ascii=False),
                encoding="utf-8",
            )
            sch_dir = root / "sch" / "Main"
            sch_dir.mkdir(parents=True, exist_ok=True)
            lines = [
                # MCU 符号 (10 pins)
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_mcu"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":3,"id":"mp1"}||{"x":-40,"y":40}|',
                '{"type":"ATTR","ticket":4,"id":"ma1"}||{"parentId":"mp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":5,"id":"ma2"}||{"parentId":"mp1","key":"Pin Name","value":"PA0"}|',
                '{"type":"PIN","ticket":6,"id":"mp2"}||{"x":-40,"y":30}|',
                '{"type":"ATTR","ticket":7,"id":"ma3"}||{"parentId":"mp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":8,"id":"ma4"}||{"parentId":"mp2","key":"Pin Name","value":"PA1"}|',
                '{"type":"PIN","ticket":9,"id":"mp3"}||{"x":-40,"y":20}|',
                '{"type":"ATTR","ticket":10,"id":"ma5"}||{"parentId":"mp3","key":"Pin Number","value":"3"}|',
                '{"type":"ATTR","ticket":11,"id":"ma6"}||{"parentId":"mp3","key":"Pin Name","value":"PA2"}|',
                '{"type":"PIN","ticket":12,"id":"mp4"}||{"x":-40,"y":10}|',
                '{"type":"ATTR","ticket":13,"id":"ma7"}||{"parentId":"mp4","key":"Pin Number","value":"4"}|',
                '{"type":"ATTR","ticket":14,"id":"ma8"}||{"parentId":"mp4","key":"Pin Name","value":"PA3"}|',
                '{"type":"PIN","ticket":15,"id":"mp5"}||{"x":40,"y":40}|',
                '{"type":"ATTR","ticket":16,"id":"ma9"}||{"parentId":"mp5","key":"Pin Number","value":"5"}|',
                '{"type":"ATTR","ticket":17,"id":"ma10"}||{"parentId":"mp5","key":"Pin Name","value":"PB6"}|',
                '{"type":"PIN","ticket":18,"id":"mp6"}||{"x":40,"y":30}|',
                '{"type":"ATTR","ticket":19,"id":"ma11"}||{"parentId":"mp6","key":"Pin Number","value":"6"}|',
                '{"type":"ATTR","ticket":20,"id":"ma12"}||{"parentId":"mp6","key":"Pin Name","value":"PB7"}|',
                '{"type":"PIN","ticket":21,"id":"mp7"}||{"x":40,"y":20}|',
                '{"type":"ATTR","ticket":22,"id":"ma13"}||{"parentId":"mp7","key":"Pin Number","value":"7"}|',
                '{"type":"ATTR","ticket":23,"id":"ma14"}||{"parentId":"mp7","key":"Pin Name","value":"NRST"}|',
                '{"type":"PIN","ticket":24,"id":"mp8"}||{"x":40,"y":10}|',
                '{"type":"ATTR","ticket":25,"id":"ma15"}||{"parentId":"mp8","key":"Pin Number","value":"8"}|',
                '{"type":"ATTR","ticket":26,"id":"ma16"}||{"parentId":"mp8","key":"Pin Name","value":"VCC"}|',
                # 2 脚通用符号 (pin1=(-20,0), pin2=(20,0))
                '{"type":"DOCHEAD","ticket":30}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":31,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":32,"id":"sp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":33,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":34,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":35,"id":"sp2"}||{"x":20,"y":0}|',
                '{"type":"ATTR","ticket":36,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":37,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
                # 3 脚 I2C 芯片符号 (pin1=VDD(-20,10), pin2=SCL(-20,0), pin3=SDA(-20,-10))
                '{"type":"DOCHEAD","ticket":38}||{"docType":"SYMBOL","uuid":"sym_i2c"}|',
                '{"type":"META","ticket":39,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":40,"id":"ip1"}||{"x":-20,"y":10}|',
                '{"type":"ATTR","ticket":41,"id":"ia1"}||{"parentId":"ip1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":42,"id":"ia2"}||{"parentId":"ip1","key":"Pin Name","value":"VCC"}|',
                '{"type":"PIN","ticket":43,"id":"ip2"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":44,"id":"ia3"}||{"parentId":"ip2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":45,"id":"ia4"}||{"parentId":"ip2","key":"Pin Name","value":"SCL"}|',
                '{"type":"PIN","ticket":46,"id":"ip3"}||{"x":-20,"y":-10}|',
                '{"type":"ATTR","ticket":47,"id":"ia5"}||{"parentId":"ip3","key":"Pin Number","value":"3"}|',
                '{"type":"ATTR","ticket":48,"id":"ia6"}||{"parentId":"ip3","key":"Pin Name","value":"SDA"}|',
                # 主图页
                '{"type":"DOCHEAD","ticket":50}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":51,"id":"META"}||{"title":"P1"}|',
                # U1 位于 (200, 200): PA0=(160,240), PA1=(160,230), PA2=(160,220), PA3=(160,210), PB6=(240,240), PB7=(240,230), NRST=(240,220), VCC=(240,210)
                '{"type":"COMPONENT","ticket":52,"id":"c_u1"}||{"x":200,"y":200}|',
                '{"type":"ATTR","ticket":53,"id":"u1a"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":54,"id":"u1b"}||{"parentId":"c_u1","key":"Manufacturer Part","value":"CH32V203C8T6"}|',
                '{"type":"ATTR","ticket":55,"id":"u1c"}||{"parentId":"c_u1","key":"CPU Core","value":"RISC-V"}|',
                '{"type":"ATTR","ticket":56,"id":"u1d"}||{"parentId":"c_u1","key":"Symbol","value":"sym_mcu"}|',
                # PA0 -> LED1(100,240) pin2(120,240), pin1(80,240) -> R1(40,240) pin2(60,240), pin1(20,240) -> GND
                '{"type":"COMPONENT","ticket":60,"id":"c_led1"}||{"x":100,"y":240}|',
                '{"type":"ATTR","ticket":61,"id":"l1a"}||{"parentId":"c_led1","key":"Designator","value":"LED1"}|',
                '{"type":"ATTR","ticket":62,"id":"l1b"}||{"parentId":"c_led1","key":"Value","value":"GREEN_LED"}|',
                '{"type":"ATTR","ticket":63,"id":"l1c"}||{"parentId":"c_led1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"COMPONENT","ticket":64,"id":"c_r1"}||{"x":40,"y":240}|',
                '{"type":"ATTR","ticket":65,"id":"r1a"}||{"parentId":"c_r1","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":66,"id":"r1b"}||{"parentId":"c_r1","key":"Value","value":"1k"}|',
                '{"type":"ATTR","ticket":67,"id":"r1c"}||{"parentId":"c_r1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":68,"id":"w_pa0"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":69,"id":"ln_pa0"}||{"startX":120,"startY":240,"endX":160,"endY":240,"lineGroup":"w_pa0"}|',
                '{"type":"ATTR","ticket":70,"id":"wa_pa0"}||{"parentId":"w_pa0","key":"NET","value":"LED_ACT_H"}|',
                '{"type":"WIRE","ticket":71,"id":"w_led1k"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":72,"id":"ln_led1k"}||{"startX":60,"startY":240,"endX":80,"endY":240,"lineGroup":"w_led1k"}|',
                '{"type":"ATTR","ticket":73,"id":"wa_led1k"}||{"parentId":"w_led1k","key":"NET","value":"LED1_K"}|',
                '{"type":"COMPONENT","ticket":74,"id":"gnd1"}||{"x":20,"y":240}|',
                '{"type":"ATTR","ticket":75,"id":"g1a"}||{"parentId":"gnd1","key":"Global Net Name","value":"GND"}|',
                # PA1 -> LED2(100,230) pin2(120,230), pin1(80,230) -> R2(40,230) pin2(60,230), pin1(20,230) -> 3V3 (低电平有效)
                '{"type":"COMPONENT","ticket":80,"id":"c_led2"}||{"x":100,"y":230}|',
                '{"type":"ATTR","ticket":81,"id":"l2a"}||{"parentId":"c_led2","key":"Designator","value":"LED2"}|',
                '{"type":"ATTR","ticket":82,"id":"l2b"}||{"parentId":"c_led2","key":"Value","value":"BLUE_LED"}|',
                '{"type":"ATTR","ticket":83,"id":"l2c"}||{"parentId":"c_led2","key":"Symbol","value":"sym_2p"}|',
                '{"type":"COMPONENT","ticket":84,"id":"c_r2"}||{"x":40,"y":230}|',
                '{"type":"ATTR","ticket":85,"id":"r2a"}||{"parentId":"c_r2","key":"Designator","value":"R2"}|',
                '{"type":"ATTR","ticket":86,"id":"r2b"}||{"parentId":"c_r2","key":"Value","value":"1k"}|',
                '{"type":"ATTR","ticket":87,"id":"r2c"}||{"parentId":"c_r2","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":88,"id":"w_pa1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":89,"id":"ln_pa1"}||{"startX":120,"startY":230,"endX":160,"endY":230,"lineGroup":"w_pa1"}|',
                '{"type":"ATTR","ticket":90,"id":"wa_pa1"}||{"parentId":"w_pa1","key":"NET","value":"LED_ACT_L"}|',
                '{"type":"WIRE","ticket":91,"id":"w_led2a"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":92,"id":"ln_led2a"}||{"startX":60,"startY":230,"endX":80,"endY":230,"lineGroup":"w_led2a"}|',
                '{"type":"ATTR","ticket":93,"id":"wa_led2a"}||{"parentId":"w_led2a","key":"NET","value":"LED2_A"}|',
                '{"type":"COMPONENT","ticket":94,"id":"vcc1"}||{"x":20,"y":230}|',
                '{"type":"ATTR","ticket":95,"id":"v1a"}||{"parentId":"vcc1","key":"Global Net Name","value":"3V3"}|',
                # PA2 -> SW1(100,220) pin2(120,220), pin1(80,220) -> GND (无外部上拉)
                '{"type":"COMPONENT","ticket":100,"id":"c_sw1"}||{"x":100,"y":220}|',
                '{"type":"ATTR","ticket":101,"id":"s1a"}||{"parentId":"c_sw1","key":"Designator","value":"SW1"}|',
                '{"type":"ATTR","ticket":102,"id":"s1b"}||{"parentId":"c_sw1","key":"Value","value":"KEY_BOOT"}|',
                '{"type":"ATTR","ticket":103,"id":"s1c"}||{"parentId":"c_sw1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":104,"id":"w_pa2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":105,"id":"ln_pa2"}||{"startX":120,"startY":220,"endX":160,"endY":220,"lineGroup":"w_pa2"}|',
                '{"type":"ATTR","ticket":106,"id":"wa_pa2"}||{"parentId":"w_pa2","key":"NET","value":"KEY_NO_PU"}|',
                '{"type":"COMPONENT","ticket":107,"id":"gnd2"}||{"x":80,"y":220}|',
                '{"type":"ATTR","ticket":108,"id":"g2a"}||{"parentId":"gnd2","key":"Global Net Name","value":"GND"}|',
                # PA3 -> SW2(100,210) pin2(120,210) + R3(140,170) 上拉至 3V3, SW2.1(80,210) -> GND
                '{"type":"COMPONENT","ticket":110,"id":"c_sw2"}||{"x":100,"y":210}|',
                '{"type":"ATTR","ticket":111,"id":"s2a"}||{"parentId":"c_sw2","key":"Designator","value":"SW2"}|',
                '{"type":"ATTR","ticket":112,"id":"s2b"}||{"parentId":"c_sw2","key":"Value","value":"KEY_EXT_PU"}|',
                '{"type":"ATTR","ticket":113,"id":"s2c"}||{"parentId":"c_sw2","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":114,"id":"w_pa3"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":115,"id":"ln_pa3"}||{"startX":120,"startY":210,"endX":160,"endY":210,"lineGroup":"w_pa3"}|',
                '{"type":"ATTR","ticket":116,"id":"wa_pa3"}||{"parentId":"w_pa3","key":"NET","value":"KEY_WITH_PU"}|',
                '{"type":"COMPONENT","ticket":117,"id":"gnd3"}||{"x":80,"y":210}|',
                '{"type":"ATTR","ticket":118,"id":"g3a"}||{"parentId":"gnd3","key":"Global Net Name","value":"GND"}|',
                '{"type":"COMPONENT","ticket":119,"id":"c_r3"}||{"x":140,"y":170}|',
                '{"type":"ATTR","ticket":120,"id":"r3a"}||{"parentId":"c_r3","key":"Designator","value":"R3"}|',
                '{"type":"ATTR","ticket":121,"id":"r3b"}||{"parentId":"c_r3","key":"Value","value":"10k"}|',
                '{"type":"ATTR","ticket":122,"id":"r3c"}||{"parentId":"c_r3","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":123,"id":"w_pa3_pu"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":124,"id":"ln_pa3_pu"}||{"startX":120,"startY":170,"endX":140,"endY":210,"lineGroup":"w_pa3_pu"}|',
                '{"type":"ATTR","ticket":125,"id":"wa_pa3_pu"}||{"parentId":"w_pa3_pu","key":"NET","value":"KEY_WITH_PU"}|',
                '{"type":"COMPONENT","ticket":126,"id":"vcc2"}||{"x":160,"y":170}|',
                '{"type":"ATTR","ticket":127,"id":"v2a"}||{"parentId":"vcc2","key":"Global Net Name","value":"3V3"}|',
                # PB6/PB7 -> U2 HT16K33A (5V 供电) + R4(4.7k) 上拉 SCL 至 5V; PB7 故意不加外部上拉
                '{"type":"COMPONENT","ticket":130,"id":"c_u2"}||{"x":320,"y":230}|',
                '{"type":"ATTR","ticket":131,"id":"u2a"}||{"parentId":"c_u2","key":"Designator","value":"U2"}|',
                '{"type":"ATTR","ticket":132,"id":"u2b"}||{"parentId":"c_u2","key":"Manufacturer Part","value":"HT16K33A"}|',
                '{"type":"ATTR","ticket":133,"id":"u2c"}||{"parentId":"c_u2","key":"Symbol","value":"sym_i2c"}|',
                '{"type":"COMPONENT","ticket":134,"id":"v5_u2"}||{"x":300,"y":240}|',
                '{"type":"ATTR","ticket":135,"id":"v5a"}||{"parentId":"v5_u2","key":"Global Net Name","value":"5V"}|',
                '{"type":"WIRE","ticket":136,"id":"w_scl"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":137,"id":"ln_scl"}||{"startX":240,"startY":240,"endX":300,"endY":230,"lineGroup":"w_scl"}|',
                '{"type":"ATTR","ticket":138,"id":"wa_scl"}||{"parentId":"w_scl","key":"NET","value":"I2C_SCL"}|',
                '{"type":"WIRE","ticket":139,"id":"w_sda"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":140,"id":"ln_sda"}||{"startX":240,"startY":230,"endX":300,"endY":220,"lineGroup":"w_sda"}|',
                '{"type":"ATTR","ticket":141,"id":"wa_sda"}||{"parentId":"w_sda","key":"NET","value":"I2C_SDA"}|',
                '{"type":"COMPONENT","ticket":142,"id":"c_r4"}||{"x":270,"y":260}|',
                '{"type":"ATTR","ticket":143,"id":"r4a"}||{"parentId":"c_r4","key":"Designator","value":"R4"}|',
                '{"type":"ATTR","ticket":144,"id":"r4b"}||{"parentId":"c_r4","key":"Value","value":"4.7k"}|',
                '{"type":"ATTR","ticket":145,"id":"r4c"}||{"parentId":"c_r4","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":146,"id":"w_scl_pu"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":147,"id":"ln_scl_pu"}||{"startX":250,"startY":260,"endX":270,"endY":235,"lineGroup":"w_scl_pu"}|',
                '{"type":"ATTR","ticket":148,"id":"wa_scl_pu"}||{"parentId":"w_scl_pu","key":"NET","value":"I2C_SCL"}|',
                '{"type":"COMPONENT","ticket":149,"id":"v5_r4"}||{"x":290,"y":260}|',
                '{"type":"ATTR","ticket":150,"id":"v5r4"}||{"parentId":"v5_r4","key":"Global Net Name","value":"5V"}|',
                # NRST -> R5(10k) 上拉至 3V3 + C1(100nF) 接地滤波
                '{"type":"COMPONENT","ticket":151,"id":"c_r5"}||{"x":280,"y":200}|',
                '{"type":"ATTR","ticket":152,"id":"r5a"}||{"parentId":"c_r5","key":"Designator","value":"R5"}|',
                '{"type":"ATTR","ticket":153,"id":"r5b"}||{"parentId":"c_r5","key":"Value","value":"10k"}|',
                '{"type":"ATTR","ticket":154,"id":"r5c"}||{"parentId":"c_r5","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":155,"id":"w_nrst"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":156,"id":"ln_nrst"}||{"startX":240,"startY":220,"endX":260,"endY":200,"lineGroup":"w_nrst"}|',
                '{"type":"ATTR","ticket":157,"id":"wa_nrst"}||{"parentId":"w_nrst","key":"NET","value":"NRST"}|',
                '{"type":"COMPONENT","ticket":158,"id":"v3_r5"}||{"x":300,"y":200}|',
                '{"type":"ATTR","ticket":159,"id":"v3r5"}||{"parentId":"v3_r5","key":"Global Net Name","value":"3V3"}|',
                '{"type":"COMPONENT","ticket":160,"id":"c_c1"}||{"x":280,"y":180}|',
                '{"type":"ATTR","ticket":161,"id":"c1a"}||{"parentId":"c_c1","key":"Designator","value":"C1"}|',
                '{"type":"ATTR","ticket":162,"id":"c1b"}||{"parentId":"c_c1","key":"Value","value":"100nF"}|',
                '{"type":"ATTR","ticket":163,"id":"c1c"}||{"parentId":"c_c1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":164,"id":"w_nrst_c"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":165,"id":"ln_nrst_c"}||{"startX":240,"startY":220,"endX":260,"endY":180,"lineGroup":"w_nrst_c"}|',
                '{"type":"ATTR","ticket":166,"id":"wa_nrst_c"}||{"parentId":"w_nrst_c","key":"NET","value":"NRST"}|',
                '{"type":"COMPONENT","ticket":167,"id":"gnd4"}||{"x":300,"y":180}|',
                '{"type":"ATTR","ticket":168,"id":"g4a"}||{"parentId":"gnd4","key":"Global Net Name","value":"GND"}|',
            ]
            (sch_dir / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            compact_res = analyze_project(root, include_layout_preview=False)
            self.assertNotIn("layout_preview", compact_res)

            pins = {p["pin_name"]: p for p in compact_res["mcu"]["pins"]}
            self.assertIn("高电平有效", pins["PA0"]["polarity_summary"])
            self.assertIn("R1(1k)", pins["PA0"]["polarity_summary"])
            self.assertIn("active_high", pins["PA0"]["drive_hints"])
            self.assertEqual(pins["PA0"]["active_polarity"], "ACTIVE_HIGH")

            self.assertIn("低电平有效", pins["PA1"]["polarity_summary"])
            self.assertIn("3V3", pins["PA1"]["polarity_summary"])
            self.assertIn("active_low", pins["PA1"]["drive_hints"])
            self.assertEqual(pins["PA1"]["active_polarity"], "ACTIVE_LOW")

            self.assertIn("无外部上拉", pins["PA2"]["polarity_summary"])
            self.assertIn("needs_internal_pullup", pins["PA2"]["drive_hints"])
            self.assertEqual(pins["PA2"]["active_polarity"], "ACTIVE_LOW")

            self.assertIn("上拉至 3V3", pins["PA3"]["polarity_summary"])
            self.assertIn("external_pullup:3V3", pins["PA3"]["drive_hints"])

            self.assertIn("5V", pins["PB6"]["polarity_summary"])
            self.assertIn("开漏", pins["PB6"]["polarity_summary"])
            self.assertIn("open_drain", pins["PB6"]["drive_hints"])
            self.assertIn("external_pullup:5V", pins["PB6"]["drive_hints"])

            self.assertIn("未检测到外部上拉", pins["PB7"]["polarity_summary"])
            self.assertIn("missing_external_pullup", pins["PB7"]["drive_hints"])
            self.assertEqual(pins["PB7"]["active_polarity"], "UNKNOWN")

            self.assertIn("上拉至 3V3", pins["NRST"]["polarity_summary"])
            self.assertIn("接地滤波", pins["NRST"]["polarity_summary"])

        # 公开示例 01 上实测极性摘要准确性
        ex01 = Path(__file__).resolve().parents[1] / "examples" / "01_normal_stm32_board"
        ex01_res = analyze_project(ex01, include_layout_preview=False)
        self.assertNotIn("layout_preview", ex01_res)
        ex01_pins = {p["pin_name"]: p for p in ex01_res["mcu"]["pins"]}
        self.assertIn("高电平有效", ex01_pins["PA0"]["polarity_summary"])
        self.assertIn("R1(1k)", ex01_pins["PA0"]["polarity_summary"])
        self.assertIn("无外部上拉", ex01_pins["PA1"]["polarity_summary"])
        self.assertIn("SHT30-DIS", ex01_pins["PB6"]["polarity_summary"])
        self.assertIn("VCC_3V3", ex01_pins["PB6"]["polarity_summary"])

    def test_software_gpio_classification_and_electrical_warning_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "hw_warn_board"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "HwWarn.eprj3").write_text(json.dumps({"name": "HwWarn"}), encoding="utf-8")

            lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_mcu"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            pin_defs = [
                ("1", "NRST", -40, 60),
                ("2", "BOOT0", -40, 50),
                ("3", "PB2/BOOT1", -40, 40),
                ("4", "OSC_IN/PD0", -40, 30),
                ("5", "OSC_OUT/PD1", -40, 20),
                ("6", "XI", -40, 10),
                ("7", "XO", -40, 0),
                ("8", "PA13/SWDIO", 40, 60),
                ("9", "PA14/SWCLK", 40, 50),
                ("10", "PA0", 40, 40),
                ("11", "PB6", 40, 30),
                ("12", "PB7", 40, 20),
                ("13", "VCC", 40, 10),
                ("14", "GND", 40, 0),
            ]
            for idx, (pnum, pname, px, py) in enumerate(pin_defs, start=1):
                lines.append(f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"mp{idx}"}}||{{"x":{px},"y":{py}}}|')
                lines.append(f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"ma{idx}_1"}}||{{"parentId":"mp{idx}","key":"Pin Number","value":"{pnum}"}}|')
                lines.append(f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"ma{idx}_2"}}||{{"parentId":"mp{idx}","key":"Pin Name","value":"{pname}"}}|')

            lines.extend([
                '{"type":"DOCHEAD","ticket":100}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":101,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":102,"id":"sp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":103,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":104,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":105,"id":"sp2"}||{"x":20,"y":0}|',
                '{"type":"ATTR","ticket":106,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":107,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
                # 4 脚轻触开关符号
                '{"type":"DOCHEAD","ticket":110}||{"docType":"SYMBOL","uuid":"sym_sw4"}|',
                '{"type":"META","ticket":111,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":112,"id":"qp1"}||{"x":-20,"y":10}|',
                '{"type":"ATTR","ticket":113,"id":"qa1"}||{"parentId":"qp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":114,"id":"qa2"}||{"parentId":"qp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":115,"id":"qp2"}||{"x":-20,"y":-10}|',
                '{"type":"ATTR","ticket":116,"id":"qa3"}||{"parentId":"qp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":117,"id":"qa4"}||{"parentId":"qp2","key":"Pin Name","value":"2"}|',
                '{"type":"PIN","ticket":118,"id":"qp3"}||{"x":20,"y":10}|',
                '{"type":"ATTR","ticket":119,"id":"qa5"}||{"parentId":"qp3","key":"Pin Number","value":"3"}|',
                '{"type":"ATTR","ticket":120,"id":"qa6"}||{"parentId":"qp3","key":"Pin Name","value":"3"}|',
                '{"type":"PIN","ticket":121,"id":"qp4"}||{"x":20,"y":-10}|',
                '{"type":"ATTR","ticket":122,"id":"qa7"}||{"parentId":"qp4","key":"Pin Number","value":"4"}|',
                '{"type":"ATTR","ticket":123,"id":"qa8"}||{"parentId":"qp4","key":"Pin Name","value":"4"}|',
                # 主原理图
                '{"type":"DOCHEAD","ticket":200}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":201,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":202,"id":"c_u1"}||{"x":200,"y":200}|',
                '{"type":"ATTR","ticket":203,"id":"u1a"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":204,"id":"u1b"}||{"parentId":"c_u1","key":"Manufacturer Part","value":"STM32F103C8T6"}|',
                '{"type":"ATTR","ticket":205,"id":"u1c"}||{"parentId":"c_u1","key":"CPU Core","value":"ARM Cortex-M3"}|',
                '{"type":"ATTR","ticket":206,"id":"u1d"}||{"parentId":"c_u1","key":"Symbol","value":"sym_mcu"}|',
            ])

            # MCU 全部引脚接入对应网络，测试所有专用脚与普通脚
            wire_nets = [
                ("NRST", 160, 260, 120, 260),
                ("BOOT0", 160, 250, 120, 250),
                ("BOOT1", 160, 240, 120, 240),
                ("OSC_IN", 160, 230, 120, 230),
                ("OSC_OUT", 160, 220, 120, 220),
                ("XTAL_XI", 160, 210, 120, 210),
                ("XTAL_XO", 160, 200, 120, 200),
                ("SWDIO", 240, 260, 280, 260),
                ("SWCLK", 240, 250, 280, 250),
                ("LED_RUN", 240, 240, 280, 240),
                ("I2C1_SCL", 240, 230, 280, 230),
                ("I2C1_SDA", 240, 220, 280, 220),
                ("VCC_3V3", 240, 210, 280, 210),
                ("GND", 240, 200, 280, 200),
            ]
            for idx, (net, x1, y1, x2, y2) in enumerate(wire_nets, start=1):
                lines.append(f'{{"type":"WIRE","ticket":{300 + idx * 3},"id":"w_{idx}"}}||{{"zIndex":1}}|')
                lines.append(f'{{"type":"LINE","ticket":{301 + idx * 3},"id":"l_{idx}"}}||{{"startX":{x1},"startY":{y1},"endX":{x2},"endY":{y2},"lineGroup":"w_{idx}"}}|')
                lines.append(f'{{"type":"ATTR","ticket":{302 + idx * 3},"id":"wa_{idx}"}}||{{"parentId":"w_{idx}","key":"NET","value":"{net}"}}|')

            # 外设：
            # 1) LED1 一端接 LED_RUN (280,240)，另一端 (320,240) 悬空
            # 2) R_HALF 一端接 BOOT1 (120,240)，另一端 (80,240) 悬空
            # 3) SW_OK (4 脚轻触开关) 接了 LED_RUN(或 KEY_OK) 与 GND（2 个独立网络，不应误报）
            lines.extend([
                '{"type":"COMPONENT","ticket":400,"id":"c_led1"}||{"x":300,"y":240}|',
                '{"type":"ATTR","ticket":401,"id":"cl1"}||{"parentId":"c_led1","key":"Designator","value":"LED1"}|',
                '{"type":"ATTR","ticket":402,"id":"cl2"}||{"parentId":"c_led1","key":"Value","value":"RED_LED"}|',
                '{"type":"ATTR","ticket":403,"id":"cl3"}||{"parentId":"c_led1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"COMPONENT","ticket":410,"id":"c_rh"}||{"x":100,"y":240}|',
                '{"type":"ATTR","ticket":411,"id":"cr1"}||{"parentId":"c_rh","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":412,"id":"cr2"}||{"parentId":"c_rh","key":"Value","value":"10k"}|',
                '{"type":"ATTR","ticket":413,"id":"cr3"}||{"parentId":"c_rh","key":"Symbol","value":"sym_2p"}|',
                '{"type":"COMPONENT","ticket":420,"id":"c_sw4"}||{"x":300,"y":150}|',
                '{"type":"ATTR","ticket":421,"id":"csw1"}||{"parentId":"c_sw4","key":"Designator","value":"SW1"}|',
                '{"type":"ATTR","ticket":422,"id":"csw2"}||{"parentId":"c_sw4","key":"Value","value":"KEY_OK"}|',
                '{"type":"ATTR","ticket":423,"id":"csw3"}||{"parentId":"c_sw4","key":"Symbol","value":"sym_sw4"}|',
                '{"type":"WIRE","ticket":430,"id":"w_sw_a"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":431,"id":"l_sw_a"}||{"startX":280,"startY":160,"endX":260,"endY":160,"lineGroup":"w_sw_a"}|',
                '{"type":"ATTR","ticket":432,"id":"wa_sw_a"}||{"parentId":"w_sw_a","key":"NET","value":"LED_RUN"}|',
                '{"type":"WIRE","ticket":433,"id":"w_sw_b"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":434,"id":"l_sw_b"}||{"startX":320,"startY":160,"endX":340,"endY":160,"lineGroup":"w_sw_b"}|',
                '{"type":"ATTR","ticket":435,"id":"wa_sw_b"}||{"parentId":"w_sw_b","key":"NET","value":"GND"}|',
            ])
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=False)
            pins = {p["pin_name"]: p for p in res["mcu"]["pins"]}
            for non_gpio in ("NRST", "BOOT0", "OSC_IN/PD0", "OSC_OUT/PD1", "XI", "XO", "PA13/SWDIO", "PA14/SWCLK", "VCC", "GND"):
                self.assertFalse(pins[non_gpio]["software_gpio"], f"{non_gpio} should not be software_gpio")
            self.assertTrue(pins["PB2/BOOT1"]["software_gpio"])
            self.assertTrue(pins["PA0"]["software_gpio"])
            self.assertTrue(pins["PB6"]["software_gpio"])

            issues = res["diagnostics"]["issues"]
            self.assertEqual([i for i in issues if i["severity"] == "error"], [])
            by_code = [i for i in issues if i["code"] == "I2C_MISSING_PULLUP"]
            self.assertEqual(len(by_code), 2)
            self.assertTrue(all(i["severity"] == "warning" for i in by_code))

            floating = [i for i in issues if i["code"] == "FLOATING_COMPONENT_TERMINAL"]
            floating_des = {i["targets"][0] for i in floating}
            self.assertEqual(floating_des, {"LED1", "R1"})
            self.assertNotIn("SW1", floating_des)
            self.assertTrue(all(i["severity"] == "warning" for i in floating))

    def test_multiplexed_osc_swd_context_aware_and_reserved_pads_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context_mux_board"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "ContextMux.eprj3").write_text(json.dumps({"name": "ContextMux"}), encoding="utf-8")

            lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_mcu"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            pin_defs = [
                ("1", "NRST", -40, 40),
                ("2", "BOOT0", -40, 30),
                ("3", "PB2/BOOT1", -40, 20),
                ("4", "OSC_IN/PD0", -40, 10),
                ("5", "PA13/SWDIO", 40, 40),
                ("6", "PA0", 40, 30),
                ("7", "PA1", 40, 20),
                ("8", "GND", 40, 10),
            ]
            for idx, (pnum, pname, px, py) in enumerate(pin_defs, start=1):
                lines.append(f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"mp{idx}"}}||{{"x":{px},"y":{py}}}|')
                lines.append(f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"ma{idx}_1"}}||{{"parentId":"mp{idx}","key":"Pin Number","value":"{pnum}"}}|')
                lines.append(f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"ma{idx}_2"}}||{{"parentId":"mp{idx}","key":"Pin Name","value":"{pname}"}}|')

            lines.extend([
                '{"type":"DOCHEAD","ticket":60}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":61,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":62,"id":"sp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":63,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":64,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":65,"id":"sp2"}||{"x":20,"y":0}|',
                '{"type":"ATTR","ticket":66,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":67,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":80}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":81,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":82,"id":"c_u1"}||{"x":200,"y":200}|',
                '{"type":"ATTR","ticket":83,"id":"u1a"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":84,"id":"u1b"}||{"parentId":"c_u1","key":"Manufacturer Part","value":"STM32F103C8T6"}|',
                '{"type":"ATTR","ticket":85,"id":"u1c"}||{"parentId":"c_u1","key":"CPU Core","value":"ARM Cortex-M3"}|',
                '{"type":"ATTR","ticket":86,"id":"u1d"}||{"parentId":"c_u1","key":"Symbol","value":"sym_mcu"}|',
                # OSC_IN/PD0 (160, 210) -> LED_CTRL -> LED1(100, 210) -> GND(80, 210) 仅当作普通 LED GPIO 使用
                '{"type":"COMPONENT","ticket":90,"id":"c_led1"}||{"x":100,"y":210}|',
                '{"type":"ATTR","ticket":91,"id":"l1a"}||{"parentId":"c_led1","key":"Designator","value":"LED1"}|',
                '{"type":"ATTR","ticket":92,"id":"l1b"}||{"parentId":"c_led1","key":"Value","value":"GREEN_LED"}|',
                '{"type":"ATTR","ticket":93,"id":"l1c"}||{"parentId":"c_led1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"COMPONENT","ticket":94,"id":"c_gnd_led"}||{"x":80,"y":210}|',
                '{"type":"ATTR","ticket":95,"id":"gl1a"}||{"parentId":"c_gnd_led","key":"Global Net Name","value":"GND"}|',
                '{"type":"WIRE","ticket":96,"id":"w_pd0"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":97,"id":"l_pd0"}||{"startX":120,"startY":210,"endX":160,"endY":210,"lineGroup":"w_pd0"}|',
                '{"type":"ATTR","ticket":98,"id":"wa_pd0"}||{"parentId":"w_pd0","key":"NET","value":"LED_CTRL"}|',
                # PA13/SWDIO (240, 240) -> KEY_MODE -> SW1(300, 240) -> GND(320, 240) 仅当作普通按键 GPIO 使用
                '{"type":"COMPONENT","ticket":100,"id":"c_sw1"}||{"x":300,"y":240}|',
                '{"type":"ATTR","ticket":101,"id":"sw1a"}||{"parentId":"c_sw1","key":"Designator","value":"SW1"}|',
                '{"type":"ATTR","ticket":102,"id":"sw1b"}||{"parentId":"c_sw1","key":"Value","value":"KEY_TACT"}|',
                '{"type":"ATTR","ticket":103,"id":"sw1c"}||{"parentId":"c_sw1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"COMPONENT","ticket":104,"id":"c_gnd_sw"}||{"x":320,"y":240}|',
                '{"type":"ATTR","ticket":105,"id":"gs1a"}||{"parentId":"c_gnd_sw","key":"Global Net Name","value":"GND"}|',
                '{"type":"WIRE","ticket":106,"id":"w_swd_gpio"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":107,"id":"l_swd_gpio"}||{"startX":240,"startY":240,"endX":280,"endY":240,"lineGroup":"w_swd_gpio"}|',
                '{"type":"ATTR","ticket":108,"id":"wa_swd_gpio"}||{"parentId":"w_swd_gpio","key":"NET","value":"KEY_MODE"}|',
                # PA0 (240, 230) -> SIG_RESERVED -> 挂着三个预留/测试点器件（TP1、R_DNP、R_NC）另一端均悬空，应自动忽略
                '{"type":"WIRE","ticket":110,"id":"w_pa0"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":111,"id":"l_pa0"}||{"startX":240,"startY":230,"endX":260,"endY":230,"lineGroup":"w_pa0"}|',
                '{"type":"ATTR","ticket":112,"id":"wa_pa0"}||{"parentId":"w_pa0","key":"NET","value":"SIG_RESERVED"}|',
                '{"type":"COMPONENT","ticket":113,"id":"c_tp1"}||{"x":280,"y":230}|',
                '{"type":"ATTR","ticket":114,"id":"tp1a"}||{"parentId":"c_tp1","key":"Designator","value":"TP1"}|',
                '{"type":"ATTR","ticket":115,"id":"tp1b"}||{"parentId":"c_tp1","key":"Value","value":"TESTPOINT"}|',
                '{"type":"ATTR","ticket":116,"id":"tp1c"}||{"parentId":"c_tp1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"COMPONENT","ticket":120,"id":"c_rdnp"}||{"x":280,"y":180}|',
                '{"type":"ATTR","ticket":121,"id":"rd1"}||{"parentId":"c_rdnp","key":"Designator","value":"R_DNP"}|',
                '{"type":"ATTR","ticket":122,"id":"rd2"}||{"parentId":"c_rdnp","key":"Value","value":"0R DNP"}|',
                '{"type":"ATTR","ticket":123,"id":"rd3"}||{"parentId":"c_rdnp","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":124,"id":"w_rdnp"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":125,"id":"l_rdnp"}||{"startX":250,"startY":180,"endX":260,"endY":180,"lineGroup":"w_rdnp"}|',
                '{"type":"ATTR","ticket":126,"id":"wa_rdnp"}||{"parentId":"w_rdnp","key":"NET","value":"SIG_RESERVED"}|',
                '{"type":"COMPONENT","ticket":130,"id":"c_rnc"}||{"x":280,"y":160}|',
                '{"type":"ATTR","ticket":131,"id":"rn1"}||{"parentId":"c_rnc","key":"Designator","value":"R_OPT"}|',
                '{"type":"ATTR","ticket":132,"id":"rn2"}||{"parentId":"c_rnc","key":"Value","value":"NC"}|',
                '{"type":"ATTR","ticket":133,"id":"rn3"}||{"parentId":"c_rnc","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":134,"id":"w_rnc"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":135,"id":"l_rnc"}||{"startX":250,"startY":160,"endX":260,"endY":160,"lineGroup":"w_rnc"}|',
                '{"type":"ATTR","ticket":136,"id":"wa_rnc"}||{"parentId":"w_rnc","key":"NET","value":"SIG_RESERVED"}|',
                # 与主控无关的游离单端电阻 R_UNRELATED，不应触发主控外设悬空误报
                '{"type":"COMPONENT","ticket":140,"id":"c_unrel"}||{"x":500,"y":500}|',
                '{"type":"ATTR","ticket":141,"id":"ru1"}||{"parentId":"c_unrel","key":"Designator","value":"R_UNRELATED"}|',
                '{"type":"ATTR","ticket":142,"id":"ru2"}||{"parentId":"c_unrel","key":"Value","value":"10k"}|',
                '{"type":"ATTR","ticket":143,"id":"ru3"}||{"parentId":"c_unrel","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":144,"id":"w_unrel"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":145,"id":"l_unrel"}||{"startX":460,"startY":500,"endX":480,"endY":500,"lineGroup":"w_unrel"}|',
                '{"type":"ATTR","ticket":146,"id":"wa_unrel"}||{"parentId":"w_unrel","key":"NET","value":"AUX_NET"}|',
            ])
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=False)
            pins = {p["pin_name"]: p for p in res["mcu"]["pins"]}
            # 具备 GPIO 复用名的 OSC_IN/PD0 与 PA13/SWDIO 在普通外设接线时保持 software_gpio=True
            self.assertTrue(pins["OSC_IN/PD0"]["software_gpio"])
            self.assertEqual(pins["OSC_IN/PD0"]["role"], "LED")
            self.assertTrue(pins["PA13/SWDIO"]["software_gpio"])
            self.assertEqual(pins["PA13/SWDIO"]["role"], "BUTTON")
            self.assertTrue(pins["PB2/BOOT1"]["software_gpio"])
            self.assertFalse(pins["NRST"]["software_gpio"])
            self.assertFalse(pins["BOOT0"]["software_gpio"])
            self.assertFalse(pins["GND"]["software_gpio"])

            floating = [i for i in res["diagnostics"]["issues"] if i["code"] == "FLOATING_COMPONENT_TERMINAL"]
            self.assertEqual(floating, [])

    def test_pin_count_mismatch_usb_protection_and_full_review_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "usb_pkg_board"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "UsbPkg.eprj3").write_text(json.dumps({"name": "UsbPkg"}), encoding="utf-8")

            lines = [
                # 简化 8 脚 MCU 符号，但封装为 LQFP-48 -> 应报 PIN_COUNT_MISMATCH
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_mcu"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            pin_defs = [
                ("32", "PA11/USB1DM", -40, 30),
                ("33", "PA12/USB1DP", -40, 20),
                ("10", "PA0", -40, 10),
                ("11", "PA1", -40, 0),
                ("24", "VDD_1", 40, 30),
                ("23", "VSS_1", 40, 20),
                ("42", "PB6", 40, 10),
                ("43", "PB7", 40, 0),
            ]
            for idx, (pnum, pname, px, py) in enumerate(pin_defs, start=1):
                lines.append(f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"mp{idx}"}}||{{"x":{px},"y":{py}}}|')
                lines.append(f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"ma{idx}_1"}}||{{"parentId":"mp{idx}","key":"Pin Number","value":"{pnum}"}}|')
                lines.append(f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"ma{idx}_2"}}||{{"parentId":"mp{idx}","key":"Pin Name","value":"{pname}"}}|')

            # USB Type-C 连接器符号 (4 脚匹配 SMD 封装，无标称脚数不误报)
            lines.extend([
                '{"type":"DOCHEAD","ticket":50}||{"docType":"SYMBOL","uuid":"sym_usb"}|',
                '{"type":"META","ticket":51,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":52,"id":"up1"}||{"x":-20,"y":10}|',
                '{"type":"ATTR","ticket":53,"id":"ua1"}||{"parentId":"up1","key":"Pin Number","value":"A6"}|',
                '{"type":"ATTR","ticket":54,"id":"ua2"}||{"parentId":"up1","key":"Pin Name","value":"Dp1"}|',
                '{"type":"PIN","ticket":55,"id":"up2"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":56,"id":"ua3"}||{"parentId":"up2","key":"Pin Number","value":"A7"}|',
                '{"type":"ATTR","ticket":57,"id":"ua4"}||{"parentId":"up2","key":"Pin Name","value":"Dn1"}|',
                '{"type":"PIN","ticket":58,"id":"up3"}||{"x":-20,"y":-10}|',
                '{"type":"ATTR","ticket":59,"id":"ua5"}||{"parentId":"up3","key":"Pin Number","value":"A4"}|',
                '{"type":"ATTR","ticket":60,"id":"ua6"}||{"parentId":"up3","key":"Pin Name","value":"VBUS"}|',
                '{"type":"PIN","ticket":61,"id":"up4"}||{"x":-20,"y":-20}|',
                '{"type":"ATTR","ticket":62,"id":"ua7"}||{"parentId":"up4","key":"Pin Number","value":"A1"}|',
                '{"type":"ATTR","ticket":63,"id":"ua8"}||{"parentId":"up4","key":"Pin Name","value":"GND"}|',
                # LDO SOT-23-5（只给 3 脚做简化示例时也会触发；这里 5 脚完整给齐测试不误报）
                '{"type":"DOCHEAD","ticket":70}||{"docType":"SYMBOL","uuid":"sym_ldo5"}|',
                '{"type":"META","ticket":71,"id":"META"}||{"docType":2}|',
            ])
            for idx, (pnum, pname, py) in enumerate([(1, "VIN", 20), (2, "GND", 10), (3, "EN", 0), (4, "NC", -10), (5, "VOUT", -20)], start=1):
                lines.append(f'{{"type":"PIN","ticket":{72 + idx * 3},"id":"lp{idx}"}}||{{"x":-20,"y":{py}}}|')
                lines.append(f'{{"type":"ATTR","ticket":{73 + idx * 3},"id":"la{idx}_1"}}||{{"parentId":"lp{idx}","key":"Pin Number","value":"{pnum}"}}|')
                lines.append(f'{{"type":"ATTR","ticket":{74 + idx * 3},"id":"la{idx}_2"}}||{{"parentId":"lp{idx}","key":"Pin Name","value":"{pname}"}}|')

            lines.extend([
                '{"type":"DOCHEAD","ticket":100}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":101,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":102,"id":"tp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":103,"id":"ta1"}||{"parentId":"tp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":104,"id":"ta2"}||{"parentId":"tp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":105,"id":"tp2"}||{"x":20,"y":0}|',
                '{"type":"ATTR","ticket":106,"id":"ta3"}||{"parentId":"tp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":107,"id":"ta4"}||{"parentId":"tp2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":120}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":121,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":122,"id":"c_u1"}||{"x":200,"y":200}|',
                '{"type":"ATTR","ticket":123,"id":"u1a"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":124,"id":"u1b"}||{"parentId":"c_u1","key":"Manufacturer Part","value":"STM32F103C8T6"}|',
                '{"type":"ATTR","ticket":125,"id":"u1c"}||{"parentId":"c_u1","key":"CPU Core","value":"ARM Cortex-M3"}|',
                '{"type":"ATTR","ticket":126,"id":"u1d"}||{"parentId":"c_u1","key":"Symbol","value":"sym_mcu"}|',
                '{"type":"ATTR","ticket":127,"id":"u1e"}||{"parentId":"c_u1","key":"Supplier Footprint","value":"LQFP-48"}|',
                '{"type":"COMPONENT","ticket":130,"id":"c_j1"}||{"x":60,"y":220}|',
                '{"type":"ATTR","ticket":131,"id":"j1a"}||{"parentId":"c_j1","key":"Designator","value":"J1"}|',
                '{"type":"ATTR","ticket":132,"id":"j1b"}||{"parentId":"c_j1","key":"Manufacturer Part","value":"TYPE-C 16PIN"}|',
                '{"type":"ATTR","ticket":133,"id":"j1c"}||{"parentId":"c_j1","key":"Symbol","value":"sym_usb"}|',
                '{"type":"ATTR","ticket":134,"id":"j1d"}||{"parentId":"c_j1","key":"Supplier Footprint","value":"SMD"}|',
                '{"type":"COMPONENT","ticket":140,"id":"c_u4"}||{"x":360,"y":200}|',
                '{"type":"ATTR","ticket":141,"id":"u4a"}||{"parentId":"c_u4","key":"Designator","value":"U4"}|',
                '{"type":"ATTR","ticket":142,"id":"u4b"}||{"parentId":"c_u4","key":"Manufacturer Part","value":"ME6211C33M5G-N"}|',
                '{"type":"ATTR","ticket":143,"id":"u4c"}||{"parentId":"c_u4","key":"Symbol","value":"sym_ldo5"}|',
                '{"type":"ATTR","ticket":144,"id":"u4d"}||{"parentId":"c_u4","key":"Supplier Footprint","value":"SOT-23-5"}|',
                '{"type":"COMPONENT","ticket":150,"id":"c_f1"}||{"x":360,"y":260}|',
                '{"type":"ATTR","ticket":151,"id":"f1a"}||{"parentId":"c_f1","key":"Designator","value":"F1"}|',
                '{"type":"ATTR","ticket":152,"id":"f1b"}||{"parentId":"c_f1","key":"Manufacturer Part","value":"ASMD1206-075"}|',
                '{"type":"ATTR","ticket":153,"id":"f1c"}||{"parentId":"c_f1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"ATTR","ticket":154,"id":"f1d"}||{"parentId":"c_f1","key":"Supplier Footprint","value":"1206"}|',
                # USB_DM/USB_DP 连线
                '{"type":"WIRE","ticket":160,"id":"w_dm"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":161,"id":"l_dm"}||{"startX":40,"startY":220,"endX":160,"endY":230,"lineGroup":"w_dm"}|',
                '{"type":"ATTR","ticket":162,"id":"wa_dm"}||{"parentId":"w_dm","key":"NET","value":"USB_DM"}|',
                '{"type":"WIRE","ticket":163,"id":"w_dp"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":164,"id":"l_dp"}||{"startX":40,"startY":230,"endX":160,"endY":220,"lineGroup":"w_dp"}|',
                '{"type":"ATTR","ticket":165,"id":"wa_dp"}||{"parentId":"w_dp","key":"NET","value":"USB_DP"}|',
                # 供电网络 VBUS / 5V / 3V3 / GND
                '{"type":"WIRE","ticket":166,"id":"w_vbus"}||{"zIndex":1}|',
                # 绕开 USB_DM 端点 (160, 230)，避免形成 T 形短接。
                '{"type":"LINE","ticket":167,"id":"l_vbus"}||{"startX":40,"startY":210,"endX":200,"endY":210,"lineGroup":"w_vbus"}|',
                '{"type":"LINE","ticket":178,"id":"l_vbus2"}||{"startX":200,"startY":210,"endX":340,"endY":260,"lineGroup":"w_vbus"}|',
                '{"type":"ATTR","ticket":168,"id":"wa_vbus"}||{"parentId":"w_vbus","key":"NET","value":"VBUS"}|',
                '{"type":"WIRE","ticket":169,"id":"w_5v"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":170,"id":"l_5v"}||{"startX":380,"startY":260,"endX":340,"endY":220,"lineGroup":"w_5v"}|',
                '{"type":"ATTR","ticket":171,"id":"wa_5v"}||{"parentId":"w_5v","key":"NET","value":"5V"}|',
                '{"type":"WIRE","ticket":172,"id":"w_3v3"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":173,"id":"l_3v3"}||{"startX":340,"startY":180,"endX":240,"endY":230,"lineGroup":"w_3v3"}|',
                '{"type":"ATTR","ticket":174,"id":"wa_3v3"}||{"parentId":"w_3v3","key":"NET","value":"3V3"}|',
                '{"type":"WIRE","ticket":175,"id":"w_gnd"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":176,"id":"l_gnd"}||{"startX":40,"startY":200,"endX":340,"endY":210,"lineGroup":"w_gnd"}|',
                '{"type":"ATTR","ticket":177,"id":"wa_gnd"}||{"parentId":"w_gnd","key":"NET","value":"GND"}|',
            ])
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            full = analyze_project(root, include_layout_preview=True)
            pins = {p["pin_name"]: p for p in full["mcu"]["pins"]}
            self.assertEqual(pins["PA11/USB1DM"]["role"], "USB")
            self.assertFalse(pins["PA11/USB1DM"]["software_gpio"])
            self.assertEqual(pins["PA12/USB1DP"]["role"], "USB")
            self.assertFalse(pins["PA12/USB1DP"]["software_gpio"])

            mismatch = [i for i in full["diagnostics"]["issues"] if i["code"] == "PIN_COUNT_MISMATCH"]
            self.assertEqual(len(mismatch), 1)
            self.assertEqual(mismatch[0]["targets"], ["U1"])
            self.assertEqual(mismatch[0]["severity"], "warning")

            # 完整模式非 null 审查字段检查
            for key in ("components", "key_components", "power_summary", "wires", "bounds", "layout_preview"):
                self.assertIsNotNone(full.get(key), f"{key} should not be None")
            pwr_des = {c["designator"] for c in full["power_summary"]["power_components"]}
            self.assertTrue({"U4", "F1", "J1"}.issubset(pwr_des))

    def test_pcb_pad_net_consistency_and_mismatch_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "sch_pcb_board"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "pcb").mkdir(parents=True, exist_ok=True)
            (root / "SchPcb.eprj3").write_text(json.dumps({"name": "SchPcb"}), encoding="utf-8")

            sch_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":3,"id":"sp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":4,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":5,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":6,"id":"sp2"}||{"x":20,"y":0}|',
                '{"type":"ATTR","ticket":7,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":8,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":10}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":11,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":12,"id":"c_r1"}||{"x":100,"y":100}|',
                '{"type":"ATTR","ticket":13,"id":"ra1"}||{"parentId":"c_r1","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":14,"id":"ra2"}||{"parentId":"c_r1","key":"Value","value":"1k"}|',
                '{"type":"ATTR","ticket":15,"id":"ra3"}||{"parentId":"c_r1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"ATTR","ticket":16,"id":"ra4"}||{"parentId":"c_r1","key":"Supplier Footprint","value":"0603"}|',
                '{"type":"ATTR","ticket":17,"id":"ra5"}||{"parentId":"c_r1","key":"Supplier Part","value":"C21190"}|',
                '{"type":"COMPONENT","ticket":18,"id":"c_c1"}||{"x":200,"y":100}|',
                '{"type":"ATTR","ticket":19,"id":"ca1"}||{"parentId":"c_c1","key":"Designator","value":"C1"}|',
                '{"type":"ATTR","ticket":20,"id":"ca2"}||{"parentId":"c_c1","key":"Value","value":"100nF"}|',
                '{"type":"ATTR","ticket":21,"id":"ca3"}||{"parentId":"c_c1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"ATTR","ticket":22,"id":"ca4"}||{"parentId":"c_c1","key":"Supplier Footprint","value":"0402"}|',
                '{"type":"ATTR","ticket":23,"id":"ca5"}||{"parentId":"c_c1","key":"Supplier Part","value":"C1525"}|',
                '{"type":"WIRE","ticket":30,"id":"w1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":31,"id":"l1"}||{"startX":60,"startY":100,"endX":80,"endY":100,"lineGroup":"w1"}|',
                '{"type":"ATTR","ticket":32,"id":"wa1"}||{"parentId":"w1","key":"NET","value":"VCC_3V3"}|',
                '{"type":"WIRE","ticket":33,"id":"w2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":34,"id":"l2"}||{"startX":120,"startY":100,"endX":180,"endY":100,"lineGroup":"w2"}|',
                '{"type":"ATTR","ticket":35,"id":"wa2"}||{"parentId":"w2","key":"NET","value":"SIG_A"}|',
                '{"type":"WIRE","ticket":36,"id":"w3"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":37,"id":"l3"}||{"startX":220,"startY":100,"endX":240,"endY":100,"lineGroup":"w3"}|',
                '{"type":"ATTR","ticket":38,"id":"wa3"}||{"parentId":"w3","key":"NET","value":"GND"}|',
            ]
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")

            def _write_pcb(r1_p2_net: str) -> None:
                pcb_lines = [
                    '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB"}|',
                    '{"type":"META","ticket":2,"id":"META"}||{"title":"PCB1"}|',
                    '{"type":"LAYER","ticket":3,"id":"L1"}||{"layerType":"TOP","use":true}|',
                    '{"type":"LAYER","ticket":4,"id":"L2"}||{"layerType":"BOTTOM","use":true}|',
                    '{"type":"COMPONENT","ticket":10,"id":"pc_r1"}||{"x":100,"y":100}|',
                    '{"type":"ATTR","ticket":11,"id":"pra1"}||{"parentId":"pc_r1","key":"Designator","value":"R1"}|',
                    '{"type":"COMPONENT","ticket":12,"id":"pc_c1"}||{"x":200,"y":100}|',
                    '{"type":"ATTR","ticket":13,"id":"pca1"}||{"parentId":"pc_c1","key":"Designator","value":"C1"}|',
                    # 无电气焊盘纯丝印图形器件 U6，不应触发误报
                    '{"type":"COMPONENT","ticket":14,"id":"pc_u6"}||{"x":300,"y":100}|',
                    '{"type":"ATTR","ticket":15,"id":"pu6a"}||{"parentId":"pc_u6","key":"Designator","value":"U6"}|',
                    '{"type":"PAD_NET","ticket":20,"id":["PAD_NET","pc_r1","1","e1"]}||{"padNet":"VCC_3V3"}|',
                    f'{{"type":"PAD_NET","ticket":21,"id":["PAD_NET","pc_r1","2","e2"]}}||{{"padNet":"{r1_p2_net}"}}|',
                    '{"type":"PAD_NET","ticket":22,"id":["PAD_NET","pc_c1","1","e3"]}||{"padNet":"SIG_A"}|',
                    '{"type":"PAD_NET","ticket":23,"id":["PAD_NET","pc_c1","2","e4"]}||{"padNet":"GND"}|',
                ]
                (root / "pcb" / "PCB1.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")

            _write_pcb("SIG_A")
            ok_res = analyze_project(root, include_layout_preview=False)
            ok_cons = ok_res.get("pcb_consistency") or {}
            self.assertTrue(ok_cons["checked"])
            self.assertTrue(ok_cons["ok"])
            self.assertEqual(ok_cons["matched_pins"], 4)
            self.assertEqual(ok_cons["pcb_non_electrical_components"], ["U6"])
            self.assertEqual([i for i in ok_res["diagnostics"]["issues"] if i["code"] == "PCB_NET_MISMATCH"], [])

            _write_pcb("SIG_WRONG")
            bad_res = analyze_project(root, include_layout_preview=False)
            bad_cons = bad_res.get("pcb_consistency") or {}
            self.assertTrue(bad_cons["checked"])
            self.assertFalse(bad_cons["ok"])
            self.assertEqual(bad_cons["mismatch_count"], 1)
            self.assertEqual(bad_cons["mismatches"][0]["designator"], "R1")
            pcb_issues = [i for i in bad_res["diagnostics"]["issues"] if i["code"] == "PCB_NET_MISMATCH"]
            self.assertEqual(len(pcb_issues), 1)
            self.assertEqual(pcb_issues[0]["severity"], "warning")

    def test_cross_sheet_local_comp_id_and_multi_pcb_isolation(self) -> None:
        """验证跨页同局部 comp_id 与多 PCB 同局部 ID 互不覆盖。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "multi_sheet_collision"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "pcb").mkdir(parents=True, exist_ok=True)
            (root / "MultiSheet.eprj3").write_text(json.dumps({"name": "MultiSheet"}), encoding="utf-8")

            sym_mcu = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_mcu"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            for idx in range(1, 9):
                pname = f"GPIO{idx}" if idx <= 6 else ("VCC" if idx == 7 else "GND")
                sym_mcu.extend([
                    f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"mp{idx}"}}||{{"x":-20,"y":{idx * 10}}}|',
                    f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"ma{idx}n"}}||{{"parentId":"mp{idx}","key":"Pin Number","value":"{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"ma{idx}m"}}||{{"parentId":"mp{idx}","key":"Pin Name","value":"{pname}"}}|',
                ])
            sym_res = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":3,"id":"rp1"}||{"x":-15,"y":0}|',
                '{"type":"ATTR","ticket":4,"id":"ra1"}||{"parentId":"rp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":5,"id":"ra2"}||{"parentId":"rp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":6,"id":"rp2"}||{"x":15,"y":0}|',
                '{"type":"ATTR","ticket":7,"id":"ra3"}||{"parentId":"rp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":8,"id":"ra4"}||{"parentId":"rp2","key":"Pin Name","value":"2"}|',
            ]

            # 第 1 页：U1 使用局部 id=e37
            p1_lines = sym_mcu + [
                '{"type":"DOCHEAD","ticket":50}||{"docType":"SCH_PAGE","uuid":"p1"}|',
                '{"type":"META","ticket":51,"id":"META"}||{"title":"01_MCU"}|',
                '{"type":"COMPONENT","ticket":52,"id":"e37"}||{"x":100,"y":100}|',
                '{"type":"ATTR","ticket":53,"id":"a1"}||{"parentId":"e37","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":54,"id":"a2"}||{"parentId":"e37","key":"Name","value":"ESP32-P4"}|',
                '{"type":"ATTR","ticket":55,"id":"a3"}||{"parentId":"e37","key":"Symbol","value":"sym_mcu"}|',
                '{"type":"ATTR","ticket":56,"id":"a4"}||{"parentId":"e37","key":"Supplier Footprint","value":"QFN-16"}|',
                '{"type":"ATTR","ticket":57,"id":"a5"}||{"parentId":"e37","key":"Supplier Part","value":"C1001"}|',
                '{"type":"WIRE","ticket":60,"id":"w1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":61,"id":"l1"}||{"startX":60,"startY":110,"endX":80,"endY":110,"lineGroup":"w1"}|',
                '{"type":"ATTR","ticket":62,"id":"wa1"}||{"parentId":"w1","key":"NET","value":"LED_SIG"}|',
            ]
            # 第 2 页：R1 同样使用局部 id=e37（曾导致跨页覆盖掉 U1 或污染 U1 引脚）
            p2_lines = sym_res + [
                '{"type":"DOCHEAD","ticket":50}||{"docType":"SCH_PAGE","uuid":"p2"}|',
                '{"type":"META","ticket":51,"id":"META"}||{"title":"02_LED"}|',
                '{"type":"COMPONENT","ticket":52,"id":"e37"}||{"x":200,"y":100}|',
                '{"type":"ATTR","ticket":53,"id":"a1"}||{"parentId":"e37","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":54,"id":"a2"}||{"parentId":"e37","key":"Name","value":"1k"}|',
                '{"type":"ATTR","ticket":55,"id":"a3"}||{"parentId":"e37","key":"Symbol","value":"sym_2p"}|',
                '{"type":"ATTR","ticket":56,"id":"a4"}||{"parentId":"e37","key":"Supplier Footprint","value":"0603"}|',
                '{"type":"ATTR","ticket":57,"id":"a5"}||{"parentId":"e37","key":"Supplier Part","value":"C2002"}|',
                '{"type":"WIRE","ticket":60,"id":"w1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":61,"id":"l1"}||{"startX":160,"startY":100,"endX":185,"endY":100,"lineGroup":"w1"}|',
                '{"type":"ATTR","ticket":62,"id":"wa1"}||{"parentId":"w1","key":"NET","value":"LED_SIG"}|',
                '{"type":"WIRE","ticket":63,"id":"w2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":64,"id":"l2"}||{"startX":215,"startY":100,"endX":240,"endY":100,"lineGroup":"w2"}|',
                '{"type":"ATTR","ticket":65,"id":"wa2"}||{"parentId":"w2","key":"NET","value":"GND"}|',
            ]
            (root / "sch" / "Main" / "01_MCU.esch2").write_text("\n".join(p1_lines) + "\n", encoding="utf-8")
            (root / "sch" / "Main" / "02_LED.esch2").write_text("\n".join(p2_lines) + "\n", encoding="utf-8")

            # 两张 PCB 也各自使用相同局部 id=e37
            pcb1 = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"PCB_A"}|',
                '{"type":"COMPONENT","ticket":3,"id":"e37"}||{"x":10,"y":10}|',
                '{"type":"ATTR","ticket":4,"id":"pa1"}||{"parentId":"e37","key":"Designator","value":"U1"}|',
                '{"type":"PAD_NET","ticket":5,"id":["PAD_NET","e37","1","p1"]}||{"padNet":"LED_SIG"}|',
            ]
            pcb2 = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"PCB_B"}|',
                '{"type":"COMPONENT","ticket":3,"id":"e37"}||{"x":20,"y":20}|',
                '{"type":"ATTR","ticket":4,"id":"pa1"}||{"parentId":"e37","key":"Designator","value":"R1"}|',
                '{"type":"PAD_NET","ticket":5,"id":["PAD_NET","e37","1","p1"]}||{"padNet":"LED_SIG"}|',
                '{"type":"PAD_NET","ticket":6,"id":["PAD_NET","e37","2","p2"]}||{"padNet":"GND"}|',
            ]
            (root / "pcb" / "PCB_A.epcb2").write_text("\n".join(pcb1) + "\n", encoding="utf-8")
            (root / "pcb" / "PCB_B.epcb2").write_text("\n".join(pcb2) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=True)
            self.assertEqual(res["component_count"], 2)
            self.assertEqual(res["mcu"]["designator"], "U1")
            self.assertEqual(res["mcu"]["total_pins"], 8)
            self.assertEqual(res["mcu"]["connected_pins"], 1)
            self.assertTrue(res["pcb_consistency"]["ok"])
            self.assertEqual(res["pcb_consistency"]["matched_pins"], 3)
            # 封装标称 16 脚但符号仅 8 脚，应恢复触发 PIN_COUNT_MISMATCH
            codes = {item["code"] for item in res["diagnostics"]["issues"]}
            self.assertIn("PIN_COUNT_MISMATCH", codes)

    def test_pin_transform_y_axis_down_and_mirror_rotations(self) -> None:
        """验证 Y-down 坐标系 0/90/180/270 与镜像组合及 270 度无源器件连线准确。"""
        # Y-up 与 Y-down 的 90/270 方向应准确区分，0/180 保持对称
        self.assertEqual(transform_pin_tip(15, 0, 100, -100, 90, False, "up"), (100.0, -85.0))
        self.assertEqual(transform_pin_tip(15, 0, 100, -100, 90, False, "down"), (100.0, -115.0))
        self.assertEqual(transform_pin_tip(15, 0, 100, -100, 270, False, "down"), (100.0, -85.0))
        self.assertEqual(transform_pin_tip(15, 0, 100, -100, 270, True, "down"), (100.0, -115.0))
        self.assertEqual(transform_pin_tip(15, 5, 100, -100, 180, True, "down"), (115.0, -105.0))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ydown_rot_270"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "pcb").mkdir(parents=True, exist_ok=True)
            (root / "YDown.eprj3").write_text(json.dumps({"name": "YDown"}), encoding="utf-8")

            # 复现真实 Y-down 电容 C1（rotation=270, 1 脚在 (-15,0)->(135,-685)->+3V3, 2 脚在 (+15,0)->(135,-655)->GND）
            sch_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_cap"}|',
                '{"type":"CANVAS","ticket":2,"id":"CANVAS"}||{"originX":0,"originY":0}|',
                '{"type":"META","ticket":3,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":4,"id":"p1"}||{"x":-15,"y":0}|',
                '{"type":"ATTR","ticket":5,"id":"a1"}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":6,"id":"a2"}||{"parentId":"p1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":7,"id":"p2"}||{"x":15,"y":0}|',
                '{"type":"ATTR","ticket":8,"id":"a3"}||{"parentId":"p2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":9,"id":"a4"}||{"parentId":"p2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":10}||{"docType":"SCH_PAGE","uuid":"sp1"}|',
                '{"type":"CANVAS","ticket":11,"id":"CANVAS"}||{"originX":0,"originY":0}|',
                '{"type":"META","ticket":12,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":13,"id":"c1"}||{"x":135,"y":-670,"rotation":270,"isMirror":false}|',
                '{"type":"ATTR","ticket":14,"id":"ca1"}||{"parentId":"c1","key":"Designator","value":"C1"}|',
                '{"type":"ATTR","ticket":15,"id":"ca2"}||{"parentId":"c1","key":"Symbol","value":"sym_cap"}|',
                '{"type":"ATTR","ticket":16,"id":"ca3"}||{"parentId":"c1","key":"Supplier Footprint","value":"0805"}|',
                '{"type":"WIRE","ticket":20,"id":"wg"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":21,"id":"lg"}||{"startX":135,"startY":-655,"endX":135,"endY":-640,"lineGroup":"wg"}|',
                '{"type":"ATTR","ticket":22,"id":"wag"}||{"parentId":"wg","key":"NET","value":"GND"}|',
                '{"type":"WIRE","ticket":23,"id":"wv"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":24,"id":"lv"}||{"startX":135,"startY":-685,"endX":200,"endY":-685,"lineGroup":"wv"}|',
                '{"type":"ATTR","ticket":25,"id":"wav"}||{"parentId":"wv","key":"NET","value":"+3V3"}|',
            ]
            pcb_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"PCB1"}|',
                '{"type":"COMPONENT","ticket":3,"id":"pc1"}||{"x":10,"y":10}|',
                '{"type":"ATTR","ticket":4,"id":"pa1"}||{"parentId":"pc1","key":"Designator","value":"C1"}|',
                '{"type":"PAD_NET","ticket":5,"id":["PAD_NET","pc1","1","x1"]}||{"padNet":"+3V3"}|',
                '{"type":"PAD_NET","ticket":6,"id":["PAD_NET","pc1","2","x2"]}||{"padNet":"GND"}|',
            ]
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")
            (root / "pcb" / "PCB1.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=False)
            self.assertTrue(res["pcb_consistency"]["ok"], res["pcb_consistency"])
            self.assertEqual(res["pcb_consistency"]["matched_pins"], 2)

    def test_auto_mcu_aggregates_multi_unit_parts_and_tightens_swd_and_typo_rules(self) -> None:
        """验证跨页多子部件自动聚合、FPC 插座不误判 SWD 以及合法总线对豁免拼写误报。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "multi_unit_and_fpc"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "MultiUnit.eprj3").write_text(json.dumps({"name": "MultiUnit"}), encoding="utf-8")

            sym_mcu_hdr = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_u1_multi"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            # Unit 1: pins 1..4; Unit 2: pins 5..10 (跨两页放置)
            u1_pins = [
                ("1", "GPIO4", "U1.1", -20, 30),
                ("2", "GPIO6", "U1.1", -20, 20),
                ("3", "VCC", "U1.1", -20, 10),
                ("4", "GND", "U1.1", -20, 0),
                ("5", "GPIO10", "U1.2", 20, 50),
                ("6", "GPIO11", "U1.2", 20, 40),
                ("7", "GPIO12", "U1.2", 20, 30),
                ("8", "GPIO13", "U1.2", 20, 20),
                ("9", "GPIO14", "U1.2", 20, 10),
                ("10", "GPIO15", "U1.2", 20, 0),
            ]
            for idx, (pnum, pname, part_id, px, py) in enumerate(u1_pins, start=1):
                sym_mcu_hdr.extend([
                    f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"up{idx}"}}||{{"x":{px},"y":{py},"partId":"{part_id}"}}|',
                    f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"ua{idx}n"}}||{{"parentId":"up{idx}","key":"Pin Number","value":"{pnum}"}}|',
                    f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"ua{idx}m"}}||{{"parentId":"up{idx}","key":"Pin Name","value":"{pname}"}}|',
                ])

            sym_2p = [
                '{"type":"DOCHEAD","ticket":100}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":101,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":102,"id":"sp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":103,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":104,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":105,"id":"sp2"}||{"x":20,"y":0}|',
                '{"type":"ATTR","ticket":106,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":107,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
            ]

            p1 = sym_mcu_hdr + sym_2p + [
                '{"type":"DOCHEAD","ticket":200}||{"docType":"SCH_PAGE","uuid":"p1"}|',
                '{"type":"META","ticket":201,"id":"META"}||{"title":"Sheet1"}|',
                '{"type":"COMPONENT","ticket":202,"id":"c_u1a"}||{"x":100,"y":100,"partId":"U1.1"}|',
                '{"type":"ATTR","ticket":203,"id":"u1a1"}||{"parentId":"c_u1a","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":204,"id":"u1a2"}||{"parentId":"c_u1a","key":"Manufacturer Part","value":"ESP32-P4NRW32X"}|',
                '{"type":"ATTR","ticket":205,"id":"u1a3"}||{"parentId":"c_u1a","key":"Symbol","value":"sym_u1_multi"}|',
                '{"type":"ATTR","ticket":206,"id":"u1a4"}||{"parentId":"c_u1a","key":"Supplier Footprint","value":"QFN-104"}|',
                # FPC 连接器 J201（不得误判为 SWD）
                '{"type":"COMPONENT","ticket":210,"id":"c_j201"}||{"x":20,"y":125}|',
                '{"type":"ATTR","ticket":211,"id":"j1"}||{"parentId":"c_j201","key":"Designator","value":"J201"}|',
                '{"type":"ATTR","ticket":212,"id":"j2"}||{"parentId":"c_j201","key":"Name","value":"FH26W-31S-0.3SHW(60)"}|',
                '{"type":"ATTR","ticket":213,"id":"j3"}||{"parentId":"c_j201","key":"Symbol","value":"sym_2p"}|',
                '{"type":"ATTR","ticket":214,"id":"j4"}||{"parentId":"c_j201","key":"Supplier Footprint","value":"FPC-2"}|',
                '{"type":"WIRE","ticket":220,"id":"w_lcd"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":221,"id":"l_lcd"}||{"startX":40,"startY":125,"endX":80,"endY":130,"lineGroup":"w_lcd"}|',
                '{"type":"ATTR","ticket":222,"id":"wa_lcd"}||{"parentId":"w_lcd","key":"NET","value":"LCD_RESET_N"}|',
                '{"type":"WIRE","ticket":223,"id":"w_tp"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":224,"id":"l_tp"}||{"startX":0,"startY":125,"endX":80,"endY":120,"lineGroup":"w_tp"}|',
                '{"type":"ATTR","ticket":225,"id":"wa_tp"}||{"parentId":"w_tp","key":"NET","value":"TP_INT"}|',
            ]
            p2 = sym_mcu_hdr + sym_2p + [
                '{"type":"DOCHEAD","ticket":300}||{"docType":"SCH_PAGE","uuid":"p2"}|',
                '{"type":"META","ticket":301,"id":"META"}||{"title":"Sheet2"}|',
                '{"type":"COMPONENT","ticket":302,"id":"c_u1b"}||{"x":100,"y":100,"partId":"U1.2"}|',
                '{"type":"ATTR","ticket":303,"id":"u1b1"}||{"parentId":"c_u1b","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":304,"id":"u1b2"}||{"parentId":"c_u1b","key":"Manufacturer Part","value":"ESP32-P4NRW32X"}|',
                '{"type":"ATTR","ticket":305,"id":"u1b3"}||{"parentId":"c_u1b","key":"Symbol","value":"sym_u1_multi"}|',
                '{"type":"ATTR","ticket":306,"id":"u1b4"}||{"parentId":"c_u1b","key":"Supplier Footprint","value":"QFN-104"}|',
                # 合法成对总线 FLASH_CK/FLASH_CS, FLASH_D/FLASH_Q, LED_A/LED_K 与真实拼写错误 UART_TX/URAT_TX
                '{"type":"WIRE","ticket":310,"id":"wf1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":311,"id":"lf1"}||{"startX":120,"startY":150,"endX":150,"endY":150,"lineGroup":"wf1"}|',
                '{"type":"ATTR","ticket":312,"id":"waf1"}||{"parentId":"wf1","key":"NET","value":"FLASH_CK"}|',
                '{"type":"WIRE","ticket":313,"id":"wf2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":314,"id":"lf2"}||{"startX":120,"startY":140,"endX":150,"endY":140,"lineGroup":"wf2"}|',
                '{"type":"ATTR","ticket":315,"id":"waf2"}||{"parentId":"wf2","key":"NET","value":"FLASH_CS"}|',
                '{"type":"WIRE","ticket":316,"id":"wf3"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":317,"id":"lf3"}||{"startX":120,"startY":130,"endX":150,"endY":130,"lineGroup":"wf3"}|',
                '{"type":"ATTR","ticket":318,"id":"waf3"}||{"parentId":"wf3","key":"NET","value":"FLASH_D"}|',
                '{"type":"WIRE","ticket":319,"id":"wf4"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":320,"id":"lf4"}||{"startX":120,"startY":120,"endX":150,"endY":120,"lineGroup":"wf4"}|',
                '{"type":"ATTR","ticket":321,"id":"waf4"}||{"parentId":"wf4","key":"NET","value":"FLASH_Q"}|',
                '{"type":"WIRE","ticket":322,"id":"wf5"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":323,"id":"lf5"}||{"startX":120,"startY":110,"endX":150,"endY":110,"lineGroup":"wf5"}|',
                '{"type":"ATTR","ticket":324,"id":"waf5"}||{"parentId":"wf5","key":"NET","value":"LED_A"}|',
                '{"type":"WIRE","ticket":325,"id":"wf6"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":326,"id":"lf6"}||{"startX":120,"startY":100,"endX":150,"endY":100,"lineGroup":"wf6"}|',
                '{"type":"ATTR","ticket":327,"id":"waf6"}||{"parentId":"wf6","key":"NET","value":"LED_K"}|',
                # 在两个电阻之间放 UART_TX 与 URAT_TX 确认真错仍能被捕获
                '{"type":"COMPONENT","ticket":330,"id":"c_r1"}||{"x":220,"y":200}|',
                '{"type":"ATTR","ticket":331,"id":"r1a"}||{"parentId":"c_r1","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":332,"id":"r1b"}||{"parentId":"c_r1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"ATTR","ticket":333,"id":"r1c"}||{"parentId":"c_r1","key":"Supplier Footprint","value":"0603"}|',
                '{"type":"WIRE","ticket":334,"id":"wu1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":335,"id":"lu1"}||{"startX":200,"startY":200,"endX":180,"endY":200,"lineGroup":"wu1"}|',
                '{"type":"ATTR","ticket":336,"id":"wau1"}||{"parentId":"wu1","key":"NET","value":"UART_TX"}|',
                '{"type":"WIRE","ticket":337,"id":"wu2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":338,"id":"lu2"}||{"startX":240,"startY":200,"endX":260,"endY":200,"lineGroup":"wu2"}|',
                '{"type":"ATTR","ticket":339,"id":"wau2"}||{"parentId":"wu2","key":"NET","value":"URAT_TX"}|',
            ]
            (root / "sch" / "Main" / "Sheet1.esch2").write_text("\n".join(p1) + "\n", encoding="utf-8")
            (root / "sch" / "Main" / "Sheet2.esch2").write_text("\n".join(p2) + "\n", encoding="utf-8")

            # 不传 mcu_designator，自动选主控应跨页完整聚合 U1.1 (4脚) + U1.2 (6脚) = 10 脚
            res = analyze_project(root, include_layout_preview=False)
            mcu = res["mcu"]
            self.assertEqual(mcu["designator"], "U1")
            self.assertEqual(mcu["total_pins"], 10)
            self.assertEqual(mcu["connected_pins"], 8)

            pins = {p["pin_name"]: p for p in mcu["pins"]}
            self.assertNotEqual(pins["GPIO4"]["role"], "SWD")
            self.assertTrue(pins["GPIO4"]["software_gpio"])
            self.assertNotEqual(pins["GPIO6"]["role"], "SWD")
            self.assertTrue(pins["GPIO6"]["software_gpio"])

            typos = [i for i in res["diagnostics"]["issues"] if i["code"] == "NET_TYPO_SUSPECT"]
            self.assertEqual(len(typos), 1)
            self.assertEqual(set(typos[0]["targets"]), {"UART_TX", "URAT_TX"})

    def test_symbol_canvas_origin_offset_and_multiboard_isolation(self) -> None:
        """验证符号非零 CANVAS 原点扣偏接网，以及多 BOARD 工程单板隔离与显式切板。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "multiboard_origin"
            (root / "sch" / "MainSch").mkdir(parents=True, exist_ok=True)
            (root / "sch" / "AuxSch").mkdir(parents=True, exist_ok=True)
            (root / "pcb").mkdir(parents=True, exist_ok=True)

            index_obj = {
                "name": "MultiBoardDemo",
                "format": "folder",
                "profile": {
                    "boards": {
                        "b1": {"uuid": "b1", "title": "MainBoard", "zIndex": 1},
                        "b2": {"uuid": "b2", "title": "AuxBoard", "zIndex": 2},
                    },
                    "schematics": {
                        "s1": {"uuid": "s1", "name": "MainSch", "board": "b1"},
                        "s2": {"uuid": "s2", "name": "AuxSch", "board": "b2"},
                    },
                    "pcbs": {
                        "p1": {"uuid": "p1", "title": "MainPCB", "board": "b1"},
                        "p2": {"uuid": "p2", "title": "AuxPCB", "board": "b2"},
                    },
                },
            }
            (root / "MultiBoardDemo.eprj3").write_text(json.dumps(index_obj, ensure_ascii=False), encoding="utf-8")

            # 带非零 CANVAS 原点 (-50, 20) 的 MCU 符号：引脚1在(-90, 0) -> 扣偏后(-40, -20)
            sym_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_off"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
                '{"type":"CANVAS","ticket":3,"id":"CANVAS"}||{"originX":-50,"originY":20}|',
                '{"type":"PIN","ticket":4,"id":"p1"}||{"x":-90,"y":0}|',
                '{"type":"ATTR","ticket":5,"id":"pa1"}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":6,"id":"pa2"}||{"parentId":"p1","key":"Pin Name","value":"GPIO1"}|',
            ]
            for idx in range(2, 9):
                pname = f"GPIO{idx}" if idx <= 6 else ("VCC" if idx == 7 else "GND")
                sym_lines.extend([
                    f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"p{idx}"}}||{{"x":-90,"y":{idx * 10}}}|',
                    f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"pa{idx}n"}}||{{"parentId":"p{idx}","key":"Pin Number","value":"{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"pa{idx}m"}}||{{"parentId":"p{idx}","key":"Pin Name","value":"{pname}"}}|',
                ])

            # MainSch 有 2 个器件 U1 (STM32) + R1；实例在 (690, -180)，引脚1实际世界坐标应为 (650, -200)
            main_sch = sym_lines + [
                '{"type":"DOCHEAD","ticket":100}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":101,"id":"META"}||{"title":"Core User"}|',
                '{"type":"COMPONENT","ticket":102,"id":"m_u1"}||{"x":690,"y":-180}|',
                '{"type":"ATTR","ticket":103,"id":"mu1a"}||{"parentId":"m_u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":104,"id":"mu1b"}||{"parentId":"m_u1","key":"Manufacturer Part","value":"STM32F103C8T6"}|',
                '{"type":"ATTR","ticket":105,"id":"mu1c"}||{"parentId":"m_u1","key":"Symbol","value":"sym_off"}|',
                '{"type":"COMPONENT","ticket":106,"id":"m_r1"}||{"x":640,"y":-180}|',
                '{"type":"ATTR","ticket":107,"id":"mr1a"}||{"parentId":"m_r1","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":108,"id":"mr1b"}||{"parentId":"m_r1","key":"Symbol","value":"sym_off"}|',
                '{"type":"WIRE","ticket":110,"id":"mw1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":111,"id":"ml1"}||{"startX":650,"startY":-200,"endX":600,"endY":-200,"lineGroup":"mw1"}|',
                '{"type":"ATTR","ticket":112,"id":"mwa1"}||{"parentId":"mw1","key":"NET","value":"MAIN_SIG"}|',
            ]
            # AuxSch 同样有 U1 (ESP32)（位号同为 U1，验证默认隔离不冲突，切板后可切到 AuxBoard）
            aux_sch = sym_lines + [
                '{"type":"DOCHEAD","ticket":200}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":201,"id":"META"}||{"title":"AuxSheet"}|',
                '{"type":"COMPONENT","ticket":202,"id":"a_u1"}||{"x":690,"y":-180}|',
                '{"type":"ATTR","ticket":203,"id":"au1a"}||{"parentId":"a_u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":204,"id":"au1b"}||{"parentId":"a_u1","key":"Manufacturer Part","value":"ESP32-S3"}|',
                '{"type":"ATTR","ticket":205,"id":"au1c"}||{"parentId":"a_u1","key":"Symbol","value":"sym_off"}|',
                '{"type":"WIRE","ticket":210,"id":"aw1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":211,"id":"al1"}||{"startX":650,"startY":-200,"endX":600,"endY":-200,"lineGroup":"aw1"}|',
                '{"type":"ATTR","ticket":212,"id":"awa1"}||{"parentId":"aw1","key":"NET","value":"AUX_SIG"}|',
            ]
            (root / "sch" / "MainSch" / "P1.esch2").write_text("\n".join(main_sch) + "\n", encoding="utf-8")
            (root / "sch" / "AuxSch" / "P1.esch2").write_text("\n".join(aux_sch) + "\n", encoding="utf-8")

            # 两套独立 PCB（MainPCB 配 MAIN_SIG，AuxPCB 配 AUX_SIG）
            (root / "pcb" / "MainPCB.epcb2").write_text(
                "\n".join([
                    '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB"}|',
                    '{"type":"META","ticket":2,"id":"META"}||{"title":"MainPCB"}|',
                    '{"type":"COMPONENT","ticket":3,"id":"pu1"}||{"x":0,"y":0}|',
                    '{"type":"ATTR","ticket":4,"id":"pa1"}||{"parentId":"pu1","key":"Designator","value":"U1"}|',
                    '{"type":"COMPONENT","ticket":5,"id":"pr1"}||{"x":10,"y":0}|',
                    '{"type":"ATTR","ticket":6,"id":"pa2"}||{"parentId":"pr1","key":"Designator","value":"R1"}|',
                    '{"type":"PAD_NET","ticket":7,"id":["PAD_NET","pu1","1","e1"]}||{"padNet":"MAIN_SIG"}|',
                    '{"type":"PAD_NET","ticket":8,"id":["PAD_NET","pr1","1","e2"]}||{"padNet":"MAIN_SIG"}|',
                ]) + "\n",
                encoding="utf-8",
            )
            (root / "pcb" / "AuxPCB.epcb2").write_text(
                "\n".join([
                    '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB"}|',
                    '{"type":"META","ticket":2,"id":"META"}||{"title":"AuxPCB"}|',
                    '{"type":"COMPONENT","ticket":3,"id":"pu1"}||{"x":0,"y":0}|',
                    '{"type":"ATTR","ticket":4,"id":"pa1"}||{"parentId":"pu1","key":"Designator","value":"U1"}|',
                    '{"type":"PAD_NET","ticket":5,"id":["PAD_NET","pu1","1","e1"]}||{"padNet":"AUX_SIG"}|',
                ]) + "\n",
                encoding="utf-8",
            )

            default_res = analyze_project(root, include_layout_preview=False)
            self.assertEqual(default_res["selected_board"], "MainBoard")
            self.assertEqual(default_res["available_boards"], ["MainBoard", "AuxBoard"])
            self.assertEqual(default_res["component_count"], 2)
            self.assertEqual(default_res["mcu"]["name"], "STM32F103C8T6")
            self.assertEqual(default_res["mcu"]["connected_pins"], 1)
            self.assertEqual(default_res["mcu"]["pins"][0]["net"], "MAIN_SIG")
            self.assertTrue(default_res["pcb_consistency"]["ok"])
            dup_issues = [i for i in default_res["diagnostics"]["issues"] if i["code"] == "DUPLICATE_DESIGNATOR"]
            self.assertEqual(dup_issues, [])

            aux_res = analyze_project(root, include_layout_preview=False, board="AuxBoard")
            self.assertEqual(aux_res["selected_board"], "AuxBoard")
            self.assertEqual(aux_res["component_count"], 1)
            self.assertEqual(aux_res["mcu"]["name"], "ESP32-S3")
            self.assertEqual(aux_res["mcu"]["pins"][0]["net"], "AUX_SIG")
            self.assertTrue(aux_res["pcb_consistency"]["ok"])

            with self.assertRaises(ValueError):
                analyze_project(root, board="NonExistBoard")

    def test_non_mcu_driver_rejected_and_av_clock_power_pairs_exempted(self) -> None:
        """验证 24 脚电机驱动芯片不误判为主控，且音视频/电源时序信号对不误报拼写错误而真错仍检出。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "driver_and_pairs"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "DriverDemo.eprj3").write_text(json.dumps({"name": "DriverDemo"}), encoding="utf-8")

            sym_drv = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_drv"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            drv_pins = ["REF", "RC2", "SLEEP#", "OUT2B", "LOAD1", "GND", "SENSE2", "OUT2A", "STEP", "DIR", "MS1", "VDD"] * 2
            for idx, pname in enumerate(drv_pins, start=1):
                sym_drv.extend([
                    f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"dp{idx}"}}||{{"x":-20,"y":{idx * 10}}}|',
                    f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"da{idx}n"}}||{{"parentId":"dp{idx}","key":"Pin Number","value":"{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"da{idx}m"}}||{{"parentId":"dp{idx}","key":"Pin Name","value":"{pname}"}}|',
                ])
            sym_2p = [
                '{"type":"DOCHEAD","ticket":200}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":201,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":202,"id":"sp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":203,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":204,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":205,"id":"sp2"}||{"x":20,"y":0}|',
                '{"type":"ATTR","ticket":206,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":207,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
            ]
            pairs = [
                "CAM_HSYNC", "CAM_VSYNC",
                "CAM_MCLK", "CAM_PCLK",
                "ES_CCLK", "ES_MCLK", "ES_SCLK",
                "PMIC_PWROK", "PMIC_PWRON",
                "UART_TX", "URAT_TX",
            ]
            wires = []
            for idx, net_name in enumerate(pairs, start=1):
                y = idx * 20
                cx = 100
                wires.extend([
                    f'{{"type":"COMPONENT","ticket":{290 + idx * 5},"id":"cr{idx}"}}||{{"x":{cx},"y":{y}}}|',
                    f'{{"type":"ATTR","ticket":{291 + idx * 5},"id":"cra{idx}"}}||{{"parentId":"cr{idx}","key":"Designator","value":"R{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{292 + idx * 5},"id":"crb{idx}"}}||{{"parentId":"cr{idx}","key":"Symbol","value":"sym_2p"}}|',
                    f'{{"type":"WIRE","ticket":{300 + idx * 5},"id":"w{idx}"}}||{{"zIndex":1}}|',
                    f'{{"type":"LINE","ticket":{301 + idx * 5},"id":"l{idx}"}}||{{"startX":120,"startY":{y},"endX":160,"endY":{y},"lineGroup":"w{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{302 + idx * 5},"id":"wa{idx}"}}||{{"parentId":"w{idx}","key":"NET","value":"{net_name}"}}|',
                ])
            sch_lines = sym_drv + sym_2p + [
                '{"type":"DOCHEAD","ticket":250}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":251,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":252,"id":"c_u1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":253,"id":"cu1a"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":254,"id":"cu1b"}||{"parentId":"c_u1","key":"Manufacturer Part","value":"A3967SLBTR-T"}|',
                '{"type":"ATTR","ticket":255,"id":"cu1c"}||{"parentId":"c_u1","key":"Symbol","value":"sym_drv"}|',
            ] + wires
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=False)
            self.assertIsNone(res["mcu"])
            self.assertGreaterEqual(res["net_count"], len(pairs))
            typos = [i for i in res["diagnostics"]["issues"] if i["code"] == "NET_TYPO_SUSPECT"]
            self.assertEqual(len(typos), 1)
            self.assertEqual(set(typos[0]["targets"]), {"UART_TX", "URAT_TX"})

    def test_no_connect_markers_excluded_from_unconnected_while_preserving_mcu_pin_count(self) -> None:
        """验证 NO_CONNECT 叉号免于计入未连接/悬空告警，且完整保留主控物理总脚数。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "nc_demo"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "NcDemo.eprj3").write_text(json.dumps({"name": "NcDemo"}), encoding="utf-8")

            lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_mcu"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            for idx in range(1, 17):
                pname = f"PA{idx - 1}"
                lines.extend([
                    f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"e{idx}"}}||{{"x":-20,"y":{idx * 10}}}|',
                    f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"pa{idx}n"}}||{{"parentId":"e{idx}","key":"Pin Number","value":"{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"pa{idx}m"}}||{{"parentId":"e{idx}","key":"Pin Name","value":"{pname}"}}|',
                ])

            lines.extend([
                '{"type":"DOCHEAD","ticket":200}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":201,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":202,"id":"sp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":203,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":204,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":205,"id":"sp2"}||{"x":20,"y":0}|',
                '{"type":"ATTR","ticket":206,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":207,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":300}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":301,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":302,"id":"u1"}||{"x":100,"y":0}|',
                '{"type":"ATTR","ticket":303,"id":"ua1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":304,"id":"ua2"}||{"parentId":"u1","key":"Manufacturer Part","value":"STM32F103C8T6"}|',
                '{"type":"ATTR","ticket":305,"id":"ua3"}||{"parentId":"u1","key":"CPU Core","value":"ARM Cortex-M3"}|',
                '{"type":"ATTR","ticket":306,"id":"ua4"}||{"parentId":"u1","key":"Symbol","value":"sym_mcu"}|',
                # 二端器件 R1：1 脚接 SIG_1，2 脚不接导线，显式打 NO_CONNECT 叉号，不应误报 FLOATING_COMPONENT_TERMINAL
                '{"type":"COMPONENT","ticket":310,"id":"r1"}||{"x":20,"y":10}|',
                '{"type":"ATTR","ticket":311,"id":"ra1"}||{"parentId":"r1","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":312,"id":"ra2"}||{"parentId":"r1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"ATTR","ticket":313,"id":"ra_nc"}||{"parentId":"r1-sp1","key":"NO_CONNECT","value":"yes"}|',
            ])

            # 连接 U1 的 1..4 脚（y=10..40, x=80）
            for idx in range(1, 5):
                py = idx * 10
                lines.extend([
                    f'{{"type":"WIRE","ticket":{400 + idx * 3},"id":"w{idx}"}}||{{"zIndex":1}}|',
                    f'{{"type":"LINE","ticket":{401 + idx * 3},"id":"l{idx}"}}||{{"startX":40,"startY":{py},"endX":80,"endY":{py},"lineGroup":"w{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{402 + idx * 3},"id":"wa{idx}"}}||{{"parentId":"w{idx}","key":"NET","value":"SIG_{idx}"}}|',
                ])

            # 对 U1 的第 5、6、7 脚分别用三种写法标注 NO_CONNECT：eNNNN-eNN、eNNNN-ieNN、独立 NO_CONNECT 坐标记录
            lines.extend([
                '{"type":"ATTR","ticket":501,"id":"nc5"}||{"parentId":"u1-e5","key":"NO_CONNECT","value":"yes"}|',
                '{"type":"ATTR","ticket":502,"id":"nc6"}||{"parentId":"u1-ie6","key":"NO_CONNECT","value":"yes"}|',
                '{"type":"NO_CONNECT","ticket":503,"id":"nc7"}||{"x":80,"y":70}|',
            ])
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=False)
            self.assertEqual(res["mcu"]["total_pins"], 16)
            self.assertEqual(res["mcu"]["connected_pins"], 4)
            self.assertEqual(res["no_connect_pin_count"], 4)
            self.assertEqual(res["unconnected_pin_count"], 9)
            floating = [i for i in res["diagnostics"]["issues"] if i["code"] == "FLOATING_COMPONENT_TERMINAL"]
            self.assertEqual(floating, [])

    def test_annotation_diff_pair_and_zero_pin_mounting_hole_filtering(self) -> None:
        """验证 DIFF_PAIR 等纯标注图元不入器件清单，且 0 脚机械安装孔豁免缺封装/缺 C 码误报。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "filter_demo"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "FilterDemo.eprj3").write_text(json.dumps({"name": "FilterDemo"}), encoding="utf-8")

            lines = [
                # 差分对标注符号 (docType: 31)
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_dp"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"DIFF_PAIR","docType":31}|',
                # 0 引脚机械安装孔符号
                '{"type":"DOCHEAD","ticket":10}||{"docType":"SYMBOL","uuid":"sym_mh"}|',
                '{"type":"META","ticket":11,"id":"META"}||{"title":"MountingHole","docType":2}|',
                # 普通 2 引脚电阻符号
                '{"type":"DOCHEAD","ticket":20}||{"docType":"SYMBOL","uuid":"sym_res"}|',
                '{"type":"META","ticket":21,"id":"META"}||{"title":"RES","docType":2}|',
                '{"type":"PIN","ticket":22,"id":"rp1"}||{"x":-10,"y":0}|',
                '{"type":"ATTR","ticket":23,"id":"ra1"}||{"parentId":"rp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":24,"id":"ra2"}||{"parentId":"rp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":25,"id":"rp2"}||{"x":10,"y":0}|',
                '{"type":"ATTR","ticket":26,"id":"ra3"}||{"parentId":"rp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":27,"id":"ra4"}||{"parentId":"rp2","key":"Pin Name","value":"2"}|',
                # SCH_PAGE
                '{"type":"DOCHEAD","ticket":100}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":101,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":102,"id":"dp1"}||{"x":0,"y":0,"attrs":{"DeviceName":"{\\"name\\":\\"DIFF_PAIR\\"}"}}|',
                '{"type":"ATTR","ticket":103,"id":"dpa1"}||{"parentId":"dp1","key":"Symbol","value":"sym_dp"}|',
                '{"type":"COMPONENT","ticket":110,"id":"mh1"}||{"x":50,"y":0}|',
                '{"type":"ATTR","ticket":111,"id":"mha1"}||{"parentId":"mh1","key":"Designator","value":"MH1"}|',
                '{"type":"ATTR","ticket":112,"id":"mha2"}||{"parentId":"mh1","key":"Symbol","value":"sym_mh"}|',
                '{"type":"COMPONENT","ticket":120,"id":"h1"}||{"x":100,"y":0}|',
                '{"type":"ATTR","ticket":121,"id":"ha1"}||{"parentId":"h1","key":"Designator","value":"H1"}|',
                '{"type":"ATTR","ticket":122,"id":"ha2"}||{"parentId":"h1","key":"Name","value":"M3 安装孔"}|',
                '{"type":"ATTR","ticket":123,"id":"ha3"}||{"parentId":"h1","key":"Symbol","value":"sym_mh"}|',
                '{"type":"COMPONENT","ticket":130,"id":"r1"}||{"x":150,"y":0}|',
                '{"type":"ATTR","ticket":131,"id":"r1a1"}||{"parentId":"r1","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":132,"id":"r1a2"}||{"parentId":"r1","key":"Name","value":"10k"}|',
                '{"type":"ATTR","ticket":133,"id":"r1a3"}||{"parentId":"r1","key":"Symbol","value":"sym_res"}|',
            ]
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=True)
            des_list = [c["designator"] for c in res["components"]]
            self.assertEqual(res["component_count"], 3)
            self.assertEqual(sorted(des_list), ["H1", "MH1", "R1"])
            issues_by_code = {i["code"]: i for i in res["diagnostics"]["issues"]}
            self.assertEqual(issues_by_code["MISSING_FOOTPRINT"]["targets"], ["R1"])
            self.assertEqual(issues_by_code["MISSING_LCSC_ID"]["targets"], ["R1"])

    def test_bus_and_busentry_connectivity_without_shorting_multibit_nets(self) -> None:
        """验证 BUS + BUSENTRY 连通解析：多路总线按网络名隔离不短接，单信号总线可跨分支贯通。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "bus_demo"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "BusDemo.eprj3").write_text(json.dumps({"name": "BusDemo"}), encoding="utf-8")

            lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_3p"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":3,"id":"p1"}||{"x":0,"y":20}|',
                '{"type":"ATTR","ticket":4,"id":"a1"}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":5,"id":"a2"}||{"parentId":"p1","key":"Pin Name","value":"D0"}|',
                '{"type":"PIN","ticket":6,"id":"p2"}||{"x":0,"y":10}|',
                '{"type":"ATTR","ticket":7,"id":"a3"}||{"parentId":"p2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":8,"id":"a4"}||{"parentId":"p2","key":"Pin Name","value":"D1"}|',
                '{"type":"PIN","ticket":9,"id":"p3"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":10,"id":"a5"}||{"parentId":"p3","key":"Pin Number","value":"3"}|',
                '{"type":"ATTR","ticket":11,"id":"a6"}||{"parentId":"p3","key":"Pin Name","value":"CLK"}|',
                '{"type":"DOCHEAD","ticket":20}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":21,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":22,"id":"u1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":23,"id":"ua1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":24,"id":"ua2"}||{"parentId":"u1","key":"Symbol","value":"sym_3p"}|',
                '{"type":"COMPONENT","ticket":25,"id":"u2"}||{"x":200,"y":0}|',
                '{"type":"ATTR","ticket":26,"id":"ub1"}||{"parentId":"u2","key":"Designator","value":"U2"}|',
                '{"type":"ATTR","ticket":27,"id":"ub2"}||{"parentId":"u2","key":"Symbol","value":"sym_3p"}|',
                # 多路总线 DATA[0..1] 位于 x=50..150, y=20
                '{"type":"BUS","ticket":30,"id":"b_data"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":31,"id":"bl1"}||{"startX":50,"startY":20,"endX":150,"endY":20,"lineGroup":"b_data"}|',
                '{"type":"ATTR","ticket":32,"id":"ba1"}||{"parentId":"b_data","key":"NET","value":"DATA[0..1]"}|',
                # 左端接入 U1.1 (DATA0) 与 U1.2 (DATA1 贴在 BUSENTRY 上)
                '{"type":"WIRE","ticket":40,"id":"wd0l"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":41,"id":"lwd0l"}||{"startX":0,"startY":20,"endX":40,"endY":20,"lineGroup":"wd0l"}|',
                '{"type":"ATTR","ticket":42,"id":"awd0l"}||{"parentId":"wd0l","key":"NET","value":"DATA0"}|',
                '{"type":"BUSENTRY","ticket":43,"id":"be_d0l"}||{"startX":40,"startY":20,"endX":50,"endY":20}|',
                '{"type":"WIRE","ticket":44,"id":"wd1l"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":45,"id":"lwd1l"}||{"startX":0,"startY":10,"endX":40,"endY":10,"lineGroup":"wd1l"}|',
                '{"type":"BUSENTRY","ticket":46,"id":"be_d1l"}||{"startX":40,"startY":10,"endX":50,"endY":20}|',
                '{"type":"ATTR","ticket":47,"id":"lbl_d1l"}||{"key":"_NETLABEL_","value":"DATA1","x":45,"y":15}|',
                # 右端接入 U2.1 (DATA0) 与 U2.2 (DATA1)
                '{"type":"BUSENTRY","ticket":50,"id":"be_d0r"}||{"startX":150,"startY":20,"endX":160,"endY":20}|',
                '{"type":"WIRE","ticket":51,"id":"wd0r"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":52,"id":"lwd0r"}||{"startX":160,"startY":20,"endX":200,"endY":20,"lineGroup":"wd0r"}|',
                '{"type":"ATTR","ticket":53,"id":"awd0r"}||{"parentId":"wd0r","key":"NET","value":"DATA0"}|',
                '{"type":"BUSENTRY","ticket":54,"id":"be_d1r"}||{"startX":150,"startY":20,"endX":160,"endY":10}|',
                '{"type":"WIRE","ticket":55,"id":"wd1r"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":56,"id":"lwd1r"}||{"startX":160,"startY":10,"endX":200,"endY":10,"lineGroup":"wd1r"}|',
                '{"type":"ATTR","ticket":57,"id":"awd1r"}||{"parentId":"wd1r","key":"NET","value":"DATA1"}|',
                # 单信号总线 CLK_BUS 位于 x=50..150, y=0，两端以未命名 WIRE + BUSENTRY 连通 U1.3 与 U2.3
                '{"type":"BUS","ticket":60,"id":"b_clk"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":61,"id":"bl2"}||{"startX":50,"startY":0,"endX":150,"endY":0,"lineGroup":"b_clk"}|',
                '{"type":"ATTR","ticket":62,"id":"ba2"}||{"parentId":"b_clk","key":"NET","value":"CLK_BUS"}|',
                '{"type":"WIRE","ticket":63,"id":"wcl"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":64,"id":"lwcl"}||{"startX":0,"startY":0,"endX":40,"endY":0,"lineGroup":"wcl"}|',
                '{"type":"BUSENTRY","ticket":65,"id":"be_cl"}||{"startX":40,"startY":0,"endX":50,"endY":0}|',
                '{"type":"BUSENTRY","ticket":66,"id":"be_cr"}||{"startX":150,"startY":0,"endX":160,"endY":0}|',
                '{"type":"WIRE","ticket":67,"id":"wcr"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":68,"id":"lwcr"}||{"startX":160,"startY":0,"endX":200,"endY":0,"lineGroup":"wcr"}|',
            ]
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            parsed = parse_eprj3_project(root)
            topo = build_project_topology(parsed)
            nets = topo["nets"]
            self.assertIn("DATA0", nets)
            self.assertIn("DATA1", nets)
            self.assertIn("CLK_BUS", nets)

            def _pin_pairs(net_name: str) -> set[tuple[str, str]]:
                return {(p["designator"], p["pin_num"]) for p in nets[net_name]["pins"]}

            self.assertEqual(_pin_pairs("DATA0"), {("U1", "1"), ("U2", "1")})
            self.assertEqual(_pin_pairs("DATA1"), {("U1", "2"), ("U2", "2")})
            self.assertEqual(_pin_pairs("CLK_BUS"), {("U1", "3"), ("U2", "3")})

    def test_float_epsilon_snap_for_net_flag_wire_and_pin_without_shorting_adjacent_pins(self) -> None:
        """验证 0.05 mil 浮点微差可正确吸附 GND 符与导线/引脚，且 5 mil 间距相邻引脚不误短接。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "eps_snap_demo"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "pcb").mkdir(parents=True, exist_ok=True)
            (root / "EpsSnap.eprj3").write_text(json.dumps({"name": "EpsSnap"}), encoding="utf-8")

            sch_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_conn3"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":3,"id":"p1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":4,"id":"a1"}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":5,"id":"a2"}||{"parentId":"p1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":6,"id":"p2"}||{"x":0,"y":5}|',
                '{"type":"ATTR","ticket":7,"id":"a3"}||{"parentId":"p2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":8,"id":"a4"}||{"parentId":"p2","key":"Pin Name","value":"2"}|',
                '{"type":"PIN","ticket":9,"id":"p3"}||{"x":0,"y":10}|',
                '{"type":"ATTR","ticket":10,"id":"a5"}||{"parentId":"p3","key":"Pin Number","value":"3"}|',
                '{"type":"ATTR","ticket":11,"id":"a6"}||{"parentId":"p3","key":"Pin Name","value":"3"}|',
                '{"type":"DOCHEAD","ticket":20}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":21,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":22,"id":"cn1"}||{"x":100,"y":100}|',
                '{"type":"ATTR","ticket":23,"id":"ca1"}||{"parentId":"cn1","key":"Designator","value":"CN1"}|',
                '{"type":"ATTR","ticket":24,"id":"ca2"}||{"parentId":"cn1","key":"Symbol","value":"sym_conn3"}|',
                '{"type":"ATTR","ticket":25,"id":"ca3"}||{"parentId":"cn1","key":"Supplier Footprint","value":"HDR-3P"}|',
                # 1 脚 (100,100) 经两段带 0.05 mil 微差导线接到位于 (150, 100) 的 GND 电源符
                '{"type":"WIRE","ticket":30,"id":"wg1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":31,"id":"lg1"}||{"startX":100.0,"startY":100.0,"endX":125.0,"endY":100.04,"lineGroup":"wg1"}|',
                '{"type":"WIRE","ticket":32,"id":"wg2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":33,"id":"lg2"}||{"startX":125.0,"startY":100.0,"endX":149.95,"endY":100.0,"lineGroup":"wg2"}|',
                '{"type":"COMPONENT","ticket":34,"id":"flg_gnd"}||{"x":150.0,"y":100.0}|',
                '{"type":"ATTR","ticket":35,"id":"fga1"}||{"parentId":"flg_gnd","key":"Global Net Name","value":"GND"}|',
                # 2 脚 (100,105) 与 3 脚 (100,110) 仅距 5 mil，以 0.05 mil 微偏移各自连到 SIG_2 与 SIG_3，不得相互短接
                '{"type":"WIRE","ticket":40,"id":"ws2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":41,"id":"ls2"}||{"startX":100.05,"startY":105.0,"endX":140.0,"endY":105.0,"lineGroup":"ws2"}|',
                '{"type":"ATTR","ticket":42,"id":"was2"}||{"parentId":"ws2","key":"NET","value":"SIG_2"}|',
                '{"type":"WIRE","ticket":43,"id":"ws3"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":44,"id":"ls3"}||{"startX":100.0,"startY":110.0,"endX":140.0,"endY":110.0,"lineGroup":"ws3"}|',
                '{"type":"ATTR","ticket":45,"id":"was3"}||{"parentId":"ws3","key":"NET","value":"SIG_3"}|',
            ]
            pcb_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"PCB1"}|',
                '{"type":"COMPONENT","ticket":3,"id":"pc1"}||{"x":10,"y":10}|',
                '{"type":"ATTR","ticket":4,"id":"pa1"}||{"parentId":"pc1","key":"Designator","value":"CN1"}|',
                '{"type":"PAD_NET","ticket":5,"id":["PAD_NET","pc1","1","e1"]}||{"padNet":"GND"}|',
                '{"type":"PAD_NET","ticket":6,"id":["PAD_NET","pc1","2","e2"]}||{"padNet":"SIG_2"}|',
                '{"type":"PAD_NET","ticket":7,"id":["PAD_NET","pc1","3","e3"]}||{"padNet":"SIG_3"}|',
            ]
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")
            (root / "pcb" / "PCB1.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=False)
            self.assertEqual(res["unconnected_pin_count"], 0)
            self.assertTrue(res["pcb_consistency"]["ok"], res["pcb_consistency"])
            self.assertEqual(res["pcb_consistency"]["matched_pins"], 3)
            topo = build_project_topology(parse_eprj3_project(root))
            cn1_comp = next(c for c in topo["components"].values() if c["designator"] == "CN1")
            cn1_pins = {p["pin_num"]: p["net"] for p in cn1_comp["pins"]}
            self.assertEqual(cn1_pins, {"1": "GND", "2": "SIG_2", "3": "SIG_3"})

    def test_complementary_pwm_and_three_phase_suffix_typo_exemptions_preserve_real_typos(self) -> None:
        """验证 TIM1_CH1/CH1N 互补通道与 BEMF_A/B/C 三相后缀不误报，而 SD_CD/SD_CMD 与 UART_TX/URAT_TX 仍告警。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "pwm_three_phase_typo"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "PwmTypo.eprj3").write_text(json.dumps({"name": "PwmTypo"}), encoding="utf-8")

            sch_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":3,"id":"sp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":4,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":5,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":6,"id":"sp2"}||{"x":20,"y":0}|',
                '{"type":"ATTR","ticket":7,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":8,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":20}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":21,"id":"META"}||{"title":"P1"}|',
            ]
            nets_to_place = [
                "TIM1_CH1", "TIM1_CH1N",
                "TIM1_CH2", "TIM1_CH2N",
                "CH3", "CH3N",
                "BEMF_A", "BEMF_B", "BEMF_C",
                "SD_CD", "SD_CMD",
                "UART_TX", "URAT_TX",
            ]
            for idx, net_name in enumerate(nets_to_place, start=1):
                y = idx * 20
                sch_lines.extend([
                    f'{{"type":"COMPONENT","ticket":{100 + idx * 5},"id":"r{idx}"}}||{{"x":100,"y":{y}}}|',
                    f'{{"type":"ATTR","ticket":{101 + idx * 5},"id":"ra{idx}"}}||{{"parentId":"r{idx}","key":"Designator","value":"R{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{102 + idx * 5},"id":"rb{idx}"}}||{{"parentId":"r{idx}","key":"Symbol","value":"sym_2p"}}|',
                    f'{{"type":"ATTR","ticket":{103 + idx * 5},"id":"rc{idx}"}}||{{"parentId":"r{idx}","key":"Supplier Footprint","value":"0603"}}|',
                    f'{{"type":"WIRE","ticket":{200 + idx * 5},"id":"w{idx}"}}||{{"zIndex":1}}|',
                    f'{{"type":"LINE","ticket":{201 + idx * 5},"id":"l{idx}"}}||{{"startX":120,"startY":{y},"endX":160,"endY":{y},"lineGroup":"w{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{202 + idx * 5},"id":"wa{idx}"}}||{{"parentId":"w{idx}","key":"NET","value":"{net_name}"}}|',
                ])
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=False)
            typos = [frozenset(i["targets"]) for i in res["diagnostics"]["issues"] if i["code"] == "NET_TYPO_SUSPECT"]
            self.assertEqual(len(typos), 2, res["diagnostics"]["issues"])
            self.assertIn(frozenset({"SD_CD", "SD_CMD"}), typos)
            self.assertIn(frozenset({"UART_TX", "URAT_TX"}), typos)

    def test_short_symbol_bridging_merges_nets_and_pcb_aliases_without_bom_pollution(self) -> None:
        """验证 Short-Symbol 短接桥合并两侧网络与别名并剥离 BOM/PCB 误报，同时能检出 PCB 真未短接分裂。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "short_bridge_demo"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "pcb").mkdir(parents=True, exist_ok=True)
            (root / "ShortBridge.eprj3").write_text(json.dumps({"name": "ShortBridge"}), encoding="utf-8")

            sch_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_short"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"Short-Symbol","docType":22}|',
                '{"type":"PIN","ticket":3,"id":"sp1"}||{"x":-10,"y":0}|',
                '{"type":"ATTR","ticket":4,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":5,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":6,"id":"sp2"}||{"x":10,"y":0}|',
                '{"type":"ATTR","ticket":7,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":8,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":10}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":11,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":12,"id":"p1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":13,"id":"pa1"}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":14,"id":"pa2"}||{"parentId":"p1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":15,"id":"p2"}||{"x":0,"y":20}|',
                '{"type":"ATTR","ticket":16,"id":"pa3"}||{"parentId":"p2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":17,"id":"pa4"}||{"parentId":"p2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":30}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":31,"id":"META"}||{"title":"P1"}|',
                # U1 与 R1：1 脚通过短接桥连接 PA8 <-> SENSOR_SCL，2 脚通过短接桥连接 VCC50 <-> VCC_AUX
                '{"type":"COMPONENT","ticket":32,"id":"u1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":33,"id":"u1a"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":34,"id":"u1b"}||{"parentId":"u1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"ATTR","ticket":35,"id":"u1c"}||{"parentId":"u1","key":"Supplier Footprint","value":"SOP-2"}|',
                '{"type":"ATTR","ticket":36,"id":"u1d"}||{"parentId":"u1","key":"LCSC Part Name","value":"C1001"}|',
                '{"type":"ATTR","ticket":37,"id":"u1e"}||{"parentId":"u1","key":"Supplier Part","value":"C1001"}|',
                '{"type":"COMPONENT","ticket":40,"id":"r1"}||{"x":200,"y":0}|',
                '{"type":"ATTR","ticket":41,"id":"r1a"}||{"parentId":"r1","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":42,"id":"r1b"}||{"parentId":"r1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"ATTR","ticket":43,"id":"r1c"}||{"parentId":"r1","key":"Supplier Footprint","value":"0603"}|',
                '{"type":"ATTR","ticket":44,"id":"r1d"}||{"parentId":"r1","key":"Supplier Part","value":"C1002"}|',
                # 导线 PA8 (0,0)->(40,0) 与 SENSOR_SCL (60,0)->(200,0)，中间 (50,0) 放短接桥 b1
                '{"type":"WIRE","ticket":50,"id":"w1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":51,"id":"l1"}||{"startX":0,"startY":0,"endX":40,"endY":0,"lineGroup":"w1"}|',
                '{"type":"ATTR","ticket":52,"id":"wa1"}||{"parentId":"w1","key":"NET","value":"PA8"}|',
                '{"type":"WIRE","ticket":53,"id":"w2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":54,"id":"l2"}||{"startX":60,"startY":0,"endX":200,"endY":0,"lineGroup":"w2"}|',
                '{"type":"ATTR","ticket":55,"id":"wa2"}||{"parentId":"w2","key":"NET","value":"SENSOR_SCL"}|',
                '{"type":"COMPONENT","ticket":56,"id":"b1"}||{"x":50,"y":0}|',
                '{"type":"ATTR","ticket":57,"id":"ba1"}||{"parentId":"b1","key":"Name","value":"Short-Symbol"}|',
                '{"type":"ATTR","ticket":58,"id":"ba2"}||{"parentId":"b1","key":"Symbol","value":"sym_short"}|',
                # 导线 VCC50 (0,20)->(40,20) 与 VCC_AUX (60,20)->(200,20)，中间 (50,20) 放短接桥 b2
                '{"type":"WIRE","ticket":60,"id":"w3"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":61,"id":"l3"}||{"startX":0,"startY":20,"endX":40,"endY":20,"lineGroup":"w3"}|',
                '{"type":"ATTR","ticket":62,"id":"wa3"}||{"parentId":"w3","key":"NET","value":"VCC50"}|',
                '{"type":"WIRE","ticket":63,"id":"w4"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":64,"id":"l4"}||{"startX":60,"startY":20,"endX":200,"endY":20,"lineGroup":"w4"}|',
                '{"type":"ATTR","ticket":65,"id":"wa4"}||{"parentId":"w4","key":"NET","value":"VCC_AUX"}|',
                '{"type":"COMPONENT","ticket":66,"id":"b2"}||{"x":50,"y":20}|',
                '{"type":"ATTR","ticket":67,"id":"ba3"}||{"parentId":"b2","key":"Name","value":"Short-Symbol"}|',
                '{"type":"ATTR","ticket":68,"id":"ba4"}||{"parentId":"b2","key":"Symbol","value":"sym_short"}|',
            ]
            # PCB 两端均使用其中任一等价别名（SENSOR_SCL 与 VCC50），应判定一致
            pcb_ok_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"PCB1"}|',
                '{"type":"COMPONENT","ticket":3,"id":"pu1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":4,"id":"pa1"}||{"parentId":"pu1","key":"Designator","value":"U1"}|',
                '{"type":"COMPONENT","ticket":5,"id":"pr1"}||{"x":10,"y":0}|',
                '{"type":"ATTR","ticket":6,"id":"pa2"}||{"parentId":"pr1","key":"Designator","value":"R1"}|',
                '{"type":"PAD_NET","ticket":7,"id":["PAD_NET","pu1","1","e1"]}||{"padNet":"SENSOR_SCL"}|',
                '{"type":"PAD_NET","ticket":8,"id":["PAD_NET","pr1","1","e2"]}||{"padNet":"SENSOR_SCL"}|',
                '{"type":"PAD_NET","ticket":9,"id":["PAD_NET","pu1","2","e3"]}||{"padNet":"VCC50"}|',
                '{"type":"PAD_NET","ticket":10,"id":["PAD_NET","pr1","2","e4"]}||{"padNet":"VCC50"}|',
            ]
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")
            (root / "pcb" / "PCB1.epcb2").write_text("\n".join(pcb_ok_lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=True)
            self.assertEqual(res["component_count"], 2)
            self.assertEqual(res["net_count"], 2)
            self.assertEqual(res["unconnected_pin_count"], 0)
            self.assertTrue(res["pcb_consistency"]["ok"], res["pcb_consistency"])
            self.assertEqual(res["pcb_consistency"]["matched_pins"], 4)
            codes = {i["code"] for i in res["diagnostics"]["issues"]}
            self.assertNotIn("MISSING_FOOTPRINT", codes)
            self.assertNotIn("MISSING_LCSC_ID", codes)
            self.assertNotIn("SINGLE_PIN_NET", codes)

            # 负例：PCB 上将本应短接合并的两端分配为两个不同网络，仍须检出 PCB 不一致
            pcb_split_lines = list(pcb_ok_lines)
            pcb_split_lines[7] = '{"type":"PAD_NET","ticket":8,"id":["PAD_NET","pr1","1","e2"]}||{"padNet":"PA8"}|'
            (root / "pcb" / "PCB1.epcb2").write_text("\n".join(pcb_split_lines) + "\n", encoding="utf-8")
            res_split = analyze_project(root, include_layout_preview=False)
            self.assertFalse(res_split["pcb_consistency"]["ok"])
            self.assertGreaterEqual(res_split["pcb_consistency"]["mismatch_count"], 1)

    def test_mcu_detection_description_not_short_circuited_with_mspm0_and_nordic_ports(self) -> None:
        """验证 MSPM0、Description 内写 nRF52840 与 P0.xx/Axx 端口识别，且外设描述不误判无 MCU 板。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # Case A: MSPM0 主控含 A02/A25/B10/B20 脚
            p_mspm0 = base / "mspm0_proj"
            (p_mspm0 / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (p_mspm0 / "Mspm0.eprj3").write_text(json.dumps({"name": "Mspm0"}), encoding="utf-8")
            mspm0_pins = ["A02", "A25", "B10", "B20", "PA14", "PB05", "GND", "VCC"]
            lines_a = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_m0"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            for idx, pname in enumerate(mspm0_pins, start=1):
                lines_a.extend([
                    f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"mp{idx}"}}||{{"x":0,"y":{idx * 10}}}|',
                    f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"ma{idx}n"}}||{{"parentId":"mp{idx}","key":"Pin Number","value":"{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"ma{idx}m"}}||{{"parentId":"mp{idx}","key":"Pin Name","value":"{pname}"}}|',
                ])
            lines_a.extend([
                '{"type":"DOCHEAD","ticket":100}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":101,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":102,"id":"u1"}||{"x":100,"y":0}|',
                '{"type":"ATTR","ticket":103,"id":"ua1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":104,"id":"ua2"}||{"parentId":"u1","key":"Name","value":"DEVKIT-MSPM0G3507"}|',
                '{"type":"ATTR","ticket":105,"id":"ua3"}||{"parentId":"u1","key":"Symbol","value":"sym_m0"}|',
            ])
            (p_mspm0 / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines_a) + "\n", encoding="utf-8")
            res_a = analyze_project(p_mspm0, include_layout_preview=False)
            self.assertIsNotNone(res_a["mcu"])
            self.assertEqual(res_a["mcu"]["designator"], "U1")

            # Case B: LCSC Part Name 非空但仅 Description 含 nRF52840，且含 P0.26/P1.11 双位端口
            p_nrf = base / "nrf_desc_proj"
            (p_nrf / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (p_nrf / "NrfDesc.eprj3").write_text(json.dumps({"name": "NrfDesc"}), encoding="utf-8")
            nrf_pins = ["P0.26", "P1.11", "P0.03", "P1.06", "AI0", "XL1", "GND", "VCC"]
            lines_b = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_nrf"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            for idx, pname in enumerate(nrf_pins, start=1):
                lines_b.extend([
                    f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"np{idx}"}}||{{"x":0,"y":{idx * 10}}}|',
                    f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"na{idx}n"}}||{{"parentId":"np{idx}","key":"Pin Number","value":"{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"na{idx}m"}}||{{"parentId":"np{idx}","key":"Pin Name","value":"{pname}"}}|',
                ])
            lines_b.extend([
                '{"type":"DOCHEAD","ticket":100}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":101,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":102,"id":"u1"}||{"x":100,"y":0}|',
                '{"type":"ATTR","ticket":103,"id":"ua1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":104,"id":"ua2"}||{"parentId":"u1","key":"Name","value":"RF-MOD-840"}|',
                '{"type":"ATTR","ticket":105,"id":"ua3"}||{"parentId":"u1","key":"LCSC Part Name","value":"RF-MOD-840"}|',
                '{"type":"ATTR","ticket":106,"id":"ua4"}||{"parentId":"u1","key":"Description","value":"BLE module based on nRF52840 SoC"}|',
                '{"type":"ATTR","ticket":107,"id":"ua5"}||{"parentId":"u1","key":"Symbol","value":"sym_nrf"}|',
            ])
            (p_nrf / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines_b) + "\n", encoding="utf-8")
            res_b = analyze_project(p_nrf, include_layout_preview=False)
            self.assertIsNotNone(res_b["mcu"])
            self.assertEqual(res_b["mcu"]["designator"], "U1")

            # Case C: 无 MCU 外设板（含 Description 提到 STM32 的 CH340 桥接芯片）不得误判为主控
            p_nomcu = base / "nomcu_desc_proj"
            (p_nomcu / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (p_nomcu / "NoMcu.eprj3").write_text(json.dumps({"name": "NoMcu"}), encoding="utf-8")
            ch_pins = ["UD+", "UD-", "TXD", "RXD", "VCC", "GND", "V3", "XI"]
            lines_c = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_ch"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            for idx, pname in enumerate(ch_pins, start=1):
                lines_c.extend([
                    f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"cp{idx}"}}||{{"x":0,"y":{idx * 10}}}|',
                    f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"ca{idx}n"}}||{{"parentId":"cp{idx}","key":"Pin Number","value":"{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"ca{idx}m"}}||{{"parentId":"cp{idx}","key":"Pin Name","value":"{pname}"}}|',
                ])
            lines_c.extend([
                '{"type":"DOCHEAD","ticket":100}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":101,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":102,"id":"u1"}||{"x":100,"y":0}|',
                '{"type":"ATTR","ticket":103,"id":"ua1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":104,"id":"ua2"}||{"parentId":"u1","key":"Name","value":"CH340N"}|',
                '{"type":"ATTR","ticket":105,"id":"ua3"}||{"parentId":"u1","key":"Description","value":"USB-UART bridge for STM32 / ESP32 download"}|',
                '{"type":"ATTR","ticket":106,"id":"ua4"}||{"parentId":"u1","key":"Symbol","value":"sym_ch"}|',
            ])
            (p_nomcu / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines_c) + "\n", encoding="utf-8")
            res_c = analyze_project(p_nomcu, include_layout_preview=False)
            self.assertIsNone(res_c["mcu"])

    def test_one_pin_screw_mounting_hole_filtering_without_masking_grounded_shield(self) -> None:
        """验证 1 脚未连电螺丝孔豁免缺封装/缺 C 码/PCB 假差异，同时不放过真实接地单脚屏蔽罩。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "screw_hole_demo"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "pcb").mkdir(parents=True, exist_ok=True)
            (root / "ScrewDemo.eprj3").write_text(json.dumps({"name": "ScrewDemo"}), encoding="utf-8")

            sch_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_1p"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":3,"id":"p1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":4,"id":"a1"}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":5,"id":"a2"}||{"parentId":"p1","key":"Pin Name","value":"1"}|',
                '{"type":"DOCHEAD","ticket":20}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":21,"id":"META"}||{"title":"P1"}|',
                # SCREW1: 1 脚螺丝孔（无封装/无 C 码、未连电、PCB 无焊盘）
                '{"type":"COMPONENT","ticket":30,"id":"sc1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":31,"id":"sa1"}||{"parentId":"sc1","key":"Designator","value":"SCREW1"}|',
                '{"type":"ATTR","ticket":32,"id":"sa2"}||{"parentId":"sc1","key":"Symbol","value":"sym_1p"}|',
                # H1: 1 脚 M2螺丝（无 C 码、未连电、PCB 无焊盘）
                '{"type":"COMPONENT","ticket":40,"id":"h1"}||{"x":100,"y":0}|',
                '{"type":"ATTR","ticket":41,"id":"ha1"}||{"parentId":"h1","key":"Designator","value":"H1"}|',
                '{"type":"ATTR","ticket":42,"id":"ha2"}||{"parentId":"h1","key":"Name","value":"M2螺丝"}|',
                '{"type":"ATTR","ticket":43,"id":"ha3"}||{"parentId":"h1","key":"Symbol","value":"sym_1p"}|',
                # SH1: 真实 1 脚接地屏蔽罩（连 GND、缺封装、缺 PCB 焊盘），必须仍报告
                '{"type":"COMPONENT","ticket":50,"id":"sh1"}||{"x":200,"y":0}|',
                '{"type":"ATTR","ticket":51,"id":"sha1"}||{"parentId":"sh1","key":"Designator","value":"SH1"}|',
                '{"type":"ATTR","ticket":52,"id":"sha2"}||{"parentId":"sh1","key":"Name","value":"RF_SHIELD"}|',
                '{"type":"ATTR","ticket":53,"id":"sha3"}||{"parentId":"sh1","key":"Symbol","value":"sym_1p"}|',
                '{"type":"WIRE","ticket":60,"id":"wg"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":61,"id":"lg"}||{"startX":200,"startY":0,"endX":240,"endY":0,"lineGroup":"wg"}|',
                '{"type":"ATTR","ticket":62,"id":"wga"}||{"parentId":"wg","key":"NET","value":"GND"}|',
                # R1: 正常 1 脚占位器件已在 PCB 对齐（避免 PCB_PAD_NET 为空跳过比对）
                '{"type":"COMPONENT","ticket":70,"id":"r1"}||{"x":300,"y":0}|',
                '{"type":"ATTR","ticket":71,"id":"ra1"}||{"parentId":"r1","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":72,"id":"ra2"}||{"parentId":"r1","key":"Supplier Footprint","value":"0603"}|',
                '{"type":"ATTR","ticket":73,"id":"ra3"}||{"parentId":"r1","key":"Supplier Part","value":"C1234"}|',
                '{"type":"ATTR","ticket":74,"id":"ra4"}||{"parentId":"r1","key":"Symbol","value":"sym_1p"}|',
                '{"type":"WIRE","ticket":75,"id":"wr"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":76,"id":"lr"}||{"startX":300,"startY":0,"endX":340,"endY":0,"lineGroup":"wr"}|',
                '{"type":"ATTR","ticket":77,"id":"wra"}||{"parentId":"wr","key":"NET","value":"GND"}|',
            ]
            pcb_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"PCB1"}|',
                '{"type":"COMPONENT","ticket":3,"id":"pr1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":4,"id":"pa1"}||{"parentId":"pr1","key":"Designator","value":"R1"}|',
                '{"type":"PAD_NET","ticket":5,"id":["PAD_NET","pr1","1","e1"]}||{"padNet":"GND"}|',
            ]
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")
            (root / "pcb" / "PCB1.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=False)
            issues_by_code = {i["code"]: i for i in res["diagnostics"]["issues"]}
            self.assertEqual(issues_by_code["MISSING_FOOTPRINT"]["targets"], ["SH1"])
            self.assertEqual(issues_by_code["MISSING_LCSC_ID"]["targets"], ["SH1"])
            self.assertEqual(res["pcb_consistency"]["only_in_schematic"], ["SH1"])

    def test_clock_frequency_digits_and_cross_port_typo_exemptions_preserve_real_typos(self) -> None:
        """验证频率单位、十个位时钟后缀与跨端口同脚号命名降噪，同时保留真实拼写错误告警。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "clock_cross_port_typo"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "ClockTypo.eprj3").write_text(json.dumps({"name": "ClockTypo"}), encoding="utf-8")

            sch_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":3,"id":"sp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":4,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":5,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":6,"id":"sp2"}||{"x":20,"y":0}|',
                '{"type":"ATTR","ticket":7,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":8,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":20}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":21,"id":"META"}||{"title":"P1"}|',
            ]
            nets_to_place = [
                "1HZ_OUT", "10HZ_OUT", "1KHZ_OUT",
                "HT_SET", "HU_SET", "H_SET",
                "MT_SET", "MU_SET", "M_SET",
                "PA15", "PC15", "PB13", "PC13",
                "UART_TX", "URAT_TX",
                "SD_CD", "SD_CMD",
                "OSC_IN", "OSD_IN",
            ]
            for idx, net_name in enumerate(nets_to_place, start=1):
                y = idx * 20
                sch_lines.extend([
                    f'{{"type":"COMPONENT","ticket":{100 + idx * 5},"id":"r{idx}"}}||{{"x":100,"y":{y}}}|',
                    f'{{"type":"ATTR","ticket":{101 + idx * 5},"id":"ra{idx}"}}||{{"parentId":"r{idx}","key":"Designator","value":"R{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{102 + idx * 5},"id":"rb{idx}"}}||{{"parentId":"r{idx}","key":"Symbol","value":"sym_2p"}}|',
                    f'{{"type":"ATTR","ticket":{103 + idx * 5},"id":"rc{idx}"}}||{{"parentId":"r{idx}","key":"Supplier Footprint","value":"0603"}}|',
                    f'{{"type":"WIRE","ticket":{200 + idx * 5},"id":"w{idx}"}}||{{"zIndex":1}}|',
                    f'{{"type":"LINE","ticket":{201 + idx * 5},"id":"l{idx}"}}||{{"startX":120,"startY":{y},"endX":160,"endY":{y},"lineGroup":"w{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{202 + idx * 5},"id":"wa{idx}"}}||{{"parentId":"w{idx}","key":"NET","value":"{net_name}"}}|',
                ])
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=False)
            typos = [frozenset(i["targets"]) for i in res["diagnostics"]["issues"] if i["code"] == "NET_TYPO_SUSPECT"]
            self.assertEqual(len(typos), 3, res["diagnostics"]["issues"])
            self.assertIn(frozenset({"UART_TX", "URAT_TX"}), typos)
            self.assertIn(frozenset({"SD_CD", "SD_CMD"}), typos)
            self.assertIn(frozenset({"OSC_IN", "OSD_IN"}), typos)

    def test_typec_cc_missing_pulldown_detects_floating_and_allows_resistor_or_pd_ic(self) -> None:
        """验证 Type-C 缺少 CC1/CC2 下拉电阻或 PD 芯片时告警，有电阻/PD 芯片及非连接器 IC 零误报。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "typec_cc_demo"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "TypecDemo.eprj3").write_text(json.dumps({"name": "TypecDemo"}), encoding="utf-8")

            lines = [
                # 4 脚 Type-C 简版符号（VBUS/CC1/CC2/GND）
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_typec"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            for idx, (pname, y) in enumerate((("VBUS", 0), ("CC1", 10), ("CC2", 20), ("GND", 30)), start=1):
                lines.extend([
                    f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"tp{idx}"}}||{{"x":0,"y":{y}}}|',
                    f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"ta{idx}n"}}||{{"parentId":"tp{idx}","key":"Pin Number","value":"{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"ta{idx}m"}}||{{"parentId":"tp{idx}","key":"Pin Name","value":"{pname}"}}|',
                ])
            # 2 脚电阻符号
            lines.extend([
                '{"type":"DOCHEAD","ticket":30}||{"docType":"SYMBOL","uuid":"sym_res"}|',
                '{"type":"META","ticket":31,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":32,"id":"rp1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":33,"id":"ra1"}||{"parentId":"rp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":34,"id":"ra2"}||{"parentId":"rp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":35,"id":"rp2"}||{"x":0,"y":10}|',
                '{"type":"ATTR","ticket":36,"id":"ra3"}||{"parentId":"rp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":37,"id":"ra4"}||{"parentId":"rp2","key":"Pin Name","value":"2"}|',
                # 8 脚正常供电的 MCU + PD/管理 IC 复用符号（含 CC1/CC2 脚）
                '{"type":"DOCHEAD","ticket":40}||{"docType":"SYMBOL","uuid":"sym_ic8"}|',
                '{"type":"META","ticket":41,"id":"META"}||{"docType":2}|',
            ])
            ic_pins = ["PA0", "PA1", "PA2", "PA3", "CC1", "CC2", "VDD", "GND"]
            for idx, pname in enumerate(ic_pins, start=1):
                lines.extend([
                    f'{{"type":"PIN","ticket":{50 + idx * 3},"id":"ip{idx}"}}||{{"x":0,"y":{idx * 10}}}|',
                    f'{{"type":"ATTR","ticket":{51 + idx * 3},"id":"ia{idx}n"}}||{{"parentId":"ip{idx}","key":"Pin Number","value":"{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{52 + idx * 3},"id":"ia{idx}m"}}||{{"parentId":"ip{idx}","key":"Pin Name","value":"{pname}"}}|',
                ])

            lines.extend([
                '{"type":"DOCHEAD","ticket":100}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":101,"id":"META"}||{"title":"P1"}|',
                # 健康 MCU U1（x=0, y=0）供电接地与 PA0 接好
                '{"type":"COMPONENT","ticket":102,"id":"u1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":103,"id":"u1a"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":104,"id":"u1b"}||{"parentId":"u1","key":"Name","value":"STM32F103C8T6"}|',
                '{"type":"ATTR","ticket":105,"id":"u1c"}||{"parentId":"u1","key":"Symbol","value":"sym_ic8"}|',
                '{"type":"WIRE","ticket":106,"id":"wu1a"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":107,"id":"lu1a"}||{"startX":0,"startY":10,"endX":20,"endY":10,"lineGroup":"wu1a"}|',
                '{"type":"ATTR","ticket":108,"id":"wua1"}||{"parentId":"wu1a","key":"NET","value":"LED_OUT"}|',
                '{"type":"WIRE","ticket":109,"id":"wu1v"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":110,"id":"lu1v"}||{"startX":0,"startY":70,"endX":20,"endY":70,"lineGroup":"wu1v"}|',
                '{"type":"ATTR","ticket":111,"id":"wuv1"}||{"parentId":"wu1v","key":"NET","value":"VCC_5V"}|',
                '{"type":"WIRE","ticket":112,"id":"wu1g"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":113,"id":"lu1g"}||{"startX":0,"startY":80,"endX":20,"endY":80,"lineGroup":"wu1g"}|',
                '{"type":"ATTR","ticket":114,"id":"wug1"}||{"parentId":"wu1g","key":"NET","value":"GND"}|',
                # USB1（正例）：Type-C 的 CC1 悬空、CC2 打 NC
                '{"type":"COMPONENT","ticket":120,"id":"usb1"}||{"x":100,"y":0}|',
                '{"type":"ATTR","ticket":121,"id":"ub1a"}||{"parentId":"usb1","key":"Designator","value":"USB1"}|',
                '{"type":"ATTR","ticket":122,"id":"ub1b"}||{"parentId":"usb1","key":"Name","value":"TYPE-C 16PIN"}|',
                '{"type":"ATTR","ticket":123,"id":"ub1c"}||{"parentId":"usb1","key":"Symbol","value":"sym_typec"}|',
                '{"type":"ATTR","ticket":124,"id":"ub1nc"}||{"parentId":"usb1-tp3","key":"NO_CONNECT","value":"yes"}|',
                # USB2（反例 1）：Type-C 的 CC1/CC2 分别接 R1/R2 下拉至 GND
                '{"type":"COMPONENT","ticket":130,"id":"usb2"}||{"x":200,"y":0}|',
                '{"type":"ATTR","ticket":131,"id":"ub2a"}||{"parentId":"usb2","key":"Designator","value":"USB2"}|',
                '{"type":"ATTR","ticket":132,"id":"ub2b"}||{"parentId":"usb2","key":"Name","value":"TYPE-C 16PIN"}|',
                '{"type":"ATTR","ticket":133,"id":"ub2c"}||{"parentId":"usb2","key":"Symbol","value":"sym_typec"}|',
                '{"type":"COMPONENT","ticket":134,"id":"r1"}||{"x":180,"y":10}|',
                '{"type":"ATTR","ticket":135,"id":"r1a"}||{"parentId":"r1","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":136,"id":"r1b"}||{"parentId":"r1","key":"Value","value":"5.1k"}|',
                '{"type":"ATTR","ticket":137,"id":"r1c"}||{"parentId":"r1","key":"Symbol","value":"sym_res"}|',
                '{"type":"COMPONENT","ticket":138,"id":"r2"}||{"x":260,"y":20}|',
                '{"type":"ATTR","ticket":139,"id":"r2a"}||{"parentId":"r2","key":"Designator","value":"R2"}|',
                '{"type":"ATTR","ticket":140,"id":"r2b"}||{"parentId":"r2","key":"Value","value":"5.1k"}|',
                '{"type":"ATTR","ticket":141,"id":"r2c"}||{"parentId":"r2","key":"Symbol","value":"sym_res"}|',
                '{"type":"WIRE","ticket":142,"id":"wcc1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":143,"id":"lcc1"}||{"startX":200,"startY":10,"endX":180,"endY":10,"lineGroup":"wcc1"}|',
                '{"type":"WIRE","ticket":144,"id":"wcc2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":145,"id":"lcc2"}||{"startX":200,"startY":20,"endX":260,"endY":20,"lineGroup":"wcc2"}|',
                '{"type":"WIRE","ticket":146,"id":"wgnd"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":147,"id":"lg1"}||{"startX":180,"startY":20,"endX":180,"endY":30,"lineGroup":"wgnd"}|',
                '{"type":"LINE","ticket":148,"id":"lg2"}||{"startX":180,"startY":30,"endX":260,"endY":30,"lineGroup":"wgnd"}|',
                '{"type":"ATTR","ticket":149,"id":"agnd"}||{"parentId":"wgnd","key":"NET","value":"GND"}|',
                # USB3（反例 2）：Type-C 的 CC1/CC2 连至 PD 控制器 U2
                '{"type":"COMPONENT","ticket":150,"id":"usb3"}||{"x":300,"y":0}|',
                '{"type":"ATTR","ticket":151,"id":"ub3a"}||{"parentId":"usb3","key":"Designator","value":"USB3"}|',
                '{"type":"ATTR","ticket":152,"id":"ub3b"}||{"parentId":"usb3","key":"Name","value":"USB_C_RECEPTACLE"}|',
                '{"type":"ATTR","ticket":153,"id":"ub3c"}||{"parentId":"usb3","key":"Symbol","value":"sym_typec"}|',
                '{"type":"COMPONENT","ticket":154,"id":"u2"}||{"x":350,"y":0}|',
                '{"type":"ATTR","ticket":155,"id":"u2a"}||{"parentId":"u2","key":"Designator","value":"U2"}|',
                '{"type":"ATTR","ticket":156,"id":"u2b"}||{"parentId":"u2","key":"Name","value":"PD_CTRL"}|',
                '{"type":"ATTR","ticket":157,"id":"u2c"}||{"parentId":"u2","key":"Symbol","value":"sym_ic8"}|',
                '{"type":"WIRE","ticket":158,"id":"wpd1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":159,"id":"lpd1"}||{"startX":300,"startY":10,"endX":350,"endY":50,"lineGroup":"wpd1"}|',
                '{"type":"ATTR","ticket":160,"id":"wpda1"}||{"parentId":"wpd1","key":"NET","value":"PD_CC1"}|',
                '{"type":"WIRE","ticket":161,"id":"wpd2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":162,"id":"lpd2"}||{"startX":300,"startY":20,"endX":350,"endY":60,"lineGroup":"wpd2"}|',
                '{"type":"ATTR","ticket":163,"id":"wpda2"}||{"parentId":"wpd2","key":"NET","value":"PD_CC2"}|',
                # U3（反例 3）：非连接器 IC（带 CC1/CC2 悬空脚）不得误触发 Type-C 检测
                '{"type":"COMPONENT","ticket":170,"id":"u3"}||{"x":450,"y":0}|',
                '{"type":"ATTR","ticket":171,"id":"u3a"}||{"parentId":"u3","key":"Designator","value":"U3"}|',
                '{"type":"ATTR","ticket":172,"id":"u3b"}||{"parentId":"u3","key":"Name","value":"CHARGER_IC_TYPEC"}|',
                '{"type":"ATTR","ticket":173,"id":"u3c"}||{"parentId":"u3","key":"Symbol","value":"sym_ic8"}|',
            ])
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=False)
            cc_issues = [i for i in res["diagnostics"]["issues"] if i["code"] == "TYPEC_CC_MISSING_PULLDOWN"]
            self.assertEqual(len(cc_issues), 1, cc_issues)
            self.assertEqual(cc_issues[0]["severity"], "warning")
            self.assertIn("USB1", cc_issues[0]["targets"])

            sheet = parse_eprj3_project(root)["schematics"][0]
            for titles in (("P1", "P1"), ("", ""), ("Core User", "Other")):
                sheets = [dict(sheet, title=title) for title in titles]
                topology = build_project_topology({"schematics": sheets})
                for idx, title in enumerate(titles):
                    prefix = f"s{idx}:" + (title + ":" if title else "")
                    net = topology["nets"][prefix + "N$1"]
                    self.assertTrue(net["auto"])
                    self.assertEqual({p["comp_id"].split(":")[0] for p in net["pins"]}, {f"s{idx}"})

            gen = generate_firmware_bundle(root, Path(tmp) / "out_typec")
            self.assertTrue(gen["ok"], gen)
            self.assertFalse(gen["blocked"])
            report_md = Path(gen["files"]["report"]).read_text(encoding="utf-8")
            self.assertIn("TYPEC_CC_MISSING_PULLDOWN", report_md)
            self.assertIn("5.1kΩ", report_md)

            page = root / "sch" / "Main" / "P1.esch2"
            for idx, nc in ((1, False), (2, False), (2, True)):
                if nc:
                    changed = lines + [
                        '{"type":"NO_CONNECT","ticket":190,"id":"nc"}||{"x":200,"y":20}|'
                    ]
                else:
                    changed = [line for line in lines if f'"id":"lcc{idx}"' not in line]
                page.write_text("\n".join(changed), encoding="utf-8")
                issues = analyze_project(root, include_layout_preview=False)["diagnostics"]["issues"]
                issue, = [i for i in issues if i["code"] == "TYPEC_CC_MISSING_PULLDOWN" and "USB2" in i["targets"]]
                self.assertEqual(issue["targets"], ["USB2"])
                self.assertIn(f"CC{idx}", issue["message"])
                self.assertNotIn(f"CC{3-idx}", issue["message"])

    def test_ic_power_pin_unconnected_blocks_mcu_warns_peripheral_and_detects_board_hollow(self) -> None:
        """验证主控核心供电悬空阻断生成、外设模块电源悬空报 warning、高悬空板触发风险、接好电源或排针零误报。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            def _build_proj(name: str, extra_lines: list[str]) -> Path:
                proj = base / name
                (proj / "sch" / "Main").mkdir(parents=True, exist_ok=True)
                (proj / f"{name}.eprj3").write_text(json.dumps({"name": name}), encoding="utf-8")
                sym_lines = [
                    '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_ic8"}|',
                    '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
                ]
                for idx, pname in enumerate(("PA0", "PA1", "PA2", "PA3", "PA4", "PA5", "VDD", "GND"), start=1):
                    sym_lines.extend([
                        f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"p{idx}"}}||{{"x":0,"y":{idx * 10}}}|',
                        f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"a{idx}n"}}||{{"parentId":"p{idx}","key":"Pin Number","value":"{idx}"}}|',
                        f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"a{idx}m"}}||{{"parentId":"p{idx}","key":"Pin Name","value":"{pname}"}}|',
                    ])
                sym_lines.extend([
                    '{"type":"DOCHEAD","ticket":100}||{"docType":"SCH_PAGE"}|',
                    '{"type":"META","ticket":101,"id":"META"}||{"title":"P1"}|',
                ])
                (proj / "sch" / "Main" / "P1.esch2").write_text(
                    "\n".join(sym_lines + extra_lines) + "\n", encoding="utf-8"
                )
                return proj

            # 场景 A：主控 U1 仅接 PA0/PA1 与 GND，核心供电 VDD 未接且未标 NC -> error 并阻断
            proj_mcu_bad = _build_proj(
                "mcu_pwr_bad",
                [
                    '{"type":"COMPONENT","ticket":110,"id":"u1"}||{"x":0,"y":0}|',
                    '{"type":"ATTR","ticket":111,"id":"u1a"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                    '{"type":"ATTR","ticket":112,"id":"u1b"}||{"parentId":"u1","key":"Name","value":"STM32F103C8T6"}|',
                    '{"type":"ATTR","ticket":113,"id":"u1c"}||{"parentId":"u1","key":"Symbol","value":"sym_ic8"}|',
                    '{"type":"WIRE","ticket":120,"id":"w1"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":121,"id":"l1"}||{"startX":0,"startY":10,"endX":30,"endY":10,"lineGroup":"w1"}|',
                    '{"type":"ATTR","ticket":122,"id":"wa1"}||{"parentId":"w1","key":"NET","value":"SIG_0"}|',
                    '{"type":"WIRE","ticket":123,"id":"w2"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":124,"id":"l2"}||{"startX":0,"startY":20,"endX":30,"endY":20,"lineGroup":"w2"}|',
                    '{"type":"ATTR","ticket":125,"id":"wa2"}||{"parentId":"w2","key":"NET","value":"SIG_1"}|',
                    '{"type":"WIRE","ticket":126,"id":"w3"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":127,"id":"l3"}||{"startX":0,"startY":80,"endX":30,"endY":80,"lineGroup":"w3"}|',
                    '{"type":"ATTR","ticket":128,"id":"wa3"}||{"parentId":"w3","key":"NET","value":"GND"}|',
                    # 板上另有完整 VCC_3V3 电源网络（确保具备完整电源上下文），而主控 U1 自身 VDD 脚仍漏连
                    '{"type":"COMPONENT","ticket":129,"id":"pwr_flag"}||{"x":200,"y":0}|',
                    '{"type":"ATTR","ticket":1291,"id":"pf1"}||{"parentId":"pwr_flag","key":"Global Net Name","value":"VCC_3V3"}|',
                    '{"type":"WIRE","ticket":1292,"id":"w_pwr"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":1293,"id":"l_pwr"}||{"startX":200,"startY":0,"endX":230,"endY":0,"lineGroup":"w_pwr"}|',
                    '{"type":"ATTR","ticket":1294,"id":"wa_pwr"}||{"parentId":"w_pwr","key":"NET","value":"VCC_3V3"}|',
                    '{"type":"COMPONENT","ticket":1295,"id":"u_aux"}||{"x":230,"y":-10}|',
                    '{"type":"ATTR","ticket":1296,"id":"ua_aux"}||{"parentId":"u_aux","key":"Designator","value":"U2"}|',
                    '{"type":"ATTR","ticket":1297,"id":"ub_aux"}||{"parentId":"u_aux","key":"Name","value":"LDO_3V3"}|',
                    '{"type":"ATTR","ticket":1298,"id":"uc_aux"}||{"parentId":"u_aux","key":"Symbol","value":"sym_ic8"}|',
                    '{"type":"WIRE","ticket":1299,"id":"w_aux_v"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":1300,"id":"l_aux_v"}||{"startX":230,"startY":60,"endX":250,"endY":60,"lineGroup":"w_aux_v"}|',
                    '{"type":"ATTR","ticket":1301,"id":"wa_aux_v"}||{"parentId":"w_aux_v","key":"NET","value":"VCC_3V3"}|',
                    '{"type":"WIRE","ticket":1302,"id":"w_aux_g"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":1303,"id":"l_aux_g"}||{"startX":230,"startY":70,"endX":250,"endY":70,"lineGroup":"w_aux_g"}|',
                    '{"type":"ATTR","ticket":1304,"id":"wa_aux_g"}||{"parentId":"w_aux_g","key":"NET","value":"GND"}|',
                ],
            )
            res_bad = analyze_project(proj_mcu_bad, include_layout_preview=False)
            pwr_bad = [i for i in res_bad["diagnostics"]["issues"] if i["code"] == "IC_POWER_PIN_UNCONNECTED"]
            self.assertEqual(len(pwr_bad), 1, pwr_bad)
            self.assertEqual(pwr_bad[0]["severity"], "error")
            self.assertEqual(pwr_bad[0]["targets"], ["U1"])

            gen_blocked = generate_firmware_bundle(proj_mcu_bad, base / "out_bad")
            self.assertFalse(gen_blocked["ok"])
            self.assertTrue(gen_blocked["blocked"])
            self.assertEqual(gen_blocked["block_category"], "ELECTRICAL_OR_PARSE_ERROR")
            gen_allow = generate_firmware_bundle(proj_mcu_bad, base / "out_allow", allow_warnings=True)
            self.assertFalse(gen_allow["ok"], gen_allow)
            self.assertTrue(gen_allow["blocked"])
            self.assertEqual(gen_allow["block_category"], "ELECTRICAL_OR_PARSE_ERROR")

            # 场景 B：主控 U1 供电与地全接好；外设 U2 漏接 VDD（GND 已标 NC）-> 仅 U2 报 warning；健康 U3 与排针 J1 零误报
            proj_periph = _build_proj(
                "periph_pwr_warn",
                [
                    # U1 健康（接好常用 IO 与供电，避免触发全板高悬空检测）
                    '{"type":"COMPONENT","ticket":110,"id":"u1"}||{"x":0,"y":0}|',
                    '{"type":"ATTR","ticket":111,"id":"u1a"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                    '{"type":"ATTR","ticket":112,"id":"u1b"}||{"parentId":"u1","key":"Name","value":"STM32F103C8T6"}|',
                    '{"type":"ATTR","ticket":113,"id":"u1c"}||{"parentId":"u1","key":"Symbol","value":"sym_ic8"}|',
                    '{"type":"WIRE","ticket":114,"id":"w1a"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":115,"id":"l1a"}||{"startX":0,"startY":10,"endX":20,"endY":10,"lineGroup":"w1a"}|',
                    '{"type":"ATTR","ticket":116,"id":"wa1a"}||{"parentId":"w1a","key":"NET","value":"LED_OUT"}|',
                    '{"type":"WIRE","ticket":117,"id":"w1v"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":118,"id":"l1v"}||{"startX":0,"startY":70,"endX":20,"endY":70,"lineGroup":"w1v"}|',
                    '{"type":"ATTR","ticket":119,"id":"wa1v"}||{"parentId":"w1v","key":"NET","value":"VCC_3V3"}|',
                    '{"type":"WIRE","ticket":120,"id":"w1g"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":121,"id":"l1g"}||{"startX":0,"startY":80,"endX":20,"endY":80,"lineGroup":"w1g"}|',
                    '{"type":"ATTR","ticket":122,"id":"wa1g"}||{"parentId":"w1g","key":"NET","value":"GND"}|',
                    '{"type":"WIRE","ticket":123,"id":"w1b"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":124,"id":"l1b"}||{"startX":0,"startY":20,"endX":20,"endY":20,"lineGroup":"w1b"}|',
                    '{"type":"ATTR","ticket":125,"id":"wa1b"}||{"parentId":"w1b","key":"NET","value":"SIG_A"}|',
                    '{"type":"WIRE","ticket":126,"id":"w1c"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":127,"id":"l1c"}||{"startX":0,"startY":30,"endX":20,"endY":30,"lineGroup":"w1c"}|',
                    '{"type":"ATTR","ticket":128,"id":"wa1c"}||{"parentId":"w1c","key":"NET","value":"SIG_B"}|',
                    '{"type":"WIRE","ticket":129,"id":"w1d"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":1291,"id":"l1d"}||{"startX":0,"startY":40,"endX":20,"endY":40,"lineGroup":"w1d"}|',
                    '{"type":"ATTR","ticket":1292,"id":"wa1d"}||{"parentId":"w1d","key":"NET","value":"SIG_C"}|',
                    # U2 外设：VDD 悬空未标 NC，GND 标 NC
                    '{"type":"COMPONENT","ticket":130,"id":"u2"}||{"x":100,"y":0}|',
                    '{"type":"ATTR","ticket":131,"id":"u2a"}||{"parentId":"u2","key":"Designator","value":"U2"}|',
                    '{"type":"ATTR","ticket":132,"id":"u2b"}||{"parentId":"u2","key":"Name","value":"SENSOR_MODULE"}|',
                    '{"type":"ATTR","ticket":133,"id":"u2c"}||{"parentId":"u2","key":"Symbol","value":"sym_ic8"}|',
                    '{"type":"ATTR","ticket":134,"id":"u2nc"}||{"parentId":"u2-p8","key":"NO_CONNECT","value":"yes"}|',
                    '{"type":"WIRE","ticket":135,"id":"w2s"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":136,"id":"l2s"}||{"startX":100,"startY":10,"endX":120,"endY":10,"lineGroup":"w2s"}|',
                    '{"type":"ATTR","ticket":137,"id":"wa2s"}||{"parentId":"w2s","key":"NET","value":"SENS_IO"}|',
                    # U3 健康外设（VDD/GND 与常用 IO 全接好）
                    '{"type":"COMPONENT","ticket":140,"id":"u3"}||{"x":200,"y":0}|',
                    '{"type":"ATTR","ticket":141,"id":"u3a"}||{"parentId":"u3","key":"Designator","value":"U3"}|',
                    '{"type":"ATTR","ticket":142,"id":"u3b"}||{"parentId":"u3","key":"Name","value":"OK_SENSOR"}|',
                    '{"type":"ATTR","ticket":143,"id":"u3c"}||{"parentId":"u3","key":"Symbol","value":"sym_ic8"}|',
                    '{"type":"WIRE","ticket":144,"id":"w3v"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":145,"id":"l3v"}||{"startX":200,"startY":70,"endX":220,"endY":70,"lineGroup":"w3v"}|',
                    '{"type":"ATTR","ticket":146,"id":"wa3v"}||{"parentId":"w3v","key":"NET","value":"VCC_3V3"}|',
                    '{"type":"WIRE","ticket":147,"id":"w3g"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":148,"id":"l3g"}||{"startX":200,"startY":80,"endX":220,"endY":80,"lineGroup":"w3g"}|',
                    '{"type":"ATTR","ticket":149,"id":"wa3g"}||{"parentId":"w3g","key":"NET","value":"GND"}|',
                    '{"type":"WIRE","ticket":1491,"id":"w3a"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":1492,"id":"l3a"}||{"startX":200,"startY":10,"endX":220,"endY":10,"lineGroup":"w3a"}|',
                    '{"type":"ATTR","ticket":1493,"id":"wa3a"}||{"parentId":"w3a","key":"NET","value":"SENS_A"}|',
                    '{"type":"WIRE","ticket":1494,"id":"w3b"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":1495,"id":"l3b"}||{"startX":200,"startY":20,"endX":220,"endY":20,"lineGroup":"w3b"}|',
                    '{"type":"ATTR","ticket":1496,"id":"wa3b"}||{"parentId":"w3b","key":"NET","value":"SENS_B"}|',
                    '{"type":"WIRE","ticket":1497,"id":"w3c"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":1498,"id":"l3c"}||{"startX":200,"startY":30,"endX":220,"endY":30,"lineGroup":"w3c"}|',
                    '{"type":"ATTR","ticket":1499,"id":"wa3c"}||{"parentId":"w3c","key":"NET","value":"SENS_C"}|',
                    # J1 排针（不接电源脚也不得误报）
                    '{"type":"COMPONENT","ticket":150,"id":"j1"}||{"x":300,"y":0}|',
                    '{"type":"ATTR","ticket":151,"id":"j1a"}||{"parentId":"j1","key":"Designator","value":"J1"}|',
                    '{"type":"ATTR","ticket":152,"id":"j1b"}||{"parentId":"j1","key":"Name","value":"HDR-8P"}|',
                    '{"type":"ATTR","ticket":153,"id":"j1c"}||{"parentId":"j1","key":"Symbol","value":"sym_ic8"}|',
                    '{"type":"WIRE","ticket":154,"id":"wj1"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":155,"id":"lj1"}||{"startX":300,"startY":10,"endX":320,"endY":10,"lineGroup":"wj1"}|',
                    '{"type":"ATTR","ticket":156,"id":"waj1"}||{"parentId":"wj1","key":"NET","value":"EXT_A"}|',
                    '{"type":"WIRE","ticket":157,"id":"wj2"}||{"zIndex":1}|',
                    '{"type":"LINE","ticket":158,"id":"lj2"}||{"startX":300,"startY":20,"endX":320,"endY":20,"lineGroup":"wj2"}|',
                    '{"type":"ATTR","ticket":159,"id":"waj2"}||{"parentId":"wj2","key":"NET","value":"EXT_B"}|',
                ],
            )
            res_periph = analyze_project(proj_periph, include_layout_preview=False)
            pwr_periph = [i for i in res_periph["diagnostics"]["issues"] if i["code"] == "IC_POWER_PIN_UNCONNECTED"]
            self.assertEqual(len(pwr_periph), 1, pwr_periph)
            self.assertEqual(pwr_periph[0]["severity"], "warning")
            self.assertEqual(pwr_periph[0]["targets"], ["U2"])

            gen_periph = generate_firmware_bundle(proj_periph, base / "out_periph")
            self.assertTrue(gen_periph["ok"], gen_periph)
            self.assertFalse(gen_periph["blocked"])

            # 场景 C：4 颗 8 脚 IC（共 32 引脚）仅连 4 脚（悬空比 > 60%）触发全板高悬空/虚连 warning
            hollow_lines = []
            for idx in range(1, 5):
                x = idx * 100
                hollow_lines.extend([
                    f'{{"type":"COMPONENT","ticket":{200 + idx * 10},"id":"hu{idx}"}}||{{"x":{x},"y":0}}|',
                    f'{{"type":"ATTR","ticket":{201 + idx * 10},"id":"ha{idx}"}}||{{"parentId":"hu{idx}","key":"Designator","value":"U{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{202 + idx * 10},"id":"hb{idx}"}}||{{"parentId":"hu{idx}","key":"Name","value":"LOGIC_IC_{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{203 + idx * 10},"id":"hc{idx}"}}||{{"parentId":"hu{idx}","key":"Symbol","value":"sym_ic8"}}|',
                    f'{{"type":"WIRE","ticket":{204 + idx * 10},"id":"hwv{idx}"}}||{{"zIndex":1}}|',
                    f'{{"type":"LINE","ticket":{205 + idx * 10},"id":"hlv{idx}"}}||{{"startX":{x},"startY":70,"endX":{x + 20},"endY":70,"lineGroup":"hwv{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{206 + idx * 10},"id":"hwva{idx}"}}||{{"parentId":"hwv{idx}","key":"NET","value":"VCC_3V3"}}|',
                    f'{{"type":"WIRE","ticket":{207 + idx * 10},"id":"hwg{idx}"}}||{{"zIndex":1}}|',
                    f'{{"type":"LINE","ticket":{208 + idx * 10},"id":"hlg{idx}"}}||{{"startX":{x},"startY":80,"endX":{x + 20},"endY":80,"lineGroup":"hwg{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{209 + idx * 10},"id":"hwga{idx}"}}||{{"parentId":"hwg{idx}","key":"NET","value":"GND"}}|',
                ])
            proj_hollow = _build_proj("hollow_board", hollow_lines)
            res_hollow = analyze_project(proj_hollow, include_layout_preview=False)
            pwr_hollow = [i for i in res_hollow["diagnostics"]["issues"] if i["code"] == "IC_POWER_PIN_UNCONNECTED"]
            self.assertTrue(any("悬空比例偏高" in i["message"] for i in pwr_hollow), pwr_hollow)

    def test_mcu_io_short_suspect_flags_shorted_gpios_and_ignores_power_or_separate_nets(self) -> None:
        """验证同一主控两个普通 GPIO 短接在同一网络报 warning，多电源/地脚或独立信号零误报。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "mcu_io_short_demo"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "McuIoShort.eprj3").write_text(json.dumps({"name": "McuIoShort"}), encoding="utf-8")

            pins = ["PA0", "PA1", "PA2", "PA3", "VDD1", "VDD2", "GND1", "GND2", "VREF_A", "VREF_B"]
            lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_mcu"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            for idx, pname in enumerate(pins, start=1):
                lines.extend([
                    f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"mp{idx}"}}||{{"x":0,"y":{idx * 10}}}|',
                    f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"ma{idx}n"}}||{{"parentId":"mp{idx}","key":"Pin Number","value":"{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"ma{idx}m"}}||{{"parentId":"mp{idx}","key":"Pin Name","value":"{pname}"}}|',
                ])
            lines.extend([
                '{"type":"DOCHEAD","ticket":100}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":101,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":102,"id":"u1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":103,"id":"ua1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":104,"id":"ua2"}||{"parentId":"u1","key":"Name","value":"STM32F103C8T6"}|',
                '{"type":"ATTR","ticket":105,"id":"ua3"}||{"parentId":"u1","key":"Symbol","value":"sym_mcu"}|',
            ])
            wire_specs = [
                ("SIG_OK_0", 10),
                ("SIG_SHORT", 20),
                ("SIG_SHORT", 30),
                ("SIG_OK_3", 40),
                ("VCC_3V3", 50),
                ("VCC_3V3", 60),
                ("GND", 70),
                ("GND", 80),
                ("VREFA", 90),
                ("VREFA", 100),
            ]
            for idx, (net_name, y) in enumerate(wire_specs, start=1):
                lines.extend([
                    f'{{"type":"WIRE","ticket":{200 + idx * 3},"id":"w{idx}"}}||{{"zIndex":1}}|',
                    f'{{"type":"LINE","ticket":{201 + idx * 3},"id":"l{idx}"}}||{{"startX":0,"startY":{y},"endX":30,"endY":{y},"lineGroup":"w{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{202 + idx * 3},"id":"wa{idx}"}}||{{"parentId":"w{idx}","key":"NET","value":"{net_name}"}}|',
                ])
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=False)
            short_issues = [i for i in res["diagnostics"]["issues"] if i["code"] == "MCU_IO_SHORT_SUSPECT"]
            self.assertEqual(len(short_issues), 1, short_issues)
            self.assertEqual(short_issues[0]["severity"], "warning")
            self.assertEqual(short_issues[0]["targets"], ["U1", "SIG_SHORT"])

            for signal in ("5V_EN", "VBUS_SENSE", "3V3_PG", "VBAT_ADC", "VCC_ENABLE", "VDD_CTRL"):
                with self.subTest(signal=signal):
                    page = root / "sch" / "Main" / "P1.esch2"
                    page.write_text("\n".join(lines).replace("SIG_SHORT", signal), encoding="utf-8")
                    result = analyze_project(root, include_layout_preview=False)
                    pins = [pin for pin in result["mcu"]["pins"] if pin["net"] == signal]
                    self.assertEqual(len(pins), 2)
                    self.assertTrue(all(pin["software_gpio"] for pin in pins))
                    self.assertIn(["U1", signal], [i["targets"] for i in result["diagnostics"]["issues"]
                                                   if i["code"] == "MCU_IO_SHORT_SUSPECT"])

    def test_power_rail_no_decoupling_warns_heavy_rail_and_passes_with_cap_to_gnd(self) -> None:
        """验证多负载显式供电轨缺去耦电容报 warning（排除 CN* 接插件干扰），跨接电容或轻载轨零误报。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "power_decouple_demo"
            (root / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (root / "PowerDecouple.eprj3").write_text(json.dumps({"name": "PowerDecouple"}), encoding="utf-8")

            lines = [
                # 6 脚 IC（含 VCC_3V3、VCC_5V、GND）
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_ic6"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            for idx, pname in enumerate(("IO0", "IO1", "IO2", "VCC_3V3", "VCC_5V", "GND"), start=1):
                lines.extend([
                    f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"ip{idx}"}}||{{"x":0,"y":{idx * 10}}}|',
                    f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"ia{idx}n"}}||{{"parentId":"ip{idx}","key":"Pin Number","value":"{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"ia{idx}m"}}||{{"parentId":"ip{idx}","key":"Pin Name","value":"{pname}"}}|',
                ])
            lines.extend([
                # 2 脚阻容/接插件通用符号
                '{"type":"DOCHEAD","ticket":40}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":41,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":42,"id":"tp1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":43,"id":"ta1"}||{"parentId":"tp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":44,"id":"ta2"}||{"parentId":"tp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":45,"id":"tp2"}||{"x":0,"y":10}|',
                '{"type":"ATTR","ticket":46,"id":"ta3"}||{"parentId":"tp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":47,"id":"ta4"}||{"parentId":"tp2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":60}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":61,"id":"META"}||{"title":"P1"}|',
            ])
            # 3 颗 IC 均同时接在 VCC_3V3（无电容）和 VCC_5V（有 C1 跨接 GND）上
            for idx in range(1, 4):
                x = idx * 100
                lines.extend([
                    f'{{"type":"COMPONENT","ticket":{100 + idx * 10},"id":"u{idx}"}}||{{"x":{x},"y":0}}|',
                    f'{{"type":"ATTR","ticket":{101 + idx * 10},"id":"ua{idx}"}}||{{"parentId":"u{idx}","key":"Designator","value":"U{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{102 + idx * 10},"id":"ub{idx}"}}||{{"parentId":"u{idx}","key":"Name","value":"IC_{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{103 + idx * 10},"id":"uc{idx}"}}||{{"parentId":"u{idx}","key":"Symbol","value":"sym_ic6"}}|',
                    f'{{"type":"WIRE","ticket":{104 + idx * 10},"id":"wv3_{idx}"}}||{{"zIndex":1}}|',
                    f'{{"type":"LINE","ticket":{105 + idx * 10},"id":"lv3_{idx}"}}||{{"startX":{x},"startY":40,"endX":{x + 20},"endY":40,"lineGroup":"wv3_{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{106 + idx * 10},"id":"wav3_{idx}"}}||{{"parentId":"wv3_{idx}","key":"NET","value":"VCC_3V3"}}|',
                    f'{{"type":"WIRE","ticket":{107 + idx * 10},"id":"wv5_{idx}"}}||{{"zIndex":1}}|',
                    f'{{"type":"LINE","ticket":{108 + idx * 10},"id":"lv5_{idx}"}}||{{"startX":{x},"startY":50,"endX":{x + 20},"endY":50,"lineGroup":"wv5_{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{109 + idx * 10},"id":"wav5_{idx}"}}||{{"parentId":"wv5_{idx}","key":"NET","value":"VCC_5V"}}|',
                    f'{{"type":"WIRE","ticket":{140 + idx * 10},"id":"wg_{idx}"}}||{{"zIndex":1}}|',
                    f'{{"type":"LINE","ticket":{141 + idx * 10},"id":"lg_{idx}"}}||{{"startX":{x},"startY":60,"endX":{x + 20},"endY":60,"lineGroup":"wg_{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{142 + idx * 10},"id":"wag_{idx}"}}||{{"parentId":"wg_{idx}","key":"NET","value":"GND"}}|',
                ])
            # CN1（接插件，非电容）跨接在 VCC_3V3 与 GND，验证不会被误当成去耦电容
            # C1（100nF 去耦电容）跨接在 VCC_5V 与 GND
            # R_AUX 连接轻载供电轨 VCC_AUX
            lines.extend([
                '{"type":"COMPONENT","ticket":200,"id":"cn1"}||{"x":400,"y":0}|',
                '{"type":"ATTR","ticket":201,"id":"cn1a"}||{"parentId":"cn1","key":"Designator","value":"CN1"}|',
                '{"type":"ATTR","ticket":202,"id":"cn1b"}||{"parentId":"cn1","key":"Name","value":"PWR_IN"}|',
                '{"type":"ATTR","ticket":203,"id":"cn1c"}||{"parentId":"cn1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":204,"id":"wcn1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":205,"id":"lcn1"}||{"startX":400,"startY":0,"endX":420,"endY":0,"lineGroup":"wcn1"}|',
                '{"type":"ATTR","ticket":206,"id":"wacn1"}||{"parentId":"wcn1","key":"NET","value":"VCC_3V3"}|',
                '{"type":"WIRE","ticket":207,"id":"wcn2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":208,"id":"lcn2"}||{"startX":400,"startY":10,"endX":420,"endY":10,"lineGroup":"wcn2"}|',
                '{"type":"ATTR","ticket":209,"id":"wacn2"}||{"parentId":"wcn2","key":"NET","value":"GND"}|',
                '{"type":"COMPONENT","ticket":210,"id":"c1"}||{"x":500,"y":0}|',
                '{"type":"ATTR","ticket":211,"id":"c1a"}||{"parentId":"c1","key":"Designator","value":"C1"}|',
                '{"type":"ATTR","ticket":212,"id":"c1b"}||{"parentId":"c1","key":"Name","value":"100nF"}|',
                '{"type":"ATTR","ticket":213,"id":"c1c"}||{"parentId":"c1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":214,"id":"wc1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":215,"id":"lc1"}||{"startX":500,"startY":0,"endX":520,"endY":0,"lineGroup":"wc1"}|',
                '{"type":"ATTR","ticket":216,"id":"wac1"}||{"parentId":"wc1","key":"NET","value":"VCC_5V"}|',
                '{"type":"WIRE","ticket":217,"id":"wc2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":218,"id":"lc2"}||{"startX":500,"startY":10,"endX":520,"endY":10,"lineGroup":"wc2"}|',
                '{"type":"ATTR","ticket":219,"id":"wac2"}||{"parentId":"wc2","key":"NET","value":"GND"}|',
                '{"type":"COMPONENT","ticket":220,"id":"r_aux"}||{"x":600,"y":0}|',
                '{"type":"ATTR","ticket":221,"id":"rauxa"}||{"parentId":"r_aux","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":222,"id":"rauxb"}||{"parentId":"r_aux","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":223,"id":"waux1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":224,"id":"laux1"}||{"startX":600,"startY":0,"endX":620,"endY":0,"lineGroup":"waux1"}|',
                '{"type":"ATTR","ticket":225,"id":"waaux1"}||{"parentId":"waux1","key":"NET","value":"VCC_AUX"}|',
            ])
            (root / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = analyze_project(root, include_layout_preview=False)
            dec_issues = [i for i in res["diagnostics"]["issues"] if i["code"] == "POWER_RAIL_NO_DECOUPLING"]
            self.assertEqual(len(dec_issues), 1, dec_issues)
            self.assertEqual(dec_issues[0]["severity"], "warning")
            self.assertEqual(dec_issues[0]["targets"][0], "VCC_3V3")

            page = root / "sch" / "Main" / "P1.esch2"
            for value in ("yes", "no"):
                attr = '{"type":"ATTR","ticket":240,"id":"dnp"}||' + json.dumps(
                    dict(parentId="c1", key="DNP", value=value)) + "|"
                page.write_text("\n".join(lines + [attr]), encoding="utf-8")
                issues = analyze_project(root, include_layout_preview=False)["diagnostics"]["issues"]
                rails = [i["targets"][0] for i in issues if i["code"] == "POWER_RAIL_NO_DECOUPLING"]
                self.assertEqual("VCC_5V" in rails, value == "yes")

    @staticmethod
    def _wire_sheet():
        return dict(
            title="3V3_LED_SDA",
            embedded_symbols={"pad": dict(pins=[dict(id="p", num="1", name="PA0", x=0, y=0)])},
            components=[dict(id=des, designator=des, symbol_uuid="pad", x=x, y=0)
                        for des, x in (("U1", 0), ("J1", 100))],
            wire_segments=[dict(start_x=0, start_y=0, end_x=100, end_y=0)],
        )

    def test_auto_net_scope_preserves_gpio(self):
        from pinbridge_eda.topology_engine import extract_mcu_pinmap, _is_ground_net

        topology = build_project_topology({"schematics": [self._wire_sheet()]})
        self.assertIn("s0:3V3_LED_SDA:N$1", topology["nets"])
        pin, = extract_mcu_pinmap(topology, "U1")["pins"]
        self.assertEqual(pin["net"], "s0:3V3_LED_SDA:N$1")
        self.assertEqual(pin["role"], "GPIO")
        self.assertFalse(_is_ground_net("s1:GND:N$2"))

    def test_rail_presence_status_is_gpio_but_supply_is_power(self):
        from pinbridge_eda.topology_engine import extract_mcu_pinmap

        for net, role in (("VBUS_PRESENT_N", "GPIO"), ("VBUS", "POWER"), ("VBUS_PRESENTLY", "POWER")):
            with self.subTest(net=net):
                sheet = self._wire_sheet()
                sheet["wire_segments"][0]["net"] = net
                topology = build_project_topology({"schematics": [sheet]})
                pin, = extract_mcu_pinmap(topology, "U1")["pins"]
                self.assertEqual(pin["net"], net)
                self.assertEqual(pin["role"], role)
                self.assertEqual(pin["software_gpio"], role == "GPIO")

    def test_unsplit_wire_t_junction(self):
        from pinbridge_eda.topology_engine import run_schematic_diagnostics

        sheet = self._wire_sheet()
        sheet["components"].append(dict(id="J2", designator="J2", symbol_uuid="pad", x=50, y=50))
        sheet["wire_segments"].append(dict(start_x=50, start_y=0, end_x=50, end_y=50))
        project = {"schematics": [sheet]}
        topology = build_project_topology(project)
        net, = topology["nets"].values()
        self.assertEqual({p["designator"] for p in net["pins"]}, {"U1", "J1", "J2"})
        self.assertFalse(topology["unconnected_pins"])
        issues = run_schematic_diagnostics(project, topology, None)["issues"]
        self.assertFalse({"SINGLE_PIN_NET", "FLOATING_COMPONENT_TERMINAL"} & {i["code"] for i in issues})

    def test_reserved_and_dnp_resistors_do_not_count(self):
        from pinbridge_eda.topology_engine import extract_mcu_pinmap, run_schematic_diagnostics

        sheet = self._wire_sheet()
        sheet["wire_segments"][0]["net"] = "SDA"
        sheet["embedded_symbols"]["res"] = dict(pins=[
            dict(id="a", num="1", x=0, y=0), dict(id="b", num="2", x=0, y=10)])
        sheet["components"].extend([
            dict(id="R1", designator="R1", symbol_uuid="res", x=20, attributes={"Add into BOM": False}),
            dict(id="R2", designator="R2", symbol_uuid="res", x=40, attributes={"DNP": "yes"}),
        ])
        sheet["net_flag_nodes"] = [dict(x=40, y=10, net="VDD")]
        project = {"schematics": [sheet]}
        for populated in (False, True):
            if populated:
                for comp in sheet["components"][-2:]:
                    comp["attributes"] = {}
            topology = build_project_topology(project)
            mcu = extract_mcu_pinmap(topology, "U1")
            codes = {i["code"] for i in run_schematic_diagnostics(project, topology, mcu)["issues"]}
            self.assertEqual("FLOATING_COMPONENT_TERMINAL" in codes, populated)
            self.assertEqual("I2C_MISSING_PULLUP" in codes, not populated)
        sheet["wire_segments"][0]["net"] = "TP_SDA"
        topology = build_project_topology(project)
        mcu = extract_mcu_pinmap(topology, "U1")
        codes = {i["code"] for i in run_schematic_diagnostics(project, topology, mcu)["issues"]}
        self.assertNotIn("I2C_MISSING_PULLUP", codes)

    def test_numbered_supply_controls_and_cc_termination(self):
        from pinbridge_eda.topology_engine import (
            _classify_signal_role, _is_strict_power_or_gnd_pin, run_schematic_diagnostics,
        )

        for name in ("VDD_EN1", "VDD_SENSE1", "VDD_MON2"):
            self.assertNotEqual(_classify_signal_role("PA0", name, []), "POWER")
            self.assertEqual(_is_strict_power_or_gnd_pin(name), (False, False))
        missing = "TYPEC_CC_MISSING_PULLDOWN"
        wrong = "TYPEC_CC_PULLDOWN_VALUE"
        for rail, value, expected in [
            ("VBUS", "10k", missing), (None, "5k1", missing),
            ("GND", "5.1kΩ", None), ("GND", "5k1", None), ("GND", "5100", None),
            ("GND", "4.7k", None), ("GND", "5600", None), ("GND", "", None),
            ("GND", "10k", wrong), ("GND", "0R", wrong), ("GND", "1k", wrong),
        ]:
            with self.subTest(rail=rail, value=value):
                cc = dict(designator="USB1", pin_name="CC1", pin_num="1", net="CC1")
                rpin = dict(designator="R1", pin_num="1", net="CC1")
                topology = dict(nets={"CC1": dict(name="CC1", pins=[cc, rpin])}, components={
                    "usb": dict(designator="USB1", name="TYPE-C", pins=[cc]),
                    "r": dict(designator="R1", attributes={"Value": value},
                              pins=[rpin, dict(pin_num="2", net=rail)]),
                })
                issues = run_schematic_diagnostics({}, topology, None)["issues"]
                codes = [i["code"] for i in issues if i["code"].startswith("TYPEC_CC_")]
                self.assertEqual(codes, [expected] if expected else [])

    def test_color_channels_require_two_connected_pins_each(self):
        from pinbridge_eda.topology_engine import run_schematic_diagnostics

        def typos(**counts):
            nets = {n: dict(name=n, pins=[dict(designator=f"U{i}", pin_num="1", net=n)
                                          for i in range(k)]) for n, k in counts.items()}
            issues = run_schematic_diagnostics({}, {"nets": nets})["issues"]
            return [set(i["targets"]) for i in issues if i["code"] == "NET_TYPO_SUSPECT"]

        self.assertFalse(typos(LED_R=2, LED_G=2, LED_B=2, LED_R_A=2, LED_G_A=2))
        self.assertFalse(typos(**{"RGB-Y": 2, "RGB-W": 3}))
        for k in (1, 2):
            self.assertEqual(typos(LED_R=1, LED_G=k), [{"LED_R", "LED_G"}])
        for a, b in (("CTRL", "CRTL"), ("RED", "RDE"), ("ON", "NO"), ("XR", "XG")):
            names = {"LED_" + a, "LED_" + b}
            self.assertEqual(typos(**dict.fromkeys(names, 2)), [names])

    def test_paired_sdio_sdo_and_pclk_xclk_exempted_from_typo(self):
        from pinbridge_eda.topology_engine import run_schematic_diagnostics

        names = ("DAC_SDIO", "DAC_SDO", "CAM_PCLK", "CAM_XCLK", "SD_CD", "SD_CMD", "UART_TX", "URAT_TX")
        nets = {name: dict(name=name, pins=[]) for name in names}
        issues = run_schematic_diagnostics({}, {"nets": nets})["issues"]
        pairs = {tuple(sorted(i["targets"])) for i in issues if i["code"] == "NET_TYPO_SUSPECT"}
        self.assertEqual(pairs, {("SD_CD", "SD_CMD"), ("UART_TX", "URAT_TX")})

    def test_exact_nc_pin_name_and_suffix_nc_net_exempted(self):
        from pinbridge_eda.topology_engine import extract_mcu_pinmap, run_schematic_diagnostics

        names = ("NC", "N.C.", "SYNC", "ENC", "NC_ENABLE", " nc ", "OUT")
        pins = [dict(id=str(i), num=str(i), name=name, x=i*20, y=0)
                for i, name in enumerate(names, 1)]
        sheet = dict(components=[dict(id="u", designator="U1", symbol_uuid="s")],
                     embedded_symbols={"s": dict(pins=pins)},
                     wire_segments=[dict(start_x=x, start_y=0, end_x=x, end_y=20, net=net)
                                    for x, net in [(120, "DP0_M2C_P_NC"), (140, "OUTPUT")]])
        project = {"schematics": [sheet]}
        topology = build_project_topology(project)
        self.assertCountEqual([p["pin_name"] for p in topology["no_connect_pins"]], names[:2])
        self.assertCountEqual([p["pin_name"] for p in topology["unconnected_pins"]], names[2:5])
        self.assertEqual(topology["nets"]["DP0_M2C_P_NC"]["pins"][0]["pin_num"], "6")
        mcu = extract_mcu_pinmap(topology, "U1")
        self.assertEqual(mcu["total_pins"], len(names))
        self.assertEqual({p["pin_num"] for p in mcu["pins"] if p.get("no_connect")}, {"1", "2", "6"})
        issues = run_schematic_diagnostics(project, topology)["issues"]
        self.assertEqual([i["targets"][0] for i in issues if i["code"] == "SINGLE_PIN_NET"], ["OUTPUT"])

    def test_i2c_missing_pullup_message_mentions_external_module(self):
        from pinbridge_eda.topology_engine import run_schematic_diagnostics

        pin = dict(net="SDA", role="I2C", pin_num="1", pin_name="SDA",
                   peers=["U2"], drive_hints=["missing_external_pullup"])
        topology = {"nets": {"SDA": dict(name="SDA", pins=[])}}
        issues = run_schematic_diagnostics({}, topology, {"designator": "U1", "pins": [pin]})["issues"]
        warning, = [i for i in issues if i["code"] == "I2C_MISSING_PULLUP"]
        self.assertEqual((warning["severity"], warning["targets"]), ("warning", ["SDA", "U1"]))
        self.assertIn("本页未见直连上拉电阻", warning["message"])
        self.assertIn("外接成品模块", warning["message"])

    def test_i2c_pullup_requires_explicit_net(self):
        from pinbridge_eda.topology_engine import run_schematic_diagnostics

        nets = {
            name: dict(name=name, auto=auto, pins=[])
            for name, auto in (("s0:SDA:N$1", True), ("s1:N$1", True), ("SDA", False))
        }
        pins = [dict(net=name, role="I2C", pin_num=str(idx), pin_name="SDA",
                     peers=["U2"], drive_hints=["missing_external_pullup"])
                for idx, name in enumerate(nets)]
        result = run_schematic_diagnostics({}, {"nets": nets}, {"designator": "U1", "pins": pins})
        warnings = [i["targets"] for i in result["issues"] if i["code"] == "I2C_MISSING_PULLUP"]
        self.assertEqual(warnings, [["SDA", "U1"]])

    def test_core_supply_suffixes(self):
        from pinbridge_eda.topology_engine import _is_strict_power_or_gnd_pin

        for name in ("VDD_1", "VDD_2", "VCC_1", "VDD_IO", "VDDA_1", "VDD_3V3"):
            self.assertEqual(_is_strict_power_or_gnd_pin(name), (True, True), name)
        for name in ("VDD_EN", "VDD_IO/PA0", "VCC_1/CTRL", "VDD_SENSE", "VBAT_ADC"):
            self.assertEqual(_is_strict_power_or_gnd_pin(name), (False, False), name)

    def test_esp_chip_enable_vregenz_vref_and_rext_classification(self):
        from pinbridge_eda.topology_engine import _classify_signal_role, _is_software_gpio

        # ESP32 / ESP32-S3 / ESP8266 裸 EN 与 CHIP_EN 必须归 RESET_BOOT 且禁 software_gpio，且不误伤外设 EN
        for mcu in ("ESP32-S3-WROOM-1U-N16R8", "ESP32-WROOM-32-N4", "ESP-12F(ESP8266MOD)"):
            role = _classify_signal_role("EN", "U1_EN", ["SW1", "R1"], peers=[{"designator": "SW1"}], mcu_name=mcu)
            self.assertEqual(role, "RESET_BOOT", mcu)
            self.assertFalse(_is_software_gpio("EN", "U1_EN", role, mcu_name=mcu), mcu)
        self.assertEqual(_classify_signal_role("CHIP_EN", "EN", ["R1"]), "RESET_BOOT")
        self.assertFalse(_is_software_gpio("CHIP_EN", "EN", "RESET_BOOT"))
        self.assertTrue(_is_software_gpio("GPIO1", "LCD_EN", "GPIO", mcu_name="ESP32-S3"))
        self.assertTrue(_is_software_gpio("PA0", "3V3_EN", "GPIO", mcu_name="STM32F103C8T6"))

        # VREGENZ -> POWER / False；VREFHIA/VREFLOA/DSI_REXT/CSI_REXT/FB_DCDC/EN_DCDC -> ANALOG / False；VREF+ 保持 POWER
        self.assertEqual(_classify_signal_role("VREGENZ", "VREGENZ", []), "POWER")
        self.assertFalse(_is_software_gpio("VREGENZ", "VREGENZ", "POWER"))
        for pname in ("VREFHIA", "VREFHIB/VREFHIC", "VREFLOA", "DSI_REXT", "CSI_REXT", "FB_DCDC", "EN_DCDC"):
            role = _classify_signal_role(pname, pname, [])
            self.assertEqual(role, "ANALOG", pname)
            self.assertFalse(_is_software_gpio(pname, pname, role), pname)
        self.assertEqual(_classify_signal_role("VREF+", "VDDA", []), "POWER")

    def test_usb_detect_jtag_swo_alias_crystal_led_and_typo_refinements(self):
        from pinbridge_eda.topology_engine import (
            _classify_signal_role,
            _has_gpio_alias,
            _is_software_gpio,
            run_schematic_diagnostics,
        )

        # USB_DETCT / USB_DETECT 不得误判为 USB
        self.assertEqual(_classify_signal_role("PB12", "USB_DETCT", []), "GPIO")
        self.assertTrue(_is_software_gpio("PB12", "USB_DETCT", "GPIO"))
        self.assertEqual(_classify_signal_role("PB13", "USB_DETECT", []), "GPIO")
        self.assertEqual(_classify_signal_role("PA11", "USB_DM", []), "USB")
        self.assertFalse(_is_software_gpio("PA11", "USB_DM", "USB"))

        # SWIO / TRACESWO / JTDOTRACESWO / TDI / TDO 调试脚归 SWD
        self.assertEqual(_classify_signal_role("PA13", "SWIO", []), "SWD")
        self.assertFalse(_is_software_gpio("PA13", "SWIO", "SWD"))
        self.assertEqual(_classify_signal_role("TDI", "JTAG_TDI", []), "SWD")
        self.assertEqual(_classify_signal_role("TDO", "JTAG_TDO", []), "SWD")
        self.assertFalse(_is_software_gpio("PB3(JTDOTRACESWO)", "SWO", "SWD"))

        # 连字符与括号分隔符别名一致性
        self.assertTrue(_has_gpio_alias("PB2-BOOT1(PB2)"))
        self.assertTrue(_has_gpio_alias("PA0-WKUP(PA0)"))

        # X1 / X2 接晶振归 CLOCK；LED_UART 优先归 LED
        crystal = [{"designator": "Y1", "name": "20MHz", "pin_name": "OSC1"}]
        self.assertEqual(_classify_signal_role("X1", "XTAL_1", ["Y1"], peers=crystal), "CLOCK")
        self.assertEqual(_classify_signal_role("PA2", "LED_UART", ["D1"]), "LED")

        # +/-、RS/RX、VDD/VDDA 不误报，真实拼写笔误仍告警
        names = ("VDC1+", "VDC1-", "TWAI_RS", "TWAI_RX", "VDD_3V3", "VDDA_3V3", "UART_TX", "URAT_TX")
        nets = {name: dict(name=name, pins=[]) for name in names}
        issues = run_schematic_diagnostics({}, {"nets": nets})["issues"]
        pairs = {tuple(sorted(i["targets"])) for i in issues if i["code"] == "NET_TYPO_SUSPECT"}
        self.assertEqual(pairs, {("UART_TX", "URAT_TX")})

    def test_hyphenated_power_io_and_periph_enable_not_misclassified(self):
        from pinbridge_eda.topology_engine import _has_gpio_alias, _is_esp_chip_enable_pin

        for pwr_name in ("VDD-IO1", "VCC-IO2", "AVDD-IO0"):
            self.assertFalse(_has_gpio_alias(pwr_name), pwr_name)
        self.assertTrue(_has_gpio_alias("BOOT1-PB2"))

        for en_name, mcu in (("3V3-EN", "ESP32-S3"), ("PWR-EN", "ESP32-WROOM-32"), ("LCD-EN", "")):
            self.assertFalse(_is_esp_chip_enable_pin(en_name, mcu), (en_name, mcu))
        self.assertTrue(_is_esp_chip_enable_pin("EN", "ESP32-S3"))
        self.assertTrue(_is_esp_chip_enable_pin("EN/CHIP_PU", "ESP32-S3"))

    def test_stc12_part_id_recovery_and_buzzer_not_crystal(self):
        """端到端合成板：空 name 回退 partId 命中增强型 STC L4，蜂鸣器不误判 CRYSTAL，真晶振保持 CRYSTAL。"""
        import json
        import tempfile
        from pathlib import Path
        from pinbridge_eda.l4_pin_constraints import evaluate_l4_pin_constraints
        from pinbridge_eda.topology_engine import analyze_project

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "stc12_buzzer_demo"
            (proj / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (proj / "Stc12Buzzer.eprj3").write_text(json.dumps({"name": "Stc12Buzzer"}), encoding="utf-8")
            lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_mcu"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"MCU","docType":2}|',
                '{"type":"PIN","ticket":3,"id":"mp1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":4,"id":"ma1"}||{"parentId":"mp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":5,"id":"ma2"}||{"parentId":"mp1","key":"Pin Name","value":"P1.0"}|',
                '{"type":"PIN","ticket":6,"id":"mp2"}||{"x":0,"y":10}|',
                '{"type":"ATTR","ticket":7,"id":"ma3"}||{"parentId":"mp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":8,"id":"ma4"}||{"parentId":"mp2","key":"Pin Name","value":"P1.1"}|',
                '{"type":"PIN","ticket":9,"id":"mp3"}||{"x":0,"y":20}|',
                '{"type":"ATTR","ticket":10,"id":"ma5"}||{"parentId":"mp3","key":"Pin Number","value":"3"}|',
                '{"type":"ATTR","ticket":11,"id":"ma6"}||{"parentId":"mp3","key":"Pin Name","value":"P1.2"}|',
                '{"type":"PIN","ticket":12,"id":"mp4"}||{"x":0,"y":30}|',
                '{"type":"ATTR","ticket":13,"id":"ma7"}||{"parentId":"mp4","key":"Pin Number","value":"4"}|',
                '{"type":"ATTR","ticket":14,"id":"ma8"}||{"parentId":"mp4","key":"Pin Name","value":"P1.3"}|',
                '{"type":"PIN","ticket":15,"id":"mp5"}||{"x":0,"y":40}|',
                '{"type":"ATTR","ticket":16,"id":"ma9"}||{"parentId":"mp5","key":"Pin Number","value":"5"}|',
                '{"type":"ATTR","ticket":17,"id":"ma10"}||{"parentId":"mp5","key":"Pin Name","value":"P3.0"}|',
                '{"type":"PIN","ticket":18,"id":"mp6"}||{"x":0,"y":50}|',
                '{"type":"ATTR","ticket":19,"id":"ma11"}||{"parentId":"mp6","key":"Pin Number","value":"6"}|',
                '{"type":"ATTR","ticket":20,"id":"ma12"}||{"parentId":"mp6","key":"Pin Name","value":"P3.1"}|',
                '{"type":"PIN","ticket":21,"id":"mp7"}||{"x":0,"y":60}|',
                '{"type":"ATTR","ticket":22,"id":"ma13"}||{"parentId":"mp7","key":"Pin Number","value":"7"}|',
                '{"type":"ATTR","ticket":23,"id":"ma14"}||{"parentId":"mp7","key":"Pin Name","value":"P5.4"}|',
                '{"type":"PIN","ticket":24,"id":"mp8"}||{"x":0,"y":70}|',
                '{"type":"ATTR","ticket":25,"id":"ma15"}||{"parentId":"mp8","key":"Pin Number","value":"8"}|',
                '{"type":"ATTR","ticket":26,"id":"ma16"}||{"parentId":"mp8","key":"Pin Name","value":"P1.4"}|',
                '{"type":"DOCHEAD","ticket":27}||{"docType":"SYMBOL","uuid":"sym_2pin"}|',
                '{"type":"META","ticket":28,"id":"META"}||{"title":"2PIN","docType":2}|',
                '{"type":"PIN","ticket":29,"id":"tp1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":30,"id":"ta1"}||{"parentId":"tp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":31,"id":"ta2"}||{"parentId":"tp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":32,"id":"tp2"}||{"x":10,"y":0}|',
                '{"type":"ATTR","ticket":33,"id":"ta3"}||{"parentId":"tp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":34,"id":"ta4"}||{"parentId":"tp2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":35}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":36,"id":"META"}||{"title":"P1"}|',
                # 主控 Name / DeviceName 均为空，partId 携带 STC12C5A60S2-35I-PDIP40.1
                '{"type":"COMPONENT","ticket":40,"id":"u1"}||{"x":100,"y":100,"partId":"STC12C5A60S2-35I-PDIP40.1"}|',
                '{"type":"ATTR","ticket":41,"id":"u1d"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":42,"id":"u1n"}||{"parentId":"u1","key":"Name","value":""}|',
                '{"type":"ATTR","ticket":43,"id":"u1dn"}||{"parentId":"u1","key":"DeviceName","value":"{\\"name\\":\\"\\"}"}|',
                '{"type":"ATTR","ticket":44,"id":"u1s"}||{"parentId":"u1","key":"Symbol","value":"sym_mcu"}|',
                # BZ1 有源蜂鸣器 2.6kHz
                '{"type":"COMPONENT","ticket":50,"id":"bz1"}||{"x":300,"y":100}|',
                '{"type":"ATTR","ticket":51,"id":"bz1d"}||{"parentId":"bz1","key":"Designator","value":"BZ1"}|',
                '{"type":"ATTR","ticket":52,"id":"bz1n"}||{"parentId":"bz1","key":"Name","value":"2.6kHz"}|',
                '{"type":"ATTR","ticket":53,"id":"bz1s"}||{"parentId":"bz1","key":"Symbol","value":"sym_2pin"}|',
                # LS1 有源蜂鸣器 2.7kHz
                '{"type":"COMPONENT","ticket":55,"id":"ls1"}||{"x":300,"y":110}|',
                '{"type":"ATTR","ticket":56,"id":"ls1d"}||{"parentId":"ls1","key":"Designator","value":"LS1"}|',
                '{"type":"ATTR","ticket":57,"id":"ls1n"}||{"parentId":"ls1","key":"Name","value":"有源蜂鸣器 2.7kHz"}|',
                '{"type":"ATTR","ticket":58,"id":"ls1s"}||{"parentId":"ls1","key":"Symbol","value":"sym_2pin"}|',
                # Y1 32.768kHz 真晶振
                '{"type":"COMPONENT","ticket":60,"id":"y1"}||{"x":300,"y":120}|',
                '{"type":"ATTR","ticket":61,"id":"y1d"}||{"parentId":"y1","key":"Designator","value":"Y1"}|',
                '{"type":"ATTR","ticket":62,"id":"y1n"}||{"parentId":"y1","key":"Name","value":"32.768kHz"}|',
                '{"type":"ATTR","ticket":63,"id":"y1s"}||{"parentId":"y1","key":"Symbol","value":"sym_2pin"}|',
                # Y2 11.0592MHz 真晶振
                '{"type":"COMPONENT","ticket":65,"id":"y2"}||{"x":300,"y":130}|',
                '{"type":"ATTR","ticket":66,"id":"y2d"}||{"parentId":"y2","key":"Designator","value":"Y2"}|',
                '{"type":"ATTR","ticket":67,"id":"y2n"}||{"parentId":"y2","key":"Name","value":"11.0592MHz"}|',
                '{"type":"ATTR","ticket":68,"id":"y2s"}||{"parentId":"y2","key":"Symbol","value":"sym_2pin"}|',
                # 导线：P1.0->BZ1, P1.1->LS1, P1.2->Y1, P1.3->Y2
                '{"type":"WIRE","ticket":70,"id":"w1"}||{}|',
                '{"type":"LINE","ticket":71,"id":"l1"}||{"lineGroup":"w1","startX":100,"startY":100,"endX":300,"endY":100}|',
                '{"type":"ATTR","ticket":72,"id":"wa1"}||{"parentId":"w1","key":"NET","value":"BEEP_A"}|',
                '{"type":"WIRE","ticket":73,"id":"w2"}||{}|',
                '{"type":"LINE","ticket":74,"id":"l2"}||{"lineGroup":"w2","startX":100,"startY":110,"endX":300,"endY":110}|',
                '{"type":"ATTR","ticket":75,"id":"wa2"}||{"parentId":"w2","key":"NET","value":"BEEP_B"}|',
                '{"type":"WIRE","ticket":76,"id":"w3"}||{}|',
                '{"type":"LINE","ticket":77,"id":"l3"}||{"lineGroup":"w3","startX":100,"startY":120,"endX":300,"endY":120}|',
                '{"type":"ATTR","ticket":78,"id":"wa3"}||{"parentId":"w3","key":"NET","value":"RTC_A"}|',
                '{"type":"WIRE","ticket":79,"id":"w4"}||{}|',
                '{"type":"LINE","ticket":80,"id":"l4"}||{"lineGroup":"w4","startX":100,"startY":130,"endX":300,"endY":130}|',
                '{"type":"ATTR","ticket":81,"id":"wa4"}||{"parentId":"w4","key":"NET","value":"XTAL_A"}|',
                '{"type":"WIRE","ticket":82,"id":"w5"}||{}|',
                '{"type":"LINE","ticket":83,"id":"l5"}||{"lineGroup":"w5","startX":100,"startY":140,"endX":150,"endY":140}|',
                '{"type":"ATTR","ticket":84,"id":"wa5"}||{"parentId":"w5","key":"NET","value":"IO_P30"}|',
            ]
            (proj / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = analyze_project(proj, include_layout_preview=False, include_review_summary=True)
            mcu = res["mcu"]
            self.assertIsNotNone(mcu)
            self.assertEqual(mcu["name"], "STC12C5A60S2-35I-PDIP40")
            l4 = evaluate_l4_pin_constraints(mcu)
            self.assertEqual(l4["profile_id"], "stc8h_stc32g")
            self.assertIn("ISP_PIN_REPURPOSED", {w["code"] for w in l4["warnings"]})

            cats = {item["designator"]: item["category"] for item in res["key_components"]}
            self.assertEqual(cats.get("BZ1"), "BUZZER")
            self.assertEqual(cats.get("LS1"), "BUZZER")
            self.assertEqual(cats.get("Y1"), "CRYSTAL")
            self.assertEqual(cats.get("Y2"), "CRYSTAL")

            pins_by_name = {p["pin_name"]: p for p in mcu["pins"]}
            for bz_pin in ("P1.0", "P1.1"):
                self.assertEqual(pins_by_name[bz_pin]["role"], "GPIO")
                self.assertTrue(pins_by_name[bz_pin]["software_gpio"])
            for xtal_pin in ("P1.2", "P1.3"):
                self.assertEqual(pins_by_name[xtal_pin]["role"], "CLOCK")
                self.assertFalse(pins_by_name[xtal_pin]["software_gpio"])


if __name__ == "__main__":
    unittest.main()
