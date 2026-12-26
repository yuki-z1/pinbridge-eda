"""拓扑门面的历史导入契约与子包依赖检查。"""

import ast
import unittest
from graphlib import TopologicalSorter
from importlib import import_module
from importlib.util import resolve_name
from pathlib import Path

from pinbridge_eda import topology, topology_engine


def _imports(path: Path, package: str) -> set[str]:
    """解析绝对和相对导入，包括 from . import module 写法。"""
    targets = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            targets.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            source = resolve_name("." * node.level + (node.module or ""), package)
            if node.module:
                targets.add(source)
            targets.update(f"{source}.{alias.name}" for alias in node.names)
    return targets


class TopologyStructureTests(unittest.TestCase):
    def test_facade_exports_and_acyclic_imports(self) -> None:
        exports = {
            "netlist_builder": (
                "transform_pin_tip", "extract_sheet_netlist", "build_project_topology", "_EPS",
            ),
            "signal_rules": (
                "_classify_signal_role", "_is_software_gpio", "_is_ground_net",
                "_is_strict_power_or_gnd_pin", "_has_gpio_alias", "_is_esp_chip_enable_pin",
                "_split_pin_segments", "_GPIO_ALIAS_RE",
            ),
            "polarity_analyzer": ("_analyze_pin_polarity",),
            "mcu_classifier": ("list_mcu_candidates", "extract_mcu_pinmap"),
            "diagnostics_rules": ("run_schematic_diagnostics",),
            "project_analysis": (
                "analyze_project", "_detect_pcb_layers", "_check_pcb_net_consistency",
                "PCB_MISMATCH_DISPLAY_LIMIT",
            ),
        }
        for module, names in exports.items():
            implementation = import_module(f".{module}", topology.__name__)
            for name in names:
                with self.subTest(symbol=name):
                    self.assertIs(getattr(topology_engine, name), getattr(implementation, name))
                    if not name.startswith("_"):
                        self.assertIn(name, topology_engine.__all__)
        self.assertIn("main", topology_engine.__all__)
        self.assertEqual(set(topology_engine.__all__), {n for n in vars(topology_engine) if not n.startswith("_")})

        # 即使模块已经缓存或循环导入在特定加载顺序下成功，也检查源码依赖图。
        files = {topology_engine.__name__: Path(topology_engine.__file__)}
        for path in Path(topology.__file__).parent.glob("*.py"):
            name = topology.__name__ if path.stem == "__init__" else f"{topology.__name__}.{path.stem}"
            files[name] = path

        graph = TopologicalSorter()
        for name, path in files.items():
            package = topology_engine.__package__ if name == topology_engine.__name__ else topology.__name__
            dependencies = _imports(path, package) & files.keys()
            if name != topology_engine.__name__:
                self.assertNotIn(topology_engine.__name__, dependencies, name)
            graph.add(name, *dependencies)
        graph.prepare()  # 检出环时抛出包含具体导入路径的 CycleError。
