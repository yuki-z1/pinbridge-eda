"""PinBridge-EDA：面向嘉立创EDA专业版的原理图到嵌入式开发协同 AI Agent。"""

from __future__ import annotations

from typing import Any

__all__ = ["probe_environment", "parse_eprj3_project", "parse_log_document"]
__version__ = "0.1.0"


def __getattr__(name: str) -> Any:
    if name == "probe_environment":
        from pinbridge_eda.cli_probe import probe_environment

        return probe_environment
    if name in ("parse_eprj3_project", "parse_log_document"):
        from pinbridge_eda import eprj3_parser

        return getattr(eprj3_parser, name)
    raise AttributeError(f"module 'pinbridge_eda' has no attribute {name!r}")
