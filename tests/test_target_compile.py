"""Offline target compiler contracts. No SDK or compiler installation needed."""

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda import cli, verifier as v


class TargetCompileTests(unittest.TestCase):
    def test_order(self):
        for target, names in {
            "stm32": ["arm-none-eabi-gcc"],
            "esp32": ["xtensa-esp32-elf-gcc", "xtensa-esp32s3-elf-gcc", "riscv32-esp-elf-gcc", "idf.py"],
            "ch32": ["riscv-none-elf-gcc", "riscv64-unknown-elf-gcc", "riscv-none-embed-gcc"],
            "stc51": ["sdcc"], "generic": ["sdcc"],
        }.items():
            with patch.object(v.shutil, "which", return_value=None) as which:
                self.assertEqual(v.probe_target_cross_compiler(target), (None, names))
                self.assertEqual([c.args[0] for c in which.call_args_list], names)

    def test_default(self):
        with patch.object(v, "probe_target_cross_compiler") as probe:
            self.assertNotIn("target_compile", v.verify_hal_source("", "stm32", {}))
            result = v.run_target_cross_compile("stm32", "a.c", requested=False)
            self.assertEqual((result["requested"], result["status"], result["compiler"]), (False, "skipped", None))
            probe.assert_not_called()

    def test_idf_only(self):
        with patch.object(v.shutil, "which", side_effect=lambda name: name if name == "idf.py" else None):
            result = v.run_target_cross_compile("esp32", "app.c")
            self.assertEqual(result["status"], "sdk_headers_missing")

    def verify(self, tool=None, error="", hal=False, enabled=True):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            header, source = Path(tmp) / "board.h", Path(tmp) / "main.c"
            header.write_text("", encoding="utf8")
            source.write_text("int probe(void) { return PINBRIDGE_ERR_NOT_IMPLEMENTED; }", encoding="utf8")
            stack.enter_context(patch.object(cli, "analyze_project", return_value={"mcu": {"name": "STM32F103"}}))
            stack.enter_context(patch.object(cli, "verify_generated_header", return_value=dict(
                ok=True, errors=[], gpio_mapping=dict(errors=0))))
            stack.enter_context(patch.object(cli, "check_c_syntax", return_value=dict(ok=True, errors=[])))
            stack.enter_context(patch.object(v.shutil, "which", return_value=tool))
            proc = subprocess.CompletedProcess([], int(bool(error)), "", error)
            run = stack.enter_context(patch.object(v.subprocess, "run", return_value=proc))
            args = ["verify", tmp, "--header", str(header), "--source", str(source), "--json"]
            if enabled:
                args.append("--target-compile")
            if hal:
                args.extend(["--hal-source", str(source)])
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = cli.main(args)
            data = json.loads(out.getvalue())
            self.assertEqual(code, 0 if data["ok"] else 1)
            self.assertEqual(run.call_count, int(bool(tool and enabled)))
            if enabled:
                self.assertEqual(data["target_compile"]["target"], "stm32")
                if hal:
                    self.assertEqual(data["hal_verification"]["target_compile"], data["target_compile"])
            return data

    def test_cli_malformed_target_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            header = Path(tmp) / "board.h"
            header.write_text("", encoding="utf-8")
            for invalid in (None, [], {}, {"status": "invalid"}):
                with (patch.object(cli, "analyze_project", return_value={}),
                      patch.object(cli, "verify_generated_header", return_value=dict(
                          ok=True, errors=[], gpio_mapping=dict(errors=0))),
                      patch.object(cli, "check_c_syntax", return_value=dict(ok=True, errors=[])),
                      patch.object(cli, "run_target_cross_compile", return_value=invalid),
                      contextlib.redirect_stdout(io.StringIO()) as out):
                    self.assertEqual(cli.main(["verify", tmp, "--header", str(header),
                                               "--target-compile", "--json"]), 0)
                data = json.loads(out.getvalue())
                self.assertEqual(data["check_statuses"]["target_compile"], "UNKNOWN")
                self.assertFalse(data["all_requested_checks_passed"])

    def test_cli_default(self):
        data = self.verify(enabled=False)
        self.assertNotIn("target_compile", data)
        self.assertEqual(data["check_statuses"]["target_compile"], "SKIPPED")
        self.assertTrue(data["all_requested_checks_passed"])

    def test_missing(self):
        for hal in (True, False):
            data = self.verify(hal=hal)
            self.assertTrue(data["ok"], data)
            self.assertEqual(data["target_compile"]["status"], "toolchain_missing")
            self.assertEqual(data["check_statuses"]["target_compile"], "UNAVAILABLE")
            self.assertFalse(data["all_requested_checks_passed"])
            self.assertIn("未完成目标芯片交叉编译", data["target_compile"]["message"])

    def test_sdk_missing(self):
        for header in ("stm32f1xx.h", "ch32v20x.h", "driver/gpio.h", "freertos/task.h", "esp_err.h", "8051.h"):
            data = self.verify("gcc", f"fatal error: {header}: No such file or directory", hal=True)
            self.assertTrue(data["ok"], data)
            self.assertEqual(data["target_compile"]["status"], "sdk_headers_missing")
            self.assertEqual(data["check_statuses"]["target_compile"], "UNAVAILABLE")
            self.assertFalse(data["all_requested_checks_passed"])

    def test_success(self):
        data = self.verify("arm-none-eabi-gcc")
        self.assertTrue(data["ok"])
        self.assertEqual(data["target_compile"]["status"], "compiled")
        self.assertEqual(data["check_statuses"]["target_compile"], "PASS")
        self.assertTrue(data["all_requested_checks_passed"])

    def test_failure(self):
        for hal in (False, True):
            for reason in ("error: expected expression", "fatal error: board.h: No such file or directory"):
                data = self.verify("gcc", reason, hal)
                self.assertFalse(data["ok"])
                self.assertEqual(data["verification_level"], "failed")
                self.assertEqual(data["target_compile"]["status"], "compile_failed")
                self.assertEqual(data["check_statuses"]["target_compile"], "FAIL")
                self.assertFalse(data["all_requested_checks_passed"])
                self.assertIn("TARGET_COMPILE_FAILED", str(data))
