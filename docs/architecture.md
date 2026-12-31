# PinBridge-EDA 系统分层架构说明

> 本文描述 Wave 1 与 Wave 2 合并后的架构。离线分析和固件草稿生成可独立运行，编辑器联动与模型调用按需开启。

## 1. 设计原则

- **确定性真值优先，LLM 负责语义推理**：所有器件清单、引脚编号、网络连通性、电气规则结果均由 `.eprj3`/`.epro2` 源码解析器与 `lceda-pro` 原生 API 确定性提供；大模型只负责外设角色归类、极性解释、固件代码生成与改版风险总结，不让模型凭空猜测硬件连接。
- **可校验闭环**：大模型输出的每一条引脚映射与代码宏定义，必须经过“网表一致性校验门禁”反向核对（确认主控引脚存在、网络名称一致、无重复冲突、GPIO 派生宏成套且位宽安全），不通过则自动修正或阻断告警。
- **低 Token 消耗与多模型兼容**：将冗余坐标与图元噪音在本地拓扑提取层全部剪枝，仅向 LLM 发送精简结构化网表摘要，降低 API 消耗；当前预设支持 12 个提供方 ID（示例评测矩阵 17 项），统一通过 OpenAI 兼容或 Anthropic 协议调用。

## 2. 分层架构图

### Core 与 Agent 的职责边界

系统采用 **Core（确定性裁判） + Agent 中间层（门禁状态机与宿主 Skill）** 双层架构。下图描述宿主改板路径，原有 CLI、MCP 与工作台仍可独立调用 Core。

```text
宿主 Skill      S0 隔离 → S1 验料 → S2 原理图 → S3 布局 → S4 布线 → S5 签核
                                      ↓ 工程或快照、板规、原生回包
Agent 中间层    pinbridge agent-gate → agent_workflow.py
                                      ↓ 调用                 ↑ 五态与问题明细
Core            拓扑 / L4 / PCB / 返工单 / 固件校验 / 收敛与功能保持

Agent 中间层    决策 → round_XX_gate.json → workflow_state.json + workflow_report.md
宿主 Skill      读回决策与证据 → 继续、补证、返工或请设计者决定
```

原生 ERC/DRC 由固定解析器处理。空数组是有效零项，非空项默认按错误计，失败信封或矛盾计数不能视为零项。原生检查、目标编译和固件校验按请求纳入门禁。S3、S4 默认要求 PCB，其他阶段有板也检查。未请求项单列 SKIPPED。快照只能证明其中保存的检查结果，缺少拓扑维度时无法评估对应功能变化。

每轮按缺证、功能退化、人工介入、P0、待确认 P1、可推进的顺序决策。先比较有效 P0，再比较有效问题总数。默认连续两次无进展、出现 A → B → A 震荡或第八轮仍有未决问题时转人工。按精确 ID 接受只覆盖该风险，按规则码接受覆盖同码风险。接受记录随轮次保留。每个工程使用独立目录，单写者串行追加，各文件分别原子替换。宿主不得改写证据或自行判读原生数组。

### Core 与现有入口

