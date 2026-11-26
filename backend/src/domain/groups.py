"""命名兼容模块：改号链分组能力统一从 src.domain.renumber 导出。"""

from .renumber import *  # noqa: F401,F403
from . import renumber as _surface  # noqa: F401

__all__ = getattr(_surface, "__all__", [])
