# PinBridge-EDA · Agent / Harness 极简速查表（AGENTS.md）

> **路径 A · 标准按量 API 横向评测** 仅允许使用具备相应授权的按量 API。严禁使用 Token Plan / Coding Plan、个人订阅凭据或订阅专属端点执行 `bench` 或 `run_benchmark.py` 自动化跑分。
>
> **路径 B · 编程宿主交互式验证** 在授权宿主内交互完成工程任务，单独记录宿主、样例、校验结果与限制，不并入路径 A 的厂商数、Pass@1、Token 成本或排行榜。

> 兼容 Skill / CLI 的本地 Agent（`dsh`、WorkBuddy、Antigravity、Codex、Claude Code 等）请**先只读本文件与 [SKILL.md](skills/pinbridge-eda/SKILL.md)**，严格通过黑盒 CLI 工作，**禁止先读或递归扫描无关源码**。

## 1. 零依赖部署 & 跨目录黑盒调用
- **环境要求** Python 3.10+。
- **免 `pip install`（支持 ZIP 解压兜底）**：若本机未克隆，执行 `git clone --depth 1 https://github.com/yuki-z1/pinbridge-eda.git`；网络受限时也允许通过仓库 ZIP 解压后直接以 `PYTHONPATH="<解压目录>/src"` 加载运行（全程零第三方依赖，严禁 `pip install`）。
- **只看白名单**：`AGENTS.md`、`skills/pinbridge-eda/SKILL.md`、CLI 输出与用户指定 `.eprj3` 目录或 `.epro2`/`.epru` 文件。
- **严禁打开阅读/搜索/修改（黑名单）**：`src/`、`tests/`、`benchmarks/`、`docs/`、`setup_tools/`（黑名单仅限制人工/Agent 翻读、搜索或修改内部源码正文，不影响通过 `PYTHONPATH` 正常调用 CLI）；严禁写入用户原始工程目录（产物统一写至用户指定输出目录或 `outputs/`）。
- **Windows PowerShell**：`$env:PYTHONPATH = "<仓库路径>\src"; python -m pinbridge_eda "<子命令>" ...`
- **Linux / macOS**：`PYTHONPATH="<仓库路径>/src" python3 -m pinbridge_eda "<子命令>" ...`
- **标准 MCP 接入**：亦可通过 `python -m pinbridge_eda mcp` 以零依赖标准 stdio MCP Server（JSON-RPC 2.0，支持 NDJSON 与 `Content-Length` 双帧，含 6 个工具与 3 个内置 Prompt）直接接入任意兼容 MCP 的客户端。
- **离线一键体检**：首次环境自检可运行零弹窗离线命令 `python -m pinbridge_eda doctor --json`（仅检查可选工具链与 MCP stdio 能力，不拉起 `lceda-pro` 客户端）。
- `probe --json` 退出码 `1` 且 `offline_ready: true` 表示可选客户端缺失或在线探测超时/未通过。结合 `cli_path`、`doctor`、`sch_netlist_api` 判断，离线核心链路仍可用。
- `analyze` 退出码 `2` 仅当 `code == "MULTI_PROJECT_PARENT_DIR"` 时进入多工程发现分流，读取 `discovered_projects` 与可选的 `suggested_diff_pairs`。

### 聊天式选型引导速查（画板前分流）

优先在原宿主对话中选型或查板，网页工作台仅为可选入口。按 [SKILL.md](skills/pinbridge-eda/SKILL.md) 的「聊天式人机选型引导协议（画板前决策与分流）」执行。只收到仓库链接时先问用户想做哪一类，意图明确就直接分流。

- **模糊课设 / 开放需求**：给 3 个不同方向，各说清演示效果、难度、好处和卡点。可换一批或自定，等用户选定再推进，禁止抢先画图或写板级代码。
- **已有明确约束**：沿用器材和期限，只问会改变方案的关键问题，如具体板型和老师的硬性要求。
- **已有工程查板**：跳过选型，直接按第 3、4 节用黑盒 CLI 只读 `analyze`，按需核对门禁。缺工程只索取必要材料。

**四条选型纪律**

1. 每轮只做一个有实际后果的决定。用选择卡或编号比较 2～3 项，讲清推荐理由、缺点、成本或调试量及适用条件。
2. “你看着做”可给推荐组合，方向与关键取舍仍由用户确认。沿用已定项，改功能、预算或器件前说明影响并重新确认。
3. 锁定型号前核对原厂手册、封装、接口资源和供应。价格与库存注明渠道、数量口径、日期，缺资料标「候选，待核实」。
4. 「选择摘要」列出已确认要求、仍待决定项、允许替代的范围和如何验证。回改时仅重检受影响的下游选择。

确认后的摘要用于锁定需求。有工程后用 `req-init` 生成草案，按摘要人工确认 `requirements.json` 基线，供 `agent-gate` 与后续验收核对。仍须遵守读写边界、缺件先询后装和设计改板的 S0–S5 门禁。草稿交付 ≠ 上电放行。