```text
+-------------------------------------------------------------------+
| 5. 交互与交付层                                                   |
|    - pinbridge CLI（doctor / probe / pcb-view / sch-view /        |
|      review-pack / analyze / generate / verify / diff /           |
|      highlight / bench / web / mcp）                              |
|    - 零依赖本地网页工作台（src/pinbridge_eda/web/）               |
|    - 标准 Agent Skill（skills/pinbridge-eda/SKILL.md）            |
+-------------------------------------------------------------------+
                                  │
                                  ▼
+-------------------------------------------------------------------+
| 4. AI 推理、固件生成与门禁验证层                                  |
|    - llm_client.py：多厂商适配、视觉能力判定与带错自修复闭环      |
|    - web/service.py 薄门面 → web/services/ 工作台服务             |
|    - firmware_gen.py 薄门面 → firmware/ 固件生成与分级门禁        |
|    - hal_adapters.py：五套 HAL 适配与文件防覆盖保护              |
|    - verifier.py：@pinbridge 覆盖、GPIO 三元组、C 编译与约束门禁  |
|    - l4_pin_constraints.py：L4 确定性硬件引脚约束初筛             |
|    - pin_overrides.py：工程外五元组引脚确认持久化                 |
+-------------------------------------------------------------------+
          ▲                                         │
          │ 精简网表拓扑 + 体检报告                 ▼
+-------------------------------------------------------------------+
| 3. 确定性硬件拓扑、PCB 几何与 Diff 引擎                           |
|    - topology_engine.py 兼容门面与 topology/ 六个实现模块         |
|    - sch_layout_rules.py 同页符号重叠、标签压字、越界与标题栏初筛 |
|    - sch_render.py 原理图 SVG 总览、局部视口与只读会话            |
|    - pcb_layout.py：mil 几何解析、SAT 碰撞/丝印互叠初筛与 SVG 渲染 |
|    - diff_engine.py：语义 Diff、换封装忘改 C 码与 .patch 生成     |
+-------------------------------------------------------------------+
          ▲                                         │ 高亮/检查指令
          │                                         ▼
+----------------------------------+  +-----------------------------+
| 1. .eprj3 / .epro2 容器解析层    |  | 2. lceda-pro CLI 桥接层     |
|    - epro2_loader.py：安全解包   |  |    - cli_probe.py /         |
|    - eprj3_parser.py：DOCHEAD、  |  |      eda_bridge.py          |
|      ticket 合并、多板与损坏容错 |  |    - SCH_Netlist / SCH_Drc  |
|                                  |  |    - SCH/PCB_SelectControl  |
+----------------------------------+  +-----------------------------+
```

## 3. 核心数据流（单工程分析流程）

1. **工程扫描**：读取目标 `.eprj3` 文件夹，通过 `eprj3_parser.py` 按 `DOCHEAD` 隔离内嵌库与主文档，解析模板属性、图框过滤、导线 `NET` 属性与全局电源端口（已在官方四层板 `rev3-4layer` 验证：0 告警准确识别 294 个真实器件与 74 个唯一导线网络）。
2. **会话联调（可选/推荐）**：调用 `lceda-pro open` 打开工程获取 `sessionId`，执行 `SCH_Drc.check()` 与 `SCH_Netlist.getNetlist()`，拿到编辑器权威网表与 DRC 问题列表。
3. **拓扑压缩**：把动辄数万行的 `.esch2` 数据压缩为几十行的“主控-引脚-外设连接摘要 JSON”。
4. **固件生成**：使用本地模板或按需调用模型生成 `board_pins.h`、最小自检固件与人话解读报告，并经过确定性一致性断言。
5. **编辑器联动验收（可选）**：将异常器件或关注外设的 `primitiveId` 传给 `SCH_SelectControl.doSelectPrimitives()` / `doCrossProbeSelect()`，在嘉立创EDA 画布中实时高亮定位。

### 原理图图面检查

`eprj3_parser.py` 将图框单独存入每页的 `drawing_frames`，保留符号标题、`PART.BBOX`、实例原点与尺寸属性。图框不参与器件和网络统计。`sch_layout_rules.py` 兼容旧解析结果中的 `COMPONENT` 和 `ATTR` 记录，统一执行 4 项原理图图面检查。

- `SCH_SYMBOL_OVERLAP` 在同一图页的相邻网格中找候选对，再用欧氏距离判断。异网端口间距小于 8.5 或不同位号器件间距小于 5 时，记录双方名称、中心坐标、间距和中点。单位沿用原图。
- `SCH_LABEL_OVERLAP` 汇总可见的 `ATTR(NET/_NETLABEL_)`、`NETLABEL` 与 `floating_net_labels`（自动去重并忽略 `valueVisible=false`），提取 `rotation`、`align`、可选 `fontSize` 与 `yAxisDirection` 构造保守文字展开矩形（字高限幅 `4.2–6.2`，严格 `< 10` 以保护同列纵排引脚；字宽 `max(7.0, len * 4.5)`）。通过扫描线检出锚点过近（异网 `< 6.5` 或同网 `0.01 < d < 4.5`）或文字矩形显著交叠（`ox >= 3.0` 且 `oy >= 2.5`）的标签对，并用并查集将 `≥3` 个连环压字合并为 `label_cluster`；同时检测文字展开矩形是否压穿多脚 IC 内缩核心本体或两脚器件中段本体（`max(ox, oy) >= 4.0` 且 `min(ox, oy) >= 2.5`），锚点贴引脚端点且朝器件外侧背离展开时自动放行。
- `SCH_OUT_OF_FRAME` 检查对象中心，每边容差为 2。标准模板按名称限定宽高，匹配竖版的属性可调换方向。若所有对象均低于原点 Y 减 1，图框向负 Y 方向展开。没有可用的显式图框时跳过此项。有越界时每页报告一次，最多附 6 个样本。
- `SCH_IN_TITLE_BLOCK` 将未旋转、未镜像图框的 `part_bbox` 按图框左下角平移。矩形须严格在图框内，面积不超过整页的 35%，完全位于下半页，中心偏右，右边和底边分别靠近页面右侧和底部（各在 1/4 页以内）。仅统计中心严格落在矩形内的器件与端口，每页汇总一次。

