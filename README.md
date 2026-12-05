# 股海星图开源版（Guhai Atlas OS）

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3%20%2B%20Plugin%20Exception-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB.svg)](pyproject.toml)

装在自己电脑上、只给自己用、不用登录的 A 股股票研究框架。

读取本机通达信盘后数据（或自定义数据源插件），持仓、观察池、自建股票池、台账与本地策略全部保存在你自己的电脑上。
开源版可完全独立离线/本地使用；如果你希望接入更丰富的算法与社区生态，也可以按需连接股海星图市场（默认不内置、不自动连接，完全由你自主决定）。

- **官方网站**：<https://www.guhaivip.com>
- **开源仓库**：<https://github.com/liushuishengcai/guhai-atlas-os>
- **股海星图市场地址（可选连接）**：`https://gp.guhaivip.com`
- **插件开发者文档**：[docs/插件开发者文档.md](docs/插件开发者文档.md)
- **许可证**：[AGPL-3.0](LICENSE) + [插件例外条款](LICENSE-EXCEPTION.md)（`examples/plugins` 示例插件为 MIT）

---

## 核心特性

- **个人数据只在本机、无需登录**：本地无账号密码体系，数据存在本机 SQLite 与面板库，每日自动备份，支持一键导出与恢复。
- **多周期 K 线与通达信无缝内嵌**：内置日/周/月/季及 5m/30m 多周期 K 线、均线/布林带/MACD/KDJ/RSI 常规指标；双目标前端构建兼容 Chromium 81，可直接嵌入通达信自定义版面实现切股联动与黑白皮肤跟随。
- **交易管理与条件选股**：我的持仓、观察池、持仓台账（只追加记录）、自建股票池、条件选股。
- **本地创作与不限次回测**：内置通达信子集公式引擎、积木策略编辑器与本地回测内核，本机不限次数运行。
- **开放插件体系与 SDK**：支持 K 线图层、持仓/观察池扩展列、数据函数、选股器、自定义页面、定时任务、数据源适配器、消息推送渠道等扩展点；附带 `atlas-sdk` 脚手架、金样测试、静态检查与开发者模式热重载。
- **局域网多端访问**：默认开启局域网配对访问，同一 Wi-Fi 下手机浏览器扫码或确认 6 位配对码即可使用。
- **盘中实时行情本机直取**：内置通达信本地 TQ 与腾讯公开行情（可在「本机设置 → 实时行情」自由开关和排序），不经由外部中转。
- **按需连接股海星图市场（完全可选）**：使用 RFC 8628 设备授权（扫码/配对码，本机不接触账号密码），按需浏览市场、下载公开指标/策略与官方签名社区插件、调用云端远程算法插件、订阅策略 14:30 调仓信号，或将本机创作的作品与插件发布到市场。

---

## 快速开始

### 方式一：Windows 64 位免安装包（推荐）

无需安装 Python 或 Node.js：

