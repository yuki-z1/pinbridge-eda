# PinBridge-EDA

#嘉立创EDA AI生态热身赛

> 项目仓库（个人开源参赛作品，非嘉立创 / EasyEDA 官方出品）：<https://github.com/yuki-z1/pinbridge-eda>
> 🎬 演示视频（B 站 `BV1krCizAE5V`）：<https://www.bilibili.com/video/BV1krCizAE5V/>

面向 **嘉立创EDA专业版（`.eprj3` 工程目录 + 原生直读网页另存 `.epro2`/`.epru` 压缩包 + `lceda-pro` CLI / 扩展 API）** 的嵌入式 **AI Agent** —— 让大模型基于真实原理图与 PCB 拓扑，完成**上电前电气风险核查、板级引脚与试机代码生成、外设驱动参考草稿、BOM 贴片省费分析与硬件改版影响排查**（与“AI 从零画板工具”互补，专治画完原理图后“不敢直接上电、手抄引脚易错、改版后固件脱节”三大痛点）。

## 快速选择使用方式

| 使用方式 | 适合谁 | 从哪里开始 |
| :--- | :--- | :--- |
| **本地网页工作台（双击 `start_workbench.bat`）** | 偏好图形界面、通过按量 API 或订阅制端点直连大模型的开发者 | 参考下方「方式一」下载解压并双击启动，在「模型设置」配好模型即用 |
| **Agent Skill（`SKILL.md` 接入现有 AI 客户端）** | 已在使用 `dsh` / WorkBuddy / Antigravity / OpenAI Codex / Claude Code 的用户 | 见下方口令与「方式二」，让 AI 先只读 `AGENTS.md` 与 `skills/pinbridge-eda/SKILL.md` |

---

## 它能帮你的 AI 做什么

| 核心任务 | AI 基于真实网表产出的工程交付物 |
| :--- | :--- |
| **1. 板级固件与中文诊断报告** | 生成带 `@pinbridge` 锚点的引脚头文件 `board_pins.h`、ANSI C 自检代码 `bringup_test.c`、中文体检报告 `report.md` 及核验轨迹 `verify_trace.log` |
| **2. 上电前电气风险核查** | 结合电平域与供电器件拓扑，排查 5V I²C 接 3.3V 引脚耐压、上下拉/去耦缺失、LDO 与保险丝隔离及专用硬件脚保护清单（标注仅供参考，通电与打样前需人工复核） |
| **3. 外设驱动参考草稿** | 依据传感器/外设真实型号、总线极性与 `board_pins.h` 宏输出寄存器级初始化草稿，并严格禁止对 `BOOT0`/`NRST`/`SWD`/USB 等专用硬件脚做 GPIO 操作 |
| **4. BOM 贴片省费与改版排查** | 统计嘉立创基础库/扩展库占比并给出阻容合并与替代建议；在 V1→V2 改版中精准抓出主控换脚、换封装忘改立创 C 码（`FOOTPRINT_LCSC_MISMATCH`）并产出 `board_pins.patch` |
| **5. 12 家厂商多模型稳定兼容** | 零第三方依赖支持 OpenAI 兼容与原生 Anthropic 协议，覆盖 OpenAI、Google、Anthropic 与 9 家国产厂商；在 `examples/01` 实测 6 家厂商全员首轮通过、在 294 器件真实四层板上实测旗舰与平价模型全员达成 `20/20` 引脚覆盖与 `SDCC` 0 报错 |

---

## 为什么更快、更省、更准：项目内置小工具

PinBridge-EDA 为大模型配备了一组**专供 AI 调用的确定性小工具（帮 AI 省 Token、省时间、防编造引脚）**：

1. **`.eprj3` / `.epro2` 原生解析与分级网表压缩**：原生支持直接读取 `.eprj3` 文件夹工程与嘉立创专业版网页另存的 `.epro2`（含 `.epru`）压缩包（免手动客户端转 `.eprj3`，内置防 Zip Slip、大文件与加密/损坏拦截及系统临时目录自动清理），剥离图元坐标与冗余电源连线，将 **294 器件 4 层板**压至 **`~7.8 KB`**，将 **7 页 134 器件 6 层板 `pix-esp32-p4`** 原始原理图（`3,874,785` chars）压缩至 **`11,925` chars（压缩率 99.69%）**，大幅降低上下文消耗与响应耗时。
2. **结构化预检与改版降噪**：调用模型前先执行确定性预检，提前暴露大小写假连接（`NET_CASE_MISMATCH`）、重名位号（`DUPLICATE_DESIGNATOR`）、孤立 `.eprj3` 索引、脚数不匹配（`PIN_COUNT_MISMATCH`）、离线 PCB 焊盘比对（`pcb_consistency`）及改版换封装忘改 C 码（`FOOTPRINT_LCSC_MISMATCH`）；改版对比自动剔除平移、旋转与 `ticket` 编号噪音。
3. **引脚网表一致性核验 + 本机 `SDCC`/`GCC` 编译门禁打回自修复**：模型生成代码后由确定性门禁逐行核对 `PIN_*_NUM` / `net=` 覆盖率与语法编译，首轮若编造或漏写引脚即精确打回报错触发模型自修复，全过程落盘为 `verify_trace.log` 与 `llm_trace.json`。
4. **接入嘉立创官方 CLI（`4.1.123+`）**：检测到本机安装 `lceda-pro` 时，可通过官方扩展接口拉取在线网表、执行 `SCH_Drc.check`，并调用 `SCH_SelectControl.doCrossProbeSelect` / `doSelectPrimitives` 在编辑器画布中直接高亮定位问题器件。