`topology/diagnostics_rules.py` 将四项追加到 `diagnostics.issues`，`repair_brief.py` 将图页和修复提示写入 P1。工作台 `/api/layout-check` 的 `sch_overlap` 和 `sch_label_overlap` 按条计数，`sch_out_of_frame` 和 `sch_title_block` 分别按越界和侵入标题栏的对象计数。SVG 报告的 `issue_counts` 按告警条数统计（新增 `label_overlap`），`out_of_frame` 和 `title_block` 分别计页。四项均不改变 P0 门禁。

### 原理图 SVG

`sch_render.py` 采用解析器选板、分隔图页和合并日志后的页面记录，每个有效 `.esch2` 只补读一次共享符号库。符号局部点扣除画布原点，再经 `transform_pin_tip` 镜像、旋转、平移。页面 Y 轴向上时，投影到 SVG 时对 Y 取反。`frame_bounds` 与疑点的 `coords` 保留原图坐标，`bounds`、`bbox` 和 `view_bbox` 使用投影坐标。`sheet_index` 从 0 起，`page_number` 和跨页疑点编号从 1 起。

`sch-view` 及选填输出目录的 `analyze`、`pinbridge_analyze` 共用渲染入口。写入前逐一检查目录、总览图、局部图的链接风险。工作台保留原有 `items[].crop_region`，通过 `attach_sch_crop_urls` 将首张对应规则的局部裁剪 URL 填回 `sch_overlap` / `sch_out_of_frame` / `sch_title_block` 的 `crop_image_url`，并以 `sch_view` 返回只读 URL 与当前激活模型视觉状态。仅允许按令牌读取已登记的文件，最多保留 8 个会话，服务关闭或进程退出时清理。模型参数只用于标记视觉能力，`visual_review_executed` 始终为 `false`。

`review_pack.py` 提供 `pinbridge review-pack` 一键导出能力：在隔离暂存目录渲染 `sch/` 与可选 `pcb/` 后原子发布到目标目录，同步写出递归脱敏的 `compact.json`、`repair_brief.md` / `repair_brief.json`、`pinout_preview.svg`、四步多模态指引 `REVIEW_PROMPT.md` 及含逐文件 SHA-256 的 `manifest.json`，全程拦截链接与原工程内写入。

### PCB 深度体检

`pcb_layout.py` 把 `PAD_NET` 与封装焊盘关联，优先匹配器件、脚号、焊盘 ID，再按脚号回退，并自动识别 `POURED.pourFill` 的 10-mil 坐标比例与已解算热焊盘辐条（保留 `ARC`/`CARC` 扫角与 `R` 旋转角不变）。`pcb_deep_rules.py` 复用 200 mil 网格默认执行 **8 项**离线几何与工艺红线检查（`pcb_connectivity.py` 负责同网连通、多环铺铜孤岛/内孔判定与 MST 最短飞线）：

