"""针对固件生成、人话 DRC、零幻觉校验门禁与大模型自修复闭环的单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from pinbridge_eda.firmware_gen import generate_firmware_bundle, translate_drc_violations
from pinbridge_eda.llm_client import (
    _is_native_anthropic_endpoint,
    chat_completion,
    check_subscription_endpoint_mismatch,
    enhance_with_verification_loop,
)
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.verifier import verify_generated_header


def _make_sample_board(root: Path, with_case_fault: bool = False) -> Path:
    """构造带完整主控与 LED/按键的干净合成工程。"""
    root.mkdir(parents=True, exist_ok=True)
    (root / "FwDemo.eprj3").write_text(json.dumps({"name": "FwDemo", "format": "folder"}), encoding="utf-8")
    sch_dir = root / "sch" / "Main"
    sch_dir.mkdir(parents=True, exist_ok=True)

    lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_mcu"}|',
        '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
        '{"type":"PIN","ticket":3,"id":"p1"}||{"x":-40,"y":20}|',
        '{"type":"ATTR","ticket":4,"id":"a1"}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
        '{"type":"ATTR","ticket":5,"id":"a2"}||{"parentId":"p1","key":"Pin Name","value":"PA0"}|',
        '{"type":"PIN","ticket":6,"id":"p2"}||{"x":-40,"y":10}|',
        '{"type":"ATTR","ticket":7,"id":"a3"}||{"parentId":"p2","key":"Pin Number","value":"2"}|',
        '{"type":"ATTR","ticket":8,"id":"a4"}||{"parentId":"p2","key":"Pin Name","value":"PA1"}|',
        '{"type":"PIN","ticket":9,"id":"p3"}||{"x":-40,"y":0}|',
        '{"type":"ATTR","ticket":10,"id":"a5"}||{"parentId":"p3","key":"Pin Number","value":"3"}|',
        '{"type":"ATTR","ticket":11,"id":"a6"}||{"parentId":"p3","key":"Pin Name","value":"PB6"}|',
        '{"type":"PIN","ticket":12,"id":"p4"}||{"x":-40,"y":-10}|',
        '{"type":"ATTR","ticket":13,"id":"a7"}||{"parentId":"p4","key":"Pin Number","value":"4"}|',
        '{"type":"ATTR","ticket":14,"id":"a8"}||{"parentId":"p4","key":"Pin Name","value":"GND"}|',
        '{"type":"PIN","ticket":15,"id":"p5"}||{"x":40,"y":20}|',
        '{"type":"ATTR","ticket":151,"id":"a9"}||{"parentId":"p5","key":"Pin Number","value":"5"}|',
        '{"type":"ATTR","ticket":152,"id":"a10"}||{"parentId":"p5","key":"Pin Name","value":"PB7"}|',
        '{"type":"PIN","ticket":16,"id":"p6"}||{"x":40,"y":10}|',
        '{"type":"ATTR","ticket":161,"id":"a11"}||{"parentId":"p6","key":"Pin Number","value":"6"}|',
        '{"type":"ATTR","ticket":162,"id":"a12"}||{"parentId":"p6","key":"Pin Name","value":"PA9"}|',
        '{"type":"PIN","ticket":17,"id":"p7"}||{"x":40,"y":0}|',
        '{"type":"ATTR","ticket":171,"id":"a13"}||{"parentId":"p7","key":"Pin Number","value":"7"}|',
        '{"type":"ATTR","ticket":172,"id":"a14"}||{"parentId":"p7","key":"Pin Name","value":"PA10"}|',
        '{"type":"PIN","ticket":18,"id":"p8"}||{"x":40,"y":-10}|',
        '{"type":"ATTR","ticket":181,"id":"a15"}||{"parentId":"p8","key":"Pin Number","value":"8"}|',
        '{"type":"ATTR","ticket":182,"id":"a16"}||{"parentId":"p8","key":"Pin Name","value":"VCC"}|',
        '{"type":"DOCHEAD","ticket":20}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
        '{"type":"META","ticket":21,"id":"META"}||{"docType":2}|',
        '{"type":"PIN","ticket":22,"id":"sp1"}||{"x":-20,"y":0}|',
        '{"type":"ATTR","ticket":23,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
        '{"type":"ATTR","ticket":24,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
        '{"type":"PIN","ticket":25,"id":"sp2"}||{"x":20,"y":0}|',
        '{"type":"ATTR","ticket":26,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
        '{"type":"ATTR","ticket":27,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
        '{"type":"DOCHEAD","ticket":30}||{"docType":"SCH_PAGE"}|',
        '{"type":"META","ticket":31,"id":"META"}||{"title":"P1"}|',
        '{"type":"COMPONENT","ticket":32,"id":"u1"}||{"x":200,"y":200}|',
        '{"type":"ATTR","ticket":33,"id":"ua1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":34,"id":"ua2"}||{"parentId":"u1","key":"Manufacturer Part","value":"STM32G030F6P6"}|',
        '{"type":"ATTR","ticket":35,"id":"ua3"}||{"parentId":"u1","key":"CPU Core","value":"ARM Cortex-M0+"}|',
        '{"type":"ATTR","ticket":36,"id":"ua4"}||{"parentId":"u1","key":"Symbol","value":"sym_mcu"}|',
        '{"type":"ATTR","ticket":37,"id":"ua5"}||{"parentId":"u1","key":"Supplier Footprint","value":"TSSOP-20"}|',
        '{"type":"COMPONENT","ticket":40,"id":"led1"}||{"x":80,"y":220}|',
        '{"type":"ATTR","ticket":41,"id":"la1"}||{"parentId":"led1","key":"Designator","value":"LED1"}|',
        '{"type":"ATTR","ticket":42,"id":"la2"}||{"parentId":"led1","key":"Value","value":"LED_BLUE"}|',
        '{"type":"ATTR","ticket":43,"id":"la3"}||{"parentId":"led1","key":"Symbol","value":"sym_2p"}|',
        '{"type":"COMPONENT","ticket":45,"id":"sw1"}||{"x":80,"y":210}|',
        '{"type":"ATTR","ticket":46,"id":"ka1"}||{"parentId":"sw1","key":"Designator","value":"SW1"}|',
        '{"type":"ATTR","ticket":47,"id":"ka2"}||{"parentId":"sw1","key":"Value","value":"KEY_BOOT"}|',
        '{"type":"ATTR","ticket":48,"id":"ka3"}||{"parentId":"sw1","key":"Symbol","value":"sym_2p"}|',
        '{"type":"WIRE","ticket":50,"id":"w1"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":51,"id":"l1"}||{"startX":100,"startY":220,"endX":160,"endY":220,"lineGroup":"w1"}|',
        '{"type":"ATTR","ticket":52,"id":"wa1"}||{"parentId":"w1","key":"NET","value":"LED_STAT"}|',
        '{"type":"WIRE","ticket":53,"id":"w2"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":54,"id":"l2"}||{"startX":100,"startY":210,"endX":160,"endY":210,"lineGroup":"w2"}|',
        '{"type":"ATTR","ticket":55,"id":"wa2"}||{"parentId":"w2","key":"NET","value":"KEY_USER"}|',
        '{"type":"WIRE","ticket":56,"id":"w3"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":57,"id":"l3"}||{"startX":120,"startY":200,"endX":160,"endY":200,"lineGroup":"w3"}|',
        '{"type":"ATTR","ticket":58,"id":"wa3"}||{"parentId":"w3","key":"NET","value":"I2C_SCL"}|',
    ]
    if with_case_fault:
        lines.extend(
            [
                '{"type":"COMPONENT","ticket":69,"id":"r_bad"}||{"x":320,"y":200}|',
                '{"type":"ATTR","ticket":691,"id":"rba1"}||{"parentId":"r_bad","key":"Designator","value":"R9"}|',
                '{"type":"ATTR","ticket":692,"id":"rba2"}||{"parentId":"r_bad","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":70,"id":"w_bad"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":71,"id":"l_bad"}||{"startX":300,"startY":200,"endX":320,"endY":200,"lineGroup":"w_bad"}|',
                '{"type":"ATTR","ticket":72,"id":"wa_bad"}||{"parentId":"w_bad","key":"NET","value":"i2c_scl"}|',
            ]
        )

    (sch_dir / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


class TestFirmwareGenAndVerifier(unittest.TestCase):
    def test_end_to_end_generation_and_syntax_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = _make_sample_board(tmp_path / "proj", with_case_fault=False)
            out_dir = tmp_path / "out"

            res = generate_firmware_bundle(proj, out_dir)
            self.assertTrue(res["ok"], res)
            self.assertFalse(res["blocked"])
            self.assertEqual(res["verification"]["signal_coverage"], 1.0)
            self.assertTrue(res["syntax_check"]["ok"])

            hdr = Path(res["files"]["header"]).read_text(encoding="utf-8")
            self.assertIn("PIN_LED_STAT_NUM 1", hdr)
            self.assertIn("PIN_KEY_USER_NUM 2", hdr)
            self.assertIn("PIN_I2C_SCL_NUM 3", hdr)

    def test_verifier_blocks_hallucinated_pin_and_net_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = _make_sample_board(Path(tmp), with_case_fault=False)
            analysis = analyze_project(proj)
            bad_header = "\n".join(
                [
                    "#ifndef DEMO_H",
                    "#define DEMO_H",
                    "#define PIN_FAKE_NUM 99 /* @pinbridge pin=99 net=FAKE_NET */",
                    "#define PIN_LED_STAT_NUM 1 /* @pinbridge pin=1 net=WRONG_NET */",
                    "#endif",
                ]
            )
            verify_res = verify_generated_header(bad_header, analysis["mcu"])
            self.assertFalse(verify_res["ok"])
            joined = "\n".join(verify_res["errors"])
            self.assertIn("HALLUCINATED_PIN", joined)
            self.assertIn("NET_MISMATCH", joined)

    def test_faulty_project_blocks_firmware_generation_and_writes_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = _make_sample_board(tmp_path / "bad_proj", with_case_fault=True)
            out_dir = tmp_path / "out"

            res = generate_firmware_bundle(proj, out_dir)
            self.assertFalse(res["ok"])
            self.assertTrue(res["blocked"])
            self.assertFalse((out_dir / "board_pins.h").exists())
            self.assertTrue((out_dir / "report.md").is_file())
            report_text = (out_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("安全阻断警告", report_text)
            self.assertIn("NET_CASE_MISMATCH", report_text)

    def test_llm_verification_loop_auto_repairs_on_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = _make_sample_board(Path(tmp), with_case_fault=False)
            analysis = analyze_project(proj)

            calls = {"n": 0}

            def mock_client(messages):
                calls["n"] += 1
                if calls["n"] == 1:
                    # 首次故意编造不存在的引脚 88
                    content = (
                        "```c\n#ifndef X_H\n#define X_H\n"
                        "#define PIN_BAD_NUM 88 /* @pinbridge pin=88 net=BAD */\n"
                        "#endif\n```"
                    )
                else:
                    # 收到门禁纠错反馈后输出 100% 匹配真值
                    content = (
                        "```c\n#ifndef X_H\n#define X_H\n"
                        "#define PIN_LED_STAT_NUM 1 /* @pinbridge pin=1 net=LED_STAT */\n"
                        "#define PIN_KEY_USER_NUM 2 /* @pinbridge pin=2 net=KEY_USER */\n"
                        "#define PIN_I2C_SCL_NUM 3 /* @pinbridge pin=3 net=I2C_SCL */\n"
                        "#endif\n```"
                    )
                return {"content": content, "model": "mock-model", "usage": {"total_tokens": 120}, "latency_ms": 10.0}

            loop_res = enhance_with_verification_loop(analysis, mock_client, max_retries=1)
            self.assertTrue(loop_res["ok"], loop_res)
            self.assertEqual(loop_res["attempts_used"], 2)
            self.assertEqual(loop_res["verification"]["signal_coverage"], 1.0)

    def test_translate_drc_violations_produces_chinese_hints(self) -> None:
        items = translate_drc_violations(
            drc_items=["Pin U1.5 is unconnected", "Duplicate designator R3"],
            diagnostics={"issues": [{"code": "NET_CASE_MISMATCH", "severity": "error", "message": "3V3 vs 3v3"}]},
        )
        self.assertEqual(len(items), 3)
        self.assertIn("NC", items[0]["fix_hint_zh"])
        self.assertIn("重复位号", items[1]["fix_hint_zh"])
        self.assertIn("大小写", items[2]["fix_hint_zh"])

    @patch("pinbridge_eda.llm_client.urllib.request.build_opener")
    def test_anthropic_protocol_request_and_response(self, mock_build_opener) -> None:
        captured = {}

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return json.dumps(
                    {
                        "model": "claude-sonnet-4-5",
                        "content": [{"type": "text", "text": "```c\n#ifndef A_H\n#define A_H\n#endif\n```"}],
                        "usage": {"input_tokens": 10, "output_tokens": 20},
                    }
                ).encode("utf-8")

        fake_opener = MagicMock()

        def _fake_open(req, timeout=60):
            captured["url"] = req.full_url
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp()

        fake_opener.open.side_effect = _fake_open
        mock_build_opener.return_value = fake_opener

        res = chat_completion(
            base_url="https://api.anthropic.com/v1",
            api_key="test-key-placeholder",
            model="claude-sonnet-4-5",
            messages=[
                {"role": "system", "content": "sys prompt"},
                {"role": "user", "content": "user prompt"},
            ],
        )
        self.assertEqual(captured["url"], "https://api.anthropic.com/v1/messages")
        self.assertEqual(captured["headers"].get("x-api-key"), "test-key-placeholder")
        self.assertEqual(captured["headers"].get("anthropic-version"), "2023-06-01")
        self.assertEqual(captured["body"]["system"], "sys prompt")
        self.assertEqual(len(captured["body"]["messages"]), 1)
        self.assertIn("#ifndef A_H", res["content"])

    def test_incomplete_project_vs_no_mcu_and_pcb_skipped_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # 1. 空壳孤立工程：应明确归类 INCOMPLETE_PROJECT，不能误报缺主控
            orphan_dir = tmp_path / "orphan"
            orphan_dir.mkdir()
            (orphan_dir / "Orphan.eprj3").write_text('{"name":"Orphan"}', encoding="utf-8")
            orphan_res = generate_firmware_bundle(orphan_dir, tmp_path / "out_orphan")
            self.assertTrue(orphan_res["blocked"])
            self.assertEqual(orphan_res["block_category"], "INCOMPLETE_PROJECT")
            joined_reasons = "\n".join(orphan_res["blocking_reasons"])
            self.assertIn("不完整", joined_reasons)
            self.assertNotIn("未在工程中识别出包含足够信号引脚的主控", joined_reasons)

            # 2. 有原理图与器件（但无 MCU）：应明确归类 NO_MCU_FOUND
            no_mcu_dir = tmp_path / "no_mcu"
            (no_mcu_dir / "sch" / "Main").mkdir(parents=True)
            (no_mcu_dir / "NoMcu.eprj3").write_text('{"name":"NoMcu"}', encoding="utf-8")
            (no_mcu_dir / "sch" / "Main" / "P1.esch2").write_text(
                "\n".join(
                    [
                        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE"}|',
                        '{"type":"COMPONENT","ticket":2,"id":"r1"}||{"x":10,"y":10}|',
                        '{"type":"ATTR","ticket":3,"id":"ra1"}||{"parentId":"r1","key":"Designator","value":"R1"}|',
                        '{"type":"ATTR","ticket":4,"id":"ra2"}||{"parentId":"r1","key":"Value","value":"10k"}|',
                        '{"type":"ATTR","ticket":5,"id":"ra3"}||{"parentId":"r1","key":"Footprint","value":"0603"}|',
                        '{"type":"ATTR","ticket":6,"id":"ra4"}||{"parentId":"r1","key":"Supplier Part","value":"C25804"}|',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            no_mcu_res = generate_firmware_bundle(no_mcu_dir, tmp_path / "out_nomcu")
            self.assertTrue(no_mcu_res["blocked"])
            self.assertEqual(no_mcu_res["block_category"], "NO_MCU_FOUND")

            # 3. 有原理图无 PCB：正常放行且标记 pcb_skipped=True，支持 --mcu 手动指定
            ok_dir = _make_sample_board(tmp_path / "sch_only", with_case_fault=False)
            ok_res = generate_firmware_bundle(ok_dir, tmp_path / "out_sch_only", mcu_designator="U1")
            self.assertTrue(ok_res["ok"])
            self.assertTrue(ok_res["pcb_skipped"])
            self.assertTrue(ok_res["analysis"]["mcu"]["manual_override"])

    def test_subscription_mismatch_guard_and_anthropic_endpoints(self) -> None:
        bad = check_subscription_endpoint_mismatch(
            "sk-sp-demo123456",
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
            provider_id="aliyun_qwen",
        )
        self.assertTrue(bad["mismatch"])

        good = check_subscription_endpoint_mismatch(
            "sk-sp-demo123456",
            "https://coding.dashscope.aliyuncs.com/v1",
            provider_id="aliyun_qwen",
        )
        self.assertFalse(good["mismatch"])

        self.assertTrue(_is_native_anthropic_endpoint("https://coding.dashscope.aliyuncs.com/apps/anthropic"))
        self.assertTrue(_is_native_anthropic_endpoint("https://ark.cn-beijing.volces.com/api/coding"))
        self.assertFalse(_is_native_anthropic_endpoint("https://coding.dashscope.aliyuncs.com/v1"))


if __name__ == "__main__":
    unittest.main()