详见 [SKILL.md](skills/pinbridge-eda/SKILL.md) 的「从选择摘要到 `requirements.json` 与 `agent-gate` 最小完整示例」，锁定基线后不可仅凭 `--compact` / `--review` 精简快照放行，获批变更须用 `change_log` 的 `target_id` 和 `affected_ids` 精确覆盖全部实际变更。

## 2. 永久工程铁律（严谨、怀疑、精确）
1. **严禁用软件 Mock 思维糊弄硬件**：涉及真实芯片型号、封装脚号、电气电平或最小系统时，必须核对真实数据手册，严禁编造简化假脚号；报告中的器件数量、引脚号与结论必须与工具实测严格一致。
2. **不盲信工具 0 报错（双层职责）**：CLI 0 报错仅证明“与当前图纸网表一致”，不代表物理/电气安全正确。写 `board_pins.h` 草稿必须 100% 忠实于图纸网表，但在审查结论中必须主动质疑脚号真伪（如 `PIN_COUNT_MISMATCH`）、电平容限、掉电倒灌及去耦/上拉/回路完整性。
3. **条件联网核验与离线诚实声明**：具备联网能力时，主动联网核查关键主控、外设脚位、5V 耐压（FT）及高低电平门限的原厂数据手册；若处于离线环境或无法获取官方 PDF，不得阻塞主流程，但必须在报告中显式声明「未联网核验原厂数据手册，待人工确认」。
4. **严禁伪造成功状态**：编译通过 ≠ 硬件实测通过；未对接真实外设驱动的 HAL 桩函数必须返回明确未实现码（`PINBRIDGE_ERR_NOT_IMPLEMENTED`），严禁默认返回“通过”或伪造有效回包。

## 3. 一次探测与多工程父目录规则
- 起步只运行一次 `probe --json`，按第 1 节判断在线状态，同时检查 `c_compiler`。
- **缺件先询后装**：缺少 `sdcc`/`gcc`/`clang` 或 `lceda-pro` 时**严禁擅自安装或中断离线主流程**；先跑完离线体检/静态校验，再用简洁人话告知缺件与可选安装方式（如 `setup_tools\一键安装_C编译器_SDCC.bat`）。
- **`MULTI_PROJECT_PARENT_DIR` 统一规则**：仅按第 1 节的退出码与错误码组合分流——若用户已明确要求批量检查全部工程，直接按 `discovered_projects` 逐个分析；若未指明范围，则列出 `discovered_projects` 请用户选定。若返回 `suggested_diff_pairs`，可直接提示或调用 `diff`（纯看差异可用 `--report-only`）。

## 4. 四步闭环与「草稿交付 vs 上电放行」边界

跨轮复查用 `python -m pinbridge_eda convergence v1 v2 --label 初版 --label 复查 --out outputs/revisions --json`。按输入顺序提供至少两份工程或分析 JSON，输出 JSON、Markdown 和 SVG。离线签核报告用 `python -m pinbridge_eda report project --out outputs/signoff.html --json`，输出必须在原工程外。工作台按工程保留最近 12 次会话体检。收敛与签核报告都不代表通电放行。

按需检查 PCB 重叠、丝印或局部图时运行 `python -m pinbridge_eda pcb-view "<工程路径>" --out-dir outputs/pcb_demo --json`。`pcb-view` 离线渲染 PCB 2D SVG 实图，按坐标初筛同面重叠、丝印压焊盘与同面丝印文字互叠。Web 工作台可查看整板与局部异常裁剪图。模型支持看图但本轮未执行 AI 实图复核时显示 `info` 横幅，不支持或能力未知时显示 `warn`。生成 SVG 不代表 AI 已视觉复核，几何初筛后仍需原生 DRC 与人工图面复核。

离线 CLI 正常生成 `board_pins.h`、`bringup_test.c`、`report.md`。调用模型生成另含实际调用轨迹 `llm_trace.json`。Web 工作台导出按所选功能含 `verify_trace.log`。故障阻断仅出 `report.md`。PCB 图面检查输出整板及按问题裁剪的局部 SVG 与 JSON。Diff 输出 `diff_report.md` 与可选 `board_pins.patch`。

