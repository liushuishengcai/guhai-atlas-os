# 股海星图开源版（Guhai Atlas OS）

> **开源、本地优先、免登录的 A 股股票研究工作台与量化回测框架**
> Open-Source, Local-First A-Share Stock Research Workbench, Tongdaxin (TDX) Companion, Formula & Backtesting Engine, and Extensible Plugin Framework.

[![License: AGPL v3 + Plugin Exception](https://img.shields.io/badge/License-AGPL%20v3%20%2B%20Plugin%20Exception-blue.svg)](LICENSE)
[![CI](https://github.com/liushuishengcai/guhai-atlas-os/actions/workflows/ci.yml/badge.svg)](https://github.com/liushuishengcai/guhai-atlas-os/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/liushuishengcai/guhai-atlas-os?label=Release)](https://github.com/liushuishengcai/guhai-atlas-os/releases/latest)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux%20%7C%20Docker-2ea44f.svg)](https://github.com/liushuishengcai/guhai-atlas-os/releases/latest)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB.svg)](pyproject.toml)

装在自己电脑上、只给自己用、不用登录的 A 股股票分析与量化研究软件。
支持直接读取本机 **通达信（TDX）盘后数据**（`vipdoc` 日线/分钟线 + `gbbq` 除权除息）或自定义数据源插件，**持仓、观察池、交易台账、自建股票池、自编公式与策略回测全部保存在本机**。
无需 Docker / Redis / PostgreSQL 即可一键免安装运行，同时提供 **Windows 64 位免安装包**、**macOS（Apple Silicon & Intel）`.app` 应用包** 与 **Docker 多架构镜像（amd64/arm64，适合 Linux / 群晖 / 飞牛 NAS）**。

开源版可 **100% 离线/本地独立使用**；如果你希望使用社区插件、公开指标/策略、云端远程算法或策略调仓订阅，也可以按需连接股海星图市场（默认市场地址为空，不自动联网，完全由用户自行决定）。

- **官方网站与图文教程**：<https://www.guhaivip.com>
- **开源仓库（GitHub）**：<https://github.com/liushuishengcai/guhai-atlas-os>
- **国内镜像（Gitee 码云）**：<https://gitee.com/liushuishengcai/guhai-atlas-os>
- **安装包下载（Windows / macOS）**：[GitHub Releases](https://github.com/liushuishengcai/guhai-atlas-os/releases/latest) ｜ [Gitee Releases（国内镜像）](https://gitee.com/liushuishengcai/guhai-atlas-os/releases)
- **Docker 镜像（GHCR）**：`ghcr.io/liushuishengcai/guhai-atlas-os:latest`
- **股海星图市场地址（可选连接）**：`https://gp.guhaivip.com`
- **市场注册邀请码（可选）**：`8168E48D`（[一键注册](https://gp.guhaivip.com/#/login?tab=register&invite=8168E48D)，仅连接市场时需要账号）
- **插件开发者文档**：[docs/插件开发者文档.md](docs/插件开发者文档.md)
- **开源协议**：[AGPL-3.0](LICENSE) + [插件例外条款](LICENSE-EXCEPTION.md)（`examples/plugins` 示例插件为 MIT）

---

## 目录

- [为什么选择股海星图开源版](#为什么选择股海星图开源版)
- [详细功能说明](#详细功能说明)
  - [1. 多周期 K 线图表与技术指标](#1-多周期-k-线图表与技术指标)
  - [2. 交易管理：持仓、观察池、交易台账与自建股票池](#2-交易管理持仓观察池交易台账与自建股票池)
  - [3. 通达信深度集成与双向联动](#3-通达信深度集成与双向联动)
  - [4. 指标中心：通达信风格公式引擎](#4-指标中心通达信风格公式引擎)
  - [5. 策略中心与本地历史回测引擎](#5-策略中心与本地历史回测引擎)
  - [6. 全市场条件选股](#6-全市场条件选股)
  - [7. 开放插件体系与 atlas-sdk 开发工具链](#7-开放插件体系与-atlas-sdk-开发工具链)
  - [8. 数据源路由与本机直取实时行情](#8-数据源路由与本机直取实时行情)
  - [9. 局域网手机配对、本地安全与自动备份](#9-局域网手机配对本地安全与自动备份)
  - [10. 可选连接股海星图市场与创作者发布](#10-可选连接股海星图市场与创作者发布)
- [快速开始（Windows / macOS / Docker / 源码）](#快速开始windows--macos--docker--源码)
- [通达信内嵌配置](#通达信内嵌配置)
- [可选：连接股海星图市场](#可选连接股海星图市场)
- [数据目录与局域网访问](#数据目录与局域网访问)
- [插件开发快速入门](#插件开发快速入门)
- [仓库结构与自行打包](#仓库结构与自行打包)
- [English Overview](#english-overview)
- [许可证与免责声明](#许可证与免责声明)
- [关键词（Keywords）](#关键词keywords)

---

## 为什么选择股海星图开源版

| 常见痛点 | Guhai Atlas OS 的做法 |
|---|---|
| 担心持仓、策略源码和自选股泄露给云端 | **数据 100% 留在自己电脑**（SQLite + 本地面板库），无需注册登录，无云端账号密码 |
| 通达信自带图表和选股不够现代，但又离不开通达信看盘 | **直接读通达信盘后数据** + **内嵌通达信定制版面**（Chromium 81 兼容 + 切股联动 + 黑白皮肤跟随） |
| 量化框架部署太重（装数据库、Redis、配环境劝退） | **单机零依赖**：Windows/macOS 解压双击即用，Linux/NAS 一行 Docker 启动 |
| 想用 Python 写自定义 K 线图层、选股器、数据源或消息推送 | **全栈插件扩展点 + `atlas-sdk`**：提供脚手架、热重载、金样测试与插件例外许可（插件可自由选协议） |
| 电脑看盘时想在手机上随手查持仓和 K 线 | **局域网访问默认就绪**：同 Wi-Fi 手机扫码或输 6 位配对码即可访问本机工作台 |

---

## 详细功能说明

### 1. 多周期 K 线图表与技术指标

- **全周期覆盖与重采样**：支持 **5 分钟、30 分钟、日线、周线、月线、季线** 一键切换，自动从底层日线/分钟线面板库按 A 股交易日历准确重采样。
- **复权口径自由切换**：内置解析通达信 `gbbq` 除权除息与股本变动文件，支持 **前复权 / 不复权** 实时切换，拒绝数据缺失补零或冒充。
- **内置常用主/副图指标**：支持 **6 条自定义周期与颜色均线（MA）**、**布林带（BOLL）**、**成交量（VOL）**、**MACD**、**KDJ**、**RSI**，并可调节单次加载 K 线根数。
- **高效率看图交互**：
  - 股票代码 / 名称 / 拼音首字母快速搜索，支持从持仓、观察池、自建股票池、指数分组内按 `PageUp` / `PageDown` 快速翻股；
  - 滚轮以光标为中心缩放、拖拽平移、自由十字线与价格轴实时读数、一键全屏、手机端双指缩放与横屏看图；
  - 支持 **纯黑暗色 / 碳灰亮色** 主题、**红涨绿跌 / 绿涨红跌** 配色以及标准/紧凑界面密度切换。
- **图层叠加能力**：K 线图「指标」面板统一管理内置均线、自己编写的公式指标，以及安装的本地或远程算法图层插件。

### 2. 交易管理：持仓、观察池、交易台账与自建股票池

- **我的持仓**：录入股票代码、成本价、持股数、买入日与总资产，自动结合本机实时行情计算 **今日盈亏、浮动盈亏、盈亏比例与单只仓位占比**；表格支持直接内联编辑，并可由插件扩展「止损位 / 压力位 / 支撑位」等计算列。
- **观察池**：统一管理跟踪标的，支持记录加入来源与备注，支持批量筛选及插件扩展诊断列。
- **交易记录（持仓台账）**：每次建仓、加减仓、调成本与清仓操作自动追加至不可篡改的台账记录，也支持手动撰写复盘交易笔记。
- **自建股票池**：按主线题材、行业或个人体系维护多个自定义股票池（单只股票可归入多个池），无缝衔接条件选股与 K 线翻股。

### 3. 通达信深度集成与双向联动

- **免配置读取通达信本地数据**：首次启动向导支持自动扫描电脑上的通达信目录（或手动浏览选择目录），直接读取 `vipdoc` 日线/5 分钟线、`gbbq` 权息数据与证券名称/行业表，全市场首次建库约 1 分钟；收盘后检测到新交易日数据支持低优先级自动增量更新。
- **通达信内嵌浏览器专项优化**：前端采用 **Modern + Legacy（Chromium 81 兼容）双目标构建**，可在通达信内置浏览器中清晰流畅运行；提供 `/tdx` 轻量单图入口，自动接收通达信 `code`、`sc` 参数秒级切股，并通过 `tdxbk` / `tdxbkcolor` 自动适配通达信黑/白皮肤与背景色。
- **反向联动与插件页内嵌**：在工作台列表/选股结果中点击股票可反向联动切换通达信主窗口；自己开发或安装的插件独立页面也可直接生成通达信嵌入网址放进定制版面。

### 4. 指标中心：通达信风格公式引擎

- **通达信子集语法**：采用熟悉的「一句一行、分号结尾」写法（`变量:=表达式;` 为中间变量，`名称:表达式;` 为输出线），支持主图叠加、副图指标与条件选股三类公式。
- **58 个内置常用函数**：涵盖 `MA`、`EMA`、`SMA`、`EXPMA`、`DMA`、`CROSS`、`LONGCROSS`、`HHV`、`LLV`、`HHVBARS`、`LLVBARS`、`REF`、`COUNT`、`BARSLAST`、`BARSSINCE`、`EXIST`、`EVERY`、`BETWEEN`、`IF`/`IFF`、`STD`、`AVEDEV`、`SUM`、`DRAWTEXT`、`DRAWICON`、`STICKLINE` 等常用算子。
- **参数抽取与防未来函数核验**：支持把公式里的周期/阈值抽为可视化可调参数；编辑器实时检查语法并标出行号列号，静态拦截未来函数，保证研究口径严谨。

### 5. 策略中心与本地历史回测引擎

- **零代码 5 步积木策略编辑器**：无需编写 Python 代码即可用下拉与组合块搭建完整量化策略：
  1. **股票池与过滤范围**（全市场 / 指定板块 / 自建池，支持排除 ST、次新、北交所等）；
  2. **嵌套买入条件积木**（支持「全部满足 / 任一满足」多层逻辑，可调用公式指标与插件信号）；
  3. **排序与选股数量**（按因子排序取前 N 只）；
  4. **卖出规则**（止盈、止损、最长持有天数、条件卖出）；
  5. **仓位与交易参数**（支持积木定义与公式文本互转）。
- **本机不限次数历史回测**：基于版本化全市场日线面板库与多进程计算池（自动控制 `OPENBLAS_NUM_THREADS=1` 与单任务超时保护）在本机高速运行。
- **专业多维回测报告**：按历史市场阶段（牛市、熊市、震荡及压力区间）拆解收益率、年化收益、最大回撤、胜率、盈亏比、资金曲线与逐笔成交明细，点击任意一笔交易可直接跳转至对应日期的 K 线图复盘买卖点。

### 6. 全市场条件选股

- 支持基于 **自编选股公式** 或 **已安装的插件选股器** 执行全市场、行业/概念板块或自建股票池筛选。
- 选股结果支持排序、一键联动 K 线逐只复核，并支持批量勾选加入「观察池」或「自建股票池」。

### 7. 开放插件体系与 `atlas-sdk` 开发工具链

- **九大扩展点，覆盖全工作台**：
  - `layer`：K 线主图/副图绘制图层（后端引擎计算 + 前端 Canvas 绘制）
  - `column`：持仓表与观察池自定义扩展列
  - `card`：工作台数据/分析卡片
  - `data`：供前端页面调用的自定义数据函数
  - `screener`：条件选股器的自定义选股条件
  - `page`：独立插件页面（自动注册进左侧导航，且支持嵌入通达信）
  - `job`：基于北京时间与交易日历的插件定时任务（低优先级独立子进程运行）
  - `datasource`：自定义数据源适配器（无需通达信也能接入 CSV、Parquet、Tushare、AKShare 等行情源）
  - `notifier`：自定义消息推送渠道（内置示例包含企业微信群机器人，可扩展飞书、钉钉、Telegram 等）
- **安全治理与开发者体验**：
  - 本地代码插件运行于独立子进程，启动时装载导入钩子与 `sys.addaudithook` 审计钩子，按清单 `permissions`（含 `network:<域名>`）约束联网与文件访问；
  - `.atlaspkg` 插件包支持 **Ed25519 签名校验**、多版本共存一键回滚与吊销清单检查；
  - 配套 `atlas-sdk` 提供 `atlas plugin new / check / test / pack / publish` 命令行、静态规范检查与逐字节金样测试工具；在「插件中心 → 我的」开启开发者模式关联目录即可 2 秒内热重载调试。

### 8. 数据源路由与本机直取实时行情

- **历史盘后数据**：默认内置「通达信本地目录」数据源；也支持通过 `datasource` 插件接入 CSV 文件夹或其他第三方行情接口并统一写入本地面板库。
- **盘中实时报价本机直取**：内置 **通达信本地 TQ**（直连本机运行中的通达信）与 **腾讯公开行情** 两个实时来源，支持在「本机设置 → 实时行情」自由开启、关闭与调整优先级排序，所有行情直接由你的电脑获取，不经过中转服务器。
- **严谨的数据契约**：统一使用北京时间（`MarketClock`）与内置交易日历；休市后使用本地收盘价，盘中若取不到报价如实提示，绝不伪造或补零。

### 9. 局域网手机配对、本地安全与自动备份

- **无登录态下的纵深安全防护**：
  - `Host` 头白名单校验（仅允许本机/局域网地址，阻止 DNS 重绑定攻击）+ 禁止 CORS；
  - 每次启动生成随机本机令牌并嵌入本机同源页面；
  - **局域网设备配对机制**：同一 Wi-Fi 下手机/平板首次访问需展示 6 位配对码（或扫描电脑设置页一次性二维码），在电脑端确认授权后颁发设备令牌，可随时在设置页查看与一键移除已配对设备；
  - 敏感凭据（推送机器人 Webhook 密钥、市场设备令牌等）使用 **Windows DPAPI** 或 **macOS / Linux Fernet 加密** 存入 `secrets.bin`，不进 SQLite 业务库也不进入备份包。
- **每日自动备份与换机迁移**：业务库每日自动快照备份（保留 14 份），设置页「备份与迁移」支持随时手动备份、下载压缩包及在新电脑上一键导入恢复。

### 10. 可选连接股海星图市场与创作者发布

- **完全可选、默认断连**：开源版 `config.toml` 中 `[market] url` 默认留空，不内置服务器地址、不自动上报任何信息。
- **无密码设备授权（RFC 8628）**：如决定连接官方市场（`https://gp.guhaivip.com`），仅需通过手机扫码或输入配对码授权当前设备，本机从不输入、不保存平台账号密码，且随时可一键解绑或吊销。
- **连接后的扩展能力**：
  - 浏览市场插件/指标/策略卡片，一键下载公开分享的公式/策略源码与官方审核签名的社区代码插件；
  - 调用云端远程算法插件（本地仅安装前端显示包，支持断网查看上次缓存结果及 K 线口径不一致提醒）；
  - 订阅上架策略并按交易时段自动轮询 14:30 调仓信号，联动本机消息中心与群机器人推送；
  - 在「开发者中心」或通过 `atlas plugin publish` 将本机创作的指标、积木策略或代码插件直接提交发布到市场。

---

## 快速开始（Windows / macOS / Docker / 源码）

### 方式一：Windows 64 位免安装包（推荐）

无需安装 Python 或 Node.js：

1. 前往 [GitHub Releases](https://github.com/liushuishengcai/guhai-atlas-os/releases/latest) 或国内镜像 [Gitee Releases](https://gitee.com/liushuishengcai/guhai-atlas-os/releases) 下载最新的 `GuhaiAtlasOS-<版本>-win64.zip`。
2. 解压到任意常用文件夹（不要放在临时目录），双击 **`股海星图.exe`**。
3. 首次启动会自动打开浏览器进入设置向导：
   - 自动查找或手动选择通达信安装目录（请先在通达信中完成「盘后数据下载」）；
   - 点击建库（首次全市场建库约 1 分钟）；
   - 「连接市场」步骤可直接跳过，日后随时在设置中配置。
4. 之后程序在右下角系统托盘运行并自动创建桌面快捷方式，托盘菜单支持开关开机自启；卸载时双击 `卸载.cmd` 并可选择保留个人数据。

### 方式二：macOS 免安装包（Apple Silicon / Intel）

无需安装 Python、Homebrew 或 Node.js：

1. 前往 [GitHub Releases](https://github.com/liushuishengcai/guhai-atlas-os/releases/latest) 或国内镜像 [Gitee Releases](https://gitee.com/liushuishengcai/guhai-atlas-os/releases) 按芯片架构下载：
   - **Apple Silicon（M1 / M2 / M3 / M4）**：`GuhaiAtlasOS-<版本>-macos-arm64.zip`
   - **Intel Mac**：`GuhaiAtlasOS-<版本>-macos-x86_64.zip`
2. 解压后双击 **`股海星图.app`**，自动后台启动本地服务并打开浏览器 `http://127.0.0.1:17800/`；停止服务双击 **`停止股海星图.command`**。
3. 首次打开若 macOS 提示「无法验证开发者」（开源包未购买商业签名）：右键点击 `股海星图.app` → 选择「打开」，或在终端执行 `xattr -cr "股海星图.app"` 后再双击打开。
4. 个人数据保存在 `~/.guhai-atlas`，支持通过 CSV 等数据源插件或本地盘后目录建库。

### 方式三：Docker / NAS 部署（Linux / macOS / Windows）

官方镜像同时提供 **`linux/amd64`** 与 **`linux/arm64`** 多架构构建，托管于 GitHub Container Registry（支持免登录直接拉取）：

```bash
# 一键启动（个人数据持久化到当前目录 ./data）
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

- 本机浏览器打开 `http://127.0.0.1:17800/` 即可使用（镜像已内置完整前端与 Docker 网桥回环信任）。
- **群晖 / 飞牛 / Unraid 等 NAS 局域网部署**：若通过局域网 IP（如 `http://192.168.1.50:17800/`）访问，请在环境变量中显式配置：
  - `ATLAS_OS_ALLOWED_HOSTS=192.168.1.50`（允许访问的 Host，多个用逗号分隔，反向代理场景可设 `*`）
  - `ATLAS_OS_TRUST_LOCAL_NETS=172.16.0.0/12,192.168.1.0/24`（信任的管理电脑 IP 或家庭内网网段）
- 若宿主机存有通达信盘后数据目录，可只读挂载 `-v /path/to/new_tdx:/tdx:ro` 并在界面中填写 `/tdx`。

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

---

## 通达信内嵌配置

在通达信定制版面中插入一个「浏览器 / 自定义网页」单元，填写以下本地地址即可：

```text
http://127.0.0.1:17800/tdx?code=xxxxxx&sc=##SETCODE##&tdxbk=##tdxbk##&tdxbkcolor=##tdxbkcolor##
```

- 切换股票时通达信会自动替换 `code` 与 `sc` 参数，`tdxbk` / `tdxbkcolor` 用于自动跟随通达信黑/白皮肤。
- 也可以把自定义插件页面嵌进通达信网页单元（具体地址在「插件中心 → 我的」里一键复制）。
- 更多通达信版面配置与图文教程请参考官网：<https://www.guhaivip.com/#tdx-guide>。

---

## 可选：连接股海星图市场

开源版**默认不内置、不自动连接任何远程市场地址**（`config.toml` 中 `[market] url = ""`），你可以完全离线/本地使用全部基础与创作功能。

如果你需要使用股海星图市场的社区插件、公开指标/策略、云端远程算法插件、策略调仓订阅或发布自己的作品：

1. 启动开源版后，进入 **「本机设置 → 连接市场」**（或在首次向导中进入该步骤）。
2. 在市场地址栏中手动填写官方市场地址：
   ```text
   https://gp.guhaivip.com
   ```
3. 如果还没有股海星图账号，可先在网页端注册（邀请码：**`8168E48D`**，[一键直达注册并自动填入邀请码](https://gp.guhaivip.com/#/login?tab=register&invite=8168E48D)）。
4. 点击获取配对码，用已登录股海星图账号的手机扫码，或在网页版「设备管理 → 添加设备」输入配对码完成授权。
5. 随时可以在本机设置或平台「设备管理」中一键解绑/吊销设备令牌。

---

## 数据目录与局域网访问

- **默认数据目录**：Windows 为 `%LOCALAPPDATA%\GuhaiAtlasOS`，macOS / Linux 为 `~/.guhai-atlas`（可通过环境变量 `ATLAS_OS_HOME` 自定义）。
- **目录内容**：`config.toml`（配置）、`secrets.bin`（加密凭据）、`db/local.sqlite3`（业务库）、`panel/`（K 线面板库）、`plugins/`（已装插件）、`logs/`（日志）、`backups/`（每日自动备份，保留 14 份）。
- **默认端口**：`17800`（可在 `config.toml` 的 `[server] port` 修改）。
- **局域网手机访问**：同一局域网下的手机打开 `http://<电脑局域网 IP>:17800/`，页面会显示 6 位配对码，在电脑端点击「允许」即可绑定使用。

---

## 插件开发快速入门

```powershell
uv run atlas plugin new my-plugin --id me/my-plugin --kind layer,screener   # 生成插件骨架
uv run atlas plugin check my-plugin                                        # 清单与静态规范检查
uv run atlas plugin test my-plugin                                         # 检查 + 金样 + 单元测试
uv run atlas plugin pack my-plugin                                         # 打包为 .atlaspkg
```

详细规范见 [docs/插件开发者文档.md](docs/插件开发者文档.md)，参考源码见 `examples/plugins/`（MIT 许可）：

| 示例插件 | 演示扩展点 |
|---|---|
| `examples/plugins/range-marks` | K 线图层引擎、前端 Canvas 绘制、金样测试 |
| `examples/plugins/new-high` | 条件选股器、全市场日线读取 |
| `examples/plugins/csv-folder` | 自定义数据源适配器（从 CSV 文件夹建库） |
| `examples/plugins/wecom-bot` | 消息推送渠道（企业微信群机器人） |

---

## 仓库结构与自行打包

| 目录 / 文件 | 说明 |
|---|---|
| `packages/atlas-core` | 核心引擎：北京时间时钟、交易日历、通达信 `vipdoc`/`gbbq` 读取与面板库、公式引擎、回测内核、插件清单契约 |
| `packages/atlas-os` | 本地运行时：无登录本地网关、SQLite 业务库、建库与调度、插件管理器与子进程沙箱运行时、市场客户端 |
| `packages/atlas-sdk` | 插件开发包：`atlas plugin` 命令行、静态检查、测试夹具（AGPL-3.0 + 插件例外） |
| `examples/plugins` | 官方示例插件（MIT） |
| `web/` | 本地版前端（Vite + Preact，双目标构建兼容 Chromium 81） |
| `tools/` | 多平台打包脚本：Windows 免安装包（`tools/build_portable.py`）与 macOS `.app` 免安装包（`tools/build_macos.py`） |
| `Dockerfile` / `docker-compose.yml` | 多架构 Docker 镜像（`linux/amd64` + `linux/arm64`）与 Compose 部署模板 |
| `docs/` | 插件开发者文档 |

```powershell
# 打包 Windows 64 位免安装包（产物在 var\build\GuhaiAtlasOS-<版本>-win64.zip）
cd web && npm run build && cd ..
uv run python -X utf8 tools\build_portable.py
```

```bash
# 打包 macOS 免安装包（需在 macOS 上运行，产物在 var/build/GuhaiAtlasOS-<版本>-macos-<arch>.zip）
cd web && npm run build && cd ..
python3 tools/build_macos.py

# 本地构建 Docker 镜像
docker build -t guhai-atlas-os:local .
```

---

## English Overview

**Guhai Atlas OS** is an open-source, local-first stock research and quantitative backtesting workbench built for **China A-Share (沪深京 A 股)** investors and quant developers:

- **Zero-Login & Privacy-First**: Runs entirely on your own machine (Windows portable `.exe`, macOS `.app` for Apple Silicon & Intel, or multi-arch Docker image `linux/amd64` & `linux/arm64`). Holdings, watchlists, trading journals, formulas, and backtests stay in local SQLite & columnar panel storage.
- **Native Tongdaxin (TDX) Integration**: Reads local TDX `vipdoc` daily/minute bars and `gbbq` corporate-action adjustments directly; ships a Chromium-81-compatible frontend bundle designed to embed smoothly inside Tongdaxin custom layouts with bidirectional symbol sync and dark/light theme matching.
- **Formula Engine & No-Code Backtesting**: Includes a 58-function TDX-style formula engine (with static future-function checks), a visual block-based strategy builder, stock screener, and unlimited local historical backtesting with bull/bear market phase breakdowns.
- **Extensible Plugin Architecture & SDK**: Build custom chart layers, portfolio columns, screeners, standalone pages, scheduled jobs, data sources (CSV/Tushare/AKShare), and notification bots (WeCom/Feishu/DingTalk) using `atlas-sdk` under the permissive **Plugin Exception** to AGPL-3.0.
- **Optional Marketplace Connectivity**: Marketplace URL is empty by default (`[market] url = ""`). Users may optionally connect to `https://gp.guhaivip.com` (invite code: `8168E48D`) via passwordless OAuth Device Grant (RFC 8628) to install community plugins, access remote cloud algorithms, or publish their own indicators and strategies.

---

## 许可证与免责声明

- **开源协议**：本项目整体采用 [GNU AGPL-3.0](LICENSE) 发布，并附带 [插件例外条款](LICENSE-EXCEPTION.md)——仅通过 `atlas_core.plugin`、`atlas_sdk` 公开接口、前端扩展点或 `/api/v1` 接口与本程序交互的独立插件，可自由选择任意许可证发布。`examples/plugins/` 下的示例插件采用 MIT 许可证。
- **免责声明**：本软件仅定位为个人股票投资研究工具与开源框架，不接入任何券商实盘交易通道，不代客下单，不构成任何投资建议。用户自行接入的数据源、AI 接口、第三方插件及基于本软件做出的一切决策与风险，均由用户自行承担。股市有风险，投资需谨慎。

---

## 关键词（Keywords）

`股海星图` · `Guhai Atlas OS` · `A股开源股票软件` · `本地股票研究工作台` · `通达信盘后数据` · `通达信 vipdoc 读取` · `gbbq 复权` · `通达信内嵌浏览器` · `通达信定制版面` · `通达信公式引擎` · `多周期 K 线图` · `条件选股` · `持仓管理与交易台账` · `零代码积木策略` · `A股历史回测框架` · `量化插件 SDK` · `企业微信股票推送` · `本地免登录` · `Windows 免安装包` · `macOS 股票软件` · `Docker NAS 部署` · `A-Share Quantitative Trading` · `China Stock Market Analysis` · `Tongdaxin TDX Reader` · `Local-First Stock Workbench` · `Backtesting Engine`
