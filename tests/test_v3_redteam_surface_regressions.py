"""Offline boundary regressions. All inputs, credentials and projects are synthetic."""

from __future__ import annotations

import http.client
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda import cli_probe, eda_bridge, llm_client as llm, pin_overrides as pins
from pinbridge_eda import firmware_gen as firmware, mcp_server as mcp
from pinbridge_eda.firmware import storage_and_gate
from pinbridge_eda.web import service
from pinbridge_eda.web.services import analysis_pcb, environment


def _analysis():
    return {
        "project_name": "Demo",
        "mcu": {
            "designator": "U1", "name": "DemoMCU", "footprint": "DemoPackage",
            "pins": [{"pin_num": "1", "pin_name": "IO1", "net": "LED", "role": "LED"}],
        },
    }


class PinOverrideTests(unittest.TestCase):
    def test_corrupt_records_and_pin_items(self):
        board = _analysis()
        board["mcu"]["pins"].extend([12, "broken", None])
        saved = pins.sanitize_override_entries(board, [{"pin_num": "1", "confirmed": True}])
        self.assertEqual(pins.apply_pin_overrides_to_analysis(board, saved)[1]["applied_count"], 1)
        for bad in ([1], "broken", 1):
            rows = pins.build_pin_review_rows(board, bad)
            self.assertIsNone(rows["updated_at"])
            self.assertEqual(rows["summary"]["total"], 1)
            for damaged in ({"mcu": bad}, {"mcu": {"pins": bad}}):
                self.assertFalse(pins.build_pin_review_rows(damaged, saved)["rows"])
                self.assertFalse(pins.sanitize_override_entries(damaged, [])["entries"])
                self.assertEqual(pins.apply_pin_overrides_to_analysis(damaged, saved)[1]["applied_count"], 0)

    def test_blank_and_colliding_numbers_cannot_be_confirmed_or_replayed(self):
        board = _analysis()
        edits = [{"pin_num": n, "role": "BUTTON"} for n in ("1", " ")]
        saved = pins.sanitize_override_entries(board, edits)
        original = board["mcu"]["pins"][0]
        board["mcu"]["pins"].extend([dict(original, pin_num=" 1 ", net="OTHER"), dict(original, pin_num=" ")])
        self.assertFalse(pins.sanitize_override_entries(board, edits)["entries"])
        saved["entries"][""] = dict(saved["entries"]["1"], pin_num=" ")
        review = pins.build_pin_review_rows(board, saved)
        self.assertFalse(review["summary"]["user_overridden_count"])
        self.assertEqual(pins.apply_pin_overrides_to_analysis(board, saved)[1]["applied_count"], 0)

    def test_boolean_fields_and_exact_net_truth(self):
        board = _analysis()
        pin = board["mcu"]["pins"][0]
        pin.update(pin_name=" IO1\t", net=' LED*/"\\\n')
        for flag in ("false", "0", False, 0):
            raw = {"pin_num": "1", "confirmed": flag, "exclude_bringup": flag}
            self.assertFalse(pins.sanitize_override_entries(board, [raw])["entries"])
            saved = pins.sanitize_override_entries(board, [dict(raw, confirmed=True, net="other")])
            entry = saved["entries"]["1"]
            self.assertIs(entry["exclude_bringup"], False)
            self.assertEqual((entry["net"], entry["pin_name"]), (pin["net"], pin["pin_name"]))
            entry["exclude_bringup"] = flag
            self.assertFalse(pins.build_pin_review_rows(board, saved)["rows"][0]["exclude_bringup"])
            self.assertFalse(pins.apply_pin_overrides_to_analysis(board, saved)[1]["excluded_count"])
            entry["net"] = pin["net"].strip()
            self.assertEqual(pins.apply_pin_overrides_to_analysis(board, saved)[1]["stale_count"], 1)