1. **三档按需取数**：写代码用 `analyze "<工程路径>" --compact --json`（~7 KB）；查电源链/稳压器/保险丝/关键器件首选 `analyze "<工程路径>" --review --json`（~10–25 KB，含 `power_summary`、`key_components`、`power_on_review`，剔除庞大坐标与导线）；仅需全量图元坐标时用完整 `analyze "<工程路径>" --json`。
2. **异常分级处置与草稿/通电解耦边界**：
   - `is_orphan_index=true` / `status="incomplete"`（或加密/损坏 `.epro2` 返回 `EPRO2_ENCRYPTED` / `EPRO2_CORRUPTED`）：停手并请用户补全含 `sch/` 的完整工程文件夹或导出无密码 `.epro2`。
   - 存在 `parse_warnings` 或 `severity=="error"`（如 `NET_CASE_MISMATCH`、`DUPLICATE_DESIGNATOR`）：禁止写代码，只输出人话定位与修复建议。
   - 工具返回 **`0 error`**（即使含 `I2C_MISSING_PULLUP`/`PIN_COUNT_MISMATCH`/`PCB_NET_MISMATCH` 等 `warning` 或无原生 DRC）：**仍默认交付 `board_pins.h` 与 `bringup_test.c` 草稿并跑 `verify`**；同时必须读取 `power_on_review`（`status="manual_review_required"`），醒目标明“草稿可生成 ≠ 硬件可安全通电”，严禁将工具 0 报错或 `verify ok: true` 误判为打样/通电放行。含 `.epcb2` 时关注 `pcb_consistency`；`diff` 关注 `FOOTPRINT_LCSC_MISMATCH`。
   - `mcu=null`（纯无源/电源板）：保留网表与 BOM 体检并跳过固件生成，提示冷门主控可用 `--mcu "<位号>"`。
3. **编写固件（禁偷懒与禁伪报通过）**：依据真实极性与总线写入 `board_pins.h`（带 `/* @pinbridge pin=<num> net=<net> */`，100% 覆盖非 `POWER` 信号脚，不给 `POWER` 脚写 `@pinbridge`；**严格分离封装物理脚号 `*_NUM` / `*_PACKAGE_PIN` 与 MCU GPIO 位掩码 `*_GPIO_PORT` / `*_GPIO_BIT` / `*_GPIO_MASK`**）与严格 ANSI C / `sdcc` 兼容的 `bringup_test.c`：
   - **`software_gpio: false` 专用硬件脚**（`NRST`/`RESET`、`BOOT0`、电源/地、晶振、SWD 调试口及 **USB 差分脚 `USB_DM`/`USB_DP`/`PA11`/`PA12`**，以 `analyze` 返回的 `software_gpio` 为准）**仅在 `board_pins.h` 声明锚点，严禁在 `bringup_test.c` 生成 GPIO 掩码宏或调用任何 GPIO 操作**。
   - LED/按键自检采用 `MANUAL_CHECK` 语义（绝不伪报自动 `PASS`）；默认未对接驱动的 HAL 桩必须返回 `PINBRIDGE_ERR_NOT_IMPLEMENTED`（仅显式开启 `PINBRIDGE_SIMULATION_ONLY` 才可模拟并标注 `SIMULATION`）。
4. **强制双安检**：运行 `verify "<工程路径>" --header ... --source ... --json`（同时核对 `*_NUM` / `*_PACKAGE_PIN` 及 `10u` 无符号后缀）。交付草稿前，`verify --json` 必须同时满足 `ok == true`、`verification.signal_coverage == 1.0`、`verification.errors == []`、`syntax_check.errors == []`，且 `verification_level` 为 `"compiled"` 或 `"static_only"`。如实报告级别，前者表示本机 C 编译器校验通过，后者仅静态检查，不计入真实编译通过统计。`"failed"` 禁止交付。

**向上游画板工具反馈问题**时可用 `analyze "<工程路径>" --repair-brief` 获取脱敏 Markdown。加 `--json` 后读取顶层 `repair_brief`，加 `--pcb-view-dir outputs/pcb_review` 可纳入 PCB 初筛。MCP `pinbridge_analyze` 的 `include_repair_brief` 默认关闭，工作台可点「复制画板返工单」。只分享返工单，避免发送含本机路径的全量分析结果。先修 P0，P1 交由设计者或上游画板 Agent 判断，改后复跑体检。`ready_for_firmware` 不代表通电放行。

### 宿主工作流速查

Core（确定性裁判）执行离线规则。Agent 中间层由 `src/pinbridge_eda/agent_workflow.py` 和宿主 Skill 组成。按 S0 隔离、S1 验料、S2 原理图、S3 布局、S4 布线、S5 签核执行。用 `pinbridge agent-gate board --stage S2_SCH --run-dir outputs/run --native-report outputs/erc.json --json` 留证，后续各轮沿用同一工程外目录。

退出码 0 才能推进，1 读本轮决策，2 修正参数或输出路径。原生非空错误数组阻断，未知结构要求补证，删除器件导致的清零暂停复核。禁止宿主自写原生解析器。直读 `workflow_state.json` 与 `workflow_report.md`，单列 SKIPPED 与已接受 P1。门禁不授予通电许可。

## 5. 按需高级功能（非默认）
- 常规任务**严禁主动调用** `generate --provider` 或生成「上电前安全核查 / 外设驱动模板 / BOM 优化与替代建议」；仅用户点名需要时按需生成，且开头固定附注：`> 结果仅供参考，通电与打样前请人工复核。`

