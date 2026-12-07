# PinBridge-EDA 本地网页工作台前后端契约（UI_CONTRACT.md）

> 本文档锁定 `src/pinbridge_eda/web/` 后端纯 JSON 接口与 `src/pinbridge_eda/web/static/` 前端功能钩子约定。后续做 UI 精修时可自由调整布局与样式，但**不得重命名或移除以下功能性 `id`、`data-role` 及 JSON 字段**。

---

## 一、前端核心 DOM 钩子（`index.html` ↔ `app.js`）

### 1. 全局骨架与顶部栏
| 钩子 (`id` / `data-role`) | 作用 |
| :--- | :--- |
| `#nav` / `[data-role="main-nav"]` | 左侧 5 栏导航容器，子按钮通过 `data-page="check\|code\|diff\|layout\|model"` 切页 |
| `#themeBtn` / `[data-role="theme-toggle"]` | 浅/暗双主题切换按钮 |
| `#serviceStatus` / `[data-role="service-status"]` | 左下角本地服务就绪状态位 |
| `[data-role="readonly-notice"]` | 本地只读不上传声明 |
| `#top` / `[data-role="top-bar"]` | 顶部单行工程栏（在 `model` 页自动隐藏） |
| `#projBtn` / `#projMenu` | 工程下拉切换与最近/公开样例/打开本地路径菜单 |
| `#edaChip` / `#edaDot` / `#edaStatusText` | 嘉立创客户端在线/离线连接状态位 |
| `#modelChip` / `#modelChipName` | 当前生效模型轻展示（点击跳转 `model` 页） |
| `#btnRun` / `#runBar` | 「一键体检」主按钮及 4 步进度条 |

### 2. 五大功能页面容器
| 页面 | 核心功能钩子 |
| :--- | :--- |
| `p-check`（电路体检） | `#compilerHint`（缺失 C 编译器温和提示）、`#hero`（主结论卡 + `#btnMcu` 换主控）、`#orphanCard`（空壳/缺文件真实引导卡）、`#diagList`（诊断卡）、`#canvasBox`（真实坐标 SVG 定位预览 + `#cvReset`）、`#btnSync`（同步到嘉立创画布）、`#savingCard`（SMT 省钱摘要） |
| `p-code`（代码与报告） | `#fileList`（4 份核心产物 + 默认折叠 `#advGroupToggle`「高级功能」）、`#advBanner`（大模型免责与 Agent/Harness 引导及 Tooltip）、`#advGuideView`（未配置模型引导卡）、`#btnAdvGen`、`#traceSeg`（时间线/原始日志切换）、`#traceView`（校验轨迹时间线）、`#codeBox`（代码预览区）、`#btnCopy` / `#btnDl` |
| `p-diff`（改版对比） | `#selV1` / `#selV2`、`#btnRunDiff`、`#btnHlAll`、`#cmpKpis`、`#chgList`、`#diffCanvas`、`#diffSeg`、`#diffBox` |
| `p-layout`（图面体检） | `#laySeg`（`sch`/`pcb` 切换）、`#laySwitch`（启用开关）、`#layBox`（含 `crop_image_url` / `crop_svg` 槽位与 `[data-croplocate]`） |
| `p-model`（模型设置） | `#cfgList`、`#uncfgList`、`#formCard`、`#formSeg`、`#pProvider` / `#pKey` / `#pGuard`、`#cId` / `#cBase` / `#cProto` / `#cKey` / `#cGuard`、`#btnSave` |
| 工程路径弹窗 | `#pathModal`、`#pathInput`、`#btnPickDir`、`#btnPickFile`、`#pathOk` |

---

## 二、后端纯 JSON 接口约定（`/api/*`）

1. **`GET /api/status`**
   - 返回：`{ ok, service_ready, readonly_notice, eda: { cli_found, connected, version, active_session_id }, compiler, c_compiler_available, lceda_available, llm_configured, examples[], recent_projects[], active_model, configured_model_count }`
2. **`POST /api/pick-project`**
   - 请求：`{ mode: "dir" | "file" }`
   - 返回：`{ ok, cancelled, dialog_unavailable?, path?, message? }`
3. **`POST /api/analyze`**
   - 请求：`{ project_path, mcu_designator?, live?, session_id? }`
   - 返回：`{ ok, analysis: { project_name, project_root, resolved_from_subdir, file_checklist[], project_health, pcb_skipped, pcb_layers, component_count, net_count, mcu, mcu_candidates[], layout_preview: { components[], wires[], bounds } }, diagnostics_cards[], smt_summary, live_fallback_hint?, recent_projects[] }`
4. **`POST /api/generate`**
   - 请求：`{ project_path, mcu_designator?, allow_warnings?, use_llm? }`
   - 返回：`{ ok, blocked, firmware_skipped, block_category, blocking_reasons[], guidance_zh, pcb_skipped, verification, syntax_check, artifacts: { board_pins_h, bringup_test_c, report_md, verify_trace[], verify_trace_raw } }`
5. **`POST /api/advanced-feature`**
   - 请求：`{ project_path, feature_id: "power_safety" | "peripheral_driver" | "bom_optimize", mcu_designator? }`
   - 返回：`{ ok, model_required, feature_id, title?, filename, content_type?, content?, model?, disclaimer?, error? }`
5. **`POST /api/diff`**
   - 请求：`{ v1_path, v2_path, highlight?, session_id? }`
   - 返回：`{ ok, v1_project, v2_project, has_semantic_changes, kpi_counts: { added, removed, modified, remapped }, component_changes[], remapped_signals[], header_patch, bom_patch, report_md, v2_layout_preview }`
6. **`POST /api/highlight`**
   - 请求：`{ components?, pins?, nets?, session_id?, project_path? }`
   - 返回：`{ ok, offline, session_id?, highlight?, message }`
7. **`POST /api/layout-check`**
   - 请求：`{ project_path, kind: "sch" | "pcb" }`
   - 返回：`{ ok, kind, pcb_skipped?, items: [{ id, name, severity, hits, rule, what, fix, crop_image_url, crop_svg, crop_coord, crop_layer, target_ref }] }`
8. **`GET /api/models` & `POST /api/models`**
   - GET 返回：`{ ok, active, configured: [{ id, kind, preset, name, base_url, protocol, models[], has_key, key_masked, is_subscription }], presets[], subscription_endpoints }`
   - POST 支持 `action: "save" | "delete" | "set_active" | "check_mismatch"`；`sk-sp-` 与按量地址错配时返回 HTTP `400` 及 `{ ok: false, blocked_by_mismatch: true, mismatch }`。
