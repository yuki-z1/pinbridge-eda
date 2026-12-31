# PinBridge-EDA 本地网页工作台前后端契约（UI_CONTRACT.md）

> 本文档锁定 `src/pinbridge_eda/web/` 后端纯 JSON 接口与 `src/pinbridge_eda/web/static/` 前端功能钩子约定。后续做 UI 精修时可自由调整布局与样式，但**不得重命名或移除以下功能性 `id`、`data-role` 及 JSON 字段**。

---

## 一、前端核心 DOM 钩子（`index.html` ↔ `app.js`）

### 1. 全局骨架与顶部栏
| 钩子 (`id` / `data-role`) | 作用 |
| :--- | :--- |
| `#nav` / `[data-role="main-nav"]` | 左侧 6 栏导航容器，子按钮通过 `data-page="check\|code\|diff\|layout\|model\|gate"` 切页 |
| `#themeBtn` / `[data-role="theme-toggle"]` | 浅/暗双主题切换按钮 |
| `#serviceStatus` / `[data-role="service-status"]` | 左下角本地服务就绪状态位 |
| `[data-role="readonly-notice"]` | 本地只读不上传声明 |
| `#top` / `[data-role="top-bar"]` | 顶部单行工程栏（在 `model` 页自动隐藏） |
| `#projBtn` / `#projMenu` | 工程下拉切换与最近/公开样例/打开本地路径菜单 |
| `#edaChip` / `#edaDot` / `#edaStatusText` | 嘉立创客户端在线/离线连接状态位 |
| `#modelChip` / `#modelChipName` | 当前生效模型轻展示（点击跳转 `model` 页） |
| `#btnRun` / `#runBar` | 「一键体检」主按钮及 4 步进度条 |

### 2. 六个功能页面容器
| 页面 | 核心功能钩子 |
| :--- | :--- |
| `p-check`（电路体检） | `#compilerHint`（缺失 C 编译器温和提示）、`#hero`（主结论卡 + `#btnMcu` 换主控）、`#orphanCard`（空壳/缺文件真实引导卡）、`#diagList`（诊断卡）、`#canvasBox`（真实坐标 SVG 定位预览 + `#cvReset`）、`#btnSync`（同步到嘉立创画布）、`#savingCard`（SMT 省钱摘要） |
| `p-code`（代码与报告） | `#fileList`（4 份核心产物 + 默认折叠 `#advGroupToggle`「高级功能」）、`#advBanner`（大模型免责与 Agent/Harness 引导及 Tooltip）、`#advGuideView`（未配置模型引导卡）、`#btnAdvGen`、`#halTargetSel`（`generic` / `stm32` 适配层选择）、`#pinReviewPanel`（引脚映射人工确认表）、`#traceSeg`（时间线/原始日志切换）、`#traceView`（校验轨迹时间线）、`#codeBox`（代码预览区）、`#btnCopy` / `#btnExportSingle` / `#btnExportZip` |
| `p-diff`（改版对比） | `#selV1` / `#selV2`、`#btnRunDiff`、`#btnHlAll`、`#cmpKpis`、`#chgList`、`#diffCanvas`、`#diffSeg`、`#diffBox` |
| `p-layout`（图面体检） | `#laySeg`（`sch`/`pcb` 切换）、`#laySwitch`（启用开关）、`#layBox`（含 `crop_image_url` / `crop_svg` 槽位与 `[data-croplocate]`） |
| `p-model`（模型设置） | `#cfgList`、`#formCard`、`#formSeg`、`#pProvider` / `#pKey` / `#pGuard`、`#cId` / `#cBase` / `#cProto` / `#cKey` / `#cGuard`、`#btnSave` |
| `p-gate`（需求与监督） | `#gateProject`、`#gateMessage`、`#gatePanel`、`#gateChecks`、`#gateCoverage`、`#gateBaseline`、`#gateEvaluation`、`#gateEvidence`、`#gateDecision`、`#gateCopy` |
| 工程路径弹窗 | `#pathModal`、`#pathInput`、`#btnPickDir`、`#btnPickFile`、`#pathOk` |

---

## 二、后端纯 JSON 接口约定（`/api/*`）

### PCB 视图与模型能力