---

## 6. 本仓库开发维护基线（Antigravity 与 Codex 共用）

> 本节仅适用于维护、开发或测试本仓库源码时（第 1–5 节黑盒规则仍适用于使用 PinBridge-EDA 分析外部 EDA 工程的常规场景）。

### 6.1 Python 运行环境与标准测试命令
- **Python 运行环境**：零第三方依赖（见 [pyproject.toml](pyproject.toml)，`dependencies = []`、`requires-python >= 3.10`）；测试统一使用标准库 `unittest`（未依赖 `pytest`），直接通过 `python`（Linux/macOS 可用 `python3`）配合 `PYTHONPATH` 运行。
- 在主仓库或 Worktree 根目录执行**全量单测**。当前 47 个模块共 1091 项单测，验收要求 **`1091/1091`**。Pages 展台构建时从 README 速览表读取全量回归计数。Windows 便携包测试需要 PowerShell 允许调用 `Parser.ParseFile`。
  ```powershell
  $env:PYTHONPATH = "$PWD\src"
  python -m unittest discover -s tests -p "test_*.py" -v
  ```
- **公开样例基线**：仓库内置 **6 套公开样例**（01–03 进入 Benchmark 离线基线，04 演示 PCB 2D 渲染与排版初筛，05/06 验证跨芯片 CH32V203 与 ESP32 L4 约束及 HAL 输出保护）。
- **定向回归测试**（因 `tests/` 目录无 `__init__.py`，统一通过 `discover -s tests -p "<文件名>"` 运行）：
  - 宿主门禁 `test_agent_workflow.py`（53 项）、`test_cli.py`（28 项）、`test_evidence_and_coverage.py`（证据与解析覆盖率 10 项）、`test_requirements_guard.py`（需求清单守卫 22 项）、`test_web_gate_supervision.py`（需求与监督 9 项）、`test_fault_case_registry.py`（CASE-001 至 CASE-013 永久故障回归 13 项）。
  - 公开样例与 Benchmark 回归：`python -m unittest discover -s tests -p "test_examples_and_benchmark.py" -v`
  - CLI 参数与输出契约回归：`python -m unittest discover -s tests -p "test_cli.py" -v`
  - 画板返工单三端与链接保护用 `python -m unittest discover -s tests -p "test_repair_brief.py" -v`（33 项），打包契约与桥接壳用 `test_packaging_and_bridge_shell.py`（6 项）。
  - 扩展广场用 `python -m unittest discover -s tests -p "test_extension_package.py" -v`（46 项），覆盖扩展清单、512×512 图标、菜单导出、`createEasyEdaHostAdapter` 官方公开 API 适配、`/iframe/index.html` 零 CDN 面板、回环限制、高亮回退、原生 DRC 降级和 12 项白名单离线打包。
  - 晶体管低侧与高侧驱动用 `python -m unittest discover -s tests -p "test_polarity_lowside_drive.py" -v`（14 项），覆盖互补对管描述、控制脚识别、端接冲突、LED 回归与 STC51 HAL 关断电平。
  - 目标交叉编译用 `test_target_compile.py`（9 项离线模拟），CLI 与 MCP 分别为 28 项和 9 项。
  - PCB 深度体检与返工单分级用 `python -m unittest discover -s tests -p "test_pcb_deep_rules.py" -v`（89 项）。
  - 原理图图面用 `python -m unittest discover -s tests -p "test_sch_layout_rules.py" -v`（35 项），覆盖图框解析、标题栏守卫、网络标签保守文字展开矩形互叠/压器件与连环团簇合并、外侧背离放行与竖排旋转、距离阈值、6 套公开样例、返工单与工作台定位。
  - 原理图 SVG 用 `python -m unittest discover -s tests -p "test_sch_render.py" -v`（25 项），覆盖图元与变换、多页与归档、疑点裁剪、安全守卫和三端契约。
  - 一键多模态双图审板包用 `python -m unittest discover -s tests -p "test_review_pack.py" -v`（16 项），覆盖导出清单 SHA-256、脱敏、写保护、CLI、MCP `sch_view_dir: null` 与 Pages 多层目录创建。
  - PCB 布局检查与 SVG 渲染回归：`python -m unittest discover -s tests -p "test_pcb_layout.py" -v`
  - 工作台前端结构回归用 `python -m unittest discover -s tests -p "test_web_frontend_structure.py" -v`（8 项），覆盖脚本加载、DOM 钩子、命名空间、语法和打包。
  - 网页工作台接口回归：`python -m unittest discover -s tests -p "test_web_server.py" -v`
  - 主控引脚连接预演用 `python -m unittest discover -s tests -p "test_pinout_preview.py" -v`，展台用 `python -m unittest discover -s tests -p "test_pages_demo.py" -v`（32 项），真实开源大板离线合成回归用 `python -m unittest discover -s tests -p "test_real_board_regressions.py" -v`（对应脱敏实测账本见 `docs/open_hardware_validation.md`）。