- **P0 必改项**：显式 NPTH 孔边铜距不大于零（`PCB_NPTH_COPPER_INTRUSION`）、同层异网间距风险 `PCB_CLEARANCE_RISK`（默认 `clearance_mil=4.5`，支持 `0.5–50.0` 参数化）、同网断路/未布通飞线 `PCB_UNROUTED_NET`、金属化钻孔/过孔破环 `PCB_DRILL_RING_RISK`（`annular_ring <= 0`，自动跳过 NPTH 与 `SLOT` 槽孔对齐假破环）。
- **P1 风险提醒**：显式 NPTH 孔边铜距为正但低于 `clearance_mil`、板边退让 `PCB_EDGE_CLEARANCE`、电源线宽 `PCB_POWER_TRACE_THIN`、小孔或窄焊环 `PCB_DRILL_RING_RISK`（`< 7.5 mil` 或 `0 < ring < 3.0 mil`），以及传入原理图主控后检查的去耦 `PCB_DECOUPLING_TOO_FAR` 与晶振距离 `PCB_CRYSTAL_TOO_FAR`。

`deep_check` 独立计数（保留原 5 键与 `total` 并新增 `unrouted_net`、`drill_ring_risk` 与 `clearance_mil`），最多生成 4 张间距局部图与 4 张断路飞线局部图，并在总览图叠加高对比洋红 `RATSNEST` 虚线飞线，不改变原有 `issues`、`issue_counts` 或 `crops`。CLI（`--clearance-mil`）、MCP（`clearance_mil`）与 Web（`/api/analyze`、`/api/layout-check`、`/api/pcb/view`）均已无损透传。距离按平面几何估算，不表示实际布线长度。

### 画板返工单

`repair_brief.build_repair_brief(analysis, layout_check=...)` 读取原始网表，不修改输入。CLI 与 MCP 在压缩 `peers` 前计算 L4 约束。工作台先规范化工程名称，再将原始分析和本次 PCB 初筛交给同一函数。引脚确认副本仍用于连接预演。

- 工程缺件、空原理图、解析告警、诊断错误和 L4 错误进入 P0。代表相同工程状态的解析告警不重复计数。PCB 深度体检按上述规则分级。原理图和 L4 提醒、有效 PCB 的渲染失败及原布局提醒进入 P1。
- 状态依次判定为 `blocked`、`warning_only` 或 `pass`。无 P0 且原理图有效、有器件时，`ready_for_firmware` 为真。实际生成还需识别主控，硬件放行仍需独立复核。
- CLI `analyze --repair-brief` 只打印 Markdown，搭配 `--json` 时在顶层附加 `repair_brief`。MCP `pinbridge_analyze` 通过 `include_repair_brief=true` 启用。工作台 `/api/analyze` 始终返回返工单，复制按钮只取 `prompt_markdown`。脱敏范围限于返工单字段。

Diff、PCB 与 HAL 在创建输出目录前用 `_guard_output_path` 检查路径。Diff 预检所有计划写入的文件，PCB 预检总览与实际裁剪图并在落盘前复查，HAL 对手改文件的 `.new` 目标单独检查。

## 4. 三大核心模块化架构（`topology/` + `web/services/` + `firmware/`）

CLI、MCP 与工作台沿用原有 Python 导入路径。工作台由 `web/server.py` 接收请求，`web/service.py` 薄门面把业务处理交给 `web/services/`。生成固件时，服务通过 `firmware_gen.py` 薄门面调用 `firmware/`，复用拓扑分析与校验逻辑。

### 4.1 网表与诊断 · `topology/`

[`topology_engine.py`](../src/pinbridge_eda/topology_engine.py) 保留原有导入路径和 `main()` 入口。它显式重新导出 `analyze_project`、历史辅助函数、正则和常量，调用方无需更改导入。具体实现位于 [`topology/`](../src/pinbridge_eda/topology/)。

| 模块 | 职责 |
| --- | --- |
| `netlist_builder.py` | 变换引脚坐标，按几何连接恢复单页网表，跨页合并网络别名和器件引脚 |
| `signal_rules.py` | 识别网络名称、供电轨、引脚复用与信号角色 |
| `mcu_classifier.py` | 为主控候选评分，提取主控引脚映射 |
| `polarity_analyzer.py` | 沿网表追踪外设与无源器件的端接关系，推断有效电平和驱动方式 |
| `diagnostics_rules.py` | 检查原理图连接、封装脚数、物料完整性与电气风险 |
| `project_analysis.py` | 由 `analyze_project` 汇总拓扑、诊断、PCB 网表一致性、布局预览与通电前审查 |

