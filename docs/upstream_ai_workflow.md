# PinBridge-EDA 与 AI 画板工具的互补工作流

同一份原理图，为什么上游电气规则检查通过，PinBridge 仍会打回？在这次故障对照中，主控与调试排针共用 `Nrst`，复位按键和阻容共用 `NRST`。两边各有连接点，也都符合上游输入。PinBridge 比对网名后发现大小写冲突，阻止生成改版补丁。设计者核对端点、统一标签后，复位电路才重新接到主控。

**这个断网是人为注入的。** 上游初稿真实命中的是封装缺失。下文分开记录两条路径，避免把故障对照计入自然发现。

> **分工与来源**
>
> PinBridge-EDA 不自研画板。上游工具负责出图和改图，PinBridge 只读工程，恢复网表、检查 L4 引脚约束、出具返工单、复核改版并生成固件草稿。
>
> 本次上游出题人 [easyeda/easyeda-eprj3-skill](https://github.com/easyeda/easyeda-eprj3-skill) 为**第三方独立开源项目，非本项目自研、非嘉立创 / EasyEDA 官方出品**。版本 v2.2.11，提交 `acb1ed3`，MIT License，`Copyright (c) 2026 easyeda-eprj3-skill contributors`。仅仓外联用，详见[第三方声明](../THIRD_PARTY_NOTICES.md)。

## 如何选择接入路线

四条路线共用同一个交接点。上游保存含 `sch/` 的完整工程，PinBridge 读取工程并返回 `repair_brief`。只把脱敏后的 `prompt_markdown` 交回上游，完整分析 JSON 可能含本机路径。先解决 P0，再由设计者判断 P1。上游每次另存新版，PinBridge 比较差异并重新体检。

### 路线 A · 官方 Agent 开放 MCP 或 Skill 时直接接入

如果宿主允许注册本地工具，使用下方 [stdio MCP 配置](../extensions/easyeda-pro/mcp_config.template.json)，或加载 [PinBridge Skill](../skills/pinbridge-eda/SKILL.md)。这条路线取决于宿主开放能力，本次未验证官方客户端接入。

```json
{
  "mcpServers": {
    "pinbridge-eda": {
      "command": "<PYTHON_EXECUTABLE>",
      "args": ["-B", "-m", "pinbridge_eda", "mcp"],
      "env": { "PYTHONPATH": "<PINBRIDGE_REPO_ROOT>/src" }
    }
  }
}
```

将占位符分别替换为本机 Python 解释器和仓库根目录。调用 `pinbridge_analyze` 时设置 `include_repair_brief: true`。宿主按返工单修改自己的设计输入，再交给 PinBridge 复查。

### 路线 B · 封闭客户端通过本地工作台交接

如果客户端只开放扩展入口，可在扩展广场允许的扩展环境中接入[轻量桥接模块](../extensions/easyeda-pro/pinbridge_local_bridge.mjs)。本仓提供回环地址客户端骨架，未验证商店上架或客户端私有接口。工作台使用同一台机器的回环地址，扩展侧可按下例提交已保存的工程。

```js
import { PinBridgeLocalClient } from "./pinbridge_local_bridge.mjs"
const client = new PinBridgeLocalClient({ baseUrl: "http://127.0.0.1:8765" })
await client.analyze("<PROJECT_DIR>", { live: false })
```

没有扩展时也可直接在工作台「电路体检」页选择工程，点击「复制画板返工单」，粘贴给画板 Agent。桥接与手动交接均由上游负责保存修改。

### 路线 C · 通用编程宿主并排挂载两个工具

在支持 MCP 或 `SKILL.md` 的通用宿主中，将第三方 Skill 独立放在仓外。宿主加载它的 `SKILL.md` 或调用其离线脚本。PinBridge 侧可复用路线 A 的 MCP 配置，也可加载本仓 Skill 走 CLI。本次采用 Codex 交互宿主与本地 CLI，未调用模型评测接口。

```powershell
$py = "<PYTHON_EXECUTABLE>"
$env:PYTHONPATH = "<PINBRIDGE_REPO_ROOT>/src"
$upstream = "<UPSTREAM_SKILL_ROOT>"
$work = "<WORK_DIR>"
node "$upstream/scripts/build.js" --design "$work/v1_design.json" --dir "$work/v1_board" --geometry
# 由上游按实际引脚坐标补齐原理图，再预检和构建。
node "$upstream/scripts/build.js" --design "$work/v1_design.json" --dir "$work/v1_board" --plan
node "$upstream/scripts/build.js" --design "$work/v1_design.json" --dir "$work/v1_board" --schematic-only --report "$work/v1_build.json"
& $py -m pinbridge_eda analyze "$work/v1_board" --compact --json --repair-brief
```

`$work` 用于独立保存各版输入、工程与输出。示例假定上游已在其中准备好自己的 `v1_design.json`，顶层关闭 PCB，仅用内联或预设符号，显式标明引脚来源。每一步成功后再进行下一步。可向宿主下达这样的返工指令。

> 先核对返工单中每个 P0 的位号、脚号和网名。确认属于同一网络后才统一标签。逐项说明 P1 的处理决定，保留无关连接。另存 V2，提交新工程供差异复核，不要覆盖 V1。

### 路线 D · 官方 `lceda-pro` CLI 原生画板 + PinBridge 独立双零验收闭环

按 `lceda-pro 4.1.140` 的实测能力分工，官方客户端负责查库、原理图和 PCB 编辑、布线、铺铜及原生 DRC。先辨认会话来源，跳过所有 `origin:"user"` 会话。只操作本次创建且能确认归属的独立会话，不操作或关闭用户窗口。PinBridge 只读已保存的工程，所有输出目录均设在工程外。仓内不写自研画板脚本，交接材料不得包含本机绝对路径、凭据或私人信息。

**阶段 1 · 原理图。** 在原生库用 `lib_Device.searchByProperties` 查询器件，逐项核对型号、符号引脚和焊盘映射，绑定真实封装与立创 C 码。保存含 `sch/` 的工程后执行以下命令。

```sh
python -m pinbridge_eda analyze project --repair-brief
python -m pinbridge_eda sch-view project --out-dir outputs/sch
python -m pinbridge_eda review-pack project --out-dir outputs/review
```

先消除 P0，再逐页复核重叠、图框、标题栏和 P1。改版后重新导出，交接时只分享脱敏返工单。

**阶段 2 · PCB。** 在隔离会话中确认布局，运行官方极速自动布线、铺铜并重建铜区，执行原生 DRC，保存同一版工程。用下列示例阈值复核，实际阈值按板厂能力和设计要求选取。

```sh
python -m pinbridge_eda analyze project --repair-brief --pcb-view-dir outputs/pcb --min-power-mil 10 --min-signal-mil 6
```

按 7+2 复核默认七项深度检查、同面重叠和丝印压焊盘，严格档另查信号细线。每次返工后重跑双方检查。双零要求原生 DRC 错误和警告均为零，独立返工单 P0、P1 也均为零。未执行的检查单列，不计零。

以 ESP32 为例，分别生成通用和芯片 HAL 草稿并核验。

```sh
python -m pinbridge_eda generate project --hal generic --out outputs/generic
python -m pinbridge_eda generate project --hal esp32 --out outputs/esp32
python -m pinbridge_eda verify project --header outputs/generic/board_pins.h --source outputs/generic/bringup_test.c --hal generic --target-compile --json
python -m pinbridge_eda verify project --header outputs/esp32/board_pins.h --source outputs/esp32/bringup_test.c --hal esp32 --hal-source outputs/esp32/hal/esp32_hal.c --target-compile --json
```

分别记录宿主级别和 `target_compile.status`，工具链或 SDK 缺失时保留未完成记录。**草稿可生成 ≠ 硬件可安全通电**。仍需人工复核数据手册、回流路径、电平与上电时序。

## 路线 C 实测账本

2026-12-27，宿主从温湿度与状态指示板的自然语言需求开始，未预先指定立创料号清单。以下是一次交互式工程验证，独立于模型横向评测，不计入厂商数、Pass@1 或成本。

### 1. 上游出图，PinBridge 确认工程范围

上游设计使用 `pcb: false`、内联及预设符号，主控以 `pinoutSource` 标明离线定义。先用 `build.js --geometry` 取得 `sheetAt`，再补齐符号位置、导线和电源标记。通过 `--plan` 后用 `--schematic-only --report` 输出单页原理图。没有调用客户端器件库。

PinBridge 读到 **20 个器件、12 个网络**。U1 为 `STM32F103C8T6`，符号共 48 脚，17 脚已连接，其中 8 脚为非电源信号。图中有 3.3 V 稳压与去耦、SWD、按键阻容复位、电源灯、状态灯、用户按键和四针 I²C 温湿度模块接口。传感器本体在板外。

### 2. 初稿和故障副本分别体检

| 输入 | 网络数 | `status` | `ready_for_firmware` | `p0_count` | `p1_count` |
| --- | ---: | --- | --- | ---: | ---: |
| 上游初稿真实命中 · V1 | 12 | `warning_only` | `true` | 0 | 1 |
| 人为注入故障回归对照 · V1 副本 | 13 | `blocked` | `false` | 1 | 1 |
| 照单返工 · V2 | 12 | `pass` | `true` | 0 | 0 |

- **初稿真实命中**。原理图模式没有提供封装，`MISSING_FOOTPRINT` 汇总为一条 P1，列出全部 20 个位号。它不阻断固件草稿，本次选择补齐封装属性。
- **人为注入故障回归对照**。仅在副本中把 U1.7 和 J2.5 的网络及对应导线标签改为 `Nrst`，SW1、R1、C1 保持 `NRST`。上游离线 ERC 仍为 0 错误，PinBridge 报 `NET_CASE_MISMATCH`，要求先核实两组端点。返工时把前两处恢复为 `NRST`，并执行同一项封装补录。
- **L4 分账**。三次 `stm32_generic` 均检查 8 脚，0 错误、0 警告。此次硬阻断来自原理图网名诊断。L4 没有命中，仍需人工核对复用、电平和封装。

### 3. 核对实际改动与补丁

```powershell
& $py -m pinbridge_eda diff "$work/v1_board" "$work/v2_board" --out "$work/step3_diff" --json
& $py -m pinbridge_eda diff "$work/v1_fault_demo" "$work/v2_board" --out "$work/step3b_fault_to_v2_diff" --json
```

按 `summary_counts` 的六项统计对照，高危换脚从换脚中单列，不把各列相加。

| 对比 | 器件变更 | 主控引脚变更 | 信号换脚 | 网络变更 | 告警 | 高危换脚 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| V1 → V2 | 20 | 0 | 0 | 0 | 0 | 0 |
| 故障副本 → V2 | 20 | 1 | 0 | 2 | 2 | 0 |

两组均为 20 项封装变化，料号失配、料号变化、阻容值变化和忽略的纯位移均为 0。两组 `mcu_change.replaced` 都为 `true`，对照明细可见 U1 型号未变，变化的是空封装补为 `LQFP-48_L10.7-W10.7-P0.50`。该名称来自上游预设，尺寸和焊盘仍须核对。

**正常路径**生成 `diff_report.md` 和 `board_pins.patch`，只替换头文件中的一行主控封装注释（+1 / −1）。在 V1 头文件副本上执行 `git apply --check` 和实际应用后，与独立生成的 V2 头文件逐字节相同。按 V2 网表复验覆盖 8/8，级别为 `compiled`。

**故障路径**中 U1.7 的网名改变，`Nrst` 被删除，`NRST` 补回 J2.5 和 U1.7。两条告警为 `NET_CASE_MISMATCH` 和 `PATCH_BLOCKED`。旧版含 P0，工具只出差异报告和摘要，不出补丁。应直接基于复检后的 V2 生成草稿。

### 4. 复检、生成与编译

```powershell
& $py -m pinbridge_eda analyze "$work/v2_board" --compact --json --repair-brief
& $py -m pinbridge_eda generate "$work/v2_board" --out "$work/step4_firmware" --json
& $py -m pinbridge_eda verify "$work/v2_board" --header "$work/step4_firmware/board_pins.h" --source "$work/step4_firmware/bringup_test.c" --json
```

`generate` 以通用 HAL 生成 `board_pins.h`、`bringup_test.c`、`report.md`。独立 `verify` 返回 `ok=true`，`verification.signal_coverage=1.0`（8/8，100%），`verification.errors` 和 `syntax_check.errors` 均为空数组。宿主 `sdcc` 实际参与编译，`verification_level=compiled`。编译器仍报告优化、不可达代码和空翻译单元警告。未绑定的 HAL 桩返回 `PINBRIDGE_ERR_NOT_IMPLEMENTED`。

### 5. 对照连接预演和返工单

`pinout_preview` 的 8 个节点分为 2 个普通外设、2 个总线脚和 4 个保护脚。PA0 经 R3 驱动 LED2，高有效。PA1 的 SW2 接地，低有效，需内部上拉。PB6、PB7 经 R4、R5 上拉，按开漏使用。NRST、SWDIO、SWCLK、BOOT0 保留专用角色。

SVG 视区为 1040 × 364，卡片为 316 × 42。逐节点核对坐标、锁图标和文字，最长卡片行 19 个字符，按每字符一个字号宽度估算未越界，卡片无相交。中央封装长名有省略号，完整名称见分析结果。检查范围是 SVG 结构和尺寸，未逐浏览器核对字体渲染。

演练推动了两处小修复。返工单原先给复位网冲突举了无关电源网改名示例，现提示先确认端点和设计意图。直连地的 BOOT0 原先继承共地 LED 和按键的相反极性，现只提示直连 GND 和核对启动电平，保留同网连接。两项均以合成测试覆盖，复跑后上述分级和计数不变。

## 验证边界

**草稿可生成 ≠ 硬件可安全通电。** `power_on_review.status` 仍为 `manual_review_required`。上游三版离线版面检查各有 35 条 `L010` 线端提醒，需逐一复核同名短线。返工单清零仅覆盖 PinBridge 当前检查项。

本次为纯离线原理图模式，未唤醒 `lceda-pro.exe`、未生成完整 PCB 走线，未做客户端原生 ERC/DRC。未联网核验原厂数据手册，待人工确认。未进行目标芯片烧录/打样/实物上电验证。须另核主控与稳压器脚位、封装焊盘、去耦和回流、接口电平、上拉及掉电反灌风险。

## 补充实测：一句话许愿（原理图 + 双层 PCB 全链路）

在 Codex 宿主内按一句话需求离线绘制 STM32F103C8T6 温湿度小板，含 Type-C 供电、状态灯、按键、I²C 接口和 SWD 下载口。两版均为 20 个器件、14 个网络、1750 × 1550 mil 矩形板框、双铜层，全部器件在顶面。两版各有 73 条折线、16 个过孔，原理图与 PCB 均匹配 96/96 个焊盘。

| 实测项 | V1 首稿 | V2 返工 |
| --- | --- | --- |
| 铜线段数（顶层 / 底层） | 157（118 / 39） | 160（121 / 39） |
| 原理图与 L4 返工单 P0 / P1 | 0 / 0 | 0 / 0 |
| 联合返工单 P0 / P1 | 0 / 15 | 0 / 0 |
| PCB 告警（同面重叠 / 丝印压焊盘） | 15（0 / 15） | 0（0 / 0） |
| 上游离线 DRC 错误 / 告警 | 2 / 1 | 0 / 1 |

V1 的 15 条 P1 全是顶层 `PCB_SILKSCREEN_ON_PAD`。焊盘 1 涉及 U2、C3、C4、C6、C7、R4、R5、R6，焊盘 2 涉及 R1、R2、C1、C2、C5、R3、D1。V2 重建后按设计中另存的位置离线移动这 15 个可见位号，保留丝印并复验工程。两版 Python 联合返工单均与 CLI 加入 PCB 初筛后的结果一致。

上游 V1 构建写出工程后以退出码 1 结束。另有两处 `D001` 零间距，分别为 3V3 与 GND 走线相交、KEY 走线碰到 C3 的 3V3 焊盘 2。V2 绕开这两处，保持间距规则不变。两版均有未铺铜提醒 `D006`、3 条电源标志提醒 `W001`、65 条同名短线端点提醒 `L010` 和 2 条器件原点偏离网格提醒 `L008`，仍需复核。

V1 → V2 语义 Diff 的器件变更、主控引脚变更、信号换脚、网络变更、告警、高危换脚均为 0。走线和位号位置变化应另查板图。V2 通用 HAL 草稿经宿主 `sdcc` 实编，`verify` 返回 `ok=true`、`verification_level=compiled`，信号覆盖 8/8，两组错误均为空。编译仍有优化、不可达代码和空翻译单元警告，LED 极性待确认。

V2 的 `pcb_overview.svg` 与 `pinout_preview` SVG 均通过 XML 解析，无 `NaN` 或 `Infinity`。板框闭合，核到 20 个器件、96 个焊盘、16 个过孔、20 个丝印位号和 107 条丝印线，顶底层线段逐段匹配设计坐标。V2 无局部裁剪图。预演的 8 个节点与已连非电源脚逐一吻合，含 2 个外设脚、2 个总线脚、4 个保护脚。

**草稿可生成 ≠ 硬件可安全通电。** 本轮只做离线规则与 SVG 结构核验，未执行 PCB 实图视觉复核，未唤醒 `lceda-pro.exe`，未跑客户端原生 ERC/DRC。未联网核验原厂数据手册，待人工确认。未打样、未通电，`power_on_review.status` 仍为 `manual_review_required`。

## 补充实测：STC89C52RC 温控报警降温板（硬规则 + AI 软审双层闭环）

**纯仓外全新设计演练，与历史成品板代码 L6 实测无关。** Codex 从一句手焊、低成本温控板需求出发，离线生成两版原理图和双层 PCB。设计假设为外接稳压 5 V、外置 DS18B20 探头和两线风扇。探头与风扇按板上接口计数。两版板框均为 3600 × 3000 mil。

| 实测项 | V1 首稿 | V2 返工 |
| --- | --- | --- |
| 板上器件 / 网络 | 23 / 14 | 25 / 15 |
| 顶层 / 底层铜线段，过孔 | 64 / 47，1 | 71 / 68，2 |
| 原理图与 PCB 焊盘匹配 | 88/88 | 93/93 |
| 上游离线布线 DRC 错误 / 告警 | 8 / 1 | 0 / 1 |
| 联合返工单 P0 / P1 | 3 / 2 | 0 / 1 |
| 异网间距 / 板边退让 / 电源线宽 / 去耦距离 / 晶振距离告警 | 3 / 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 / 0 |
| 同面重叠 / 丝印压焊盘 | 0 / 0 | 0 / 0 |

**硬规则。** V1 写出工程后因 8 条 `D001` 以退出码 1 结束。PinBridge 的 3 条 P0 分别涉及底层 GND 与 J2.1、UART_RX 与 SW1.2，以及顶层 TEMP_DQ 与 VCC。上游按 10 mil 检查，另报 C1.1、C2.1、J4.2、Q1.3、Q2.3 附近间距。两套检查的阈值和几何近似不同，计数有重叠。V2 绕线并补换层过孔，8 处均已复查，仍有未铺铜提醒 `D006`。显式电源标志与同名端口让短线端点提醒从 54 条降至 0。

两版均命中 `stc89c52_8051`，各检查 9 脚。U1.39（P0.0）触发上拉提醒，网表已显示 R5（4.7 kΩ）上拉至 VCC。保留这条 P1，待核对探头线长和上升时间。RST（9）和 EA/VPP（31）均未作软件 GPIO，PSEN（29）和 ALE/PROG（30）未接。V1 另一条 P1 是 `LED_A` 与 `LED_N` 名称相近，两网分居 R2 两端，V2 将前者改名为 `ALERT_ANODE`，保持分网。

**AI 软审。** 从网表、BOM、设计坐标和 SVG 结构发现 5 项改进。V2 补充方向和极性丝印，J3 改用带键探头座，明确开关管脚序与低栅压选型条件，增加输入防反接管 Q3 和负载附近的储能电容 C7。原图已有 LED 限流、两路开关管和风扇钳位二极管。蜂鸣器按有源压电式设计，实际负载、封装、启动电流和温升仍须复核。J3 的自动极性摘要含“低电平有效”，单总线数据脚须按协议复核。

**语义 Diff 与编译。** 器件变更 3、主控引脚变更 3、信号换脚 0、网络变更 5、告警 0、高危换脚 0。3 个主控脚的变化均来自电源或地网上的同网器件变化。宿主 `sdcc` 对 V2 的 `stc51` 和 `generic` 草稿均返回 `ok=true`、`verification_level=compiled`、信号覆盖 9/9，网表与语法错误列表均为空。`stc51` HAL 编译检查通过。编译输出仍有优化、不可达代码和空翻译单元警告。自检仅包含 LED 人工确认，未验证温控、报警或风扇动作。

**编译通过 ≠ 硬件可通电或已实物烧录。** 本轮未执行客户端原生 ERC/DRC，未联网核验原厂数据手册，待人工确认，未打样通电。两版均为 `manual_review_required`。主控已通过仓外无头浏览器将 V1/V2 总览与 V1 三张 `crop_deep_*` 局部裁剪图渲染为 PNG 并执行多模态视觉复核：确认 V1 三处异网问题（底层 `GND` 穿 `J2.1`、底层 `UART_RX` 穿 `SW1.2`、顶层 `TEMP_DQ` 与 `VCC` 十字交叉）真实存在且 V2 已全部绕开；V2 矩形板框完整闭合、25 个通孔器件间距舒展便于手焊、电源/风扇主干明显加粗、接口朝向合理，但存在若干丝印文字重影或压线待打样前在原生编辑器微调（如 `U1`/`LED1`/`C7`/`C1` 重复或紧贴标注、`J3` 的 `2 DQ` 与红线相交、`J2` 与 `Q1`/`Q2`/`Q3` 引脚极性丝印靠近走线或边界）。

### V3 异构交叉审板收敛复测

针对 V2 的低成本选型与图面痛点，在仓外独立构建 V3（31 个全通孔器件、20 个有效网络、105 个焊盘、3800 × 3000 mil 双层板、159 段走线与 3 个 44/20 mil 过孔），全程未唤醒 `lceda-pro.exe`：

1. **驱动与防护整改**：淘汰 3 颗 TO-220 逻辑电平 PMOS，改用蜂鸣器低侧 `S8050`（`Q1`，配 `R3` 1 kΩ 限流、`R6` 100 kΩ 下拉与 `D2` `1N5819` 续流）、风扇低侧 `IRL540N`（`Q2`，配 `R4` 1 kΩ、`R7` 100 kΩ 下拉与 `D1` `1N5819` 续流）及输入防反接肖特基 `1N5822`（`D3`，典型压降约 0.35–0.5 V，5 V 输入下风扇与探头供电裕量须带载实测）。
2. **交互、语义与图框整改**：新增 `KEY_UP`（`SW2`，`U1.4`）、`KEY_DOWN`（`SW3`，`U1.5`）及冷启动拨动开关 `PWR_SW`（`SW4`）；将原反写的 `ALERT_ANODE` 改为 `ALERT_LED_K`（控制网 `LED_CTRL_N`），并将 `TEMP_DQ` 由开漏 `P0.0`（`U1.39`）迁至准双向 `P2.0`（`U1.21`），消除 L4 提醒。原理图重排为标准 **A4（1170 × 825）**，回读 110 个元件、216 个线段端点与 107 个可见属性锚点均落在图框内（越界 0）；PCB 仅保留唯一顶层 `Designator` 属性并重排极性与脚序丝印。
3. **7 项深度体检与双 HAL 收敛**：PinBridge 仓外独立复验达成联合返工单 `pass`（**P0 = 0 / P1 = 0**）、`stc89c52_8051` L4 检查 11 脚 0 错 0 警；`pcb-view` 同面重叠 0、丝印压焊盘 0，且 7 项深度体检（异网间距 `4.5 mil`、板边、电源细线、去耦距离、晶振距离、同网断路、钻孔/焊环）全部 **0**。上游离线 ERC 0 错、DRC 0 错 1 警（`D006` 未铺地铜），焊盘 105/105 一致。V2 → V3 Diff 为器件变化 12、引脚变化 10、网络变化 21、高危换脚 1（预期 `TEMP_DQ` 换脚）。`stc51` 与 `generic` 双 HAL 经 `sdcc` 编译均为 `compiled`、覆盖率 11/11、错误 0，均不含 `ALERT_ANODE`；交付草稿中已将 `stc51_hal.c` 的 `BUZZ_CTRL`/`FAN_CTRL` 默认关断电平修正为低电平（`0U`）。
4. **视觉复核与诚实边界**：无头 Edge 渲染 `pcb_overview.svg` 并经多模态真看图核验：板框闭合、无短路与洋红飞线、`SW4`/`SW2`/`SW3`/`SW1` 沿边布局清晰、`C B E`（`Q1` 旋转 180°）、`G D S`（`Q2` 0°）及二极管/接口极性丝印与焊盘脚序一致且无叠字重影（个别白色位号如 `R2`/`C2`/`C1`/`R6` 紧贴外框或走线，打样前可顺手微调）。**草稿可生成 ≠ 硬件可安全通电**：`power_on_review.status` 仍为 `manual_review_required`，未跑客户端原生 ERC/DRC，未打样、烧录或上电实测，`Q1` 采购批次脚序、复位态误动作、UART 倒灌及 `D3` 压降下带载温升仍须人工复核。

## 双模型异构交叉实战：ESP32-WROOM-32E 全功能监测控制小板

本轮以纯用户一句话无提示词需求（Type-C 5 V 供电、电源总开关与工作灯、USB 转串口自动下载、I²C OLED 与温湿度接口、模式/加/减三按键、声光报警、可控 5 V 小风扇及 UART 扩展口，兼顾手焊友好与板边接口）验证「上游画板 → PinBridge 7+2 硬检 → 异构第二模型独立软审 → V2 收敛」闭环。

> **执行与诚实披露**
>
> Codex `max` 档在零硬件防坑提示下，于 9m19s 内独立完成 V1 全部 58 器件选型、3 页完整原理图（`validate: 0 errors, 0 warnings`）与 PCB 摆放，在写入铜线前触达 5h 额度上限（未再续跑或重派）。按预案由主控原地接棒：忠实保留 Codex V1 原版器件、原理图与摆放，仅补齐双层初版走线（211 条路径、79 过孔，自然暴露 4 条未连通边）封板 `v1_board/`；随后独立运行 PinBridge 硬检、无头浏览器多模态看图并撰写 `v1_gemini_review.md`，再依据联合清单完成 V2 全新构建与双层正交收敛。全程未唤醒 `lceda-pro.exe`，不计入按量 API 模型横向评测。

### 1. V1 vs V2 实测指标对比

| 实测项 | V1 初稿（Codex 原版 + 初版走线） | V2 联合收敛 |
| --- | --- | --- |
| 板框尺寸（双层） | 2900 × 2450 mil | 3400 × 2800 mil |
| 器件 / 有效网络 | 58 / 35 | 61 / 36 |
| 走线路径 / 顶底线段 / 过孔 | 211 / 552 + 122 / 79 | 230 / 720 + 126 / 91 |
| 原理图与 PCB 焊盘匹配 | 200/200（`mismatch=0`） | 206/206（`mismatch=0`） |
| 上游离线 ERC（错误 / 告警） | 0 / 0 | 0 / 0 |
| 上游离线 DRC（`--design`） | 0/100（6 错 / 23 警：`4×D001`、`2×D004`、`1×D006`、`22×D012`） | 96/100（**0 错** / 1 警：仅 `D006` 未铺铜，`D011=0`、`D012=0`） |
| PinBridge 联合返工单 | `blocked`（**P0 = 3** / P1 = 35，`ready_for_firmware=false`） | `warning_only`（**P0 = 0** / P1 = 1，`ready_for_firmware=true`） |
| 7 项 PCB 深度体检总数 | 5（`clearance=1`, `unrouted=2`, `power_thin=2`） | **0（7 项全 0）** |
| 同面重叠 / 丝印压焊盘 | 0 / 32 | **0 / 0** |
| 2 项原理图叠图 / 出框检查 | 0 / 0 | **0 / 0** |
| L4 `esp32_classic`（检查 13 脚） | `pass`（0 错 / 0 警） | `manual_check`（0 错 / 1 警：`U1.25 IO0` Strapping 提醒） |
| `sdcc` 双 HAL 编译核验（`esp32` / `generic`） | `compiled`（覆盖 13/13） | `compiled`（覆盖 13/13，错误均空） |

### 2. 检出分工：PinBridge 硬检 vs 异构第三只眼软审

- **PinBridge 硬检抓到的项（V1）**：
  - `PCB_CLEARANCE_RISK`（P0，1 项）：底层 `3V3` 与 `SDA` 在 `J3` 附近仅距 `0.067 mm / 2.64 mil`（低于 `4.5 mil`）；
  - `PCB_UNROUTED_NET`（P0，2 项）：`GND` 断为 4 组（`C1.2 / C10.2 / D2.2 / R1.2`，最短飞线 `3.68 mm`），`RTS_N` 断为 2 组（`Q1.2 / U2.14`，最短飞线 `10.79 mm`）；
  - `PCB_POWER_TRACE_THIN`（P1，2 项）：顶层（174 段）与底层（53 段）`GND` 线宽 `7 mil < 8 mil`；
  - `PCB_SILKSCREEN_ON_PAD`（P1，32 项）：`J1`、`D3`、`D4` 等位号或 `SMA` 边框压焊盘；
  - `NET_TYPO_SUSPECT`（P1，1 项）：`BOOT_B <-> BOOT_N` 命名高度相近易混淆。
- **Codex V1 客观做对的难点**：选用 `AP7361C-33E`（1 A LDO）与 3.3 V 供电 `CH340C`（避开 5 V TXD 倒灌 ESP32 IO）、Type-C `CC1/CC2` 独立 `5.1 kΩ` 下拉、I²C `4.7 kΩ` 上拉至 `3V3`、`UART2` 独立于 `UART0`、`AO3400A` 低栅压 NMOS 配 `100 Ω` + `100 kΩ` 下拉 + `SS14` 续流、避开 `GPIO6–11` 与 `GPIO34–39`、阻容优先 `0805`。
- **Gemini 独立第三只眼额外发现并推动 V2 整改的隐形盲区（硬检未报）**：
  1. **ESP32 天线净空区**：V2 扩大板框并将 `U1` 顶部区域划为全层无铜/无走线/无过孔/无器件净空区，标注 `ANT KEEPOUT` 框；
  2. **串口双向限流保护**：补加 `R21 = 470 Ω` 于 `U2.TXD → U1.RXD0`（`BR_TX`），与 `R8` 对称防护；
  3. **开关关断倒灌提示**：在原理图显式标注“关断 `SW1` 后若仍插 USB，存在 `D2`/`U2` 端微弱倒灌可能”；
  4. **储能退耦裕量升级**：`C2` 升为 `10 µF`、`C3`/`C7` 升为 `22 µF`、`C15` 升为 `47 µF`（`1206` 手焊友好）；
  5. **实体复位/下载按键**：新增靠底边的 `SW5`（`RST`）与 `SW6`（`BOOT`），配合 `R7 = 10 kΩ` 上拉确保上电默认安全电平（因此触发 L4 对 `U1.25 IO0` 的固有 Strapping P1 提示，属预期安全设计）；
  6. **无压焊盘封装与完整极性/脚序丝印**：改写 `SMA_HAND_V2` 边框避开焊盘，重排 61 器件 `Designator`，补齐 `J1/SW1/J2–J5/BZ1/D1/D3–D5/Q1–Q4/SW2–SW6` 极性、脚序与功能标注，重命名 `BOOT_B → Q2_BASE`、`EN_B → Q1_BASE`、`BOOT_N → ESP_IO0`；
  7. **全正交走线与线宽**：普通信号 `8 mil`、`GND = 12 mil`、`3V3` 主干 26 段 `14 mil`（仅 `U2` 细脚 3 段颈缩 `8 mil`）、`5V = 16 mil`、`VBUS = 12 mil`、`FUSED = 20 mil`、`FAN_NEG = 16 mil`，消除全部 `<45°` 锐角。

### 3. 语义 Diff、双 HAL 核验与真看图复核

- **V1 → V2 语义 Diff 六桶**：器件变更 `9`、主控引脚变更 `7`、信号换脚 `0`、网络变更 `10`、告警 `0`、高危换脚 `0`（另有 `footprint_changes=6`、`ignored_movements=13`、`lcsc_mismatches=0`、`passive_value_changes=0`）。
- **双 HAL 编译门禁**：`esp32`（含 `hal/esp32_hal.c`）与 `generic` 均通过宿主 `sdcc` 编译校验，`ok=true`、`verification_level=compiled`、信号覆盖 `13/13 (1.0)`、网表与语法错误数组均空（`esp32` HAL 提示未执行目标 ESP-IDF 交叉编译）。
- **无头浏览器实图复核**：V1 渲染 6 张 PNG（含总览与 `crop_deep_*`），清晰复现底层 `3V3`/`SDA` 紧擦、`GND`/`RTS_N` 飞线与 `J1`/`D3` 压焊盘丝印；V2 初版看图配合上游 `D011` 揪出 `D1` 极性标 `K` 偏近焊盘 1 及 `J5`/`SW1` 标题贴近位号，修正后复验 `D011=0`、`PCB_SILKSCREEN_ON_PAD=0`，终版 `pcb_overview.svg` 经多模态逐焊盘确认：`J5`（`+`/`-`）、`D3`/`D4`（`K`/`+`）、`D1`/`D5`（`+`/`K`）、`BZ1`（`+`/`-`）、`SW1`（`ON`/`OFF`）、`J2/J3`（`G/V/C/D`）、`J4`（`G/V/T/R`）、`Q1/Q2`（`B/E/C`）、`Q3/Q4`（`G/S/D`）与网表完全吻合，天线净空框干净无铜。渲染预览图中 PinBridge 自动叠加的灰色器件名与真实白色位号在局部阻容附近存在视觉重影（实际 `.epcb2` 仅保留唯一顶层 `Designator`），`R20`/`D5` 底部丝印贴近板边，打样前可在原生编辑器顺手微调。

**验证边界**：**草稿可生成 ≠ 硬件可安全通电。** `power_on_review.status` 仍为 `manual_review_required`，61 器件均未绑定真实立创 C 码（离线无库诚实声明），未跑客户端原生 ERC/DRC、未联网核验原厂数据手册、未打样/烧录/实物通电。V2 保留唯一 `D006` 未铺地铜告警（打样前须在原生编辑器规划地铜并复核天线区域挖空与 `USB_DP`/`USB_DM` 差分间距）。

## 补充实测：国产平价模型官方 CLI 独立画通双零双层板（独立第二道离线门禁兜底）

在隔离会话中，使用国产平价模型 **DeepSeek V4.1 Flash（高推理档）** 接入官方 `lceda-pro` headless CLI，从一句话需求独立完成一块迷你桌面番茄钟提醒板（`STM32F103C8T6` 主控、Type-C 供电、`AMS1117-3.3` 稳压、2 个按键、红绿双灯、有源蜂鸣器驱动与 SWD 调试口），全程未预设料号清单。

| 实测项 | 收敛终版记录 |
| --- | --- |
| 工程规模 | `30` 器件 / `19` 网络 / `66.04 × 45.974 mm` 双层板 |
| 原理图与 PCB 焊盘一致 | `124/124` |
| 返工收敛轮次（严格口径） | `4` 轮（原理图 `2` 轮 + PCB `2` 轮） |
| 原生 ERC / DRC 终版复查 | 双零（终版确认原生 DRC 布尔复查已清零） |
| PinBridge 严格档（`--min-power-mil 12 --min-signal-mil 6`） | 8+4 项全零，`P0 = 0 / P1 = 0` |

**独立第二道离线门禁兜底价值**：复查日志确认，上游 AI 自行编写的验收脚本误把原生 DRC 返回的数组当作对象读取，导致其误判原生检查已通过（**并非原生检查引擎自身缺陷**）。PinBridge 作为独立第二道离线门禁，在无需重写解析脚本的前提下直接实锤拦下了两项真实风险：

1. **首轮 PCB 返工前**：检出 `PCB_UNROUTED_NET`（**P0**，`GND` 拆为 `5` 组孤岛，含主控多地脚未连至主地）以及 `+3V3` 共 `13` 段 `10 mil` 细电源线（**P1**）；
2. **次轮 PCB 返工前**：检出 `PCB_CLEARANCE_RISK`（**P0**，底层 `GND` 过孔侵入 `SWCLK` 走线 **`-9.3 mil`**，中心距 `7.7` − 线半宽 `5` − 孔半径 `12 = -9.3 mil` 的真实短路风险）。

终版经确认原生 DRC 布尔复查与 PinBridge 严格档均已清零。

**诚实边界**：本实测属独立交互式验证，**不计入按量 API 横向评测（路径 A）**。目标交叉编译阶段因缺少 `arm-none-eabi-gcc`（`toolchain_missing`），未执行 ARM 目标编译；`visual_review_status=not_executed`，且未打样、未上电实测。另客观注记人工看图发现若干旋转器件位号倒置、双丝印等纯外观待微调项。**双零收敛 ≠ 硬件可安全通电。**
