"""从已加载的兼容门面读取调用时依赖，避免反向导入。"""

from __future__ import annotations

import sys
from typing import Any, Callable, TypeVar

_F = TypeVar("_F", bound=Callable[..., Any])


def resolve_facade_attr(name: str, default: Any) -> Any:
    """门面未加载或尚未完成初始化时，使用子模块自身的依赖。"""
    return getattr(sys.modules.get("pinbridge_eda.firmware_gen"), name, default)


def facade_function(default: _F) -> _F:
    """按原函数名查找同名重导出，保留调用签名。"""
    return resolve_facade_attr(default.__name__, default)