### 4.2 工作台服务 · `web/services/`

| 模块 | 职责 |
| --- | --- |
| `environment.py` | 提供本机工具状态、工程入口与可选的编辑器探测 |
| `models_store.py` | 管理模型配置与模型发现，向页面返回脱敏状态 |
| `analysis_pcb.py` | 组织工程体检、诊断卡片、引脚连接预演、PCB 布局检查与 SVG 预览 |
| `firmware_pipeline.py` | 调度固件生成和校验，返回草稿、L4 初筛结果与分项验证矩阵 |
| `export_diff_bridge.py` | 导出产物，汇总改版差异、补丁和画布高亮操作 |
| `_facade_deps.py` | 解析服务门面提供的依赖和仓库根目录 |

体检页从 `/api/generate` 读取 `l4_constraints`，也兼容 `verification_breakdown.hardware_constraints`。徽章区分冲突、待人工确认与通过，悬停可查看规则说明。改版页保留原有四张 KPI 卡，在下方独立显示 `/api/diff` 的 `summary_counts`。缺少相应结果时隐藏新增徽章。

#### 主控引脚-外设连接预演

`/api/analyze` 在 `analysis` 旁返回 `pinout_preview`。`run_analyze` 只读取一次引脚确认记录，供确认表和预演共用。预演使用五元组匹配后的分析副本，保留原始分析对象。工作台的定位按钮只高亮本地画布。

[`pinout_preview.py`](../src/pinbridge_eda/pinout_preview.py) 用标准库生成逐脚说明、统计和自包含 SVG。它按自然脚号排列已连接的非电源脚，沿用固件宏命名，合并 L4 结果与按网络或位号加脚号匹配的原理图诊断。每脚只计一次，优先级依次为禁止输出或冲突、提醒、专用保护、总线、常规外设、其他信号。`l4_risk_count` 包含原理图提醒和纯输入限制，不能直接当作 L4 错误数。

缺原理图、无主控或无信号时，`available=false`，`reason_zh` 说明原因。图中左右位置仅用于排版。

> 基于当前图纸网表的逻辑连接预演 · 非物理/SPICE 仿真，不替代人工上电核验

#### v0.4.0 接口审计、收敛与报告

- `topology/project_analysis.py` 在原有诊断后调用 `topology/interface_rules.py`。按网络去重 I²C 上拉、按位号去重 Type-C 端接，保留 CC 短接或共用提示。与晶振负载、稳压器去耦一起进入 P1 和通电审查输入。
- `convergence.py` 逐轮分析工程或读入已保存的分析 JSON。按等级、规则、目标与图页或板面匹配，保留重复项次数。CLI 原子写出各个文件。展台用相同的 SVG 渲染器展示内置的 TRIO 四轮计数。
- `html_report.py` 在临时目录组装原理图、PCB、引脚图、BOM 与返工单，生成单文件 HTML。CLI 写入前检查目标路径，Web 通过附件响应返回 UTF-8 字节。
- `web/server.py` 在体检成功后交给 `web/services/report_convergence.py` 记录快照。锁内按规范化路径保留最近 12 轮，锁外计算差异和绘图。独立快照比较不写会话。前端 `web/static/app_report.js` 使用 `/api/convergence` 和 `/api/export-html-report`，MCP 维持 6 工具、3 Prompt。
- `web/services/gate_supervision.py` 按工程隔离清单和轮次，提供监督概览、需求评估、证据指纹核对与阶段试跑。面板支持 S2_SCH、S4_PCB 和 S5_FINAL，S3_LAYOUT 由 CLI 执行。

#### 零构建工作台前端 · `web/static/`

[`index.html`](../src/pinbridge_eda/web/static/index.html) 在页面底部按表中顺序加载经典脚本。10 个文件平铺在同一目录，均少于 1,000 行，随 `static/*` 打包。

