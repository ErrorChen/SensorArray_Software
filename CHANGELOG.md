# Changelog / 版本迭代记录

All notable architectural, protocol, desktop UI, and verification milestones of **SensorArray Desktop Host** are documented in this file.
本文件记录 **SensorArray 桌面端上位机** 的所有重要架构演进、协议升级、界面改进与验证里程碑。

---

## [v2.0.0] — 2026-11-25 — Unified Root Architecture & Modular Codebase Refactoring / 统一根级架构重组与全模块拆分重构

### English Summary

1. **Hoisted `npm` & Build Tooling to Repository Root (Removed Deep `desktop/` Nesting)**
   - Moved `package.json`, `package-lock.json`, `node_modules/`, `tsconfig.json`, `tsconfig.electron.json`, `tsconfig.e2e.json`, `vite.config.ts`, `vitest.config.ts`, `eslint.config.js`, and `playwright.config.ts` to the repository root `/`.
   - Developers and CI/packaging pipelines now run `npm install`, `npm run desktop`, `npm run dev`, `npm run build`, `npm test`, `npm run lint`, `npm run typecheck`, `npm run test:e2e`, `npm run test:packaged`, and `npm run test:hardware` directly from `/` without `cd desktop`.
   - Updated Electron `main.ts`, `backendProcess.ts`, Vite `root`/`outDir`/`publicDir`, Electron Builder `extraResources`, and `scripts/package_windows.ps1` to resolve paths from the unified root.

2. **Logical Top-Level Directory Reorganization (Grouped by Category)**
   - `assets/` — Unified master `icon.png`, generated multi-size Electron/Windows `icons/`, and Vite static `public/` assets (`scripts/generate_icons.py` updated accordingly).
   - `backend/` — Python backend & domain packages (`sensorarray_app/` and `sensorarray_backend/`), replacing the ambiguous `src/` directory.
   - `electron/` — Electron main process, CommonJS `preload.cts`, dynamic loopback port policy (`8888..8988`), and Python sidecar lifecycle manager.
   - `frontend/` — Pure React + TypeScript + ECharts renderer UI (`index.html`, `main.tsx`, `App.tsx`, `api/`, `components/`, `state/`, `styles/`), free of test-only files.
   - `tests/` — All test suites consolidated under a single top-level directory by category:
     - `tests/python/` — Python `pytest` unit & integration suites.
     - `tests/frontend/` — Frontend `vitest` component & state unit suites (`components/`, `state/`, `helpers/`).
     - `tests/e2e/` — Playwright Electron + Python sidecar Replay GUI E2E (`sensorarray.e2e.ts`, `e2eHelpers.ts`, `fixtureFactory.ts`) and `packagedSmoke.mjs`.
     - `tests/hil/` — Modular real-hardware Electron HIL runner & test phases.
     - `tests/fixtures/` — Shared firmware protocol & legacy fixtures (`b41/`, `current_protocol/`, `legacy_*`).
   - `docs/` & `scripts/` — Architecture/protocol/validation documentation and build/packaging scripts.

