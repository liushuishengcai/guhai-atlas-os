"""本机插件（O2 第 2 批）：插件包和签名（package）、插件信息（catalog）、安装管理（manager）、导航（nav）。"""
from .manager import PluginManager, PluginStorage

__all__ = ["PluginManager", "PluginStorage"]