| 脚本 | 职责 |
| --- | --- |
| `app_core.js` | 初始化 `window.PinBridgeUI`，提供 API、共享状态、画布缓存、通用工具、主题和顶部栏 |
| `app_svg.js` | 计算画布几何、连线和视口，渲染 SVG |
| `app_check.js` | 渲染电路体检、返工单和引脚预演，处理引脚确认与画布定位 |
| `app_code.js` | 管理产物来源、缓存和校验轨迹，渲染代码与报告 |
| `app_diff_layout.js` | 处理改版对比、原理图多页 SVG 预览、PCB 图面、缩放、局部裁剪图与视觉能力提示 |
| `app_models.js` | 管理模型配置表单、发现、搜索与选择 |
| `app_actions.js` | 处理 HAL 切换、生成、取消、计时、复制和导出 |
| `app_report.js` | 绑定报告下载和刷新按钮，防止异步响应覆盖新工程的收敛轨迹 |
| `app_gate.js` | 展示检查状态和解析覆盖，编辑需求、复核影响、核对证据、运行门禁并复制宿主提示词 |
| `app.js` | 加载工程，协调体检、导航、状态刷新与画布同步，绑定事件并启动工作台 |

各文件用独立 IIFE 接收共享对象 `PB`。模块加载时仅引用核心工具和共享状态，跨模块函数在使用时通过 `PB` 查找。`bindEvents()` 依次调用电路体检、代码、改版与图面、模型设置的事件绑定函数。入口随后调用 `PB.bindReportEvents()` 和 `PB.bindGateEvents()`。页面钩子与 JSON 字段见 [UI 契约](../src/pinbridge_eda/web/static/UI_CONTRACT.md)。

### 4.3 固件生成 · `firmware/`

| 模块 | 职责 |
| --- | --- |
| `storage_and_gate.py` | 检查输出条件、处理写入错误和阻断原因 |
| `topology_plan.py` | 根据主控引脚、网络角色与极性组织映射和自检计划 |
| `renderers.py` | 渲染 `board_pins.h`、`bringup_test.c` 和中文报告 |
| `pipeline.py` | 编排生成、HAL 适配和校验，汇总文件清单与七行分项验证矩阵 |
| `_facade_deps.py` | 解析固件门面提供的依赖，保持调用入口兼容 |

L4 覆盖 25 个具名家族，STM32F103 优先匹配 `stm32f1`，STM32L431 等仍使用 `stm32_generic`，`STC12`/`STC15` 并入 `stc8h_stc32g`。

晶体管极性优先由制造商型号、值、备注、器件名与组件名判断。仅当这些字段均未命中时才读取立创物料名和描述，避免互补对管干扰。任一匹配层内极性冲突均保留未知。

网表覆盖率、L4 硬件约束、目标 SDK 构建与实板验证分别记录。即使信号脚全部覆盖，启动脚电平等风险仍需人工复核。

### 4.4 嘉立创 EDA 专业版扩展

[`extensions/easyeda-pro/`](../extensions/easyeda-pro/README.md) 的 `extension.json` 在首页、原理图和 PCB 注册菜单（`sch`/`pcb` 含 `runNativeDrcCheck` 原生 DRC 辅助复核）。`dist/index.js` 以经典脚本 IIFE 导出六个动作与 `createEasyEdaHostAdapter`：显式传入 `options.hostAdapter` 时优先使用，否则默认按官方公开 `eda.*` API 严格特性探测并安全降级（提示消息、信息弹窗、`/iframe/index.html` 内置零 CDN 悬浮交互面板、工程与文档上下文、画布高亮回退与原生 DRC）。工作台请求限 HTTP 回环，复制只取 `repair_brief.prompt_markdown`。

`images/generate_logo.py` 默认生成 `512×512` 的 SVG 与 4×4 超采样 RGBA PNG。`pack_eext.py` 预检版本、菜单与导出、路径、≥500×500 图标、`iframe/index.html` 零 CDN 与 CSP 以及文本隐私，只将 12 项白名单文件按固定顺序和时间戳打成仓外 `.eext`。独立 ES Module 客户端与 MCP 模板继续单独分发。提审前仍需回填平台 UUID 并在客户端验证实机导入与权限。

## 5. GitHub Pages 静态展台