3. **Decomposed All >= 1,000-Line Monolithic Files into Cohesive Small Modules (< 500 Lines Each)**
   - **Session V3 Codec (`backend/sensorarray_backend/core/session_data/`, formerly 1,908 lines):** Split into `__init__.py` (facade), `coercion.py` (schema constants & scalar/matrix validators), `models.py` (`SessionFrame`/`SessionModel`), `tabular_schema.py` (long/wide CSV projections & derived voltage), `tabular_io.py` (CSV/XLSX/ZIP codecs), `tensor_io.py` (N×8×8 MAT/HDF5 codecs), and `wire_ascii.py` (ASCII wire serializer).
   - **Backend Runtime (`backend/sensorarray_backend/core/`, formerly 1,367 lines):** Split into `runtime.py` (transport, discovery & device/recording endpoints), `runtime_display.py` (display, selection, baseline, user offsets & authoritative per-domain colour scaling), `runtime_preferences.py` (lifecycle settings, setup profiles & ordered post-bootstrap preference state machine), and `runtime_session_io.py` (session export/import & replay settings restoration).
   - **Matrix Store (`backend/sensorarray_app/store/`, formerly 1,149 lines):** Split into `matrix_store.py` (thread-safe coordinator), `matrix_gate.py` (generation/sequence/geometry/boot-identity quarantine gate), `matrix_frame_builders.py` (64-cell frame normalization & history commit), and `matrix_snapshot.py` (`MatrixSnapshot` & array helpers).
   - **Core App Runtime (`backend/sensorarray_app/app/`, formerly 1,071 lines):** Split into `runtime.py` (`SensorArrayRuntime` root & worker loop), `event_lifecycle_handlers.py` (transport epochs, boot/reset classification, `SF50`/`PERF`/`BL50` drop reconciliation & command/status events), and `baseline_and_frames.py` (frame ingestion, replay boundary & baseline lifecycle).
   - **Command Transaction Service (`backend/sensorarray_app/services/`, formerly 1,044 lines):** Split into `command_service.py` (lifecycle resync & snapshots), `command_handlers.py` (`ROWS`, `MODE`, `ROWMODES`, `RAILCFG` & `ADSCHK` state machines), and `command_records.py` (`CommandRecord` ledger, wire dispatch & timeout mechanics).
   - **Text Log Protocol (`backend/sensorarray_app/protocol/`, formerly 1,028 lines):** Split into `log_protocol.py` (`TextLogProtocol` facade), `log_tags_and_fields.py` (tag registries & field parsers), `log_status_events.py` (battery/rail telemetry, boot/status & ADS diagnostics), and `log_transactions.py` (`MACK/MAPP/MERR`, `RMACK/RMAPP/RMERR`, `RCMD/RAPP` & action decoders).
   - **Domain Models (`backend/sensorarray_app/domain/`, formerly 825 lines):** Modularized into focused frame and status/command model modules with full `models.py` re-exports.
   - **Python Integration Tests (`tests/python/`, formerly 1,024 + 973 lines):** Split into `measurement_test_helpers.py`, `test_row_mode_runtime.py`, `test_mixed_store_and_display.py`, `test_telemetry_store_staleness.py`, `test_mode_and_rail_transactions.py`, `test_session_export_and_replay_integration.py`, and `test_measurement_backend_integration.py` (preserving 100% of test cases).
   - **Frontend Styles (`frontend/styles/`, formerly 1,070 lines):** Split `app.css` into an ordered `@import` barrel over `base.css`, `layout.css`, `charts.css`, `controls.css`, and `consoles.css`, removing obsolete dead selectors while preserving exact cascade order and E2E/HIL class hooks.
   - **Hardware HIL Suite (`tests/hil/`, formerly 2,644 lines) & Replay E2E (`tests/e2e/`, formerly 703 lines):** Split `runHardwareHil.mjs` into 10 ES modules (`runHardwareHil.mjs`, `hilConfig.mjs`, `hilClient.mjs`, `hilSnapshots.mjs`, `hilAssertions.mjs`, `hilGuiActions.mjs`, `hilSustainedRuns.mjs`, and `phases/{serialPhases,lifecycleStressPhases,wirelessPhases}.mjs`), and extracted `tests/e2e/e2eHelpers.ts`.

4. **Documentation & GUI Acceptance Verification**
   - Added this bilingual `CHANGELOG.md` covering full project history and rewrote `README.md` in complete English and Simplified Chinese.
   - Verified with Python `compileall`/`ruff`/`pytest`, TypeScript `typecheck`, `eslint`, `vitest`, production Vite + Electron builds, and full Playwright + Electron + Python sidecar Replay GUI E2E acceptance (`G01`–`G21`).

### 中文迭代摘要

1. **移除深层嵌套，提升 `npm` 与前端工程配置至仓库根目录**
   - 将原 `desktop/` 下的 `package.json`、`package-lock.json`、`node_modules/`、`tsconfig*.json`、`vite.config.ts`、`vitest.config.ts`、`eslint.config.js`、`playwright.config.ts` 全部提升至仓库根目录 `/`，无需再进入子目录执行 `npm` 命令。
   - 同步更新 Electron 主进程路径解析、Python sidecar 启动路径、Vite 构建输出及 `scripts/package_windows.ps1` 打包脚本。