---

## 直接这样告诉你的 AI 助手

> 接入提示：请先让 AI 只读根目录 [AGENTS.md](AGENTS.md) 与 [skills/pinbridge-eda/SKILL.md](skills/pinbridge-eda/SKILL.md)（免 `pip install`，严禁先扫描 `src/`、`tests/`、`benchmarks/`、`docs/`），再按下方场景直接复制口令发给你的 AI 客户端：

1. **查上电风险与 BOM 省费**：
   ```text
   请先只读 PinBridge-EDA 仓库的 AGENTS.md 和 skills/pinbridge-eda/SKILL.md（不要扫描 src/ 或 tests/），对本地工程 <填入工程路径> 运行 review/analyze 体检，重点核查 5V/3.3V 电平耐压、去耦/上拉、专用脚保护与立创基础库/扩展库省费替换建议，并把报告写到独立输出目录。
   ```
2. **生成板级固件并自动过网表与编译核验**：
   ```text
   请先只读 PinBridge-EDA 仓库的 AGENTS.md 和 skills/pinbridge-eda/SKILL.md，读取本地工程 <填入工程路径> 的精简网表与极性摘要，在独立输出目录编写或生成带 @pinbridge 锚点的 board_pins.h 与 ANSI C bringup_test.c，并连续调用 pinbridge verify 直到 100% 覆盖与 C 编译检查全部通过。
   ```
3. **硬件改版排查换脚与换封装忘改立创 C 码**：
   ```text
   请先只读 PinBridge-EDA 仓库的 AGENTS.md 和 skills/pinbridge-eda/SKILL.md，用 pinbridge diff 对比 <V1 工程路径> 和 <V2 工程路径>（过滤平移与 ticket 噪音），排查主控引脚变更、BOM 变更以及换封装却忘改立创 C 码（FOOTPRINT_LCSC_MISMATCH）的风险，并在独立目录输出 diff_report.md 与 board_pins.patch。
   ```

---

## 方式一：本地网页工作台使用（零命令行、直连模型 API）