class BridgeTests(unittest.TestCase):
    def test_no_window_even_on_timeout_cleanup(self):
        with (patch.object(cli_probe, "os") as windows,
              patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
              patch.object(subprocess, "Popen") as popen, patch.object(subprocess, "run") as cleanup):
            windows.name = "nt"
            popen.return_value.communicate.side_effect = subprocess.TimeoutExpired("stub", 1)
            with self.assertRaises(subprocess.TimeoutExpired):
                cli_probe._capture(["stub"], 1)
            for call in (popen, cleanup):
                self.assertEqual(call.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)

    def test_cmd_fallback_filters_both_path_and_arguments(self):
        with patch.object(cli_probe, "os") as windows, patch.object(cli_probe, "_capture", return_value=(0, "", "")) as run:
            windows.name = "nt"
            for ch in '&|<>^%!\r\n\x00"':
                for name, arg in (("demo" + ch, "safe"), ("demo", "arg" + ch)):
                    run.reset_mock()
                    cli_probe._run_cli_raw(Path(name), ["doc", arg])
                    self.assertFalse(any(c.args[0][0] == "cmd" for c in run.call_args_list))
            run.reset_mock()
            cli_probe._run_cli_raw(Path("demo folder") / "stub.exe", ["session", "list"])
            self.assertEqual(run.call_args.args[0][:2], ["cmd", "/c"])

    def test_snapshot_versions_and_null_collections(self):
        empty = {"commands": None, "global_flags": None}
        with self.assertRaises(ValueError):
            cli_probe.diff_cli_snapshots(dict(empty, schema_version=True), empty)
        self.assertFalse(cli_probe.diff_cli_snapshots(empty, {"commands": []})["summary"]["has_changes"])
        cmd = {"commands": [{"path": "info", "options": None}]}
        self.assertFalse(cli_probe.diff_cli_snapshots(cmd, {"commands": ["info"]})["summary"]["has_changes"])

    def test_invalid_sessions_rejected_before_cli(self):
        with patch.object(eda_bridge, "_require_cli") as find, patch.object(eda_bridge, "run_cli_command") as run:
            for sid in ("", "  ", " --help", "-x", None, "bad\x00id"):
                for fn, args in ((eda_bridge.invoke, ("",)), (eda_bridge.close_session, ()),
                                 (eda_bridge.highlight_targets, ())):
                    with self.assertRaises(eda_bridge.LcedaBridgeError):
                        fn(sid, *args)
            find.assert_not_called()
            run.assert_not_called()

    def test_single_highlight_targets_stay_whole(self):
        with patch.object(eda_bridge, "invoke", return_value={}) as invoke:
            res = eda_bridge.highlight_targets("session", "U12", "U12.1", "LED", "id2")
            self.assertEqual(res["total_targets"], 4)
            self.assertEqual(invoke.call_args.kwargs["args"], {
                "components": ["U12"], "pins": ["U12.1"], "nets": ["LED"], "primitiveIds": ["id2"], "zoom": True,
            })

    def test_web_highlight_also_preserves_whole_targets(self):
        with (patch.object(service, "list_sessions", return_value=[{"sessionId": "demo", "path": "board"}]),
              patch.object(service, "ensure_schematic_open", return_value={"alreadyOpen": True}),
              patch.object(service, "highlight_targets", return_value={}) as send,
              patch.object(service, "bring_lceda_window_to_front")):
            service.run_highlight(" U12 ", "U12.1", "LED")
            send.assert_called_once_with("demo", components=["U12"], pins=["U12.1"], nets=["LED"], zoom=True)
            with self.assertRaises(ValueError):
                service.run_highlight(components=123)


