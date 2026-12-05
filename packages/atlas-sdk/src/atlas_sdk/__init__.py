"""股海星图插件开发包（atlas-sdk）：插件接口、本地测试工具、命令行 `atlas plugin new / check / test / pack`。

许可证：AGPL-3.0 + 插件例外（仓库根目录 LICENSE-EXCEPTION.md）——只通过这里和 atlas_core.plugin 公开的接口与框架交互的插件，
可以用任何许可证发布。

插件代码运行时用到的接口（K 线、Context、任务的 JobContext）在 atlas_core.plugin 里，这里转出来，写插件时从哪个包导入都行：

    from atlas_sdk import Bars, Context
    from atlas_sdk.testing import Plugin, sample_bars, SampleMarket     # 写测试用

开发者文档：股海星图开源版 docs/插件开发者文档.md。
"""
from atlas_core.plugin import Bars, Context, canonical_bytes, load_manifest
from atlas_core.plugin.job import JobContext, MarketData

__version__ = "0.1.0"
__all__ = ["Bars", "Context", "JobContext", "MarketData", "canonical_bytes", "load_manifest", "__version__"]
