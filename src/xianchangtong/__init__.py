"""包入口。

对外只暴露应用组合根和版本号，避免界面层直接依赖内部模块。
"""

from xianchangtong.application import Application

__all__ = ["Application", "__version__"]
__version__ = "1.0.0"
