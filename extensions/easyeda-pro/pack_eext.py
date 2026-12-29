"""Offline validation and reproducible packaging of the PinBridge-EDA extension."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import struct
import sys
import tempfile
import zipfile
import zlib
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    tomllib = None


EXT_DIR = Path(__file__).resolve().parent
REPO_ROOT = EXT_DIR.parents[1]
PYPROJECT = REPO_ROOT / "pyproject.toml"
ENTRY = "dist/index.js"
LOGO = "images/logo.png"
IFRAME = "iframe/index.html"
DEMO_MEDIA = ("images/demo_panel.png", "images/demo_check_hal.gif", "images/demo_pcb_zoom.gif")
MEDIA_LIMIT = 5 * 1024**2
FILES = sorted(("extension.json", ENTRY, IFRAME, LOGO, "images/logo.svg", *DEMO_MEDIA,
                "README.md", "BRIDGE_CONTRACT.md", "CHANGELOG.md", "LICENSE"))
ACTIONS = {"openLocalWorkbench", "inspectCurrentProject", "copyRepairBrief",
           "highlightConflictComponents", "runNativeDrcCheck", "showAboutPinBridge"}
HELPERS = {"activate", "assertLoopbackUrl", "detectHostCapabilities", "createBridgeClient",
           "createEasyEdaHostAdapter", "EXTENSION_METADATA"}
LOCAL_PATH = re.compile(r"(?i)\b[a-z]:[\\/]|[\\/](?:home|users)[\\/]|app[d]ata|file:[\\/]{2}")
CREDENTIAL = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
    r"|\b(?:sk-|gh[pousr]_|github_pat_)[\w-]{12,}|\bAKIA[A-Z0-9]{16}\b"
    r"|(?:api[_-]?key|access[_-]?token|secret[_-]?key)['\"]?\s*[=:]\s*['\"]?[a-z0-9._-]+"
    r"|\bbearer\s+[\w.-]{8,}", re.I,
)


def _project_version(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    if tomllib is not None:
        project = tomllib.loads(text).get("project")
        if isinstance(project, dict) and isinstance(project.get("version"), str):
            return project["version"]
    else:
        # Python 3.10 only needs this repository's single-line string in [project].
        in_project = False
        for line in text.splitlines():
            line = line.partition("#")[0].strip()
            if line.startswith("["):
                in_project = line == "[project]"
            elif in_project:
                match = re.fullmatch(r"""version\s*=\s*(['"])([^'"]+)\1""", line)
                if match:
                    return match[2]
    raise ValueError("pyproject.toml 缺少有效的 [project].version")


def _require(obj, key, kind=str):
    if not isinstance(obj, dict) or not isinstance(obj.get(key), kind):
        raise ValueError(f"缺少 {key} 或类型不正确")
    value = obj[key]
    if kind is str and key != "uuid" and not value.strip():
        raise ValueError(f"{key} 不能为空")
    return value


def _menu_actions(menus: dict) -> set[str]:
    ids = set()
    actions = set()

    def visit(items, depth=0):
        if not isinstance(items, list) or not items or depth > 2:
            raise ValueError("headerMenus 菜单列表为空、类型错误或层级过深")
        for item in items:
            menu_id = _require(item, "id")
            _require(item, "title")
            if menu_id in ids:
                raise ValueError(f"headerMenus 重复 id {menu_id}")
            ids.add(menu_id)
            if "menuItems" in item:
                if "registerFn" in item:
                    raise ValueError("menuItems 与 registerFn 互斥")
                yield from visit(item["menuItems"], depth + 1)
            else:
                yield _require(item, "registerFn")

    if set(menus) != {"home", "sch", "pcb"}:
        raise ValueError("headerMenus 应包含 home、sch、pcb 三个上下文")
    for context, items in menus.items():
        names = list(visit(items))
        expected = ACTIONS - {"highlightConflictComponents", "runNativeDrcCheck"} if context == "home" else ACTIONS
        if sorted(names) != sorted(expected):
            raise ValueError(f"headerMenus.{context} 的 registerFn 缺失、重复或未定义")
        actions.update(names)
    return actions


def _check_entry(script: str, actions: set[str]) -> None:
    # Check the shipped IIFE's explicit shorthand return object without executing JS.
    code = re.sub(r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\x60(?:\\.|[^\x60\\])*\x60""",
                  " ", script, flags=re.S)
    if not re.match(r"\s*var\s+edaEsbuildExportName\s*=\s*\(function\s*\(\s*\)\s*\{", code):
        raise ValueError("entry 需要 edaEsbuildExportName 经典脚本入口")
    result = re.search(r"\breturn\s*\{([^{}]*)\}\s*;\s*\}\)\(\);", code)
    if not result:
        raise ValueError("entry 缺少 IIFE 导出对象")
    names = [name.strip() for name in result[1].strip().rstrip(",").split(",")]
    if sorted(names) != sorted(actions | HELPERS):
        raise ValueError("entry 导出与 registerFn、辅助导出不一致")
    declared = set(re.findall(r"\bfunction\s+(\w+)\s*\([^()]*\)\s*\{", code[:result.start()]))
    missing = (actions | HELPERS) - {"EXTENSION_METADATA"} - declared
    if missing:
        raise ValueError("entry 缺少 registerFn 或辅助函数声明")
    if not re.search(r"\bconst\s+EXTENSION_METADATA\s*=", code[:result.start()]):
        raise ValueError("entry 缺少 EXTENSION_METADATA 声明")


def _check_gif(raw: bytes) -> None:
    if not 14 < len(raw) < MEDIA_LIMIT or raw[:6] not in (b"GIF87a", b"GIF89a") or raw[-1] != 0x3B:
        raise ValueError("GIF 文件大小、签名或结束字节无效")
    if not all(0 < side <= 4096 for side in struct.unpack_from("<HH", raw, 6)):
        raise ValueError("GIF 逻辑屏尺寸无效")


def _check_png(raw: bytes, *, demo: bool = False) -> None:
    if len(raw) >= MEDIA_LIMIT or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("PNG 文件过大或签名错误")
    pos = 8
    compressed = bytearray()
    while pos + 12 <= len(raw):
        length, tag = struct.unpack_from(">I4s", raw, pos)
        end = pos + 8 + length
        if end + 4 > len(raw) or zlib.crc32(raw[pos + 4:end]) != struct.unpack_from(">I", raw, end)[0]:
            raise ValueError("PNG 块不完整或 CRC 错误")
        data = raw[pos + 8:end]
        if pos == 8:
            if tag != b"IHDR" or length != 13:
                raise ValueError("PNG 缺少有效 IHDR")
            width, height = struct.unpack_from(">II", data)
            if demo:
                if not (400 <= width <= 4096 and 300 <= height <= 4096):
                    raise ValueError("PNG 演示图尺寸无效")
                if data[8:] not in (bytes((8, 2, 0, 0, 0)), bytes((8, 6, 0, 0, 0))):
                    raise ValueError("PNG 演示图应为非交错 8 位 RGB 或 RGBA")
            elif width != height or width < 500 or data[8:] != bytes((8, 6, 0, 0, 0)):
                raise ValueError("PNG 应为至少 500×500 的正方形、非交错 8 位 RGBA 图标")
            channels = 3 if data[9] == 2 else 4
        elif tag == b"IHDR":
            raise ValueError("PNG 重复 IHDR")
        elif tag == b"IDAT":
            compressed.extend(data)
        elif tag == b"IEND":
            if length or end + 4 != len(raw) or not compressed:
                raise ValueError("PNG 的 IDAT 或 IEND 无效")
            break
        pos = end + 4
    else:
        raise ValueError("PNG 缺少完整 IEND")

    # Bound decompression even if an unchecked image declares an enormous canvas.
    stride = width * channels + 1
    decoder = zlib.decompressobj()
    try:
        pixels = decoder.decompress(compressed, min(stride * height, 64 * 1024**2) + 1)
    except zlib.error as exc:
        raise ValueError("PNG 压缩数据无效") from exc
    if (not decoder.eof or decoder.unused_data or len(pixels) != stride * height
            or any(value > 4 for value in pixels[::stride])):
        raise ValueError("PNG 像素数据无效或过大")


PANEL_CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
             "connect-src http://127.0.0.1:* http://localhost:*; "
             "base-uri 'none'; form-action 'none'")


class _PanelMarkup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.policies = []
        self.scripts = 0
        self.in_head = self.in_script = False
        self.script = ""

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "head":
            self.in_head = True
        if tag == "meta" and self.in_head and (fields.get("http-equiv") or "").lower() == "content-security-policy":
            self.policies.append(fields.get("content"))
        if tag == "script":
            self.scripts += 1
            self.in_script = True
        if ("src" in fields or "srcset" in fields or (tag == "link" and "href" in fields)
                or any(key.startswith("on") for key in fields)):
            raise ValueError("iframe 禁止外部资源或额外脚本")

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False
        if tag == "script":
            self.in_script = False

    def handle_data(self, data):
        if self.in_script:
            self.script += data


def _check_iframe_html(text: str) -> None:
    panel = _PanelMarkup()
    panel.feed(text)
    panel.close()
    if panel.policies != [PANEL_CSP]:
        raise ValueError("iframe 缺少规定的 CSP")
    if panel.scripts != 1 or panel.in_script or not panel.script.strip():
        raise ValueError("iframe 需要恰好一个内联 script")
    if "http://127.0.0.1" not in panel.script or "assertLoopbackUrl" not in panel.script:
        raise ValueError("iframe 缺少回环地址校验")
    if "个人开源参赛作品" not in text:
        raise ValueError("iframe 缺少免责声明")
    plain = unescape(text)
    if LOCAL_PATH.search(plain) or CREDENTIAL.search(plain):
        raise ValueError("iframe 含本机路径或疑似凭据")
    plain = re.sub(r"""\bxmlns\s*=\s*(['"])http://www\.w3\.org/2000/svg\1""", "", plain)
    if re.search(r"@import\b|\burl\s*\(", plain, re.I):
        raise ValueError("iframe 禁止外部样式或资源")
    # Only allow literal origins, including the port wildcard in connect-src.
    plain = plain.replace(PANEL_CSP, "")
    for match in re.finditer(r"(?:https?:)?//", plain, re.I):
        origin = re.match(r"""http://(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?(?=[/\s'"<>]|$)""",
                          plain[match.start():])
        if not origin or not 1 <= int(origin[1] or 80) <= 65535:
            raise ValueError("iframe 禁止非回环或协议相对 URL")


def _read_package(root: Path) -> dict[str, bytes]:
    for folder in {root, REPO_ROOT}:
        if any(p.suffix.lower() == ".eext" for p in folder.rglob("*")):
            raise ValueError("仓库或扩展目录内有残留 .eext")
    contents = {}
    for name in FILES:
        path = root / name
        if not path.resolve().is_relative_to(root) or not path.is_file():
            raise ValueError(f"分发文件缺失或越出扩展目录 {name}")
        if name == LOGO or name in DEMO_MEDIA:
            if path.stat().st_size >= MEDIA_LIMIT:
                raise ValueError(f"{path.suffix[1:].upper()} 必须小于 5 MiB（{name}）")
            contents[name] = path.read_bytes()
            if name.endswith(".gif"):
                _check_gif(contents[name])
            else:
                _check_png(contents[name], demo=name != LOGO)
        else:
            # Normalize checkout line endings before scanning and archiving the same bytes.
            text = path.read_text(encoding="utf-8")
            if LOCAL_PATH.search(text) or CREDENTIAL.search(text):
                raise ValueError(f"{name} 含本机路径或疑似凭据")
            if name == IFRAME:
                _check_iframe_html(text)
            if name == "README.md":
                images = re.findall(r"!\[[^\]\n]*\]\(\./([^) \n]+)\)", text)
                for media in DEMO_MEDIA:
                    if media not in images:
                        raise ValueError(f"README.md 缺少图片引用 ./{media}")
            contents[name] = text.encode("utf-8")
    return contents


def _prepare(ext_dir, pyproject_path):
    contents = _read_package(Path(ext_dir).resolve())
    manifest = json.loads(contents["extension.json"])
    for key in ("name", "displayName", "description", "version", "publisher", "license",
                "homepage", "bugs", "categories"):
        _require(manifest, key)
    for key in ("activationEvents", "dependentExtensions"):
        _require(manifest, key, dict)
    _require(_require(manifest, "engines", dict), "eda")
    repository = _require(manifest, "repository", dict)
    _require(repository, "type")
    _require(repository, "url")
    keywords = _require(manifest, "keywords", list)
    if not keywords or not all(isinstance(s, str) and s.strip() for s in keywords):
        raise ValueError("keywords 必须为非空字符串列表")
    if not re.fullmatch("[a-z0-9-]{5,30}", manifest["name"]):
        raise ValueError("name 格式错误")
    uuid = _require(manifest, "uuid")
    if not re.fullmatch("[a-f0-9]{32}", uuid):
        raise ValueError("uuid 必须为 32 位小写十六进制字符串")
    version = _project_version(Path(pyproject_path or PYPROJECT))
    if manifest["version"] != version or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("version 必须与 pyproject.toml 的 [project].version 一致")
    # Only the two exact relative paths are shipped. Never open a manifest-supplied path.
    if _require(manifest, "entry") != "./" + ENTRY[:-3]:
        raise ValueError(f"entry 仅允许 ./{ENTRY[:-3]}")
    if _require(_require(manifest, "images", dict), "logo") != "./" + LOGO:
        raise ValueError(f"images.logo 仅允许 ./{LOGO}")
    actions = _menu_actions(_require(manifest, "headerMenus", dict))
    _check_entry(contents[ENTRY].decode("utf-8"), actions)
    report = {"ok": True, "version": version, "files": list(contents),
              "warnings": []}
    return report, contents


def validate_extension_dir(ext_dir, pyproject_path=None):
    """Return a validation report. Invalid input raises ValueError or OSError."""
    return _prepare(ext_dir, pyproject_path)[0]


def pack_extension(ext_dir, out_path, pyproject_path=None):
    """Validate once and write exactly the validated bytes to a deterministic ZIP."""
    root = Path(ext_dir).resolve()
    out = Path(out_path)
    if out.suffix != ".eext":
        raise ValueError("--out 必须以 .eext 结尾")
    if out.is_symlink() or any(out.absolute().is_relative_to(folder) or out.resolve().is_relative_to(folder)
                               for folder in (root, REPO_ROOT)):
        raise ValueError("--out 必须在仓库和扩展目录外，禁止指向符号链接")
    report, contents = _prepare(root, pyproject_path)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in contents.items():
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    data = buffer.getvalue()
    out.parent.mkdir(parents=True, exist_ok=True)
    staging = tempfile.NamedTemporaryFile(dir=out.parent, delete=False)
    temp = Path(staging.name)
    try:
        with staging:
            staging.write(data)
        temp.replace(out)
    finally:
        temp.unlink(missing_ok=True)
    return {**report, "archive_path": str(out), "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-only", action="store_true", help="仅预检，不生成文件")
    mode.add_argument("--out", type=Path, help="指定仓外 .eext 路径")
    parser.add_argument("--ext-dir", type=Path, default=EXT_DIR)
    parser.add_argument("--pyproject", type=Path, default=PYPROJECT)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        if args.check_only:
            result = validate_extension_dir(args.ext_dir, args.pyproject)
        else:
            result = pack_extension(args.ext_dir, args.out, args.pyproject)
    except (ValueError, OSError) as exc:
        result = {"ok": False, "error": str(exc)}
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif result["ok"]:
        print("预检通过", result["version"], *result["warnings"])
        if args.out:
            print(result["archive_path"], result["sha256"], result["size_bytes"])
    else:
        print(result["error"], file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