2. **按职责归类重组顶层目录架构**
   - `assets/`：统一存放主图标 `icon.png`、多尺寸桌面图标 `icons/` 与静态资源 `public/`。
   - `backend/`：统一存放 Python 核心业务包 `sensorarray_app/` 与 FastAPI 服务包 `sensorarray_backend/`（替代原语义不明的 `src/`）。
   - `electron/`：Electron 主进程、CJS Preload 桥接、动态端口探测与后端子进程生命周期管理。
   - `frontend/`：纯 React + TypeScript + ECharts 前端业务与模块化样式代码（剥离全部测试文件）。
   - `tests/`：统一归口全部测试资产，细分为 `python/`（Pytest）、`frontend/`（Vitest）、`e2e/`（Playwright Electron GUI 回放验收与打包冒烟）、`hil/`（实机硬件在环测试）与 `fixtures/`（协议测试夹具）。
   - `docs/` 与 `scripts/`：架构协议验收文档与构建脚本。

3. **全面拆分所有 1,000 行及以上大文件（拆分后单文件均控制在 500 行以内）**
   - 拆分会话导入导出 `session_data.py`（1,908 行 → 7 个子模块）、后端运行时 `core/runtime.py`（1,367 行 → 4 个 Mixin 模块）、矩阵存储 `matrix_store.py`（1,149 行 → 4 个模块）、核心运行时 `app/runtime.py`（1,071 行 → 3 个模块）、命令事务服务 `command_service.py`（1,044 行 → 3 个模块）、文本日志协议 `log_protocol.py`（1,028 行 → 4 个模块）及领域模型 `domain/models.py`（825 行）。
   - 拆分大型 Python 测试文件 `test_row_mode_runtime.py`（1,024 行）与 `test_measurement_backend_integration.py`（973 行）为 6 个语义清晰的测试模块与共享辅助模块，100% 保留原有测试用例。
   - 拆分前端全局样式 `app.css`（1,070 行 → `base/layout/charts/controls/consoles` 5 个模块化样式表 + 入口聚合）与实机 HIL 脚本 `runHardwareHil.mjs`（2,644 行 → 10 个 ES 模块），并抽离 E2E 辅助模块 `e2eHelpers.ts`。

4. **双语文档重写与真实 Electron GUI 验证**
   - 新增中英双语 `CHANGELOG.md` 完整梳理历次版本演进，完整重写中英双语 `README.md`，并通过全量单元测试与真实 Electron + FastAPI Sidecar + WebSocket 回放 GUI E2E 验收（无需连接物理板卡）。

---

## [v1.3.0] — 2026-08-20 (`bf75c0d`) — Firmware `8045e9e9` Alignment, Session V3 & Scientific Recorder / 8045e9e9 固件对齐、V3 会话与科学录制

- **Protocol & Mask Completeness / 协议与掩码完备性：** Migrated host parsers and fixtures to exact firmware `8045e9e9` ASCII wire format (`M` + `N×MR` + `K`), preserving independent `expected`, `acquired`, `fresh`, `valid`, and `error` masks across `CAP`, `VOLT`, `RES`, and mixed frames; preserved `OPEN` (`X0D`/`X08`) and unknown `Xhh` codes without coercing to zero.
- **Lifecycle, Epochs & Reconnect Resilience / 生命周期、纪元分离与重连：** Separated `session`, `connectionGeneration`, and `bootId` epochs; implemented `BOOT`/`READY` ordered bootstrap without command storms, outcome-unknown authoritative resynchronization, expected `RESTART` USB CDC re-enumeration, `RECOVER`, `FDCISO`, and 30-cycle BLE automatic reconnect with fragment-reassembler epoch resets.
- **Telemetry, Decoupled FPS & Scientific Recording / 遥测、采集渲染解耦与科学录制：** Added boot-aware battery `latest`/`lastGood` separation, read-only internal ADS rail span & boot-matched VSS-relative voltage derivation, `USBSTREAM DEBUG/FULL` controls, decoupled ingest/presentation FPS, bounded disk-backed raw log cache with crash recovery, categorized log filtering, and lossless Session Schema V3 (`CSV`, wide `CSV`, `XLSX`, `MAT`, `H5`, mixed `ZIP`).