class ModelTests(unittest.TestCase):
    url = "https://demo.invalid/v1"
    key = "synthetic-opaque-credential"

    def setUp(self):
        for target, attr, name in ((urllib.request, "build_opener", "build"), (llm, "_open_url", "direct"),
                                   (llm.time, "sleep", "sleep"), (service, "load_models_store", "store")):
            mock = patch.object(target, attr)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.store.return_value = {"configured": []}
        self.open = self.build.return_value.open

    def chat(self, **kwargs):
        return llm.chat_completion(self.url, self.key, "demo", [], **kwargs)

    def test_invalid_url_or_header_never_reaches_transport(self):
        for url, key in [("file:///demo", self.key), ("ftp://demo.invalid", self.key),
                         ("http:///empty", self.key), ("https://[bad", self.key),
                         ("https://:80", self.key), ("http://demo.invalid:99999", self.key),
                         ("https://bad host", self.key), ("https://bad%0ahost", self.key), (self.url + "\nother", self.key),
                         (self.url, self.key + "\r\n other"), (self.url, self.key + "\x00")]:
            with self.subTest(url=url):
                with self.assertRaises(llm.LlmClientError) as error:
                    llm.chat_completion(url, key, "demo", [])
                self.assertNotIn(self.key, str(error.exception))
                self.assertTrue(llm.discover_models(url, key)["fallback"])
        self.open.assert_not_called()
        self.direct.assert_not_called()

    def test_subscription_and_protocol_normalization(self):
        for key in (' "BearER  SK-SP-demo" ', "Bearer 'sK-sp-fixture'", "'sk-sp-demo'"):
            self.assertTrue(llm.is_subscription_api_key(key))
        for path in ("/api//coding/v3", "/api/./coding/v3", "/api/%63oding/v3",
                     "/api/temp/%2e%2e/coding/v3", "/apps/%61nthropic"):
            self.assertTrue(llm.is_subscription_endpoint(self.url + path))
        self.assertTrue(llm._is_native_anthropic_endpoint(self.url + "/apps//./%61nthropic"))
        self.assertTrue(llm.is_subscription_endpoint("https://%63oding.dashscope.invalid/v1"))
        self.assertFalse(llm.is_subscription_endpoint(self.url + "/other?path=/api/coding/v3"))
        self.assertFalse(llm.is_subscription_api_key("Bearer sk-normal"))

    def test_discovery_direct_mode_does_not_inherit_proxy(self):
        self.open.return_value = io.BytesIO(b'{"data":[{"id":"demo"}]}')
        result = llm.discover_models(self.url, self.key, proxy_url="")
        self.assertEqual(result["models"], ["demo"])
        self.direct.assert_not_called()
        self.assertEqual(self.build.call_args.args[0].proxies, {})
        self.direct.return_value = io.BytesIO(b'["managed"]')
        self.assertEqual(llm.discover_models(self.url, self.key)["models"], ["managed"])

    def test_http_protocol_exceptions_are_wrapped_and_redacted(self):
        for cls in (http.client.BadStatusLine, http.client.InvalidURL, http.client.LineTooLong):
            with self.subTest(error=cls):
                self.open.side_effect = cls(self.key)
                self.direct.side_effect = cls(self.key)
                with self.assertRaises(llm.LlmClientError) as error:
                    self.chat(retry_policy="none")
                self.assertNotIn(self.key, str(error.exception))
                result = llm.discover_models(self.url, self.key)
                self.assertTrue(result["fallback"])
                self.assertNotIn(self.key, json.dumps(result))

    def test_sse_error_redaction_with_and_without_content_type(self):
        for native in (True, False):
            for streaming in (True, False):
                body = io.BytesIO(f'data: {{"error":{{"message":"{self.key}"}}}}\n'.encode())
                if streaming:
                    body.headers = {"Content-Type": "text/event-stream"}
                self.open.return_value = body
                with self.assertRaises(llm.LlmClientError) as error:
                    self.chat(protocol="anthropic" if native else "openai")
                self.assertNotIn(self.key, str(error.exception))
                self.assertIn("[REDACTED]", str(error.exception))
        for field in ("api_key", "apikey", "key", "access_token", "TOKEN"):
            safe = llm._sanitize_secret(f"sk-ant-test?{field}=hidden%20value&next=ok")
            self.assertNotIn("hidden", safe)
            self.assertNotIn("sk-ant-test", safe)
            self.assertIn("&next=ok", safe)

    def test_reject_corrupt_or_truncated_json_and_sse(self):
        for body in (b'{"choices":[{"message":{"content":"\xff"}}]}', b'{"choices":',
                     b'data: {"choices":[{"delta":{"content":"half"}}]}\n',
                     b'data: {broken}\ndata: [DONE]\n', b'data: {"model":"\xff"}\ndata: [DONE]\n',
                     b'data: {"choices":[{"finish_reason":"length"}]}\ndata: [DONE]\n'):
            self.open.return_value = io.BytesIO(body)
            with self.subTest(body=body), self.assertRaises(llm.LlmClientError):
                self.chat()
        self.direct.return_value = io.BytesIO(b'["bad\xff"]')
        self.assertTrue(llm.discover_models(self.url, self.key)["fallback"])

    def test_truncated_http_error_body_and_retry_limits(self):
        class BrokenBody(io.BytesIO):
            def read(self, *args):
                raise http.client.IncompleteRead(b"partial")

        self.open.side_effect = urllib.error.HTTPError(self.url, 401, "error", {}, BrokenBody())
        with self.assertRaisesRegex(llm.LlmClientError, "401"):
            self.chat()
        self.open.assert_called_once()
        self.open.reset_mock()
        self.open.side_effect = [urllib.error.HTTPError(self.url, 503, "error", {}, BrokenBody()),
                                 io.BytesIO(b'{"choices":[{"message":{"content":"OK"}}]}')]
        self.assertEqual(self.chat()["content"], "OK")
        self.assertEqual(self.open.call_count, 2)
        self.open.reset_mock()
        self.open.side_effect = urllib.error.URLError(TimeoutError())
        with self.assertRaises(llm.LlmClientError):
            self.chat(retry_policy="none")
        self.open.assert_called_once()

    def test_web_model_actions_validate_and_redact(self):
        payload = {"action": "test", "preset": "deepseek", "base_url": "file:///demo", "api_key": self.key}
        with patch.object(service, "make_openai_client") as factory, patch.object(service, "save_models_store") as save:
            self.assertFalse(service.mutate_models(payload)["ok"])
            factory.assert_not_called()
            with self.assertRaises(ValueError):
                service.mutate_models(dict(payload, action="save"))
            save.assert_not_called()
            factory.side_effect = llm.LlmClientError(f"test {self.key} ?token=hidden")
            result = service.mutate_models(dict(payload, base_url=self.url))
            self.assertFalse(result["ok"])
            for secret in (self.key, "hidden"):
                self.assertNotIn(secret, json.dumps(result))

    def test_web_test_cannot_send_an_environment_key_to_a_custom_url(self):
        payload = {"action": "test", "preset": "deepseek", "base_url": self.url}
        with patch.object(service, "make_openai_client") as factory:
            self.assertFalse(service.mutate_models(payload)["ok"])
            factory.assert_not_called()
            factory.return_value.return_value = {"model": self.key, "content": "OK " + self.key}
            result = service.mutate_models(dict(payload, api_key=self.key))
            self.assertNotIn(self.key, json.dumps(result))
        with patch.object(service, "discover_models", return_value={"message": self.key, "error": self.key}):
            self.assertNotIn(self.key, json.dumps(service.discover_models_for_web(dict(payload, api_key=self.key))))

    def test_model_urls_keep_query_and_auth_is_not_forwarded(self):
        self.direct.return_value = io.BytesIO(b'["demo"]')
        llm.discover_models(self.url + "?api-version=3", self.key, protocol="anthropic")
        req = self.direct.call_args.args[0]
        self.assertEqual(req.full_url, self.url + "/models?api-version=3")
        self.assertEqual(req.unredirected_hdrs["X-api-key"], self.key)
        self.open.return_value = io.BytesIO(b'{"choices":[{"message":{"content":"ok"}}]}')
        llm.chat_completion(self.url + "?api-version=3", self.key, "demo", [])
        req = self.open.call_args.args[0]
        self.assertEqual(req.full_url, self.url + "/chat/completions?api-version=3")
        self.assertEqual(req.unredirected_hdrs["Authorization"], "Bearer " + self.key)

    def test_saved_query_credentials_masked_but_unchanged_on_edit(self):
        url = self.url + "?key=query-secret&version=1"
        self.store.return_value = {"configured": [{
            "id": "demo", "kind": "custom", "preset": "demo", "name": "demo", "api_key": self.key,
            "base_url": url, "models": ["demo"],
        }]}
        public = service.get_models_state()
        self.assertNotIn("query-secret", json.dumps(public))
        masked = public["configured"][0]["base_url"]
        payload = {"id": "demo", "kind": "custom", "custom_id": "demo", "base_url": masked}
        with patch.object(service, "discover_models", return_value={}) as discover:
            service.discover_models_for_web(payload)
            self.assertEqual(discover.call_args.args[0], url)
        with patch.object(service, "save_models_store") as save:
            service.mutate_models(payload)
            self.assertEqual(save.call_args.args[0]["configured"][0]["base_url"], url)
        plain = self.url + "/users/team/v2"
        self.store.return_value["configured"][0]["base_url"] = plain
        self.assertEqual(service.get_models_state()["configured"][0]["base_url"], plain)

    def test_runtime_secret_redacted_before_truncating_preview(self):
        content = "x" * 1989 + self.key
        with patch.dict(os.environ, {"DEMO_API_KEY": self.key}):
            result = llm.enhance_with_verification_loop(_analysis(), lambda _: {"content": content}, max_retries=0)
        self.assertNotIn(self.key[:10], result["trace"]["rounds"][0]["raw_output_preview"])
        self.assertNotIn("proxy-secret", llm._sanitize_secret("https://user:proxy-secret@proxy.invalid/"))


