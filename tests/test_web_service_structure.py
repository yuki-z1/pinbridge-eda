"""工作台门面的兼容符号、依赖方向和独立使用回归。"""

import ast
import subprocess
import sys
import unittest
from graphlib import TopologicalSorter
from importlib import import_module
from importlib.util import resolve_name
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda.web import service, services
from pinbridge_eda.web.services import environment

_IMPLEMENTATIONS = {
    "gate_supervision": ("gate_overview", "gate_requirements", "gate_verify_evidence", "gate_run_stage"),
    "environment": (
        "MAX_PROJECT_FILES", "MAX_PROJECT_BYTES", "_SAFE_SLUG_RE", "_VER_RE", "_repo_root",
        "_slugify", "validate_project_path", "_example_catalog", "_friendly_display_name",
        "_read_recent_projects", "_normalize_recent_projects", "list_public_examples",
        "_EDA_PROBE_LOCK", "_EDA_PROBE_CACHE", "_EDA_PROBE_TTL_SEC", "_copy_eda_status",
        "probe_eda_status", "get_status", "_bring_explorer_window_to_front", "open_app_dir",
        "pick_project_dialog",
    ),
    "models_store": (
        "_preset_templates", "_public_models", "get_models_state", "_saved_model_key",
        "discover_models_for_web", "_MODELS_LOCK", "mutate_models", "_apply_model_action",
    ),
    "report_convergence": (
        "record_analysis_snapshot", "clear_session_snapshots", "get_session_convergence", "export_html_report_for_web",
    ),
    "analysis_pcb": (
        "_build_smt_summary", "_split_diag_title_and_why", "_enrich_diagnostics",
        "_resolve_client_sync_capability", "_PCB_VIEW_SESSIONS", "_PCB_VIEW_LOCK", "_PCB_FILENAME",
        "cleanup_pcb_view_sessions", "_checked_svg", "resolve_pcb_svg_file", "_active_vision",
        "_empty_layout", "_web_layout_result", "_run_pcb_layout_for_web", "run_analyze",
        "_build_crop_region", "run_layout_check",
    ),
    "firmware_pipeline": (
        "_resolve_override_key", "StaleAiArtifactError", "_PROJECT_AI_CACHE_LOCK",
        "_PROJECT_AI_CACHE", "_cache_bucket_key", "_overrides_fingerprint",
        "_compute_config_version", "_get_or_init_ai_cache_locked", "_entry_has_cached_ai",
        "invalidate_project_ai_cache", "clear_project_ai_cache", "_resolve_cache_project_key",
        "save_project_pin_overrides", "_build_verify_trace", "run_generate",
    ),
    "export_diff_bridge": (
        "_safe_zip_part", "build_export_zip", "run_advanced_feature", "_build_bom_csv_lines",
        "run_diff", "run_highlight",
    ),
}

_DEPENDENCIES = {
    "pinbridge_eda.cli_probe": (
        "find_lceda_cli", "run_cli_command",
    ),
    "pinbridge_eda.diff_engine": (
        "diff_projects", "render_diff_markdown",
    ),
    "pinbridge_eda.eda_bridge": (
        "LcedaBridgeError", "bring_lceda_window_to_front", "close_session",
        "ensure_schematic_open", "fetch_netlist_and_drc", "find_matching_session",
        "has_client_project_profile", "highlight_targets", "list_sessions", "open_project",
        "resolve_project_file",
    ),
    "pinbridge_eda.eprj3_parser": (
        "parse_eprj3_project",
    ),
    "pinbridge_eda.epro2_loader": (
        "Epro2FormatError", "MAX_EPRO2_ARCHIVE_BYTES", "is_epro2_path",
    ),
    "pinbridge_eda.firmware_gen": (
        "_classify_blocking_gate", "generate_firmware_bundle", "prepend_llm_source_banner",
        "render_board_pins_h", "translate_drc_violations",
    ),
    "pinbridge_eda.pcb_layout": (
        "inspect_and_render_pcb_layout",
    ),
    "pinbridge_eda.llm_client": (
        "MULTIMODAL_NOT_EXECUTED_NOTICE_ZH", "NON_MULTIMODAL_NOTICE_ZH",
        "resolve_model_vision_capability", "ADVANCED_FEATURES", "LlmClientError",
        "PROVIDER_PRESETS", "SUBSCRIPTION_ENDPOINTS", "_extract_code_block",
        "_unwrap_markdown_fence", "build_advanced_feature_prompt",
        "check_subscription_endpoint_mismatch", "dedupe_model_ids", "discover_models",
        "make_openai_client",
    ),
    "pinbridge_eda.topology_engine": (
        "analyze_project",
    ),
    "pinbridge_eda.pin_overrides": (
        "apply_pin_overrides_to_analysis", "build_pin_review_rows", "normalize_project_key",
        "sanitize_override_entries",
    ),
    "pinbridge_eda.verifier": (
        "_detect_c_compiler",
    ),
    "pinbridge_eda.web.storage": (
        "clear_pin_overrides", "get_data_dir", "load_models_store", "load_pin_overrides",
        "load_recent_projects", "record_recent_project", "save_models_store", "save_pin_overrides",
        "to_public_models_view",
    ),
}


