"""Guard the build-free workbench and load its real scripts in browser order."""
from __future__ import annotations

from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src/pinbridge_eda/web/static"
NODE = shutil.which("node")


class ScriptTags(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.tags.append(dict(attrs))


def app_script_names(html):
    sources = (tag.get("src") or "" for tag in ScriptTags(html).tags)
    return [src[2:] for src in sources if re.fullmatch(r"\./app[\w.-]*\.js", src)]


def read_workbench(static_dir=STATIC, *, get=None):
    def read(name):
        if get is not None:
            return get("/" + name)[2].decode("utf-8")
        return (static_dir / name).read_text(encoding="utf-8")

    html = read("" if get is not None else "index.html")
    return "\n".join(read(name) for name in app_script_names(html))


def node_workbench(js, checks):
    """Replace only startup. Run checks outside every IIFE so stubs reach PB."""
    startup = "  init();"
    if js.count(startup) != 1:
        raise AssertionError("Expected a single workbench startup")
    prelude = "globalThis.window = globalThis;\nglobalThis.window.addEventListener = () => {};\n"
    proxies = r"""
  {
    const PB = globalThis.window.PinBridgeUI;
    for (const key of Object.keys(PB)) {
      const desc = Object.getOwnPropertyDescriptor(globalThis, key);
      if (desc && !desc.configurable) throw Error("Global collision: " + key);
      Object.defineProperty(globalThis, key, {
        configurable: true,
        get() { return PB[key]; },
        set(value) { PB[key] = value; }
      });
    }
  }
"""
    return prelude + js.replace(startup, proxies, 1) + '\n(function () {\n"use strict";\n' + checks + "\n})();\n"


class WebFrontendStructureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (STATIC / "index.html").read_text(encoding="utf-8")
        cls.scripts = {p.name: p.read_text(encoding="utf-8") for p in STATIC.glob("app*.js")}

    def test_static_directory_is_flat(self):
        self.assertEqual([p.name for p in STATIC.iterdir() if p.is_dir()], [])

    def test_module_size(self):
        self.assertGreaterEqual(len(self.scripts), 6)
        for name, source in self.scripts.items():
            self.assertLess(len(source.splitlines()), 1000, name)

    def test_classic_script_order_and_coverage(self):
        tags = ScriptTags(self.html).tags
        for tag in tags:
            self.assertNotEqual((tag.get("type") or "").strip().lower(), "module")
            self.assertNotIn("async", tag)
            self.assertNotIn("defer", tag)
        names = app_script_names(self.html)
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), set(self.scripts))
        self.assertEqual(tags[0].get("src"), "./app_core.js")
        self.assertEqual(tags[-1].get("src"), "./app.js")
        self.assertEqual(read_workbench().count("  init();"), 1)
        self.assertIn("\n  init();\n})(", self.scripts["app.js"])

    def test_contract_dom_hooks(self):
        contract = (STATIC / "UI_CONTRACT.md").read_text(encoding="utf-8")
        markup = self.html + "\n" + read_workbench()
        for attr, pattern in (("id", r"#([A-Za-z][\w-]*)"), ("data-role", r'data-role="([^"]+)"')):
            required = set(re.findall(pattern, contract))
            self.assertTrue(required, attr)
            actual = set(re.findall(rf'\s{attr}="([^"]+)"', markup))
            self.assertEqual(required - actual, set(), attr)

    def test_iife_and_unique_exports(self):
        exports = {}
        functions = set()
        for name, source in self.scripts.items():
            self.assertTrue(source.startswith('(function (PB) {\n  "use strict";'), name)
            self.assertRegex(source, r"\}\)\(\(typeof window .+?\)\.PinBridgeUI(?: =\n .+? \|\| \{\})?\);\s*\Z", name)
            self.assertNotRegex(source, r"(?m)^(?:var|let|const|function|class)\b", name)
            for fn in re.findall(r"^  function ([\w$]+)\(", source, re.M):
                self.assertNotIn(fn, functions, name)
                functions.add(fn)
            props = re.findall(r"\bPB\.([\w$]+)\s*=(?!=|>)", source)
            self.assertTrue(props, name)
            for prop in props:
                self.assertNotIn(prop, exports, f"{name} duplicates PB.{prop} from {exports.get(prop)}")
                exports[prop] = name
        used = set(re.findall(r"\bPB\.([\w$]+)", read_workbench()))
        self.assertEqual(used - exports.keys(), set())

    @unittest.skipUnless(NODE, "Node.js needed for script isolation")
    def test_modules_register_without_order_dependencies(self):
        # A fresh global per run, no DOM, and no test aliases to hide leaked references.
        names = app_script_names(self.html)
        script = "const names = " + json.dumps(names) + ";\n" + r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const scripts = names.map(name => new vm.Script(
  fs.readFileSync(name, "utf8").replace("  init();", ""), {filename: name}
));
for (const modules of [scripts.slice(1), scripts.slice(1).reverse()]) {
  const context = vm.createContext({});
  scripts[0].runInContext(context);
  context.PinBridgeUI = new Proxy(context.PinBridgeUI, {
    get(target, key) {
      assert.ok(Object.hasOwn(target, key), "Early access to PB." + String(key));
      return target[key];
    }
  });
  for (const script of modules) script.runInContext(context);
  assert.deepEqual(Object.keys(context), ["PinBridgeUI"]);
  assert.equal(typeof context.PinBridgeUI.bindEvents, "function");
}
"""
        subprocess.run([NODE, "-"], cwd=STATIC, input=script, encoding="utf-8", check=True, timeout=10)

    @unittest.skipUnless(NODE, "Node.js needed for syntax checks")
    def test_javascript_syntax(self):
        for path in STATIC.glob("*.js"):
            with self.subTest(script=path.name):
                subprocess.run([NODE, "--check", str(path)], check=True, timeout=10)

    def test_wheel_static_glob(self):
        self.assertIn('"static/*"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"))
