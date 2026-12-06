"""针对确定性网表拓扑恢复、MCU 引脚映射与假连接体检的单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pinbridge_eda.topology_engine import _detect_pcb_layers, analyze_project, transform_pin_tip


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


if __name__ == "__main__":
    unittest.main()