- 电路体检页在 `#checkCols` 后挂载 `#pcbLayoutPanel[data-role="pcb-layout-panel"]`，孤立索引模式隐藏。状态位为 `#pcbPanelBadge`，`#btnPcbPanelToggle[data-role="pcb-panel-toggle"]` 的 `aria-expanded` 对应 `#pcbPanelBody` 的展开状态。
- `#pcbVisionBanner[data-role="pcb-vision-banner"]` 与图面体检页共用视觉提示。仅当 `has_pcb === true && !pcb_skipped && visual_review_executed !== true` 时显示（含缺失执行标记），标注 `data-visual-review-executed="false"`。两态均明确未执行 AI 实图视觉复核。`supports_vision === true` 时为 `data-vision-state="info"`，无切换按钮。否则为 `data-vision-state="warn"`，提供 `[data-pcb-go-model="1"]` 打开模型设置。
- `#pcbPanelContent[data-role="pcb-panel-content"]` 内，`#pcbViewSeg [data-pcb-view]` 切换 `overview` / `crop`，`#btnPcbZoomOut`、`#pcbZoomLabel`、`#btnPcbZoomIn`、`#btnPcbZoomReset` 控制 `#pcbSvgImg` 的 20% 至 300% 缩放。首页 PCB、原理图和图面体检 PCB 默认适应窗口（Fit），手动从 100% 起按 25 个百分点缩放，20% 与 25% 之间步长为 5 个百分点。复位恢复 Fit 并回到左上角。`#pcbIssueList [data-pcb-issue-idx]` 关联告警 index，再次点击返回整板。
- `POST /api/analyze` 与 PCB `POST /api/layout-check` 返回 `layout_check`，包含 `has_pcb, pcb_skipped, overview_url, board_bbox, stats, issue_counts, issues[], crops[], visual_review`。该对象和内层 `visual_review` 同步返回 `visual_review_executed=false` 和 `visual_review_status`（有板 `not_executed`，无有效板图 `skipped`）。无板时概览地址和坐标框可为空。坐标框为 `{x1,y1,x2,y2}`，统计含 `components, pads, vias, outlines, traces, silk_texts, silk_lines, shapes`，计数含 `total, overlap, silkscreen_on_pad`。
- 原工程有板但渲染失败时，`layout_check` 返回 `render_failed=true, has_pcb=true, pcb_skipped=false, overview_url=null`，保留 `warnings` 和 `visual_review`。两层视觉状态均为 `false / not_executed`。PCB 图面体检同时在顶层返回 `render_failed`、`error_message` 和空的 `items`。两处面板优先展示“渲染失败”、`error_message` 和告警，并保留视觉横幅。
- 告警含 `index, code, severity, side, components, targets, reason, bbox, message, crop_url, crop_filename, pad_nums?, silk_samples?`。局部图按 index 关联，含 `index, tag, code, side, filename, url, bbox, view_bbox, summary`。通过 `GET /api/pcb-svg/<token>/<filename>` 读取 `pcb_overview.svg` 或 `crop_*.svg`。`POST /api/layout-check` 的 pcb 结果含 `has_pcb, pcb_skipped, layout_check, items[]`，展开项使用 `crop_image_url`。
- 切换或重载工程立即清空旧诊断、定位、图面和产物。加载期间或分析结果为空时禁用自动与手动同步。仅当前请求可更新界面。
- 分批生成时按文件保留模型和批次，导出项用 `sourceModel`、`sourceBatch` 表示来源。ZIP 标签按实际勾选项合并模型名，混合本机内容时注明本机。
- `GET /api/models` 和 `GET /api/status` 提供 `non_multimodal_notice_zh`、`multimodal_not_executed_notice_zh` 和 `active_vision`。后者与 `visual_review` 同含 `provider_id, model, supports_vision, vision_status, visual_reviewed, visual_review_executed, visual_review_status, honest_degradation, notice_zh, multimodal_notice_zh`。`active` / `active_model` 附带 `supports_vision, vision_status, notice_zh`。`presets[]` 与 `configured[]` 提供 `supports_vision`（true、false 或 "unknown"），后者还提供 `model_vision_map`。

### 接口清单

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
6. **`POST /api/diff`**
   - 请求：`{ v1_path, v2_path, highlight?, session_id? }`
   - 返回：`{ ok, v1_project, v2_project, has_semantic_changes, kpi_counts: { added, removed, modified, remapped }, component_changes[], remapped_signals[], header_patch, bom_patch, report_md, v2_layout_preview }`
7. **`POST /api/highlight`**
   - 请求：`{ components?, pins?, nets?, session_id?, project_path? }`
   - 返回：`{ ok, offline, session_id?, highlight?, message }`
8. **`POST /api/layout-check`**
   - 请求：`{ project_path, kind: "sch" | "pcb" }`
   - 返回：`{ ok, kind, pcb_skipped?, items: [{ id, name, severity, hits, rule, what, fix, crop_image_url, crop_svg, crop_coord, crop_layer, target_ref }] }`