1. 在仓库根目录运行 `python scripts/build_pages_demo.py`。[构建脚本](../scripts/build_pages_demo.py) 在临时目录生成样例 01 的固件和样例 02 的阻断报告，计算样例 03 的 Diff，渲染样例 04 的整板与局部 SVG，并为样例 05、06 分别生成 CH32 和 ESP32 草稿。
   - **正常板体检**展示 05 的 `ch32v`（10/10）和 06 的 `esp32_classic`（8/8）信号脚覆盖率、L4 冲突与提醒。构建时检查 `esp32_hal.c` 中 GPIO34 的 `can_output=0` 映射及输出初始化、写电平拦截。05、06 是纯手写 MIT 教学与门禁验证样例，禁止直接打样或通电。
   - **连接预演**复用样例 01 和 06 的分析结果。内嵌 SVG 无节点 ID，逐脚详情保存在各视图的 `data-*` 属性中，由页面唯一的脚本处理切换、点击和键盘选择。
   - **故障阻断**用 `build_repair_brief` 生成样例 02 和 04 的返工单。访客可以切换 P0/P1 清单并复制对应的脱敏 Markdown。
   - **PCB 定位**与返工单共用样例 04 的原理图分析和 PCB 渲染结果。8 项 PCB 深度体检表与间距裁剪图使用 `deep_check`，4 项原理图图面检查以合成页调用 `check_schematic_layout`。板图标记仅挂载在 `#overview` 内。
   - **实证评测**按编号关联[公开账本](open_hardware_validation.md)的来源表和双档间距检查表，列出 16 块宽松许可开源大板的 17 个检查入口。第 10 号的两次检查分别计入间距风险总数。上游仓库名按纯文本展示。
   - **改版 Diff**从 `summary_counts` 读取 6 桶统计，分别展示高风险换脚、料号失配、立创 C 码变更、封装变更、阻容值变更和已忽略平移。
   - **页脚**提供 `pinbridge doctor` 零弹窗离线诊断命令。用户在本地运行 `python -m pinbridge_eda doctor --json` 即可静态检查可选工具链和 MCP stdio 能力，无需拉起 `lceda-pro`。展台只提供命令文本，构建时不采集本机诊断输出。
2. 构建时读取脱敏的评测和硬件记录，分开展示路径 A、路径 B 与各板验证等级。样例的 C 检查只展示公共静态结果，避免宿主编译器差异影响页面。写入前检查私有路径和凭据特征。
3. [`site/index.html`](../site/index.html) 内联 CSS、JavaScript 和 SVG。标签切换、局部图查看与复制均在浏览器内完成，无外部 CDN 或运行时 API 请求。页面只展示构建快照，不能分析访客工程。
4. [CI](../.github/workflows/ci.yml) 使用 `--output`（等价于 `--output-dir`）指定临时目录，将新生成的 `index.html` 与仓库文件逐字节比较。样例或构建逻辑改变时需同步重建。CI 不负责发布。

Pages 展台构建时从 README 速览表读取全量回归计数。v0.4.0 基线为 47 个模块共 1091 项单测，验收目标为 `1091/1091`。实测结果见[验收表](acceptance_matrix.md)。编译、链接与实板验证的适用范围见[已知限制](KNOWN_LIMITATIONS.md)。


## chunked 离线回归与真机边界

工作台支持 HTTP/1.1 chunked 请求体，优先于 Content-Length，校验分块格式和 2MB 上限。面板对在线服务的 400/422 业务错误保持已连接并展示原因。离线用例覆盖多块中文、扩展、trailer、超限及损坏报文。当前为本地测试 UUID；新版 chunked 真机闭环待用户重启工作台后手工复测，离线回归不等于真机验收。

## 可选线宽与目标编译检查

`pcb-view` 和 `analyze --pcb-view-dir outputs/pcb` 支持 `--min-power-mil`（默认 8）和 `--min-signal-mil`（默认关闭），范围均为 0.5–100 mil。启用信号检查后，`PCB_SIGNAL_TRACE_THIN` 按网络和板面汇总为 P1，定位最窄段。MCP 和 Web 使用同名下划线参数。

`verify --target-compile` 按 `--hal` 或主控型号选工具链，优先编译 `--hal-source`，否则编译 `--source`。单独查看 `target_compile.status`。缺工具链或 SDK 头文件不阻断宿主校验，编译错误会阻断。目标对象编译通过仍需核对芯片配置、链接和实板行为。

