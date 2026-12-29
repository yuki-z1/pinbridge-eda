"""针对 .eprj3 V3/V4 最终一致性日志解析器的正常、真实格式与异常场景单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda import epro2_loader
from pinbridge_eda.epro2_loader import Epro2FormatError
from pinbridge_eda.eprj3_parser import (
    MultiProjectParentError,
    discover_child_projects,
    parse_eprj3_project,
    parse_log_document,
)


def _write_clean_project(root: Path, broken_lines: list[str] | None = None, include_deleted_page: bool = False) -> Path:
    """在指定临时目录构造贴近官方真实 V4 容器规范的合成 .eprj3 测试工程。"""
    (root / "DemoBoard.eprj3").write_text(
        json.dumps({"name": "DemoBoard", "format": "folder", "version": "4.1"}, ensure_ascii=False),
        encoding="utf-8",
    )

    sch_dir = root / "sch" / "MainSch"
    sch_dir.mkdir(parents=True, exist_ok=True)

    # 覆盖：内嵌 SYMBOL/DEVICE 多 DOCHEAD 容器隔离、合法 ||| 空占位行、图框/电源符号过滤、
    # ={Key} 模板求值、Supplier Footprint、WIRE 挂载 NET 属性、高 ticket 覆盖与 ||"" 删除
    page_lines = [
        # 内嵌器件库子文档（其 META 不应覆盖主图页 META）
        '{"type":"DOCHEAD","ticket":1}||{"docType":"DEVICE","uuid":"dev_mcu"}|',
        '{"type":"META","ticket":2,"id":"META"}||{"title":"EMBEDDED_DEVICE_TITLE"}|',
        '{"type":"ATTR","ticket":3,"id":"stub1"}|||',
        # 主原理图文档 SCH_PAGE
        '{"type":"DOCHEAD","ticket":10}||{"docType":"SCH_PAGE","client":"abcd1234abcd1234"}|',
        '{"type":"META","ticket":11,"id":"META"}||{"title":"Sheet1"}|',
        # A4 图框（应被过滤，不计入真实电路元件）
        '{"type":"COMPONENT","ticket":12,"id":"frame1"}||{"attrs":{"DeviceName":"{\\"name\\":\\"Drawing-Symbol_A4\\"}"},"x":0,"y":0}|',
        '{"type":"ATTR","ticket":13,"id":"a_f1"}||{"parentId":"frame1","key":"Page Size","value":"A4"}|',
        '{"type":"ATTR","ticket":14,"id":"a_f2"}||{"parentId":"frame1","key":"@Schematic Name","value":"MainSch"}|',
        # 主控 MCU（使用 ={Manufacturer Part} 与 Supplier Footprint）
        '{"type":"COMPONENT","ticket":20,"id":"e1"}||{"x":100,"y":100}|',
        '{"type":"ATTR","ticket":21,"id":"a1"}||{"parentId":"e1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":22,"id":"a2"}||{"parentId":"e1","key":"Name","value":"={Manufacturer Part}"}|',
        '{"type":"ATTR","ticket":23,"id":"a3"}||{"parentId":"e1","key":"Manufacturer Part","value":"STM32F103C8T6"}|',
        '{"type":"ATTR","ticket":24,"id":"a4"}||{"parentId":"e1","key":"Supplier Footprint","value":"LQFP-48"}|',
        '{"type":"ATTR","ticket":25,"id":"a5"}||{"parentId":"e1","key":"Supplier Part","value":"C8734"}|',
        '{"type":"ATTR","ticket":26,"id":"a6"}||{"parentId":"e1","key":"JLCPCB Part Class","value":"Extended Part"}|',
        # 高 ticket 覆盖低 ticket 测试（以及 ={Value} 求值）
        '{"type":"COMPONENT","ticket":30,"id":"e2"}||{"x":200,"y":100}|',
        '{"type":"ATTR","ticket":31,"id":"b1"}||{"parentId":"e2","key":"Designator","value":"R1"}|',
        '{"type":"ATTR","ticket":32,"id":"b2"}||{"parentId":"e2","key":"Name","value":"={Value}"}|',
        '{"type":"ATTR","ticket":33,"id":"b3"}||{"parentId":"e2","key":"Value","value":"1k"}|',
        '{"type":"ATTR","ticket":40,"id":"b3"}||{"parentId":"e2","key":"Value","value":"5.1k"}|',
        '{"type":"ATTR","ticket":35,"id":"b3"}||{"parentId":"e2","key":"Value","value":"10k_stale"}|',
        # 被 ||"" 删除的元件
        '{"type":"COMPONENT","ticket":50,"id":"e_del"}||{"designator":"R99","name":"TEMP_RES"}|',
        '{"type":"COMPONENT","ticket":51,"id":"e_del"}||""|',
        # 电源网络标志（应进入 ports，不计入 BOM 器件）
        '{"type":"COMPONENT","ticket":60,"id":"pwr1"}||{"attrs":{"DeviceName":null}}|',
        '{"type":"ATTR","ticket":61,"id":"p_a1"}||{"parentId":"pwr1","key":"Name","value":"3V3"}|',
        '{"type":"ATTR","ticket":62,"id":"p_a2"}||{"parentId":"pwr1","key":"Global Net Name","value":"3V3"}|',
        # 导线与挂载 NET 属性（真实格式，字符串内包含 || 也不应误切分）
        '{"type":"WIRE","ticket":70,"id":"w1"}||{"zIndex":99}|',
        '{"type":"ATTR","ticket":71,"id":"w_a1"}||{"parentId":"w1","key":"NET","value":"LED_PIN"}|',
        '{"type":"WIRE","ticket":72,"id":"w2"}||{"zIndex":99}|',
        '{"type":"ATTR","ticket":73,"id":"w_a2"}||{"parentId":"w2","key":"NET","value":"UART1_TX"}|',
        '{"type":"ATTR","ticket":74,"id":"stub2"}|||',
    ]
    if broken_lines:
        page_lines.extend(broken_lines)

    (sch_dir / "Sheet1.esch2").write_text("\n".join(page_lines) + "\n", encoding="utf-8")

    if include_deleted_page:
        deleted_lines = [
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE"}|',
            '{"type":"META","ticket":2,"id":"META"}||{"title":"ObsoleteSheet"}|',
            '{"type":"DELETE_DOC","ticket":99,"id":"DELETE_DOC"}||""|',
        ]
        (sch_dir / "ObsoleteSheet.esch2").write_text("\n".join(deleted_lines) + "\n", encoding="utf-8")

    pcb_dir = root / "pcb"
    pcb_dir.mkdir(parents=True, exist_ok=True)
    (pcb_dir / "MainPCB.epcb2").write_text(
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB"}|\n{"type":"META","ticket":2,"id":"META"}||{"title":"MainPCB"}|\n',
        encoding="utf-8",
    )
    return root


class TestEprj3Parser(unittest.TestCase):
    def test_epru_truncated_row_reaches_parse_warnings(self):
        from pinbridge_eda.topology_engine import analyze_project

        page = (
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"p"}|\n'
            '{"type":"META","ticket":2,"id":"META"}||{"title":"P1","schematic":"s"}|\n'
            '{"type":"COMPONENT","ticket":3,"id":"r"}||{"x":0,"y":0}|\n'
            '{"type":"ATTR","ticket":4,"id":"a"}||{"parentId":"r","key":"Designator","value":"R1"}|\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.epru"
            path.write_text(page, encoding="utf-8")
            self.assertFalse(analyze_project(path)["parse_warnings"])
            path.write_text(page + '{"type":"WIRE"', encoding="utf-8")
            self.assertTrue(analyze_project(path)["parse_warnings"])

    def test_nc_attribute_false_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "page.esch2"
            for value in (0, 0.0, False, "no", "False", "0", True, 1, "yes", ""):
                with self.subTest(value=value):
                    path.write_text(
                        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE"}|\n'
                        '{"type":"ATTR","ticket":2,"id":"a"}||'
                        + json.dumps(dict(parentId="u1", key="NO_CONNECT", value=value, x=1, y=2)) + "|\n",
                        encoding="utf-8",
                    )
                    self.assertEqual(bool(parse_log_document(path).no_connect_nodes), value in (True, "yes", ""))

    def test_pcb_footprint_dependencies(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.epru"
            fp = "1122334455667788"
            for attrs, expected in [({"footprintUuid": fp}, True), ({"attrs": {"Footprint": fp}}, True),
                                    ({"footprintUuid": ""}, False), ({"footprintUuid": 123}, False)]:
                with self.subTest(attrs=attrs):
                    data = self._build_synthetic_epru_text().replace('{"x":10,"y":10}', json.dumps(attrs))
                    path.write_text(data, encoding="utf-8")
                    with epro2_loader.open_epro2_as_eprj3_dir(path) as root:
                        pcb = next((root / "pcb").glob("*.epcb2")).read_text(encoding="utf-8")
                        self.assertEqual('"docType":"FOOTPRINT"' in pcb, expected)

    def test_normal_project_and_official_container_semantics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir = _write_clean_project(Path(tmp))
            result = parse_eprj3_project(proj_dir)

            # 合法 ||| 空占位行绝不能产生误报警
            self.assertEqual(result["warnings"], [])
            self.assertEqual(result["project_meta"]["name"], "DemoBoard")
            self.assertEqual(len(result["schematics"]), 1)
            self.assertEqual(len(result["pcbs"]), 1)

            sch = result["schematics"][0]
            self.assertEqual(sch["doc_type"], "SCH_PAGE")
            # 内嵌 DEVICE 的 META 不能覆盖主 SCH_PAGE 的 title
            self.assertEqual(sch["title"], "Sheet1")
            self.assertEqual(sch["embedded_doc_count"], 1)
            self.assertEqual(sch["wire_count"], 2)
            self.assertEqual(sch["net_labels"], ["LED_PIN", "UART1_TX"])
            self.assertEqual(sch["ports"], ["3V3"])

            comps = {c["id"]: c for c in sch["components"]}
            # 图框 frame1、电源符号 pwr1、已删除 e_del 均不应在真实器件列表中
            self.assertEqual(set(comps.keys()), {"e1", "e2"})
            self.assertEqual(comps["e1"]["designator"], "U1")
            self.assertEqual(comps["e1"]["name"], "STM32F103C8T6")
            self.assertEqual(comps["e1"]["footprint"], "LQFP-48")
            self.assertEqual(comps["e1"]["lcsc_id"], "C8734")
            self.assertEqual(comps["e1"]["part_class"], "Extended Part")
            # e2 必须保留最高 ticket=40 的 Value=5.1k，不被乱序的 ticket=35 覆盖
            self.assertEqual(comps["e2"]["name"], "5.1k")

    def test_broken_lines_and_delete_doc_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir = _write_clean_project(
                Path(tmp),
                broken_lines=[
                    "NOT_A_VALID_LINE_WITHOUT_DELIMITER",
                    '{"type":"COMPONENT","ticket":90,"id":"e_bad"}||{broken_json|',
                ],
                include_deleted_page=True,
            )
            result = parse_eprj3_project(proj_dir)

            self.assertEqual(len(result["schematics"]), 1)
            self.assertEqual(len(result["warnings"]), 2)
            self.assertIn("缺少 '||' 分隔符", result["warnings"][0]["message"])
            self.assertIn("内层载荷 JSON 解析失败", result["warnings"][1]["message"])

    def test_missing_project_dir_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            parse_eprj3_project("C:/path/definitely/does_not_exist_12345")

    def test_parse_single_log_document_with_resurrection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            doc_path = Path(tmp) / "resurrect.esch2"
            doc_path.write_text(
                "\n".join(
                    [
                        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE"}|',
                        '{"type":"COMPONENT","ticket":2,"id":"c1"}||{"designator":"R1"}|',
                        '{"type":"COMPONENT","ticket":3,"id":"c1"}||""|',
                        '{"type":"COMPONENT","ticket":4,"id":"c1"}||{"designator":"R1_NEW"}|',
                    ]
                ),
                encoding="utf-8",
            )
            parsed = parse_log_document(doc_path)
            self.assertEqual(len(parsed.components), 1)
            self.assertEqual(parsed.components[0].designator, "R1_NEW")

    def test_orphan_index_outputs_diagnostic_and_real_checklist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "LonelyIndex"
            root.mkdir(parents=True, exist_ok=True)
            idx = root / "LonelyIndex.eprj3"
            idx.write_text(json.dumps({"name": "LonelyIndex", "format": "folder"}), encoding="utf-8")

            result = parse_eprj3_project(idx)
            self.assertTrue(result["project_health"]["is_orphan_index"])
            self.assertEqual(result["project_health"]["status"], "incomplete")
            self.assertTrue(any(w.get("code") == "ORPHAN_INDEX_FILE" for w in result["warnings"]))

            labels = [item["label"] for item in result["file_checklist"]]
            self.assertIn("LonelyIndex.eprj3", labels)
            self.assertIn("sch/", labels)
            self.assertIn("sch/*/*.esch2", labels)
            self.assertNotIn("SHEET/", labels)
            self.assertNotIn("PCB/", labels)

    def test_subdir_auto_resolves_to_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir = _write_clean_project(Path(tmp))
            res_sub = parse_eprj3_project(proj_dir / "sch" / "MainSch")
            self.assertTrue(res_sub["resolved_from_subdir"])
            self.assertEqual(res_sub["project_root"], str(proj_dir))
            self.assertEqual(len(res_sub["schematics"]), 1)
            self.assertEqual(res_sub["warnings"], [])

    def test_multi_project_parent_dir_raises_friendly_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d1 = root / "01_board_a"
            d2 = root / "nested" / "02_board_b"
            d1.mkdir(parents=True, exist_ok=True)
            d2.mkdir(parents=True, exist_ok=True)
            p1 = _write_clean_project(d1)
            p2 = _write_clean_project(d2)
            (p1 / "DemoBoard.eprj3").write_text(json.dumps({"name": "BoardA"}), encoding="utf-8")
            (p2 / "DemoBoard.eprj3").write_text(json.dumps({"name": "BoardB"}), encoding="utf-8")

            found = discover_child_projects(root)
            self.assertEqual(len(found), 2)
            self.assertEqual([item["name"] for item in found], ["BoardA", "BoardB"])

            with self.assertRaises(MultiProjectParentError) as ctx:
                parse_eprj3_project(root)
            err = ctx.exception
            self.assertEqual(len(err.discovered_projects), 2)
            self.assertIn("01_board_a", str(err))
            self.assertIn("02_board_b", str(err))

            # 孤立 .eprj3 文件仍走原有缺原理图诊断，不被误判为多工程父目录
            lonely_dir = root / "lonely_single"
            lonely_dir.mkdir(parents=True, exist_ok=True)
            lonely_idx = lonely_dir / "Lonely.eprj3"
            lonely_idx.write_text(json.dumps({"name": "Lonely"}), encoding="utf-8")
            lonely_res = parse_eprj3_project(lonely_idx)
            self.assertTrue(lonely_res["project_health"]["is_orphan_index"])

    def test_embedded_device_and_footprint_backfill_when_component_attrs_are_null(self) -> None:
        """验证 V4.1.117+ 前置 DEVICE/FOOTPRINT 子文档元数据可无损回填至器件。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "v4_device_meta_board"
            (root / "sch" / "MainSch").mkdir(parents=True, exist_ok=True)
            (root / "DemoV4.eprj3").write_text(json.dumps({"name": "DemoV4", "format": "folder"}), encoding="utf-8")
            fp_uuid = "102823d33ac2af66"
            dev_uuid = "afcfbf03331f7373"
            sym_uuid = "12f54c0ee5dfa338"
            lines = [
                f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"FOOTPRINT","uuid":"{fp_uuid}"}}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"QFN-104(10x10)"}|',
                '{"type":"PAD","ticket":3,"id":"p1"}||{"padNum":"1"}|',
                f'{{"type":"DOCHEAD","ticket":4}}||{{"docType":"SYMBOL","uuid":"{sym_uuid}"}}|',
                '{"type":"META","ticket":5,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":6,"id":"sp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":7,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":8,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"GPIO1"}|',
                f'{{"type":"DOCHEAD","ticket":9}}||{{"docType":"DEVICE","uuid":"{dev_uuid}"}}|',
                f'{{"type":"META","ticket":10,"id":"META"}}||{{"title":"ESP32-P4NRW32X","attributes":{{"Symbol":"{sym_uuid}","Footprint":"{fp_uuid}","Name":"={{Manufacturer Part}}","Manufacturer Part":"ESP32-P4NRW32X","Supplier Part":"C54540373","Supplier Footprint":"QFN-104(10x10)","JLCPCB Part Class":"Extended Part"}}}}|',
                '{"type":"DOCHEAD","ticket":20}||{"docType":"SCH_PAGE","uuid":"page_1"}|',
                '{"type":"META","ticket":21,"id":"META"}||{"title":"MCU"}|',
                '{"type":"COMPONENT","ticket":22,"id":"e37"}||{"x":100,"y":-100,"rotation":270,"isMirror":false}|',
                '{"type":"ATTR","ticket":23,"id":"a1"}||{"parentId":"e37","key":"Designator","value":"U1"}|',
                f'{{"type":"ATTR","ticket":24,"id":"a2"}}||{{"parentId":"e37","key":"Device","value":"{dev_uuid}"}}|',
                f'{{"type":"ATTR","ticket":25,"id":"a3"}}||{{"parentId":"e37","key":"Symbol","value":"{sym_uuid}"}}|',
                '{"type":"ATTR","ticket":26,"id":"a4"}||{"parentId":"e37","key":"Footprint","value":null}|',
            ]
            (root / "sch" / "MainSch" / "MCU.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            parsed = parse_eprj3_project(root)
            comps = parsed["schematics"][0]["components"]
            self.assertEqual(len(comps), 1)
            u1 = comps[0]
            self.assertEqual(u1["designator"], "U1")
            self.assertEqual(u1["name"], "ESP32-P4NRW32X")
            self.assertEqual(u1["footprint"], "QFN-104(10x10)")
            self.assertEqual(u1["lcsc_id"], "C54540373")
            self.assertEqual(u1["part_class"], "Extended Part")
            self.assertEqual(u1["y_axis_direction"], "down")

    def test_board_binding_filters_unbound_empty_sheets_and_keeps_legacy_fallback(self) -> None:
        """验证有 board 绑定时过滤未绑定空页/空板，无 board 绑定时回退原逻辑。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "multi_board_filter"
            (root / "sch" / "MainSch").mkdir(parents=True, exist_ok=True)
            (root / "sch" / "EmptyUnbound").mkdir(parents=True, exist_ok=True)
            (root / "pcb").mkdir(parents=True, exist_ok=True)

            index_with_board = {
                "name": "BoundFilter",
                "format": "folder",
                "profile": {
                    "boards": {"b1": {"uuid": "b1", "title": "Board1_1"}},
                    "schematics": {
                        "s1": {"uuid": "s1", "name": "MainSch", "board": "b1"},
                        "s2": {"uuid": "s2", "name": "EmptyUnbound", "board": ""},
                    },
                    "pcbs": {
                        "p1": {"uuid": "p1", "title": "MainPCB", "board": "b1"},
                        "p2": {"uuid": "p2", "title": "EmptyPCB", "board": ""},
                    },
                },
            }
            (root / "BoundFilter.eprj3").write_text(json.dumps(index_with_board), encoding="utf-8")

            main_sch = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"pg1"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"01_Main"}|',
                '{"type":"COMPONENT","ticket":3,"id":"e1"}||{"x":10,"y":10}|',
                '{"type":"ATTR","ticket":4,"id":"a1"}||{"parentId":"e1","key":"Designator","value":"R1"}|',
            ]
            empty_sch = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"pg2"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"P1"}|',
            ]
            (root / "sch" / "MainSch" / "01_Main.esch2").write_text("\n".join(main_sch) + "\n", encoding="utf-8")
            (root / "sch" / "EmptyUnbound" / "P1.esch2").write_text("\n".join(empty_sch) + "\n", encoding="utf-8")

            main_pcb = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"p1"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"MainPCB"}|',
                '{"type":"COMPONENT","ticket":3,"id":"c1"}||{"x":1,"y":1}|',
                '{"type":"ATTR","ticket":4,"id":"a1"}||{"parentId":"c1","key":"Designator","value":"R1"}|',
            ]
            empty_pcb = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"p2"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"EmptyPCB"}|',
            ]
            (root / "pcb" / "MainPCB.epcb2").write_text("\n".join(main_pcb) + "\n", encoding="utf-8")
            (root / "pcb" / "EmptyPCB.epcb2").write_text("\n".join(empty_pcb) + "\n", encoding="utf-8")

            res = parse_eprj3_project(root)
            self.assertEqual(len(res["schematics"]), 1)
            self.assertEqual(res["schematics"][0]["title"], "01_Main")
            self.assertEqual(len(res["pcbs"]), 1)
            self.assertEqual(res["pcbs"][0]["title"], "MainPCB")

            profile = index_with_board["profile"]
            profile["boards"]["b2"] = {"title": "NoPCB", "zIndex": 0}
            profile["schematics"]["s2"]["board"] = "b2"
            (root / "sch" / "EmptyUnbound" / "P1.esch2").write_text("\n".join(main_sch), encoding="utf-8")
            (root / "BoundFilter.eprj3").write_text(json.dumps(index_with_board), encoding="utf-8")
            for board in (None, "NoPCB"):
                selected = parse_eprj3_project(root, board=board)
                self.assertEqual(selected["selected_board"], "NoPCB")
                self.assertEqual(selected["pcbs"], [])
            self.assertEqual(len(parse_eprj3_project(root, board="b1")["pcbs"]), 1)

            # 无 profile.boards 时安全回退保留全部文件
            (root / "BoundFilter.eprj3").write_text(json.dumps({"name": "BoundFilter", "format": "folder"}), encoding="utf-8")
            fallback_res = parse_eprj3_project(root)
            self.assertEqual(len(fallback_res["schematics"]), 2)
            self.assertEqual(len(fallback_res["pcbs"]), 2)

    def _build_synthetic_epru_text(self, proj_title: str = "SynthEpro2") -> str:
        fp_uuid = "1122334455667788"
        sym_mcu_uuid = "aa11223344556677"
        sym_res_uuid = "bb11223344556677"
        dev_mcu_uuid = "cc11223344556677"
        dev_res_uuid = "dd11223344556677"
        lines = [
            '{"type":"DOCHEAD","ticket":1}||{"docType":"CONFIG","uuid":"cfg1","user":{"uuid":"usr1"}}|',
            '{"type":"META","ticket":2,"id":"META"}||{"defaultSheet":"page1"}|',
            '{"type":"UNIVERSAL","ticket":3,"id":"UNIVERSAL"}||{"unit":"mil"}|',
            '{"type":"DOCHEAD","ticket":1}||{"docType":"BOARD","uuid":"brd1"}|',
            '{"type":"META","ticket":2,"id":"META"}||{"title":"Board1_1","zIndex":1}|',
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH","uuid":"sch1"}|',
            '{"type":"META","ticket":2,"id":"META"}||{"title":"MainSch","board":"brd1"}|',
            f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"FOOTPRINT","uuid":"{fp_uuid}"}}|',
            '{"type":"META","ticket":2,"id":"META"}||{"title":"LQFP-48"}|',
            '{"type":"PAD","ticket":3,"id":"pad1"}||{"padNum":"1"}|',
            f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"SYMBOL","uuid":"{sym_mcu_uuid}"}}|',
            '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            '{"type":"CANVAS","ticket":3,"id":"CANVAS"}||{"yAxisDirection":"up"}|',
            '{"type":"PIN","ticket":4,"id":"mp1"}||{"x":20,"y":0}|',
            '{"type":"ATTR","ticket":5,"id":"ma1"}||{"parentId":"mp1","key":"Pin Number","value":"10"}|',
            '{"type":"ATTR","ticket":6,"id":"ma2"}||{"parentId":"mp1","key":"Pin Name","value":"PA0"}|',
            '{"type":"PIN","ticket":7,"id":"mp2"}||{"x":-20,"y":0}|',
            '{"type":"ATTR","ticket":8,"id":"ma3"}||{"parentId":"mp2","key":"Pin Number","value":"24"}|',
            '{"type":"ATTR","ticket":9,"id":"ma4"}||{"parentId":"mp2","key":"Pin Name","value":"VDD"}|',
            '{"type":"PIN","ticket":10,"id":"mp3"}||{"x":-20,"y":-10}|',
            '{"type":"ATTR","ticket":11,"id":"ma5"}||{"parentId":"mp3","key":"Pin Number","value":"23"}|',
            '{"type":"ATTR","ticket":12,"id":"ma6"}||{"parentId":"mp3","key":"Pin Name","value":"VSS"}|',
            '{"type":"PIN","ticket":13,"id":"mp4"}||{"x":20,"y":-10}|',
            '{"type":"ATTR","ticket":14,"id":"ma7"}||{"parentId":"mp4","key":"Pin Number","value":"11"}|',
            '{"type":"ATTR","ticket":15,"id":"ma8"}||{"parentId":"mp4","key":"Pin Name","value":"PA1"}|',
            '{"type":"PIN","ticket":16,"id":"mp5"}||{"x":20,"y":-20}|',
            '{"type":"ATTR","ticket":17,"id":"ma9"}||{"parentId":"mp5","key":"Pin Number","value":"12"}|',
            '{"type":"ATTR","ticket":18,"id":"ma10"}||{"parentId":"mp5","key":"Pin Name","value":"PA2"}|',
            '{"type":"PIN","ticket":19,"id":"mp6"}||{"x":20,"y":-30}|',
            '{"type":"ATTR","ticket":20,"id":"ma11"}||{"parentId":"mp6","key":"Pin Number","value":"13"}|',
            '{"type":"ATTR","ticket":21,"id":"ma12"}||{"parentId":"mp6","key":"Pin Name","value":"PA3"}|',
            '{"type":"PIN","ticket":22,"id":"mp7"}||{"x":20,"y":-40}|',
            '{"type":"ATTR","ticket":23,"id":"ma13"}||{"parentId":"mp7","key":"Pin Number","value":"14"}|',
            '{"type":"ATTR","ticket":24,"id":"ma14"}||{"parentId":"mp7","key":"Pin Name","value":"PA4"}|',
            '{"type":"PIN","ticket":25,"id":"mp8"}||{"x":20,"y":-50}|',
            '{"type":"ATTR","ticket":26,"id":"ma15"}||{"parentId":"mp8","key":"Pin Number","value":"15"}|',
            '{"type":"ATTR","ticket":27,"id":"ma16"}||{"parentId":"mp8","key":"Pin Name","value":"PA5"}|',
            f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"SYMBOL","uuid":"{sym_res_uuid}"}}|',
            '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            '{"type":"CANVAS","ticket":3,"id":"CANVAS"}||{"yAxisDirection":"up"}|',
            '{"type":"PIN","ticket":4,"id":"rp1"}||{"x":-10,"y":0}|',
            '{"type":"ATTR","ticket":5,"id":"ra1"}||{"parentId":"rp1","key":"Pin Number","value":"1"}|',
            '{"type":"ATTR","ticket":6,"id":"ra2"}||{"parentId":"rp1","key":"Pin Name","value":"1"}|',
            f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"DEVICE","uuid":"{dev_mcu_uuid}"}}|',
            f'{{"type":"META","ticket":2,"id":"META"}}||{{"title":"STM32F103C8T6","attributes":{{"Symbol":"{sym_mcu_uuid}","Footprint":"{fp_uuid}","Name":"={{Manufacturer Part}}","Manufacturer Part":"STM32F103C8T6","Supplier Part":"C8734","JLCPCB Part Class":"Extended Part"}}}}|',
            f'{{"type":"DOCHEAD","ticket":1}}||{{"docType":"DEVICE","uuid":"{dev_res_uuid}"}}|',
            f'{{"type":"META","ticket":2,"id":"META"}}||{{"title":"R_1K","attributes":{{"Symbol":"{sym_res_uuid}","Name":"1k","Supplier Footprint":"0603","Supplier Part":"C21190","JLCPCB Part Class":"Basic Part"}}}}|',
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"page1"}|',
            '{"type":"META","ticket":2,"id":"META"}||{"title":"P1","schematic":"sch1"}|',
            '{"type":"CANVAS","ticket":3,"id":"CANVAS"}||{"yAxisDirection":"up"}|',
            '{"type":"COMPONENT","ticket":4,"id":"u1"}||{"x":100,"y":100}|',
            '{"type":"ATTR","ticket":5,"id":"ua1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
            f'{{"type":"ATTR","ticket":6,"id":"ua2"}}||{{"parentId":"u1","key":"Device","value":"{dev_mcu_uuid}"}}|',
            f'{{"type":"ATTR","ticket":7,"id":"ua3"}}||{{"parentId":"u1","key":"Symbol","value":"{sym_mcu_uuid}"}}|',
            '{"type":"COMPONENT","ticket":8,"id":"r1"}||{"x":200,"y":100}|',
            '{"type":"ATTR","ticket":9,"id":"ra11"}||{"parentId":"r1","key":"Designator","value":"R1"}|',
            f'{{"type":"ATTR","ticket":10,"id":"ra12"}}||{{"parentId":"r1","key":"Device","value":"{dev_res_uuid}"}}|',
            f'{{"type":"ATTR","ticket":11,"id":"ra13"}}||{{"parentId":"r1","key":"Symbol","value":"{sym_res_uuid}"}}|',
            '{"type":"WIRE","ticket":12,"id":"w1"}||{"zIndex":1}|',
            '{"type":"LINE","ticket":13,"id":"l1"}||{"startX":120,"startY":100,"endX":190,"endY":100,"lineGroup":"w1"}|',
            '{"type":"ATTR","ticket":14,"id":"wa1"}||{"parentId":"w1","key":"NET","value":"LED_STATUS"}|',
            '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"pcb1"}|',
            '{"type":"META","ticket":2,"id":"META"}||{"title":"MainPCB","board":"brd1"}|',
            '{"type":"LAYER","ticket":3,"id":"1"}||{"id":1,"name":"TopLayer"}|',
            '{"type":"LAYER","ticket":4,"id":"2"}||{"id":2,"name":"BottomLayer"}|',
            '{"type":"COMPONENT","ticket":5,"id":"pc1"}||{"x":10,"y":10}|',
            '{"type":"ATTR","ticket":6,"id":"pa1"}||{"parentId":"pc1","key":"Designator","value":"U1"}|',
            '{"type":"PAD_NET","ticket":7,"id":"pn1"}||{"componentId":"pc1","pad":"10","net":"LED_STATUS"}|',
        ]
        return "\n".join(lines) + "\n"

    def test_epro2_and_epru_parse_and_temp_cleanup(self) -> None:
        epru_text = self._build_synthetic_epru_text("SynthEpro2")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            epro2_file = work / "SynthEpro2.epro2"
            with zipfile.ZipFile(epro2_file, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("project2.json", json.dumps({"title": "SynthEpro2", "introduction": "demo"}))
                zf.writestr("SynthEpro2.epru", epru_text)

            before_dirs = set(Path(tempfile.gettempdir()).glob("pinbridge_epro2_*"))
            parsed = parse_eprj3_project(epro2_file)
            after_dirs = set(Path(tempfile.gettempdir()).glob("pinbridge_epro2_*"))

            self.assertEqual(before_dirs, after_dirs, "解包临时目录必须在解析完成后彻底清理")
            self.assertEqual(parsed.get("source_format"), "epro2")
            self.assertEqual(parsed["project_root"], str(epro2_file))
            self.assertEqual(parsed["project_meta"]["name"], "SynthEpro2")
            self.assertEqual(parsed["warnings"], [])
            self.assertEqual(len(parsed["schematics"]), 1)
            self.assertEqual(len(parsed["pcbs"]), 1)
            self.assertEqual(len(parsed["schematics"][0]["components"]), 2)
            self.assertNotIn("pinbridge_epro2_", json.dumps(parsed, ensure_ascii=False))
            self.assertEqual(sorted(p.name for p in work.iterdir()), ["SynthEpro2.epro2"])

            # 直读 .epru 文本流
            epru_file = work / "SynthEpro2.epru"
            epru_file.write_text(epru_text, encoding="utf-8")
            parsed_epru = parse_eprj3_project(epru_file)
            self.assertEqual(parsed_epru.get("source_format"), "epru")
            self.assertEqual(len(parsed_epru["schematics"][0]["components"]), 2)

    def test_epro2_security_and_error_guards(self) -> None:
        epru_text = self._build_synthetic_epru_text()
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)

            # 1. Zip Slip 路径穿越拦截
            zip_slip = work / "slip.epro2"
            with zipfile.ZipFile(zip_slip, "w") as zf:
                zf.writestr("../evil.epru", epru_text)
            with self.assertRaises(Epro2FormatError) as ctx_slip:
                parse_eprj3_project(zip_slip)
            self.assertEqual(ctx_slip.exception.code, "EPRO2_ZIP_SLIP")

            # 2. 密码加密包拦截（在 ZIP Local/Central 头设置加密标记 bit 0）
            encrypted_zip = work / "encrypted.epro2"
            with zipfile.ZipFile(encrypted_zip, "w") as zf:
                zf.writestr("board.epru", epru_text)
            raw_zip = bytearray(encrypted_zip.read_bytes())
            for sig, flag_off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
                pos = 0
                while True:
                    hit = raw_zip.find(sig, pos)
                    if hit == -1:
                        break
                    raw_zip[hit + flag_off] |= 0x01
                    pos = hit + 4
            encrypted_zip.write_bytes(bytes(raw_zip))
            with self.assertRaises(Epro2FormatError) as ctx_enc:
                parse_eprj3_project(encrypted_zip)
            self.assertEqual(ctx_enc.exception.code, "EPRO2_ENCRYPTED")

            # 3. 损坏格式拦截
            corrupted = work / "broken.epro2"
            corrupted.write_bytes(b"NOT_A_ZIP_ARCHIVE_CONTENT")
            with self.assertRaises(Epro2FormatError) as ctx_bad:
                parse_eprj3_project(corrupted)
            self.assertEqual(ctx_bad.exception.code, "EPRO2_CORRUPTED")

            # 4. 缺失 .epru 拦截
            missing_epru = work / "empty.epro2"
            with zipfile.ZipFile(missing_epru, "w") as zf:
                zf.writestr("project2.json", "{}")
            with self.assertRaises(Epro2FormatError) as ctx_miss:
                parse_eprj3_project(missing_epru)
            self.assertEqual(ctx_miss.exception.code, "EPRO2_MISSING_EPRU")

            # 5. 超大文件体积拦截
            big_zip = work / "huge.epro2"
            with zipfile.ZipFile(big_zip, "w") as zf:
                zf.writestr("huge.epru", epru_text)
            with patch.object(epro2_loader, "MAX_EPRO2_SINGLE_FILE_BYTES", 32):
                with self.assertRaises(Epro2FormatError) as ctx_big:
                    parse_eprj3_project(big_zip)
                self.assertEqual(ctx_big.exception.code, "EPRO2_TOO_LARGE")

    def test_legacy_epro_rejected_and_uuid32_footprint_resolved(self) -> None:
        """验证旧版 .epro 文件显式返回 LEGACY_EPRO_UNSUPPORTED，且 32 位 hex UUID 封装名可从 FOOTPRINT 回填。"""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            legacy_file = work / "legacy_v2.epro"
            legacy_file.write_bytes(b"PK\x03\x04dummy")
            with self.assertRaises(Epro2FormatError) as ctx_leg:
                parse_eprj3_project(legacy_file)
            self.assertEqual(ctx_leg.exception.code, "LEGACY_EPRO_UNSUPPORTED")
            self.assertIn(".epro2", str(ctx_leg.exception))

            proj = work / "uuid32_proj"
            (proj / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (proj / "Uuid32.eprj3").write_text(json.dumps({"name": "Uuid32"}), encoding="utf-8")
            fp32 = "9585d853cf5e41308dac5cdc93dc3094"
            sch_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","uuid":"' + fp32 + '"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"QFN-48_L7.0-W7.0-P0.5"}|',
                '{"type":"DOCHEAD","ticket":10}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":11,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":12,"id":"c1"}||{"x":100,"y":100}|',
                '{"type":"ATTR","ticket":13,"id":"a1"}||{"parentId":"c1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":14,"id":"a2"}||{"parentId":"c1","key":"Name","value":"R7FA6E2BB3CNE#BA0"}|',
                '{"type":"ATTR","ticket":15,"id":"a3"}||{"parentId":"c1","key":"Footprint","value":"' + fp32 + '"}|',
            ]
            (proj / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")
            parsed = parse_eprj3_project(proj)
            comp = parsed["schematics"][0]["components"][0]
            self.assertEqual(comp["footprint"], "QFN-48_L7.0-W7.0-P0.5")

    def test_power_port_symbol_fallback_without_global_net_name(self) -> None:
        """验证缺少 Global Net Name 的 docType:18/19 电源网络符回退入 net_flag_nodes 且不报缺封装。"""
        from pinbridge_eda.topology_engine import analyze_project

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "legacy_power_flag"
            (proj / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (proj / "LegacyPower.eprj3").write_text(json.dumps({"name": "LegacyPower"}), encoding="utf-8")

            sch_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_gnd18"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":18}|',
                '{"type":"DOCHEAD","ticket":3}||{"docType":"SYMBOL","uuid":"sym_port19"}|',
                '{"type":"META","ticket":4,"id":"META"}||{"docType":19}|',
                '{"type":"DOCHEAD","ticket":5}||{"docType":"DEVICE","uuid":"dev_port19"}|',
                '{"type":"META","ticket":6,"id":"META"}||{"title":"Ground-GND","attributes":{}}|',
                '{"type":"DOCHEAD","ticket":10}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":11,"id":"META"}||{"title":"P1"}|',
                # 场景 1: docType=18 无 Global Net Name，仅 Name="GND"
                '{"type":"COMPONENT","ticket":12,"id":"pf1"}||{"x":100,"y":200}|',
                '{"type":"ATTR","ticket":13,"id":"a1"}||{"parentId":"pf1","key":"Symbol","value":"sym_gnd18"}|',
                '{"type":"ATTR","ticket":14,"id":"a2"}||{"parentId":"pf1","key":"Name","value":"GND"}|',
                # 场景 2: docType=19 无 Name，回退到 DEVICE.title="Ground-GND"
                '{"type":"COMPONENT","ticket":15,"id":"pf2"}||{"x":200,"y":200}|',
                '{"type":"ATTR","ticket":16,"id":"a3"}||{"parentId":"pf2","key":"Symbol","value":"sym_port19"}|',
                '{"type":"ATTR","ticket":17,"id":"a4"}||{"parentId":"pf2","key":"Device","value":"dev_port19"}|',
            ]
            (proj / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")

            parsed = parse_eprj3_project(proj)
            sch = parsed["schematics"][0]
            self.assertEqual(sch["components"], [])
            flags = {(f["id"], f["net"]) for f in sch["net_flag_nodes"]}
            self.assertEqual(flags, {("pf1", "GND"), ("pf2", "Ground-GND")})

            res = analyze_project(proj, include_layout_preview=False)
            self.assertEqual(res["component_count"], 0)
            codes = {i["code"] for i in res["diagnostics"]["issues"]}
            self.assertNotIn("MISSING_FOOTPRINT", codes)

    def test_rf_band_value_falls_back_to_manufacturer_part_without_affecting_crystals(self) -> None:
        """验证无线频段 Value 展开后回退真实芯片型号，且普通晶振 MHz 参数不受影响。"""
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "rf_band_fallback"
            (proj / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (proj / "RfFallback.eprj3").write_text(json.dumps({"name": "RfFallback"}), encoding="utf-8")

            sch_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"P1"}|',
                # U1: Name="={Value}" -> "2.4GHz"，应回退至 Manufacturer Part
                '{"type":"COMPONENT","ticket":10,"id":"c1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":11,"id":"c1a1"}||{"parentId":"c1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":12,"id":"c1a2"}||{"parentId":"c1","key":"Name","value":"={Value}"}|',
                '{"type":"ATTR","ticket":13,"id":"c1a3"}||{"parentId":"c1","key":"Value","value":"2.4GHz"}|',
                '{"type":"ATTR","ticket":14,"id":"c1a4"}||{"parentId":"c1","key":"Manufacturer Part","value":"ESP32-S3-MOD-DEMO"}|',
                # U2: Value="5GHz" 无 Manufacturer Part 时回退至 DeviceName
                '{"type":"COMPONENT","ticket":20,"id":"c2"}||{"x":100,"y":0}|',
                '{"type":"ATTR","ticket":21,"id":"c2a1"}||{"parentId":"c2","key":"Designator","value":"U2"}|',
                '{"type":"ATTR","ticket":22,"id":"c2a2"}||{"parentId":"c2","key":"Name","value":"={Value}"}|',
                '{"type":"ATTR","ticket":23,"id":"c2a3"}||{"parentId":"c2","key":"Value","value":"5GHz"}|',
                '{"type":"ATTR","ticket":24,"id":"c2a4"}||{"parentId":"c2","key":"DeviceName","value":"{\\"name\\":\\"RF-DEMO-5G\\"}"}|',
                # U3: Value="2.4G" 无更佳型号候选时保留原值
                '{"type":"COMPONENT","ticket":30,"id":"c3"}||{"x":200,"y":0}|',
                '{"type":"ATTR","ticket":31,"id":"c3a1"}||{"parentId":"c3","key":"Designator","value":"U3"}|',
                '{"type":"ATTR","ticket":32,"id":"c3a2"}||{"parentId":"c3","key":"Name","value":"={Value}"}|',
                '{"type":"ATTR","ticket":33,"id":"c3a3"}||{"parentId":"c3","key":"Value","value":"2.4G"}|',
                # Y1: 晶振 Value="8MHz"，不应被当作频段替换
                '{"type":"COMPONENT","ticket":40,"id":"c4"}||{"x":300,"y":0}|',
                '{"type":"ATTR","ticket":41,"id":"c4a1"}||{"parentId":"c4","key":"Designator","value":"Y1"}|',
                '{"type":"ATTR","ticket":42,"id":"c4a2"}||{"parentId":"c4","key":"Name","value":"={Value}"}|',
                '{"type":"ATTR","ticket":43,"id":"c4a3"}||{"parentId":"c4","key":"Value","value":"8MHz"}|',
                '{"type":"ATTR","ticket":44,"id":"c4a4"}||{"parentId":"c4","key":"Manufacturer Part","value":"X32258MSB4SI"}|',
            ]
            (proj / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")

            parsed = parse_eprj3_project(proj)
            by_des = {c["designator"]: c["name"] for c in parsed["schematics"][0]["components"]}
            self.assertEqual(by_des["U1"], "ESP32-S3-MOD-DEMO")
            self.assertEqual(by_des["U2"], "RF-DEMO-5G")
            self.assertEqual(by_des["U3"], "2.4G")
            self.assertEqual(by_des["Y1"], "8MHz")

    def test_json_footprint_name_parsed_and_numeric_footprint_preserved(self) -> None:
        """验证 JSON 格式 FootprintName 可提取可读封装名，且纯数字封装 1206/2512 不被清空。"""
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "json_footprint_demo"
            (proj / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (proj / "JsonFp.eprj3").write_text(json.dumps({"name": "JsonFp"}), encoding="utf-8")

            fp_uuid_inline = "1122334455667788"
            fp_uuid_empty = "8877665544332211"
            sch_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","uuid":"' + fp_uuid_empty + '"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"SOT-23-5"}|',
                '{"type":"DOCHEAD","ticket":10}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":11,"id":"META"}||{"title":"P1"}|',
                # USB1: Footprint 为 UUID，FootprintName 为带 name 的 JSON
                '{"type":"COMPONENT","ticket":20,"id":"c1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":21,"id":"a1"}||{"parentId":"c1","key":"Designator","value":"USB1"}|',
                '{"type":"ATTR","ticket":22,"id":"a2"}||{"parentId":"c1","key":"Footprint","value":"' + fp_uuid_inline + '"}|',
                '{"type":"ATTR","ticket":23,"id":"a3"}||{"parentId":"c1","key":"FootprintName","value":"{\\"name\\":\\"PCB Type-C\\",\\"uuid\\":\\"' + fp_uuid_inline + '\\",\\"source\\":\\"\\"}"}|',
                # U2: FootprintName JSON 的 name 为空，应通过 JSON 中的 uuid 回填内嵌 FOOTPRINT 标题且不透出 JSON
                '{"type":"COMPONENT","ticket":30,"id":"c2"}||{"x":100,"y":0}|',
                '{"type":"ATTR","ticket":31,"id":"b1"}||{"parentId":"c2","key":"Designator","value":"U2"}|',
                '{"type":"ATTR","ticket":32,"id":"b2"}||{"parentId":"c2","key":"FootprintName","value":"{\\"name\\":\\"\\",\\"uuid\\":\\"' + fp_uuid_empty + '\\",\\"source\\":\\"\\"}"}|',
                # R1: 纯数字封装 1206 不得被 json.loads 误清空
                '{"type":"COMPONENT","ticket":40,"id":"c3"}||{"x":200,"y":0}|',
                '{"type":"ATTR","ticket":41,"id":"d1"}||{"parentId":"c3","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":42,"id":"d2"}||{"parentId":"c3","key":"Supplier Footprint","value":"1206"}|',
            ]
            (proj / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")

            parsed = parse_eprj3_project(proj)
            by_des = {c["designator"]: c["footprint"] for c in parsed["schematics"][0]["components"]}
            self.assertEqual(by_des["USB1"], "PCB Type-C")
            self.assertEqual(by_des["U2"], "SOT-23-5")
            self.assertEqual(by_des["R1"], "1206")

    def test_drawing_frame_doc_type_20_with_designator_and_short_symbol_split(self) -> None:
        """验证带位号的 meta_doc_type=20 图框被彻底拦截，且 meta_doc_type=22 短接桥分流至 short_bridges。"""
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "frame_and_short_demo"
            (proj / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (proj / "FrameShort.eprj3").write_text(json.dumps({"name": "FrameShort"}), encoding="utf-8")

            sch_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_frame20"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"Frame_A4","docType":20}|',
                '{"type":"DOCHEAD","ticket":10}||{"docType":"SYMBOL","uuid":"sym_short22"}|',
                '{"type":"META","ticket":11,"id":"META"}||{"title":"Short-Symbol","docType":22}|',
                '{"type":"PIN","ticket":12,"id":"sp1"}||{"x":-10,"y":0}|',
                '{"type":"ATTR","ticket":13,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":14,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":15,"id":"sp2"}||{"x":10,"y":0}|',
                '{"type":"ATTR","ticket":16,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":17,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":20}||{"docType":"SYMBOL","uuid":"sym_res"}|',
                '{"type":"META","ticket":21,"id":"META"}||{"title":"RES","docType":2}|',
                '{"type":"PIN","ticket":22,"id":"rp1"}||{"x":-10,"y":0}|',
                '{"type":"ATTR","ticket":23,"id":"ra1"}||{"parentId":"rp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":24,"id":"ra2"}||{"parentId":"rp1","key":"Pin Name","value":"1"}|',
                '{"type":"DOCHEAD","ticket":30}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":31,"id":"META"}||{"title":"P1"}|',
                # 带位号 A 的图框（meta_doc_type == 20）必须被彻底过滤
                '{"type":"COMPONENT","ticket":40,"id":"frm1"}||{"x":0,"y":0}|',
                '{"type":"ATTR","ticket":41,"id":"fa1"}||{"parentId":"frm1","key":"Designator","value":"A"}|',
                '{"type":"ATTR","ticket":42,"id":"fa2"}||{"parentId":"frm1","key":"Name","value":"Frame_A4"}|',
                '{"type":"ATTR","ticket":43,"id":"fa3"}||{"parentId":"frm1","key":"Symbol","value":"sym_frame20"}|',
                # Short-Symbol 短接桥必须分流至 short_bridges，不进入 components
                '{"type":"COMPONENT","ticket":50,"id":"sh1"}||{"x":100,"y":0}|',
                '{"type":"ATTR","ticket":51,"id":"sha1"}||{"parentId":"sh1","key":"Name","value":"Short-Symbol"}|',
                '{"type":"ATTR","ticket":52,"id":"sha2"}||{"parentId":"sh1","key":"Symbol","value":"sym_short22"}|',
                # 真实电阻 R1 保留
                '{"type":"COMPONENT","ticket":60,"id":"r1"}||{"x":200,"y":0}|',
                '{"type":"ATTR","ticket":61,"id":"r1a1"}||{"parentId":"r1","key":"Designator","value":"R1"}|',
                '{"type":"ATTR","ticket":62,"id":"r1a2"}||{"parentId":"r1","key":"Symbol","value":"sym_res"}|',
                '{"type":"ATTR","ticket":63,"id":"r1a3"}||{"parentId":"r1","key":"Supplier Footprint","value":"0603"}|',
            ]
            (proj / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")

            parsed = parse_eprj3_project(proj)
            sch = parsed["schematics"][0]
            self.assertEqual([c["designator"] for c in sch["components"]], ["R1"])
            self.assertEqual(len(sch["short_bridges"]), 1)
            self.assertEqual(sch["short_bridges"][0]["id"], "sh1")

    def test_empty_name_falls_back_to_part_id_safely(self) -> None:
        """验证器件常规名称为空时仅安全回退非占位 partId 并剥离单个多单元后缀。"""
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "part_id_fallback"
            (proj / "sch" / "Main").mkdir(parents=True, exist_ok=True)
            (proj / "PartIdFallback.eprj3").write_text(json.dumps({"name": "PartIdFallback"}), encoding="utf-8")

            sch_lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_frame20"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"title":"Frame","docType":20}|',
                '{"type":"DOCHEAD","ticket":3}||{"docType":"SYMBOL","uuid":"sym_pwr18"}|',
                '{"type":"META","ticket":4,"id":"META"}||{"title":"PWR","docType":18}|',
                '{"type":"DOCHEAD","ticket":5}||{"docType":"SYMBOL","uuid":"sym_short22"}|',
                '{"type":"META","ticket":6,"id":"META"}||{"title":"Short-Symbol","docType":22}|',
                '{"type":"DOCHEAD","ticket":10}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":11,"id":"META"}||{"title":"P1"}|',
                # U1: Name/DeviceName 为空，partId 为带 .1 后缀的真实型号
                '{"type":"COMPONENT","ticket":20,"id":"u1"}||{"x":0,"y":0,"partId":"STC12C5A60S2-35I-PDIP40.1"}|',
                '{"type":"ATTR","ticket":21,"id":"u1a1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":22,"id":"u1a2"}||{"parentId":"u1","key":"Name","value":""}|',
                '{"type":"ATTR","ticket":23,"id":"u1a3"}||{"parentId":"u1","key":"DeviceName","value":"{\\"name\\":\\"\\"}"}|',
                # U2: _1 多单元后缀
                '{"type":"COMPONENT","ticket":30,"id":"u2"}||{"x":100,"y":0,"partId":"STC15W4K32S4_1"}|',
                '{"type":"ATTR","ticket":31,"id":"u2a1"}||{"parentId":"u2","key":"Designator","value":"U2"}|',
                # U3: 已有非空 Name 不被 partId 覆盖
                '{"type":"COMPONENT","ticket":40,"id":"u3"}||{"x":200,"y":0,"partId":"WRONG_PART.1"}|',
                '{"type":"ATTR","ticket":41,"id":"u3a1"}||{"parentId":"u3","key":"Designator","value":"U3"}|',
                '{"type":"ATTR","ticket":42,"id":"u3a2"}||{"parentId":"u3","key":"Name","value":"STM32F103C8T6"}|',
                # U4-U9: 无意义/UUID/hex/纯数字/等于位号/missing 均不回退
                '{"type":"COMPONENT","ticket":50,"id":"u4"}||{"x":300,"y":0,"partId":"550e8400-e29b-41d4-a716-446655440000"}|',
                '{"type":"ATTR","ticket":51,"id":"u4a1"}||{"parentId":"u4","key":"Designator","value":"U4"}|',
                '{"type":"COMPONENT","ticket":52,"id":"u5"}||{"x":350,"y":0,"partId":"9585d853cf5e41308dac5cdc93dc3094"}|',
                '{"type":"ATTR","ticket":53,"id":"u5a1"}||{"parentId":"u5","key":"Designator","value":"U5"}|',
                '{"type":"COMPONENT","ticket":54,"id":"u6"}||{"x":400,"y":0,"partId":"u.1"}|',
                '{"type":"ATTR","ticket":55,"id":"u6a1"}||{"parentId":"u6","key":"Designator","value":"U6"}|',
                '{"type":"COMPONENT","ticket":56,"id":"u7"}||{"x":450,"y":0,"partId":"part_1"}|',
                '{"type":"ATTR","ticket":57,"id":"u7a1"}||{"parentId":"u7","key":"Designator","value":"U7"}|',
                '{"type":"COMPONENT","ticket":58,"id":"u8"}||{"x":500,"y":0,"partId":"12345.1"}|',
                '{"type":"ATTR","ticket":59,"id":"u8a1"}||{"parentId":"u8","key":"Designator","value":"U8"}|',
                '{"type":"COMPONENT","ticket":60,"id":"u9"}||{"x":550,"y":0,"partId":"U9.1"}|',
                '{"type":"ATTR","ticket":61,"id":"u9a1"}||{"parentId":"u9","key":"Designator","value":"U9"}|',
                '{"type":"COMPONENT","ticket":62,"id":"u10"}||{"x":600,"y":0,"partId":"missing"}|',
                '{"type":"ATTR","ticket":63,"id":"u10a1"}||{"parentId":"u10","key":"Designator","value":"U10"}|',
                # 图框、电源符与短接桥不受影响
                '{"type":"COMPONENT","ticket":70,"id":"frm1"}||{"x":0,"y":100,"partId":"FRAME_MODEL.1"}|',
                '{"type":"ATTR","ticket":71,"id":"frm1a1"}||{"parentId":"frm1","key":"Symbol","value":"sym_frame20"}|',
                '{"type":"COMPONENT","ticket":72,"id":"pf1"}||{"x":50,"y":100,"partId":"PWR_PART.1"}|',
                '{"type":"ATTR","ticket":73,"id":"pf1a1"}||{"parentId":"pf1","key":"Symbol","value":"sym_pwr18"}|',
                '{"type":"ATTR","ticket":74,"id":"pf1a2"}||{"parentId":"pf1","key":"Global Net Name","value":"GND"}|',
                '{"type":"COMPONENT","ticket":75,"id":"sh1"}||{"x":100,"y":100,"partId":"BRIDGE_PART.1"}|',
                '{"type":"ATTR","ticket":76,"id":"sh1a1"}||{"parentId":"sh1","key":"Symbol","value":"sym_short22"}|',
            ]
            (proj / "sch" / "Main" / "P1.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")

            parsed = parse_eprj3_project(proj)
            sch = parsed["schematics"][0]
            by_des = {c["designator"]: c["name"] for c in sch["components"]}
            self.assertEqual(by_des["U1"], "STC12C5A60S2-35I-PDIP40")
            self.assertEqual(by_des["U2"], "STC15W4K32S4")
            self.assertEqual(by_des["U3"], "STM32F103C8T6")
            for empty_des in ("U4", "U5", "U6", "U7", "U8", "U9", "U10"):
                self.assertEqual(by_des[empty_des], "", empty_des)
            self.assertEqual(len(sch["drawing_frames"]), 1)
            self.assertEqual(len(sch["net_flag_nodes"]), 1)
            self.assertEqual(len(sch["short_bridges"]), 1)

    def test_legacy_eprj2_rejected_with_clear_guidance(self) -> None:
        """验证嘉立创 .eprj2 本地 SQLite 单文件明确抛出 LEGACY_EPRJ2_UNSUPPORTED 与友好引导。"""
        with tempfile.TemporaryDirectory() as tmp:
            legacy_eprj2 = Path(tmp) / "legacy_local.eprj2"
            legacy_eprj2.write_bytes(b"SQLite format 3\x00dummy")
            with self.assertRaises(Epro2FormatError) as ctx:
                parse_eprj3_project(legacy_eprj2)
            self.assertEqual(ctx.exception.code, "LEGACY_EPRJ2_UNSUPPORTED")
            msg = str(ctx.exception)
            self.assertIn(".eprj2", msg)
            self.assertIn("SQLite", msg)
            self.assertIn("导出", msg)
            self.assertIn(".epro2", msg)


if __name__ == "__main__":
    unittest.main()
