"""嘉立创EDA专业版（lceda-pro）CLI 环境与 API 元数据探测工具。"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pinbridge_eda.verifier import detect_c_compiler_info


def _default_cli_candidates() -> tuple[Path, ...]:
    """按操作系统构建嘉立创EDA专业版（lceda-pro）及国际版（easyeda-pro）候选安装路径。"""
    if sys.platform == "win32":
        local_app = Path(os.environ.get("LOCALAPPDATA", ""))
        prog_files = Path(os.environ.get("ProgramFiles", ""))
        prog_x86 = Path(os.environ.get("ProgramFiles(x86)", ""))
        candidates: list[Path] = []
        if str(local_app):
            candidates.extend(
                [
                    local_app / "Programs" / "lceda-pro" / "lceda-pro.exe",
                    local_app / "Programs" / "easyeda-pro" / "easyeda-pro.exe",
                ]
            )
        for root in (prog_files, prog_x86):
            if str(root):
                candidates.extend(
                    [
                        root / "lceda-pro" / "lceda-pro.exe",
                        root / "easyeda-pro" / "easyeda-pro.exe",
                        root / "EasyEDA-Pro" / "easyeda-pro.exe",
                    ]
                )
        return tuple(candidates)

    if sys.platform == "darwin":
        return (
            Path("/Applications/lceda-pro.app/Contents/MacOS/lceda-pro"),
            Path("/Applications/easyeda-pro.app/Contents/MacOS/easyeda-pro"),
        )

    return (
        Path("/usr/bin/lceda-pro"),
        Path("/usr/bin/easyeda-pro"),
        Path("/usr/local/bin/lceda-pro"),
        Path("/usr/local/bin/easyeda-pro"),
        Path("/opt/lceda-pro/lceda-pro"),
        Path("/opt/easyeda-pro/easyeda-pro"),
        Path("/snap/bin/lceda-pro"),
        Path("/snap/bin/easyeda-pro"),
    )


DEFAULT_CLI_CANDIDATES = _default_cli_candidates()


def find_lceda_cli() -> Path | None:
    """按环境变量、PATH 与跨平台安装路径顺序定位嘉立创EDA专业版/国际版 CLI 可执行文件。"""
    for env_key in ("LCEDA_PRO_CLI", "EASYEDA_PRO_CLI", "EASYEDA_PRO_CLIENT"):
        env_path = os.environ.get(env_key)
        if env_path:
            candidate = Path(env_path.strip().strip('"').strip("'"))
            if candidate.is_file():
                return candidate

    for cmd_name in ("lceda-pro", "easyeda-pro"):
        resolved = shutil.which(cmd_name)
        if resolved:
            return Path(resolved)

    for candidate in _default_cli_candidates():
        if str(candidate) and candidate.is_file():
            return candidate

    return None


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gb18030", errors="replace")


def _redact_home(text: str) -> str:
    home = os.path.expanduser("~")
    if home and home != "~":
        # OSError and TimeoutExpired may quote filenames using repr().
        if "\\" in home:
            text = re.sub(re.escape(home.replace("\\", "\\\\")), "~", text, flags=re.I)
        text = re.sub(re.escape(home), "~", text, flags=re.I)
    return re.sub(r"(?i)(?:[a-z]:[\\/]+users[\\/]+|/(?:home|users)/)[^\\/\r\n]+", "~", text)


def _capture(command: list[str], timeout_sec: int) -> tuple[int, str, str]:
    if os.name != "nt":
        res = subprocess.run(command, capture_output=True, text=False, timeout=timeout_sec, check=False)
        return res.returncode, _decode(res.stdout), _decode(res.stderr)

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=False, creationflags=flags)
    try:
        stdout, stderr = proc.communicate(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        # A child may still own both pipe handles. Never wait indefinitely for EOF.
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2, check=False, creationflags=flags)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            proc.kill()
            proc.communicate(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass
        raise
    return proc.returncode, _decode(stdout), _decode(stderr)


def _run_cli_raw(cli_path: Path, args: list[str], timeout_sec: int = 15) -> tuple[int, str, str]:
    command = [str(cli_path), *args]
    if any("\x00" in part for part in command):
        return -1, "", "CLI 参数包含空字符"
    code, stdout, stderr = _capture(command, timeout_sec)
    readonly = args[-1:] == ["--help"] or args in (["doctor"], ["session", "list"]) or args[:1] == ["doc"]
    if os.name == "nt" and readonly and not (stdout.strip() or stderr.strip()):
        # list2cmdline 只转义 C 运行时参数，不能为 cmd.exe 转义元字符。
        if any(re.search(r'[&|<>^%!"\r\n]', part) for part in command):
            return code, stdout, stderr
        return _capture(["cmd", "/c", subprocess.list2cmdline(command)], timeout_sec)
    return code, stdout, stderr


def run_cli_command(
    cli_path: Path,
    args: list[str],
    expect_json: bool = True,
    timeout_sec: int = 30,
) -> dict[str, Any]:
    """运行单条 CLI 命令并解析标准 JSON 响应。"""
    try:
        code, stdout, stderr = _run_cli_raw(cli_path, args, timeout_sec=timeout_sec)
    except (subprocess.TimeoutExpired, OSError) as exc:
        timeout = isinstance(exc, subprocess.TimeoutExpired)
        error = f"CLI timeout after {timeout_sec}s" if timeout else _redact_home(str(exc))
        return {"args": args, "ok": False, "returncode": -1, "timeout": timeout,
                "error": error, "json": None, "stdout_preview": [], "stderr": error}
    out_text = stdout.strip()
    err_text = _redact_home(stderr.strip())

    parsed_json: Any = None
    if expect_json and out_text:
        try:
            parsed_json = json.loads(out_text)
        except json.JSONDecodeError:
            parsed_json = None

    return {
        "args": args,
        "returncode": code,
        "ok": code == 0 and (not expect_json or (isinstance(parsed_json, dict) and parsed_json.get("ok") is True)),
        "json": parsed_json,
        "stdout_preview": out_text.splitlines()[:6] if out_text else [],
        "stderr": err_text,
    }


def probe_environment() -> dict[str, Any]:
    """执行本机嘉立创EDA CLI 全链路只读诊断与本机 C 编译器探测。"""
    c_compiler = detect_c_compiler_info()
    cli_path = find_lceda_cli()
    if cli_path is None:
        return {
            "ok": False,
            "offline_ready": True,
            "error": "未找到 lceda-pro 或 easyeda-pro 可执行文件，请检查嘉立创EDA专业版安装或设置 LCEDA_PRO_CLI。",
            "cli_path": None,
            "c_compiler": c_compiler,
        }

    help_res = run_cli_command(cli_path, ["--help"], expect_json=False)
    version_line = help_res["stdout_preview"][0] if help_res["stdout_preview"] else ""

    doctor_res = run_cli_command(cli_path, ["doctor"], expect_json=True)
    netlist_doc_res = run_cli_command(cli_path, ["doc", "api", "SCH_Netlist"], expect_json=True)

    overall_ok = help_res["ok"] and doctor_res["ok"] and netlist_doc_res["ok"]
    return {
        "ok": overall_ok,
        "offline_ready": True,
        "cli_path": str(cli_path),
        "version_header": version_line,
        "doctor": doctor_res["json"] if isinstance(doctor_res.get("json"), dict) else doctor_res,
        "sch_netlist_api": netlist_doc_res["json"] or netlist_doc_res,
        "c_compiler": c_compiler,
    }


_COMMAND = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_FLAG_ROW = re.compile(
    r"(?P<signature>(?P<names>--?\w[\w-]*(?:,\s*--?\w[\w-]*)*)"
    r"(?:(?:=| )(?:<[^>]+>|\[[^]]+\]))?)(?:\s+(?P<description>.*))?", re.ASCII
)


def parse_cli_help(help_text: str) -> dict[str, Any]:
    """解析帮助文本，保留参数签名，按缩进展开命令组。"""
    lines = help_text.expandtabs().splitlines()
    header = next((line.strip() for line in lines if line.strip()), "")
    version = re.search(r"(?<!\d)\d+(?:\.\d+)+(?:[-+][\w.-]+)*", header)
    result: dict[str, Any] = {
        "version_header": header, "version": version.group() if version else "",
        "usage": "", "commands": [], "global_flags": [], "options": [],
    }
    section = ""
    groups: list[tuple[int, str]] = []
    current = None
    entry_indent = 0
    for line in lines:
        text = line.strip()
        if not text:
            continue
        indent = len(line) - len(line.lstrip())
        heading = re.fullmatch(r"([\w ][\w /-]*?)\s*[:：]\s*(.*)", text)
        if heading and (not heading[2] or heading[1].lower() == "usage" or indent == 0):
            section = "_".join(heading[1].lower().split())
            groups.clear()
            current = None
            if section == "usage":
                result["usage"] = heading[2]
            continue
        if section == "usage":
            result["usage"] = (result["usage"] + " " + text).strip()
            continue
        if section not in ("commands", "global_flags", "options"):
            continue

        if current and indent > entry_indent:
            current["description"] = (current["description"] + " " + text).strip()
            continue
        if section == "commands":
            while groups and groups[-1][0] >= indent:
                groups.pop()
            columns = re.split(r"\s{2,}", text, maxsplit=1)
            if len(columns) == 2:
                signature, description = columns
            else:
                signature, _, description = text.partition(" ")
            # Usage placeholders describe arguments, never command tokens.
            signature = re.split(r"\s+(?=[<\[])", signature, maxsplit=1)[0]
            if signature.endswith("/") and _COMMAND.fullmatch(signature[:-1]):
                groups.append((indent, signature[:-1]))
                current = None
                continue
            parts = signature.split()
            if not all(_COMMAND.fullmatch(part) for part in parts):
                continue
            path = " ".join([name for _, name in groups] + parts)
            current = {"path": path, "description": description}
        else:
            flag = _FLAG_ROW.fullmatch(text)
            if not flag:
                if current:
                    current["description"] += " " + text
                continue
            signature = flag["signature"]
            names = re.split(r",\s*", flag["names"])
            name = next((n for n in names if n.startswith("--")), names[0])
            current = {"name": name, "signature": signature, "description": flag["description"] or ""}
        entry_indent = indent
        result[section].append(current)
    return result


def _read_help(cli: Path, path: str, timeout_sec: int) -> tuple[int, str]:
    # Never replay usage examples or argument values from help text.
    try:
        code, out, err = _run_cli_raw(cli, [*path.split(), "--help"], timeout_sec=timeout_sec)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, _redact_home(str(exc))
    return code, _redact_home(out.strip() or err.strip())


def capture_cli_snapshot(
    cli_path: Path | None = None, *, timeout_sec: int = 15, max_commands: int = 64
) -> dict[str, Any]:
    """仅从根帮助中发现命令并采集各自的 --help。"""
    cli = cli_path or find_lceda_cli()
    snapshot: dict[str, Any] = {
        "schema_version": 1, "captured_at_utc": datetime.now(timezone.utc).isoformat(),
        "ok": False, "cli_name": _redact_home(cli.name) if cli else "",
        "cli_path_redacted": _redact_home(str(cli)) if cli else "",
        "version_header": "", "version": "", "root_help": "",
        "global_flags": [], "commands": [], "truncated": False,
    }
    if cli is None:
        snapshot["error"] = "未找到 lceda-pro 或 easyeda-pro 可执行文件。"
        return snapshot

    code, root = _read_help(cli, "", timeout_sec)
    snapshot["root_help"] = root
    if code or not root:
        snapshot["error"] = f"无法获取 CLI --help (returncode={code})"
        return snapshot
    parsed = parse_cli_help(root)
    for key in ("version_header", "version", "usage", "global_flags"):
        snapshot[key] = parsed[key]
    targets = {item["path"]: item["description"] for item in parsed["commands"]}
    for flag in parsed["global_flags"]:
        name = flag["name"]
        if name != "--help" and re.search(r"(?<!\w)--help\b", flag["description"]):
            targets[name] = flag["description"]

    snapshot["ok"] = True
    for path, description in targets.items():
        if len(snapshot["commands"]) >= max_commands:
            snapshot["truncated"] = True
            break
        code, help_text = _read_help(cli, path, timeout_sec)
        ok = code == 0 and bool(help_text)
        snapshot["commands"].append({
            "path": path, "description": description,
            "options": parse_cli_help(help_text)["options"] if ok else [],
            "help_text": help_text, "ok": ok, "returncode": code,
        })
        if not ok:
            snapshot["ok"] = False
    return snapshot


def _index(items: list | None, key: str) -> dict[str, dict]:
    if items is None:
        return {}
    if not isinstance(items, list):
        raise ValueError(f"快照字段应为包含 {key} 的列表")
    indexed = {}
    for item in items:
        if isinstance(item, str):
            item = {key: item}
        if not isinstance(item, dict) or not isinstance(item.get(key), str) or not item[key]:
            raise ValueError(f"快照条目缺少 {key}")
        indexed[item[key]] = item
    return indexed


def diff_cli_snapshots(old_snapshot: dict[str, Any], new_snapshot: dict[str, Any]) -> dict[str, Any]:
    """按命令路径与选项名称比较，忽略采集时间、安装路径及条目顺序。"""
    for snapshot in (old_snapshot, new_snapshot):
        if not isinstance(snapshot, dict) or "commands" not in snapshot:
            raise ValueError("无效的 CLI 快照")
        version = snapshot.get("schema_version", 1)
        if isinstance(version, bool) or version != 1:
            raise ValueError("不支持的 CLI 快照版本")
        if not snapshot.get("ok", True):
            raise ValueError(snapshot.get("error") or "CLI 快照采集失败")

    old_version, new_version = old_snapshot.get("version"), new_snapshot.get("version")
    result: dict[str, Any] = {
        "ok": True, "old_version": old_version, "new_version": new_version,
        "version_changed": old_version != new_version,
    }
    counts = {}
    for field, key in (("commands", "path"), ("global_flags", "name")):
        old = _index(old_snapshot.get(field, []), key)
        new = _index(new_snapshot.get(field, []), key)
        changed = []
        for name in sorted(old.keys() & new.keys()):
            before, after = old[name], new[name]
            if field == "global_flags":
                if before != after:
                    changed.append(name)
                continue
            previous = _index(before.get("options", []), "name")
            current = _index(after.get("options", []), "name")
            changes = {
                "options_added": sorted(current.keys() - previous.keys()),
                "options_removed": sorted(previous.keys() - current.keys()),
                "description_changed": before.get("description") != after.get("description"),
                "help_changed": before.get("help_text") != after.get("help_text"),
            }
            if any(changes.values()):
                changed.append({"path": name, **changes})
        result[field] = {
            "added": sorted(new.keys() - old.keys()), "removed": sorted(old.keys() - new.keys()),
            "changed": changed,
        }
        counts.update({f"{field}_{kind}": len(items) for kind, items in result[field].items()})
    result["summary"] = {**counts, "has_changes": result["version_changed"] or any(counts.values())}
    if old_snapshot.get("truncated") or new_snapshot.get("truncated"):
        result["truncated"] = True
    return result


def main(argv: list[str] | None = None) -> int:
    """CLI 入口：输出 UTF-8 JSON 探测结果。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="pinbridge-probe", description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--snapshot-cli", action="store_true", help="只读采集 CLI 帮助快照")
    mode.add_argument("--diff-snapshot", type=Path, metavar="OLD", help="将旧快照与当前 CLI 对比")
    parser.add_argument("--new-snapshot", type=Path, metavar="NEW", help="指定新快照以离线对比")
    parser.add_argument("--out", type=Path, help="另存 UTF-8 JSON")
    args = parser.parse_args(argv)
    if args.new_snapshot and not args.diff_snapshot:
        parser.error("--new-snapshot 需要 --diff-snapshot")
    if args.out and not (args.snapshot_cli or args.diff_snapshot):
        parser.error("--out 需要 --snapshot-cli 或 --diff-snapshot")
    if not args.snapshot_cli and not args.diff_snapshot:
        report = probe_environment()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1

    try:
        if args.diff_snapshot:
            old = json.loads(args.diff_snapshot.read_text(encoding="utf-8-sig"))
            new = (json.loads(args.new_snapshot.read_text(encoding="utf-8-sig"))
                   if args.new_snapshot else capture_cli_snapshot())
            report = diff_cli_snapshots(old, new)
        else:
            report = capture_cli_snapshot()
        output = json.dumps(report, ensure_ascii=False, indent=2)
        if args.out:
            args.out.write_text(output + "\n", encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": _redact_home(str(exc))}, ensure_ascii=False))
        return 1
    print(output)
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