### 6.2 核心模块职责地图
- **工程解析器**：
  - `src/pinbridge_eda/eprj3_parser.py`：`.eprj3` 工程与 `.esch2` / `.epcb2` / `.epan2` V3/V4 日志解析、多板/多页与模板合并
  - `src/pinbridge_eda/epro2_loader.py`：`.epro2` / `.epru` 压缩包安全解包与格式校验，以及旧版 `.epro`（`LEGACY_EPRO_UNSUPPORTED`）与 `.eprj2`（`LEGACY_EPRJ2_UNSUPPORTED`）明确拦截引导
- **拓扑、固件、校验与桥接**：
  - `topology/interface_rules.py` 初筛 Type-C 端接、I²C 上拉、晶振负载、稳压器去耦，返工单均归 P1。主链路去除旧规则已报的网络与位号，保留 CC 短接或共用风险。
  - `src/pinbridge_eda/repair_brief.py` 汇总工程健康、解析告警、原理图诊断、L4 及可选 PCB 检查，输出脱敏 P0/P1 清单。使用压缩前的原始引脚数据，不修改输入。
  - `src/pinbridge_eda/sch_layout_rules.py` 供诊断与工作台共用。4 项原理图图面检查分别为同页符号重叠 `SCH_SYMBOL_OVERLAP`、网络标签互叠或压器件本体 `SCH_LABEL_OVERLAP`、越出显式图框 `SCH_OUT_OF_FRAME` 和侵入标题栏 `SCH_IN_TITLE_BLOCK`。无图框时只检查重叠与标签。四项均为 warning，返工单归 P1，不改变固件门禁。
  - `src/pinbridge_eda/sch_render.py` 离线生成每页总览和疑点局部 SVG。用 `sch-view "<工程路径>" --out-dir outputs/sch --json`，或在 `analyze` 中追加 `--sch-view-dir outputs/sch`。MCP 复用 `pinbridge_analyze` 的 `sch_view_dir` 参数，工作台「图面体检 → 原理图」已接入 `sch_view` 多页切换、50%–300% 缩放、视觉提示横幅与局部裁剪图（`crop_image_url` 优先、无图回退 `crop_region`）。生成 SVG 后仍需人工复核。
  - `src/pinbridge_eda/review_pack.py` 提供 `pinbridge review-pack` 一键导出脱敏双图审板包（`compact.json`、`repair_brief.md`/`.json`、`sch/`、`pcb/`、`pinout_preview.svg`、`REVIEW_PROMPT.md` 与含 SHA-256 的 `manifest.json`），零本机绝对路径并隔离原工程写入。
  - `src/pinbridge_eda/topology_engine.py`（兼容门面）与 `src/pinbridge_eda/topology/`（Wave 1 模块化子包：`netlist_builder.py` / `signal_rules.py` / `mcu_classifier.py` / `polarity_analyzer.py` / `diagnostics_rules.py` / `project_analysis.py`）：原理图网表拓扑恢复、MCU 引脚角色识别、假连接与通电前体检（`analyze_project`）
  - `src/pinbridge_eda/firmware_gen.py`（兼容门面）与 `src/pinbridge_eda/firmware/`（Wave 2 模块化子包：`storage_and_gate.py` / `topology_plan.py` / `renderers.py` / `pipeline.py` / `_facade_deps.py`）：`board_pins.h` / `bringup_test.c` / `report.md` 生成、7 行分项验证矩阵与人话 DRC 转译
  - `src/pinbridge_eda/hal_adapters.py`：独立 HAL 适配层（5 套后端：`generic` / `stm32` / `stc51` / `esp32` / `ch32`，含端口时钟使能、ESP-IDF v5 `i2c_master.h` 条件编译、`Makefile.ch32.example`、`Makefile.stm32.example`、`CMakeLists.txt.esp32.example`、I2C 探测绑定与 `.new` 防覆盖保护）
  - `src/pinbridge_eda/l4_pin_constraints.py`：L4 确定性硬件引脚约束初筛（**25 个具名家族**声明式规则表：经典 ESP32 / S2 / S3 / C3 / C6 / H2 / P4、STM32 通用 / G0 / F1 / F4 / H7、GD32F30x / F4xx、AT32F4xx、TI MSPM0、CH32V 通用 / V00x / V103 / V30x、STC89 / 8051、STC8H / G / A、STC12 / 15 与 STC32G、ATmega328、RP2040 / 2350、nRF52，外加 `generic_pin_name_only` 回退）
  - `src/pinbridge_eda/mcp_server.py`：零依赖标准 stdio MCP Server（JSON-RPC 2.0，兼容 NDJSON 与 `Content-Length` 双帧，6 工具 + 3 Prompt + 原工程只读隔离守卫）
  - `src/pinbridge_eda/pin_overrides.py`：工程外五元组引脚确认持久化（改版变化自动失效重提示）
  - `src/pinbridge_eda/pinout_preview.py` 从已连接的非电源脚、极性、同网器件和 L4 / 原理图诊断生成逐脚说明及 SVG。工作台 `/api/analyze` 的 `pinout_preview` 应用有效确认记录并保留原始 `analysis`，展台复用样例 01、06。SVG 禁用 ID、脚本和外部引用。逻辑连接预演不替代人工上电核验。
  - `src/pinbridge_eda/verifier.py`：`@pinbridge` 网表一致性门禁与宿主 C 编译器/静态语法校验
  - `src/pinbridge_eda/diff_engine.py`：V1/V2 工程语义 Diff 与补丁生成
  - `src/pinbridge_eda/eda_bridge.py` & `src/pinbridge_eda/cli_probe.py`：`lceda-pro` CLI 探测、会话与画布高亮
  - `src/pinbridge_eda/llm_client.py`：多厂商 OpenAI 兼容客户端、视觉能力判断与自修复闭环
