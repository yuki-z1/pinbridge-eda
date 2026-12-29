"""Offline contracts for the EasyEDA Pro extension, its artwork and its store archive."""

from __future__ import annotations

import hashlib
import io
import importlib.util
import json
import re
import shutil
import struct
import subprocess
import sys
import unittest
import uuid
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "extensions" / "easyeda-pro"
PROJECT = ROOT / "pyproject.toml"
ENTRY = EXT / "dist/index.js"
PANEL = EXT / "iframe/index.html"
PACKER = EXT / "pack_eext.py"
FILES = ["BRIDGE_CONTRACT.md", "CHANGELOG.md", "LICENSE", "README.md", "dist/index.js", "extension.json",
         "iframe/index.html", "images/demo_check_hal.gif", "images/demo_panel.png", "images/demo_pcb_zoom.gif",
         "images/logo.png", "images/logo.svg"]
ACTIONS = {"openLocalWorkbench", "inspectCurrentProject", "copyRepairBrief",
           "highlightConflictComponents", "runNativeDrcCheck", "showAboutPinBridge"}

spec = importlib.util.spec_from_file_location("pack_eext", PACKER)
packer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packer)


def manifest():
    return json.loads((EXT / "extension.json").read_bytes())


def node(test):
    code = r"""
        const assert = require("node:assert/strict");
        globalThis.fetch = undefined;
        const bridge = require("./dist/index.js");
        const reply = data => ({ok: true, json: async () => data});
        const url = "http://127.0.0.1:8765";
        function degraded(result, code) {
          assert.equal(result.ok, false);
          assert.equal(result.degraded, true);
          assert.equal(result.code, code);
          assert.match(result.messageZh, /[\u4e00-\u9fff]/);
          assert.ok(result.nextSteps.length);
          assert.equal(result.workbenchUrl, url);
        }
        (async () => {
    """ + test + """
        })().then(() => console.log("OK"), error => { console.error(error); process.exitCode = 1; });
    """
    run = subprocess.run(["node", "--input-type=commonjs", "-"], cwd=EXT, input=code,
                         capture_output=True, encoding="utf-8", timeout=15)
    if run.returncode or run.stdout.strip() != "OK":
        raise AssertionError(run.stdout + run.stderr)


def panel_node(test):
    node(r"""
      const vm = require("node:vm");
      const html = require("node:fs").readFileSync("iframe/index.html", "utf8");
      const script = html.match(/<script>([\s\S]+?)<\/script>/)[1];
      const elements = {};
      for (const [, id] of html.matchAll(/ id="([^"]+)"/g)) {
        elements[id] = {
          id, dataset: {}, value: "", focus() {}, select() { this.selected = true; },
        children: [], appendChild(child) { this.children.push(child); }, replaceChildren() { this.children = []; },
          addEventListener(name, callback) { this[name] = callback; },
          set textContent(text) { this.text = String(text); if (id === "brief") this.value = this.text; },
          get textContent() { return this.text; },
        };
      }
      const document = {
        createElement: tag => ({tag, children: [], appendChild(child) { this.children.push(child); }}),
      getElementById: id => elements[id],
        querySelectorAll: selector => selector === "#rules .count"
          ? Object.values(elements).filter(node => /^(PCB|SCH)_/.test(node.id)) : []
      };
      elements.address.value = url;
      const calls = [];
      const window = { location: { protocol: "file:" } };
      window.parent = window;
      const sandbox = { window, document, navigator: {}, AbortController, setTimeout, clearTimeout,
        fetch: async (...args) => { calls.push(args); return reply({ok:true}); } };
      const load = async () => {
        vm.runInNewContext(script, sandbox);
        await new Promise(resolve => setImmediate(resolve));
      };
    """ + test)


