# PinBridge-EDA

[![CI](https://github.com/yuki-z1/pinbridge-eda/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/yuki-z1/pinbridge-eda/actions/workflows/ci.yml)
[**免安装在线交互展台**](https://yuki-z1.github.io/pinbridge-eda/) · [B 站 v0.3.0 实机演示 · BV1Cu2KzWENK](https://www.bilibili.com/video/BV1Cu2KzWENK/) · [v0.2.0 演示留档 · BV1zkSjzpEHZ](https://www.bilibili.com/video/BV1zkSjzpEHZ/) · [嘉立创扩展广场 · PinBridge-EDA](https://jlc-ext.com/item/eda_wlpvltbk/pinbridge-eda-bridge) · [GitHub Releases](https://github.com/yuki-z1/pinbridge-eda/releases)

| 维度 | 核心指标速览 |
| :--- | :--- |
| **零依赖 MIT + 双系统 CI** | 全量回归含 47 个模块、1091 项单测，覆盖拓扑、工作台、固件、画板返工单、一键多模态双图审板包（`review-pack`）、8 项 PCB 深度体检、同面丝印文字互叠（`PCB_SILKSCREEN_OVERLAP`）、4 项原理图图面检查与离线 SVG 渲染（含工作台多页/缩放/局部裁剪预览）、主控引脚连接预演、嘉立创专业版扩展与真实大板。Pages 展台页脚同步显示全量计数。 |
| **跨芯片覆盖** | 25 个具名 MCU 家族（覆盖 STM32F1、立创梁山派 GD32、地猛星 STM32G0、天猛星 MSPM0、ESP32 全系、CH32V、STC8H/12/15/32G 等）、6 套公开样例、5 套独立 HAL 分级真编/实板存证 |
| **精度与可靠性** | 33 板网表压缩 99.66%、47 页参考板 PCB 疑似重叠误报下降 84.6%、改版 Diff 6 类分级 + 255 组红队对抗 & 10/10 变异全杀 |
| **多模型双轨实测（严格分账）** | 路径 A（6 厂商 9/9 按量 API 首轮 100% + SDCC 通过）+ 路径 B（9 款编程宿主模型独立目录闭卷留证全员首轮 0 返工 + SDCC 通过，内置适配模板覆盖 11 家，CLI 列出 12 个提供方 ID） |
| **零门槛交付** | 零 CDN 在线交互展台 + 11.3 MB Windows 免装零弹窗便携包 + 零依赖双帧 stdio MCP + `pinbridge doctor` 一键体检 |

#嘉立创EDA AI生态热身赛

> 项目仓库（个人开源参赛作品，非嘉立创 / EasyEDA 官方出品）：<https://github.com/yuki-z1/pinbridge-eda>
>
> 路径 A 在样例 01 上实测 6 家厂商，9/9 首轮通过。路径 B 的编程宿主实测单独记账。

从嘉立创EDA专业版工程恢复网表，检查连接与 PCB 布局，生成引脚头文件和板级自检草稿，并追踪硬件改版对固件的影响。

**从对话开始** · [画板前选型或已有工程查板](#直接这样告诉你的-ai-助手) · 宿主先读 [AGENTS.md](AGENTS.md)，再读 [SKILL.md](skills/pinbridge-eda/SKILL.md)。

> **路径 A · 标准按量 API 横向评测** 仅允许使用具备相应授权的按量 API。严禁使用 Token Plan / Coding Plan、个人订阅凭据或订阅专属端点执行 `bench` 或 `run_benchmark.py` 自动化跑分。
>
> **路径 B · 编程宿主交互式验证** 在授权宿主内交互完成工程任务，单独记录宿主、样例、校验结果与限制，不并入路径 A 的厂商数、Pass@1、Token 成本或排行榜。

## 立项目标 G1–G5 精简验收表

对照[立项书](docs/proposal.md)和[验收矩阵](docs/acceptance_matrix.md)。在线联动与模型评测沿用存档，离线回归可独立复现。

| 目标 | 实现载体 | 验收结果 | 复现命令或文档 |
| --- | --- | --- | --- |
| G1 · V3/V4 工程解析与容错 | 工程解析器、文档合并与删除规则 | 损坏记录可定位，孤立索引有补件提示 | `python -m unittest discover -s tests -p test_eprj3_parser.py` |
| G2 · 真实网表、假连接与中文 DRC | `analyze`、编辑器桥接、接口审计 | 样例 02 定位标签大小写与重复位号，在线网表及 DRC 有存证 | [客户端记录](docs/cli_verification.json)及下表 02 |
| G3 · 引脚与自检代码 | `generate`、`verify` | 01 覆盖 14/14 信号脚，02 阻断生成。编译级别见 `verification_level` | 下方「方式三」的生成与校验命令 |
| G4 · 改版差异与编辑器高亮 | `diff`、固件补丁、画布定位 | 03 检出高危换脚和料号失配，过滤纯位移 | 下表 03 与[联动记录](docs/cli_verification.json) |
| G5 · 多厂商评测与 CLI、Skill 交付 | [评测报告](benchmarks/results/benchmark_report.md)、[Skill](skills/pinbridge-eda/SKILL.md) | 路径 A 为 6 家厂商、9/9 首轮通过。路径 B 的 9 款宿主模型单列，11 家指内置适配模板覆盖范围 | [验收范围与证据](docs/acceptance_matrix.md) |

## Core 与宿主 Agent 工作流 · `agent-gate`

Core 是确定性裁判，负责网表、引脚约束、PCB、返工单、功能保持和固件校验。Agent 中间层由 `agent_workflow.py` 与[宿主 Skill](skills/pinbridge-eda/SKILL.md) 组成。宿主操作编辑器，Python 解析原生回包、判定是否继续并写入证据。无需模型密钥。

```sh
pinbridge agent-gate examples/01_normal_stm32_board --run-dir outputs/run01 --stage S2_SCH --json
```

输入可换成分析 JSON 或工程包。每个任务使用独立的工程外目录，后续轮次沿用该目录。按 `S2_SCH`、`S3_LAYOUT`、`S4_PCB`、`S5_FINAL` 推进。示例未请求原生检查，实际双检需追加 `--native-report` 指向当轮原始 JSON。通过 `--profile` 配置板规、必查项与预算，固件双检传 `--header` 和 `--source`。

退出码 0 对应 `READY_FOR_NEXT_STAGE`，1 表示已留证但须处置，2 表示输入或写入错误。原生错误数组触发 P0，畸形回包阻断，删器件清零要求人工复核。经设计者确认后可用 `--accept-p1 "风险ID:理由"`。从 `round_XX_gate.json`、`workflow_state.json` 与 `workflow_report.md` 查阅决策、未请求项及历史接受理由。推进阶段不代表可以通电。

用完整工程生成需求草案，人工确认后保留基线。复核旧报告时，先对照当前工程检查指纹。下例中 `board` 是工程路径，`outputs/analysis.json` 是待核对的报告。

```sh
pinbridge req-init board --out outputs/requirements.json --json
pinbridge check-evidence board --report outputs/analysis.json --json
pinbridge agent-gate board --stage S2_SCH --run-dir outputs/run --requirements outputs/requirements.json --evidence-report outputs/analysis.json --json
```

## 项目定位、明确不做与后续路线图

1. **分工**。Core 是确定性离线裁判，Agent Gate 执行阶段门禁并维护证据账本。上游 AI 与编程宿主操作编辑器和修订设计，用户负责最终工程签核。
2. **优先本地查板**。无需配置 API，免 Key、零第三方依赖即可离线完成解析、双图体检、返工单、HTML 签核报告、收敛与双安检。模型调用按需启用。
3. **后续路线图**。持续改善陌生用户首次开箱体验。计划开展三组同题对照实验，A 组用裸模型，B 组仅做静态体检、不设门禁，C 组用 Core + `agent-gate` + 需求与证据绑定闭环。实验尚未执行，结论待验证。
4. **范围冻结**。不替代人工或上游 EDA 自动画图与布线，不做物理、SPICE 或 3D 干涉仿真，不自动打样或签核放行通电。保持 `dependencies = []` 和原工程只读隔离。

## 4 套核心公开样例运行命令与预期结果对照表

`pip install pinbridge-eda` 仅安装运行包体，不含 `examples/`。复现下表或体验 v0.4.0，请先 `git clone https://github.com/yuki-z1/pinbridge-eda.git`，进入 `pinbridge-eda` 根目录。PowerShell 运行 `$env:PYTHONPATH = "$PWD\src"`，Bash 运行 `export PYTHONPATH="$PWD/src"`。使用 Python 3.10+，无需另装依赖。

| 样例 | 在仓库根目录运行 | 预期结果 |
| --- | --- | --- |
| 01 正常板 | `python -m pinbridge_eda analyze examples/01_normal_stm32_board --compact --json` | `diagnostics.issue_count=0`，可生成草稿 |
| 02 故障板 | `python -m pinbridge_eda analyze examples/02_faulty_diagnostics_board --repair-brief --json` | 返工单 P0=3、P1=7，阻断固件生成 |
| 03 V1/V2 改版 | `python -m pinbridge_eda diff examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --report-only` | 高危换脚 1 项、料号失配 1 个，忽略纯位移 1 个，仅看差异 |
| 04 PCB 布局演示 | `python -m pinbridge_eda analyze examples/04_pcb_layout_demo --pcb-view-dir outputs/pcb04 --repair-brief --json` | 生成 PCB 总览及裁剪图，含 PCB 的返工单 P0=1、P1=2 |

原理图诊断与返工单分开计数。05、06 原理图均为 0 条诊断，06 另有 3 条 L4 提醒。

## v0.4.0 · 从用户选择到工程复核

在聊天中确认选型，把用户原话和必留功能写进 `user_decisions`。工作台第六栏「需求与监督」可保存清单、复核影响和核对旧报告。锁定后，改版须用 `change_log` 的 `target_id` 和 `affected_ids` 覆盖获批变更。七栏静态展台可演练方案选择和冲突处理。

CASE-013 用 `check-evidence` 或 `agent-gate --evidence-report` 将报告指纹与工程绑定，发现 `STALE_EVIDENCE` 须重跑检查。`parse_coverage` 分两层统计 34 种主记录类型与 21 种已知忽略的非电气元数据。2A 原始需求清单由 `req-init` 起草，确认后用 `--requirements` 检查功能保持。2B 分别核对器件参数 `value` 与料号 `lcsc_part`，原有非空值变化或丢失时，可从 `impact_summary` 查看受影响位号。永久故障回归库覆盖 `CASE-001` 至 `CASE-013` 共 13 项。

Grok 反馈的 4 条 P1 修补涵盖以下情形。存在 `SKIPPED` 时须列明未执行项，不得宣称整板签核。工程含 PCB 但省略 `--pcb-view-dir` 时，查看 `skipped_checks` 警告。`BLOCKED_INCOMPLETE` 报告的待办与阻断理由保持一致。`native_drc` 为 `FAIL` 时，决策理由明确记录失败。

`analyze` 自动初筛四类接口。Type-C 端接（`USBC_CC_RESISTOR_ISSUE`）、I²C 上拉（`I2C_PULLUP_MISSING`）、晶振负载（`XTAL_LOAD_CAP_ISSUE`）与稳压器去耦（`REGULATOR_DECOUPLING_MISSING`）均列为 P1，附定位目标与修复建议。

`pinbridge convergence` 按输入顺序比较至少两轮工程或分析 JSON，输出 JSON 账本、Markdown 和 SVG，标记新增、已解决和持续问题。`pinbridge report` 把返工单、原理图、PCB、引脚和 BOM 写入单文件零 CDN 离线 HTML 签核报告。源码运行示例使用相同的模块入口。

```shell
python -m pinbridge_eda convergence examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --label V1 --label V2 --out outputs/revisions --json
python -m pinbridge_eda report examples/04_pcb_layout_demo --out outputs/signoff.html --json
```

工作台「电路体检」页可点击「导出 HTML 签核报告」，也可在「多轮收敛追踪」查看同一工程最近 12 次体检。重启工作台会清空会话，跨版本归档请用 CLI。静态问题清零后仍需核对手册、原生 ERC/DRC 与实板条件。

## v0.4.0 如何解读检查结果

- **孔边铜距**。第 8 项 PCB 深度体检 `PCB_NPTH_COPPER_INTRUSION` 测量走线、铜焊盘和过孔到显式 NPTH 圆孔或旋转槽孔边的最小距离。距离 `<= 0` 记 P0，正距离 `< clearance_mil` 记 P1。v0.3.1 补齐了定位孔检测。封装内及板级 `layerId=12` 的无网络 FILL 圆孔与闭合槽孔也纳入检查，按实例原点、镜像和旋转换算位置。无网 PTH 仍是金属化孔。检查不覆盖铺铜区域轮廓（`pours`）、独立未知 `HOLE` 图元及螺丝头、垫圈、外壳的三维干涉。
  默认间距仍为 `4.5 mil`（未放宽）。TRIO `04` 实测识别全部 9 个 NPTH 孔（4 个 PAD 安装孔 + 5 个封装 `layerId=12` FILL 孔）并命中 3 处真实穿孔 P0（`VBUS` 穿 `J1` `e55`/`e56`、`GND` 穿 `K2` `e11`）；TRIO `05` 识别 9 孔且 `PCB_NPTH_COPPER_INTRUSION == 0`。30 入口只读校准为 `8 SKIPPED + 22 PASS + 0 HIT`，共识别 220 个 NPTH 孔（PAD 135 + 层 12 FILL 85），最小孔边铜距 `5.96 mil`。
- **检查执行状态**。`verify`、`analyze`、`repair_brief` 和 `html_report` 保留原字段，顶层新增 `check_statuses` 与 `all_requested_checks_passed`。报告顶部用五态徽章区分 `PASS / FAIL / SKIPPED / UNAVAILABLE / UNKNOWN`（通过、失败、跳过、不可用、未知）。`ok=true` 表示命令正常完成。仅当已请求的检查均执行且通过时，`all_requested_checks_passed=true`。未请求项可跳过。只要有非 `PASS` 项，就逐项说明，不能笼统写“全部检查通过”。
- **最小功能保持**。`convergence.py` 比较脱敏拓扑摘要，提示主控变更、器件位号增删（含总数不变的替换）、主控已连脚断连或改标 NC、固件有效信号数减少。端点完整保留的纯网络改名不报警。端点丢失、`KEY1↔KEY3` 映射互换、旧网名重绑定与多网合并会触发功能变化提醒，不计入 P0/P1。棒 41 的 `agent-gate` 宿主中间层随 v0.3.1 发布，默认将功能退化置为 `FUNCTIONAL_REGRESSION_HOLD`。
- **收敛复核**。`convergence` 将跳过 PCB 检查后消失的问题列入 `unverified`，不计为已解决。已执行的深检被跳过，或放宽间距、电源线宽、信号线宽阈值后原告警未按原标准复核时，即使末轮为零也不判收敛。恢复检查并按原标准或更严标准清零后可重新收敛。
- **色标与拼写**。`NET_TYPO_SUSPECT` 仅在 `_`、`-` 等分隔边界上恰有一段不同、该段两侧均为 `{R, G, B, W, Y}` 中的单字母且两网各连至少 2 脚时豁免色标变体。保留 `LED_CTRL`/`LED_CRTL`、`LED_RED`/`LED_RDE`、`LED_ON`/`LED_NO` 和单脚悬空的 `LED_R`/`LED_G` 告警。

**验证范围**。宿主机回归包含 47 个模块共 1091 项单测（验收目标 `1091/1091`）。路径 A 按量 API 实测 6 家，首轮 9/9。路径 B 的 Agent 宿主实测 9 款独立留证，不并入路径 A。内置适配模板覆盖 11 家，CLI `bench --list-providers` 列出 12 个提供方 ID。

四端零门槛交付（GitHub / PyPI / 零 CDN 在线展台 / 嘉立创扩展广场）+ Windows 免装便携包 + 演示视频。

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

## 嘉立创扩展广场

[嘉立创扩展广场 · PinBridge-EDA](https://jlc-ext.com/item/eda_wlpvltbk/pinbridge-eda-bridge) · [桥接面板与本地工作台使用说明](extensions/easyeda-pro/README.md)。新版分块请求的客户端联调仍需单独复测。

## 3 分钟体验 · 4 种打开方式

离线体验只需 Python 3.10+，免 Key、免硬件，无需安装第三方依赖或嘉立创客户端；也可在 `v0.4.0` 发布上线后通过 `pip install pinbridge-eda`（零第三方依赖）直接安装命令行与工作台。

### 方式一 · 直接和 AI 对话用（主力推荐）

**画板前聊天式选型引导**和已有工程查板都优先在原宿主对话里完成，网页工作台仅为可选入口。把仓库链接发给助手，让它先只读 [AGENTS.md](AGENTS.md) 的分流速查，再读 [SKILL.md](skills/pinbridge-eda/SKILL.md) 的完整协议。选型时不用先有工程。

- **还没定题**：“想做个有点难度的单片机课设，先给我三个方向，等我选。”
- **已有明确约束**：“用手头的 51 开发板做双人抢答器，三天交，帮我选能做完的方案。”
- **已有工程查板**：“只查我发的工程，告诉我哪里有问题，别改板。”

能在本机执行命令的助手还可以代跑下面的样例，或按[更多口令](#直接这样告诉你的-ai-助手)处理你的工程。

```text
先只读 AGENTS.md 和 skills/pinbridge-eda/SKILL.md。帮我查 examples/01_normal_stm32_board，门禁通过后出引脚代码草稿并校验。结果放在 outputs/ai_demo，用大白话说明还有哪些风险。
```

### 方式二 · 网页工作台点鼠标用（零代码新手）

[下载 ZIP](https://github.com/yuki-z1/pinbridge-eda/archive/refs/heads/main.zip) 并解压。Windows 双击 `start_workbench.bat`，macOS / Linux 在解压目录运行 `PYTHONPATH=src python3 -m pinbridge_eda web`。

打开工作台后直接点选内置样例。先选 **01** 体验电路体检与固件生成，再选 **04** 查看 2D PCB 实图并点红橙框定位重叠与丝印压盘。**02** 演示故障阻断，**03** 在改版对比中查看 V1 与 V2 的差异。

### 方式三 · 命令行极速验货（给评委与开发者）

随 `v0.4.0` 发布上线后，可通过 `pip install pinbridge-eda`（零第三方依赖）安装并直接执行 `pinbridge` 命令（标准包仅含运行包体、不含仓库 `examples/`）。如需直接体验内置样例，在仓库根目录任选一组命令。01 生成并校验固件草稿，04 输出带异常标记的板图。

**PowerShell**

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m pinbridge_eda analyze examples/01_normal_stm32_board
python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/quickstart
python -m pinbridge_eda verify examples/01_normal_stm32_board --header outputs/quickstart/board_pins.h --source outputs/quickstart/bringup_test.c --json
python -m pinbridge_eda pcb-view examples/04_pcb_layout_demo --out-dir outputs/pcb_demo --json
```

**Bash**

```bash
export PYTHONPATH="$PWD/src"
python3 -m pinbridge_eda analyze examples/01_normal_stm32_board
python3 -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/quickstart
python3 -m pinbridge_eda verify examples/01_normal_stm32_board --header outputs/quickstart/board_pins.h --source outputs/quickstart/bringup_test.c --json
python3 -m pinbridge_eda pcb-view examples/04_pcb_layout_demo --out-dir outputs/pcb_demo --json
```

样例 01 预期覆盖 14/14 个信号脚。无 C 编译器时降级为 `static_only`。打开 `outputs/pcb_demo/pcb_overview.svg` 查看两个标记及对应的局部图。

仓库提供 **6 套公开样例**。01–03 是原理图与 Benchmark 离线基线（不含 `.epcb2`）。04 是手写合成 PCB，用于验证离线 SVG 渲染与排版初筛，禁止打样或上电。真实客户端与多层板验证见下文 `rev3-4layer` 和 `pix-esp32-p4`。

用 05 查看 CH32V203 的 L4 规则集，用 06 对照 ESP32 启动脚提醒与纯输入脚保护。**05、06 为纯手写 MIT 教学与门禁验证样例，禁止直接打样或通电。**

`analyze --compact --json` 在顶层返回与 MCP 一致的 `l4_summary`，包含状态、规则集、检查脚数、错误和提醒计数、总命中数及按规则聚合的 `rules`。错误排在提醒前，同级按规则 ID 和诊断码排序。无 MCU 时状态为 `not_applicable`，各计数为 0。`--review` 和完整 JSON 也提供同一摘要，CLI 精简模式不附带 `l4_constraints` 明细。

**把体检结果交回画板工具**。在当前源码版运行 `python -m pinbridge_eda analyze examples/02_faulty_diagnostics_board --repair-brief`，可直接复制中文 Markdown。加 `--json` 会在原响应顶层附加 `repair_brief`，加 `--pcb-view-dir outputs/pcb_demo` 可纳入 PCB 初筛。MCP 的 `pinbridge_analyze` 接受布尔参数 `include_repair_brief`。CLI 和 MCP 默认均关闭。工作台「电路体检」页可点「复制画板返工单」。

`pcb-view` 和 MCP `pinbridge_pcb_view` 在 `deep_check` 中默认单列 **8 项**离线 PCB 深度体检：同层异网间距（支持 `clearance_mil` 参数化，默认 `4.5 mil`，P0）、同网断路/未布通飞线（`PCB_UNROUTED_NET`，含多环铺铜孤岛/内孔与热焊盘辐条连通及总览洋红虚线飞线，P0）、钻孔与焊环红线（`PCB_DRILL_RING_RISK`：破环 P0、小孔/窄焊环 P1，自动跳过 NPTH 与 `SLOT` 槽孔对齐假破环）、显式 NPTH 孔边铜距（P0/P1）、板边距离与电源线宽（P1），以及在 `analyze --pcb-view-dir` 或工作台体检传入原理图后加查的主控去耦电容与晶振距离（P1）。CLI（`--clearance-mil`）、MCP（`clearance_mil`）与 Web（`/api/analyze`、`/api/layout-check`、`/api/pcb/view`）均已透传。样例 04 的 `NRST` 走线与 `C3.1`（`GND`）间距为 `-3.0 mil`，可查看 `crop_deep_1_clearance.svg`，返工单为 `blocked`（含 1 项 P0 和原布局的 2 项 P1，断路与钻孔均为 0）。

`analyze` 和工作台共用 [sch_layout_rules.py](src/pinbridge_eda/sch_layout_rules.py) 做 **4 项原理图图面检查**。同页异网端口中心间距小于 8.5 或不同位号器件中心间距小于 5 时，`SCH_SYMBOL_OVERLAP` 列出双方坐标。`SCH_LABEL_OVERLAP` 结合标签旋转、对齐、可选字号与 Y 轴方向估算保守文字展开矩形（字高严格小于标准 `10` 网格引脚间距），检出锚点过近、文字矩形互叠（≥3 个连环压字自动合并为团簇）及压穿器件核心本体（引脚端点朝外侧背离展开自动放行）并报 P1。对象中心越出显式图框超过 2 个原图单位时，`SCH_OUT_OF_FRAME` 按页汇总器件数和端口数。器件或端口中心落入右下角标题栏时，`SCH_IN_TITLE_BLOCK` 按页汇总。没有显式图框时只检查重叠与标签。四项都是 P1，可在工作台查看局部位置，单独出现时不阻断固件草稿生成。

**导出原理图 SVG**。运行 `python -m pinbridge_eda sch-view examples/01_normal_stm32_board --out outputs/sch --json`。每页生成一张 `sch_overview_p1.svg`、`sch_overview_p2.svg` 等总览图。红色虚框标出重叠，橙色虚框标出越界。默认按疑点顺序最多生成 4 张局部图，`--max-crops 0` 仅保存总览，`--board` 可选板。符号缺少几何时会补画示意轮廓，请结合原图人工复核。

已有分析流程可用 `analyze --sch-view-dir outputs/sch` 或 MCP `pinbridge_analyze` 的 `sch_view_dir` 参数，在 JSON 中读取 `sch_view`。MCP 输出目录须在原工程外。工作台「图面体检 → 原理图」已接入 `sch_view` 离线矢量预览，支持多页切换、50%–300% 缩放、视觉复核提示横幅，以及 `sch_overlap` / `sch_out_of_frame` / `sch_title_block` 卡片优先展示高清局部裁剪 SVG（`crop_image_url`，无图回退坐标视口）。渲染全程离线，未执行模型视觉复核。

**一键导出多模态双图审板包**。运行 `python -m pinbridge_eda review-pack examples/04_pcb_layout_demo --out outputs/review_pack --json`，可在隔离目录生成脱敏的 `compact.json`、`repair_brief.md` / `repair_brief.json`、`sch/`、`pcb/`（无 PCB 时安全跳过）、`pinout_preview.svg`、`REVIEW_PROMPT.md` 与含 SHA-256 的 `manifest.json`，零本机绝对路径，可直接交给任意多模态 AI / Agent 审图。

P0 是必须先修复的问题，P1 由设计者或上游画板 Agent 决定是否修改。只分享脱敏的 `repair_brief.prompt_markdown`，完整分析 JSON 仍可能含本机路径。改图后重新体检。`ready_for_firmware` 仅表示图纸满足返工单的草稿前提，通电前仍需人工核对原厂手册并运行原生 ERC/DRC。

### 方式四 · 标准 MCP Server 接入 & Windows 免安装便携包

- **标准 stdio MCP Server**：运行 `python -m pinbridge_eda mcp`（零第三方依赖，JSON-RPC 2.0，自动兼容 NDJSON 与 `Content-Length` 双帧），或直接点击工作台顶栏 **「复制 MCP」** 按钮一键获取脱敏 JSON 配置（参考模板见 [extensions/easyeda-pro/mcp_config.template.json](extensions/easyeda-pro/mcp_config.template.json)）。内置 6 个只读优先工具（`pinbridge_probe` / `pinbridge_analyze` / `pinbridge_verify` / `pinbridge_diff` / `pinbridge_pcb_view` / `pinbridge_generate_draft`）与 3 个 Prompt 模板，硬拦截写入原工程目录。
- **Windows 免安装便携包（`v0.4.0`）**：发布后前往 [GitHub Releases](https://github.com/yuki-z1/pinbridge-eda/releases) 下载解压即可使用（构建说明见 [packaging/README.md](packaging/README.md)，通过 `packaging/build_windows_portable.ps1` 基于官方 Python Embeddable Package 组装独立便携目录；双击 `PinBridge_Workbench.bat` 优先以系统 Edge `--app` 模式弹出无地址栏独立桌面应用窗，另附零横幅 `pinbridge-mcp.bat`、`smoke_test_portable.ps1` 与 `SHA256SUMS.txt`）。
- **嘉立创 EDA 专业版扩展**：[默认公开 API 适配器、内置 `/iframe/index.html` 零 CDN 悬浮面板、512×512 图标与离线打包说明](extensions/easyeda-pro/README.md)。运行 `python extensions/easyeda-pro/pack_eext.py --check-only --json` 预检，用 `--out` 指定仓外 `.eext` 路径打包。公开页见[扩展广场](#嘉立创扩展广场)，离线预检不覆盖客户端真机联调。

---

## 动态功能演示（暗色工作台实录）

以下 3 张动图均基于仓库公开样例 `01`–`04` 在隔离离线环境下（免 API Key、零私人路径）通过真实 Edge 渲染录制：

### 1. 电路体检 → 一键复制 MCP → 7 行可信度矩阵 → CH32 HAL → 故障阻断（`01` / `02`）
![电路体检、复制 MCP、CH32 HAL 与故障门禁阻断](docs/assets/demo_01_check_hal_gate.gif)

### 2. V1→V2 改版语义对比、料号风险预警与 Unified Diff 补丁（`03`）
![V1 到 V2 改版对比与 board_pins.patch](docs/assets/demo_02_revision_diff.gif)

### 3. 2D PCB 局部红橙框放大与标准 stdio MCP 实时交互（`04` 合成样例 + 实测 MCP）
![2D PCB 局部放大与 stdio MCP 实时响应](docs/assets/demo_03_pcb_zoom_and_mcp.gif)
<sub><strong>注：</strong><code>04_pcb_layout_demo</code> 为纯手写 MIT 轻量合成演示样例（非嘉立创客户端原生导出，仅用于验证离线 2D SVG 渲染与排版体检规则，禁止打样或上电）；尾部 MCP 终端帧取自本机实时运行 <code>python -B -m pinbridge_eda mcp</code> 的脱敏输出。</sub>

---

## 网页工作台实景预览

以下截图均在隔离的零配置环境下（免 API Key、无本机敏感路径、离线可用）直接截取自仓库内置公开样例：

### 1. 暗色工作台首页全貌（`01_normal_stm32_board`）
![暗色工作台首页全貌](docs/assets/02_home_dark.png)
<sub>默认暗色主题首页：顶部明确显示「未配置模型 / 离线可用」，一次性汇总 14/14 引脚核对状态、SDCC 编译结果、器件坐标画布预览与立创基础库/扩展库贴片摘要。</sub>

### 2. 故障板安全门禁阻断与中文修改指引（`02_faulty_diagnostics_board`）
![02 故障板安全门禁阻断](docs/assets/04_demo02_gate_block.png)
<sub>检测到损坏记录、网络大小写冲突与重复位号时主动阻断固件生成，给出大白话「怎么改」指引并支持画布定位。</sub>

### 3. 2D PCB 排版体检（`04_pcb_layout_demo` · 轻量合成演示样例）
![04 合成样例 2D PCB 排版体检](docs/assets/05_demo04_pcb_zoom_notice.png)
<sub><strong>注：</strong>本图为纯手写 MIT 轻量合成演示样例（非嘉立创客户端原生导出，仅用于验证离线 2D SVG 渲染与排版体检规则，禁止打样或上电）；页面显式展示未执行 AI 实图复核提示、合成样例提示条及 `#1` 疑似重叠 / `#2` 丝印压焊盘标注。</sub>

---

## 它能帮你的 AI 做什么

| 核心任务 | AI 基于真实网表产出的工程交付物 |
| :--- | :--- |
| **1. 板级固件与中文诊断报告** | 生成带 `@pinbridge` 锚点的引脚头文件 `board_pins.h`、ANSI C 自检代码 `bringup_test.c`、中文体检报告 `report.md`，Web 导出按功能可含 `verify_trace.log` |
| **2. 上电前电气风险核查** | 结合电平域与供电器件拓扑，排查 5V I²C 接 3.3V 引脚耐压、上下拉/去耦缺失、LDO 与保险丝隔离及专用硬件脚保护清单（标注仅供参考，通电与打样前需人工复核） |
| **3. 外设驱动参考草稿** | 依据传感器/外设真实型号、总线极性与 `board_pins.h` 宏输出寄存器级初始化草稿。提示词禁止对 `BOOT0`/`NRST`/`SWD`/USB 等专用硬件脚做 GPIO 操作，导出后须逐脚检查模板 |
| **4. BOM 贴片省费与改版排查** | 统计嘉立创基础库/扩展库占比并给出阻容合并与替代建议；在 V1→V2 改版中精准抓出主控换脚、换封装忘改立创 C 码（`FOOTPRINT_LCSC_MISMATCH`）并产出 `board_pins.patch` |
| **5. 模型预设** | 12 个提供方 ID，示例评测矩阵 17 项（部分厂商提供双档对照） |
| **6. PCB 图面检查** | `pcb-view` 离线渲染 PCB 2D SVG 实图，按坐标初筛同面重叠、丝印压焊盘与同面丝印文字互叠（`PCB_SILKSCREEN_OVERLAP`）。Web 工作台可查看整板与局部异常裁剪图。模型支持看图但本轮未执行 AI 实图复核时显示 `info` 横幅，不支持或能力未知时显示 `warn`。生成 SVG 不代表 AI 已视觉复核，几何初筛后仍需原生 DRC 与人工图面复核。 |
| **7. 主控引脚-外设连接预演** | 在工作台体检页点击引脚，或用 Tab 聚焦后按回车、空格，查看网络、极性、同网器件、宏提示与需复核的接线。点击「画布定位」可在本地预览中高亮对应器件。 |

**基于当前图纸网表的逻辑连接预演 · 非物理/SPICE 仿真，不替代人工上电核验**

[在线展台](https://yuki-z1.github.io/pinbridge-eda/)的「正常板体检」页可切换样例 01 和 06。样例 06 中，GPIO34 连接按键 SW1，红色提示该脚只允许输入。GPIO12、GPIO2、GPIO0 的琥珀色提示需要核对启动采样电平。图中按信号脚号排序，左右位置不对应实际封装。

2D PCB 检查用 200 mil 空间网格筛选候选对，再用分离轴定理（SAT）精确判定 45° 等非正交旋转焊盘的碰撞。历史测试中，含 600 个器件的合成板单次检查耗时 `11.18 ms`。

---

## 为什么更快、更省、更准：项目内置小工具

PinBridge-EDA 为大模型配备了一组**专供 AI 调用的确定性小工具（帮 AI 省 Token、省时间、防编造引脚）**：

1. **`.eprj3` / `.epro2` 原生解析与分级网表压缩**：原生支持直接读取 `.eprj3` 文件夹工程与嘉立创专业版网页另存的 `.epro2`（含 `.epru`）压缩包（免手动客户端转 `.eprj3`，内置防 Zip Slip、大文件与加密/损坏拦截及系统临时目录自动清理），剥离图元坐标与冗余电源连线，将 **294 器件 4 层板**压至 **`~7.8 KB`**，将 **7 页 134 器件 6 层板 `pix-esp32-p4`** 原始原理图（`3,874,785` chars）压缩至 **`11,925` chars（压缩率 99.69%）**，大幅降低上下文消耗与响应耗时。
2. **结构化预检与改版降噪**：调用模型前先执行确定性预检，提前暴露大小写假连接（`NET_CASE_MISMATCH`）、重名位号（`DUPLICATE_DESIGNATOR`）、孤立 `.eprj3` 索引、脚数不匹配（`PIN_COUNT_MISMATCH`）、离线 PCB 焊盘比对（`pcb_consistency`）及改版换封装忘改 C 码（`FOOTPRINT_LCSC_MISMATCH`）；改版对比自动剔除平移、旋转与 `ticket` 编号噪音。
3. **引脚网表一致性核验 + 本机 C 编译器校验与自修复**：模型生成代码后由确定性门禁逐行核对 `PIN_*_NUM` / `net=` 覆盖率与语法编译，首轮若编造或漏写引脚即精确打回报错触发模型自修复。
4. **接入嘉立创官方 CLI（`4.1.123+`）**：检测到本机安装 `lceda-pro` 时，可通过官方扩展接口拉取在线网表、执行 `SCH_Drc.check`，并调用 `SCH_SelectControl.doCrossProbeSelect` / `doSelectPrimitives` 在编辑器画布中直接高亮定位问题器件。

---

## 直接这样告诉你的 AI 助手

> 优先把仓库链接和下面任一句口令发到原宿主对话，网页工作台仅为可选入口。助手先只读根目录 [AGENTS.md](AGENTS.md)，再读 [SKILL.md](skills/pinbridge-eda/SKILL.md)（免 `pip install`，严禁先扫描 `src/`、`tests/`、`benchmarks/`、`docs/`）。

**画板前聊天式选型引导与只读查板**

| 场景 | 可直接复制的口令 |
| :--- | :--- |
| 模糊课设 / 开放需求 | 我要做一个单片机课设，功能不能太简单。先给三个不同方向，分别说说能演示什么、难在哪、有什么好处、最容易卡在哪。等我选了再往下走。 |
| 已有明确约束 | 我想做双人抢答器，手里有 51 开发板，只剩三天。沿用这块板，只问影响方案的问题。一次帮我选一件事，最后列出选择摘要给我确认。 |
| 已有工程查板 | 帮我只读检查这个工程，别改板。按风险列出位置、原因和未检查项。缺工程就告诉我要提供什么文件。 |

**已有工程的专项口令**

1. **查上电风险与 BOM 省费**：
   ```text
   请先只读 PinBridge-EDA 仓库的 AGENTS.md 和 skills/pinbridge-eda/SKILL.md（不要扫描 src/ 或 tests/），将占位符替换为本地工程路径后运行 python -m pinbridge_eda analyze "<工程路径>" --review --json，重点核查 5V/3.3V 电平耐压、去耦/上拉、专用脚保护与立创基础库/扩展库省费替换建议，并把报告写到独立输出目录。
   ```
2. **生成板级固件并自动过网表与编译核验**：
   ```text
   请先只读 PinBridge-EDA 仓库的 AGENTS.md 和 skills/pinbridge-eda/SKILL.md，读取本地工程 "<填入工程路径>" 的精简网表与极性摘要，在独立输出目录编写或生成带 @pinbridge 锚点的 board_pins.h 与 ANSI C bringup_test.c，再运行 python -m pinbridge_eda verify "<填入工程路径>" --header "<输出目录>/board_pins.h" --source "<输出目录>/bringup_test.c" --json，核对信号脚覆盖率和实际编译级别。
   ```
3. **硬件改版排查换脚与换封装忘改立创 C 码**：
   ```text
   请先只读 PinBridge-EDA 仓库的 AGENTS.md 和 skills/pinbridge-eda/SKILL.md，运行 python -m pinbridge_eda diff "<V1 工程路径>" "<V2 工程路径>" --out "<独立输出目录>"（过滤平移与 ticket 噪音），排查主控引脚变更、BOM 变更以及换封装却忘改立创 C 码（FOOTPRINT_LCSC_MISMATCH）的风险，并在独立目录输出 diff_report.md 与 board_pins.patch。
   ```

---

## AI 助手接入规则与进阶用法

> **AI Agent / Harness 核心 4 条硬规则（必看，不折叠）**：
> 1. **免 `pip install` 零依赖部署**：未克隆先 `git clone --depth 1 https://github.com/yuki-z1/pinbridge-eda.git`（仅需 Python 3.10+ 标准库，**严禁 `pip install`**）。
> 2. **只读入口白名单，严禁先扫源码**：克隆后**必须先读根目录 `AGENTS.md`，再读 `skills/pinbridge-eda/SKILL.md`；严禁先读或递归扫描 `src/`、`tests/`、`benchmarks/`、`docs/`、`setup_tools/`**。
> 3. **跨目录黑盒 CLI 用法**：无需拷贝用户板子，直接设 `PYTHONPATH="<仓库路径>\src"`（Linux/macOS 为 `PYTHONPATH="<仓库路径>/src"`）调用 `python -m pinbridge_eda analyze "<工程路径>" --compact --json`，所有产物写入独立输出目录，绝不改动原始工程。
> 4. **缺件先询后装，离线不阻断**：缺 `sdcc`/`gcc`/`clang` 或 `lceda-pro` 时不得擅自安装，继续走完基础工具链流程，并用简洁人话询问用户是否需要安装。

- 把仓库地址 `https://github.com/yuki-z1/pinbridge-eda` 和口令发给助手。查板时再提供本地 `.eprj3` 工程目录或网页另存的 `.epro2` 文件路径（使用个人对话额度或 Coding Plan / Token Plan 时无需在网页填写密钥）。

<details>
<summary>点击展开 AI Agent / Harness 详细接入说明</summary>

> **给 AI Agent 的提示**。只收到仓库链接时，先按 [AGENTS.md](AGENTS.md) 的分流速查询问用户想选题、按现有条件选型，还是查板。意图已明确就直接分流。需要在本机检查工程时再按下面 4 步执行。

1. **零依赖本地部署（免 `pip install`，仅需 Python 3.10+ 标准库）**：
   - 检查用户本机是否已克隆本仓库；若尚未克隆，直接浅克隆到本地目录（如当前目录或临时工具目录；无 `git` 时可下载 GitHub ZIP 解压）：
     ```bash
     git clone --depth 1 https://github.com/yuki-z1/pinbridge-eda.git
     ```
   - 确认 Python ≥ 3.10 可用（`python --version` 或 `python3 --version`），**严禁使用 `pip install` 安装第三方依赖**（本项目全程纯标准库）。
2. **只读白名单，严禁乱扫仓库浪费额度**：
   - **只需看**：[AGENTS.md](AGENTS.md) 与 [skills/pinbridge-eda/SKILL.md](skills/pinbridge-eda/SKILL.md)（唯一完整规范），其余一律通过 CLI 黑盒调用获取 JSON。
   - **严禁扫描/翻读/运行**：`src/pinbridge_eda/`（含 `web/`）、`tests/`、`benchmarks/`、`docs/`、`setup_tools/`；严禁修改工具仓代码或向用户原始板子目录写入任何文件。
3. **跨目录黑盒执行后续流程（无需把用户板子拷进仓库）**：
   - **Windows PowerShell**：
     ```powershell
     $env:PYTHONPATH = "<pinbridge仓库路径>\src"
     python -m pinbridge_eda analyze "<用户工程路径>" --compact --json
     ```
   - **macOS / Linux / Bash**：
     ```bash
     PYTHONPATH="<pinbridge仓库路径>/src" python3 -m pinbridge_eda analyze "<用户工程路径>" --compact --json
     ```
   - **多工程总文件夹处理规则**：若用户直接给了包含多个测试工程的总文件夹（如桌面 `项目文件`），`analyze` 会返回 `MULTI_PROJECT_PARENT_DIR`、`discovered_projects` 及可选改版对 `suggested_diff_pairs`：若用户已明确要求批量处理全部工程，则直接逐个分析（或对改版对调 `diff`）；若未指明范围，则列出清单请用户选定。
4. **严格执行四步闭环、缺件先询后装与按需高级功能**：
   - 交付草稿前，`verify --json` 必须同时满足 `ok == true`、`verification.signal_coverage == 1.0`、`verification.errors == []`、`syntax_check.errors == []`，且 `verification_level` 为 `"compiled"` 或 `"static_only"`。如实报告级别，前者表示本机 C 编译器校验通过，后者仅静态检查，不计入真实编译通过统计。`"failed"` 禁止交付。
   - 故障板 / 孤立 `.eprj3`（缺 `sch/`）/ 无主控板严格按 `analyze` 结果如实告知，严禁编造固件；
   - 探测到本机缺少 C 编译器（`sdcc`/`gcc`/`clang`）或嘉立创客户端时，**严禁擅自安装或中断离线主流程**，先用简洁人话询问用户；
   - 「调用模型生成（`generate --provider`）」及「上电前安全核查 / 外设驱动模板 / BOM 优化与替代建议」仅在用户点名需要时触发，并固定附注「结果仅供参考，通电与打样前请人工复核」。

</details>

---

## 网页工作台的可选配置

如需调用模型生成，在「模型设置」选择厂商明确授权的模型与端点。需要本机 C 编译校验时，Windows 可按页面提示双击 `setup_tools\一键安装_C编译器_SDCC.bat`。

## 适用范围与能力边界

| 维度 | 擅长且已验证（Supported） | 明确边界与优雅降级（Out of Scope / Graceful Fallback） |
| :--- | :--- | :--- |
| **工程格式** | 嘉立创EDA专业版 `.eprj3` 文件夹工程（V3/V4 日志容器）、原生直读网页另存 `.epro2`（含 `.epru`）压缩包及 `lceda-pro` 客户端在线会话 | 仅给孤立 `.eprj3` 索引文件（缺同目录 `sch/`）、旧版 V2 `.epro` 或加密/损坏 `.epro2` 时明确中文拦截并展示真实诊断，不误报主控缺失 |
| **芯片与板型** | 含主控 MCU 的单板/多页原理图与多 `BOARD` 隔离（`--board` 选板，已验证 **ARM Cortex-M** `STM32`/`RA6E2`、**RISC-V** `CH32V203` 4 层板与 `ESP32-P4`/`ESP32-S31` 等） | 纯电源板/模拟板/电机驱动板（无 MCU）保留网表与 BOM 体检并优雅跳过固件生成；冷门主控支持 `--mcu "<位号>"` 指定 |
| **核心产出** | 电气假连接体检、网表核验版 `board_pins.h`、ANSI C `bringup_test.c`、中文 `report.md`、语义 Diff 补丁 | **不替代上游工具或人工从零画原理图/PCB 走线**；缺 `.epcb2` 时仅跳过 PCB 检查，不影响原理图主流程 |
| **运行环境** | Windows / macOS / Linux（Python 3.10+ 标准库，零第三方依赖） | 无 `sdcc`/`gcc`/`clang` 时自动降级内置静态语法核对；无嘉立创客户端时自动进入离线 `.eprj3` 模式 |

### 嘉立创官方 CLI（`lceda-pro`）能力边界与 PinBridge 互补定位

只读差异探针以 `lceda-pro 4.1.128` 的 **16 条帮助记录（含 15 条命令/子命令与 `--mcp` 全局选项帮助，全局选项共 3 个：`--help`、`--search`、`--mcp`）** 为历史基准。`pinbridge-probe --snapshot-cli` 采集帮助快照，`pinbridge-probe --diff-snapshot OLD` 对比当前 CLI，追加 `--new-snapshot NEW` 可离线对比两份快照。探针不预设通信协议。

[在线实测存证](docs/cli_verification.json) 记录 `lceda-pro 4.1.123` 在联网表 `407,558` chars、`336` 在线图元、`SCH_Drc.check` 返回 `2` 条违规与 `doCrossProbeSelect` 高亮通过。以下 `4.1.126` 能力边界调查另计。

基于对本机嘉立创EDA专业版 CLI（实测版本 `4.1.126.e878aa07`）的逐项边界实测，官方 CLI 与 PinBridge-EDA 承担不同分工、形成前后道互补：

| 对比维度 | 嘉立创官方 CLI (`lceda-pro`) 实测能力与边界 | PinBridge-EDA 补位分工 |
| :--- | :--- | :--- |
| **工程格式与打开方式** | 支持 `.eprj3` 索引文件打开与双向同步，`open --path` 需传入工程文件（传入目录报 `INVALID_ARGS`）；暂不支持直接通过 `open` 加载 `.epro2` / `.epro` 或通过命令行参数无头转换格式 | **离线原生直读 `.eprj3` 目录/索引与 `.epro2`/`.epru` 压缩包**（免先打开客户端另存），自动扣除符号 `CANVAS` 原点偏移并按单 `BOARD` 隔离解析；对旧版 V2 `.epro` 返回明确退出码与中文升级指引 |
| **无头运行与会话依赖** | `doctor` 可零进程返回；`format validate` 支持离线校验单个 DOCHEAD 文本文件（`.esch2`/`.epcb2`，对 `.eprj3` 索引与二进制 `.epro2` 报 `UNSUPPORTED_FORMAT`），中文与空格路径均可正常识别；网表导出、`SCH_Drc` 与跨探针定位需先建立活跃客户端会话（纯 `--headless` 渲染器下 `doc external` 会报 `COMMAND_SPACE_NOT_READY`） | **纯离线确定性引擎无需启动客户端**即可完成全量拓扑提取、多页跨板体检与压缩输出；本机存在活跃图形会话时，显式执行 `analyze --live` 检查网表与 DRC，按需请求高亮。|
| **上下文体积与嵌入式闭环** | 图形会话导出原生网表与图元体积较大（如四层板导出网表 `407,558` chars），侧重文档读写与编辑期 DRC，不负责单片机固件生成与 C 编译核验 | 早期典型多页样例中，数 MB 原理图的字节缩减率为 **98%–99.7%**。本批 33 套真实工程的 `--compact` 字节缩减率 P50 为 **99.66%**、P90 为 **99.90%**（其中四层板 `rev3-4layer` 达 **99.90%**，详见下文统计表）。保留引脚对端与 1/2 跳供电极性，补充大小写/拼写假连接、单端网、I²C 上拉与 SCH↔PCB 一致性检查，并生成带 `@pinbridge` 锚点的 `board_pins.h` + `sdcc`/`gcc` 编译校验闭环 |

---

## 官方四要素闭环（输入 → EDA 操作 → 输出 → 验收方法）

| 要素 | PinBridge-EDA 具体实现 |
| :--- | :--- |
| **1. 输入（Input）** | 嘉立创EDA专业版 `.eprj3` 工程目录（单页或多页原理图 `sch/*/*.esch2` + 可选 `pcb/*.epcb2`）、网页另存的 `.epro2`（含 `.epru`）文件，或 V1/V2 两版工程对照路径 |
| **2. EDA 操作（EDA Operation）** | **双模式联动**：① 离线直读 `.eprj3` 日志容器或安全解包 `.epro2`（`.epru`），执行 `DOCHEAD` 隔离、`ticket` 合并、`UnionFind` 网表拓扑恢复与假连接体检；② 显式请求 `analyze --live` 与高亮时，通过 `open / invoke --ext-uuid eda` 拉取在线网表、`SCH_Drc.check` 并调用 `SCH_SelectControl.doCrossProbeSelect` / `doSelectPrimitives` 画布高亮定位 |
| **3. 输出（Output）** | 离线 CLI 正常生成 `board_pins.h`、`bringup_test.c`、`report.md`。调用模型生成另含实际调用轨迹 `llm_trace.json`。Web 工作台导出按所选功能含 `verify_trace.log`。故障阻断仅出 `report.md`。PCB 图面检查输出整板及按问题裁剪的局部 SVG 与 JSON。Diff 输出 `diff_report.md` 与可选 `board_pins.patch`。 |
| **4. 验收方法（Verification）** | ① `verify` 逐行网表一致性校验（校验 `PIN_*_NUM` 宏值与 `net=` 区分大小写 `100%` 覆盖全部非电源信号脚）；② 调用本机 C 编译器（`sdcc`/`gcc`/`clang`）检查所提交的自检源文件，无编译器时仅作静态语法检查；③ 自动化单元测试全绿与真机 `cli_verification.json` 存证 |

---

## 确定性网表底座 vs. 大模型不可替代层

PinBridge-EDA 在 **AI Agent 赛道**采用「**确定性引擎作底座与裁判 + 大模型承担语义推断与自修复**」的双层架构，而非无 LLM 的纯脚本工具，也不让模型脱离网表裸猜引脚：

1. **确定性网表底座（让平价模型也能稳定跑通的前提）**：
   - 样例 01 当前 V3 强门禁按量评测从原始 `.esch2` 到紧凑模型 Prompt 为 `77,437 → 3,742 chars`，缩减 `95.2%`（12/12 历史基线 `2,784 chars / 96.4%` 已归档至 [benchmarks/results/archive_20261212_pre_v3_report.md](benchmarks/results/archive_20261212_pre_v3_report.md)）。CLI `--compact --json` 含元信息，须另按相同单位比较字符数或字节数。
   - 本地 `eprj3_parser.py` + `topology_engine.py` 负责 90%+ 网表剪枝、外设极性（上下拉/开漏/供电轨）预计算，以及 `verifier.py` 充当确定性裁判逐行拦错。
2. **大模型不可替代层（为什么必须接入 LLM）**：
   - **语义驱动推断与带错自修复**：`generate --provider` 与工作台「调用模型生成」调用大模型根据外设名称、极性摘要与总线拓扑推断合理驱动配置与注释；若模型首轮编造或写错引脚，`llm_client.py` 的校验闭环会将逐行报错精准回传模型触发自修复（全过程落盘为 `llm_trace.json`）。
   - **按需触发的 3 项高级功能**：在网页工作台「代码与报告」页默认折叠的「高级功能」及 Agent 按需能力中，大模型承担真实工程的**上电前安全核查清单**、**需与 `board_pins.h` 联编核对的外设驱动初始化模板**以及**立创扩展库阻容合并与替代选型建议**（结果标注“仅供参考，通电与打样前请人工复核”）。

### 路径 A 多厂商同板按量实测汇总表（`examples/01_normal_stm32_board` · 6 家研发厂商）

当前 CLI 默认预设与 `models_matrix.example.json` 已升级为 `deepseek-v4.1-flash-1214`。历史评测表保留当时实际使用的模型 ID（`deepseek-v4-pro`、`deepseek-v4.1-flash`、`deepseek-v4.1-flash-1017`），历史存证不随预设更新。

> **2026-12-25 V3 强门禁实测说明**：本表已更新为 V3 强门禁（严格分离物理脚号 `*_NUM`/`*_PACKAGE_PIN` 与 GPIO 位掩码、禁止专用脚 GPIO 操作、宿主 `sdcc` 编译校验）下全新按量跑分存证；早期 2026-12-12 历史基线（`2,784 chars / 96.4%`）保留归档于 [benchmarks/results/archive_20261212_pre_v3_report.md](benchmarks/results/archive_20261212_pre_v3_report.md)。
>
> 以下成绩使用 `benchmarks/run_benchmark.py`（`--max-retries 1`）对公开标准板 `examples/01_normal_stm32_board`（21 器件 / 18 网络 / 14 信号脚）执行统一闭环按量评测：本地拓扑剪枝将原始 `.esch2`（`77,437` chars）剪枝为紧凑模型 Prompt `3,742` chars（体积直降 **`95.2%`**），透明分列「模型研发厂商」与「API 接入平台」，全部 6 家研发厂商（9 项已实测模型，含 6 旗舰 + 3 平价/轻量）实现首轮 `Pass@1` `100%`、头文件信号脚覆盖 `100%` 与自检源文件宿主 `sdcc` 编译 `100%` 通过（完整报告见 [benchmarks/results/benchmark_report.md](benchmarks/results/benchmark_report.md)，脱敏轨迹见 [benchmarks/results/traces/](benchmarks/results/traces/)）。

| 模型研发厂商 | API 接入平台 | 模型 | 档位 | 头文件引脚覆盖与自检校验（首轮 / 最终） | 自检源文件宿主 C89 编译 | 总 Token | 耗时 (ms) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 阿里云（通义千问） | 阿里云百炼（官方按量） | `qwen4-max` | `flagship` | ✅ / ✅ | ✅ (`sdcc`) | 2883 | 10428.9 |
| 阿里云（通义千问） | 阿里云百炼（官方按量） | `qwen3.8-flash` | `economy` | ✅ / ✅ | ✅ (`sdcc`) | 2690 | 11358.3 |
| 月之暗面（Kimi） | 阿里云百炼（按量托管） | `kimi-k3` | `flagship` | ✅ / ✅ | ✅ (`sdcc`) | 3372 | 32542.5 |
| 智谱AI（GLM） | 阿里云百炼（按量托管） | `glm-5.4` | `flagship` | ✅ / ✅ | ✅ (`sdcc`) | 4279 | 33347.1 |
| MiniMax（稀宇科技） | 阿里云百炼（按量托管） | `MiniMax-M2.5` | `flagship` | ✅ / ✅ | ✅ (`sdcc`) | 2918 | 15297.2 |
| DeepSeek（深度求索） | 阿里云百炼（按量托管） | `deepseek-v4-pro` | `flagship` | ✅ / ✅ | ✅ (`sdcc`) | 2221 | 19093.0 |
| DeepSeek（深度求索） | 阿里云百炼（按量托管） | `deepseek-v4.1-flash` | `economy` | ✅ / ✅ | ✅ (`sdcc`) | 2534 | 5281.7 |
| Google（Gemini） | Google 官方按量 (OpenAI 兼容) | `gemini-4-carbon` | `flagship` | ✅ / ✅ | ✅ (`sdcc`) | 3994 | 23274.2 |
| Google（Gemini） | Google 官方按量 (OpenAI 兼容) | `gemini-4-hydrogen` | `economy` | ✅ / ✅ | ✅ (`sdcc`) | 3672 | 7837.4 |

### 真实四层板多模型实测成绩表（`rev3-4layer` · 旗舰档 vs 平价档）

> 以下成绩来自嘉立创公开参考四层板 **`rev3-4layer`**（`prompt-badge-4layer` / `CH32V203C8T6` LQFP-48，294 器件 / 74 网络 / 20 信号脚，独立本地参照未入仓）通过工作台网页端实际调用 5 款模型的完整 7 件套导出，并经 `verify` 与本机 `SDCC 4.5.0` 逐套复核（**严禁编造任何跑分数据**；结果仅供参考，通电与打样前请人工复核）：

| 模型与档位 | 接入方式 | 头文件引脚覆盖 + 自检源文件宿主 C89 编译 | 7 件套导出体积与完整度 | 单独审查记录（含高级驱动模板专用脚与联编问题） |
| :--- | :--- | :--- | :--- | :--- |
| `Baseline`（离线确定性底座） | 本地零依赖 | `100.0%`（`14/14` 样例一 / `20/20` 四层板，`compiled`） | 工作台基线导出 4 项 | 确定性网表底座与门禁裁判，不替代语义分析与高级排查 |
| `qwen4-max`（旗舰档） | 工作台按量 API | `20/20 (100%)` · `compiled (sdcc)` 0 报错 | 7/7 完整（ZIP `31.0 KB`） | `report.md`（24.5 KB）与 3 项高级功能最详尽，精准抓出 5V I²C 对 3.3V FT 耐压、CC 5.1kΩ 与 294 器件对账；短板：驱动模板对 `BOOT0` 调用了 GPIO 输入配置 |
| `kimi-k3.1-pro`（旗舰档） | 工作台按量 API | `20/20 (100%)` · `compiled (sdcc)` 0 报错 | 7/7 完整（ZIP `20.4 KB`） | 工程判据凝练克制，首页直指 5V I²C 上拉为首要复核项，并指出 `F1` 不能替代直流电源限流；短板：驱动模板对 `BOOT0` 调用了 GPIO 输入配置 |
| `glm-5.4`（旗舰档） | 工作台按量 API | `20/20 (100%)` · `compiled (sdcc)` 0 报错 | 7/7 完整（ZIP `18.4 KB`） | 586 行自检代码显式打印全部专用脚人工核查提示；短板：报告文档偏精简，`report.md` 未展开目标 SDK 编译差异，驱动模板同样对 `BOOT0` 做了 GPIO 配置 |
| `qwen3.8-flash`（平价档） | 工作台按量 API | `20/20 (100%)` · `compiled (sdcc)` 0 报错 | 7/7 完整（ZIP `19.7 KB`） | **平价档表现接近旗舰**：3 份文档详尽覆盖 5V I²C 电平域、LDO 隔离与缺 C 码清单，驱动模板 `sdcc` 0 报错；短板：`board_pins.h` 仅保留紧凑 20 行宏无对端注释 |
| `deepseek-v4.1-flash-1017`（平价档） | 工作台按量 API | `20/20 (100%)` · `compiled (sdcc)` 0 报错 | 7/7 完整（ZIP `23.6 KB`） | 541 行驱动模板寄存器级最扎实（`HT16K33A`/`LSM6DS3` `0x6A`/20ms 消抖），且唯一彻底禁止对 `BOOT0` 等 8 根专用脚做 GPIO 操作；短板：该次导出早于驱动 Prompt 宏裁剪，引用了本机宏 `PIN_KEY_GPIO_PORT` 导致模板跨文件联编报错（后续 Prompt 已改为对齐 `_NUM` 宏，此处保留当次联编失败记录） |

- **实测共性结论与更新说明**：
  - **验收范围**：路径 A 和四层板表中的覆盖率只统计 `board_pins.h` 与网表的信号脚匹配。宿主 C89 编译检查 `bringup_test.c`。高级驱动模板须另查专用脚操作并与头文件联编。两表均未验证目标芯片原厂 SDK 联编、烧录或上电实测。
  - **自适应参数说明**：实测中针对 `kimi-k3.1-pro` 返回不兼容请求参数报错时，客户端的自动适配处理**仅为剥离不兼容请求参数（非模型降级）**。
  - **后续 Prompt 加固**：`8f52bd2` 明确禁止对 `software_gpio: false` 的专用脚生成 GPIO 操作。加固后未重跑上述历史表项，三款旗舰模型误配 `BOOT0` 和 DeepSeek 模板联编失败的记录仍保留。
- 6 套公开样例中，只有 01–03 进入 Benchmark 离线基线。04 演示 PCB 2D 渲染与排版初筛，05、06 验证跨芯片 L4 约束与 HAL 输出保护。执行 `python benchmarks/run_benchmark.py --dry-run --out-dir outputs/bench_dry_run` 复现离线基线。按量复现与合并见[评测指南](benchmarks/README.md)。

### 路径 B：2026-12-25 V3 强门禁同口径多宿主闭卷实测表（独立记账，不计入路径 A）

> 前 8 项结果均在隔离离线测试包下由各编程宿主仅依据 `analyze --compact --json` 真实网表手写固件草稿并经 V3 强门禁 `verify` + `SDCC 4.5.0` 独立复核（**严禁并入路径 A 的厂商数、Pass@1、Token 成本或排行榜**）。仅收录磁盘具备完整可核验留证的轮次：

| 编程宿主 | 实际模型 | 样例 01 信号脚覆盖 & GPIO 映射 | V3 强门禁 `verify` & 自修复轮次 | 样例 02 / 门禁阻断 | 附加实测核验与留证说明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `Antigravity` | `Claude Sonnet 5.5 (Medium)` | `100.0% (14/14)` · `gpio_mapping 10/10` | `ok=true` (`compiled` / `sdcc`) · 首轮 `0` 轮 | 退出码 `1`（仅 `report.md`） | 手写草稿，专用脚零 GPIO 宏 |
| `Antigravity` | `Claude Opus 5.5 (Medium)` | `100.0% (14/14)` · `gpio_mapping 10/10` | `ok=true` (`compiled` / `sdcc`) · 首轮 `0` 轮 | 退出码 `1`（仅 `report.md`） | 独立目录留证，专用脚零 GPIO 宏（注：此前同目录早轮曾触发 V3 强门禁经 2 轮自修复通过，保留为门禁拦截历史备注） |
| `Codex 桌面端` | `GPT-6.3-Astra (Medium)` | `100.0% (14/14)` · `gpio_mapping 10/10` | `ok=true` (`compiled` / `sdcc`) · 首轮 `0` 轮 | 退出码 `1`（仅 `report.md`） | 同步完成 `stm32` 与 `ch32` HAL 生成正例核验通过，及将 `LED_STATUS` 篡改为 `PB0` 的反例拦截双测（双双退出码 `1` 精准报 `HAL_PORT_BIT_MISMATCH`） |
| `Antigravity` | `Orchestrator (Neon)` | `100.0% (14/14)` · `gpio_mapping 10/10` | `ok=true` (`compiled` / `sdcc`) · 首轮 `0` 轮 | 退出码 `1`（仅 `report.md`） | MCP `tools/list` 实测返回 `6` 个标准工具 |
| `WorkBuddy` | `Step-5` | `100.0% (14/14)` · `gpio_mapping 10/10` | `ok=true` (`compiled` / `sdcc`) · 首轮 `0` 轮 | 退出码 `1`（仅 `report.md`） | MCP `tools/list` 实测返回 `6` 个标准工具 |
| `WorkBuddy` | `Xiaomi MiMo-V2.6-Pro`（`.prerun_bak` 留证） | `100.0% (14/14)` · `gpio_mapping 10/10` | `ok=true` (`compiled` / `sdcc`) · 首轮 `0` 轮 | 退出码 `1`（仅 `report.md`） | 完整留存于同目录 `.prerun_bak` 备份（`board_pins.h` / `bringup_test.c` / `verify.json` / `SUMMARY.md`），经 V3 `verify` + `SDCC 4.5.0` 独立复验 `RC=0`；MCP `tools/list` 返回 `6` 个工具 |
| `WorkBuddy` | `MiniMax-M4` | `100.0% (14/14)` · `gpio_mapping 10/10` | `ok=true` (`compiled` / `sdcc`) · 首轮 `0` 轮 | 退出码 `1`（仅 `report.md`） | 独立目录留证，另完成独立交叉编译与 `PINBRIDGE_SIMULATION_ONLY` 分支均 exit 0；MCP `tools/list` 返回 `6` 个工具 |
| `WorkBuddy` | `腾讯混元 4（Tencent Hunyuan 4）` | `100.0% (14/14)` · `gpio_mapping 10/10` | `ok=true` (`compiled` / `sdcc`) · 首轮 `0` 轮 | 退出码 `1`（仅 `report.md`） | 独立目录留证，专用脚零 GPIO 宏；MCP `tools/list` 返回 `6` 个工具 |
| `Grok Build` | `Grok 4.7` | `100.0% (14/14)` · `gpio_mapping 10/10` | `ok=true` (`compiled` / `sdcc`) · 首轮 `0` 轮 | 未测 02；04 `agent-gate` P0 阻断（退出码 `1`） | 2026-12-30 基于 v0.3.1 仓外独立报告 `path_b_grok_build_20261230/grok_build_eval_report.md` 留证：样例 01 首轮 0 返工通过，另完成样例 04 `S4_PCB` P0 阻断、原生 DRC 四态拦截、`convergence` 防跳检/降阈假收敛与 `S5_FINAL` 门禁复核（严格单记路径 B，不并入路径 A 6 家 9/9） |

- **独立子目录留证说明**：上述 9 项中，第 9 项 Grok Build 基于 `dc2efc4`，未测 02，加测 04 `agent-gate`、原生 DRC、`convergence` 与 `S5_FINAL`。前 8 项均具备独立子目录完整留证（`board_pins.h` / `bringup_test.c` / `verify.json` / `ex02/report.md` / `SUMMARY.md`），路径 A 与路径 B 严格分账、绝不混算。

### 路径 B：历史多宿主验证（独立终端宿主，不计入路径 A 按量榜单）

| 宿主与模式 | 样例 | `compact` / `review` 字节（相对 `.esch2` 缩减率） | PCB 坐标初筛 | `verify` 头文件引脚覆盖 | 自检源文件宿主 C89 编译 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `Codex CLI · 路径 B 离线` | `01_normal_stm32_board` | `5,825 B / 8,662 B`（`92.55% / 88.92%`） | 无板图，跳过，0 SVG | `ok=true`，14/14，覆盖率 1.0 | `SDCC 4.5.0 compiled` |
| `Codex CLI · 路径 B 离线` | `04_pcb_layout_demo` | `3,266 B / 5,063 B`（`84.79% / 76.42%`） | 疑似重叠 1（`R2/C3`）、丝印压焊盘 1（`R3`），3 SVG | `ok=true`，6/6，覆盖率 1.0 | `SDCC 4.5.0 compiled` |

本次为路径 B 独立终端宿主验证，未指定 `--provider`，未调用付费模型 API，不计入路径 A 按量跑分。客户端探测超时，但 `offline_ready=true`，离线可用。受限宿主需确保输出及暂存目录可写。本次通过工作区暂存目录权限兼容完成生成与校验，未修改仓库源码与校验结果。

未执行 AI 实图视觉复核、未联网核验原厂数据手册，待人工确认。路径 B 的头文件覆盖和自检编译结果不涵盖高级驱动模板专用脚审查、目标芯片原厂 SDK 联编或上电实测。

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

### 路径 B · 33 套可解析工程的输出体积与耗时

34 个入口中，33 套均完成 `compact` 和 `review` 分析，0 崩溃。另 1 个旧版 `.epro` 在 `compact` 下按预期返回 `LEGACY_EPRO_UNSUPPORTED`（退出码 2），不计入分位。

| 模式 | 字节压缩比 P50 | P50 缩减率 | P90 压缩比 | 最大压缩比 | 耗时 P50 | 耗时 P90 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `compact` | **291.60×** | 99.66% | **998.47×** | 2,936.82× | **338.64 ms** | 722.73 ms |
| `review` | **169.01×** | 99.41% | **499.94×** | 828.31× | **349.67 ms** | 896.10 ms |

按原始文本与 CLI JSON 输出的 UTF-8 字节数之比计算。分格式 P50（`compact` / `review`）为 `.eprj3` 原理图 11 套 **113.53× / 71.79×**，`.epro2` 解压文本 22 套 **470.54× / 222.25×**。同进程 CLI 入口计时，每套每档各一次，不含解释器启动。字节缩减率不能直接换算成 Token 或费用。

详见[验收表中的统计口径与硬件待核项](docs/acceptance_matrix.md#三跨芯片架构--跨板型复用实证)。

### 仓外陌生工程泛化验证

4 批累计 **27 块公开陌生板离线回归 27/27 零崩溃**。该指标只统计程序是否崩溃，不能推断 0 误报或 0 电气错误。原工程未拷入主仓。

`443327e` 第 4 批修复涉及多行丝印、`DEVICE -> Footprint` 回退、底层镜像字段兼容、区分 `SDIO/SDO` 与 `PCLK/XCLK`、精确分类 `NC`/`_NC`、I²C 缺上拉提示。

---

## 跨芯片架构 / 跨板型复用实证

仓外工程仅在本地对照，来源与授权见[第三方声明](THIRD_PARTY_NOTICES.md)；16+1 块显式宽松许可开源大板全链路压测与修复账本见[开源硬件实测验证账本](docs/open_hardware_validation.md)。

> 免 `pip install` 复现前置：克隆仓库并在根目录运行下方表格命令前，Windows PowerShell 先执行 `$env:PYTHONPATH = "src"`（CMD 执行 `set PYTHONPATH=src`，macOS/Linux 在命令前加 `PYTHONPATH=src`）。

| 工程 / 板卡名称 | 芯片架构与主控 | 板卡来源与协议 | 规模与实测指标 | 复现命令 / 存证 |
| :--- | :--- | :--- | :--- | :--- |
| **`01_normal_stm32_board`** | ARM Cortex-M3 (`STM32F103C8T6`) | 本仓库内置公开样例 (`MIT`) | 21 器件 / 18 网络（按 ST/Sensirion/Winbond 手册逐脚校准 48/8/8 脚）；`14/14` 信号脚 `100%` 覆盖；`0 error / 0 warning`、`sdcc` 编译 `PASS` | `python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/ex01` |
| **`02_faulty_diagnostics_board`** | ARM Cortex-M3 (`STM32F103C8T6`) | 本仓库内置公开样例 (`MIT`) | 5 器件（R1 重号） / 7 网络；植入 5 类假连接/重名/损坏行缺陷 + 简化符号触发 `PIN_COUNT_MISMATCH`；安全门禁精准阻断（exit 1）并输出人话 `report.md` | `python -m pinbridge_eda generate examples/02_faulty_diagnostics_board --out outputs/ex02` |
| **`03_revision_v1_v2`** | ARM Cortex-M3 (`STM32F103C8T6`) | 本仓库内置公开样例 (`MIT`) | V1: 3 器件 / 5 网络 → V2: 4 器件 / 6 网络；过滤 `(+240,+240)` 平移与 `+5000` ticket 噪音；精准检出 `PA0(Pin 10)→PA1(Pin 11)` 换脚与 2 处 BOM 变更 | `python -m pinbridge_eda diff examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --out outputs/ex03` |
| **`04_pcb_layout_demo`** | STM32G030J6M6 | 纯手写 MIT 轻量合成样本（非客户端原生导出） | 10 器件 / 9 网络；离线 2D SVG 渲染与排版体检演示（异网间距风险、疑似重叠与丝印压盘各 1 处，禁止打样或上电） | `python -m pinbridge_eda pcb-view examples/04_pcb_layout_demo --out-dir outputs/pcb_demo --json` |
| **`05_riscv_ch32v203_board`** | RISC-V（CH32V203） | 纯手写 MIT 教学与门禁验证样例，禁止直接打样或通电 | `10/10` 信号脚覆盖，L4 `ch32v` 初筛 0 冲突、0 提醒 | `python -m pinbridge_eda generate examples/05_riscv_ch32v203_board --hal ch32 --out outputs/ex05 --json` |
| **`06_esp32_strapping_demo`** | Xtensa（ESP32-WROOM-32E） | 纯手写 MIT 教学与门禁验证样例，禁止直接打样或通电 | `8/8` 信号脚覆盖，L4 `esp32_classic` 提示 3 处 Strapping 风险，含 GPIO12 上拉冲突。GPIO34 纯输入脚在 HAL 中标记为 `can_output=0` | `python -m pinbridge_eda generate examples/06_esp32_strapping_demo --hal esp32 --out outputs/ex06 --json` |
| **`rev3-4layer`**（四层参考板） | **RISC-V** (`CH32V203C8T6`, LQFP-48) | 仓外参考仓库 [`using-easyeda-cli-to-design-pcb-with-ai`](https://github.com/easyeda/using-easyeda-cli-to-design-pcb-with-ai)（公开页面未检索到显式 License，未拷入主仓） | **294 器件**（基础库 30 / 扩展库 264）/ **74 网络** / `57` 内嵌库无解析告警；头文件信号脚 **20/20** 覆盖、自检源文件宿主 `sdcc` 编译 0 报错；`JLCEDA Pro 4.1.123` 在联网表 `407,558` chars、`336` 在线图元与 `doCrossProbeSelect` 高亮全通 | 脱敏实测存证见 [cli_verification.json](docs/cli_verification.json) |
| **`pix-esp32-p4`**（6 层开源板 · 原包 `.epro2` 直读实测） | **RISC-V** (`ESP32-P4NRW32X`, 7 页原理图 / QFN-104) | 立创开源硬件平台 [`li-chuang-kai-fa-ban/project_tboybngb`](https://oshwhub.com/li-chuang-kai-fa-ban/project_tboybngb) & 配套固件仓 [`BitBrow/pix-esp32-p4`](https://github.com/BitBrow/pix-esp32-p4)（硬件授权以原平台为准，配套固件仓 MIT，独立本地参照，未拷入主仓） | **7 页原理图 / 134 器件 / 80 网络 / 490 焊盘 0 焊盘网络差异 / 0 误触发告警**；`.esch2` `3,874,785` → `--compact` `11,925` chars（**压缩率 99.69%**）；直读 `.epro2` 与展开 `.eprj3` 指标一致；`generate` & `verify` 均退出码 0（`signal_coverage=100%` + `SDCC` 0 报错） | `python -m pinbridge_eda analyze ProPrj_pix-esp32-p4.epro2 --compact --json` & `generate ... --out outputs/p4` |

---

## 适用边界与异常处理证据（真实可复现 CLI 输出）

以下命令行与输出均为本地实际运行采集的真实输出片段（未做任何手写伪造）：

### 1. 正常板全链路通过（`01_normal_stm32_board`）

```powershell
$env:PYTHONPATH = "src"
python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/ex01_normal
```

```text
固件生成完成: ok=True | 信号引脚覆盖率=100.0% (14/14)
PCB 状态: 当前工程未包含 .epcb2 板图，已正常产出固件代码（跳过 PCB 检查）。
C 语法核验: PASS (compiler=sdcc, compiled=True)
  - header: outputs\ex01_normal\board_pins.h
  - source: outputs\ex01_normal\bringup_test.c
  - report: outputs\ex01_normal\report.md
```

### 2. 故障板安全门禁阻断（`02_faulty_diagnostics_board`）

```powershell
$env:PYTHONPATH = "src"
python -m pinbridge_eda generate examples/02_faulty_diagnostics_board --out outputs/ex02_faulty
```

```text
安全门禁阻断：以下风险未消除前拒绝生成固件头文件：
  - 存在 1 条 .eprj3 文件解析告警（疑似损坏或截断记录）
  - NET_CASE_MISMATCH: 检测到网络名大小写不一致（高危假连接）：VCC_3V3, Vcc_3V3
  - DUPLICATE_DESIGNATOR: 检测到重复位号 R1（共出现 2 次）
处理建议: 检测到文件解析告警或严重电气冲突。请先按诊断列表修好原理图连线或清理损坏记录；如果本地解析告警较多，也可尝试切换 --live 模式读取编辑器实时网表。
诊断报告已写出: outputs\ex02_faulty\report.md
```

上方输出块为早期版本采集示例，旧提示泛指切换 `--live`。现行版本的 `generate` 不接受 `--live`，在线核对须单独运行 `python -m pinbridge_eda analyze examples/02_faulty_diagnostics_board --live --json`（`--json` 仅用于展示结果）。

### 3. 孤立 `.eprj3` 索引文件防呆（缺少配套 `sch/` 原理图目录，不误报主控缺失）

```powershell
$env:PYTHONPATH = "src"
python -m pinbridge_eda analyze "<temp>/OrphanDemo.eprj3"
python -m pinbridge_eda generate "<temp>/OrphanDemo.eprj3" --out "<temp>/out_orphan"
```

```text
提示: 检测到当前 .eprj3 缺少同目录配套原理图文件，请保留完整工程文件夹后再打开。
工程: OrphanDemo | 器件: 0 | 网络: 0 | 未连引脚: 0 | 解析告警: 1
电气体检与诊断 (0 项):

安全门禁阻断：以下风险未消除前拒绝生成固件头文件：
  - 工程文件不完整：检测到当前 .eprj3 缺少同目录配套原理图文件，请保留完整工程文件夹后再打开
处理建议: 检测到当前 .eprj3 缺少同目录配套原理图文件，请保留完整工程文件夹后再打开（需同时包含 .eprj3 与 sch/*/*.esch2 目录），或在嘉立创EDA专业版中打开工程后直接联动。
诊断报告已写出: <temp>\out_orphan\report.md
```

### 4. 无主控 / 纯无源或转接板优雅降级（保留网表与 BOM 体检，支持 `--mcu` 兜底）

```powershell
$env:PYTHONPATH = "src"
python -m pinbridge_eda analyze "<temp>/passive_demo"
python -m pinbridge_eda generate "<temp>/passive_demo" --out "<temp>/out_passive"
```

```text
工程: PassivePowerBoard | 器件: 1 | 网络: 0 | 未连引脚: 0 | 解析告警: 0
PCB 状态: 当前工程未包含 .epcb2 板图，已跳过 PCB 检查。
识别主控: 未检测到主控 MCU（已保留网表与 BOM 体检结果；如为冷门主控可通过 --mcu "<位号>" 手动指定）
电气体检与诊断 (0 项):

提示: 未检测到主控 MCU，已保留网表与 BOM 体检结果并自动跳过固件生成；如为冷门主控可通过 --mcu "<位号>" 手动指定。
体检与 BOM 报告已写出: <temp>\out_passive\report.md
```

### 5. 无 C 编译器 / 无嘉立创客户端离线降级实测

```text
STATUS_FALLBACK: {"c_compiler_available": false, "lceda_available": false, "eda_msg": "未在本机检测到嘉立创EDA专业版/国际版 CLI（可离线使用工作台）"}
SYNTAX_FALLBACK: {"ok": true, "compiler": null, "compiler_checked": false, "compiler_output": "", "errors": []}
```

---

## v0.4.0 单元测试与验证范围

| 回归范围 | 结果 |
| --- | --- |
| 当前回归套件（47 个模块） | 1091 项单测，验收目标 `1091/1091` |
| 新增回归模块 | `test_evidence_and_coverage.py`（证据与解析覆盖率 10 项）、`test_requirements_guard.py`（需求清单守卫 22 项）、`test_fault_case_registry.py`（CASE-001 至 CASE-013 永久故障回归 13 项） |
| CLI 与环境 | CLI 28 项、doctor 2 项 |
| 板级接口与签核 | 接口审计 35 项、PCB 深度体检 89 项、收敛账本 31 项、宿主门禁 53 项、离线 HTML 报告 11 项 |
| 原理图渲染与驱动极性 | 离线原理图 SVG 渲染 25 项、晶体管开关极性与 STC51 关断电平 14 项 |
| 本地工作台 | Web 接口与交互 58 项、需求与监督 9 项（`test_web_gate_supervision.py`）、服务结构 4 项、前端结构 8 项 |
| 画板返工单与打包 | 三端返工单及链接写入保护 33 项，打包与桥接壳 6 项 |
| 其中红队回归专项（棒 7 核心层 + 棒 9 接口与服务层） | 核心解析 / PCB / Diff / 拓扑 53 项 + 模型客户端 / MCP / 桥接 / 引脚确认 / 固件与 Web 服务 37 项 |
| 其中八个专项模块 | 原理图图面 35 项、主控引脚连接预演 20 项、Pages 展台 32 项、真实 PCB 几何边界 14 项、拓扑结构 1 项、L4 引脚约束 38 项、固件结构 4 项、跨芯片校验边界 39 项 |

表中统计 unittest 发现的测试用例数。Windows 便携包测试需要 PowerShell 允许调用脚本解析器。实测范围和待复验项见[验收表](docs/acceptance_matrix.md)。

- **原理图标题栏**。仅检查器件和端口中心。图框缺失、旋转、镜像或标题栏包围盒不可信时跳过。仍需人工确认器件轮廓、导线和文字是否遮挡标题栏。
- **PCB 几何**。隔离 `.epcb2` 图页，改进板框拼接与稀疏封装的凸包判断。47 页参考板的本体疑似重叠误报减少 84.6%，剩余 12 条仍需原厂 DRC 终审。
- **[零 CDN 在线交互展台](https://yuki-z1.github.io/pinbridge-eda/)** 支持切换并复制样例 02、04 的脱敏返工单。「PCB 定位」展示整板、局部图、8 项 PCB 深度体检和 4 项原理图图面检查。「实证评测」列出 [16 块宽松许可开源大板](docs/open_hardware_validation.md) 的 17 个检查入口。按账本汇总，间距阈值从 4.5 调至 4.0 mil 时风险提示由 318 条降至 61 条。
- 工作台前端在 `web/static/` 平铺 9 个功能脚本和启动入口 `app.js`。`index.html` 先加载 `app_core.js`，各模块通过 `window.PinBridgeUI` 共享状态，最后由入口绑定事件。无需安装前端依赖或运行构建工具。
- **核心模块**。Wave 1 与 Wave 2 将拓扑分析、工作台服务和固件生成分别拆到 `topology/`、`web/services/` 和 `firmware/`，保留原有导入入口。详见[系统架构](docs/architecture.md)。
- **L4 引脚约束**覆盖 [25 个 MCU 家族/子系](docs/KNOWN_LIMITATIONS.md#l4-引脚约束)，包括立创生态中的 GD32F470、STM32F1、STM32G0、MSPM0 及 CH32V、AT32、STC（`stc8h_stc32g` 已并入 `STC12/15`）等。启动、调试、下载复用和 5 V 上拉风险均需按具体料号复核。
- **Diff** 分六桶统计高风险换脚、料号失配、立创 C 码变更、封装变更、阻容值变更和已忽略平移。

### 性能与硬件验证

- **对抗压测与大规模 PCB 性能实测**：隔离沙盒执行 **255 组** 4 路只读对抗 Fuzzing（C 宏/门禁/HAL、畸形工程/拓扑/Diff、PCB 几何奇异点、MCP/Web 状态机），轻量内存变异测试 **`10/10` 杀死（0 存活盲区）**，击穿的 P0 与高确定性 P1 均已最小外科修复并固化为回归单测；合成 **500 / 1,000 / 2,000 / 5,000** 器件大板的 2D PCB 检查耗时为 `0.3563s / 0.7613s / 1.7325s / 3.6651s`（峰值内存 `0.578 / 1.195 / 2.182 / 6.145 MB`，对数拟合斜率 **`1.022`**，近似严格线性扩展）。
- **5 套独立 HAL 工具链验证分级口径**：`generic` 已通过宿主 `SDCC 4.5.0` 实编；`stc51` 已通过宿主 `SDCC 4.5.0` 实编及 `STC89C52RC` **旧样板 L6 实板串口闭环**；`stm32`（`STM32F103C8T6`）与 `ch32`（`CH32V203C8T6`）均已完成 **L5 目标平台交叉编译与全量链接**（产出 `.elf`/`.bin`，未实物烧录）；`esp32`（`ESP32-C3` + 经典 `ESP32` `GPIO34` 反例）已完成 **`L5-compile` 目标交叉编译对象实证**（真实 `riscv-none-elf-gcc` + 官方 Apache-2.0 `espressif/esp-idf v5.4` 公开头文件 `-c` 实编通过，**未做全量 ESP-IDF ROM 链接与实物烧录**）。

> **STM32 L5 目标工具链实证（非实板通电）**：`examples/01_normal_stm32_board`（`--hal stm32`）搭配仓外官方 `STMicroelectronics/STM32CubeF1` 驱动，3 个应用源文件（`bringup_test.c`、`hal/stm32_hal.c`、`l5_app/main.c`）在 `arm-none-eabi-gcc 14.2.1`（`-std=c99 -O2 -Wall -Wextra`）下零错误零警告编译通过，目标平台链接成功产出 `firmware.elf`（`19,736 B`）与 `firmware.bin`（`6,196 B`，`text=6176`/`data=20`/`bss=1752`，`HAL_GPIO_Init` 与 `HAL_I2C_IsDeviceReady` 已真实链接），保留 5 条已知链接器警告（4 条标准 `newlib-nano` 桩函数 `_close`/`_lseek`/`_read`/`_write` + 1 条 `RWX LOAD` 段警告，完整记录于 [build.log](docs/hardware_validation/stm32f103/build.log) / [validation.md](docs/hardware_validation/stm32f103/validation.md)；**L5 链接通过 ≠ L6 实物板上电通过**，主仓未拷入 ST 官方源码）。

> **CH32V203 L5 RISC-V 交叉编译链接实证（非实板通电）**：仓外 MIT 最小验证板（`CH32V203C8T6` LQFP-48，`--hal ch32`，`8/8` 覆盖）搭配仓外 `openwch/ch32v20x`（commit `b375bbb`，无显式顶级 License，未拷入主仓），3 个应用源文件在 `xPack riscv-none-elf-gcc 14.2.0`（`-march=rv32imac_zicsr_zifencei -mabi=ilp32 -std=gnu99 -O2 -Wall -Wextra`）下零错误零警告编译通过，链接产出 `firmware.elf`（`13,252 B`）与 `firmware.bin`（`3,884 B`，`text=3884`/`data=0`/`bss=2108`，0 链接警告，`pinbridge_bringup_run`/`GPIO_Init`/`RCC_APB2PeriphClockCmd`/`I2C_GenerateSTART`/`I2C_CheckEvent` 均已真实链接；详见 [build.log](docs/hardware_validation/ch32v203/build.log) / [build_summary.json](docs/hardware_validation/ch32v203/build_summary.json) / [validation.md](docs/hardware_validation/ch32v203/validation.md)）。

> **ESP32 `L5-compile` 目标交叉编译对象实证（非全量 ROM 链接、非实板通电）**：仓外 MIT 验证板 `ESP32-C3FH4`（`--hal esp32`，`7/7` 覆盖）搭配仓外官方 `espressif/esp-idf v5.4` 公开头文件（`Apache-2.0`，未拷入主仓），在 `xPack riscv-none-elf-gcc 14.2.0`（`-march=rv32imc_zicsr -mabi=ilp32 -std=gnu99 -O2 -Wall -Wextra -c`）下编出 `c3_bringup_test.o`（`text=998`）与 `c3_esp32_hal.o`（`text=937`/`bss=52`），0 错误、0 条 PinBridge 警告与 0 条 `driver/i2c.h` 弃用警告，并精确绑定 `gpio_config`/`gpio_set_level`/`gpio_get_level`/`i2c_master_get_bus_handle`/`i2c_master_probe`/`vTaskDelay`；同步完成经典 `ESP32-WROOM-32E` `GPIO34` 纯输入脚接 LED 三层拦截反例（L4 门禁、生成期 `can_output=0` 与防篡改双阻断；详见 [build.log](docs/hardware_validation/esp32/build.log) / [build_summary.json](docs/hardware_validation/esp32/build_summary.json) / [validation.md](docs/hardware_validation/esp32/validation.md)）。

### 实板验证小结（STC89C52RC 旧样板 L6 脱敏闭环，与 STM32 L5 分开记账）

> 本地脱敏样板实机串口存证，原私板工程与二进制不随公开仓分发；以下结果仅记在 `STC89C52RC` 样板名下，与上方 `STM32F103C8T6` L5 交叉编译链接实证严格分账（脱敏档案：[serial.log](docs/hardware_validation/stc89c52rc/serial.log) / [build_summary.json](docs/hardware_validation/stc89c52rc/build_summary.json) / [validation.md](docs/hardware_validation/stc89c52rc/validation.md)）。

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

## 目录结构

```text
pinbridge-eda/
├── .github/workflows/ci.yml       # 离线检查、展台防漂移与单元测试
├── AGENTS.md                      # Agent / Harness 入口速查（白名单/黑名单与跨目录调用）
├── THIRD_PARTY_NOTICES.md          # 许可与仓外工程来源
├── start_workbench.bat            # Windows 一键启动本地工作台（免 pip install，UTF-8）
├── setup_tools/                   # 可选组件安装脚本
│   ├── 一键安装_C编译器_SDCC.bat
│   └── 查看环境与依赖说明.txt
├── benchmarks/
│   ├── README.md                  # 多厂商分层横向评测说明
│   ├── models_matrix.example.json # 12 个提供方 ID、17 项双档示例评测矩阵（CLI bench --list-providers 输出 12 个提供方 ID）
│   ├── results/                   # 路径 A 公开评测存证（benchmark_report.md / summary.json / traces/）
│   └── run_benchmark.py           # 分层跑分脚本（压缩率/Pass@1/自修复/trace.json）
├── docs/
│   ├── assets/                    # README 网页工作台实景截图（无敏感信息）
│   ├── hardware_validation/       # L5/L6 纯文本脱敏实证日志、JSON 与自动化边界报告（无照片/二进制）
│   ├── open_hardware_validation.md # 16+1 块宽松许可开源大板全链路只读压测与修复账本（脱敏）
│   ├── cli_verification.json      # 脱敏 CLI、在线网表/DRC 与画布高亮实测存证
│   ├── proposal.md                # 项目立项方案与技术规划
│   ├── acceptance_matrix.md       # 目标验收表（G1-G5）
│   ├── KNOWN_LIMITATIONS.md       # 已知限制与验证边界
│   ├── architecture.md            # 系统分层架构说明
│   └── video_plan.md              # 演示视频分镜与实拍脚本
├── examples/                      # 6 套公开样例，01–03 进入评测基线
│   ├── README.md                  # 样例复现指南
│   ├── 01_normal_stm32_board/     # 样例一：正常 STM32F103 多外设板
│   ├── 02_faulty_diagnostics_board/ # 样例二：含假连接/冲突/损坏行的故障板
│   ├── 03_revision_v1_v2/         # 样例三：V1->V2 噪音过滤与改版 Diff 工程
│   ├── 04_pcb_layout_demo/        # 合成 PCB 演示
│   ├── 05_riscv_ch32v203_board/   # CH32V203 RISC-V，ch32v，10/10 信号脚
│   └── 06_esp32_strapping_demo/   # ESP32-WROOM-32E，esp32_classic，8/8 信号脚
├── scripts/build_pages_demo.py    # 从公开样例构建交互展台
├── site/index.html                # 自包含 GitHub Pages 页面
├── skills/
│   └── pinbridge-eda/
│       └── SKILL.md               # Agent Skill 规范说明书
├── packaging/                     # Windows 免安装便携包构建脚本与说明（基于官方 Python Embeddable）
├── extensions/
│   └── easyeda-pro/               # 仅限回环地址的中立轻量桥接骨架与 MCP 配置模板
├── src/
│   └── pinbridge_eda/
│       ├── __init__.py
│       ├── __main__.py            # python -m pinbridge_eda 入口
│       ├── agent_workflow.py      # 阶段门禁与证据账本
│       ├── check_status.py        # 检查执行状态
│       ├── evidence.py            # 工程指纹与证据核对
│       ├── requirements.py        # 原始需求与功能保持
│       ├── cli.py                 # CLI（agent-gate/check-evidence/req-init/doctor/probe/pcb-view/sch-view/review-pack/convergence/report/analyze/generate/verify/diff/highlight/bench/web/mcp）
│       ├── cli_probe.py           # 本机 lceda-pro CLI 环境与 API 探测
│       ├── convergence.py         # 返工账本与 SVG 收敛图
│       ├── html_report.py         # 离线单文件 HTML 签核报告
│       ├── diff_engine.py         # 改版语义 Diff 引擎与 Unified Diff 补丁生成
│       ├── eda_bridge.py          # lceda-pro 会话、在线网表、DRC 与画布高亮桥接
│       ├── eprj3_parser.py        # .eprj3 多文档容器最终一致性解析器（含孤立索引防呆）
│       ├── epro2_loader.py        # .epro2 / .epru 原生安全加载与临时目录托管展开器
│       ├── firmware_gen.py        # 固件生成兼容门面
│       ├── firmware/              # Wave 2 合并后的固件生成子包
│       │   ├── storage_and_gate.py # 文件写入与分级门禁
│       │   ├── topology_plan.py    # 引脚与自检计划
│       │   ├── renderers.py        # 头文件、自检代码与报告渲染
│       │   ├── pipeline.py         # 生成、校验与结果汇总
│       │   └── _facade_deps.py     # 门面依赖解析
│       ├── hal_adapters.py        # 独立 HAL 适配层（generic/stm32/stc51/esp32/ch32 与 .new 防覆盖保护）
│       ├── l4_pin_constraints.py  # L4 声明式引脚约束规则库（25 个 MCU 家族/子系 + 通用回退）
│       ├── llm_client.py          # 零依赖多厂商模型客户端（OpenAI/Anthropic、sk-sp- 错配拦截与高级功能 Prompt）
│       ├── mcp_server.py          # 零依赖标准 stdio MCP Server（JSON-RPC 2.0 双帧，6 工具 + 3 Prompt）
│       ├── pcb_deep_rules.py      # PCB 间距、板边、电源线宽与主控去耦、晶振距离
│       ├── pcb_layout.py          # PCB 布局初筛与 SVG 渲染
│       ├── pin_overrides.py       # 工程外五元组引脚确认持久化（改版变化自动失效重提示）
│       ├── pinout_preview.py      # 主控引脚与外设连接说明、L4 标记及交互 SVG
│       ├── topology_engine.py     # 拓扑兼容门面与命令行入口
│       ├── topology/
│       │   ├── netlist_builder.py   # 单页连线与跨页合并
│       │   ├── signal_rules.py      # 网络与引脚角色
│       │   ├── mcu_classifier.py    # 主控评分与引脚映射
│       │   ├── polarity_analyzer.py # 端接与有效电平
│       │   ├── diagnostics_rules.py # 原理图诊断
│       │   ├── interface_rules.py   # 四类板级接口审计
│       │   └── project_analysis.py  # 工程分析与通电审查汇总
│       ├── repair_brief.py        # 汇总原理图、L4 和可选 PCB 初筛，生成脱敏画板返工单
│       ├── sch_layout_rules.py    # 同页符号重叠、网络标签互叠/压器件与图框初筛
│       ├── sch_render.py          # 原理图分层 SVG、疑点裁剪与只读会话
│       ├── verifier.py            # 引脚网表一致性门禁与 C 编译器语法检查
│       └── web/                   # 本地工作台
│           ├── server.py          # HTTP 路由
│           ├── static/            # 零构建前端，9 个 app_*.js 与启动入口 app.js
│           ├── service.py         # 工作台服务兼容门面
│           └── services/
│               ├── environment.py       # 本机环境与状态
│               ├── models_store.py      # 模型配置与发现
│               ├── analysis_pcb.py      # 体检、PCB 与 SVG
│               ├── report_convergence.py # 会话快照与签核报告下载
│               ├── gate_supervision.py  # 需求清单、证据核对与阶段门禁
│               ├── firmware_pipeline.py # 固件生成与校验
│               ├── export_diff_bridge.py # 导出、改版与画布高亮
│               └── _facade_deps.py      # 门面依赖解析
├── tests/                         # 47 个模块（1091 项单测）
├── .gitignore
├── LICENSE                        # MIT 开源协议
├── pyproject.toml
└── README.md
```

---

## 命令行速查（免 `pip install`）

首次使用可先运行 `pinbridge doctor`。该命令零弹窗、零第三方依赖，仅离线检查可选工具链与 MCP stdio 能力，不拉起 `lceda-pro` 客户端。需要验证编辑器连通性时再运行 `probe`。

`probe --json` 退出码 `1` 且 `offline_ready: true` 表示可选客户端缺失或在线探测超时/未通过。结合 `cli_path`、`doctor`、`sch_netlist_api` 判断，离线核心链路仍可用。`analyze` 退出码 `2` 仅当 `code == "MULTI_PROJECT_PARENT_DIR"` 时进入多工程发现分流，读取 `discovered_projects` 与可选的 `suggested_diff_pairs`。

交付草稿前，`verify --json` 必须同时满足 `ok == true`、`verification.signal_coverage == 1.0`、`verification.errors == []`、`syntax_check.errors == []`，且 `verification_level` 为 `"compiled"` 或 `"static_only"`。如实报告级别，前者表示本机 C 编译器校验通过，后者仅静态检查，不计入真实编译通过统计。`"failed"` 禁止交付。

在线核对请先在客户端打开目标工程，再运行 `python -m pinbridge_eda analyze "<工程路径>" --live --json`，核对 `live.session_id`、`live.has_netlist` 和 `live.errors`。`generate` 无 `--live` 参数。`diff --highlight` 匹配 V2 工程。找不到匹配会话时，在线分析报错，Diff 保留离线结果并标记 `live_highlight.skipped=true`。退出码 0 只说明 Diff 完成。显式指定 `--session <id>` 会跳过工程匹配，请先核对会话。

DeepSeek 按量调用前在本地环境设置 `DEEPSEEK_API_KEY`，不要将密钥写入仓库。

> 前置条件：Python >= 3.10（零第三方依赖）。随 `v0.4.0` 发布上线后也可执行 `pip install pinbridge-eda`（零第三方依赖）直接使用 `pinbridge` 命令；开箱运行公开样例请在克隆后的仓库根目录配合 `PYTHONPATH=src` 直跑，或执行 `pip install -e .`（标准 wheel 仅含运行包体、不含仓库根 `examples/`）；完成安装后可用 `pinbridge` 替代 `python -m pinbridge_eda`。

```powershell
$env:PYTHONPATH = "src"

# 零弹窗离线诊断
python -m pinbridge_eda doctor --json

# 1) 运行全量单元测试
python -m unittest discover -s tests -p "test_*.py" -v

# 2) 探测本机 lceda-pro CLI 与 API 环境
python -m pinbridge_eda probe --json
python -m pinbridge_eda analyze examples/01_normal_stm32_board --review --json
python -m pinbridge_eda analyze examples/04_pcb_layout_demo --pcb-view-dir outputs/pcb_review --json
python -m pinbridge_eda pcb-view examples/04_pcb_layout_demo --out-dir outputs/pcb_demo --json
python -m pinbridge_eda bench --list-providers

# 3) 解析 .eprj3 工程或网页导出的 .epro2 文件并执行假连接体检（--compact 跳过大坐标与全量清单供 AI 快速取数；不加则为完整审查 JSON）
python -m pinbridge_eda analyze examples/01_normal_stm32_board --compact --json
python -m pinbridge_eda analyze ProPrj_board.epro2 --compact --json
python -m pinbridge_eda analyze "<工程目录>" --mcu U1 --live

# 4) 生成 board_pins.h、bringup_test.c 与 report.md（可选 --hal generic|stm32|stc51|esp32|ch32、--pcb-view-dir 与 --provider）
python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/ex01_normal
python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/ex01_stm32 --hal stm32
python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/ex01_stc51 --hal stc51
python -m pinbridge_eda generate examples/04_pcb_layout_demo --out outputs/ex04_pcb --pcb-view-dir outputs/pcb_review
python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/ex01_llm --provider deepseek

# 5) 外部编程宿主编写固件后，一键过引脚网表与 C 编译校验
python -m pinbridge_eda verify examples/01_normal_stm32_board --header outputs/ex01_normal/board_pins.h --source outputs/ex01_normal/bringup_test.c

# 6) 对比 V1/V2 工程改版语义差异，输出补丁（或 --report-only 仅出报告）并在编辑器中联动高亮
python -m pinbridge_eda diff examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --out outputs/ex03_diff
python -m pinbridge_eda diff examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --out outputs/ex03_report --report-only
python -m pinbridge_eda diff examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --out outputs/ex03_diff --highlight

# 7) 启动零第三方依赖本地网页工作台（Windows 也可直接双击 start_workbench.bat）
python -m pinbridge_eda web --host 127.0.0.1 --port 8765

# 8) 启动零第三方依赖标准 stdio MCP Server（NDJSON / Content-Length 双帧）
python -m pinbridge_eda mcp
```

## 已购编程订阅用户的授权接入与使用边界

优先使用厂商允许的交互式编程宿主。工作台直连仅适用于厂商明确授权的客户端和使用方式，实际额度及费用以对应套餐规则为准。订阅凭据和专属端点禁止参与路径 A 跑分。

系统内置 `sk-sp-` 错配拦截：检测到 `sk-sp-` 订阅密钥填写到按量计费地址时，工作台与客户端会在请求发出前硬阻断并提示改填订阅专属地址。

## 安全与隐私说明

**编译通过不等于安全通电放行。** 打样前请查阅[已知限制与验证边界](docs/KNOWN_LIMITATIONS.md)，核对 HAL 实证等级、原厂 DRC 和具体料号的数据手册。

离线确定性解析默认在本地完成，仅读取指定工程，不扫描用户个人工程目录。主动开启模型功能后，任务所需的工程网表摘要、器件名、网络名、代码和诊断信息会发送至所选模型服务商。禁止向未授权模型提交商业或保密工程。导出的轨迹、报告与截图可能含工程设计信息，公开分享前须人工复核。

离线或无法核查原厂 PDF 时继续主流程，报告须显式声明「未联网核验原厂数据手册，待人工确认」。

- **凭据安全**：所有大模型 API Key 仅保存在本机用户目录 `~/.pinbridge-eda` 或环境变量中，绝不写入源码、日志或版本库；公开测试存证（[cli_verification.json](docs/cli_verification.json)）均已做脱敏处理。
- **工程外确认数据**：人工引脚确认与排除记录（`pin_overrides`）同样保存在工程外本机用户目录 `~/.pinbridge-eda` 中，绝不污染原始 `.eprj3` 工程目录。
- **编辑器会话隔离**：仅对临时测试会话执行 `close --destroy`，绝不关闭用户手动打开的编辑器窗口。

## 反馈与安全提醒

- 欢迎提交 Issue、实测反馈，或提供**多页开源 `.eprj3` 工程**协助下一阶段大板压测。
- **公开提交 Issue 或分享截图时，严禁附上任何 API 密钥、登录凭据或未脱敏的私人/商业工程**。

## 开源协议与致谢

- 本项目为个人独立开源参赛作品，基于 [MIT License](LICENSE) 开源，**非嘉立创 / EasyEDA 官方出品**。
- 仓外参考工程、可选软件和模型服务范围见[第三方声明](THIRD_PARTY_NOTICES.md)。

## 书面定位与社区 FAQ

**与官方 CLI 和专用 Agent 如何配合？** 官方工具侧重原生编辑器与实时设计上下文。PinBridge-EDA 用跨宿主 `SKILL.md` 和确定性 CLI/JSON 离线直读 `.epro2` / `.eprj3`，剪枝上下文，再独立核对网表和 C 编译结果。两者可共存互补。

参见[与 AI 画板工具互补的四条路线和实测账本](docs/upstream_ai_workflow.md)，了解如何用返工单修正复位网、核对改版补丁并编译固件草稿。

**为什么 verify 和本机 C 编译通过后仍不能直接打样或通电？** 网表校验只确认代码与图纸一致，宿主编译只检查相应编译环境。仍须核验原厂数据手册、完成目标 SDK 编译、原生 DRC、人工硬件审查和实板验证。

**没有 API Key、客户端或 C 编译器能做什么？** 可离线解析、诊断、生成草稿、静态校验、比较改版和渲染 PCB 图面。

**为什么两条路径分表？** 路径 A 在统一调用条件下统计按量 API 表现。路径 B 包含宿主交互与改写，调用条件和成本口径不同，合并会扭曲通过率与费用。


## chunked 离线回归与真机边界

工作台支持 HTTP/1.1 chunked 请求体，优先于 Content-Length，校验分块格式和 2MB 上限。面板对在线服务的 400/422 业务错误保持已连接并展示原因。离线用例覆盖多块中文、扩展、trailer、超限及损坏报文。当前为本地测试 UUID；新版 chunked 真机闭环待用户重启工作台后手工复测，离线回归不等于真机验收。

## 可选线宽与目标编译检查

`pcb-view` 和 `analyze --pcb-view-dir outputs/pcb` 支持 `--min-power-mil`（默认 8）和 `--min-signal-mil`（默认关闭），范围均为 0.5–100 mil。启用信号检查后，`PCB_SIGNAL_TRACE_THIN` 按网络和板面汇总为 P1，定位最窄段。MCP 和 Web 使用同名下划线参数。

`verify --target-compile` 按 `--hal` 或主控型号选工具链，优先编译 `--hal-source`，否则编译 `--source`。单独查看 `target_compile.status`。缺工具链或 SDK 头文件不阻断宿主校验，编译错误会阻断。目标对象编译通过仍需核对芯片配置、链接和实板行为。