---

## [v1.2.0] — 2026-08-13 (`b9c2b6d`) — Heterogeneous `ROWMODES` & Multi-Domain Heatmap / 8 行独立模式配置与多域热力图

- **Atomic Row-Mode Profiles / 8 行原子模式事务：** Added typed `RowModeProfile`, `RowMeasurement`, and `MixedMeasurementFrame`; implemented independent strict `ROWMODES=<8 chars>` (`RMACK` → `RMAPP`/`RMERR`) transactions alongside global `MODE`.
- **Domain-Isolated Storage & Visualization / 分域存储与混合可视化：** Added isolated `CAP`/`VOLT`/`RES` caches in `MatrixStore`, mode-change trend discontinuities in `MatrixHistoryStore`, authoritative backend colour ranges (`cap_absolute`, `cap_delta`, `voltage`, `resistance`), active `ROWS=1..8` dynamic heatmap geometry, and independent ECharts `series`/`visualMap` scales in one physical `N×8` matrix.

---

## [v1.1.0] — 2026-08-10 (`b86bdcf`) — Multi-Quantity `CAP / VOLT / RES` Support / 电容・电压・电阻三模式扩展

- **V/R Protocol & Transactions / 电压与电阻协议支持：** Added strict `V`/`R` ASCII frame assembler supporting signed `µV`, `mΩ`, `Xhh` cell errors, packed hex `PGA` (`00` bypass through `x32`), and reflected CRC-32; enforced strict `MACK` (accepted) → `MAPP` (applied) correlation.
- **Multi-Format Export & E2E / 多格式导出与端到端测试：** Extended `CSV`/`XLSX`/`MAT`/`H5` export-import with physical units and error metadata; introduced Playwright Electron Replay E2E and hardware HIL runners.

---

## [v1.0.0] — 2026-06-25 to 2026-06-28 (`1555182` .. `0e215ba`, tag: `Official`) — Electron + React + FastAPI Desktop Host / 桌面端正式版架构落地

- **Electron + FastAPI Sidecar Architecture / 桌面端架构成型：** Replaced browser-only viewer workflow with an integrated Electron + React + ECharts desktop app backed by a local FastAPI/Uvicorn Python sidecar probing loopback ports `8888..8988` via `/health`.
- **CommonJS Preload & Windows NSIS Packaging / Preload 修复与安装包构建：** Converted Electron preload bridge to `preload.cts` → `preload.cjs` so `window.sensorarrayDesktop` reliably exposes file dialogs, binary export/import, default save paths, and screenshots under ESM; added icon generation (`scripts/generate_icons.py`) and automated PyInstaller + Electron Builder NSIS packaging (`scripts/package_windows.ps1`).

---

## [v0.2.0] — 2026-06-18 (`ad2f2a6`, `d9ac063`) — `b41` Protocol Core & Multi-Transport Engine / `b41` 协议核心与多传输层重构

- **Core `sensorarray_app` Engine / 核心引擎建立：** Introduced `ProtocolRegistry`, `C/D/K` capacitance ASCII parser with CRC-32, 33 pF circuit offset & 2-second median baseline (`ΔC/C0`), ring-buffer history, and unified Serial, BLE (`FF10`/`FF11`/`FF20`/`FF30` fragment reassembly), Wi-Fi UDP (`3333`/`3334`/`3335`), and Replay transports while retaining legacy `SAC1`/`MATV` plugins.

---

## [v0.1.0] — 2026-05-05 to 2026-05-16 (`b8265f8` .. `c8d66ca`) — Initial Prototype (`matrix_log_viewer`) / 早期原型阶段

- Initial 8×8 sensor matrix serial reader, `FAST_BINARY` / `UpperSpeed` binary & mixed stream parsers, Plotly live heatmap/trend web viewer, render caching, and visual FPS instrumentation.