class TestExtension(unittest.TestCase):
    def test_metadata_and_license(self):
        data = manifest()
        self.assertEqual(data["name"], "pinbridge-eda-bridge")
        self.assertEqual(data["displayName"], "PinBridge-EDA 嵌入式硬件验收与代码桥接")
        self.assertIn("个人开源参赛作品（非嘉立创 / EasyEDA 官方出品）", data["description"])
        self.assertEqual(data["publisher"], "yuki-z1")
        self.assertEqual(data["license"], "MIT")
        homepage = "https://github.com/yuki-z1/pinbridge-eda"
        self.assertEqual(data["homepage"], homepage)
        self.assertEqual(data["repository"], {"type": "git", "url": homepage + ".git"})
        self.assertEqual(data["bugs"], homepage + "/issues")
        self.assertEqual(data["engines"], {"eda": "^3.2.0"})
        self.assertEqual(data["categories"], "Project")
        self.assertEqual(data["keywords"], ["PinBridge-EDA", "嵌入式", "硬件验收", "引脚映射", "PCB体检", "MCP"])
        self.assertEqual(data["activationEvents"], {})
        self.assertEqual(data["dependentExtensions"], {})
        self.assertEqual(data["entry"], "./dist/index")
        self.assertEqual(data["images"]["logo"], "./images/logo.png")

    def test_project_version_including_python310_fallback(self):
        version = manifest()["version"]
        self.assertEqual(packer.validate_extension_dir(EXT)["version"], version)
        with patch.object(packer, "tomllib", None):
            self.assertEqual(packer.validate_extension_dir(EXT, PROJECT)["version"], version)

    def test_menu_ids_actions_and_contexts(self):
        menus = manifest()["headerMenus"]
        self.assertEqual(set(menus), {"home", "sch", "pcb"})
        ids = set()
        for context, roots in menus.items():
            self.assertEqual(len(roots), 1)
            self.assertNotIn("registerFn", roots[0])
            items = roots[0]["menuItems"]
            for item in [roots[0], *items]:
                self.assertTrue(item["title"].strip())
                self.assertTrue(item["id"].strip())
                self.assertNotIn(item["id"], ids)
                ids.add(item["id"])
            for item in items:
                self.assertNotIn("menuItems", item)
            expected = ACTIONS - {"highlightConflictComponents", "runNativeDrcCheck"} if context == "home" else ACTIONS
            self.assertCountEqual([item["registerFn"] for item in items], expected)
            if context != "home":
                self.assertIn({"id": f"pinbridge-{context}-drc", "title": "运行原生 DRC 复核",
                               "registerFn": "runNativeDrcCheck"}, items)

    def test_entry_syntax_and_exports(self):
        subprocess.run(["node", "--check", str(ENTRY)], check=True, timeout=15)
        script = ENTRY.read_text(encoding="utf-8")
        self.assertRegex(script, r"var edaEsbuildExportName = \(function \(\) \{")
        for name in ACTIONS:
            self.assertRegex(script, rf"\bfunction {name}\(")
        node("""
          const m = require("./extension.json");
          const actions = new Set(Object.values(m.headerMenus).flat()
            .flatMap(parent => parent.menuItems.map(item => item.registerFn)));
          const fns = [...actions, "activate", "assertLoopbackUrl", "detectHostCapabilities", "createBridgeClient",
                       "createEasyEdaHostAdapter"];
          assert.deepEqual(Object.keys(bridge).sort(), [...fns, "EXTENSION_METADATA"].sort());
          for (const name of fns) assert.equal(typeof bridge[name], "function");
          for (const key of ["name", "displayName", "version", "publisher", "license"])
            assert.equal(bridge.EXTENSION_METADATA[key], m[key]);
          assert.equal(globalThis.edaEsbuildExportName, bridge);
          const sandbox = {};
          require("node:vm").runInNewContext(require("node:fs").readFileSync(m.entry + ".js", "utf8"), sandbox);
          assert.deepEqual(Object.keys(sandbox.edaEsbuildExportName), Object.keys(bridge));
        """)

    def test_loopback_only(self):
        node(r"""
          assert.equal(bridge.assertLoopbackUrl(), url);
          for (const host of ["127.0.0.1", "localhost", "[::1]"]) {
            const baseUrl = "http://" + host + ":9000";
            assert.equal(bridge.createBridgeClient({baseUrl: baseUrl + "/"}).baseUrl, baseUrl);
          }
          for (const baseUrl of ["https://localhost", "file:" + "///board", "http://example.org",
              "http://127.0.0.2", "http://127.1", "http://2130706433", "http://user@localhost",
              "http://localhost.example.org", "http://[::]", url + "/other", "http://localhost:65536"]) {
            assert.throws(() => bridge.createBridgeClient({baseUrl}), /回环/);
          }
        """)

    def test_no_host_or_unbound_host(self):
        node("""
          assert.equal(bridge.detectHostCapabilities(null).hasHost, false);
          for (const action of ["activate", "inspectCurrentProject", "openLocalWorkbench",
                                "copyRepairBrief", "highlightConflictComponents", "showAboutPinBridge"])
            degraded(await bridge[action](), "HOST_UNAVAILABLE");
          globalThis.eda = new Proxy({}, { get: () => { throw Error("private API accessed"); } });
          assert.equal(bridge.detectHostCapabilities().hasHost, true);
          degraded(bridge.activate(), "ADAPTER_REQUIRED");
          degraded(await bridge.inspectCurrentProject({projectPath: "   "}), "PROJECT_PATH_REQUIRED");
          degraded(await bridge.inspectCurrentProject({hostAdapter: {
            getCurrentProjectPath() { throw Error(); }
          }}), "PROJECT_READ_FAILED");
        """)

    def test_workbench_failures_and_offline_highlight(self):
        node("""
          const projectPath = "board";
          const inspect = fetchImpl => bridge.inspectCurrentProject({projectPath, fetchImpl});
          degraded(await inspect(), "FETCH_UNAVAILABLE");
          degraded(await inspect(async () => { throw Error("offline"); }), "WORKBENCH_UNAVAILABLE");
          degraded(await inspect(async () => ({ok: false, status: 500})), "HTTP_ERROR");
          degraded(await inspect(async () => ({...reply({ok: true}), redirected: true})), "HTTP_ERROR");
          degraded(await inspect(async () => ({ok: true, json: () => { throw Error(); }})), "INVALID_RESPONSE");
          degraded(await inspect(async () => reply({ok: false})), "WORKBENCH_REJECTED");
          degraded(await inspect(async () => reply({ok: true})), "ANALYSIS_MISSING");
          const options = { projectPath, fetchImpl: async () => reply({ok: false, offline: true}) };
          degraded(await bridge.highlightConflictComponents(options), "TARGETS_REQUIRED");
          degraded(await bridge.highlightConflictComponents({...options, components: ["U1"]}), "WORKBENCH_REJECTED");
        """)

    def test_status_open_and_about(self):
        node("""
          const seen = [];
          const hostAdapter = {
            fetchImpl: async (path, init) => {
              seen.push([path, init.method, init.redirect, init.credentials]);
              return reply({ok: true, service_ready: true});
            },
            openUrl(value) { seen.push(value); },
            showAbout(info) { seen.push(info.name); }
          };
          assert.equal((await bridge.openLocalWorkbench({hostAdapter})).ok, true);
          assert.equal((await bridge.showAboutPinBridge({hostAdapter})).ok, true);
          hostAdapter.fetchImpl = async () => reply({ok: true, service_ready: false});
          degraded(await bridge.openLocalWorkbench({hostAdapter}), "WORKBENCH_REJECTED");
          assert.deepEqual(seen, [[url + "/api/status", "GET", "error", "omit"], url, "pinbridge-eda-bridge"]);
        """)

    def test_inspect_copy_and_highlight_requests(self):
        node("""
          const calls = [], copied = [];
          const hostAdapter = {
            getCurrentProjectPath: async () => "board",
            writeClipboard: async text => { copied.push(text); },
            getConflictComponents: path => path === "board" ? ["U1", "U2"] : []
          };
          const fetchImpl = async (path, init) => {
            calls.push([path, init.method, JSON.parse(init.body), init.redirect]);
            if (path.endsWith("/highlight")) return reply({ok: true, offline: false});
            return reply({ok: true, analysis: {private: "local"}, repair_brief: {prompt_markdown: "# 返工单"}});
          };
          const opts = {hostAdapter, fetchImpl};
          const inspected = await bridge.inspectCurrentProject(opts);
          assert.equal(inspected.ok, true);
          assert.equal(inspected.analysis.private, "local");
          assert.equal((await bridge.copyRepairBrief(opts)).ok, true);
          assert.deepEqual(copied, ["# 返工单"]);
          assert.equal((await bridge.highlightConflictComponents({...opts, sessionId: "session"})).ok, true);
          const analyze = [url + "/api/analyze", "POST", {project_path: "board", live: false}, "error"];
          assert.deepEqual(calls, [analyze, analyze, [url + "/api/highlight", "POST",
            {project_path: "board", components: ["U1", "U2"], session_id: "session"}, "error"]]);
        """)

    def test_clipboard_and_manual_fallback(self):
        node("""
          const opts = {projectPath: "board", fetchImpl: async () =>
            reply({ok: true, repair_brief: {prompt_markdown: "P0"}, analysis: {private: "local"}})};
          const manual = await bridge.copyRepairBrief(opts);
          degraded(manual, "CLIPBOARD_UNAVAILABLE");
          assert.equal(manual.markdown, "P0");
          assert.ok(!("analysis" in manual));
          let copied;
          const clipboard = {writeText(text) { copied = text; }};
          assert.equal((await bridge.copyRepairBrief({...opts, clipboard})).ok, true);
          assert.equal(copied, "P0");
          for (const writeText of [async () => { throw Error(); }, () => false]) {
            const result = await bridge.copyRepairBrief({...opts, clipboard: {writeText}});
            degraded(result, "CLIPBOARD_FAILED");
            assert.equal(result.markdown, "P0");
          }
          opts.fetchImpl = async () => reply({ok: true, analysis: {}});
          degraded(await bridge.copyRepairBrief(opts), "BRIEF_MISSING");
        """)

    def test_lexical_host_binding(self): node('const vm = require("node:vm"); const fs = require("node:fs"); const ctx = vm.createContext({calls: []}); vm.runInContext("const eda = {sys_Dialog: {showInformationMessage: () => {calls.push(1); return true;}}};", ctx); assert.equal(ctx.eda, undefined); vm.runInContext(fs.readFileSync("./dist/index.js", "utf8"), ctx); await ctx.edaEsbuildExportName.showAboutPinBridge(); assert.equal(ctx.calls.length, 1);')

    def test_auto_host_binding_priority_and_throwing_properties(self):
        node("""
          const hostile = new Proxy({}, { get() { throw Error("unavailable"); } });
          for (const host of [hostile, {}, null, {dmt_Project: hostile, sys_Message: hostile}])
            assert.deepEqual(bridge.createEasyEdaHostAdapter(host), {});
          globalThis.eda = { dmt_Project: {getCurrentProjectInfo: () => ({path: "auto"})} };
          assert.equal(bridge.activate().ok, true);
          degraded(bridge.activate({host: null}), "HOST_UNAVAILABLE");
          degraded(bridge.activate({hostAdapter: {}}), "ADAPTER_REQUIRED");
          degraded(bridge.activate({host: hostile}), "ADAPTER_REQUIRED");
          const paths = [];
          const fetchImpl = async (_, init) => {
            paths.push(JSON.parse(init.body).project_path);
            return reply({ok: true, analysis: {}});
          };
          await bridge.inspectCurrentProject({fetchImpl});
          await bridge.inspectCurrentProject({fetchImpl, host: hostile,
            hostAdapter: { getCurrentProjectPath: () => "chosen" }});
          assert.deepEqual(paths, ["auto", "chosen"]);
        """)

    def test_public_toast_priority_and_legacy_receiver(self):
        node("""
          const calls = [];
          const host = {
            sys_Message: {id: 1, showToastMessage(...args) { calls.push([this.id, ...args]); }},
            sys_ToastMessage: {id: 2, showMessage(...args) { calls.push([this.id, ...args]); }}
          };
          bridge.createEasyEdaHostAdapter(host).notify("A", "info");
          host.sys_Message.showToastMessage = "unavailable";
          bridge.createEasyEdaHostAdapter(host).notify("B", "warn");
          assert.deepEqual(calls, [[1,"A","info"],[2,"B","warn"]]);
          host.dmt_Project = {getCurrentProjectInfo: () => ({name:"demo"})};
          degraded(await bridge.inspectCurrentProject({host}), "PROJECT_PATH_REQUIRED");
          assert.match(calls[2][1], /打开本地工作台/);
          assert.equal(calls[2][2], "warn");
          host.sys_ToastMessage.showMessage = () => {throw Error();};
          degraded(await bridge.inspectCurrentProject({host}), "PROJECT_PATH_REQUIRED");
        """)

    def test_public_about_dialog(self):
        node("""
          let text;
          const host = {sys_Dialog: {showInformationMessage(content) { text = content; }}};
          assert.equal((await bridge.showAboutPinBridge({host})).ok, true);
          for (const term of ["PinBridge-EDA", "0.3.1", "MIT", "个人开源参赛作品", "非嘉立创", "ERC/DRC"])
            assert.ok(text.includes(term));
          host.sys_Dialog.showInformationMessage = () => false;
          degraded(await bridge.showAboutPinBridge({host}), "ABOUT_FAILED");
        """)

    def test_open_bundled_panel_without_workbench(self):
        node("""
          let args;
          const host = { sys_IFrame: {openIFrame(...values) { args = values; return true; }} };
          assert.deepEqual(await bridge.openLocalWorkbench({host}),
            {ok: true, mode: "iframe_panel", workbenchUrl: url});
          assert.deepEqual(args, ["/iframe/index.html",920,680,"pinbridge-eda-panel",
            {title:"PinBridge-EDA 硬件验收与返工单"}]);
          for (const openPanel of [() => false, () => ({ok:false}), async () => { throw Error(); }])
            degraded(await bridge.openLocalWorkbench({host, hostAdapter:{openPanel}}), "PANEL_OPEN_FAILED");
        """)

    def test_project_context_follows_focus_without_invented_paths(self):
        node("""
          let project = {friendlyName:"demo", uuid:"not-a-path", path: " "}, documentType = 1;
          const host = { dmt_SelectControl: {getCurrentDocumentInfo: () => ({documentType})} };
          assert.ok(!bridge.createEasyEdaHostAdapter(host).getProjectContext);
          host.dmt_Project = {getCurrentProjectInfo: () => project};
          const adapter = bridge.createEasyEdaHostAdapter(host);
          assert.deepEqual(await adapter.getProjectContext(),
            {projectName:"demo", projectPath:undefined, documentType:"sch"});
          degraded(await bridge.inspectCurrentProject({host}), "PROJECT_PATH_REQUIRED");
          project = {projectName:"next", projectPath: false, filePath: "board.epro2"};
          assert.equal(await adapter.getCurrentProjectPath(), "board.epro2");
          for (const [value, expected] of [[3,"pcb"], ["SCH","sch"], ["schematic_page","sch"],
                                        [-1,"home"], [15,15], ["other","other"]]) {
            documentType = value;
            assert.equal((await adapter.getProjectContext()).documentType, expected);
          }
        """)

    def test_cross_probe_only_after_unconfirmed_workbench(self):
        node("""
          const seen = [];
          const host = {sch_SelectControl: {doCrossProbeSelect(...args) { seen.push(args); }}};
          const opts = {host, kind:"sch", projectPath:"board", components:["U1"], pins:["U1_2"], nets:["OUT"]};
          const call = fetchImpl => bridge.highlightConflictComponents({...opts, fetchImpl});
          assert.equal((await call(async () => reply({ok:true}))).ok, true);
          assert.equal(seen.length, 0);
          for (const fn of [async () => { throw Error(); }, async () => reply({ok:true, skipped:true})]) {
            assert.deepEqual(await call(fn), {ok:true, mode:"host_select",
              hostController:"sch_SelectControl", workbenchUrl:url});
          }
          assert.equal(seen.length, 2);
          assert.deepEqual(seen[0], [["U1"],["U1_2"],["OUT"],true,true]);
        """)

    def test_primitive_ids_and_failed_selection(self):
        node("""
          const seen = [];
          const host = {pcb_SelectControl: {doSelectPrimitives(ids) { seen.push(ids); return {ok:true}; }},
            dmt_SelectControl: { getCurrentDocumentInfo: () => ({documentType:3}) }};
          const opts = {host, projectPath:"board", components:["U1"]};
          degraded(await bridge.highlightConflictComponents(opts), "HOST_SELECT_FAILED");
          assert.deepEqual(seen, []);
          const result = await bridge.highlightConflictComponents({...opts, primitiveIds:["id-1"]});
          assert.equal(result.hostController, "pcb_SelectControl");
          assert.deepEqual(seen, [["id-1"]]);
          for (const fail of [() => false, () => ({}), () => ({ok:false}), async () => {throw Error();}]) {
            host.pcb_SelectControl = {doCrossProbeSelect:fail};
            degraded(await bridge.highlightConflictComponents(opts), "HOST_SELECT_FAILED");
            host.pcb_SelectControl = {doSelectPrimitives:fail};
            degraded(await bridge.highlightConflictComponents({...opts, primitiveIds:["id"]}), "HOST_SELECT_FAILED");
          }
          degraded(await bridge.highlightConflictComponents({...opts, kind:"sch"}), "DOCUMENT_TYPE_MISMATCH");
          degraded(await bridge.highlightConflictComponents({...opts, kind:"pcb", hostAdapter:{highlightInHost(){}}}),
            "HOST_SELECT_FAILED");
        """)

    def test_native_drc_current_document_and_explicit_adapter(self):
        node("""
          const seen = [];
          let documentType = 1;
          const host = {dmt_SelectControl: {getCurrentDocumentInfo: () => ({documentType})},
            sch_Drc: {check(...args) { seen.push(["sch",...args]); return [{issue:1}]; }},
            pcb_Drc: {check(...args) { seen.push(["pcb",...args]); return []; }},
            sys_Message: {showToastMessage() { seen.push("toast"); }}};
          assert.deepEqual(await bridge.runNativeDrcCheck({host}),
            {ok:true, kind:"sch", result:[{issue:1}], workbenchUrl:url, toast:true});
          documentType = 3;
          assert.equal((await bridge.runNativeDrcCheck({host, kind:"pcb"})).kind, "pcb");
          const custom = await bridge.runNativeDrcCheck({host, kind:"sch",
            hostAdapter: {runNativeDrc(kind) { seen.push(kind); return true; }}});
          assert.equal(custom.toast, false);
          assert.deepEqual(seen, [["sch",true,true,true],"toast",["pcb",true,true,true],"toast","sch"]);
        """)

    def test_native_drc_fails_closed(self):
        node("""
          const run = options => bridge.runNativeDrcCheck(options);
          degraded(await run({host:null}), "HOST_UNAVAILABLE");
          degraded(await run({host:{}}), "ADAPTER_REQUIRED");
          let called = 0;
          const host = {pcb_Drc:{check(){called++; return true;}}};
          degraded(await run({host}), "DOCUMENT_TYPE_MISMATCH");
          degraded(await run({host,kind:"sch"}), "ADAPTER_REQUIRED");
          for (const documentType of [1, -1, 15, undefined]) {
            host.dmt_SelectControl = {getCurrentDocumentInfo: () => ({documentType})};
            degraded(await run({host,kind:"pcb"}), "DOCUMENT_TYPE_MISMATCH");
          }
          assert.equal(called, 0);
          delete host.dmt_SelectControl;
          for (const check of [() => false, () => ({ok:false}), () => ({success:false}), () => undefined,
                               () => ({skipped:true}), () => ({degraded:true}), () => "unknown",
                               async () => { throw Error(); }]) {
            host.pcb_Drc.check = check;
            degraded(await run({host,kind:"pcb"}), "NATIVE_DRC_FAILED");
          }
        """)

    def test_panel_structure_csp_and_inline_script(self):
        html = PANEL.read_text(encoding="utf-8")
        self.assertIn(f'<meta http-equiv="Content-Security-Policy" content="{packer.PANEL_CSP}">', html)
        for term in ("个人开源参赛作品（MIT）", "工具 0 报错 ≠ 可直接打样通电", "未连接 · 待探测",
                     "pinbridge web", "PYTHONPATH=src python -m pinbridge_eda web", "PinBridge_Workbench.bat",
                     "原生 DRC 复核", "一键体检", "一键复制返工单", "打开浏览器完整工作台", "v0.3.1"):
            self.assertIn(term, html)
        self.assertNotRegex(html, r"(?i)<link\b|<script[^>]*\bsrc=|@import|\burl\(|innerHTML")
        self.assertEqual(len(re.findall(r'id="(?:PCB|SCH)_\w+"', html)), 9)
        scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
        self.assertEqual(len(scripts), 1)
        subprocess.run(["node", "--check", "-"], input=scripts[0], encoding="utf-8", check=True, timeout=15)

    def test_panel_vm_standalone_no_fetch_and_origin_guard(self):
        panel_node("""
          await load();
          assert.equal(calls.length, 0);
          const guard = sandbox.assertLoopbackUrl;
          assert.equal(guard(), url);
          for (const value of [url, "http://localhost", "http://[::1]:65535"]) assert.equal(guard(value),value);
          for (const value of ["http://127.1", "http://localhost.example", "http://[::1]:0", "http://localhost:",
              "http://localhost:65536", "http://localhost:-1", "http://user@localhost", "https://localhost",
              "http://2130706433", url+"/", url+"?x", url+"#x", url+"/api", " "+url]) assert.throws(()=>guard(value));
          let opened;
          window.open = (...args) => {opened = args;};
          elements.address.value = "https://localhost";
          await elements.open.click();
          await elements.probe.click();
          assert.equal(opened, undefined);
          assert.equal(calls.length, 0);
          elements.address.value = url;
          await elements.open.click();
          assert.deepEqual(opened,[url,"_blank","noopener,noreferrer"]);
          await elements.probe.click();
          assert.equal(calls[0][0], url + "/api/status");
          assert.equal(calls[0][1].credentials,"omit");
          assert.equal(calls[0][1].redirect,"error");
        """)

    def test_panel_business_4xx_stays_connected(self):
        panel_node("""
        await load();
        elements.path.value = "sample";
        for (const status of [400, 422]) {
          sandbox.fetch = async () => ({ok:false, status, redirected:false, json:async () => ({ok:false, error:"示例报错"})});
          await elements.inspect.click();
          assert.equal(elements.connection.textContent, "已连接");
          assert.equal(elements.connection.dataset.tone, "ok");
          assert.match(elements.feedback.textContent, /示例报错/);
        }
        sandbox.fetch = async () => ({ok:false, status:400, json:async () => ({ok:false, error:"offline", offline:true})});
        await elements.inspect.click();
        assert.equal(elements.connection.dataset.tone, "warn");
        """)

    def test_panel_vm_host_dashboard_and_copy(self):
        panel_node("""
          let checked = 0;
          window.parent = {eda:{
            dmt_Project:{getCurrentProjectInfo:()=>({name:"board", path:"local"})},
            dmt_SelectControl:{getCurrentDocumentInfo:()=>({documentType:3})},
            pcb_Drc:{check(){checked++;return [];}}
          }};
          await load();
          assert.equal(calls.length,1);
          assert.equal(elements.path.value,"local");
          await elements.drc.click();
          assert.equal(checked,1);
          sandbox.fetch = async (target, init) => {
            calls.push([target, JSON.parse(init.body)]);
            return reply({ok:true, repair_brief:{p0_count:2,p1_count:1,status:"blocked",
              ready_for_firmware:false,prompt_markdown:"<test>"},
              layout_check:{deep_check:{enabled:true,counts:{drill_ring_risk:2}}},
              analysis:{mcu:{name:"MCU",designator:"U1",footprint:"QFN"},
                diagnostics:{issues:[{code:"SCH_OUT_OF_FRAME"}]}},
              pinout_preview:{stats:{bus_count:4}}});
          };
          await elements.inspect.click();
          assert.deepEqual(calls[1],[url+"/api/analyze",{project_path:"local",live:false}]);
          assert.equal(elements.p0.text,"2");
          assert.equal(elements.ready.text,"false");
          assert.equal(elements.PCB_DRILL_RING_RISK.text,"2");
          assert.equal(elements.SCH_OUT_OF_FRAME.text,"1");
          assert.equal(elements.PCB_EDGE_CLEARANCE.text,"—");
          assert.match(elements.pins.text,/总线 4/);
          assert.equal(elements.chip.text,"U1 MCU");
          await elements.copy.click();
          assert.equal(elements.brief.selected,true);
          let copied;
          sandbox.navigator.clipboard = {writeText: async value => {copied=value;}};
          await elements.copy.click();
          assert.equal(copied,"<test>");
          elements.path.input();
          assert.equal(elements.brief.value,"");
        """)

    def test_missing_path_opens_panel_without_analysis(self):
        node("""
          for (const run of [bridge.inspectCurrentProject, bridge.copyRepairBrief]) {
            let opens = 0, requests = 0, notices = [];
            const hostAdapter = {getCurrentProjectPath: () => undefined,
              openPanel: () => { opens++; return true; }, notify: (...args) => notices.push(args)};
            const opts = {hostAdapter, fetchImpl: () => { requests++; throw Error("unexpected"); }};
            const result = await run(opts);
            degraded(result, "PROJECT_PATH_REQUIRED");
            assert.equal(result.panelOpened, true); assert.equal(opens, 1); assert.equal(requests, 0);
            assert.ok(notices.length); assert.match(notices[0][0], /面板/);
            hostAdapter.openPanel = () => { throw Error("no panel"); };
            const failed = await run(opts); degraded(failed, "PROJECT_PATH_REQUIRED");
            assert.notEqual(failed.panelOpened, true); assert.equal(requests, 0);
            delete hostAdapter.openPanel;
            degraded(await run(opts), "PROJECT_PATH_REQUIRED"); assert.equal(requests, 0);
          }
        """)

    def test_panel_quick_select_and_picker(self):
        panel_node("""
          let data = {ok:true, recent_projects:[{name:"recent",path:"R"}],
            examples:[{name:"sample",path:"S"},{name:"diff",path:"D",diff_only:true}]};
          sandbox.fetch = async (target, init) => { calls.push([target, init]); return reply(data); };
          await load(); await elements.probe.click();
          assert.equal(calls[0][0], url + "/api/status");
          assert.equal(elements.quick.hidden, false); assert.equal(elements.quick.children.length, 3);
          assert.equal(elements.quick.children[1].children[0].value, "R");
          assert.equal(elements.quick.children[2].children.length, 1);
          assert.equal(elements.quick.children[2].children[0].value, "S");
          assert.equal(elements.path.value, ""); elements.quick.value = "S"; elements.quick.change();
          assert.equal(elements.path.value, "S"); assert.equal(calls.length, 1);
          data = {ok:true, path:"DIR"}; await elements.pickDir.click();
          assert.equal(calls[1][0], url + "/api/pick-project");
          assert.equal(calls[1][1].method, "POST"); assert.deepEqual(JSON.parse(calls[1][1].body), {mode:"dir"});
          assert.equal(elements.path.value, "DIR"); assert.match(elements.feedback.text, /已填入工程路径/);
          data = {ok:true, path:"FILE"}; await elements.pickFile.click();
          assert.deepEqual(JSON.parse(calls[2][1].body), {mode:"file"}); assert.equal(elements.path.value, "FILE");
          data = {ok:false, cancelled:true}; await elements.pickDir.click();
          assert.equal(elements.path.value, "FILE"); assert.match(elements.feedback.text, /已取消/);
          data = {ok:true, path:""}; await elements.pickFile.click();
          assert.equal(elements.path.value, "FILE"); assert.match(elements.feedback.text, /已取消/);
          data = {ok:true, recent_projects:[], examples:[{path:"D",diff_only:true}]};
          await elements.probe.click(); assert.equal(elements.quick.hidden, true);
        """)

    def test_png_and_svg_are_self_contained(self):
        png = (EXT / "images/logo.png").read_bytes()
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack_from(">I4sIIBB", png, 8), (13, b"IHDR", 512, 512, 8, 6))
        self.assertLess(len(png), 5 * 1024**2)
        self.assertEqual(png[-12:], b"\0\0\0\0IEND\xaeB\x60\x82")
        self.assertEqual(png[37:41], b"IDAT")
        self.assertEqual(len(zlib.decompress(png[41:-16])), 512 * (1 + 512 * 4))
        svg = (EXT / "images/logo.svg").read_text(encoding="utf-8")
        self.assertEqual(ET.fromstring(svg).get("viewBox"), "0 0 128 128")
        plain = svg.replace('xmlns="http://www.w3.org/2000/svg"', "")
        self.assertNotRegex(plain, r"(?i)<(?:script|text|image)|https?:|href=|url\((?!#)|\bon\w+=")
        for raw in (png, svg.encode()):
            self.assertNotRegex(raw.lower(), b"easyeda|lceda|" + "嘉立创".encode())

    def test_clean_tree_and_disclaimer(self):
        self.assertEqual(list(EXT.rglob("*.eext")), [])
        readme = (EXT / "README.md").read_text(encoding="utf-8")
        for term in ("个人开源参赛作品，非嘉立创 / EasyEDA 官方出品", "工具 0 报错 ≠ 可直接打样通电", "pinbridge web", "127.0.0.1", "导入", "外部交互", "不上传工程", "V4.1.140"):
            self.assertIn(term, readme)
        for stale in ("尚未完成" + "真机联调", "申请平台" + "分配 UUID", "待重启工作台" + "复测"):
            self.assertNotIn(stale, readme)
        self.assertEqual(len(re.findall(r"^\d\. ", readme, re.M)), 3)
        contract = (EXT / "BRIDGE_CONTRACT.md").read_text(encoding="utf-8")
        for media in packer.DEMO_MEDIA:
            self.assertRegex(readme, rf"!\[[^\]\n]+\]\(\./{re.escape(media)}\)")
            self.assertIn(media, contract)
        for term in ("hostAdapter", "createEasyEdaHostAdapter", "runNativeDrcCheck", "12 项打包白名单", "CHANGELOG.md", "LICENSE"):
            self.assertIn(term, contract)
        changelog = (EXT / "CHANGELOG.md").read_text(encoding="utf-8")
        for term in ("0.3.1", "V4.1.140", "功能演示图与 GIF 动图"):
            self.assertIn(term, changelog)
        self.assertEqual((EXT / "LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes())
        for text in (readme, contract, changelog):
            for phrase in ("零" + "幻觉", "绝对" + "安全", "一键" + "上电", "全球" + "首创"):
                self.assertNotIn(phrase, text)


class TestPackage(unittest.TestCase):
    def setUp(self):
        # Use a private worktree fixture. Inherit the worktree ACL on Windows.
        self.temp = ROOT / ("tmp_eext_verify_" + uuid.uuid4().hex)
        self.temp.mkdir()
        self.addCleanup(shutil.rmtree, self.temp)
        # Simulate a checkout and an adjacent release directory entirely inside the fixture.
        self.repo = self.temp / "checkout"
        self.ext = self.repo / "extensions/easyeda-pro"
        shutil.copytree(EXT, self.ext, ignore=shutil.ignore_patterns("__pycache__"))
        checkout = patch.object(packer, "REPO_ROOT", self.repo)
        checkout.start()
        self.addCleanup(checkout.stop)

    def save_manifest(self, data):
        (self.ext / "extension.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def reject_manifest(self, data, error):
        self.save_manifest(data)
        with self.assertRaisesRegex(ValueError, error):
            packer.validate_extension_dir(self.ext)

    def test_required_fields_and_types(self):
        for key in manifest():
            with self.subTest(key=key):
                data = manifest()
                del data[key]
                self.reject_manifest(data, key)
                self.reject_manifest({**manifest(), key: None}, key)
        for key, invalid in (("engines", {"eda": []}), ("images", {}), ("repository", {"type": "git"}),
                             ("keywords", ["", 2])):
            with self.subTest(key=key):
                self.reject_manifest({**manifest(), key: invalid}, "eda|logo|url|keywords")

    def test_uuid_format(self):
        data = manifest()
        self.assertRegex(data["uuid"], r"^[0-9a-f]{32}$")
        self.assertEqual(packer.validate_extension_dir(self.ext)["warnings"], [])
        for value in ("", " ", "z" * 32, "f" * 31, "a" * 33, "A" * 32):
            self.reject_manifest({**data, "uuid": value}, "uuid")
        self.save_manifest({**data, "uuid": "ab01" * 8})
        self.assertEqual(packer.validate_extension_dir(self.ext)["warnings"], [])

    def test_mismatched_project_version_is_blocked(self):
        project = self.temp / "pyproject.toml"
        project.write_text("[tool.example]\nversion = '0.2.1'\n[project]\nversion = '9.9.9'\n", encoding="utf-8")
        for parser in (packer.tomllib, None):
            with patch.object(packer, "tomllib", parser), self.assertRaisesRegex(ValueError, "version"):
                packer.pack_extension(self.ext, self.temp / "mismatch.eext", project)
        self.assertFalse((self.temp / "mismatch.eext").exists())

    def test_invalid_menu_nodes(self):
        for key, value in (("registerFn", ""), ("registerFn", "ghost"), ("menuItems", []),
                           ("id", manifest()["headerMenus"]["home"][0]["id"])):
            data = manifest()
            data["headerMenus"]["sch"][0]["menuItems"][0][key] = value
            self.reject_manifest(data, "registerFn|id")
        data = manifest()
        del data["headerMenus"]["home"][0]["menuItems"][0]["registerFn"]
        self.reject_manifest(data, "registerFn")
        data = manifest()
        del data["headerMenus"]["pcb"]
        self.reject_manifest(data, "pcb")

    def test_missing_declaration_or_wrong_export(self):
        source = ENTRY.read_text(encoding="utf-8")
        for before, after in (
            ("function copyRepairBrief(", "/* function copyRepairBrief(options) { */ function missing("),
            ("copyRepairBrief,", "/* copyRepairBrief, */"),
            ("copyRepairBrief,", "copyRepairBrief, ghost,"),
        ):
            with self.subTest(after=after):
                changed = source.replace(before, after)
                self.assertNotEqual(source, changed)
                (self.ext / "dist/index.js").write_text(changed, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "registerFn"):
                    packer.validate_extension_dir(self.ext)

    def test_paths_and_missing_files(self):
        self.reject_manifest({**manifest(), "entry": "./../dist/index.js"}, "entry")
        self.reject_manifest({**manifest(), "images": {"logo": "..\\logo.png"}}, "logo")
        self.save_manifest(manifest())
        (self.ext / "images/logo.svg").unlink()
        with self.assertRaisesRegex(ValueError, "logo.svg"):
            packer.validate_extension_dir(self.ext)

    def test_invalid_png(self):
        logo = self.ext / "images/logo.png"
        png = logo.read_bytes()
        for dims in ((64, 128), (32, 32)):
            ihdr = b"IHDR" + struct.pack(">II", *dims) + png[24:29]
            logo.write_bytes(png[:12] + ihdr + struct.pack(">I", zlib.crc32(ihdr)) + png[33:])
            with self.assertRaisesRegex(ValueError, "PNG"):
                packer.validate_extension_dir(self.ext)
        for invalid in (b"not a png", png[:-1], png[:-12], png[:33] + png[-12:], png + bytes(5 * 1024**2)):
            logo.write_bytes(invalid)
            with self.assertRaisesRegex(ValueError, "PNG"):
                packer.validate_extension_dir(self.ext)

    def test_generator_reproduces_artwork(self):
        script = self.ext / "images/generate_logo.py"
        subprocess.run([sys.executable, str(script)], check=True, timeout=90)
        self.assertEqual((self.ext / "images/logo.svg").read_text(encoding="utf-8"),
                         (EXT / "images/logo.svg").read_text(encoding="utf-8"))
        # PNG compressors can differ between platforms. Compare uncompressed scanlines.
        def pixels(root):
            return zlib.decompress((root / "images/logo.png").read_bytes()[41:-16])
        self.assertEqual(pixels(self.ext), pixels(EXT))
        packer.validate_extension_dir(self.ext)

    def test_reject_real_small_logo(self):
        script = self.ext / "images/generate_logo.py"
        subprocess.run([sys.executable, str(script), "--size", "128"], check=True, timeout=30)
        self.assertEqual(struct.unpack_from(">II", (self.ext / "images/logo.png").read_bytes(), 16), (128, 128))
        with self.assertRaisesRegex(ValueError, "500×500"):
            packer.validate_extension_dir(self.ext)

    def test_reject_panel_links_scripts_and_local_markers(self):
        source = PANEL.read_text(encoding="utf-8")
        for bad in ('<link href="style.css">', '<script src="http://localhost"></script>',
                    '<script>doSomething()</script>', '<SCRIPT SRC="https://cdn.invalid/a.js"></SCRIPT>',
                    '@import "theme.css"', "url(//cdn.invalid/image)", "//cdn.invalid",
                    "http://127.0.0.1.invalid", "http://localhost:90@invalid", "https://localhost",
                    "http://localhost:99999", "&#47;&#47;cdn.invalid", "X:" + "\\sample",
                    "api_" + "key=" + "x" * 16):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "iframe"):
                packer._check_iframe_html(source + bad)
        for term in ("default-src 'none'", "个人开源参赛作品", "assertLoopbackUrl", "</script>"):
            with self.subTest(term=term), self.assertRaisesRegex(ValueError, "iframe"):
                packer._check_iframe_html(source.replace(term, ""))
        (self.ext / "iframe/index.html").write_text(source + "//cdn.invalid", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "iframe"):
            packer.validate_extension_dir(self.ext)

    def test_privacy_scan_in_memory(self):
        # Synthetic markers only, never persist even the negative cases.
        read = Path.read_text
        samples = ["/".join(("", name, "sample")) for name in ("home", "Users")]
        samples += ["X:" + "\\test", "App" + "Data", "file:" + "//", "sk-" + "x" * 24,
                    "-----BEGIN " + "PRIVATE KEY-----", "api_key=" + "x" * 15]
        for sample in samples:
            def inject(path, **kwargs):
                return read(path, **kwargs) + (sample if path.name == "README.md" else "")
            with self.subTest(), patch.object(Path, "read_text", inject):
                with self.assertRaisesRegex(ValueError, "本机路径|凭据"):
                    packer.validate_extension_dir(self.ext)

    def test_demo_image_references_required(self):
        path = self.ext / "README.md"
        original = path.read_text(encoding="utf-8")
        for media in packer.DEMO_MEDIA:
            for replacement in (f"]({media})", f"] https://example.invalid/./{media}"):
                path.write_text(original.replace(f"](./{media})", replacement), encoding="utf-8")
                with self.subTest(media=media, replacement=replacement), self.assertRaisesRegex(ValueError, "README"):
                    packer.validate_extension_dir(self.ext)

    def test_invalid_demo_png(self):
        path = self.ext / "images/demo_panel.png"
        raw = path.read_bytes()
        for width, height in ((399, 300), (400, 299), (4097, 300)):
            header = raw[12:16] + struct.pack(">II", width, height) + raw[24:29]
            path.write_bytes(raw[:12] + header + struct.pack(">I", zlib.crc32(header)) + raw[33:])
            with self.subTest(width=width, height=height), self.assertRaisesRegex(ValueError, "尺寸"):
                packer.validate_extension_dir(self.ext)
        for bad in (b"?" + raw[1:], raw[:-12], raw[:29] + bytes(4) + raw[33:]):
            path.write_bytes(bad)
            with self.assertRaisesRegex(ValueError, "PNG"):
                packer.validate_extension_dir(self.ext)

    def test_invalid_demo_gifs(self):
        for name in ("images/demo_check_hal.gif", "images/demo_pcb_zoom.gif"):
            path = self.ext / name
            raw = path.read_bytes()
            for bad in (b"?" + raw[1:], raw[:-1], raw[:6] + bytes(2) + raw[8:],
                        raw[:8] + bytes(2) + raw[10:], raw[:6] + b"\x01\x10" + raw[8:]):
                path.write_bytes(bad)
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "GIF"):
                    packer.validate_extension_dir(self.ext)
            path.write_bytes(raw)

    def test_demo_size_limit(self):
        for name in packer.DEMO_MEDIA:
            path = self.ext / name
            with path.open("ab") as stream:
                stream.truncate(5 * 1024**2)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "5 MiB"):
                packer.validate_extension_dir(self.ext)
            shutil.copyfile(EXT / name, path)

    def test_outside_extension_and_suffix_required(self):
        for out in (self.repo / "invalid.eext", self.ext / "invalid.eext", self.ext / "nested/invalid.eext",
                    self.temp / "invalid.zip", self.temp / "invalid.eext.zip"):
            with self.subTest(name=out.name), self.assertRaisesRegex(ValueError, "--out"):
                packer.pack_extension(self.ext, out)
            self.assertFalse(out.exists())
        for leftover in (self.ext / "dist/leftover.eext", self.repo / "leftover.EEXT"):
            with patch.object(Path, "rglob", lambda folder, pattern: [leftover] if leftover.is_relative_to(folder) else []):
                with self.assertRaisesRegex(ValueError, "残留"):
                    packer.validate_extension_dir(self.ext)

    @staticmethod
    def redirect_archive():
        # Exercise the atomic write without creating an .eext inside the real worktree.
        replace = Path.replace
        return patch.object(Path, "replace", lambda staging, out: replace(staging, out.with_suffix(".zip")))

    def test_deterministic_whitelist_only(self):
        (self.ext / "extra.txt").write_text("exclude", encoding="utf-8")
        out = self.temp / "release/first.eext"
        with self.redirect_archive():
            first = packer.pack_extension(self.ext, out)
            second = packer.pack_extension(self.ext, self.temp / "second.eext")
        self.assertEqual(first["archive_path"], str(out))
        out = out.with_suffix(".zip")
        self.assertEqual(out.read_bytes(), (self.temp / "second.zip").read_bytes())
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual(first["sha256"], hashlib.sha256(out.read_bytes()).hexdigest())
        self.assertEqual(first["size_bytes"], out.stat().st_size)
        self.assertEqual(first["files"], FILES)
        self.assertEqual(first["warnings"], [])
        with zipfile.ZipFile(out) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.namelist(), FILES)
            self.assertEqual(struct.unpack_from(">II", archive.read("images/logo.png"), 16), (512, 512))
            self.assertEqual(archive.read("iframe/index.html").decode(), PANEL.read_text(encoding="utf-8"))
            for item in archive.infolist():
                self.assertEqual(item.date_time, (2026, 1, 1, 0, 0, 0))
                self.assertEqual(item.compress_type, zipfile.ZIP_DEFLATED)
                content = archive.read(item)
                if item.filename.endswith((".png", ".gif")):
                    self.assertEqual(content, (EXT / item.filename).read_bytes())
                    continue
                text = content.decode("utf-8")
                self.assertEqual(text, (EXT / item.filename).read_text(encoding="utf-8"))
                self.assertNotIn("\r", text)
                self.assertNotRegex(text, r"(?i)\b[a-z]:[\\/]|[\\/](home|users)[\\/]|app[d]ata|file:[/]{2}")
                self.assertNotRegex(text, r"(?i)BEGIN .*PRIVATE KEY|sk-[\w-]{12,}|api_key\s*=")

    def test_cli_json_and_failures(self):
        args = [sys.executable, str(self.ext / PACKER.name), "--ext-dir", str(self.ext),
                "--pyproject", str(PROJECT), "--json"]
        with (self.redirect_archive(), patch.object(sys, "stdout", io.StringIO()) as stdout,
              patch.object(sys, "argv", args[1:] + ["--out", str(self.temp / "cli.eext")])):
            self.assertEqual(packer.main(), 0)
            report = json.loads(stdout.getvalue())
            self.assertTrue(report["ok"])
            self.assertEqual(report["sha256"], hashlib.sha256((self.temp / "cli.zip").read_bytes()).hexdigest())
        for options, code in [(["--check-only"], 0),
                              (["--out", str(self.ext / "forbidden.eext")], 1)]:
            run = subprocess.run(args + options, capture_output=True, timeout=15)
            self.assertEqual(run.returncode, code, run.stderr)
            report = json.loads(run.stdout)
            self.assertEqual(report["ok"], code == 0)
            self.assertEqual("sha256" in report, "--out" in options and code == 0)


if __name__ == "__main__":
    unittest.main()