class McpFrameTests(unittest.TestCase):
    @staticmethod
    def exchange(data):
        output = io.BytesIO()
        with patch.object(mcp.sys, "stdin", io.BytesIO(data)), patch.object(mcp.sys, "stdout", output):
            mcp.serve_mcp_stdio()
        return output.getvalue()

    def test_header_order_sticky_packets_short_reads_and_large_ndjson(self):
        class ShortReads(io.BytesIO):
            def read(self, n):
                return super().read(min(n, 2))

        payload = '{"id":"汉"}'.encode()
        frame = (b"Content-Type: application/json\r\nX-Extra: 1\r\ncontent-length: "
                 + str(len(payload)).encode() + b"\r\n\r\n" + payload)
        large = json.dumps({"text": "a" * 16000}).encode()
        stream = ShortReads(frame + frame + large + b"\n")
        for _ in range(2):
            self.assertEqual(mcp._read_message_frame(stream), (payload, "content-length", None))
        self.assertEqual(mcp._read_message_frame(stream), (large, "ndjson", None))
        self.assertEqual(mcp._read_message_frame(stream), (None, "ndjson", None))

    def test_bad_length_header_limits_and_truncation(self):
        for raw in (b"Content-Length: 5\r\n\r\n{}", b"Content-Type: text/plain\r\n\r\n",
                    b"Content-Length: 2\nContent-Length: 2\n\n{}", b"Content-Length: 2\n",
                    b"X-A: " + b"x" * 9000 + b"\nContent-Length: 2\n\n{}",
                    b"Content-Length: 2\nX-B: " + b"x" * 9000 + b"\n\n{}",
                    b"Content-Length: 2\n" + b"X-A: 1\n" * 100 + b"\n{}"):
            with self.subTest(sample=raw[:24]):
                body, mode, error = mcp._read_message_frame(io.BytesIO(raw))
                self.assertIsNone(body)
                self.assertEqual(mode, "content-length")
                self.assertIn(error["error"]["code"], (-32700, -32600))
        for value in (b"0", b"-1", b"+1", b"1_0", b"?", b"9" * 5000, str(mcp.MAX_FRAME_BYTES + 1).encode()):
            output = self.exchange(b"Content-Length: " + value + b'\r\n\r\n{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
            response = io.BytesIO(output)
            body, mode, error = mcp._read_message_frame(response)
            self.assertEqual(mode, "content-length")
            self.assertIsNone(error)
            self.assertIn("error", json.loads(body))
            self.assertEqual(response.read(), b"")

    def test_batches_invalid_objects_and_stdout_framing(self):
        ping = {"jsonrpc": "2.0", "method": "ping", "id": 1}
        notify = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        messages = [[], [notify, notify], [ping, notify, None, dict(ping, id=True)],
                    dict(ping, id="\ud800"), dict(ping, params=False)]
        data = b"[" * 2000 + b"]" * 1999 + b"\n" + b"\n".join(json.dumps(m).encode() for m in messages)
        replies = [json.loads(line) for line in self.exchange(data).splitlines()]
        self.assertEqual(len(replies), 5)
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertEqual(replies[1]["error"]["code"], -32600)
        self.assertEqual([r.get("error", {}).get("code") for r in replies[2]], [None, -32600, -32600])
        self.assertEqual(replies[3]["id"], "\ud800")
        self.assertEqual(replies[4]["error"]["code"], -32602)

    def test_malformed_arguments_do_not_dispatch_tools(self):
        with patch.object(mcp, "_execute_tool") as execute:
            for value in ([], False, "", None):
                req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "pinbridge_probe", "arguments": value}}
                self.assertEqual(mcp.handle_rpc_request(req)["error"]["code"], -32602)
            execute.assert_not_called()
        with (patch.object(mcp, "generate_firmware_bundle") as generate,
              patch.object(mcp, "_enforce_isolated_out_dir"), self.assertRaises(mcp.McpProtocolError)):
            mcp._execute_tool("pinbridge_generate_draft", {"project_path": "demo", "out_dir": "out",
                                                          "allow_warnings": "false"})
        generate.assert_not_called()


class TemporaryProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = self.root / "board"
        self.project.mkdir()
        (self.project / "board.eprj3").write_text("{}", encoding="utf-8")
        self.out = self.root / "out"

    def directory_link(self, link, destination):
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(destination), str(link))
            self.addCleanup(link.rmdir)
        else:
            link.symlink_to(destination, target_is_directory=True)
            self.addCleanup(link.unlink)

    def test_prefixes_and_win32_component_aliases(self):
        for prefix in ("\\\\?\\", "\\\\.\\", "\\??\\", "//?/"):
            self.assertEqual(mcp._strip_win_ext_prefix(prefix + "Z:/board. /out "), r"Z:\board\out")
            self.assertEqual(mcp._strip_win_ext_prefix(prefix + "UnC/server/share/dir"), r"\\server\share\dir")
            if os.name == "nt":
                raw = prefix + str(self.project) + ". \\draft"
                with self.assertRaises(mcp.McpProtocolError) as caught:
                    mcp._enforce_isolated_out_dir(raw, [self.project])
                self.assertEqual(caught.exception.data["code"], "READONLY_PROJECT_GUARD_VIOLATION")
        self.assertFalse((self.project / "draft").exists())

    def test_output_directory_and_ancestors_cannot_redirect_writes(self):
        destination = self.root / "elsewhere"
        destination.mkdir()
        self.directory_link(self.out, destination)
        for path in (self.out, self.out / "sub" / "nested"):
            with self.assertRaises(mcp.McpProtocolError):
                mcp._enforce_isolated_out_dir(str(path), [self.project])
            with patch.object(firmware, "analyze_project", return_value=_analysis()), self.assertRaises(OSError):
                firmware.generate_firmware_bundle(self.project, path)
            with self.assertRaises(OSError):
                storage_and_gate._atomic_write_text(path / "report.md", "sample")
        self.assertFalse(list(destination.iterdir()))

    def test_output_files_and_hal_new_checked_before_first_write(self):
        for name in ("board_pins.h", "bringup_test.c", "report.md", "llm_trace.json",
                     "pinbridge_hal.h", "hal/generic.c", "hal/stm32_hal.c.new", "hal/Makefile.stm32.example"):
            target = self.out / name
            with (self.subTest(name=name), patch.object(Path, "is_symlink", lambda p: p == target),
                  patch.object(firmware, "analyze_project", return_value=_analysis()),
                  patch.object(firmware, "_FirmwareStage") as stage):
                with self.assertRaises(OSError):
                    firmware.generate_firmware_bundle(self.project, self.out, hal_target="stm32",
                                                      llm_client_fn=lambda _: {}, llm_targets=["report"])
                stage.assert_not_called()
                with self.assertRaises(OSError):
                    storage_and_gate._atomic_write_text(target, "sample")
        self.assertFalse(list(self.out.iterdir()))

    def test_mcp_diff_and_pcb_guard_existing_output_files(self):
        self.out.mkdir()
        for name, tool, params in (
            ("diff_summary.json", "pinbridge_diff", {"v1_path": str(self.project), "v2_path": str(self.project)}),
            ("crop_2_overlap.svg", "pinbridge_pcb_view", {"project_path": str(self.project)}),
        ):
            with (patch.object(Path, "is_symlink", lambda p: p == self.out / name),
                  patch.object(mcp, "write_diff_bundle") as diff, patch.object(mcp, "inspect_and_render_pcb_layout") as pcb):
                with self.assertRaises(mcp.McpProtocolError):
                    mcp._execute_tool(tool, dict(params, out_dir=str(self.out)))
                diff.assert_not_called()
                pcb.assert_not_called()

    def test_direct_writers_reject_shared_files(self):
        self.out.mkdir()
        original = self.project / "board.eprj3"
        (self.out / "diff_report.md").hardlink_to(original)
        (self.out / "pcb_overview.svg").hardlink_to(original)
        (self.out / "hal").mkdir()
        (self.out / "hal" / "generic.c.new").hardlink_to(original)
        with patch.object(mcp, "write_diff_bundle") as diff, self.assertRaises(mcp.McpProtocolError):
            mcp._execute_tool("pinbridge_diff", {"v1_path": str(self.project), "v2_path": str(self.project),
                                                "out_dir": str(self.out)})
        diff.assert_not_called()
        with self.assertRaises(PermissionError):
            storage_and_gate._guard_pcb_outputs(self.out, 8)
        with (patch.object(firmware, "analyze_project", return_value=_analysis()),
              patch.object(firmware, "_FirmwareStage") as stage, self.assertRaises(OSError)):
            firmware.generate_firmware_bundle(self.project, self.out, hal_target="ch32")
        stage.assert_not_called()
        self.assertEqual(original.read_text(encoding="utf-8"), "{}")

    def test_verify_reads_bom_and_converts_invalid_utf8(self):
        hdr, hal = self.root / "board.h", self.root / "hal.c"
        args = {"project_path": str(self.project), "header_path": str(hdr), "hal_source_path": str(hal)}
        hdr.write_text("header", encoding="utf-8-sig")
        hal.write_text("driver", encoding="utf-8-sig")
        with (patch.object(mcp, "analyze_project", return_value=_analysis()),
              patch.object(mcp, "verify_generated_header", return_value={"ok": True}) as verify,
              patch.object(mcp, "verify_hal_source", return_value={"ok": True}) as verify_hal,
              patch.object(mcp, "check_c_syntax", return_value={"ok": True}) as syntax):
            mcp._execute_tool("pinbridge_verify", args)
            self.assertEqual(verify.call_args.args[0], "header")
            self.assertEqual(verify_hal.call_args.args[0], "driver")
            syntax.side_effect = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad byte")
            for path in (None, hal, hdr):
                if path is not None:
                    path.write_bytes(b"\xff")
                with self.assertRaisesRegex(mcp.McpProtocolError, "UTF-8") as exc:
                    mcp._execute_tool("pinbridge_verify", args)
                self.assertEqual(exc.exception.code, -32602)

    def test_web_scan_prunes_directory_links_and_rejects_nul(self):
        self.out.mkdir()
        (self.out / "external").touch()
        self.directory_link(self.project / "linked", self.out)
        with patch.object(environment, "MAX_PROJECT_FILES", 1):
            self.assertEqual(environment.validate_project_path(str(self.project)), self.project)
            (self.project / "ordinary").touch()
            with self.assertRaises(ValueError):
                environment.validate_project_path(str(self.project))
        with self.assertRaisesRegex(ValueError, "空字符"):
            environment.validate_project_path(str(self.project) + "\x00")

    def test_junction_is_not_an_svg_session(self):
        (self.project / "pcb_overview.svg").touch()
        self.directory_link(self.out, self.project)
        with self.assertRaises(PermissionError):
            analysis_pcb._checked_svg(self.out, "pcb_overview.svg")

    def test_static_status_never_starts_a_process_even_with_cached_probe(self):
        with (patch.object(service, "find_lceda_cli", return_value=self.root / "stub"),
              patch.object(service, "load_models_store", return_value={"configured": []}),
              patch.object(service, "_read_recent_projects", return_value=[]),
              patch.object(service, "list_public_examples", return_value=[]),
              patch.object(service, "run_cli_command", return_value={}) as command,
              patch.object(service, "list_sessions", return_value=[]) as sessions,
              patch.object(environment, "_EDA_PROBE_CACHE", None),
              patch.object(subprocess, "Popen") as popen, patch.object(subprocess, "run") as run):
            self.assertTrue(service.probe_eda_status(probe=True)["probed"])
            self.assertIs(service.get_status()["eda"]["probed"], False)
            command.assert_called_once()
            sessions.assert_called_once()
            popen.assert_not_called()
            run.assert_not_called()

    def test_trace_omits_client_exception_text_and_credentials(self):
        def client(_messages):
            raise RuntimeError("opaque-client-credential ?access_token=hidden")

        with (patch.object(firmware, "analyze_project", return_value=_analysis()),
              patch.object(firmware, "check_c_syntax", return_value={"ok": True, "errors": []}),
              patch.object(firmware, "render_markdown_report", return_value="report")):
            result = firmware.generate_firmware_bundle(self.project, self.out, llm_client_fn=client,
                                                        llm_targets=["bringup", "report"])
        self.assertFalse(result["ok"])
        trace = (self.out / "llm_trace.json").read_text(encoding="utf-8")
        for secret in ("opaque-client-credential", "hidden"):
            self.assertNotIn(secret, trace)
        for name in ("source_rounds", "report_rounds"):
            self.assertTrue(json.loads(trace)[name][0]["fallback"])
            self.assertIn("RuntimeError", json.loads(trace)[name][0]["error"])