1. 前往 [Releases](https://github.com/liushuishengcai/guhai-atlas-os/releases/latest) 下载最新的 `GuhaiAtlasOS-<版本>-win64.zip`。
2. 解压到任意文件夹（不要放在临时目录），双击 **`股海星图.exe`**。
3. 首次启动会自动打开浏览器进入设置向导：
   - 选择或自动查找电脑上的通达信安装目录（请先在通达信中完成「盘后数据下载」）；
   - 点击建库（首次全市场建库约 1 分钟）；
   - 「连接市场」步骤可直接跳过，日后随时在设置中配置。
4. 之后程序在右下角系统托盘运行，桌面会自动创建快捷方式，托盘菜单支持开关开机自启；卸载时双击 `卸载.cmd` 并选择是否保留个人数据。

### 方式二：macOS 免安装包（Apple Silicon / Intel）

无需安装 Python、Homebrew 或 Node.js：

1. 前往 [Releases](https://github.com/liushuishengcai/guhai-atlas-os/releases/latest) 按芯片架构下载：
   - Apple Silicon（M1 / M2 / M3 / M4）：`GuhaiAtlasOS-<版本>-macos-arm64.zip`
   - Intel Mac：`GuhaiAtlasOS-<版本>-macos-x86_64.zip`
2. 解压后双击 **`股海星图.app`**，自动后台启动服务并打开浏览器 `http://127.0.0.1:17800/`；需要停止时双击 **`停止股海星图.command`**。
3. 首次打开若 macOS 提示「无法验证开发者」（开源包未购买商业签名）：右键点击 `股海星图.app` → 选择「打开」，或在终端执行 `xattr -cr "股海星图.app"` 后再双击打开。
4. 个人数据保存在 `~/.guhai-atlas`，支持通过 CSV 等数据源插件或本地盘后目录建库。

### 方式三：Docker / NAS 部署（Linux / macOS / Windows）

官方镜像同时提供 `linux/amd64` 与 `linux/arm64` 多架构构建，托管在 GitHub Container Registry：

```bash
# 一键启动（数据持久化到当前目录 ./data）
docker run -d --name guhai-atlas-os \
  -p 17800:17800 \
  -v "$(pwd)/data:/data" \
  --restart unless-stopped \
  ghcr.io/liushuishengcai/guhai-atlas-os:latest
```

或使用仓库内置的 [docker-compose.yml](docker-compose.yml)：

```bash
docker compose up -d
```

- 本机浏览器直接打开 `http://127.0.0.1:17800/` 即可使用（镜像已内置前端与 Docker 网桥回环信任）。
- **NAS / 局域网服务器部署**：若通过局域网 IP（例如 `http://192.168.1.50:17800/`）访问，请在环境变量中显式配置：
  - `ATLAS_OS_ALLOWED_HOSTS=192.168.1.50`（允许访问的 Host，多个用逗号分隔，反向代理场景可设 `*`）
  - `ATLAS_OS_TRUST_LOCAL_NETS=172.16.0.0/12,192.168.1.0/24`（信任的管理电脑 IP 或家庭内网网段）
- 若宿主机存有通达信盘后数据目录，可只读挂载 `-v /path/to/new_tdx:/tdx:ro` 并在向导中填写 `/tdx`。

### 方式四：源码运行（开发者）

环境要求：**Python 3.12**、[`uv`](https://docs.astral.sh/uv/)、**Node.js 20+**。

```powershell
# 1. 安装 Python 依赖（工作区包含 atlas-core / atlas-os / atlas-sdk）
uv sync

# 2. 构建前端（含现代浏览器包 + Chromium 81 兼容包）
cd web
npm install
npm run build
cd ..

# 3. 查看本机配置与自动检测到的通达信目录
uv run python -m atlas_os info

# 4. 从通达信本地数据建 K 线库（可加 --tdx <通达信目录>）
uv run python -m atlas_os build

# 5. 启动本地服务（浏览器访问 http://127.0.0.1:17800/ ，加 --no-lan 仅限本机访问）
uv run python -m atlas_os run
```

开发调试常用命令：

```powershell
# 运行全部后端测试
uv run pytest

# 修改前端时启动开发服务器（http://127.0.0.1:17801/，API 代理至 17800）
cd web
npm run dev
```

> 若未构建前端，访问 `http://127.0.0.1:17800/` 会显示简易引导页（支持配置通达信目录、建库与局域网配对）。

---

## 通达信内嵌使用

在通达信定制版面中插入一个「浏览器 / 自定义网页」单元，填写以下本地地址即可：

```text
http://127.0.0.1:17800/tdx?code=xxxxxx&sc=##SETCODE##&tdxbk=##tdxbk##&tdxbkcolor=##tdxbkcolor##
```

- 切换股票时通达信会自动替换 `code` 与 `sc` 参数，`tdxbk` / `tdxbkcolor` 用于自动跟随通达信黑/白皮肤。
- 也可以把自定义插件页面嵌进通达信网页单元（具体地址在「插件中心 → 我的」里一键复制）。
- 更多通达信版面配置说明可参考官网教程：<https://www.guhaivip.com/#tdx-guide>。

---

## 可选：连接股海星图市场

开源版**默认不内置、不自动连接任何远程市场地址**（`config.toml` 中 `[market] url = ""`），你可以完全离线/本地使用全部基础与创作功能。

如果你需要使用股海星图市场的社区插件、公开指标/策略、云端远程算法插件、策略调仓订阅或发布自己的作品：

1. 启动开源版后，进入 **「本机设置 → 连接市场」**（或在首次向导中进入该步骤）。
2. 在市场地址栏中手动填写官方市场地址：
   ```text
   https://gp.guhaivip.com
   ```
3. 点击获取配对码，用已登录股海星图账号的手机扫码，或在网页版「设备管理 → 添加设备」输入配对码完成授权。
4. 随时可以在本机设置或平台「设备管理」中一键解绑/吊销设备令牌。

---

## 数据目录与局域网访问

- **默认数据目录**：Windows 为 `%LOCALAPPDATA%\GuhaiAtlasOS`，Linux / macOS 为 `~/.guhai-atlas`（可通过环境变量 `ATLAS_OS_HOME` 自定义）。
- **目录内容**：`config.toml`（配置）、`secrets.bin`（本机加密存储的令牌与推送密钥）、`db/local.sqlite3`（业务库）、`panel/`（K 线面板库）、`plugins/`（已装插件）、`logs/`（日志）、`backups/`（每日自动备份，保留 14 份）。
- **默认端口**：`17800`（可在 `config.toml` 的 `[server] port` 修改）。
- **局域网手机访问**：同一局域网下的手机打开 `http://<电脑局域网 IP>:17800/`，页面会显示 6 位配对码，在电脑端点击「允许」即可绑定使用。

---

## 插件开发

```powershell
uv run atlas plugin new my-plugin --id me/my-plugin --kind layer,screener   # 生成插件骨架
uv run atlas plugin check my-plugin                                        # 清单与静态规范检查
uv run atlas plugin test my-plugin                                         # 检查 + 金样 + 单元测试
uv run atlas plugin pack my-plugin                                         # 打包为 .atlaspkg
```

开发时在 **「插件中心 → 我的」** 开启「开发者模式」并关联插件目录，修改文件会自动热重载。
详细规范见 [docs/插件开发者文档.md](docs/插件开发者文档.md)，参考源码见 `examples/plugins/`（MIT 许可）：

| 示例插件 | 演示扩展点 |
|---|---|
| `examples/plugins/range-marks` | K 线图层引擎、前端绘制、金样测试 |
| `examples/plugins/new-high` | 条件选股器、全市场日线读取 |
| `examples/plugins/csv-folder` | 自定义数据源适配器（从 CSV 建库） |
| `examples/plugins/wecom-bot` | 消息推送渠道（企业微信群机器人） |

---

## 仓库结构

| 目录 | 说明 |
|---|---|
| `packages/atlas-core` | 核心引擎：北京时间时钟、交易日历、通达信 `vipdoc`/`gbbq` 读取与面板库、公式引擎、回测内核、插件清单契约 |
| `packages/atlas-os` | 本地运行时：本地网关（无登录，Host/Origin 校验 + 本机令牌 + 局域网配对）、SQLite 业务库、建库与调度、插件管理器与子进程隔离运行时、市场客户端 |
| `packages/atlas-sdk` | 插件开发包：`atlas plugin` 命令行、静态检查、测试夹具（AGPL-3.0 + 插件例外） |
| `examples/plugins` | 官方示例插件（MIT） |
| `web/` | 本地版前端（Vite + Preact，双目标构建支持 Chromium 81） |
| `tools/` | 多平台打包脚本：Windows 免安装包（`tools/build_portable.py`）与 macOS `.app` 免安装包（`tools/build_macos.py`） |
| `Dockerfile` / `docker-compose.yml` | 多架构 Docker 镜像（`linux/amd64` + `linux/arm64`）与 Compose 部署模板 |
| `docs/` | 插件开发者文档 |

---

## 自行打包（Windows / macOS / Docker）

```powershell
# Windows 64 位免安装包（产物在 var\build\GuhaiAtlasOS-<版本>-win64.zip）
cd web && npm run build && cd ..
uv run python -X utf8 tools\build_portable.py
```

```bash
# macOS 免安装包（需在 macOS 上运行，产物在 var/build/GuhaiAtlasOS-<版本>-macos-<arch>.zip）
cd web && npm run build && cd ..
python3 tools/build_macos.py

# 本地构建 Docker 镜像
docker build -t guhai-atlas-os:local .
```

---

## 许可证与免责声明

- **开源协议**：本项目整体采用 [GNU AGPL-3.0](LICENSE) 发布，并附带 [插件例外条款](LICENSE-EXCEPTION.md)——仅通过 `atlas_core.plugin`、`atlas_sdk` 公开接口、前端扩展点或 `/api/v1` 接口与本程序交互的独立插件，可自由选择任意许可证发布。`examples/plugins/` 下的示例插件采用 MIT 许可证。
- **免责声明**：本软件仅定位为个人股票投资研究工具与开源框架，不接入任何券商实盘交易通道，不代客下单，不构成任何投资建议。用户自行接入的数据源、AI 接口、第三方插件及基于本软件做出的一切决策与风险，均由用户自行承担。股市有风险，投资需谨慎。