9. **`GET /api/models` & `POST /api/models`**
   - GET 返回：`{ ok, active, configured: [{ id, kind, preset, name, base_url, protocol, models[], has_key, key_masked, is_subscription }], presets[], subscription_endpoints }`
   - POST 支持 `action: "save" | "delete" | "set_active" | "check_mismatch"`；`sk-sp-` 与按量地址错配时返回 HTTP `400` 及 `{ ok: false, blocked_by_mismatch: true, mismatch }`。
10. **`GET /api/pin-overrides` & `POST /api/pin-overrides`**
    - 读取或持久化工程外五元组引脚确认记录（`exclude_from_bringup`、极性与角色确认，改版变更自动失效重提示）。
11. **`POST /api/export-zip`**
    - 按所选产物打包导出 ZIP；当含过期 AI 生成结果时执行阻断校验。
12. **`POST /api/models/discover`**
    - 依据所填端点与密钥拉取可用模型列表（遵循 `sk-sp-` 错配拦截）。
13. **`POST /api/open-app-dir`**
    - 在本机文件管理器中打开应用目录或导出目录。

## 签核报告与收敛轨迹

电路体检页保留 #btnExportHtmlReport（data-role="export-html-report"）和 #convergencePanel（data-role="convergence-panel"），面板含 #btnRefreshConvergence、#convergenceSummary、#convergenceSvgBox。app_report.js 在 app_actions.js 和 app.js 之间加载。工程载入和复查成功后自动刷新，手动刷新只读历史。

- `POST /api/export-html-report` 接收 `project_path`、可选 `mcu_designator`、`board` 及线宽和间距参数，按磁盘工程重新分析，下载 UTF-8 的 `text/html` 附件。
- `GET /api/convergence?project_path=...` 或 `POST /api/convergence` 按 `project_path` 返回进程内最近 12 次成功体检。少于两轮时返回 `ok=true`、`available=false`、`snapshot_count` 和 `message`。足够时返回 `available=true` 及 `snapshots`、`transitions`、`summary`、`converged`、`markdown`、内联 `svg`。
- POST 也可传 `snapshots` 路径数组（至少两项）单独比较。两个 POST 接口均接受 `min_power_mil`、`min_signal_mil` 和 `clearance_mil`。历史记录不按新阈值重算。

## 第六栏「需求与监督」

`data-page="gate"` 对应 #p-gate。#gateProject、#gateMessage 与 #gatePanel 管理工程、提示和交互状态。
以下均为 POST JSON，限 2 MB，必传 project_path。成功响应含 ok、disclaimer_zh。错误返回 400、422 或 500 与 ok=false、error。除验真外可选 board、mcu_designator。清单与轮次按规范工程路径 SHA-256 前 16 位隔离，存于应用数据目录。

- `/api/gate/overview` 返回 project_name、project_fingerprint、parse_coverage、status_options、check_statuses、all_requested_checks_passed、saved_requirements、requirements_eval、prompt_templates。#gateChecks、#gateCoverage 显示五态和覆盖率。#gateTemplate、#gatePrompt、#gateCopy 切换并复制三段提示词。
- `/api/gate/requirements` 接受 action 为 init、save、evaluate 或 reset。save 必传 requirements 对象，evaluate 缺省读已存清单。返回 saved、requirements、evaluation，保留可选 impact_summary。#gateInit、#gateSave、#gateReset 操作 #gateBaseline、#gateManual 与 #gateEvaluation。
- `/api/gate/verify-evidence` 接受 report_json 对象或 JSON 文本。#gateReport、#gateFile、#gateVerify 与 #gateEvidence 对应输入和结果。返回 status、expected_digest、actual_digest、changed_files、added_files、removed_files、message_zh。MATCH 映射为 VALID，失效或缺指纹时 HTTP 200 且 ok=false。
- `/api/gate/run-stage` 接受 stage（S2_SCH、S4_PCB、S5_FINAL），可选 native_report_json、evidence_report_json、use_saved_requirements、min_power_mil、min_signal_mil、clearance_mil。#gateStage、#gateNative、#gateUseSaved、#gateRun 和 #gateDecision 对应阶段试跑。返回 stage、round_index、decision、decision_reasons、check_statuses、all_requested_checks_passed、effective_p0_count、effective_p1_count（待确认 P1）、requirements_check、evidence_binding、skipped_checks、pending_actions。离线决策不授予通电许可。
