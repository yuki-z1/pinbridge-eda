"""Offline contract tests. No executable discovery, child processes or real snapshots."""
from __future__ import annotations

import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda import cli_probe as probe


ROOT_HELP = """Example CLI V4.1.126-beta
Usage:
  example [flags] <command>
Commands:
  session/
    list          Show sessions
                  including inactive sessions
  doc/            Reference
    api           Read documentation
  format/
    validate      Validate input
  open            Open a project
  invoke          Invoke an API
  stop            Stop the client
  bad&command     Ignore shell syntax
Future section:
  unknown         Ignore this
Global flags:
  -h, --help      Help
  --mcp           More information via
                  --mcp --help
  --config <dir>  Settings under /home/synthetic/config
"""
SUB_HELP = """Usage: example sub
Options:
  -o, --out <file>  Output file
                    encoded as UTF-8
  --verbose         Show detail
Examples:
  --ignored         Example
"""
CLI = Path("synthetic") / "bin" / "example.exe"


class ProbeTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("find_lceda_cli", CLI), ("_capture", None)):
            mock = patch.object(probe, name, return_value=value)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        home = patch.object(probe.os.path, "expanduser", return_value="synthetic")
        home.start()
        self.addCleanup(home.stop)

    def test_parse_groups_sections_and_wraps(self):
        parsed = probe.parse_cli_help(ROOT_HELP)
        self.assertEqual(parsed["version_header"], "Example CLI V4.1.126-beta")
        self.assertEqual(parsed["version"], "4.1.126-beta")
        self.assertEqual(parsed["usage"], "example [flags] <command>")
        commands = {c["path"]: c["description"] for c in parsed["commands"]}
        self.assertEqual(list(commands), ["session list", "doc api", "format validate", "open", "invoke", "stop"])
        self.assertEqual(commands["session list"], "Show sessions including inactive sessions")
        self.assertEqual(parsed["global_flags"][1]["description"], "More information via --mcp --help")
        sub = probe.parse_cli_help(SUB_HELP)
        self.assertEqual(sub["usage"], "example sub")
        self.assertEqual([o["name"] for o in sub["options"]], ["--out", "--verbose"])
        self.assertEqual(sub["options"][0]["description"], "Output file encoded as UTF-8")
        self.assertEqual(probe.parse_cli_help("")["commands"], [])

    def test_capture_runs_only_help_and_redacts_entire_result(self):
        self._capture.side_effect = [(0, ROOT_HELP, "")] + [(0, SUB_HELP + "synthetic/data", "")] * 7
        snapshot = probe.capture_cli_snapshot(timeout_sec=3)
        self.assertTrue(snapshot["ok"])
        self.assertEqual(snapshot["schema_version"], 1)
        self.assertFalse(snapshot["truncated"])
        paths = ["session list", "doc api", "format validate", "open", "invoke", "stop", "--mcp"]
        self.assertEqual([c["path"] for c in snapshot["commands"]], paths)
        self.assertEqual(snapshot["commands"][0]["options"][0]["name"], "--out")
        self.assertNotIn("synthetic", json.dumps(snapshot))
        self.assertEqual(self._capture.call_count, 1 + len(paths))
        for call, path in zip(self._capture.call_args_list, ["", *paths]):
            self.assertEqual(call.args, ([str(CLI), *path.split(), "--help"], 3))

    def test_nested_groups_and_placeholders_never_replay_arguments(self):
        help_text = """Example 3.2
Commands:
  alpha/
    beta/
      show <target> [flags]  Show a target
    inspect [file]  Inspect
Global flags:
  --adapter <mode> Try --adapter --help for details
  --output <path> Set destination
"""
        self._capture.side_effect = [(0, help_text, "")] + [(0, SUB_HELP, "")] * 3
        snapshot = probe.capture_cli_snapshot(max_commands=3)
        self.assertFalse(snapshot["truncated"])
        self.assertEqual([c.args[0][1:] for c in self._capture.call_args_list], [
            ["--help"], ["alpha", "beta", "show", "--help"], ["alpha", "inspect", "--help"],
            ["--adapter", "--help"],
        ])

    def test_redact_other_home_patterns(self):
        for home in (r"Z:\Users\demo", "/Users/demo", "/home/demo", "synthetic"):
            self.assertEqual(probe._redact_home(home + "/bin"), "~/bin")
        error = FileNotFoundError(2, "missing", r"Z:\Users\demo\file")
        self.assertNotIn("demo", probe._redact_home(str(error)))

    def test_missing_cli_and_limit(self):
        self.find_lceda_cli.return_value = None
        missing = probe.capture_cli_snapshot()
        self.assertFalse(missing["ok"])
        self.assertTrue(missing["error"])
        self._capture.assert_not_called()
        self._capture.side_effect = [(0, ROOT_HELP, ""), (0, "", SUB_HELP)]
        snapshot = probe.capture_cli_snapshot(CLI, max_commands=1)
        self.assertTrue(snapshot["truncated"])
        self.assertEqual(len(snapshot["commands"]), 1)
        self.assertEqual(snapshot["commands"][0]["help_text"], SUB_HELP.strip())
        self.assertEqual(self._capture.call_count, 2)

    def test_root_and_child_failure(self):
        self._capture.side_effect = [OSError("synthetic/file"), (0, ROOT_HELP, ""),
                                     subprocess.TimeoutExpired(["example"], 15)]
        failed = probe.capture_cli_snapshot()
        self.assertFalse(failed["ok"])
        self.assertNotIn("synthetic", json.dumps(failed))
        partial = probe.capture_cli_snapshot(max_commands=1)
        self.assertFalse(partial["ok"])
        self.assertFalse(partial["commands"][0]["ok"])
        self.assertEqual(partial["commands"][0]["returncode"], -1)

    def test_windows_empty_response_fallback(self):
        with patch.object(probe, "os") as windows:
            windows.name = "nt"
            for prefix in ([], ["open"], ["session", "list"], ["--mcp"]):
                args = [*prefix, "--help"]
                self._capture.side_effect = [(0, "", ""), (0, "help", "")]
                self.assertEqual(probe._run_cli_raw(CLI, args), (0, "help", ""))
                self._capture.assert_called_with(["cmd", "/c", subprocess.list2cmdline([str(CLI), *args])], 15)
            self._capture.reset_mock(side_effect=True)
            self._capture.return_value = (0, "", "")
            probe._run_cli_raw(CLI, ["open"])
            self._capture.assert_called_once_with([str(CLI), "open"], 15)

    def test_diff_by_path_and_flag(self):
        old = {"version": "1", "commands": [{"path": "gone"}, {
            "path": "doc api", "options": [{"name": "--old"}], "description": "a", "help_text": "aa",
        }], "global_flags": [{"name": "--removed"}, {"name": "--log", "description": "a"}]}
        new = deepcopy(old)
        new["captured_at_utc"] = "later"
        self.assertFalse(probe.diff_cli_snapshots(old, new)["summary"]["has_changes"])
        new.update(version="2", commands=[{"path": "extra"}, {
            "path": "doc api", "options": [{"name": "--new"}], "description": "b", "help_text": "bb",
        }], global_flags=[{"name": "--added"}, {"name": "--log", "description": "b"}])
        diff = probe.diff_cli_snapshots(old, new)
        self.assertTrue(diff["ok"])
        self.assertTrue(diff["version_changed"])
        self.assertEqual((diff["old_version"], diff["new_version"]), ("1", "2"))
        self.assertEqual(diff["commands"], {"added": ["extra"], "removed": ["gone"], "changed": [{
            "path": "doc api", "options_added": ["--new"], "options_removed": ["--old"],
            "description_changed": True, "help_changed": True,
        }]})
        self.assertEqual(diff["global_flags"], {"added": ["--added"], "removed": ["--removed"], "changed": ["--log"]})
        self.assertTrue(diff["summary"]["has_changes"])
        for field in ("commands", "global_flags"):
            for action in ("added", "removed", "changed"):
                self.assertEqual(diff["summary"][f"{field}_{action}"], 1)

    def run_main(self, *args):
        with redirect_stdout(io.StringIO()) as output:
            code = probe.main(list(args))
        return code, json.loads(output.getvalue())

    def test_no_args_keeps_environment_report(self):
        for ok in (True, False):
            report = {"ok": ok, "offline_ready": True}
            with patch.object(probe, "probe_environment", return_value=report) as env:
                self.assertEqual(self.run_main(), (0 if ok else 1, report))
                env.assert_called_once_with()

    def test_snapshot_and_live_or_offline_diff(self):
        old = {"ok": True, "version": "1", "commands": []}
        new = dict(old, version="2", root_help="帮助")
        with (patch.object(probe, "capture_cli_snapshot", return_value=new) as capture,
              patch.object(Path, "write_text", autospec=True) as write,
              patch.object(Path, "read_text", autospec=True, return_value=json.dumps(old)) as read):
            self.assertEqual(self.run_main("--snapshot-cli", "--out", "current.json"), (0, new))
            write.assert_called_once_with(Path("current.json"), json.dumps(new, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8")
            code, live = self.run_main("--diff-snapshot", "old.json")
            self.assertEqual(code, 0)
            self.assertTrue(live["version_changed"])
            self.assertEqual(capture.call_count, 2)
            capture.reset_mock()
            read.side_effect = [json.dumps(old), json.dumps(new)]
            args = ["--diff-snapshot", "old.json", "--new-snapshot", "new.json", "--out", "diff.json"]
            self.assertEqual(self.run_main(*args), (0, live))
            capture.assert_not_called()
            self.assertEqual(write.call_args.args[0], Path("diff.json"))
            self.assertEqual(json.loads(write.call_args.args[1]), live)

    def test_bad_snapshot_json_or_missing_file(self):
        for failure in (OSError("synthetic/file"), "bad json", "[]"):
            with patch.object(Path, "read_text", side_effect=['{"commands":[]}', failure]):
                code, report = self.run_main("--diff-snapshot", "old", "--new-snapshot", "new")
                self.assertNotEqual(code, 0)
                self.assertFalse(report["ok"])
                self.assertNotIn("synthetic", report["error"])
        self._capture.assert_not_called()
