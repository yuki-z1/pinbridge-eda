"""固件门面的历史导出、动态替换与子包依赖方向。"""

import ast
import subprocess
import sys
import unittest
from graphlib import TopologicalSorter
from importlib import import_module
from importlib.util import resolve_name
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda import firmware, firmware_gen
from pinbridge_eda.firmware import pipeline


_IMPLEMENTATIONS = {
    "storage_and_gate": (
        "FirmwareStorageError", "_cleanup_stage", "_FirmwareStage", "_atomic_write_text",
        "_write_output", "_commit_files_transactional", "prepend_llm_source_banner",
        "translate_drc_violations", "_classify_blocking_gate", "_collect_blocking_reasons",
    ),
    "topology_plan": (
        "_NON_IDENT_RE", "_sanitize_c_ident", "_c_string_literal", "_match_signal_keyword",
        "_extract_i2c_bus_name", "_extract_spi_bus_name", "_is_pin_software_gpio",
        "_parse_gpio_port_bit", "_resolve_led_active_level", "_build_pin_ident_map",
        "_all_signal_pins", "_bringup_gpio_targets", "_build_bringup_bus_plan",
        "summarize_bringup_topology", "_MUX_REVIEW_ROLES", "_evaluate_l4_for_breakdown",
        "build_verification_breakdown",
    ),
    "renderers": (
        "render_board_pins_h", "render_bringup_test_c", "_format_part_class_summary_zh",
        "_layout_report", "render_markdown_report",
    ),
    "pipeline": ("_generate_bringup_with_llm", "generate_firmware_bundle", "main"),
}

_DEPENDENCIES = {
    "__future__": ("annotations",),
    "contextlib": ("ExitStack", "suppress"),
    "pathlib": ("Path",),
    "typing": ("Any", "Callable"),
    "pinbridge_eda.llm_client": (
        "LlmClientError", "_extract_code_block", "_unwrap_markdown_fence",
        "build_bringup_source_prompt", "build_engineering_report_prompt",
        "enhance_with_verification_loop", "sanitize_secrets_in_obj",
    ),
    "pinbridge_eda.topology_engine": ("analyze_project",),
    "pinbridge_eda.verifier": (
        "check_c_syntax", "parse_gpio_port_bit", "resolve_verification_level",
        "verify_bringup_source_constraints", "verify_generated_header",
    ),
}

# 原先在函数体内导入的依赖可通过门面替换，但不改变原有星号导出范围。
_LOCAL_DEPENDENCIES = {
    "pinbridge_eda.hal_adapters": (
        "SUPPORTED_HAL_TARGETS", "render_ch32_hal_c", "render_ch32_makefile_example",
        "render_esp32_cmake_example", "render_esp32_hal_c", "render_generic_hal_c",
        "render_pinbridge_hal_h", "render_stc51_hal_c", "render_stm32_hal_c",
        "render_stm32_makefile_example", "write_hal_file_protected",
    ),
    "pinbridge_eda.pcb_layout": ("inspect_and_render_pcb_layout",),
    "pinbridge_eda.pin_overrides": ("apply_pin_overrides_to_analysis",),
    "pinbridge_eda.verifier": ("verify_hal_source",),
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


class FirmwareGenStructureTests(unittest.TestCase):
    def test_facade_exports(self):
        modules = {"argparse", "json", "os", "re", "sys", "tempfile", "time"}
        for name in modules:
            self.assertIs(getattr(firmware_gen, name), import_module(name))
        sources = {f"{firmware.__name__}.{key}": names for key, names in _IMPLEMENTATIONS.items()}
        for group in (sources, _DEPENDENCIES, _LOCAL_DEPENDENCIES):
            for module, names in group.items():
                implementation = import_module(module)
                for name in names:
                    with self.subTest(module=module, name=name):
                        self.assertIn(name, vars(firmware_gen))
                        self.assertIs(getattr(firmware_gen, name), getattr(implementation, name))
        self.assertIs(firmware_gen._parse_gpio_port_bit, firmware_gen.parse_gpio_port_bit)
        public = {name for group in (sources, _DEPENDENCIES) for names in group.values()
                  for name in names if not name.startswith("_")}
        self.assertCountEqual(firmware_gen.__all__, modules | public)

    def test_line_limits_and_import_graph(self):
        facade = Path(firmware_gen.__file__)
        self.assertLessEqual(len(facade.read_text(encoding="utf-8").splitlines()), 300)
        files = {firmware_gen.__name__: facade}
        paths = list(Path(firmware.__file__).parent.glob("*.py"))
        business = {path.stem for path in paths} - {"__init__", "_facade_deps"}
        self.assertEqual(business, set(_IMPLEMENTATIONS))
        self.assertIn(len(business), (3, 4))
        for path in paths:
            self.assertLess(len(path.read_text(encoding="utf-8").splitlines()), 700, path)
            name = firmware.__name__ if path.stem == "__init__" else f"{firmware.__name__}.{path.stem}"
            files[name] = path

        graph = TopologicalSorter()
        for name, path in files.items():
            package = firmware_gen.__package__ if path == facade else firmware.__name__
            targets = _imports(path, package)
            if path != facade:
                self.assertNotIn(firmware_gen.__name__, targets, name)
            graph.add(name, *(targets & files.keys()))
        graph.prepare()

    def test_import_without_facade(self):
        script = """
import sys
from importlib import import_module
sys.path.insert(0, sys.argv[1])
module = import_module("pinbridge_eda.firmware." + sys.argv[2])
from pinbridge_eda.firmware._facade_deps import resolve_facade_attr
assert "pinbridge_eda.firmware_gen" not in sys.modules
assert resolve_facade_attr("analyze_project", module) is module
assert "pinbridge_eda.firmware_gen" not in sys.modules
"""
        src = Path(firmware_gen.__file__).resolve().parents[1]
        for name in _IMPLEMENTATIONS:
            with self.subTest(module=name):
                result = subprocess.run(
                    [sys.executable, "-I", "-B", "-c", script, str(src), name],
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_pipeline_resolves_facade_patches_at_call_time(self):
        sample = Path(__file__).resolve().parents[1] / "examples" / "01_normal_stm32_board"
        analysis = firmware_gen.analyze_project(sample)
        # 在渲染处停止，避免写文件或依赖宿主 C 编译器。
        with (
            patch("pinbridge_eda.firmware_gen.analyze_project", return_value=analysis) as analyze,
            patch("pinbridge_eda.firmware_gen.render_bringup_test_c", side_effect=RuntimeError("stop")) as render,
            patch("pinbridge_eda.firmware_gen._FirmwareStage") as stage,
            patch.object(Path, "mkdir"),
        ):
            with self.assertRaisesRegex(RuntimeError, "^stop$"):
                pipeline.generate_firmware_bundle("sample", "out")
            analyze.assert_called_once_with("sample", mcu_designator=None, board=None)
            stage.return_value.write.assert_called_once_with()
            render.assert_called_once_with(analysis, use_hal_header=False)
