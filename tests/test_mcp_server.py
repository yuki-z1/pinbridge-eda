"""零依赖标准 stdio MCP Server 真实子进程协议与安全守卫单元测试。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EX01 = ROOT / "examples" / "01_normal_stm32_board"
EX03_V1 = ROOT / "examples" / "03_revision_v1_v2" / "v1"
EX03_V2 = ROOT / "examples" / "03_revision_v1_v2" / "v2"
EX04 = ROOT / "examples" / "04_pcb_layout_demo"


def _run_mcp_session(
    raw_input: bytes,
    *,
    extra_env: dict[str, str] | None = None,
) -> tuple[bytes, bytes, int]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "pinbridge_eda", "mcp"],
        input=raw_input,
        capture_output=True,
        timeout=30,
        env=env,
        check=False,
    )
    return proc.stdout, proc.stderr, proc.returncode


def _encode_cl(obj: dict) -> bytes:
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def _decode_cl_stream(data: bytes) -> list[dict]:
    msgs: list[dict] = []
    pos = 0
    while pos < len(data):
        sep = data.find(b"\r\n\r\n", pos)
        if sep < 0:
            break
        hdr = data[pos:sep].decode("ascii")
        length = int(hdr.split(":", 1)[1].strip())
        body = data[sep + 4 : sep + 4 + length]
        msgs.append(json.loads(body.decode("utf-8")))
        pos = sep + 4 + length
    return msgs


class TestMcpServer(unittest.TestCase):
    def test_ndjson_handshake_tools_prompts_and_full_flow(self) -> None:
        """NDJSON 模式真实子进程跑通 initialize、ping、6 工具与 3 Prompt（注入桩 CLI 避免唤醒本机 GUI）。"""
        with tempfile.TemporaryDirectory() as tmp:
            stub_cli = Path(tmp) / ("lceda_stub.cmd" if os.name == "nt" else "lceda_stub.sh")
            if os.name == "nt":
                stub_cli.write_text("@echo off\r\nexit /b 1\r\n", encoding="ascii")
            else:
                stub_cli.write_text("#!/bin/sh\nexit 1\n", encoding="ascii")
                stub_cli.chmod(0o755)
            gen_dir = Path(tmp) / "gen_stc51"
            pcb_dir = Path(tmp) / "pcb_out"
            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 4, "method": "prompts/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "prompts/get",
                    "params": {"name": "pinbridge_audit_and_generate", "arguments": {"project_path": str(EX01), "out_dir": str(gen_dir), "hal": "stm32"}},
                },
                {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "pinbridge_probe", "arguments": {}}},
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {"name": "pinbridge_analyze", "arguments": {"project_path": str(EX01), "mode": "compact"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "tools/call",
                    "params": {"name": "pinbridge_generate_draft", "arguments": {"project_path": str(EX01), "out_dir": str(gen_dir), "hal": "esp32"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {
                        "name": "pinbridge_verify",
                        "arguments": {
                            "project_path": str(EX01),
                            "header_path": str(gen_dir / "board_pins.h"),
                            "source_path": str(gen_dir / "bringup_test.c"),
                            "hal": "esp32",
                            "hal_source_path": str(gen_dir / "hal" / "esp32_hal.c"),
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {"name": "pinbridge_diff", "arguments": {"v1_path": str(EX03_V1), "v2_path": str(EX03_V2), "report_only": True}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {"name": "pinbridge_pcb_view", "arguments": {"project_path": str(EX04), "out_dir": str(pcb_dir)}},
                },
            ]
            raw = b"\n".join(json.dumps(r, ensure_ascii=False).encode("utf-8") for r in reqs) + b"\n"
            stdout, stderr, rc = _run_mcp_session(raw, extra_env={"LCEDA_PRO_CLI": str(stub_cli)})
            self.assertEqual(rc, 0, stderr.decode("utf-8", errors="replace"))
            lines = [ln for ln in stdout.decode("utf-8").splitlines() if ln.strip()]
            # notifications/initialized 无响应，故 12 条输入产出 11 条响应
            self.assertEqual(len(lines), 11, stdout.decode("utf-8"))
            by_id = {obj["id"]: obj for obj in (json.loads(ln) for ln in lines)}

            self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "pinbridge-eda")
            self.assertEqual(by_id[2]["result"], {})
            tool_names = {t["name"] for t in by_id[3]["result"]["tools"]}
            self.assertEqual(
                tool_names,
                {
                    "pinbridge_probe",
                    "pinbridge_analyze",
                    "pinbridge_verify",
                    "pinbridge_diff",
                    "pinbridge_pcb_view",
                    "pinbridge_generate_draft",
                },
            )
            self.assertEqual(len(by_id[4]["result"]["prompts"]), 3)
            self.assertEqual(by_id[5]["result"]["messages"][0]["role"], "user")

            analyze_out = json.loads(by_id[7]["result"]["content"][0]["text"])
            self.assertIn("l4_constraints", analyze_out)
            self.assertEqual(analyze_out["l4_constraints"]["profile_id"], "stm32_generic")

            gen_out = json.loads(by_id[8]["result"]["content"][0]["text"])
            self.assertTrue(gen_out["ok"], gen_out)
            self.assertEqual(gen_out["hal_target"], "esp32")
            self.assertTrue((gen_dir / "hal" / "esp32_hal.c").is_file())

            ver_out = json.loads(by_id[9]["result"]["content"][0]["text"])
            self.assertTrue(ver_out["ok"], ver_out)
            self.assertTrue(ver_out["hal_verification"]["ok"])

            diff_out = json.loads(by_id[10]["result"]["content"][0]["text"])
            self.assertIn("markdown_summary", diff_out)

            pcb_out = json.loads(by_id[11]["result"]["content"][0]["text"])
            self.assertTrue(Path(pcb_out["overview_svg"]).is_file())

    def test_content_length_sticky_packets_and_error_codes(self) -> None:
        """Content-Length 帧模式支持粘包、畸形 JSON 与未知方法/参数错误码。"""
        stream = (
            _encode_cl({"jsonrpc": "2.0", "id": 1, "method": "ping"})
            + b"Content-Length: 10\r\n\r\n{bad json!"
            + _encode_cl({"jsonrpc": "2.0", "id": 2, "method": "no_such_method"})
            + _encode_cl({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "pinbridge_analyze", "arguments": {"project_path": str(EX01), "mode": "bogus"}}})
        )
        stdout, stderr, rc = _run_mcp_session(stream)
        self.assertEqual(rc, 0, stderr.decode("utf-8", errors="replace"))
        msgs = _decode_cl_stream(stdout)
        self.assertEqual(len(msgs), 4, msgs)
        self.assertEqual(msgs[0]["result"], {})
        self.assertEqual(msgs[1]["error"]["code"], -32700)
        self.assertEqual(msgs[2]["error"]["code"], -32601)
        self.assertEqual(msgs[3]["error"]["code"], -32602)

    def test_readonly_project_guard_blocks_nested_traversal_and_symlink(self) -> None:
        """硬拦截任何写入原工程目录、.. 穿越或符号链接指向原工程的越权请求（且不创建目录）。"""
        with tempfile.TemporaryDirectory() as tmp:
            evil_nested = EX01 / "sub" / "evil_out"
            evil_traversal = EX01 / "sch" / ".." / "escaped_inside"
            link_path = Path(tmp) / "link_to_ex01"
            link_created = False
            try:
                os.symlink(EX01, link_path, target_is_directory=True)
                link_created = True
            except OSError:
                pass

            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "pinbridge_generate_draft", "arguments": {"project_path": str(EX01), "out_dir": str(EX01)}}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "pinbridge_generate_draft", "arguments": {"project_path": str(EX01), "out_dir": str(evil_nested)}}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "pinbridge_pcb_view", "arguments": {"project_path": str(EX01), "out_dir": str(evil_traversal)}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "pinbridge_diff", "arguments": {"v1_path": str(EX03_V1), "v2_path": str(EX03_V2), "out_dir": str(EX03_V2)}}},
            ]
            if link_created:
                reqs.append(
                    {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "pinbridge_generate_draft", "arguments": {"project_path": str(EX01), "out_dir": str(link_path / "out")}}}
                )

            raw = b"\n".join(json.dumps(r).encode("utf-8") for r in reqs) + b"\n"
            stdout, stderr, rc = _run_mcp_session(raw)
            self.assertEqual(rc, 0, stderr.decode("utf-8", errors="replace"))
            by_id = {m["id"]: m for m in (json.loads(ln) for ln in stdout.decode("utf-8").splitlines() if ln.strip())}
            for r in reqs:
                err = by_id[r["id"]]["error"]
                self.assertEqual(err["code"], -32602, err)
                self.assertEqual(err["data"]["code"], "READONLY_PROJECT_GUARD_VIOLATION", err)
            self.assertFalse(evil_nested.exists())
            self.assertFalse((EX01 / "escaped_inside").exists())

    def test_generate_draft_faulty_board_sets_is_error_true(self) -> None:
        """故障板调用 pinbridge_generate_draft 被门禁阻断时，MCP 协议层须置 isError=True 且 ok=False。"""
        ex02 = ROOT / "examples" / "02_faulty_diagnostics_board"
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "gen_faulty"
            req = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "pinbridge_generate_draft",
                    "arguments": {"project_path": str(ex02), "out_dir": str(out_dir)},
                },
            }
            raw = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
            stdout, stderr, rc = _run_mcp_session(raw)
            self.assertEqual(rc, 0, stderr.decode("utf-8", errors="replace"))
            resp = json.loads(stdout.decode("utf-8").strip())
            self.assertTrue(resp["result"]["isError"], resp)
            payload = json.loads(resp["result"]["content"][0]["text"])
            self.assertFalse(payload["ok"], payload)


if __name__ == "__main__":
    unittest.main()