- **PCB 渲染与布局检查**：
  - `src/pinbridge_eda/pcb_connectivity.py`：纯标准库同网铜皮连通性检查（`_Grid` + 并查集 + 多环铺铜孤岛/内孔与热焊盘辐条）与 Prim 最小生成树（MST）飞线计算（规则 6：`PCB_UNROUTED_NET`，P0）。
  - `src/pinbridge_eda/pcb_deep_rules.py` 在 `deep_check` 默认独立报告 **8 项**深度体检：异网间距（支持 `clearance_mil` 参数化，默认 `4.5 mil`，P0）、同网断路飞线（P0）、钻孔与焊环红线 `PCB_DRILL_RING_RISK`（破环 P0、小孔/窄焊环 P1，跳过 NPTH 与 `SLOT` 槽孔对齐假破环）、显式 NPTH 孔边铜距（P0/P1）、板边距离与电源线宽（P1），以及传入原理图分析后加查的主控去耦与晶振距离（P1）。CLI（`--clearance-mil`）、MCP（`clearance_mil`）与 Web（`/api/analyze`、`/api/layout-check`、`/api/pcb/view`）均已透传。样例 04 加入 PCB 后返工单为 `blocked`（P0 1 项、P1 2 项）。
  - `src/pinbridge_eda/pcb_layout.py`：mil 几何解析（`extract_pcb_layout`）、同面重叠/丝印压焊盘/同面丝印文字互叠检测（`check_pcb_layout`）、离线 2D SVG 总览与局部裁剪渲染（`render_pcb_views`、`inspect_and_render_pcb_layout`）
- **CLI 入口与工作台**：
  - `evidence.py` 负责工程指纹与证据核对，`requirements.py` 负责需求基线与功能保持检查。解析器通过 `parse_coverage` 分列主记录与已知忽略元数据。
  - `agent_workflow.py` 负责 `agent-gate` 五态归并、功能退化暂停、预算与震荡熔断、P1 留痕。离线定向回归用 `python -m unittest discover -s tests -p "test_agent_workflow.py"`。
  - `src/pinbridge_eda/cli.py` & `src/pinbridge_eda/__main__.py` 提供统一子命令入口（`agent-gate` / `check-evidence` / `req-init` / `doctor` / `probe` / `pcb-view` / `sch-view` / `review-pack` / `convergence` / `report` / `analyze` / `generate` / `verify` / `diff` / `highlight` / `bench` / `web` / `mcp`）
  - `src/pinbridge_eda/web/`：`server.py`、`service.py`（兼容门面）、`services/`（Wave 1 模块化工作台服务子包：`environment.py` / `models_store.py` / `analysis_pcb.py` / `firmware_pipeline.py` / `export_diff_bridge.py` / `_facade_deps.py`）、`storage.py` 及 `static/` 零依赖本地网页工作台
  - 工作台前端零构建，共 10 个脚本模块，`web/static/` 下的经典脚本平铺存放，每个文件少于 1,000 行。`index.html` 依次加载 `app_core.js`、`app_svg.js`、`app_check.js`、`app_code.js`、`app_diff_layout.js`、`app_models.js`、`app_actions.js`、`app_report.js`、`app_gate.js` 和启动入口 `app.js`。各脚本用独立 IIFE 封装，通过 `window.PinBridgeUI`（`PB`）共享状态和函数。
