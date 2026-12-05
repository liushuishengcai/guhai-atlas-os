# 贡献指南（Contributing to Guhai Atlas OS）

感谢你关注并参与 **股海星图开源版（Guhai Atlas OS）**！无论是提交 Bug 反馈、改进文档、开发社区插件还是提交框架 PR，都非常欢迎。

---

## 开发环境准备

- **Python 3.12** 与 [`uv`](https://docs.astral.sh/uv/)
- **Node.js 20+**（构建 `web/` 前端时需要）

```powershell
# 安装 Python 依赖（包含开发和测试依赖）
uv sync

# 运行全部后端测试
uv run pytest

# 构建前端并执行 Chromium 81 兼容性检查
cd web
npm install
npm run build
```

---

## 核心工程约定

提交代码前请遵循以下项目约定：

1. **统一使用北京时间**：业务逻辑与调度统一通过 `atlas_core.clock.MarketClock` 获取时间，不直接读取系统本地时间，也不使用 SQLite 的 `datetime('now')`。
2. **如实报告数据缺失**：行情或数据缺失时抛出 `DataError`（插件侧抛 `ValueError`），**绝不补零、绝不拿其他数值冒充**。
3. **文件换行与编码**：所有源码与文档统一使用 **UTF-8 + LF（`\n`）** 换行。
4. **前端兼容通达信内嵌浏览器**：改动 `web/` 后必须通过 `npm run build`（含 Chromium 81 语法兼容性检查）。
5. **插件与框架解耦**：新功能若属于策略算法、特定数据源或推送渠道，优先以插件形式实现（参见 [docs/插件开发者文档.md](docs/插件开发者文档.md)）。
6. **无外部密钥与默认不绑定市场**：代码中不得硬编码密钥、个人路径或内网地址；`[market] url` 保持默认为空，由用户自行填写。

---

## 提交 Pull Request 流程

1. Fork 本仓库并从 `main` 分支新建功能或修复分支。
2. 完成修改并补充对应的单元测试。
3. 确保本地测试和构建全部通过：
   ```powershell
   uv run pytest
   cd web && npm run build
   ```
4. 提交 PR，清晰描述改动背景、影响范围与验证方式。

---

## 许可证说明

- 本项目主体代码采用 **AGPL-3.0** + [插件例外条款](LICENSE-EXCEPTION.md)。
- 向本仓库提交的代码贡献，默认按本仓库所采用的许可证协议授权使用。
- 如果你是开发独立插件（仅通过 `atlas_core.plugin`、`atlas_sdk` 或 `/api/v1` 交互），你可以自由选择任意许可证发布你的插件。