def _imports(path: Path, package: str) -> set[str]:
    targets = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            targets.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            source = resolve_name("." * node.level + (node.module or ""), package)
            targets.add(source)
            targets.update(f"{source}.{alias.name}" for alias in node.names)
    return targets


class WebServiceStructureTests(unittest.TestCase):
    def test_facade_exports(self):
        sources = {f"{services.__name__}.{k}": v for k, v in _IMPLEMENTATIONS.items()}
        for module, names in {**sources, **_DEPENDENCIES}.items():
            implementation = import_module(module)
            for name in names:
                with self.subTest(module=module, name=name):
                    self.assertIs(getattr(service, name), getattr(implementation, name))
        self.assertIs(service.subprocess, subprocess)
        self.assertEqual(set(service.__all__), {n for n in vars(service) if not n.startswith("_")})

    def test_line_limits_and_import_graph(self):
        facade = Path(service.__file__)
        self.assertLessEqual(len(facade.read_text(encoding="utf-8").splitlines()), 350)
        files = {service.__name__: facade}
        for path in Path(services.__file__).parent.glob("*.py"):
            self.assertLess(len(path.read_text(encoding="utf-8").splitlines()), 700, path)
            name = services.__name__ if path.stem == "__init__" else f"{services.__name__}.{path.stem}"
            files[name] = path

        graph = TopologicalSorter()
        for name, path in files.items():
            package = service.__package__ if name == service.__name__ else services.__name__
            targets = _imports(path, package)
            if name != service.__name__:
                self.assertNotIn(service.__name__, targets, name)
            graph.add(name, *(targets & files.keys()))
        graph.prepare()

    def test_import_without_facade(self):
        # web.__init__ 通常会经 server 加载门面。只建立包的搜索路径，让子模块独立加载。
        script = """
import atexit
import sys
from unittest.mock import patch
from importlib import import_module
from importlib.util import find_spec, module_from_spec

sys.path.insert(0, sys.argv[1])
sys.modules["pinbridge_eda.web"] = module_from_spec(find_spec("pinbridge_eda.web"))
storage = import_module("pinbridge_eda.web.storage")
storage.load_models_store = lambda: {}
storage.load_recent_projects = lambda: []
with patch.object(atexit, "register", wraps=atexit.register) as register:
    module = import_module("pinbridge_eda.web.services." + sys.argv[2])
    assert "pinbridge_eda.web.service" not in sys.modules
from pinbridge_eda.web.services._facade_deps import resolve_service_attr

assert resolve_service_attr("get_status", module) is module
if sys.argv[2] == "environment":
    assert module.get_status(probe=False)["eda"]["probed"] is False
elif sys.argv[2] == "analysis_pcb":
    assert module._empty_layout()["pcb_skipped"]
elif sys.argv[2] == "models_store":
    assert module.get_models_state()["ok"]
elif sys.argv[2] == "firmware_pipeline":
    module.clear_project_ai_cache()
elif sys.argv[2] == "export_diff_bridge":
    assert module._safe_zip_part("board", "default") == "board"
assert "pinbridge_eda.web.service" not in sys.modules
if sys.argv[2] == "analysis_pcb":
    with patch.object(atexit, "register", register):
        facade = import_module("pinbridge_eda.web.service")
    cleanup = facade.cleanup_pcb_view_sessions
    assert sum(c.args[0] is cleanup for c in register.call_args_list) == 1
"""
        src = Path(service.__file__).resolve().parents[2]
        for module in _IMPLEMENTATIONS:
            with self.subTest(module=module):
                result = subprocess.run(
                    [sys.executable, "-I", "-B", "-c", script, str(src), module],
                    capture_output=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    def test_static_status_and_probe_cache_follow_facade_patches(self):
        with (
            patch.object(environment, "_EDA_PROBE_CACHE", None),
            patch.object(service, "find_lceda_cli", return_value=Path("mock-cli")),
            patch.object(service, "run_cli_command", return_value={}) as command,
            patch.object(service, "list_sessions", return_value=[]) as sessions,
            patch.object(service, "load_models_store", return_value={}),
            patch.object(service, "load_recent_projects", return_value=[]),
            patch.object(service, "_detect_c_compiler", return_value=None),
        ):
            self.assertIs(service.get_status()["eda"]["probed"], False)
            command.assert_not_called()
            sessions.assert_not_called()
            self.assertIs(service.probe_eda_status(True)["probed"], True)
            self.assertIs(service._EDA_PROBE_CACHE, environment._EDA_PROBE_CACHE)
            self.assertIs(service.get_status(probe=False)["eda"]["probed"], False)
            self.assertIs(service.probe_eda_status(True)["probed"], True)
            command.assert_called_once()
            sessions.assert_called_once()
            with patch.object(service, "run_cli_command", return_value={}) as new_command:
                service.probe_eda_status(True)
                new_command.assert_called_once()
                with patch.object(service, "list_sessions", return_value=[]) as new_sessions:
                    service.probe_eda_status(True)
                    new_sessions.assert_called_once()