## v0.4.0 规则与报告接口

- **证据核对**。`check-evidence` 对照工程指纹识别过期报告。`parse_coverage` 分列 34 种主记录和 21 种已知忽略的非电气元数据。记录识别率不能证明电气安全。
- **需求保持**。`req-init` 生成的 1.0 清单在器件名称和封装之外，可用非空 `value` 和 `lcsc_part` 锁定参数值与立创料号。旧清单缺失这两个字段时沿用原规则。核对结果的 `impact_summary` 按退化记录分类计数，列出排序去重的受影响位号和中文说明。同一器件的多项变化分别计数，未变化的器件只计一次已验。

- **孔边铜距**。第 8 项 PCB 深度体检 `PCB_NPTH_COPPER_INTRUSION` 测量走线、铜焊盘和过孔到显式 NPTH 圆孔或旋转槽孔边的最小距离。距离 `<= 0` 记 P0，正距离 `< clearance_mil` 记 P1。封装内及板级 `layerId=12` 的无网络 FILL 圆孔与闭合槽孔也纳入检查，按实例原点、镜像和旋转换算位置。无网 PTH 仍是金属化孔。检查不覆盖铺铜区域轮廓（`pours`）、独立未知 `HOLE` 图元及螺丝头、垫圈、外壳的三维干涉。
  默认间距仍为 `4.5 mil`（未放宽）。TRIO `04` 实测识别 9 孔并命中 3 处穿孔 P0（`J1` `e55`/`e56` `VBUS`、`K2` `e11` `GND`），TRIO `05` 识别 9 孔且 0 误报。30 入口只读校准为 `8 SKIPPED + 22 PASS + 0 HIT`，共识别 220 个 NPTH 孔（PAD 135 + 层 12 FILL 85），最小孔边铜距 `5.96 mil`。
- **检查执行状态**。`verify`、`analyze`、`repair_brief` 和 `html_report` 保留原字段，顶层新增 `check_statuses` 与 `all_requested_checks_passed`。报告顶部用五态徽章区分 `PASS / FAIL / SKIPPED / UNAVAILABLE / UNKNOWN`（通过、失败、跳过、不可用、未知）。`ok=true` 表示命令正常完成。仅当已请求的检查均执行且通过时，`all_requested_checks_passed=true`。未请求项可跳过。只要有非 `PASS` 项，就逐项说明，不能笼统写“全部检查通过”。
- **最小功能保持**。`convergence.py` 比较脱敏拓扑摘要，提示主控变更、器件位号增删（含总数不变的替换）、主控已连脚断连或改标 NC、固件有效信号数减少。端点完整保留的纯网络改名不报警。端点丢失、`KEY1↔KEY3` 映射互换、旧网名重绑定与多网合并会触发功能变化提醒，不计入 P0/P1。`agent-gate` 默认将功能退化置为 `FUNCTIONAL_REGRESSION_HOLD`。
- **收敛复核**。`convergence` 将跳过 PCB 检查后消失的问题列入 `unverified`，不计为已解决。已执行的深检被跳过，或放宽间距、电源线宽、信号线宽阈值后原告警未按原标准复核时，即使末轮为零也不判收敛。恢复检查并按原标准或更严标准清零后可重新收敛。
- **色标与拼写**。`NET_TYPO_SUSPECT` 仅在 `_`、`-` 等分隔边界上恰有一段不同、该段两侧均为 `{R, G, B, W, Y}` 中的单字母且两网各连至少 2 脚时豁免色标变体。保留 `LED_CTRL`/`LED_CRTL`、`LED_RED`/`LED_RDE`、`LED_ON`/`LED_NO` 和单脚悬空的 `LED_R`/`LED_G` 告警。

**验证范围**。路径 A 按量 API 实测 6 家，首轮 9/9。路径 B 的 9 款宿主模型独立留证，含 Grok Build / Grok 4.7，不并入路径 A。内置适配模板覆盖 11 家，CLI `bench --list-providers` 列出 12 个提供方 ID。

四端零门槛交付（GitHub / PyPI / 零 CDN 在线展台 / 嘉立创扩展广场）+ Windows 免装便携包 + 演示视频。