1. **第 1 步（下载）**：[点击直接下载 PinBridge-EDA 压缩包](https://github.com/yuki-z1/pinbridge-eda/archive/refs/heads/main.zip)，也可以点击本页右上角绿色 **`<> Code`** 按钮 → **`Download ZIP`** 下载。
2. **第 2 步（解压）**：解压到纯英文路径文件夹（如 `D:\pinbridge-eda`，需本机已安装 Python 3.10+）。
3. **第 3 步（双击启动与配置模型）**：双击 **`start_workbench.bat`** 自动打开本地网页工作台（macOS / Linux 运行 `PYTHONPATH=src python3 -m pinbridge_eda web`），在「模型设置」填写或选择你的模型（支持按量 API 及订阅制专属端点）即可开展 AI 体检、全套代码与报告生成及 3 项高级并发审查；如需解锁本机 C 代码真机编译门禁，可按页面提示双击 `setup_tools\一键安装_C编译器_SDCC.bat`。

---

## 方式二：我有本地 AI 助理（Agent Skill 一句话调用）

> **AI Agent / Harness 核心 4 条硬规则（必看，不折叠）**：
> 1. **免 `pip install` 零依赖部署**：未克隆先 `git clone --depth 1 https://github.com/yuki-z1/pinbridge-eda.git`（仅需 Python 3.10+ 标准库，**严禁 `pip install`**）。
> 2. **只读入口白名单，严禁先扫源码**：克隆后**必须先读根目录 `AGENTS.md`，再读 `skills/pinbridge-eda/SKILL.md`；严禁先读或递归扫描 `src/`、`tests/`、`benchmarks/`、`docs/`、`setup_tools/`**。
> 3. **跨目录黑盒 CLI 用法**：无需拷贝用户板子，直接设 `PYTHONPATH="<仓库路径>\src"`（Linux/macOS 为 `PYTHONPATH="<仓库路径>/src"`）调用 `python -m pinbridge_eda analyze "<工程路径>" --compact --json`，所有产物写入独立输出目录，绝不改动原始工程。
> 4. **缺件先询后装，离线不阻断**：缺 `sdcc`/`gcc`/`clang` 或 `lceda-pro` 时不得擅自安装，继续走完基础工具链流程，并用简洁人话询问用户是否需要安装。

- 搭配上方中文口令，把仓库地址 `https://github.com/yuki-z1/pinbridge-eda` 与本地 `.eprj3` 工程目录（或网页另存的 `.epro2` 文件路径）发给你的 AI 助理即可直接复用（使用个人对话额度或 Coding Plan / Token Plan 时无需在网页填写密钥）。

<details>
<summary>点击展开 AI Agent / Harness 详细接入说明</summary>

> **如果你是 AI Agent（DeepSeek Harness `dsh`、WorkBuddy、Antigravity、OpenAI Codex、Claude Code 等），用户刚把这个 GitHub 仓库发给你，请直接按下面 4 步在用户电脑部署并推进后续硬件流程：**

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
   - 正常板在独立输出目录编写或升级带 `@pinbridge` 注解的 `board_pins.h` 与 ANSI C `bringup_test.c` 后，**必须**运行 `verify "<工程路径>" --header ... --source ... --json` 直到 `"ok": true` 且覆盖率 `100%`；
   - 故障板 / 孤立 `.eprj3`（缺 `sch/`）/ 无主控板严格按 `analyze` 结果如实告知，严禁编造固件；
   - 探测到本机缺少 C 编译器（`sdcc`/`gcc`/`clang`）或嘉立创客户端时，**严禁擅自安装或中断离线主流程**，先用简洁人话询问用户；
   - 「调用模型生成（`generate --provider`）」及「上电前安全核查 / 外设驱动模板 / BOM 优化与替代建议」仅在用户点名需要时触发，并固定附注「结果仅供参考，通电与打样前请人工复核」。

</details>

---

## 适用范围与能力边界

| 维度 | 擅长且已验证（Supported） | 明确边界与优雅降级（Out of Scope / Graceful Fallback） |
| :--- | :--- | :--- |
| **工程格式** | 嘉立创EDA专业版 `.eprj3` 文件夹工程（V3/V4 日志容器）、原生直读网页另存 `.epro2`（含 `.epru`）压缩包及 `lceda-pro` 客户端在线会话 | 仅给孤立 `.eprj3` 索引文件（缺同目录 `sch/`）、旧版 V2 `.epro` 或加密/损坏 `.epro2` 时明确中文拦截并展示真实诊断，不误报主控缺失 |
| **芯片与板型** | 含主控 MCU 的单板/多页原理图与多 `BOARD` 隔离（`--board` 选板，已验证 **ARM Cortex-M** `STM32`/`RA6E2`、**RISC-V** `CH32V203` 4 层板与 `ESP32-P4`/`ESP32-S31` 等） | 纯电源板/模拟板/电机驱动板（无 MCU）保留网表与 BOM 体检并优雅跳过固件生成；冷门主控支持 `--mcu <位号>` 指定 |
| **核心产出** | 电气假连接体检、网表核验版 `board_pins.h`、ANSI C `bringup_test.c`、中文 `report.md`、语义 Diff 补丁 | **不替代上游工具或人工从零画原理图/PCB 走线**；缺 `.epcb2` 时仅跳过 PCB 检查，不影响原理图主流程 |
| **运行环境** | Windows / macOS / Linux（Python 3.10+ 标准库，零第三方依赖） | 无 `sdcc`/`gcc`/`clang` 时自动降级内置静态语法核对；无嘉立创客户端时自动进入离线 `.eprj3` 模式 |

### 嘉立创官方 CLI（`lceda-pro`）能力边界与 PinBridge 互补定位

基于对本机嘉立创EDA专业版 CLI（实测版本 `4.1.126.e878aa07`）的逐项边界实测，官方 CLI 与 PinBridge-EDA 承担不同分工、形成前后道互补：

| 对比维度 | 嘉立创官方 CLI (`lceda-pro`) 实测能力与边界 | PinBridge-EDA 补位分工 |
| :--- | :--- | :--- |
| **工程格式与打开方式** | 支持 `.eprj3` 索引文件打开与双向同步，`open --path` 需传入工程文件（传入目录报 `INVALID_ARGS`）；暂不支持直接通过 `open` 加载 `.epro2` / `.epro` 或通过命令行参数无头转换格式 | **离线原生直读 `.eprj3` 目录/索引与 `.epro2`/`.epru` 压缩包**（免先打开客户端另存），自动扣除符号 `CANVAS` 原点偏移并按单 `BOARD` 隔离解析；对旧版 V2 `.epro` 返回明确退出码与中文升级指引 |
| **无头运行与会话依赖** | `doctor` 可零进程返回；`format validate` 支持离线校验单个 DOCHEAD 文本文件（`.esch2`/`.epcb2`，对 `.eprj3` 索引与二进制 `.epro2` 报 `UNSUPPORTED_FORMAT`），中文与空格路径均可正常识别；网表导出、`SCH_Drc` 与跨探针定位需先建立活跃客户端会话（纯 `--headless` 渲染器下 `doc external` 会报 `COMMAND_SPACE_NOT_READY`） | **纯离线确定性引擎无需启动客户端**即可完成全量拓扑提取、多页跨板体检与压缩输出；本机存在活跃图形会话时，自动透传官方 CLI 拉取在联网表、`SCH_Drc` 与画布高亮定位 |
| **上下文体积与嵌入式闭环** | 图形会话导出原生网表与图元体积较大（如四层板导出网表 `407,558` chars），侧重文档读写与编辑期 DRC，不负责单片机固件生成与 C 编译核验 | 将数 MB 原理图确定性压缩 **98%–99.7%**（保留引脚对端与 1/2 跳供电极性），补充大小写/拼写假连接、单端网、I²C 上拉与 SCH↔PCB 一致性检查，并生成带 `@pinbridge` 锚点的 `board_pins.h` + `sdcc`/`gcc` 编译校验闭环 |

---

## 官方四要素闭环（输入 → EDA 操作 → 输出 → 验收方法）

| 要素 | PinBridge-EDA 具体实现 |
| :--- | :--- |
| **1. 输入（Input）** | 嘉立创EDA专业版 `.eprj3` 工程目录（单页或多页原理图 `sch/*/*.esch2` + 可选 `pcb/*.epcb2`）、网页另存的 `.epro2`（含 `.epru`）文件，或 V1/V2 两版工程对照路径 |
| **2. EDA 操作（EDA Operation）** | **双模式联动**：① 离线直读 `.eprj3` 日志容器或安全解包 `.epro2`（`.epru`），执行 `DOCHEAD` 隔离、`ticket` 合并、`UnionFind` 网表拓扑恢复与假连接体检；② 检测到本机 `lceda-pro` CLI 时，通过 `open / invoke --ext-uuid eda` 拉取在线网表、`SCH_Drc.check` 并调用 `SCH_SelectControl.doCrossProbeSelect` / `doSelectPrimitives` 画布高亮定位 |
| **3. 输出（Output）** | 4 项确定性本地产物：`board_pins.h`（带 `@pinbridge` 真值锚点）、`bringup_test.c`（ANSI C 自检代码）、`report.md`（中文诊断与立创基础/扩展库 BOM 报告）、`verify_trace.log` / `llm_trace.json`（纠错与门禁日志）；改版场景输出 `board_pins.patch` 与 `diff_report.md`；按需大模型产出的 3 项高级功能（上电前安全核查 / 外设驱动模板 / BOM 优化建议） |
| **4. 验收方法（Verification）** | ① `verify` 逐行网表一致性校验（校验 `PIN_*_NUM` 宏值与 `net=` 区分大小写 `100%` 覆盖全部非电源信号脚）；② 调用本机 C 编译器（`sdcc`/`gcc`/`clang`）联合编译或静态语法检查；③ 自动化单元测试全绿与真机 `cli_verification.json` 存证 |

---

## 确定性网表底座 vs. 大模型不可替代层

PinBridge-EDA 在 **AI Agent 赛道**采用「**确定性引擎作底座与裁判 + 大模型承担语义推断与自修复**」的双层架构，而非无 LLM 的纯脚本工具，也不让模型脱离网表裸猜引脚：

1. **确定性网表底座（让平价模型也能稳定跑通的前提）**：
   - `.eprj3` 原生容器通常包含数十个内嵌库和数百 KB 坐标图元（例如 `examples/01_normal_stm32_board` 压缩率达 **91.6%**），直接喂给大模型不仅昂贵，还极易因上下文噪声导致编造引脚。
   - 本地 `eprj3_parser.py` + `topology_engine.py` 负责 90%+ 网表剪枝、外设极性（上下拉/开漏/供电轨）预计算，以及 `verifier.py` 充当确定性裁判逐行拦错。
2. **大模型不可替代层（为什么必须接入 LLM）**：
   - **语义驱动推断与带错自修复**：`generate --provider` 与工作台「调用模型生成」调用大模型根据外设名称、极性摘要与总线拓扑推断合理驱动配置与注释；若模型首轮编造或写错引脚，`llm_client.py` 的校验闭环会将逐行报错精准回传模型触发自修复（全过程落盘为 `llm_trace.json`）。
   - **按需触发的 3 项高级功能**：在网页工作台「代码与报告」页默认折叠的「高级功能」及 Agent 按需能力中，大模型承担真实工程的**上电前安全核查清单**、**严格对齐 `board_pins.h` 的外设驱动初始化模板**以及**立创扩展库阻容合并与替代选型建议**（结果标注“仅供参考，通电与打样前请人工复核”）。

### 路径 A 多厂商同板真机实测汇总表（`examples/01_normal_stm32_board` · 6 家研发厂商）

> 以下成绩使用 `benchmarks/run_benchmark.py`（`--max-retries 1`）对公开标准板 `examples/01_normal_stm32_board`（21 器件 / 18 网络 / 14 信号脚）执行统一闭环真机跑分：本地拓扑剪枝将原始 `.esch2`（`77,437` chars）压缩至 `2,784` chars（体积直降 **`96.4%`**），透明分列「模型研发厂商」与「API 接入平台」，全部 6 家研发厂商（9 项已实测模型，含 6 旗舰 + 3 平价/轻量）实现首轮 `Pass@1` `100%`、网表一致性 `100%` 与本机 `sdcc` 编译 `100%` 通过（完整报告见 [benchmarks/results/benchmark_report.md](benchmarks/results/benchmark_report.md)，脱敏轨迹见 [benchmarks/results/traces/](benchmarks/results/traces/)）。

| 模型研发厂商 | API 接入平台 | 模型 | 档位 | 首轮 / 最终通过 | C 编译核验 | 总 Token | 耗时 (ms) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 阿里云（通义千问） | 阿里云百炼（官方按量） | `qwen4-max` | `flagship` | ✅ / ✅ | ✅ (`sdcc`) | 2253 | 12597.5 |
| 阿里云（通义千问） | 阿里云百炼（官方按量） | `qwen3.8-flash` | `economy` | ✅ / ✅ | ✅ (`sdcc`) | 2164 | 9579.3 |
| 月之暗面（Kimi） | 阿里云百炼（按量托管） | `kimi-k3` | `flagship` | ✅ / ✅ | ✅ (`sdcc`) | 2758 | 29007.2 |
| 智谱AI（GLM） | 阿里云百炼（按量托管） | `glm-5.4` | `flagship` | ✅ / ✅ | ✅ (`sdcc`) | 3356 | 39283.4 |
| MiniMax（稀宇科技） | 阿里云百炼（按量托管） | `MiniMax-M2.5` | `flagship` | ✅ / ✅ | ✅ (`sdcc`) | 4298 | 46112.3 |
| DeepSeek（深度求索） | 阿里云百炼（按量托管） | `deepseek-v4-pro` | `flagship` | ✅ / ✅ | ✅ (`sdcc`) | 2125 | 32192.2 |
| DeepSeek（深度求索） | 阿里云百炼（按量托管） | `deepseek-v4.1-flash` | `economy` | ✅ / ✅ | ✅ (`sdcc`) | 1908 | 5156.2 |
| Google（Gemini） | Google 官方按量 (OpenAI 兼容) | `gemini-4-carbon` | `flagship` | ✅ / ✅ | ✅ (`sdcc`) | 3066 | 14206.9 |
| Google（Gemini） | Google 官方按量 (OpenAI 兼容) | `gemini-4-hydrogen` | `economy` | ✅ / ✅ | ✅ (`sdcc`) | 2673 | 6379.0 |

### 真实四层板多模型实测成绩表（`rev3-4layer` · 旗舰档 vs 平价档）

> 以下成绩来自嘉立创官方开源四层板 **`rev3-4layer`**（`prompt-badge-4layer` / `CH32V203C8T6` LQFP-48，294 器件 / 74 网络 / 20 信号脚，独立本地参照未入仓）通过工作台网页端实际调用 5 款模型的完整 7 件套导出，并经 `python -m pinbridge_eda verify` 与本机 `SDCC 4.5.0` 逐套真机复核（**严禁编造任何跑分数据**；结果仅供参考，通电与打样前请人工复核）：

| 模型与档位 | 接入方式 | 信号脚覆盖与自检编译（`verify` + `SDCC 4.5.0`） | 7 件套导出体积与完整度 | 关键实测亮点与客观短板 |
| :--- | :--- | :--- | :--- | :--- |
| `Baseline`（离线确定性底座） | 本地零依赖 | `100.0%`（`14/14` 样例一 / `20/20` 四层板，`compiled`） | 4 项确定性产物全齐 | 确定性网表底座与门禁裁判，不替代语义分析与高级排查 |
| `qwen4-max`（旗舰档） | 工作台按量 API | `20/20 (100%)` · `compiled (sdcc)` 0 报错 | 7/7 完整（ZIP `31.0 KB`） | `report.md`（24.5 KB）与 3 项高级功能最详尽，精准抓出 5V I²C 对 3.3V FT 耐压、CC 5.1kΩ 与 294 器件对账；短板：驱动模板对 `BOOT0` 调用了 GPIO 输入配置 |
| `kimi-k3.1-pro`（旗舰档） | 工作台按量 API | `20/20 (100%)` · `compiled (sdcc)` 0 报错 | 7/7 完整（ZIP `20.4 KB`） | 工程判据凝练克制，首页直指 5V I²C 上拉为首要复核项，并指出 `F1` 不能替代直流电源限流；短板：驱动模板对 `BOOT0` 调用了 GPIO 输入配置 |
| `glm-5.4`（旗舰档） | 工作台按量 API | `20/20 (100%)` · `compiled (sdcc)` 0 报错 | 7/7 完整（ZIP `18.4 KB`） | 586 行自检代码显式打印全部专用脚人工核查提示；短板：报告文档偏精简，`report.md` 未展开目标 SDK 编译差异，驱动模板同样对 `BOOT0` 做了 GPIO 配置 |
| `qwen3.8-flash`（平价档） | 工作台按量 API | `20/20 (100%)` · `compiled (sdcc)` 0 报错 | 7/7 完整（ZIP `19.7 KB`） | **平价档表现接近旗舰**：3 份文档详尽覆盖 5V I²C 电平域、LDO 隔离与缺 C 码清单，驱动模板 `sdcc` 0 报错；短板：`board_pins.h` 仅保留紧凑 20 行宏无对端注释 |
| `deepseek-v4.1-flash-1017`（平价档） | 工作台按量 API | `20/20 (100%)` · `compiled (sdcc)` 0 报错 | 7/7 完整（ZIP `23.6 KB`） | 541 行驱动模板寄存器级最扎实（`HT16K33A`/`LSM6DS3` `0x6A`/20ms 消抖），且唯一彻底禁止对 `BOOT0` 等 8 根专用脚做 GPIO 操作；短板：该次导出早于驱动 Prompt 宏裁剪，引用了本机宏 `PIN_KEY_GPIO_PORT` 导致模板跨文件联编报错（现已修复 Prompt 对齐 `_NUM` 宏） |

- **实测共性结论与更新说明**：
  - 5 套 `board_pins.h` 均首轮实现 `20/20`（`100%`）信号脚覆盖；5 套 `bringup_test.c` 均严守 `PA11/PA12`（USB）与 `NRST/BOOT0/OSC/SWD` 专用脚保护、`NOT_IMPLEMENTED (-100)` 桩隔离与 `MANUAL_CHECK` 防伪报规则，验证了在「确定性网表底座 + 网表门禁自修复」下**平价模型同样稳定产出可用固件**。
  - **自适应参数说明**：实测中针对 `kimi-k3.1-pro` 返回不兼容请求参数报错时，客户端的自动适配处理**仅为剥离不兼容请求参数（非模型降级）**。
  - **后续 Prompt 加固**：上述 5 模型四层板成绩跑出后，已针对早期个别旗舰模型外设驱动草稿误配 `BOOT0` 脚的问题完成提示词加固（commit `8f52bd2`，强制禁止对 `software_gpio: false` 专用脚生成 GPIO 操作）。
- 运行 `python benchmarks/run_benchmark.py --dry-run` 可离线复现 3 套公开样例基线与 Prompt 压缩率；完整对比表见 [benchmarks/README.md](benchmarks/README.md)。

---

## 跨芯片架构 / 跨板型复用实证

PinBridge-EDA 不绑定特定开发板或芯片厂商。除仓库内置 3 套 ARM 公开样例外，已实测跑通**嘉立创官方参照 RISC-V 四层开源大板 `rev3-4layer`** 与 **立创开源硬件平台 RISC-V 六层板 `pix-esp32-p4`（直读 `.epro2` 原包实测全通）**：

> 免 `pip install` 复现前置：克隆仓库并在根目录运行下方表格命令前，Windows PowerShell 先执行 `$env:PYTHONPATH = "src"`（CMD 执行 `set PYTHONPATH=src`，macOS/Linux 在命令前加 `PYTHONPATH=src`）。

| 工程 / 板卡名称 | 芯片架构与主控 | 板卡来源与协议 | 规模与实测指标 | 复现命令 / 存证 |
| :--- | :--- | :--- | :--- | :--- |
| **`01_normal_stm32_board`** | ARM Cortex-M3 (`STM32F103C8T6`) | 本仓库内置公开样例 (`MIT`) | 21 器件 / 18 网络（按 ST/Sensirion/Winbond 手册逐脚校准 48/8/8 脚）；`14/14` 信号脚 `100%` 覆盖；`0 error / 0 warning`、`sdcc` 编译 `PASS` | `python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/ex01` |
| **`02_faulty_diagnostics_board`** | ARM Cortex-M3 (`STM32F103C8T6`) | 本仓库内置公开样例 (`MIT`) | 5 器件 / 7 网络；植入 5 类假连接/重名/损坏行缺陷 + 简化符号触发 `PIN_COUNT_MISMATCH`；安全门禁精准阻断（exit 1）并输出人话 `report.md` | `python -m pinbridge_eda generate examples/02_faulty_diagnostics_board --out outputs/ex02` |
| **`03_revision_v1_v2`** | ARM Cortex-M3 (`STM32F103C8T6`) | 本仓库内置公开样例 (`MIT`) | V1: 3 器件 / 5 网络 → V2: 4 器件 / 6 网络；过滤 `(+240,+240)` 平移与 `+5000` ticket 噪音；精准检出 `PA0(Pin 10)→PA1(Pin 11)` 换脚与 2 处 BOM 变更 | `python -m pinbridge_eda diff examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --out outputs/ex03` |
| **`rev3-4layer`**（四层开源大板） | **RISC-V** (`CH32V203C8T6`, LQFP-48) | 嘉立创官方参考仓库 [`using-easyeda-cli-to-design-pcb-with-ai`](https://github.com/easyeda/using-easyeda-cli-to-design-pcb-with-ai)（独立本地参照，未拷入主仓） | **294 器件**（基础库 30 / 扩展库 264）/ **74 网络** / `57` 内嵌库零告警；**20/20** 引脚 `100%` 覆盖、`sdcc` 0 报错；`JLCEDA Pro 4.1.123` 在联网表 `407,558` chars、`336` 在线图元与 `doCrossProbeSelect` 高亮全通 | 脱敏实测存证见 [cli_verification.json](docs/cli_verification.json) |
| **`pix-esp32-p4`**（6 层开源板 · 原包 `.epro2` 直读实测） | **RISC-V** (`ESP32-P4NRW32X`, 7 页原理图 / QFN-104) | 立创开源硬件平台 [`li-chuang-kai-fa-ban/project_tboybngb`](https://oshwhub.com/li-chuang-kai-fa-ban/project_tboybngb) & 证据仓 [`BitBrow/pix-esp32-p4`](https://github.com/BitBrow/pix-esp32-p4)（均 **MIT License**，独立本地参照，未拷入主仓） | **7 页原理图 / 134 器件 / 80 网络 / 490 焊盘 0 误差 / 0 误报**；`.esch2` `3,874,785` → `--compact` `11,925` chars（**压缩率 99.69%**）；直读 `.epro2` 与展开 `.eprj3` 指标 100% 一致；`generate` & `verify` 均退出码 0（`signal_coverage=100%` + `SDCC` 0 报错） | `python -m pinbridge_eda analyze ProPrj_pix-esp32-p4.epro2 --compact --json` & `generate ... --out outputs/p4` |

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
识别主控: 未检测到主控 MCU（已保留网表与 BOM 体检结果；如为冷门主控可通过 --mcu <位号> 手动指定）
电气体检与诊断 (0 项):

提示: 未检测到主控 MCU，已保留网表与 BOM 体检结果并自动跳过固件生成；如为冷门主控可通过 --mcu <位号> 手动指定。
体检与 BOM 报告已写出: <temp>\out_passive\report.md
```

### 5. 无 C 编译器 / 无嘉立创客户端离线降级实测

```text
STATUS_FALLBACK: {"c_compiler_available": false, "lceda_available": false, "eda_msg": "未在本机检测到嘉立创EDA专业版/国际版 CLI（可离线使用工作台）"}
SYNTAX_FALLBACK: {"ok": true, "compiler": null, "compiler_checked": false, "compiler_output": "", "errors": []}
```

---

## 目录结构

```text
pinbridge-eda/
├── AGENTS.md                      # Agent / Harness 入口速查（白名单/黑名单与跨目录调用）
├── start_workbench.bat            # Windows 一键启动本地工作台（免 pip install，UTF-8）
├── setup_tools/                   # 人类可选组件安装脚本（可选安装本机 C 编译器 SDCC 解锁真机编译核验）
│   ├── 一键安装_C编译器_SDCC.bat
│   └── 查看环境与依赖说明.txt
├── benchmarks/
│   ├── README.md                  # 多厂商分层横向评测说明
│   ├── models_matrix.example.json # 12 家厂商（旗舰/平价对照）模板矩阵
│   └── run_benchmark.py           # 分层跑分脚本（压缩率/Pass@1/自修复/trace.json）
├── docs/
│   ├── cli_verification.json      # 脱敏 CLI、在线网表/DRC 与画布高亮实测存证
│   ├── proposal.md                # 项目立项方案与技术规划
│   ├── acceptance_matrix.md       # 目标验收表（G1-G5）
│   ├── architecture.md            # 系统分层架构说明
│   └── video_plan.md              # 演示视频分镜与实拍脚本
├── examples/
│   ├── README.md                  # 3 套公开测试样例一键复现指南
│   ├── 01_normal_stm32_board/     # 样例一：正常 STM32F103 多外设板
│   ├── 02_faulty_diagnostics_board/ # 样例二：含假连接/冲突/损坏行的故障板
│   └── 03_revision_v1_v2/         # 样例三：V1->V2 噪音过滤与改版 Diff 工程
├── skills/
│   └── pinbridge-eda/
│       └── SKILL.md               # Agent Skill 规范说明书
├── src/
│   └── pinbridge_eda/
│       ├── __init__.py
│       ├── __main__.py            # python -m pinbridge_eda 入口
│       ├── cli.py                 # 统一总入口 CLI（probe/analyze/generate/verify/diff/highlight/bench/web）
│       ├── cli_probe.py           # 本机 lceda-pro CLI 环境与 API 探测
│       ├── diff_engine.py         # 改版语义 Diff 引擎与 Unified Diff 补丁生成
│       ├── eda_bridge.py          # lceda-pro 会话、在线网表、DRC 与画布高亮桥接
│       ├── eprj3_parser.py        # .eprj3 多文档容器最终一致性解析器（含孤立索引防呆）
│       ├── epro2_loader.py        # .epro2 / .epru 原生安全加载与临时目录托管展开器
│       ├── firmware_gen.py        # board_pins.h / 自检代码生成、分级门禁与人话 DRC
│       ├── llm_client.py          # 零依赖多厂商模型客户端（OpenAI/Anthropic、sk-sp- 错配拦截与高级功能 Prompt）
│       ├── topology_engine.py     # 确定性网表拓扑恢复、坐标提取与假连接体检引擎
│       ├── verifier.py            # 引脚网表一致性门禁与 C 编译器语法检查
│       └── web/                   # 零第三方依赖本地网页工作台（http.server 纯 JSON + 静态前端解耦）
├── tests/                         # 8 个测试文件，自动化单元测试全覆盖
├── .gitignore
├── LICENSE                        # MIT 开源协议
├── pyproject.toml
└── README.md
```

---

## 常用命令行速查（免 `pip install` 写法）

> 前置条件：Python >= 3.10（零第三方依赖）。如安装了开发模式 `pip install -e .`，可用 `pinbridge` 替代 `python -m pinbridge_eda`。

```powershell
$env:PYTHONPATH = "src"

# 1) 运行全量单元测试
python -m unittest discover -s tests -v

# 2) 探测本机 lceda-pro CLI 与 API 环境
python -m pinbridge_eda probe

# 3) 解析 .eprj3 工程或网页导出的 .epro2 文件并执行假连接体检（--compact 跳过大坐标与全量清单供 AI 快速取数；不加则为完整审查 JSON）
python -m pinbridge_eda analyze examples/01_normal_stm32_board --compact --json
python -m pinbridge_eda analyze ProPrj_board.epro2 --compact --json
python -m pinbridge_eda analyze --project <project_dir_or_epro2> --mcu U1 --live

# 4) 生成 board_pins.h、bringup_test.c 与 report.md（可选 --provider 启用 LLM 自修复闭环）
python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/ex01_normal
python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/ex01_llm --provider deepseek

# 5) 外部编程宿主编写固件后，一键过引脚网表与 C 编译校验
python -m pinbridge_eda verify <project_dir> --header outputs/ex01_normal/board_pins.h --source outputs/ex01_normal/bringup_test.c

# 6) 对比 V1/V2 工程改版语义差异，输出补丁（或 --report-only 仅出报告）并在编辑器中联动高亮
python -m pinbridge_eda diff examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --out outputs/ex03_diff
python -m pinbridge_eda diff examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --out outputs/ex03_report --report-only
python -m pinbridge_eda diff <v1_dir> <v2_dir> --highlight

# 7) 启动零第三方依赖本地网页工作台（Windows 也可直接双击 start_workbench.bat）
python -m pinbridge_eda web --host 127.0.0.1 --port 8765
```

## 已购 Token Plan / Coding Plan 用户零额外花费接入指南

如果您已订阅编程套餐（例如阿里云百炼 Coding Plan / Token Plan 或火山方舟 Coding Plan），**无需任何反代、破译或额外按量充值**：

1. **推荐工作流（零反代直接复用个人编程宿主）**：直接在您个人合法授权的编程宿主（dsh / WorkBuddy / Antigravity / Codex / Claude Code 等）中启用本仓库 [AGENTS.md](AGENTS.md) 与 [SKILL.md](skills/pinbridge-eda/SKILL.md)，让宿主通过标准命令调用本地硬件工具完成取数与校验。
2. **工作台 / `generate` 直连专属端点与防错配拦截**：
   - 阿里云百炼 Coding Plan（密钥常以 `sk-sp-` 开头）：`https://coding.dashscope.aliyuncs.com/v1`（OpenAI 兼容）/ `https://coding.dashscope.aliyuncs.com/apps/anthropic`（Anthropic 兼容）。
   - 火山方舟 Coding Plan：`https://ark.cn-beijing.volces.com/api/coding/v3`（OpenAI 兼容）/ `https://ark.cn-beijing.volces.com/api/coding`（Anthropic 兼容）。
   - 系统内置 `sk-sp-` 错配拦截：检测到 `sk-sp-` 订阅密钥填写到按量计费地址时，工作台与客户端会在请求发出前硬阻断并提示改填订阅专属地址。
3. **合规红线**：**严禁将 Token Plan / Coding Plan 订阅密钥或专属端点用于 `pinbridge bench` 或 `benchmarks/run_benchmark.py` 等自动化批量压测**（CLI 与跑分脚本已内置自动拦截）。

## 安全与隐私说明

- **工程访问边界**：仅读取用户在命令或界面中显式指定的 `.eprj3` 工程目录或 `.epro2`/`.epru` 文件（内置 Zip Slip 防护、加密/损坏拦截与系统临时目录自动清理），绝不扫描或上传用户的个人本地工程目录。
- **凭据安全**：所有大模型 API Key 仅保存在本机用户目录 `~/.pinbridge-eda` 或环境变量中，绝不写入源码、日志或版本库；公开测试存证（[cli_verification.json](docs/cli_verification.json)）均已做脱敏处理。
- **编辑器会话隔离**：仅对临时测试会话执行 `close --destroy`，绝不关闭用户手动打开的编辑器窗口。

## 反馈与安全提醒

- 欢迎提交 Issue、实测反馈，或提供**多页开源 `.eprj3` 工程**协助下一阶段大板压测。
- **公开提交 Issue 或分享截图时，严禁附上任何 API 密钥、登录凭据或未脱敏的私人/商业工程**。

## 开源协议与致谢

- 本项目为个人独立开源参赛作品，基于 [MIT License](LICENSE) 开源，**非嘉立创 / EasyEDA 官方出品**。
- 跨板型实测所用的四层开源电路板 `rev3-4layer` 源自嘉立创官方开源参考仓库 [`using-easyeda-cli-to-design-pcb-with-ai`](https://github.com/easyeda/using-easyeda-cli-to-design-pcb-with-ai)（仅本地对照验证，未拷入主仓源码）。
- 六层开源电路板 `pix-esp32-p4` 源自立创开源硬件平台 [`li-chuang-kai-fa-ban/project_tboybngb`](https://oshwhub.com/li-chuang-kai-fa-ban/project_tboybngb) 及配套证据仓 [`BitBrow/pix-esp32-p4`](https://github.com/BitBrow/pix-esp32-p4)（均为 **MIT License**，仅本地对照验证，未拷入主仓源码或原包）。
