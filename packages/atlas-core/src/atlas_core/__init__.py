"""股海星图框架核心。

这个包以后会拆成开源仓库（AGPL-3.0，见需求文档 17.7），所以：
- 不得 import atlas_platform 或任何平台专属代码（tests/test_boundary.py 会检查）；
- 不得包含任何核心算法插件的代码、密钥或我方配置。
"""

__version__ = "0.0.1"
