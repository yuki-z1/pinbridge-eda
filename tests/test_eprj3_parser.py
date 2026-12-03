"""针对 .eprj3 V3 最终一致性日志解析器的正常与异常场景单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pinbridge_eda.eprj3_parser import parse_eprj3_project, parse_log_document


def _write_clean_project(root: Path, broken_lines: list[str] | None = None, include_deleted_page: bool = False) -> Path:
    """在指定临时目录构造干净的合成 .eprj3 测试工程。"""
    (root / "DemoBoard.eprj3").write_text(
        json.dumps({"name": "DemoBoard", "format": "EPRJ3", "version": "4.1"}, ensure_ascii=False),
        encoding="utf-8",
    )

    sch_dir = root / "sch" / "MainSch"
    sch_dir.mkdir(parents=True, exist_ok=True)

    # 覆盖：无 id 的 DOCHEAD、高 ticket 覆盖低 ticket、||"" 删除语义、属性挂载与导线/网络标签
    page_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","client":1}|',
        '{"type":"META","ticket":2,"id":"META"}||{"title":"Sheet1"}|',
        '{"type":"COMPONENT","ticket":3,"id":"e1"}||{"designator":"U1","name":"STM32F103C8T6","footprint":"LQFP-48"}|',
        '{"type":"COMPONENT","ticket":10,"id":"e2"}||{"designator":"D1","name":"LED_OLD"}|',
        '{"type":"COMPONENT","ticket":25,"id":"e2"}||{"designator":"D1","name":"LED_GREEN","footprint":"LED_0603"}|',
        '{"type":"COMPONENT","ticket":15,"id":"e2"}||{"designator":"D1","name":"LED_STALE"}|',
        '{"type":"COMPONENT","ticket":5,"id":"e_del"}||{"designator":"R99","name":"TEMP_RES"}|',
        '{"type":"COMPONENT","ticket":12,"id":"e_del"}||""|',
        '{"type":"ATTR","ticket":30,"id":"attr-1"}||{"parentId":"e1","key":"LCSC","value":"C8734"}|',
        '{"type":"WIRE","ticket":31,"id":"w1"}||{"net":"LED_PIN"}|',
        '{"type":"NETLABEL","ticket":32,"id":"nl1"}||{"net":"LED_PIN"}|',
        '{"type":"PORT","ticket":33,"id":"p1"}||{"net":"UART1_TX"}|',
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
    def test_normal_project_and_eventual_consistency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir = _write_clean_project(Path(tmp))
            result = parse_eprj3_project(proj_dir)

            self.assertEqual(result["warnings"], [])
            self.assertEqual(result["project_meta"]["name"], "DemoBoard")
            self.assertEqual(len(result["schematics"]), 1)
            self.assertEqual(len(result["pcbs"]), 1)

            sch = result["schematics"][0]
            self.assertEqual(sch["doc_type"], "SCH_PAGE")
            self.assertEqual(sch["title"], "Sheet1")
            self.assertEqual(sch["wire_count"], 1)
            self.assertEqual(sch["net_labels"], ["LED_PIN"])
            self.assertEqual(sch["ports"], ["UART1_TX"])

            comps = {c["id"]: c for c in sch["components"]}
            # e_del 已被 ticket=12 的 ||"" 删除
            self.assertEqual(set(comps.keys()), {"e1", "e2"})
            # e1 挂载了 ATTR 属性中的 LCSC 编号
            self.assertEqual(comps["e1"]["lcsc_id"], "C8734")
            # e2 必须保留最高 ticket=25 的版本，不被乱序的 ticket=15 覆盖
            self.assertEqual(comps["e2"]["name"], "LED_GREEN")
            self.assertEqual(comps["e2"]["footprint"], "LED_0603")

    def test_broken_lines_and_delete_doc_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir = _write_clean_project(
                Path(tmp),
                broken_lines=[
                    "NOT_A_VALID_LINE_WITHOUT_DELIMITER",
                    '{"type":"COMPONENT","ticket":40,"id":"e_bad"}||{broken_json|',
                ],
                include_deleted_page=True,
            )
            result = parse_eprj3_project(proj_dir)

            # 带 DELETE_DOC 的图页应被剔除，仅保留有效图页
            self.assertEqual(len(result["schematics"]), 1)
            # 遇到损坏行不能崩溃，且准确输出两条带行号的告警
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


if __name__ == "__main__":
    unittest.main()
