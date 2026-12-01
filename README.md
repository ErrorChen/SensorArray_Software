# SensorArray Desktop Host / SensorArray 桌面端上位机

**[English](#english-documentation) | [简体中文](#中文文档) | [Changelog / 版本迭代记录](CHANGELOG.md)**

---

<a id="english-documentation"></a>

## English Documentation

### 1. Overview

**SensorArray Desktop Host** (`v2.1.0`, targeting firmware contract `5cc4d7d` protocol v2) is a cross-layer desktop instrumentation host built with **Electron**, **React + TypeScript + ECharts**, and a local **Python FastAPI** sidecar for the **SensorArray 8×8 multi-modal measurement matrix**.

It supports homogeneous and per-row heterogeneous acquisition across three physical quantities:
- **Capacitance (`CAP`)** — `pF` (with 33 pF hardware circuit offset compensation, user per-cell offsets, 2 s median baseline capture, and `ΔC/C0 %` relative mode)
- **Voltage (`VOLT`)** — `V` (signed integer microvolts `scale=-6`, packed `PGA` gain/bypass diagnostics, boot-matched VSS-relative derivation, and capability-aware external `RAILCFG` calibration when `railMonitor=unavailable`)
- **Resistance (`RES`)** — `Ω` (integer milliohms `scale=-3` and packed `PGA` diagnostics)

Two independent, strictly correlated command transactions configure measurement modes:
- **`MODE=CAP|VOLT|RES`** — Quick action that atomically switches all 8 rows at a verified firmware frame boundary (`MACK` → `MAPP` / `MERR`).
- **`ROWMODES=<8 chars>`** — Atomic 8-row profile configuration using `C`, `V`, and `R` (e.g., `ROWMODES=RVVCCVVR` sets `S1/S8=RES`, `S2/S3/S6/S7=VOLT`, `S4/S5=CAP` via `RMACK` → `RMAPP` / `RMERR`).

All four transports — **USB Serial (including ESP32-S3 OTG dual-CDC `303A:4042` role classification)**, **Bluetooth LE (`00FF` / `FF10..FF30`)**, **Wi-Fi UDP (`3333..3335`)**, and **Offline Replay** — feed the exact same content-routed Python protocol v2 parser layer (`PROTO v2`, atomic `CONFIG`/`CONFIG?` identity authority, `B20` preview isolation, `ADSFAULT*`, `K` trailer identity verification), `ConfigArbiter`, compact domain stores, shared derived-voltage transform, and React UI.

---

### 2. Repository Structure

All `npm` scripts and Python tooling live directly at the repository root `/` (no nested `desktop/` wrapper), and source/test files are organized by responsibility, with every module kept modular and under 500–700 lines:

```text
SensorArray_Software/
├── package.json                 # Root npm scripts, dependencies & electron-builder config
├── pyproject.toml               # Python package, pytest & ruff configuration
├── main.py                      # Standalone Python backend CLI launcher
├── tsconfig*.json               # TypeScript configs (frontend, electron, e2e)
├── vite.config.ts               # Vite bundler config (frontend -> dist/)
├── vitest.config.ts             # Vitest unit test runner config
├── eslint.config.js             # ESLint v9 flat config
├── playwright.config.ts         # Playwright Electron Replay GUI E2E config
├── CHANGELOG.md                 # Bilingual version & iteration changelog
│
├── assets/                      # Unified static & brand assets
│   ├── icon.png                 # Master high-resolution application icon
│   ├── icons/                   # Generated Electron/Windows ICO & multi-size PNGs
│   └── public/                  # Vite static web icons (favicon.ico, icon-192/512.png)
│
├── backend/                     # Python backend & core sensor-array engine
│   ├── sensorarray_app/         # Transport, protocol, domain, stores & services
│   │   ├── app/                 # SensorArrayRuntime + lifecycle & baseline/frame mixins
│   │   ├── domain/              # Typed frames, status/command events, CAP/VOLT/RES, telemetry
│   │   ├── protocol/            # ProtocolRegistry, C/V/R, mixed M/MR/K, modular log decoders
│   │   ├── services/            # Strict command transactions, synchronizer, recorder, discovery
│   │   ├── store/               # Domain-isolated MatrixStore & gates, history, raw log, telemetry
│   │   └── transport/           # Serial, BLE, Wi-Fi UDP, Replay, session & envelope
│   └── sensorarray_backend/     # FastAPI HTTP/WebSocket server & snapshot layer
│       ├── api/                 # REST routers (transport, measurement, rows, setup, I/O, WS)
│       └── core/                # Modular BackendRuntime mixins, session_data/ V3 codecs, snapshot
│
├── electron/                    # Electron host process, CJS preload bridge & sidecar manager
│   ├── main.ts                  # Window lifecycle, file/save-path dialogs & screenshot IPC
│   ├── preload.cts              # CommonJS preload bridge (window.sensorarrayDesktop)
│   ├── backendProcess.ts        # Dynamic port probing (8888..8988) & /health supervision
│   ├── backendPortPolicy.ts     # Candidate loopback port policy
│   └── devLauncher.cjs          # Local development Electron launcher
│
├── frontend/                    # React + TypeScript + ECharts renderer UI
│   ├── index.html               # Vite HTML entry
│   ├── main.tsx                 # React root mount
│   ├── App.tsx                  # Decoupled ingest/presentation state & split-pane workspace
│   ├── api/                     # Typed HTTP & WebSocket clients + backend contract types
│   ├── components/              # Heatmap, TrendGrid, SetupPanel, AdvancedPanel, CommandPanel, LogPanel, StatusBar
│   ├── state/                   # Store projections, setup profile migration, log & layout helpers
│   └── styles/                  # Modular CSS (app.css -> base, layout, charts, controls, consoles)
│
├── tests/                       # Unified test suites grouped by kind
│   ├── python/                  # Python pytest unit & integration tests
│   ├── frontend/                # Frontend Vitest component & state unit tests
│   ├── e2e/                     # Real Electron + Python sidecar Playwright Replay GUI E2E
│   ├── hil/                     # Modular real-hardware Electron HIL runner & test phases
│   └── fixtures/                # Firmware-reference & legacy protocol fixtures
│
├── docs/                        # Detailed architecture, protocol, desktop & validation docs
└── scripts/                     # Icon generator (generate_icons.py) & Windows packager (package_windows.ps1)
```

---

### 3. System Architecture & Data Flow

```text
Serial / BLE (FF11, FF20, FF30) / Wi-Fi UDP / Replay
                        │
                        ▼
       Transport Envelope + BLE Reassembler
                        │
                        ▼
                ProtocolRegistry
      ┌─────────────────┼─────────────────┐
      ▼                 ▼                 ▼
 C/V/R Parser    Mixed M/MR/K     TextLogProtocol
                 Frame Parser   (Logs, Telemetry, TX)
      └─────────────────┼─────────────────┘
                        ▼
  CommandService + MatrixStore + HistoryStore + TelemetryStore
                        │
                        ▼
    BackendRuntime Snapshot + Authoritative Colour Ranges
                        │
                 FastAPI REST + WS
                        │
                        ▼
        React UI + Single Physical Nx8 ECharts Heatmap
```

Key architectural invariants:
- **Firmware Wire Authority:** Targets sibling firmware [`SensorArray`](https://github.com/ErrorChen/SensorArray) commit `8045e9e9ec9599533c52c15dfcb6002f79fd15f1`.
- **Strict Command Correlation:** `MACK` / `RMACK` only mark a request `accepted`. Applied modes/profiles update **only** on matching `MAPP` / `RMAPP` with correlated `requestId`, `generation`, and boundary `seq`. Data frames never fabricate command completion.
- **Single BLE Client:** Subscribes once to `FF11` (CTRL TX), `FF20` (DATA), and `FF30` (LOG). Fragment reassembly precedes `ProtocolRegistry` routing.
- **Domain-Isolated Caches & Colour Scales:** `MatrixStore` maintains separate `CAP`, `VOLT`, and `RES` 8×8 value caches and active geometry `ROWS=1..8`. Backend publishes independent ranges for `cap_absolute`, `cap_delta`, `voltage`, and `resistance` using only active, finite, valid, fresh, non-error cells.
- **Decoupled Ingest & Presentation:** High-rate acquisition and lossless scientific disk recording are never throttled by UI frame rendering (`requestAnimationFrame` coalescing).

---

### 4. Quick Start & Development

#### Prerequisites
- **Python** `>= 3.11` (virtual environment in `.venv`)
- **Node.js** `>= 20` & **npm**

#### 1) Install Dependencies (from Repository Root)

**Linux / macOS:**
```bash
python3 -m venv .venv
./.venv/bin/python -m pip install -e ".[dev]"
npm install
```

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
npm.cmd install
```

#### 2) Launch the Desktop Application

```bash
npm run desktop
```

Electron compiles the main/preload bundle, starts Vite on `127.0.0.1:5173`, spawns the Python FastAPI sidecar on the first healthy loopback port in `8888..8988`, verifies `GET /health`, and opens the desktop workspace.

To run the Python backend standalone (e.g. for API debugging):
```bash
./.venv/bin/python -m sensorarray_backend --host 127.0.0.1 --port 8888
```

---

### Scientific recording and compact export / 科学记录与紧凑导出

Measurements, operation events and diagnostic logs use separate paths. For long runs, finalise lossless recording and use **Export complete recording (ZIP)**; the regular File export covers only retained history. See [recording and export format / 科学记录与导出规范](docs/scientific-recording-and-export.md). See [joint hardware and real-GUI validation, 30 Nov–1 Dec 2026](docs/joint-hardware-gui-validation-20261201.md) for all 64 completed configurations, 62 strict independent passes, the two high-rate BLE capacity-related REVIEW windows and the actual import/export, cold-start and reconnect evidence.

### 5. Key REST & WebSocket Endpoints

| Method & Path | Purpose |
| :--- | :--- |
| `GET /health` | Sidecar readiness probe (`{"ok": true, "service": "sensorarray_backend"}`) |
| `GET /api/status` | Full authoritative snapshot (connection, measurement, rowProfile, matrix, telemetry, colourRanges) |
| `WS  /ws/stream` | Real-time snapshot & history stream |
| `POST /api/rows` | Request active physical row count (`1..8`) |
| `GET / POST /api/measurement/mode` | Query or issue global `MODE=CAP\|VOLT\|RES` transaction (requires current-boot rail evidence on non-isolated boards; may chain explicitly supplied external rails) |
| `GET / POST /api/measurement/row-modes` | Query or issue atomic 8-row `ROWMODES=<8 chars>` transaction (`{"modes": [...]}`) |
| `POST /api/measurement/rail` | Apply external `RAILCFG=<AVDD_uV>,<AVSS_uV>` calibration outside `VOLT` (for `railMonitor=unavailable` boards) |
| `GET /api/export/session` | Export bounded history in compact V3 (`csv`, `xlsx`, `mat`, `h5`, `zip`) |
| `GET /api/export/recording` | Stream a clean finalised full-recording ZIP, including separate events |
| `POST /api/import/session` | Import saved session file into offline inspection / Replay |

---

### 6. Validation Gates & Packaging

Run all software quality gates directly from the repository root:

```bash
# Python static & unit/integration checks
./.venv/bin/python -m compileall backend tests/python scripts
./.venv/bin/python -m ruff check .
./.venv/bin/python -m pytest -q

# Frontend & Electron checks
npm run typecheck
npm run lint
npm test
npm run build

# Full Electron + Python sidecar + WebSocket Replay GUI E2E acceptance
npm run test:e2e
```

> **Evidence Boundary:** `npm run test:e2e` launches the real Electron shell, CJS preload bridge, built local `dist/index.html`, and live Python FastAPI sidecar over Replay fixtures (writing screenshots to `validation_artifacts/gui/`). Real board Serial/BLE/Wi-Fi verification is executed separately via `npm run test:hardware` (`node tests/hil/runHardwareHil.mjs --phase=...`) when physical hardware is attached.

#### Windows NSIS Installer Packaging

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\package_windows.ps1
npm.cmd run test:packaged
```

Output artifacts (`win-unpacked/SensorArray.exe` and the NSIS installer) are generated in `release/` with a bundled PyInstaller backend sidecar—end users do not need Python or Node.js installed.

---

### 7. Documentation Index

- [Changelog / Iteration History](CHANGELOG.md)
- [System Architecture](docs/architecture.md)
- [Desktop UI Guide](docs/desktop_app.md)
- [Measurement Protocol Compatibility](docs/measurement-protocol.md)
- [Validation & Acceptance Specification](docs/validation.md)

---

<a id="中文文档"></a>

## 中文文档

### 1. 项目简介

**SensorArray 桌面端上位机（SensorArray Desktop Host `v2.1.0`，适配固件 `5cc4d7d` 协议 v2）** 是面向 **8×8 多模态传感器阵列** 的跨层桌面测控与科学采集软件，采用 **Electron 桌面容器 + React/TypeScript/ECharts 前端 + Python FastAPI 本地后端 Sidecar** 架构构建。

系统原生支持三种物理量的全阵列同构采集及按行异构混合采集：
- **电容（`CAP`）**：单位 `pF`，内置 33 pF 硬件电路偏置补偿、单点用户校准偏移、2 秒中位数基线采集以及 `ΔC/C0 (%)` 相对变化率视图。
- **电压（`VOLT`）**：单位 `V`（底层有符号整数微伏 `scale=-6`），支持压缩 `PGA` 增益/旁路状态诊断、基于同启动周期（`bootId`）轨跨度的 VSS 相对电压派生，以及针对 `railMonitor=unavailable` 板型的外部 `RAILCFG` 按需校准串联。
- **电阻（`RES`）**：单位 `Ω`（底层整数毫欧 `scale=-3`），支持 `PGA` 增益状态与开路/超量程错误码（`Xhh`）透明呈现。

支持两套相互独立、严格校验请求 ID 的模式切换事务：
- **`MODE=CAP|VOLT|RES`**：兼容旧版的一键全行切换动作（严格遵循 `MACK` 接收 → `MAPP` 帧边界生效 / `MERR` 拒绝）。
- **`ROWMODES=<8字符>`**：8 行配置原子下发（`C`/`V`/`R`，例如 `ROWMODES=RVVCCVVR` 将 `S1/S8` 设为电阻、`S2/S3/S6/S7` 设为电压、`S4/S5` 设为电容，严格遵循 `RMACK` → `RMAPP` / `RMERR`）。

**USB 串口（含 ESP32-S3 OTG 双 CDC `303A:4042` 数据/调试口识别）**、**低功耗蓝牙（BLE `00FF` / `FF10..FF30`）**、**Wi-Fi UDP（`3333..3335`）** 与 **离线回放（Replay）** 四种传输方式共享同一套内容路由解析器（支持 `PROTO v2`、`CONFIG`/`CONFIG?` 原子权威状态、`B20` 预览隔离、`ADSFAULT*` 故障解析与 `K` 帧尾独立身份校验）、`ConfigArbiter` 仲裁器、紧凑型强类型存储、统一派生电压变换与前端视图。

---

### 2. 仓库目录结构

`v2.0.0` 已将 `npm` 与工程配置全面提升至仓库根目录 `/`，无需再进入子目录操作；全部源码与测试按职责归口分类，并已将所有千行级大文件拆分为职责单一的小模块（单文件均低于 500–700 行）：

```text
SensorArray_Software/
├── package.json                 # 根级 npm 脚本、依赖与 electron-builder 打包配置
├── pyproject.toml               # Python 包定义、pytest 与 ruff 配置
├── main.py                      # Python 后端命令行独立启动入口
├── tsconfig*.json               # TypeScript 编译配置（前端、Electron、E2E）
├── vite.config.ts               # Vite 前端打包配置（输入 frontend/，输出 dist/）
├── vitest.config.ts             # Vitest 前端单元测试配置
├── eslint.config.js             # ESLint v9 代码检查配置
├── playwright.config.ts         # Playwright Electron GUI 回放端到端测试配置
├── CHANGELOG.md                 # 中英双语版本迭代历史记录
│
├── assets/                      # 统一静态与品牌图标资源
│   ├── icon.png                 # 主源图标
│   ├── icons/                   # 自动生成的 Electron / Windows 多尺寸 PNG 与 ICO 图标
│   └── public/                  # Vite 静态公共图标（favicon.ico, icon-192/512.png）
│
├── backend/                     # Python 后端服务与核心传感器引擎
│   ├── sensorarray_app/         # 传输层、协议解析、领域模型、状态存储与核心服务
│   │   ├── app/                 # SensorArrayRuntime 主控 + 生命周期事件与基线/帧处理模块
│   │   ├── domain/              # 强类型数据帧、状态/事务模型、CAP/VOLT/RES 换算、遥测模型
│   │   ├── protocol/            # ProtocolRegistry、C/V/R 解析、M/MR/K 混合帧解析、模块化日志解码器
│   │   ├── services/            # 模块化严格命令事务状态机、同步器、科学录制、设备发现
│   │   ├── store/               # 分域隔离 MatrixStore 与帧门控、历史环、原始日志缓存、遥测存储
│   │   └── transport/           # Serial、BLE、Wi-Fi UDP、Replay 传输层实现与会话管理
│   └── sensorarray_backend/     # FastAPI HTTP/WebSocket 接口与快照编排层
│       ├── api/                 # 按领域拆分的 REST 路由与 WebSocket 流端点
│       └── core/                # 模块化 BackendRuntime Mixins、session_data/ V3 多格式编解码、快照
│
├── electron/                    # Electron 桌面主进程、CJS Preload 桥接与后端子进程管理
│   ├── main.ts                  # 窗口生命周期、文件选择/默认保存目录与截图 IPC
│   ├── preload.cts              # CommonJS 预加载安全桥接（暴露 window.sensorarrayDesktop）
│   ├── backendProcess.ts        # 8888..8988 动态端口绑定探测、Python 子进程托管与 /health 监控
│   ├── backendPortPolicy.ts     # 本地回环候选端口策略
│   └── devLauncher.cjs          # 本地开发模式 Electron 启动器
│
├── frontend/                    # React + TypeScript + ECharts 渲染端界面
│   ├── index.html               # 页面入口
│   ├── main.tsx                 # React 挂载入口
│   ├── App.tsx                  # 采集与渲染解耦调度、可拖拽分屏工作台
│   ├── api/                     # 强类型 HTTP/WebSocket 客户端与契约类型定义
│   ├── components/              # 热力图、四通道趋势图、配置面板、高级校准面板、命令与日志终端、状态栏
│   ├── state/                   # 快照视图派生、配置迁移、日志分类与布局工具
│   └── styles/                  # 模块化样式表（app.css 聚合 base / layout / charts / controls / consoles）
│
├── tests/                       # 统一分类管理的全部测试套件
│   ├── python/                  # Python pytest 单元与集成测试套件
│   ├── frontend/                # 前端 Vitest 组件与状态单元测试套件
│   ├── e2e/                     # 真实 Electron + Python Sidecar 回放 GUI E2E 测试与打包冒烟测试
│   ├── hil/                     # 模块化实机硬件在环（HIL）测试启动器与各阶段用例
│   └── fixtures/                # 固件参考帧与旧协议兼容测试夹具
│
├── docs/                        # 架构设计、测量协议、桌面交互与验收规范文档
└── scripts/                     # 图标生成脚本（generate_icons.py）与 Windows 打包脚本（package_windows.ps1）
```

---

### 3. 核心设计原则

- **固件字节权威性**：对齐固件仓库 [`SensorArray`](https://github.com/ErrorChen/SensorArray) 提交 `8045e9e9ec9599533c52c15dfcb6002f79fd15f1`（`M/MR/K` 混合帧、短键身份 `rgen/rrid/pgen/prid`、行级独立掩码与反射 CRC-32）。
- **严格命令事务状态机**：`MACK` 与 `RMACK` 仅代表固件已入队接收（`accepted`），绝不提前修改已生效模式；仅当收到匹配请求 ID 的 `MAPP` 或 `RMAPP` 时才切换世代（`generation`）与帧边界序号（`seq`）。数据帧绝不充当事务完成信号，错误码 `Xhh` 绝不静默归零。
- **物理单图多色域热力图**：热力图严格渲染 `S1..S(frame.rows)`（`ROWS=1..8`，无幽灵行）；混合模式下保持单一物理 `N×8` 矩阵，由后端分别提供 `cap_absolute`、`cap_delta`、`voltage`、`resistance` 独立权威色标，单点正电阻自动高于中性色中点而非显示白色，模式切换时历史趋势曲线自动插入断点以防跨单位连线。
- **只读内部轨与断连保活电池遥测**：隔离监测板只读展示供电轨；非隔离板进入 VOLT 前须有当前启动的有效轨或明确外部校准，不自动复用旧值。界面展示固件监测的 `AVDD - AVSS` 跨度与新鲜度；电池遥测分离维护 `latest`（最新采样尝试）与 `lastGood`（最近有效电压），单次采样超时或同设备短暂重连保留上次有效电压并标注 `stale`/原因，更换板卡身份时自动清空隔离。
- **高帧率采集与 UI 渲染解耦**：后端异步科学录制器与有界日志磁盘缓存独立于前端 `requestAnimationFrame` 渲染帧率，避免 UI 渲染影响科学落盘；BLE 传输容量限制与录制丢失独立报告。

---

### 4. 快速开始与本地运行

#### 环境依赖
- **Python** `>= 3.11`（推荐使用项目根目录 `.venv` 虚拟环境）
- **Node.js** `>= 20` 与 **npm**

#### 1）安装依赖（直接在仓库根目录执行）

**Linux / macOS：**
```bash
python3 -m venv .venv
./.venv/bin/python -m pip install -e ".[dev]"
npm install
```

**Windows（PowerShell）：**
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
npm.cmd install
```

#### 2）启动完整桌面端应用

```bash
npm run desktop
```

该命令会自动编译 Electron 主进程与 `preload.cjs`，启动本地 Vite 服务与 Python FastAPI Sidecar（自动探测 `8888..8988` 可用端口并校验 `/health`），随后打开 SensorArray 桌面主窗口。

如需单独启动 Python 后端进行接口联调：
```bash
./.venv/bin/python -m sensorarray_backend --host 127.0.0.1 --port 8888
```

---

### 5. 质量门禁、GUI 验证与打包

所有测试、检查与构建命令均在**仓库根目录**直接运行：

```bash
# 1. Python 字节码编译、Ruff 静态检查与 Pytest 全量测试
./.venv/bin/python -m compileall backend tests/python scripts
./.venv/bin/python -m ruff check .
./.venv/bin/python -m pytest -q

# 2. 前端与 Electron 类型检查、ESLint、Vitest 单元测试与生产构建
npm run typecheck
npm run lint
npm test
npm run build

# 3. 真实 Electron + Python Sidecar + WebSocket 回放 GUI 端到端验收测试
npm run test:e2e
```

> **验证边界说明**：`npm run test:e2e` 会真实拉起打包后的本地前端产物 `dist/index.html`、Electron 主进程、`preload.cjs` 桥接与 Python FastAPI 后端进程，通过 Replay 夹具完整走通协议解析、状态机、WebSocket 推送与 ECharts 渲染，并将验收截图输出至 `validation_artifacts/gui/`（无需连接物理硬件板卡即可验证上位机软件完整可用）。接入真实硬件板卡后的串口/BLE/Wi-Fi 硬件在环验收请使用 `npm run test:hardware`（`node tests/hil/runHardwareHil.mjs --phase=...`）。

#### Windows 安装包一键构建

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\package_windows.ps1
npm.cmd run test:packaged
```

构建产物位于根目录 `release/`（含免安装目录 `release/win-unpacked/SensorArray.exe` 与 NSIS 安装程序），内置 PyInstaller 打包的独立后端 Sidecar，终端用户无需安装 Python 或 Node.js。

---

### 6. 文档导航

- [版本迭代记录（CHANGELOG.md）](CHANGELOG.md)
- [系统架构设计（docs/architecture.md）](docs/architecture.md)
- [桌面端交互说明（docs/desktop_app.md）](docs/desktop_app.md)
- [测量协议兼容说明（docs/measurement-protocol.md）](docs/measurement-protocol.md)
- [测试与验收规范（docs/validation.md）](docs/validation.md)
