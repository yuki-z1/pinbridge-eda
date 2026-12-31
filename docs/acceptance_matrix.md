# PinBridge-EDA 目标验收表

> **路径 A · 标准按量 API 横向评测** 仅允许使用具备相应授权的按量 API。严禁使用 Token Plan / Coding Plan、个人订阅凭据或订阅专属端点执行 `bench` 或 `run_benchmark.py` 自动化跑分。
>
> **路径 B · 编程宿主交互式验证** 在授权宿主内交互完成工程任务，单独记录宿主、样例、校验结果与限制，不并入路径 A 的厂商数、Pass@1、Token 成本或排行榜。

> 用于项目开发过程中的自我验收与开源交付核对，逐项跟踪客观运行证据。

[上游 AI 画板联用实测账本](upstream_ai_workflow.md)区分初稿真实命中与人为故障对照，记录返工、语义差异和固件校验结果。

当前 CLI 默认预设与 `models_matrix.example.json` 已升级为 `deepseek-v4.1-flash-1214`。历史评测表保留当时实际使用的模型 ID（`deepseek-v4-pro`、`deepseek-v4.1-flash`、`deepseek-v4.1-flash-1017`），历史存证不随预设更新。

样例 01 当前 V3 强门禁按量评测从原始 `.esch2` 到紧凑模型 Prompt 为 `77,437 → 3,742 chars`，缩减 `95.2%`（2026-12-12 历史基线 `2,784 chars / 96.4%` 已归档至 [benchmarks/results/archive_20261212_pre_v3_report.md](../benchmarks/results/archive_20261212_pre_v3_report.md)）。CLI `--compact --json` 含元信息，须另按相同单位比较字符数或字节数。

47 个模块共 1091 项单测，全量验收目标为 **`1091/1091`**（0 failure / 0 error）。Pages 展台页脚与 README 同步显示全量计数。

套件覆盖接口规则 35 项、五态摘要 7 项、收敛 31 项、宿主门禁 53 项与 HTML 报告 11 项、固件生成与校验 57 项及结构守卫 4 项、核心层红队回归 53 项（棒 7：`test_v3_redteam_regressions.py`）、拓扑引擎 48 项及结构守卫 1 项、跨芯片校验边界 39 项、接口与服务层红队回归 37 项（棒 9：`test_v3_redteam_surface_regressions.py`）、L4 硬件引脚约束 38 项、网页工作台 58 项、需求与监督 9 项（`test_web_gate_supervision.py`）、服务结构 4 项与前端结构 8 项、PCB 布局、真实边界与深度体检 30+14+89 项、对抗与 V3 Fuzz 回归 21+9 项、CLI 与 `doctor` 28+2 项、目标编译 9 项（`test_target_compile.py`）、语义 Diff 20 项、`.eprj3` 解析 21 项、独立 HAL 适配 16 项、连接预演 20 项、原理图图面 35 项、离线原理图 SVG 渲染 25 项（`test_sch_render.py`）、晶体管开关极性与 STC51 关断电平 14 项（`test_polarity_lowside_drive.py`）、Pages 展台 32 项、引脚确认持久化 12 项、客户端桥接与探针 11+11 项、样例与评测 11 项、真实开源大板离线合成回归 10 项（棒 11：`test_real_board_regressions.py`）、MCP 9 项、跨芯片样例 3 项、画板返工单与链接保护 33 项、一键多模态双图审板包 16 项（`test_review_pack.py`）、打包与桥接壳 6 项及扩展广场适配器、内置面板与离线打包 46 项。

工作台前端由 9 个平铺功能脚本和最后加载的 `app.js` 组成。`test_web_frontend_structure.py` 检查脚本顺序、文件行数、DOM 钩子、`window.PinBridgeUI` 导出和打包范围。CI 对每个脚本执行 `node --check`，发布流程逐项核对 wheel 与安装目录中的静态资源。

### v0.4.0 验收范围

CASE-013 用 `check-evidence` 或 `agent-gate --evidence-report` 将报告指纹与工程绑定，发现 `STALE_EVIDENCE` 须重跑检查。`parse_coverage` 分两层统计 34 种主记录类型与 21 种已知忽略的非电气元数据。2A 原始需求清单由 `req-init` 起草，确认后用 `--requirements` 检查功能保持。永久故障回归库覆盖 `CASE-001` 至 `CASE-013` 共 13 项。门禁须阻断过期证据和已确认需求的退化。2B 核对非空基线参数和料号，审批须覆盖全部实际变更。

新增 `test_evidence_and_coverage.py`（证据与解析覆盖率 10 项）、`test_requirements_guard.py`（需求清单守卫 22 项）、`test_fault_case_registry.py`（CASE-001 至 CASE-013 永久故障回归 13 项）。

Grok 反馈的 4 条 P1 修补涵盖以下情形。存在 `SKIPPED` 时须列明未执行项，不得宣称整板签核。工程含 PCB 但省略 `--pcb-view-dir` 时，查看 `skipped_checks` 警告。`BLOCKED_INCOMPLETE` 报告的待办与阻断理由保持一致。`native_drc` 为 `FAIL` 时，决策理由明确记录失败。

### v0.3.1 验收范围

- **孔边铜距**。第 8 项 PCB 深度体检 `PCB_NPTH_COPPER_INTRUSION` 测量走线、铜焊盘和过孔到显式 NPTH 圆孔或旋转槽孔边的最小距离。距离 `<= 0` 记 P0，正距离 `< clearance_mil` 记 P1。封装内及板级 `layerId=12` 的无网络 FILL 圆孔与闭合槽孔也纳入检查，按实例原点、镜像和旋转换算位置。无网 PTH 仍是金属化孔。检查不覆盖铺铜区域轮廓（`pours`）、独立未知 `HOLE` 图元及螺丝头、垫圈、外壳的三维干涉。
  默认间距仍为 `4.5 mil`（未放宽）。TRIO `04` 实测识别 9 孔并命中 3 处穿孔 P0（`J1` `e55`/`e56` `VBUS`、`K2` `e11` `GND`），TRIO `05` 识别 9 孔且 0 误报。30 入口只读校准为 `8 SKIPPED + 22 PASS + 0 HIT`，共识别 220 个 NPTH 孔（PAD 135 + 层 12 FILL 85），最小孔边铜距 `5.96 mil`。