- **轻量化交付外壳**：
  - `python scripts/build_pages_demo.py` 从公开样例与脱敏账本重建零 CDN 展台 `site/index.html`（UTF-8、LF）。7 个标签页（含方案设计和 Agent Gate）内可切换复制 02/04 返工单，查看 8 项 PCB 深度体检、4 项原理图图面检查和 16 块宽松许可开源大板的 17 行实测表。
  - `packaging/`：Windows 免安装便携包构建脚本（基于官方 Python Embeddable Package，含 `PinBridge_Workbench.bat`、`pinbridge-mcp.bat`、`smoke_test_portable.ps1` 与 `SHA256SUMS.txt`）
  - [嘉立创扩展广场 · PinBridge-EDA](https://jlc-ext.com/item/eda_wlpvltbk/pinbridge-eda-bridge)。`extensions/easyeda-pro/` 保留独立 ES Module 桥接与 MCP 模板。扩展包由 `extension.json`、`dist/index.js`、`iframe/index.html`、`images/`（512×512 PNG 与 SVG）、演示图片、许可与说明文档组成（共 12 项白名单）。`createEasyEdaHostAdapter` 默认按官方公开 `eda.*` API 严格探测降级，显式 `options.hostAdapter` 优先，禁止猜测私有 API。用 `python extensions/easyeda-pro/pack_eext.py --check-only --json` 离线预检，发行包用 `--out` 写到仓外，严禁提交 `.eext`。
- **报告 Schema 与契约定义位置**：
  - CLI 参数与输出字段契约：`src/pinbridge_eda/cli.py`（`build_parser`、`_cmd_*`、`_compact_analyze_payload`）
  - 原理图分析/诊断/通电审查字段结构：`src/pinbridge_eda/topology_engine.py`（`analyze_project`）
  - PCB 检查与 SVG 渲染报告结构：`src/pinbridge_eda/pcb_layout.py`（`check_pcb_layout`、`render_pcb_views`、`inspect_and_render_pcb_layout`）
  - 固件与语法校验结果结构：`src/pinbridge_eda/verifier.py`（`verify_generated_header`、`check_c_syntax`）
  - 网页工作台前后端 API 与 DOM 钩子契约：[src/pinbridge_eda/web/static/UI_CONTRACT.md](src/pinbridge_eda/web/static/UI_CONTRACT.md)
  - Agent 黑盒调用契约：[skills/pinbridge-eda/SKILL.md](skills/pinbridge-eda/SKILL.md)

### 6.3 不可随意破坏的契约与校验红线
- 严禁未经契约同步擅自重命名或删除以下接口：
  - `cli.py` 已注册子命令、位置/可选参数及可恢复退出码语义（遵循第 1 节判断条件）；
  - `analyze --compact` / `--review` / `--json`、`pcb-view --json`、`sch-view --json`、`review-pack --json`、`verify --json`、`generate --json`、`diff --json` 的顶层输出键与 `UI_CONTRACT.md` 锁定的 `/api/*` 字段及前端 `id` / `data-role`。
- 任何涉及 CLI、报告字段或网页接口的改动，合并前必须跑通 `test_cli.py`、`test_pcb_layout.py`、`test_web_server.py` 及全量 `unittest` 回归。


## chunked 离线回归与真机边界

工作台支持 HTTP/1.1 chunked 请求体，优先于 Content-Length，校验分块格式和 2MB 上限。面板对在线服务的 400/422 业务错误保持已连接并展示原因。离线用例覆盖多块中文、扩展、trailer、超限及损坏报文。当前为本地测试 UUID；新版 chunked 真机闭环待用户重启工作台后手工复测，离线回归不等于真机验收。

## 可选线宽与目标编译检查

`pcb-view` 和 `analyze --pcb-view-dir outputs/pcb` 支持 `--min-power-mil`（默认 8）和 `--min-signal-mil`（默认关闭），范围均为 0.5–100 mil。启用信号检查后，`PCB_SIGNAL_TRACE_THIN` 按网络和板面汇总为 P1，定位最窄段。MCP 和 Web 使用同名下划线参数。

`verify --target-compile` 按 `--hal` 或主控型号选工具链，优先编译 `--hal-source`，否则编译 `--source`。单独查看 `target_compile.status`。缺工具链或 SDK 头文件不阻断宿主校验，编译错误会阻断。目标对象编译通过仍需核对芯片配置、链接和实板行为。

## v0.3.1 维护与报告规则

- **孔边铜距**。第 8 项 PCB 深度体检 `PCB_NPTH_COPPER_INTRUSION` 测量走线、铜焊盘和过孔到显式 NPTH 圆孔或旋转槽孔边的最小距离。距离 `<= 0` 记 P0，正距离 `< clearance_mil` 记 P1。封装内及板级 `layerId=12` 的无网络 FILL 圆孔与闭合槽孔也纳入检查，按实例原点、镜像和旋转换算位置。无网 PTH 仍是金属化孔。检查不覆盖铺铜区域轮廓（`pours`）、独立未知 `HOLE` 图元及螺丝头、垫圈、外壳的三维干涉。
  默认间距仍为 `4.5 mil`（未放宽）。TRIO `04` 实测识别全部 9 个 NPTH 孔（4 PAD + 5 封装 `layerId=12` FILL）并命中 3 处穿孔 P0（`J1` `e55`/`e56` `VBUS`、`K2` `e11` `GND`）；TRIO `05` 识别 9 孔且 0 误报。30 入口只读校准为 `8 SKIPPED + 22 PASS + 0 HIT`，共识别 220 个 NPTH 孔（PAD 135 + 层 12 FILL 85），最小孔边铜距 `5.96 mil`。
- **检查执行状态**。`verify`、`analyze`、`repair_brief` 和 `html_report` 保留原字段，顶层新增 `check_statuses` 与 `all_requested_checks_passed`。报告顶部用五态徽章区分 `PASS / FAIL / SKIPPED / UNAVAILABLE / UNKNOWN`（通过、失败、跳过、不可用、未知）。`ok=true` 表示命令正常完成。仅当已请求的检查均执行且通过时，`all_requested_checks_passed=true`。未请求项可跳过。只要有非 `PASS` 项，就逐项说明，不能笼统写“全部检查通过”。
- **最小功能保持**。`convergence.py` 比较脱敏拓扑摘要，提示主控变更、器件位号增删（含总数不变的替换）、主控已连脚断连或改标 NC、固件有效信号数减少。端点完整保留的纯网络改名不报警。端点丢失、`KEY1↔KEY3` 映射互换、旧网名重绑定与多网合并会触发功能变化提醒，不计入 P0/P1。棒 41 的 `agent-gate` 宿主中间层随 v0.3.1 发布，默认将功能退化置为 `FUNCTIONAL_REGRESSION_HOLD`。
- **收敛复核**。`convergence` 将跳过 PCB 检查后消失的问题列入 `unverified`，不计为已解决。已执行的深检被跳过，或放宽间距、电源线宽、信号线宽阈值后原告警未按原标准复核时，即使末轮为零也不判收敛。恢复检查并按原标准或更严标准清零后可重新收敛。
- **色标与拼写**。`NET_TYPO_SUSPECT` 仅在 `_`、`-` 等分隔边界上恰有一段不同、该段两侧均为 `{R, G, B, W, Y}` 中的单字母且两网各连至少 2 脚时豁免色标变体。保留 `LED_CTRL`/`LED_CRTL`、`LED_RED`/`LED_RDE`、`LED_ON`/`LED_NO` 和单脚悬空的 `LED_R`/`LED_G` 告警。

**验证范围**。宿主机回归包含 47 个模块共 1091 项单测（验收目标 `1091/1091`）。路径 A 按量 API 实测 6 家，首轮 9/9。路径 B 的 Agent 宿主实测 9 款独立留证，不并入路径 A。内置适配模板覆盖 11 家，CLI `bench --list-providers` 列出 12 个提供方 ID。

四端零门槛交付（GitHub / PyPI / 零 CDN 在线展台 / 嘉立创扩展广场）+ Windows 免装便携包 + 演示视频。

## v0.4.0 维护与报告规则

- 把确认的决定写入 `user_decisions`，关联器件、接口与人工核验项。检查 2B 的参数和料号差异。必需证据未齐时不得放行，锁定后须使用完整工程或完整分析快照。
- 保留原锁与审批历史。每次审批只追加 `change_log`，按 `target_id` 和 `affected_ids` 逐项核对。静默替换或越界修改须暂停复核。
- 沿用原会话。默认总预算 8 轮，无进展阈值 2 轮，可另设阶段返工和补证重试上限。缺证时达到总预算或超过补证额度会升级为 `ESCALATE_TO_HUMAN`，禁止换目录重置预算。

Grok 反馈的 4 条 P1 修补涵盖以下情形。存在 `SKIPPED` 时须列明未执行项，不得宣称整板签核。工程含 PCB 但省略 `--pcb-view-dir` 时，查看 `skipped_checks` 警告。`BLOCKED_INCOMPLETE` 报告的待办与阻断理由保持一致。`native_drc` 为 `FAIL` 时，决策理由明确记录失败。

### 离线验收证据与需求核对

- 用 `req-init board --out outputs/requirements.json --json` 生成需求草案。人工确认必留器件、供电轨和接口后保留基线。人工与实物项初始为 `pending`，核实后可改为 `verified`。给 `agent-gate` 或 `convergence` 加 `--requirements outputs/requirements.json` 核对当前轮或末轮。
- CASE-013 用 `check-evidence board --report outputs/analysis.json --json` 校验旧报告，或给 `agent-gate` 加 `--evidence-report outputs/analysis.json`。指纹过期（`STALE_EVIDENCE`）需重跑检查，缺指纹需补证。紧凑报告只能核对摘要与文件数。
- `parse_coverage` 表示日志记录识别范围。请单独查看跳过行、未处理类型与未识别内嵌文档。指纹一致或覆盖率 100% 均不授予通电许可。
