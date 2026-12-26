"""工作台共享的默认路径和门面依赖查找，不导入门面。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable, TypeVar

_F = TypeVar("_F", bound=Callable[..., Any])


def resolve_service_attr(name: str, default: Any) -> Any:
    """调用时读取门面上的替换值，独立使用或门面尚未加载完成时回退。"""
    return getattr(sys.modules.get("pinbridge_eda.web.service"), name, default)


def service_function(default: _F) -> _F:
    """同名重导出的函数保留原签名，别名和非函数依赖直接按名称解析。"""
    return resolve_service_attr(default.__name__, default)


def default_repo_root() -> Path:
    """环境和模型服务共享目录定位规则，兼容源码与便携包。"""
    package = Path(__file__).resolve().parents[2]
    root = package.parent.parent
    return root if (root / "examples").is_dir() else package