class FirmwareRenderingTests(unittest.TestCase):
    def test_literal_controls_use_fixed_width_escapes(self):
        value = '"\\\r\n\t\x0012\x1fa\x7f'
        self.assertEqual(firmware._c_string_literal(value), r'"\"\\\r\n\t\00012\037a\177"')
        self.assertNotIn("??/", firmware._c_string_literal("??/"))
        self.assertNotIn("??/", firmware._c_string_literal("???/"))

    def test_comment_boundaries_in_header_bringup_and_banner(self):
        marker = "*/\r\n#define UNEXPECTED 1\n/*"
        board = _analysis()
        board["project_name"] += marker
        mcu = board["mcu"]
        for name in ("designator", "name", "footprint"):
            mcu[name] += marker
        pin = mcu["pins"][0]
        pin.update(net="LED" + marker, pin_name="IO" + marker,
                   peers=[{"designator": "D1", "pin_num": "1", "name": marker}])
        mcu["pins"].append(dict(pin, pin_num="B" + marker, role="GPIO"))
        for role in ("LED", "BUTTON"):
            pin["role"] = role
            header = firmware.render_board_pins_h(board)
            source = firmware.render_bringup_test_c(board)
            banner = firmware.prepend_llm_source_banner("int main(void) { return 0; }", marker)
            for text in (header, source, banner):
                self.assertIn("UNEXPECTED", text)
                self.assertNotIn("\n#define UNEXPECTED", text)
                self.assertNotIn("\r", text)
                outside_literals = re.sub(r'"(?:\\.|[^"\\])*"', '""', text)
                for line in outside_literals.splitlines():
                    if "#define UNEXPECTED" in line:
                        self.assertNotIn("*/", line.rsplit("#define UNEXPECTED", 1)[0])
            self.assertIn(firmware._c_string_literal(pin["net"]), header)
            self.assertEqual(pin["net"], "LED" + marker)