- **检查执行状态**。`verify`、`analyze`、`repair_brief` 和 `html_report` 保留原字段，顶层新增 `check_statuses` 与 `all_requested_checks_passed`。报告顶部用五态徽章区分 `PASS / FAIL / SKIPPED / UNAVAILABLE / UNKNOWN`（通过、失败、跳过、不可用、未知）。`ok=true` 表示命令正常完成。仅当已请求的检查均执行且通过时，`all_requested_checks_passed=true`。未请求项可跳过。只要有非 `PASS` 项，就逐项说明，不能笼统写“全部检查通过”。
- **最小功能保持**。`convergence.py` 比较脱敏拓扑摘要，提示主控变更、器件位号增删（含总数不变的替换）、主控已连脚断连或改标 NC、固件有效信号数减少。端点完整保留的纯网络改名不报警。端点丢失、`KEY1↔KEY3` 映射互换、旧网名重绑定与多网合并会触发功能变化提醒，不计入 P0/P1。棒 41 的 `agent-gate` 宿主中间层随 v0.3.1 发布，默认将功能退化置为 `FUNCTIONAL_REGRESSION_HOLD`。
- **收敛复核**。`convergence` 将跳过 PCB 检查后消失的问题列入 `unverified`，不计为已解决。已执行的深检被跳过，或放宽间距、电源线宽、信号线宽阈值后原告警未按原标准复核时，即使末轮为零也不判收敛。恢复检查并按原标准或更严标准清零后可重新收敛。
- **色标与拼写**。`NET_TYPO_SUSPECT` 仅在 `_`、`-` 等分隔边界上恰有一段不同、该段两侧均为 `{R, G, B, W, Y}` 中的单字母且两网各连至少 2 脚时豁免色标变体。保留 `LED_CTRL`/`LED_CRTL`、`LED_RED`/`LED_RDE`、`LED_ON`/`LED_NO` 和单脚悬空的 `LED_R`/`LED_G` 告警。

**验证范围**。宿主机回归包含 47 个模块共 1091 项单测（验收目标 `1091/1091`）。路径 A 按量 API 实测 6 家，首轮 9/9。路径 B 的 Agent 宿主实测 9 款独立留证，不并入路径 A。内置适配模板覆盖 11 家，CLI `bench --list-providers` 列出 12 个提供方 ID。

四端零门槛交付（GitHub / PyPI / 零 CDN 在线展台 / 嘉立创扩展广场）+ Windows 免装便携包 + 演示视频。

## 宿主 Agent 中间层验收

Core 提供确定性检查与收敛比较。Agent 中间层通过 `pinbridge agent-gate` 调用 `agent_workflow.py`，宿主 Skill 以机器落盘的决策为准。用 `python -m unittest discover -s tests -p "test_agent_workflow.py"` 离线复现，独立于模型跑分和真机验收。

| 输入或反例 | 预期决策与证据 |
|---|---|
| 四轮有效问题依次为 3、2、1、0 | R4 为 `READY_FOR_NEXT_STAGE`，四份轮次 JSON 和两份总账均脱敏、纯 LF，单列未请求项 |
| 原生非空错误数组、嵌套违规列表、失败计数 | `MUST_FIX_P0`，保留 FAIL 及错误数 |
| 失败信封、空明细无确认、畸形元素或矛盾计数 | UNKNOWN，`BLOCKED_INCOMPLETE` |
| 必需 PCB、工具链或 SDK 缺失 | UNAVAILABLE，`BLOCKED_INCOMPLETE` |
| 删器件、改 NC、换主控或丢外设端点后清零 | `FUNCTIONAL_REGRESSION_HOLD`，记录功能变化，须核实后显式允许 |
| 连续无进展、A → B → A 或预算耗尽未收敛 | `ESCALATE_TO_HUMAN`，预算末轮恰好清零可推进 |
| P1 待确认、接受、后续消失 | `USER_DECISION_P1`，接受后保留风险 ID、规则码、原摘要与理由 |
| 输出位于原工程根目录、子目录或硬链接目标 | API 拒绝，CLI 退出 2，原工程无新增文件 |

## 已知故障与反例验收对照表

| 操作或对照场景 | 预期结果 |
| --- | --- |
| 断开 MCU 核心电源脚，或让电源脚悬空 | 检查 `IC_POWER_PIN_UNCONNECTED`。有板级供电依据的 MCU 核心电源断开报错，证据不足时核查警告。 |
| 将电源与地接到同一网络 | `POWER_GND_SHORT` 报错，阻断固件生成。 |
| 走线或铜焊盘穿过、贴近显式 NPTH 圆孔或旋转槽孔 | `PCB_NPTH_COPPER_INTRUSION` 在相切或侵入时报 P0，正间距低于阈值时报 P1。无网 PTH 不作为 NPTH 孔判定。 |
| 删除器件，或删旧增新保持总数不变 | 收敛报告列出消失的位号，新增位号不能抵消。 |
| 网络改名，同时移除外设端点，或把已连 GPIO 标为 NC | 提醒端点丢失或脚位断连。仅改名且完整端点集合不变时不报掉线。提醒不增加 P0/P1。 |
| 请求 `--target-compile`，移除工具链或 SDK 头文件 | 目标编译为 `UNAVAILABLE`，`all_requested_checks_passed=false`。宿主校验可单独通过。 |
| 未请求视觉复核 | `visual_review=SKIPPED`，生成 SVG 不代表看过图。 |
| `LED_R`、`LED_G`、`LED_B` 两两比较，每网至少 2 脚 | 正常色标不触发 `NET_TYPO_SUSPECT`。 |
| `LED_CTRL` ↔ `LED_CRTL`、`LED_RED` ↔ `LED_RDE`、`LED_ON` ↔ `LED_NO`，或 `LED_R` ↔ `LED_G` 中一网仅接一脚 | 保留 `NET_TYPO_SUSPECT`，逐网核对端点。 |

## v0.4.0 必查项

[嘉立创扩展广场 · PinBridge-EDA](https://jlc-ext.com/item/eda_wlpvltbk/pinbridge-eda-bridge) · [B 站 v0.3.0 实机演示 · BV1Cu2KzWENK](https://www.bilibili.com/video/BV1Cu2KzWENK/) · [v0.2.0 演示留档 · BV1zkSjzpEHZ](https://www.bilibili.com/video/BV1zkSjzpEHZ/)

| 目标 | 本版复核内容 | 验收证据 |
| --- | --- | --- |
| G1 | 读取工程与存档分析 JSON，拒绝缺失或无效快照 | `test_convergence.py`、`test_eprj3_parser.py` |
| G2 | Type-C、I²C、晶振、稳压器四类 P1 审计。旧报项去重，CC 短接共用保留 | `test_interface_rules.py`、`test_repair_brief.py`。01、05、06 原理图 0 条，02 返工单 3/7，04 含 PCB 为 1/2（P0/P1） |
| G3 | 复核草稿门禁及引脚覆盖。单文件 HTML 列出返工项、图面和 BOM，导出不代表上电放行 | `pinbridge report examples/04_pcb_layout_demo --out outputs/signoff.html --json` |
| G4 | 按顺序对比每轮新增、解决、持续和未复核问题。展台 TRIO（含 `layerId=12` 孔检复测）的 P0/P1 依次为 3/1、1/1、0/0、0/0 | `pinbridge convergence examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --out outputs/revisions --json` |
| G5 | 工作台导出 HTML、会话追踪、需求与监督、10 个经典脚本、扩展公开页和视频留档。两条模型路径沿用既有独立证据 | `test_web_server.py`、`test_web_frontend_structure.py`、`test_web_gate_supervision.py`（9 项）、`test_pages_demo.py` |

## 一、核心交付目标（G1–G5）

| 目标 ID | 目标名称 | 权重 | 核心验收指标 | 预期产物与客观验证证据 | 当前状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **G1** | `.eprj3` V3/V4 容器日志规范解析与容错 | 20% | 正确按 `DOCHEAD` 隔离库与主文档、按最高 `ticket` 合并、`\|\|""` 与 `DELETE_DOC` 删除语义；损坏 JSON 行与孤立 `.eprj3` 索引不崩溃 | `src/pinbridge_eda/eprj3_parser.py` 及 `tests/test_eprj3_parser.py`（官方四层板实测 0 告警；孤立索引与多工程父目录防呆全通） | ✅ 已完成并经真板校准 |
| **G2** | `lceda-pro` CLI 实时连接、网表拓扑与假连接体检 | 20% | 成功探测 CLI、提取在线网表与 `SCH_Drc.check`，恢复精确原理图网表、识别主控引脚拓扑；检出大小写/近似拼写假连接且对对称通道 0 误触发告警 | `topology/` 模块化子包（保留兼容门面 `topology_engine.py`）、`pinbridge doctor` 零弹窗离线体检、`eda_bridge.py`、`cli_probe.py`、`tests/test_topology_engine.py`（48 项）、`tests/test_topology_structure.py`（1 项）与 `docs/cli_verification.json`（在线 Protel2 网表 + DRC + 离线四层板全通） | ✅ 离线与在线实测全通 |
| **G3** | 引脚头文件与自检代码生成 + 网表一致性校验 | 25% | 准确识别外设驱动极性，生成 `board_pins.h` 与 Bring-up 自检代码；核对头文件对解析网表的信号脚覆盖率并检查自检源文件的宿主编译结果；无 MCU 板优雅跳过固件生成 | `firmware/` 模块化子包（保留兼容门面 `firmware_gen.py`）、`web/services/` 服务模块化子包、5 套独立 HAL（`hal_adapters.py`）、25 个具名 L4 家族（`l4_pin_constraints.py`，外加 `generic_pin_name_only` 回退）、零依赖双帧 stdio MCP（`mcp_server.py`）、`verifier.py`、`tests/test_firmware_gen_and_verifier.py`（57 项）及四层板实测（20/20 信号引脚 `100%` 覆盖、`sdcc` 编译通过） | ✅ 核心生成与门禁已完成 |
| **G4** | 改版语义 Diff 固件同步、统一 CLI 与编辑器实时高亮 | 20% | 过滤坐标/ticket/匿名网络噪音提取 V1→V2 引脚与 BOM 变更并生成 `.patch`；注册统一 `pinbridge` CLI 并实测调用 `SCH_SelectControl` 实时高亮 | `diff_engine.py`、`cli.py`、`tests/test_diff_engine.py`、`tests/test_cli.py` 及 `docs/cli_verification.json`（真机 `doCrossProbeSelect`/`doSelectPrimitives` 实测通过） | ✅ 引擎、CLI 与真机高亮已完成 |
| **G5** | 多厂商全球大模型横向实测与四端交付 | 15% | 同一套测试用例横向实测申报的多家全球模型厂商（重点对比旗舰 vs 平价模型通过率，确保 ≥ 6 家全量通过）；公开 `examples/` 样例集、完善中文 `README`、`AGENTS.md`、`SKILL.md`、零依赖工作台与演示视频 | [benchmarks/results/benchmark_report.md](../benchmarks/results/benchmark_report.md)、[benchmark_summary.json](../benchmarks/results/benchmark_summary.json) 与 `benchmarks/results/traces/*_trace.json`（**2026-12-25 V3 强门禁路径 A**：实测 `6` 家研发厂商 / `9` 个模型首轮 Pass@1 `100%` + 自检源文件宿主 `sdcc` 编译 `100%` 通过，`examples/01` 紧凑 Prompt `77,437 → 3,742 chars`、缩减 `95.2%`；2026-12-12 历史基线 `2,784 chars / 96.4%` 已归档至 [archive_20261212_pre_v3_report.md](../benchmarks/results/archive_20261212_pre_v3_report.md)）；**路径 B**：9 款编程宿主模型独立目录闭卷留证全员首轮 0 返工 + `sdcc` 编译通过（与路径 A 严格分账）；v0.2.0 演示留档（03:50）[`BV1zkSjzpEHZ`](https://www.bilibili.com/video/BV1zkSjzpEHZ/)；零 CDN 在线交互展台（https://yuki-z1.github.io/pinbridge-eda/）；11.3 MB Windows 免装便携包（`packaging/`）与双系统 GitHub Actions CI（`.github/workflows/ci.yml`）；`examples/` + `AGENTS.md` + `SKILL.md` + `web/` + 47 个模块共 1091 项单测 | ✅ 已完成（路径 A 6 厂商 + 路径 B 9 宿主分账留证 + v0.3.0 实机演示 + 在线展台 + 16+1 块宽松许可大板压测账本，当前套件验收见上文） |

### G1–G5 复核索引

在仓库根目录设置 `PYTHONPATH=src` 后执行。下列命令只跑本地回归。客户端联动与按量模型成绩另查历史存证。

| 目标 | 复核命令 | 预期结果与证据位置 |
| :--- | :--- | :--- |
| G1 | `python -m unittest discover -s tests -p "test_eprj3_parser.py"` | 21 项通过。解析与容错断言见 `tests/test_eprj3_parser.py`。 |
| G2 | `python -m unittest discover -s tests -p "test_topology_engine.py"` | 48 项通过。配套 `test_topology_structure.py`（1 项）、`test_eda_bridge.py`（11 项）与 `test_cli_probe.py`（11 项）；在线网表与 DRC 存证见 [cli_verification.json](cli_verification.json)。 |
| G3 | `python -m unittest discover -s tests -p "test_firmware_gen_and_verifier.py"` | 57 项通过。样例 `examples/01_normal_stm32_board` 的头文件预期覆盖 14/14；配套 `test_firmware_gen_structure.py`（4 项）、`test_pin_overrides.py`（12 项）、`test_hal_adapters.py`（16 项）、`test_l4_pin_constraints.py`（38 项）、`test_verifier_cross_chip_edges.py`（39 项）、`test_cross_chip_examples.py`（3 项）与 `test_mcp_server.py`（9 项）。 |
| G4 | `python -m unittest discover -s tests -p "test_cli.py"` | 28 项通过。配套 `test_cli_doctor.py`（2 项）与 `test_diff_engine.py`（20 项）；V2 会话不匹配时 `live_highlight.skipped=true` 且保留离线差异，真机高亮记录见 [cli_verification.json](cli_verification.json)。 |
| G5 | `python -m unittest discover -s tests -p "test_examples_and_benchmark.py"` | 11 项通过。配套 `test_web_server.py`（58 项）、`test_web_service_structure.py`（4 项）、`test_web_frontend_structure.py`（8 项）、`test_web_gate_supervision.py`（9 项）、`test_pages_demo.py`（32 项）、`test_sch_layout_rules.py`（35 项）、`test_packaging_and_bridge_shell.py`（6 项）、`test_pcb_layout.py`（30 项）、`test_pcb_epcb2_realworld_edges.py`（14 项）、`test_adversarial_edge_cases.py`（21 项）与 `test_v3_fuzz_regressions.py`（9 项）；路径 A 6 家厂商 / 9 项模型 2026-12-25 V3 强门禁存证见 [benchmark_summary.json](../benchmarks/results/benchmark_summary.json)（2026-12-12 历史基线归档见 [archive_20261212_pre_v3_report.md](../benchmarks/results/archive_20261212_pre_v3_report.md)）。 |

### 嘉立创 EDA 专业版扩展

扩展广场回归模块 `tests/test_extension_package.py` 共 46 项。运行 `python -m unittest discover -s tests -p "test_extension_package.py" -v`，核对 `extension.json` 三个上下文、`dist/index.js` 六个动作与 `createEasyEdaHostAdapter` 官方公开 API 默认适配、内置 `/iframe/index.html` 零 CDN 悬浮面板（CSP 与内联脚本）、回环限制、高亮回退与原生 DRC 降级、512×512 图标与离线打包。模拟请求不启动编辑器。

运行 `python extensions/easyeda-pro/pack_eext.py --check-only --json`。开发期允许空 UUID 并发出警告。专项测试在独立临时目录打包两次，要求 SHA256 相同、清单精确匹配 12 项白名单、仓库与扩展目录无 `.eext`。开发包仍需独立核对平台 UUID、真机导入与权限实测，详见[扩展说明](../extensions/easyeda-pro/README.md)。

### 主控引脚-外设连接预演

运行 `python -m unittest discover -s tests -p "test_pinout_preview.py" -v`。专项 20 项覆盖 `pinout_preview.py`、`/api/analyze`、引脚确认副本、SVG 转义与键盘定位。

运行 `python -m unittest discover -s tests -p "test_pages_demo.py" -v`。展台 32 项检查 7 个标签页（含方案设计和 Agent Gate）、单脚本、全页 ID 唯一、SVG 清洗、外链限制和跨种子构建一致性。样例 02、04 可切换复制脱敏返工单。PCB 定位页列出 8 项 PCB 深度体检和 4 项原理图图面检查。[16 块宽松许可开源大板实测表](open_hardware_validation.md)按 17 个入口汇总，最大耗时 1.9212 s，4.5 / 4.0 mil 间距风险合计 318 / 61 条。

| 公开样例 | 已连信号 | 常规外设与 GPIO | 总线 | 专用保护 | 提醒或限制 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 01 · STM32F103C8T6 | 14 | 2 | 8 | 4 | 0 |
| 05 · CH32V203C8T6 | 10 | 2 | 4 | 4 | 0 |
| 06 · ESP32-WROOM-32E | 8 | 1 | 2 | 1 | 4 |

样例 06 的四脚包括三处 Strapping 提醒及 GPIO34 的纯输入限制。预演按引脚互斥计数，不代表实际通电或外设通信测试。

### 画板返工单与交付保护

运行 `python -m unittest discover -s tests -p "test_repair_brief.py" -v`。核对 CLI `--repair-brief`、MCP `include_repair_brief` 与工作台复制内容。前两端默认不增加响应字段。返工单的路径脱敏覆盖全部条目和 Markdown，完整分析 JSON 保持原契约。

| 公开样例 | 状态 | P0 | P1 | `ready_for_firmware` |
| --- | --- | ---: | ---: | --- |
| 01 正常开发板 | `pass` | 0 | 0 | `true` |
| 02 故障排错板 | `blocked` | 3 | 7 | `false` |
| 04 加入 PCB 初筛 | `blocked` | 1 | 2 | `false` |
| 06 ESP32 启动脚 | `warning_only` | 0 | 3 | `true` |

`test_pcb_deep_rules.py`（89 项）覆盖 `pcb_deep_rules.py` 与 `pcb_connectivity.py` 的默认 **8 项**规则及 `clearance_mil` 三端透传。同层异网间距 `< clearance_mil`（默认 `4.5 mil`）、同网断路飞线 `PCB_UNROUTED_NET` 与破环 `PCB_DRILL_RING_RISK`（`annular_ring <= 0`）为 P0；板边退让 `< 10 mil` 或中心在板外、电源线宽 `< 8 mil`、小孔（`< 7.5 mil`）或窄焊环（`0 < ring < 3.0 mil`）、主控去耦距离 `> 12 mm`、晶振距离 `> 15 mm` 为 P1。后两项需要原理图主控信息。另查 `PCB_NPTH_COPPER_INTRUSION`，相切或侵入为 P0，正间距低于阈值为 P1。样例 04 实测 `NRST` 与 `C3.1`（`GND`）间距 `-3.0 mil`，触发 `PCB_CLEARANCE_RISK`，且 `unrouted_net == 0`、`drill_ring_risk == 0`。

P0 必须修复，P1 由设计者或上游画板 Agent 评估。改图后重跑体检，以上结果不作为硬件放行依据。另检查 Diff、PCB、HAL 及 `.new` 输出拒绝链接写入。打包回归检查零运行时依赖、工作台静态资源、项目与 MCP 版本一致性，以及发布工作流从 `pyproject.toml` 动态读取版本。

### 固件验收范围

| 检查项 | 判读方式 |
| :--- | :--- |
| 头文件引脚覆盖 | `verification.signal_coverage=1.0` 表示 `board_pins.h` 覆盖解析网表中的全部信号脚。 |
| 自检源文件宿主 C89 编译 | 根据 `verification_level` 区分 `compiled` 和 `static_only`。只有前者计入宿主编译通过，检查范围限于提交的源文件及其包含的头文件。 |
| 高级驱动模板 | 单独检查专用脚操作及模板与头文件联编。四层板历史导出中，三款旗舰模型误配 `BOOT0`，DeepSeek 模板引用 `PIN_KEY_GPIO_PORT` 导致联编失败。`8f52bd2` 加固了 Prompt，未重跑这些历史表项。 |
| 目标芯片与实板 | **分账记账**：① **`STM32F103C8T6` L5 目标工具链真实交叉编译链接通过（非实板）**：外部独立引用 `STMicroelectronics/STM32CubeF1`，3 个应用源文件（`bringup_test.c`、`hal/stm32_hal.c`、`l5_app/main.c`）在 `arm-none-eabi-gcc 14.2.1`（`-std=c99 -O2 -Wall -Wextra`）下零错误零警告编译通过，目标平台链接成功产出 `firmware.elf`（`19,736 B`）与 `firmware.bin`（`6,196 B`，`text=6176`/`data=20`/`bss=1752`，`HAL_GPIO_Init`/`HAL_I2C_IsDeviceReady` 已真实链接），保留 5 条已知链接器警告（4 条标准 `newlib-nano` 桩函数 `_close`/`_lseek`/`_read`/`_write` + 1 条 `RWX LOAD` 段警告，完整记录于 [build.log](hardware_validation/stm32f103/build.log) / [validation.md](hardware_validation/stm32f103/validation.md)）。② **`STC89C52RC` L6 本地脱敏样板实机串口闭环通过**（原私板工程与二进制不随公开仓分发）：详见第三节小结及 [serial.log](hardware_validation/stc89c52rc/serial.log) / [build_summary.json](hardware_validation/stc89c52rc/build_summary.json) / [validation.md](hardware_validation/stc89c52rc/validation.md)。③ **`CH32V203C8T6` L5 RISC-V 全量交叉编译链接实证（非实板）**：仓外 MIT 验证板搭配仓外 `openwch/ch32v20x`（commit `b375bbb`，无显式顶级 License，未拷入主仓），在 `xPack riscv-none-elf-gcc 14.2.0` 下零错误零警告编译并全量链接产出 `firmware.elf`（`13,252 B`）与 `firmware.bin`（`3,884 B`，`text=3884`/`data=0`/`bss=2108`，0 警告，`10/10` 关键符号真实链接，未实板烧录，详见 [ch32v203/validation.md](hardware_validation/ch32v203/validation.md)）。④ **`ESP32-C3` / 经典 `ESP32` `L5-compile` 目标对象实编实证（未全量 ROM 链接、非实板）**：仓外 MIT 验证板搭配仓外官方 `Apache-2.0` `espressif/esp-idf v5.4` 公开头文件，在 `xPack riscv-none-elf-gcc 14.2.0` 下 `-c` 实编产出 `c3_bringup_test.o` 与 `c3_esp32_hal.o`（0 错误、0 条 PinBridge 警告、0 条 `driver/i2c.h` 弃用警告）+ `GPIO34` 纯输入脚三层拦截反例（反汇编确认非法/禁输出分支生成 `li a0, -3`，未全量 ROM 链接与烧录，详见 [esp32/validation.md](hardware_validation/esp32/validation.md)）。其余架构仍限于草稿/宿主范围。 |

---

## 二、官方四要素闭环核对

| 四要素 | 闭环落点 | 验收方式 |
| :--- | :--- | :--- |
| **输入** | `.eprj3` 工程目录（单/多页原理图与可选 PCB）、`.epro2`/`.epru` 压缩包，或 V1/V2 对比工程 | `tests/test_eprj3_parser.py`、`tests/test_examples_and_benchmark.py` |
| **EDA 操作** | 离线 `.eprj3` 拓扑解析与体检；显式 `analyze --live` 联动 `lceda-pro` 在联网表、`SCH_Drc` 与画布高亮 | `docs/cli_verification.json`、`tests/test_eda_bridge.py` |
| **输出** | 离线 CLI 正常生成 `board_pins.h`、`bringup_test.c`、`report.md`（可选 `--hal generic|stc51|stm32|ch32|esp32` 输出 5 套物理分离的 `pinbridge_hal.h` 与对应 `hal/*.c`）；另提供零依赖双帧 stdio MCP Server（`pinbridge mcp`）与 `pinbridge doctor` 零弹窗离线体检。调用模型生成另含实际调用轨迹 `llm_trace.json`。Web 工作台导出按所选功能含 `verify_trace.log`。故障阻断仅出 `report.md`。PCB 图面检查输出整板及按问题裁剪的局部 SVG 与 JSON。Diff 输出 `diff_report.md` 与可选 `board_pins.patch`。 | `tests/test_web_server.py`、`tests/test_cli.py` |
| **验收方法** | `@pinbridge` 100% 网表逐行核验 + 本机 `sdcc`/`gcc`/`clang` 编译（无编译器则静态语法检查）+ `STM32F103C8T6` 外部 `STM32CubeF1` L5 交叉编译链接实证 + `CH32V203C8T6` 外部 `openwch/ch32v20x` L5 RISC-V 交叉编译链接实证 + `ESP32-C3`/经典 `ESP32` `L5-compile` 目标对象实编实证 + `STC89C52RC` L6 本地脱敏样板实机串口闭环实证（严格分账记账） | 47 个模块，目标 `1091/1091` |

在仓库根目录任选一种环境复现。

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m unittest discover -s tests -p "test_*.py" -v
```

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

---

## 三、跨芯片架构 / 跨板型复用实证

仓外工程仅在本地对照，授权范围见[第三方声明](../THIRD_PARTY_NOTICES.md)；16+1 块宽松许可开源大板全链路压测与修复账本见[开源硬件实测验证账本](open_hardware_validation.md)。

| 测试工程 | 芯片架构与主控 | 来源与协议 | 实测结果摘要 |
| :--- | :--- | :--- | :--- |
| `examples/01_normal_stm32_board` | ARM Cortex-M3 (`STM32F103C8T6`) | 本仓公开样例 (`MIT`) | 21 器件 / 18 网络 / 14 信号脚，`14/14` 引脚 100% 覆盖，`sdcc` 编译 `PASS` |
| `examples/02_faulty_diagnostics_board` | ARM Cortex-M3 (`STM32F103C8T6`) | 本仓公开样例 (`MIT`) | 5 器件 / 7 网络；检出损坏行、`NET_CASE_MISMATCH`、`DUPLICATE_DESIGNATOR`、`PIN_COUNT_MISMATCH` 等并安全阻断（exit 1） |
| `examples/03_revision_v1_v2` | ARM Cortex-M3 (`STM32F103C8T6`) | 本仓公开样例 (`MIT`) | V1: 3 器件 / 5 网络 → V2: 4 器件 / 6 网络；过滤坐标与 ticket 噪音，检出 `PA0→PA1` 换脚、2 处 BOM 变更与 `FOOTPRINT_LCSC_MISMATCH` |
| `examples/04_pcb_layout_demo` | ARM Cortex-M0+ (`STM32G030J6M6`) | 纯手写合成测试映射 (`MIT`) | 10 器件 / 9 网络；离线 2D SVG 渲染与排版体检演示（异网间距风险、疑似重叠与丝印压焊盘各 1 处，禁止打样或上电） |
| `examples/05_riscv_ch32v203_board` | **RISC-V** (`CH32V203C8T6`, LQFP-48) | 纯手写 MIT 验证样例 (`MIT`) | `10/10` 信号脚 100% 覆盖，L4 `ch32v` 初筛 0 冲突 / 0 提醒，配合 `--hal ch32` 输出（禁打样/上电） |
| `examples/06_esp32_strapping_demo` | Xtensa (`ESP32-WROOM-32E`) | 纯手写 MIT 验证样例 (`MIT`) | `8/8` 信号脚 100% 覆盖，L4 `esp32_classic` 提示 3 处 Strapping 风险（含 GPIO12 上拉冲突）+ GPIO34 纯输入脚拦截（`can_output=0`），配合 `--hal esp32` 输出（禁打样/上电） |
| `rev3-4layer`（四层参考板） | **RISC-V** (`CH32V203C8T6`) | 仓外参考仓库 `easyeda/using-easyeda-cli-to-design-pcb-with-ai`（公开页面未检索到显式 License） | **294 器件 / 74 网络 / 717 焊盘 0 误触发告警**，头文件信号脚 `20/20` 覆盖、自检源文件宿主 `sdcc` 编译 0 报错；`JLCEDA Pro 4.1.123` 在联网表 `407,558` chars、`336` 在线图元与高亮实测通过（见 [cli_verification.json](cli_verification.json)） |
| `pix-esp32-p4`（六层板历史实测） | RISC-V (`ESP32-P4`) | 硬件授权以立创开源硬件平台页面为准，配套固件仓 MIT | 7 页原理图 / 134 器件 / 80 网络 / 490 焊盘 0 焊盘网络差异 / 0 误触发告警。`.epro2` 原包直读与展开 `.eprj3` 指标 100% 一致。`.esch2` `3,874,785` chars → `--compact` `11,925` chars（缩减 `99.69%`），`--compact --json` 含元信息 `11,988` chars。`generate` 与 `verify` 均退出码 0（`signal_coverage=100%`，`SDCC` 0 报错） |

### 路径 B · 8 块跨架构真实板卡闭卷验证

2026-12-19，Codex 交互式离线验证。8 块板的草稿均覆盖当时 **100%** 的已连接非 `POWER` 引脚，`verify` 最终均为 `compiled`，并通过 **SDCC 4.5.0** 独立 C89 编译。结果不计入路径 A 的厂商数、Pass@1、Token 成本或排行榜。

| 板卡 | 主控 / 架构 | 头文件信号脚覆盖（存证） | 当前信号脚数 | 选板、来源与分类变更 |
| :--- | :--- | ---: | ---: | :--- |
| `rev3-4layer` | CH32V203C8T6 · RISC-V | 20/20 | 20 | 四层板，`easyeda/using-easyeda-cli-to-design-pcb-with-ai`（公开页未检索到显式 License） |
| `pix-esp32-p4` | ESP32-P4 · RISC-V | 34/34 | 35 | 六层板，硬件以原平台为准，配套固件仓 MIT（`BitBrow/pix-esp32-p4`）。修正 `GPIO20` 误归电源 |
| `DSP_C2000` | TMS320F280049C · C28x | 74/74 | 72 | `--board "280049核心板"`，`Epiphany-Leave/Switching-power-experimental-platform`（GPL-3.0）。`VSW`、`VFBSW` 归入 `POWER` |
| `ESP32-S31` | ESP32-S31 | 67/67 | 67 | 9 页原理图，`easyeda/easyeda-viewer`（Apache-2.0） |
| `RA6E2` | Renesas · Cortex-M33 | 37/37 | 36 | `easyeda/easyeda-viewer`（Apache-2.0）。`VCL` 归入 `POWER` |
| `MSPM0G3507` | TI · Cortex-M0+ | 58/58 | 58 | 仓外本地对照（公开页无显式 License），按模块触点编号 |
| `core-nrf52` | Nordic nRF52840 · Cortex-M4F | 34/34 | 34 | `--board "core-nrf52"`，`zongxin1993/zx66-keybord`（MIT，`Copyright (c) 2026 xin zong`） |
| `STM32H723` | STM32H723VGT6 · Arm Cortex-M7 | 27/27 | 25 | `ScherbakovAl/PIANO_H7`（MIT，`Copyright (c) 2025-2026 Aleksey Scherbakov`）。48、73 脚 `VCAP` 归入 `POWER` |

**草稿级实编译 ≠ 硬件上电放行。** 存证覆盖率按当时的网表计算，当前信号脚数取自本次 `analyze --compact` 复测。前四板记录为 0 次固件返修。RA6E2 首次验证因头文件引用的引号转义失败，修正后通过。未做目标平台链接、烧录或实板测试。

本次逐脚复测中，STM32H723 的 48、73 脚均为 `POWER`、`software_gpio=false`，与 [ST 数据手册 DS13313 的 LQFP100 引脚表](https://www.st.com/resource/en/datasheet/stm32h723vg.pdf#page=63)一致。复用名 `PA1/VCAP` 和 `VCAP_MON` 等信号名不触发该规则。原报告中的 STM32H723 复位支路、ESP32-S31 的 TF 供电与 PCB 差异仍需人工核对。

### 路径 B · 33 套可解析工程的输出体积与耗时

34 个入口中，33 套均完成 `compact` 和 `review` 分析，0 崩溃。另 1 个旧版 `.epro` 在 `compact` 下按预期返回 `LEGACY_EPRO_UNSUPPORTED`（退出码 2），不计入分位。

| 模式 | 字节压缩比 P50 | P50 缩减率 | P90 压缩比 | 最大压缩比 | 耗时 P50 | 耗时 P90 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `compact` | **291.60×** | 99.66% | **998.47×** | 2,936.82× | **338.64 ms** | 722.73 ms |
| `review` | **169.01×** | 99.41% | **499.94×** | 828.31× | **349.67 ms** | 896.10 ms |

按原始文本与 CLI JSON 输出的 UTF-8 字节数之比计算。分格式 P50（`compact` / `review`）为 `.eprj3` 原理图 11 套 **113.53× / 71.79×**，`.epro2` 解压文本 22 套 **470.54× / 222.25×**。同进程 CLI 入口计时，每套每档各一次，不含解释器启动。字节缩减率不能直接换算成 Token 或费用。

- 样本含 5 个公开样例（03 两版分计）、2 个参考工程和 27 个仓外入口。故障样例正常返回 2 条诊断错误，计入可解析工程。多板包按默认板分析，与上表显式选板的口径分开。
- 分子取 `sch/` 下全部 `.esch2`，或包内全部 `.epru` 与 `.json` 解压字节。分母保留标准输出的缩进、路径字段和末尾 LF。两组原文范围不同。
- Windows、Python 3.15.2，计时含解析、序列化、内存输出与首次导入。每套等权，P90 取排序后从零起算的第 28.8 位线性插值。耗时分位反映工程间差异。

### L6 实板验证小结（STC89C52RC，本地脱敏样板，与 STM32 L5 分账）

> 本地脱敏样板实机串口存证，原私板工程与二进制不随公开仓分发；与 `STM32F103C8T6` L5 交叉编译链接实证分开记账，不混为 STM32 实物板上电（完整脱敏档案见 [serial.log](hardware_validation/stc89c52rc/serial.log)、[build_summary.json](hardware_validation/stc89c52rc/build_summary.json)、[validation.md](hardware_validation/stc89c52rc/validation.md)）。

| 验证环节 | 实测结果 | 关键数据 |
| :--- | :--- | :--- |
| 网表解析与人工确认 | `ok=true`、`0` 告警 | `STC89C52RC`（DIP-40），`39` 器件 / `28` 网络，`15/15`（`100.0%`）信号脚覆盖；人工排除 `PWM_FAN_MCU` / `BUZZ_MCU`（PNP 上电强制置高关断）与 `UART` |
| 固件编译打包 | `SDCC 4.5.0` 零警告 | `pinbridge_stc51_bringup.hex`（`7,177 B`，实片 Flash **`2,521 / 8,192 B`、`30.8%`**；注：SDCC `.mem` 默认按 64KB 寻址空间统计，实片为 8KB Flash，栈余量 `223 B`） |
| 冷启动烧录 | `stcgal 1.10` `exit=0` | `STC89C52RC/LE52RC`（`11.088 MHz`，`cpu_6t_enabled=False` 严守 `12T`），写入 `2,521 B` |
| 串口按键与 I2C 探测 | `COM6` `9600 8N1` 实测 | `KEY1(pin12)` / `KEY2(pin13)` / `KEY3(pin14)` **`3/3` 命中**；`SSD1306` I2C **`0x3C -> ACK` / `0x3D -> NACK`** |
| 原固件恢复 | `stcgal 1.10` `exit=0` | 测毕无损刷回原固件（`4,562 B`，`12T`，`RESTORE_RC=0`） |

```text
# --- Capture #2 (cold-boot & I2C, [HB] #1-#2) ---
[13:00:50.882] [BOOT] PinBridge-EDA L6 STC89C52RC Demo
[13:00:51.159] [EXCLUDE] 1/PWM_FAN_MCU=OFF(HIGH), 2/BUZZ_MCU=OFF(HIGH), 10/UART_RXD, 11/UART_TXD
[13:00:51.159] [I2C] addr=0x3C (SCL=pin21, SDA=pin22) -> ACK
[13:00:51.160] [I2C] addr=0x3D (SCL=pin21, SDA=pin22) -> NACK
# --- Capture #1 (initial KEY1..KEY3 & [HB] #1-#5, earlier session) ---
[12:57:57.737] [KEY] #1 KEY1 (pin12) PRESSED -> LED=G_OFF/R_ON
[12:58:02.769] [KEY] #2 KEY2 (pin13) PRESSED -> LED=G_ON/R_OFF
[12:58:07.792] [KEY] #3 KEY3 (pin14) PRESSED -> LED=G_ON/R_OFF
```

---

## 四、适用边界与异常处理实测证据（真实 CLI 输出）

1. **孤立 `.eprj3` 索引文件（缺同目录 `sch/`）**：
   - `analyze "<temp>/OrphanDemo.eprj3"` 输出：`提示: 检测到当前 .eprj3 缺少同目录配套原理图文件，请保留完整工程文件夹后再打开。`
   - `generate "<temp>/OrphanDemo.eprj3" --out "<temp>/out_orphan"` 返回退出码 `1`，拦截分类 `INCOMPLETE_PROJECT`，不误报主控缺失，仅产出提示完整的 `report.md`。
2. **无主控 / 纯电源或转接板优雅降级**：
   - `analyze "<temp>/passive_demo"` 输出：`识别主控: 未检测到主控 MCU（已保留网表与 BOM 体检结果；如为冷门主控可通过 --mcu <位号> 手动指定）`
   - `generate "<temp>/passive_demo" --out "<temp>/out_passive"` 输出：`提示: 未检测到主控 MCU，已保留网表与 BOM 体检结果并自动跳过固件生成；如为冷门主控可通过 --mcu <位号> 手动指定。` 并生成完整连续编号的网表/BOM `report.md`。
3. **无 C 编译器 / 无嘉立创客户端离线降级**：
   - 工作台 `/api/status` 返回 `c_compiler_available: false, lceda_available: false` 并以可关闭温和提示指路 `setup_tools\一键安装_C编译器_SDCC.bat`；`check_c_syntax` 自动切换静态语法核对并返回 `ok: true, compiler_checked: false`。
4. **多模型实测存证（G5 已完成）**：已使用 `benchmarks/run_benchmark.py` 对 `examples/01_normal_stm32_board` 执行 **2026-12-25 V3 强门禁路径 A** 统一按量跑分（原始 `.esch2` `77,437` chars → 紧凑拓扑 Prompt `3,742` chars，体积直降 `95.2%`），覆盖阿里云（通义千问）、月之暗面（Kimi）、智谱AI（GLM）、MiniMax（稀宇科技）、DeepSeek（深度求索）与 Google（Gemini）共 **6 家研发厂商 / 9 项已实测模型**（含 `flagship` 6 项、`economy` 3 项），全员首轮 Pass@1 `100%` 且 `sdcc` 编译 `100%` 通过（历史基线说明：2026-12-12 存证 `2,784 chars / 96.4%` 已单独归档至 [archive_20261212_pre_v3_report.md](../benchmarks/results/archive_20261212_pre_v3_report.md)）；脱敏结果与轨迹见 [benchmark_report.md](../benchmarks/results/benchmark_report.md)、[benchmark_summary.json](../benchmarks/results/benchmark_summary.json) 及 `benchmarks/results/traces/*_trace.json`。另设 **路径 B** 编程宿主独立留证（截至 2026-12-30，9 款宿主模型独立子目录闭卷留证、全员首轮 0 返工 + `sdcc` 编译通过，详见 [README.md 路径 B 实测表](../README.md#路径-b2026-12-25-v3-强门禁同口径多宿主闭卷实测表独立记账不计入路径-a)），与路径 A 严格分账、绝不混算。

## 五、原包、原理图与 PCB 图面验收

执行 `python -m unittest discover -s tests -p "test_sch_render.py" -v`，验收 25 项原理图 SVG 离线合成测试。覆盖多页共享库、选板、归档解包、原点与朝向、图元和退化轮廓、引脚与节点、图框和疑点裁剪、异常坐标、XML 与链接防护，以及 CLI、MCP 和工作台会话。

用 `python -m pinbridge_eda sch-view examples/01_normal_stm32_board --out-dir outputs/sch --json` 检查总览。首页路径应与 `sheets[0].overview_svg` 一致。无疑点时 `crops` 为空，`visual_review_executed` 为 `false`。缺少图页时 `sheet_count` 为 0，`visual_review_status` 为 `skipped`。

执行 `python -m unittest discover -s tests -p "test_review_pack.py" -v`，验收 16 项一键双图审板包与细节清扫测试（覆盖完整原理图+PCB 导出及 SHA-256 清单、多页重叠/越界裁剪、无 PCB/无主控/无图降级、递归脱敏零本机路径、链接与原工程写保护、CLI 参数退出码、`.epro2` 直读、MCP `sch_view_dir: null` 兼容、展台多层目录创建与 `.gitattributes` 行尾规则）。

原理图图面另用 `python -m unittest discover -s tests -p "test_sch_layout_rules.py" -v` 验收。`sch_layout_rules.py` 的 35 项回归包括以下场景。

- `SCH_SYMBOL_OVERLAP` 命中合成页中距离 5.39 的异网端口。同网端口、同位号多单元和不同图页互不干扰。
- `SCH_LABEL_OVERLAP` 结合 `rotation`/`align`/可选 `fontSize` 与 `yAxisDirection` 估算保守文字展开矩形（字高严格 `< 10` 保护同列纵排引脚），命中锚点过近、同行横排 `dx=10, dy=0` 文字矩形互叠（`≥3` 连环压字合并为 `label_cluster`）、竖排 90°/270° 叠字及压穿器件核心本体；完全重合的同网单点、隐藏属性与引脚端点朝外侧背离展开均豁免。
- `SCH_OUT_OF_FRAME` 在宽高被改为 1675 × 865 的 A4 模板上仍按 1170 × 825 检查。每个越界页汇总一条，缺少显式图框时跳过。
- `SCH_IN_TITLE_BLOCK` 按页汇总标题栏内的器件和电源、地端口。贴边、紧贴外侧、整页外框和无效矩形不触发。四项同页时分开统计。
- 样例 01–06（含 03 的 v1、v2）四项均 0 告警。合成故障只进入 P1 时，返工单保留图页及修复建议，`ready_for_firmware` 仍为真。工作台分别定位冲突中点、首个越界对象和首个侵入标题栏的对象。

2D PCB 检查用 200 mil 空间网格筛选候选对，再用分离轴定理（SAT）精确判定 45° 等非正交旋转焊盘的碰撞。历史测试中，含 600 个器件的合成板单次检查耗时 `11.18 ms`。当前精度与性能实证：47 页参考板离线扫描 0 崩溃，改进板框拼接与稀疏封装凸包判断后器件本体疑似重叠误报由 `78 → 12`（直降 `84.6%`，该比例仅适用于本次对照，剩余 12 条仍须原厂 DRC 终审）；合成 `500–5,000` 器件大板 2D PCB 检查耗时 `0.36s–3.67s`（实测 `0.3563s / 0.7613s / 1.7325s / 3.6651s`，对数拟合斜率 `1.022` 近线性扩展）。

只读差异探针以 `lceda-pro 4.1.128` 的 **16 条帮助记录（含 15 条命令/子命令与 `--mcp` 全局选项帮助，全局选项共 3 个：`--help`、`--search`、`--mcp`）** 为历史基准。`pinbridge-probe --snapshot-cli` 采集帮助快照，`pinbridge-probe --diff-snapshot OLD` 对比当前 CLI，追加 `--new-snapshot NEW` 可离线对比两份快照。探针不预设通信协议。

CLI 与 Web 双入口已验证 `.epro2` / `.epru` 原包直读、Zip Slip 路径穿越防护与异常处理。加密包返回 `EPRO2_ENCRYPTED`，损坏包返回 `EPRO2_CORRUPTED`，旧版 V2 `.epro` 返回 `LEGACY_EPRO_UNSUPPORTED`，旧版 V2 本地单文件 `.eprj2` 返回 `LEGACY_EPRJ2_UNSUPPORTED`（CLI / MCP / Web 三端透出导出 `.epro2` 指引）。

`pcb-view` 离线渲染 PCB 2D SVG 实图，按坐标初筛同面重叠、丝印压焊盘与同面丝印文字互叠（`PCB_SILKSCREEN_OVERLAP`）。Web 工作台可查看整板与局部异常裁剪图。模型支持看图但本轮未执行 AI 实图复核时显示 `info` 横幅，不支持或能力未知时显示 `warn`。生成 SVG 不代表 AI 已视觉复核，几何初筛后仍需原生 DRC 与人工图面复核。

```powershell
$env:PYTHONPATH = "src"
python -m pinbridge_eda pcb-view examples/04_pcb_layout_demo --out-dir outputs/pcb_demo --json
```

`04_pcb_layout_demo` 为纯手写 MIT 轻量合成样本（非嘉立创客户端原生导出），专用于验证离线 2D SVG 渲染与排版体检规则：应生成整板图、两张原布局局部图（R2/C3 疑似重叠、R3 丝印压焊盘）和一张独立间距局部图 `crop_deep_1_clearance.svg`。仅作合成演示，禁止打样或上电；真实客户端打开与复杂多层板验证请见上文 `rev3-4layer` 与 `pix-esp32-p4`。


## chunked 离线回归与真机边界

工作台支持 HTTP/1.1 chunked 请求体，优先于 Content-Length，校验分块格式和 2MB 上限。面板对在线服务的 400/422 业务错误保持已连接并展示原因。离线用例覆盖多块中文、扩展、trailer、超限及损坏报文。当前为本地测试 UUID；新版 chunked 真机闭环待用户重启工作台后手工复测，离线回归不等于真机验收。

## 可选线宽与目标编译检查

`pcb-view` 和 `analyze --pcb-view-dir outputs/pcb` 支持 `--min-power-mil`（默认 8）和 `--min-signal-mil`（默认关闭），范围均为 0.5–100 mil。启用信号检查后，`PCB_SIGNAL_TRACE_THIN` 按网络和板面汇总为 P1，定位最窄段。MCP 和 Web 使用同名下划线参数。

`verify --target-compile` 按 `--hal` 或主控型号选工具链，优先编译 `--hal-source`，否则编译 `--source`。单独查看 `target_compile.status`。缺工具链或 SDK 头文件不阻断宿主校验，编译错误会阻断。目标对象编译通过仍需核对芯片配置、链接和实板行为。
