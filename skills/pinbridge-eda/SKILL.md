---
name: pinbridge-eda
description: >-
  画板前在原宿主对话中引导单片机课设选题、按已有约束选型并确认选择摘要。已有工程查板直接进入只读检查。
  面向嘉立创EDA专业版（.eprj3 工程目录、网页导出的 .epro2/.epru 压缩包与 lceda-pro CLI）的嵌入式引脚提取、
  板级自检代码生成、硬件改版 Diff 同步与画布实时高亮技能。当用户需要将嘉立创原理图转为嵌入式引脚定义、检查
  引脚冲突/悬空网络、对比两版工程改版差异、检查 PCB 重叠与丝印、渲染整板或局部 SVG，或在编辑器中高亮定位器件时启用。
---

# PinBridge-EDA Agent Skill（严厉执行规范）

> **路径 A · 标准按量 API 横向评测** 仅允许使用具备相应授权的按量 API。严禁使用 Token Plan / Coding Plan、个人订阅凭据或订阅专属端点执行 `bench` 或 `run_benchmark.py` 自动化跑分。
>
> **路径 B · 编程宿主交互式验证** 在授权宿主内交互完成工程任务，单独记录宿主、样例、校验结果与限制，不并入路径 A 的厂商数、Pass@1、Token 成本或排行榜。

> **Agent 读写范围白名单 / 严禁翻读黑名单（最先看这里）**
> - **只需看（白名单）**：仓库根目录 `AGENTS.md`（入口速查）与本文件 `skills/pinbridge-eda/SKILL.md`（唯一核心说明书）；只读 CLI 输出结果与用户指定的目标 `.eprj3` 工程目录、`.epro2`/`.epru` 文件（或 `examples/` 下指定样例）。
> - **严禁主动扫描、翻读、搜索或修改（黑名单）**：`setup_tools/`（仅供人类双击安装可选件）、`src/pinbridge_eda/web/` 及前端静态文件、`src/pinbridge_eda/` 内部 Python 源码正文（常规硬件任务禁止打开、阅读或搜索内部源码）、`tests/`、`benchmarks/`、`docs/`。**黑名单仅限制人工/Agent 阅读或检索源码正文，不影响按下方命令通过 `PYTHONPATH` 正常加载运行 CLI。**
>
> **跨目录免安装黑盒调用（支持 Git 克隆、ZIP 解压兜底 + 外部本地板子目录）**
> 无论用户板子在电脑哪个目录，**无需把板子拷贝进本仓库**，也**严禁盲目 `pip install`**：若网络或 Git 受限，允许通过仓库 ZIP 解压到本地目录后直接以 `PYTHONPATH="<解压目录>/src"` 加载运行 CLI：
> - **Windows PowerShell**：
>   ```powershell
>   $env:PYTHONPATH = "<pinbridge仓库路径>\src"; python -m pinbridge_eda analyze "<用户板子路径>" --compact --json
>   ```
> - **Linux / macOS / Bash**：
>   ```bash
>   PYTHONPATH="<pinbridge仓库路径>/src" python3 -m pinbridge_eda analyze "<用户板子路径>" --compact --json
>   ```
> - **可恢复退出码提示（勿误判失败）**：
>   - `probe --json` 退出码 `1` 且 `offline_ready: true` 表示可选客户端缺失或在线探测超时/未通过。结合 `cli_path`、`doctor`、`sch_netlist_api` 判断，离线核心链路仍可用。
>   - `analyze` 退出码 `2` 仅当 `code == "MULTI_PROJECT_PARENT_DIR"` 时进入多工程发现分流，读取 `discovered_projects` 与可选的 `suggested_diff_pairs`。
>   - 在 Windows PowerShell 下执行 Python 命令时，若因 stderr 警告导致终端出现 `[exit code: 1]`，请以 stdout 实际输出的 JSON 内容（如 `"ok": true`）或末行 `OK` 为准。

---

## 永久工程铁律（全局生效 · 严谨、怀疑、精确）

1. **严谨精确，严禁用软件 Mock 思维糊弄硬件**：
   - 凡涉及真实芯片型号、封装脚号、电气电平或最小系统，必须核对真实数据手册规格，严禁编造简化的假脚号；
   - 报告中的器件数量、引脚号、诊断条目与结论必须与工具实测输出严格一致，杜绝记忆串扰或凭空补全。
2. **不盲信 Skill 与工具 0 报错，保持工程怀疑态度**：
   - 确定性 CLI 只负责证明“提取结果与当前原理图网表一致”，**绝不代表“图纸在物理和电气上安全正确”**；
   - AI 必须承担**「双层职责」**：写 `board_pins.h` 引脚草稿时 **100% 忠实于图纸网表**（防抄错）；但在审查结论中必须**主动质疑图纸合理性**（封装与符号脚数是否匹配如 `PIN_COUNT_MISMATCH`、5V/3.3V 电平容限与跨压上拉、掉电倒灌、去耦电容/复位上拉/回路完整性）。
3. **条件联网核验，离线诚实降级**：
   - 若当前宿主具备联网能力，审查关键主控、外设脚位、5V 耐压（FT）及高低电平门限时，**鼓励主动联网核查原厂数据手册**；
   - 若处于离线环境或无法获取官方 PDF，**不得阻塞主流程**，但必须在报告与回复中显式声明：**「未联网核验原厂数据手册，待人工确认」**，严禁伪装已核验。
4. **严禁伪造成功状态**：
   - `verify` 与 C 编译器编译通过 **≠** 硬件实测通过；
   - 未对接真实外设驱动的 HAL 桩函数**严禁默认返回“通过”或伪造有效回包**（默认必须返回明确未实现错误码如 `PINBRIDGE_ERR_NOT_IMPLEMENTED`；如仅做纯模拟演示，须通过显式宏 `PINBRIDGE_SIMULATION_ONLY` 启用并在输出明确标注 `SIMULATION`）。

### 「草稿交付 vs 上电放行」边界（必守）
- 只要工具返回 **`0 error`**（即使存在 `warning` 如 `I2C_MISSING_PULLUP`、`PIN_COUNT_MISMATCH`、`FLOATING_COMPONENT_TERMINAL`、`PCB_NET_MISMATCH`，或处于离线无原生 DRC 模式），**默认仍应生成并交付 `board_pins.h` 与 `bringup_test.c` 工程草稿并运行 `verify`**（禁止过度保守导致既不交付草稿也不运行校验）。
- 若工程包含 `.epcb2`（`pcb_consistency.checked == true`），应同步核对原理图与 PCB 焊盘网络一致性，并显式提醒用户仍需原生 ERC/DRC 检查走线连通性与铜皮；运行 `diff` 时若出现 `FOOTPRINT_LCSC_MISMATCH` 告警（封装变更但立创 C 码未同步），须在报告中重点提示核对物料一致性。
- 与此同时，必须在报告与回复开头醒目标明：**「此为基于当前原理图的工程草稿与人工必查清单，不构成实物打样或通电安全签核」**，并逐条列出所有未消除风险供人工确认。

---

## 聊天式人机选型引导协议（画板前决策与分流）

优先在原宿主对话里完成选型和查板，网页工作台仅为可选入口。只收到仓库链接时，先问一句“你想从选题开始、按手头条件定方案，还是检查已有工程？”用户已说明意图就直接进入对应分支。画板前选型无需提供工程。

### 首轮分流

**1. 模糊课设 / 开放需求**。“我要做一个单片机课设，功能不能太简单，你看着给我做一个。”

首轮先给 **3 个不同方向**，只请用户选方向。例如：

| 方向 | 能演示什么 | 为何有一定难度 | 主要好处与适用条件 | 最容易卡住的地方与额外工作 |
| :--- | :--- | :--- | :--- | :--- |
| 双人抢答器 | 主持人开局，抢先者亮灯，提前按键判犯规 | 要区分等待、抢答、锁定和复位 | 适合已有按键和指示灯、想让同学参与的演示 | 两人几乎同时按下时容易误判，要调按键消抖和判定顺序 |
| 温度报警器 | 显示温度，越限报警，降温后解除 | 要同时处理采样、阈值设置和异常读数 | 适合有温度传感器、想展示测量过程的课设 | 阈值附近可能反复报警，要调触发和解除条件，缺传感器还需采购 |
| 节奏记忆游戏 | 灯光播放序列，玩家按键复现，逐关加速 | 播放和输入要分时处理，还要记录序列和得分 | 适合有多组灯和按键、想突出程序逻辑的课设 | 切换阶段容易漏按或重复计分，要逐关调试输入时机 |

接着问“你想试哪个？可以换一批、自己出题，也可以告诉我已有器材或截止时间。”**等待用户决定方向**，不得擅自定案、直接画图或写板级代码。

**2. 已有明确约束**。“我想做双人抢答器，手里有 51 开发板，只剩三天。”

沿用双人抢答器、现有开发板和三天期限。只问少量会影响方案的问题，优先问“这块板的具体型号是什么？老师规定了哪些必做功能？”已回答的条件不再问。只比较仍可改变的选择。例如老师要求倒计时，就保留倒计时，在核实板载资源后只比较可行的显示方式。

**3. 已有工程查板**。“帮我查这个工程，别改板。”

跳过选型问答。缺工程时只索取完整的 `.eprj3` 工程文件夹（含 `sch/`）或无密码的 `.epro2` / `.epru` 文件。材料齐全就按 [AGENTS.md](../../AGENTS.md) 第 3、4 节进入只读检查，用黑盒 CLI 执行 `analyze "<工程路径>" --review --json`，按任务范围核对门禁，报告问题位置、原因和未执行项。不得写入原工程，产物仅放在工程外的指定输出目录或 `outputs/`。

### 四条对话式选型纪律

1. **单决定小步比较**。每轮只围绕一个有实际后果的决定，给出 2～3 个可比较选项。逐项说明推荐理由、缺点、额外成本或调试量、适用条件。对新手先讲演示效果、能否按时做完等实际影响，具体参数和依据按需展开。宿主有原生选择卡就用选择卡，否则用编号，接受自然语言回复。为免弹窗遮住正文表格，原生选择卡的每个单行选项都要用几个字说清利弊或适用场景，已有明确约束时优先只问 2～3 个对结果影响最大的分歧项，常规低风险细项可合成一组推荐默认值，一次确认。
2. **授权与回改确认**。用户说“你看着做”时可给推荐组合，方向与关键取舍仍须用户确认。已明确的选择直接沿用，日常细节按授权处理。凡要改掉已确认的功能、预算或器件，先说明影响，得到用户重新确认后再改。
3. **参数与供应诚实核验**。锁定具体型号前，核对原厂数据手册、封装、接口资源和必要的供应信息。价格与库存必须注明渠道、数量口径和日期。缺资料时标明「候选，待核实」，不得编造参数、价格或页码。历史截图仅作交互灵感，不作核验依据。
4. **简短「选择摘要」与局部重检**。每次决定后更新以下四项，允许用户随时回改。上游选项变更后仅重新检查受影响的下游选择。例如换显示模块时重核接口占用、费用和显示测试，保留无关的抢答规则和交期。

### 选择摘要与验收

在对话中请用户核对这四行。以下以已确认抢答规则、尚未选定显示方式为例。

> - **已确认要求**：沿用现有 51 开发板，三天内完成双人抢答，锁定最先按键的人。
> - **仍待决定项**：显示方式，待核对具体板型。
> - **允许替代的范围**：尚未授权替换器件。
> - **如何验证**：两人互换先后顺序各试一次，后按不能覆盖结果，复位后能重新抢答。

#### 从选择摘要到 `requirements.json` 与 `agent-gate` 最小完整示例

用户补充“必须保留两个独立按键，不能合并或删掉任何一个”。本例只跟踪这条决定。

> - **已确认要求**：保留 K1/KEY1 和 K3/KEY3，两键独立触发。
> - **仍待决定项**：显示方式，暂不写入基线。
> - **允许替代的范围**：不得合并或删键，调换接口映射须另获批准。
> - **如何验证**：核对两路网表端点，分别按键并记录是否误触发另一路。

先用工程路径替换 `board`，在工程外生成一次草案。

```sh
python -m pinbridge_eda req-init board --out outputs/requirements.json --json
```

保留草案中核实过的主控、器件、供电轨和接口。把原话及确认要求写入 `user_decisions`，用三组 ID 关联器件、接口与 `manual_verify_items`。用 `blocks_gate` 和 `required_evidence` 指定必需证据。下例是基于合成快照的脱敏需求基线，脚号仅用于演示映射。实测前保持 `pending`，核实后才填真实的 `evidence_ref` 并改为 `verified`，勿照搬示例证据或删去其他核验项。

```json
{
  "schema_version": "1.0",
  "project_name": "Demo",
  "mcu": {"designator": "U1", "name": "Chip"},
  "required_components": [
    {"id": "component-K1", "designator": "K1", "name": "Switch", "footprint": "S", "category": "OTHER"},
    {"id": "component-K3", "designator": "K3", "name": "Switch", "footprint": "S", "category": "OTHER"}
  ],
  "required_power_rails": ["GND", "VCC"],
  "required_interfaces": [
    {"id": "interface-1", "net": "KEY1", "mcu_pin": "1", "role": "GPIO", "peer_designators": ["K1"]},
    {"id": "interface-3", "net": "KEY3", "mcu_pin": "3", "role": "GPIO", "peer_designators": ["K3"]}
  ],
  "manual_verify_items": [
    {
      "id": "trial", "stage": "hardware_bench", "description": "两键分别触发且不串键",
      "blocks_gate": true, "required_evidence": "两键逐一触发记录",
      "status": "verified", "evidence_ref": "示例台架记录第 2 页"
    }
  ],
  "user_decisions": [
    {
      "id": "keys", "user_quote": "必须保留两个独立按键，不能合并或删掉任何一个",
      "confirmed_requirement": "K1 和 K3 各自独立触发，禁止合并或删除",
      "linked_component_ids": ["component-K1", "component-K3"],
      "linked_interface_ids": ["interface-1", "interface-3"],
      "linked_manual_ids": ["trial"]
    }
  ]
}
```

首次核对时锁定基线。以下以 S2 为例，使用本轮真实 ERC 报告，后续沿用同一 `--run-dir` 重跑此命令。

```sh
python -m pinbridge_eda agent-gate board --stage S2_SCH --run-dir outputs/run --requirements outputs/requirements.json --native-report outputs/erc.json --json
```

若用户批准对调映射，在工程和需求中同步调整。保持接口 ID 和 `mcu_pin` 不变，仅交换两行的 `net` 和 `peer_designators`，重新实测并更新证据引用。将下列字段合并到需求顶层，已有历史时只追加新记录。用 `target_id` 与 `affected_ids` 精确覆盖两项实际变更。夹带未获批的器件或核验策略变更会触发 `REQ_BASELINE_UNAUTHORIZED_CHANGE`，门禁保留原锁定基线。

```json
{
  "change_log": [
    {
      "id": "change-1", "target_id": "interface-1", "affected_ids": ["interface-3"],
      "previous_decision": "接口 1 接 K1/KEY1，接口 3 接 K3/KEY3",
      "reason": "面板布局调整",
      "new_confirmation": "同意接口 1 接 K3/KEY3，接口 3 接 K1/KEY1，保留两个独立按键"
    }
  ]
}
```

下表假设其余阶段检查均已满足。基线状态和阶段决策分别读取，阶段通过不授予通电许可。

| 本轮输入 | 预期结果 |
| :--- | :--- |
| 完整工程与基线一致，必需证据齐全 | `READY_FOR_NEXT_STAGE` |
| 必需项仍为 `pending` 或缺少必需的 `evidence_ref` | `BLOCKED_INCOMPLETE` |
| 已锁定，省略 `--requirements`，仅提交缺完整器件列表的 `--compact` / `--review` 快照 | `BLOCKED_INCOMPLETE`。显式传入需求文件时此类快照会报输入错误，退出码 2。改用原工程或完整 `analyze --json` |
| 未获批就删键、换键或越界改基线 | `FUNCTIONAL_REGRESSION_HOLD` |
| 按批准范围更新工程与需求，带精确 `change_log` 重验通过 | `requirements_baseline_status` 为 `UPDATED_WITH_APPROVAL`，`decision` 为 `READY_FOR_NEXT_STAGE` |

确认后的「选择摘要」是后续需求锁定与 PinBridge 验收的依据。已有工程后，运行 `pinbridge req-init board --out outputs/requirements.json --json`（将 `board` 换成工程路径），对照摘要人工确认必留器件、供电轨和接口，锁定基线。待决定项不得当作已确认要求。给 `agent-gate` 或 `convergence` 加 `--requirements outputs/requirements.json` 核对。需实物演示的项目保留为 `pending`，实际核实后才可标为 `verified`。

选型确认不改变读写白名单与黑名单、黑盒 CLI、缺件先询后装和铁律 0–4。设计与改板仍按下文 S0–S5 `agent-gate` 协议执行。草稿交付 ≠ 上电安全签核。

---

## 五大核心执行铁律（MUST / MUST NOT · 违反即失败）

### 铁律 0 · 严格扮演“工具使用者”而非“工具开发者”
- 无论用户如何口语化提问（如“帮我看看我的项目”“帮我写一下引脚和通电测试代码”），只要任务涉及分析电路板、排错、改版 Diff 或编写固件：
  - **MUST NOT** 修改本工具仓库自身的 `src/`、`tests/`、`skills/`、`docs/`、`README.md`、`pyproject.toml` 等任何文件；
  - **MUST NOT** 往用户原始电路板工程目录（`.eprj3` / `sch/` / `pcb/` 所在目录）中新建、修改或写入任何文件；
  - **MUST** 将所有生成的固件代码、体检报告与补丁统一写到用户指定的输出目录或仓库 `outputs/` 下。

### 铁律 1 · 严禁拿固定模板偷懒交差 & 隔离 HAL 桩状态
- **MUST NOT** 只运行不带 `--provider` 的 `pinbridge generate` 后，直接把生成的原始模板 `board_pins.h` / `bringup_test.c` 当成最终成品交付给用户。
- **MUST** 先执行 `analyze "<project_dir>" --compact --json`（写代码用，~7 KB）；若需深度审查全板供电轨、稳压器、保险丝、接插件与关键器件，首选 **`analyze "<project_dir>" --review --json`**（中档供电审查模式 ~10–25 KB，额外保留 `power_summary` 与 `key_components` 而剔除庞大坐标与导线），仅在确需全部图元坐标时才调用不带参数的完整 `analyze "<project_dir>" --json`，拿全真实硬件真相（引脚物理号、有效电平、外部上下拉、I2C 上拉电源轨电压、外设型号、通信总线及独立 `power_on_review` 通电边界）。
- **MUST** 由你（AI 宿主）基于上述真实信息**亲手编写或实质性升级** `board_pins.h` 与 `bringup_test.c`：
  - `board_pins.h`：**严格分离封装物理脚号（`*_NUM` / `*_PACKAGE_PIN`）与 MCU GPIO 端口/位掩码（`*_GPIO_PORT` / `*_GPIO_BIT` / `*_GPIO_MASK`）**，严禁把 LQFP 封装物理脚号直接传给 HAL GPIO 位掩码参数；包含网络名、外设有效电平/上下拉/开漏配置注释，以及具体外设参数/寄存器/I2C 地址等板级常量；
  - `bringup_test.c`：包含分阶段通电自检逻辑（如按键防粘连、安全驱动 LED/点阵、传感器 ID 读取、Flash JEDEC ID 核验等）与可移植 HAL 宏隔离；**对 LED 目视和按键读取等无法闭环自证的阶段使用 `PINBRIDGE_STATUS_MANUAL_CHECK` 语义，严禁伪报自动 `PASS`**；
  - **专用硬件脚禁操作硬约束**：凡 `analyze` 返回 `software_gpio: false` 的专用硬件脚（明确无 GPIO 能力的 `NRST`/`RESET`、`BOOT0`、电源/地，以及实际连接了晶振、SWD/JTAG 下载排针或 **USB 差分接口 `USB_DM`/`USB_DP`/`PA11`/`PA12`** 的复用脚，具体以 `analyze` 返回的 `software_gpio` 字段为准），**仅在 `board_pins.h` 中做引脚锚点与注释声明，严禁在 `board_pins.h` 输出 GPIO 掩码宏或在 `bringup_test.c` 中调用任何 GPIO 读写或配置函数**（`hal_gpio_config`/`hal_gpio_read`/`hal_gpio_write` 等）；`PB2/BOOT1` 及实际作为普通 GPIO 使用的复用脚保持 `software_gpio: true`，正常对待；
  - **外部传感器回包校验与 HAL 桩隔离**：外部传感器读取测试（如 I2C 状态字 / WHO_AM_I / SPI Flash JEDEC ID）应主动判别全 `0x00` 或全 `0xFF` 等异常回包并判错；**默认未对接真实驱动的 HAL 桩函数必须返回明确未实现码（`PINBRIDGE_ERR_NOT_IMPLEMENTED`），严禁默认返回伪造的“通过/有效器件 ID”**；如需纯软件模拟演示，必须通过 `#ifdef PINBRIDGE_SIMULATION_ONLY` 显式隔离并在运行输出中标注 `SIMULATION`。

### 铁律 2 · 严禁跳过双安检
- 只要你产出、修改或覆盖了任何 `.h` / `.c` 文件，**MUST** 调用 `verify --json` 执行双安检（引脚网表一致性核验 + 本机 C 编译器 `gcc`/`clang`/`sdcc` 语法编译检查）：
  ```powershell
  $env:PYTHONPATH = "src"; python -m pinbridge_eda verify "<project_dir>" --header "<out_dir>/board_pins.h" --source "<out_dir>/bringup_test.c" --json
  ```
- **MUST** 交付草稿前，`verify --json` 必须同时满足 `ok == true`、`verification.signal_coverage == 1.0`、`verification.errors == []`、`syntax_check.errors == []`，且 `verification_level` 为 `"compiled"` 或 `"static_only"`。如实报告级别，前者表示本机 C 编译器校验通过，后者仅静态检查，不计入真实编译通过统计。`"failed"` 禁止交付。
- 若 `verify` 报错，**MUST** 依据返回的 `errors` 逐条自行修复并重跑 `verify`（最多自修复 2 轮；2 轮仍失败须如实汇报报错）。

### 铁律 3 · 严禁擅自发散与翻读黑名单目录
- 在服务普通用户查板、排错、做改版 Diff 或生成固件代码时：
  - **MUST NOT** 翻读 `src/pinbridge_eda/`（含 `web/`）、`tests/`、`benchmarks/`、`docs/`、`setup_tools/` 目录下的文件；
  - **MUST NOT** 临时编写或拼接 Python 脚本去猜/调用内部函数名；
  - **MUST NOT** 擅自运行项目的单元测试（`python -m unittest ...`）或 `benchmarks/` 压测脚本。
- 一切硬件分析、校验与对比信息**只允许通过标准 CLI 黑盒命令获取**；所有必知规矩已全部写在本说明书中。

### 铁律 4 · 缺完整工程主动索要 & 致命错误阻断
- **完整工程路径要求**：离线解析支持传入完整的 `.eprj3` 工程文件夹（同时包含 `.eprj3` 索引文件以及配套的 `sch/*/*.esch2` 原理图/器件文件），**也支持直接传入嘉立创专业版网页导出的 `.epro2`（含 `.epru`）工程文件**；若仅提供了单个孤立的 `.eprj3` 索引文件，则会明确拦截。
- **遇到残缺/加密/损坏工程立即停手**：当用户只提供了单个孤立 `.eprj3` 文件，`analyze` 返回 `is_orphan_index=true`、`has_schematics=false`、`status="incomplete"`、`component_count=0`，或遇到密码加密/损坏的 `.epro2`（错误码 `EPRO2_ENCRYPTED` / `EPRO2_CORRUPTED`）时，**MUST NOT** 猜测引脚或强行写代码；**MUST** 停下来用通俗大白话告诉用户缺少配套原理图数据或需导出无密码版本后再继续。
- **遇到多工程父目录处理规则（统一口径）**：当 `analyze` 返回错误码 `MULTI_PROJECT_PARENT_DIR` 时：
  - 若用户已在提示中**明确要求批量检查/处理全部工程**，则直接按 `discovered_projects` 逐个执行分析（若同时返回 `suggested_diff_pairs` 可顺便或直接调用 `diff` 做改版对比）；
  - 若用户只丢了一个包含多个工程的父目录且**未指明处理范围**，则直接列出 `discovered_projects`（及可选 `suggested_diff_pairs`）请用户选定目标子工程。
- **致命故障严禁硬写固件**：当 `analyze` 存在 `parse_warnings`（日志文件损坏）或 `severity == "error"` 电气假连接/重复位号（例如 `NET_CASE_MISMATCH`、`DUPLICATE_DESIGNATOR`），或 `generate` 触发安全门禁拦截（exit code 1）时，**MUST NOT** 强行编造固件头文件或 C 代码，**MUST** 仅输出清晰的大白话中文故障定位与修复指引（可运行 `generate` 生成仅含体检报告的 `report.md`）。

---

## `verify` 硬规矩与 `@pinbridge` 写法（省去翻源码）

### 标准 `@pinbridge` 头文件最简示例（对齐 STM32F103C8T6 LQFP-48 真实物理脚号）

```c
#ifndef BOARD_PINS_H
#define BOARD_PINS_H

/*
 * 草稿声明：本文件严格提取自当前原理图网表，不构成实物通电安全签核。
 * 主控: U1 STM32F103C8T6 (LQFP-48) | 注意: 电源脚不标注 @pinbridge
 */

/* PA0 -> LED_STATUS: LED1 阴极经 R1(1k) 接地（高电平有效，推挽输出） */
#define PIN_LED_STATUS_NUM 10 /* @pinbridge pin=10 net=LED_STATUS */
#define PIN_LED_STATUS_PACKAGE_PIN 10u
#define PIN_LED_STATUS_GPIO_PORT "GPIOA"
#define PIN_LED_STATUS_GPIO_BIT 0u
#define PIN_LED_STATUS_GPIO_MASK (1u << 0)
#define LED_STATUS_ACTIVE_HIGH 1

/* PA1 -> KEY_USER: SW1 另一端接地且无外部上拉（低电平有效，须开内部上拉） */
#define PIN_KEY_USER_NUM 11 /* @pinbridge pin=11 net=KEY_USER */
#define PIN_KEY_USER_PACKAGE_PIN 11u
#define PIN_KEY_USER_GPIO_PORT "GPIOA"
#define PIN_KEY_USER_GPIO_BIT 1u
#define PIN_KEY_USER_GPIO_MASK (1u << 1)
#define KEY_USER_ACTIVE_LOW 1

/* PB6/PB7 -> I2C1: 经 R4/R5(4.7k) 上拉至 VCC_3V3（须配开漏输出 AF_OD） */
#define PIN_I2C1_SCL_NUM 42 /* @pinbridge pin=42 net=I2C1_SCL */
#define PIN_I2C1_SCL_PACKAGE_PIN 42u
#define PIN_I2C1_SCL_GPIO_PORT "GPIOB"
#define PIN_I2C1_SCL_GPIO_BIT 6u
#define PIN_I2C1_SCL_GPIO_MASK (1u << 6)
#define PIN_I2C1_SDA_NUM 43 /* @pinbridge pin=43 net=I2C1_SDA */
#define PIN_I2C1_SDA_PACKAGE_PIN 43u
#define PIN_I2C1_SDA_GPIO_PORT "GPIOB"
#define PIN_I2C1_SDA_GPIO_BIT 7u
#define PIN_I2C1_SDA_GPIO_MASK (1u << 7)

#endif /* BOARD_PINS_H */
```

### 5 条不可违背的校验红线

1. **电源脚不计入覆盖率**：`role == "POWER"` 的引脚不参与信号脚覆盖率统计，不要为电源脚瞎写 `@pinbridge` 标注；若要对某信号脚写，也必须保证 `pin=<num>` 与 `net=<net>` 真实存在。
2. **信号脚必须 100% 覆盖**：`analyze --compact --json` 中所有 `net != null` 且 `role != "POWER"` 的主控引脚，**MUST** 全部在 `board_pins.h` 中出现对应的 `/* @pinbridge pin=<num> net=<net> */` 标注，覆盖率必须达到 `100%`（`1.0`）。
   - `ORPHAN_PINBRIDGE`：禁止把 `@pinbridge` 写在独立注释块中，必须与有效的 `#define` 宏同行。
   - `UNVERIFIED_PACKAGE_PIN`：独立行的 `*_PACKAGE_PIN` 必须自带有效同行标注，或绑定同前缀且已标注的 `*_NUM`，封装脚号必须一致。
3. **`*_NUM` / `*_PACKAGE_PIN` 宏值必须严格等于 `pin=<num>`**：凡是同行定义以 `_NUM` 或 `_PACKAGE_PIN` 结尾的宏（如 `#define PIN_KEY_USER_NUM 11 /* @pinbridge pin=11 net=KEY_USER */` 或 `#define BOARD_KEY_PACKAGE_PIN 11u /* @pinbridge pin=11 net=KEY_USER */`），宏展开值剥离 `u`/`UL` 后缀后必须与 `pin=` 完全一致；`net=` 必须与网表网络名**区分大小写逐字一致**，不可改名或省略。
4. **严禁重复 `#define` 同名宏**：全头文件内（除 `#ifndef GUARD` 紧跟的 `#define GUARD` 外）绝不允许出现两个同名的 `#define` 宏。
5. **C 代码必须兼容 ANSI C / `sdcc`**：本机 C 语法检查可能调用 `sdcc`、`gcc` 或 `clang`。编写 `bringup_test.c` 时**MUST**遵守：
   - 所有局部变量声明必须放在函数或 `{}` 代码块**最开头**（禁止在语句中间 `for (int i = 0; ...)` 或混写变量声明）；
   - 严禁声明大栈数组（避免 8051/小内存模式栈溢出），严禁使用 C++ 风格变长数组或 GNU 扩展；
   - 保留 `#ifndef PINBRIDGE_HAL_PROVIDED` 条件编译接口（默认返回 `PINBRIDGE_ERR_NOT_IMPLEMENTED`，仅 `#ifdef PINBRIDGE_SIMULATION_ONLY` 可模拟演示），不直接 `#include` 不存在的厂商 SDK 头文件，确保零外部依赖即可单文件编译通过。

---

## 非多模态/未知模型诚实降级

当 `layout_check.visual_review_executed === false` 时，即使 `supports_vision == true`，也必须明确说明尚未执行 AI 实图视觉复核。不得暗示 AI 已审核 PCB 实图。`visual_review_status` 为 `not_executed` 表示未执行，为 `skipped` 表示无有效板图已跳过。

不得阻塞离线主流程。图面检查须报告坐标初筛结果和生成的 SVG 路径，明确声明“未执行 PCB 局部实图视觉复核”。即使模型支持看图，离线 CLI 仍未验证器件空间错层和丝印人工可读性，请人工查看局部视图。无有效板图时说明已跳过。

## 宿主设计与改板协议（S0–S5）

Codex、Antigravity、Claude Code 在授权宿主内按下表执行。下文四步闭环仍用于离线分析与固件草稿。Core 负责确定性检查，Agent 中间层 `agent_workflow.py` 负责阶段门禁与留证，宿主负责操作、说明和请求人工决定。

1. **S0 隔离会话与关闭验证**。记录已有编辑器会话和工程版本。在授权副本上操作，为本次任务分配工程外独立目录，逐轮复用。先验证能打开、关闭自建会话并确认列表中已消失。不得关闭用户原会话，无法确认隔离时停手。
2. **S1 先验器件**。逐项核对立创 C 码、型号、封装、符号引脚与原厂脚表，确认电源、专用脚、极性及电平。证据不足时标注待确认，禁止凭相似型号补脚。
3. **S2 原理图落栅格与双检**。检查线端吸附、结点与标签，保存并重新读回网表。导出原生 ERC 原始 JSON，执行 `pinbridge agent-gate board --stage S2_SCH --run-dir outputs/run --native-report outputs/erc.json --json`，同时核对 Core 诊断和 ERC。
4. **S3 先过布局再布线**。复核板框、接口方向、去耦距离、重叠和丝印，执行 `pinbridge agent-gate board --stage S3_LAYOUT --run-dir outputs/run --json`。禁止带着未解决的门禁阻断转入布线，布局阶段遇到预期飞线阻断须交人工判断。
5. **S4 布线与验收**。自动及手动布线均须显式设置线宽（mil >= 5），按板厂规则和载流要求提高下限。将实际板规写入 profile，导出本轮原生 DRC，强制执行 `pinbridge agent-gate board --stage S4_PCB --run-dir outputs/run --profile outputs/rules.json --native-report outputs/drc.json --json`。必须读回本轮落盘结果。
6. **S5 固件双安检与签核**。有主控时先执行下文的 `verify` 双安检，再执行 `pinbridge agent-gate board --stage S5_FINAL --run-dir outputs/run --header outputs/board_pins.h --source outputs/bringup_test.c --json`。保留适用板规与原生报告参数，要求目标编译时追加 `--target-compile`。无主控工程省略固件参数并说明。直接读取 `workflow_state.json`、`workflow_report.md` 和对应轮次，列出决策、未执行项、已接受风险及理由。关闭自建会话并再次检查会话列表。

**硬禁令**。宿主 AI 禁止手写原生 ERC/DRC 解析脚本、手改账本、越过 `agent-gate` 决策码宣布通过或声称“全部检查通过”。原生回包必须原样提供，无法取得时用 `require_native_check: true` 保留缺口。不得用上一轮结果代替本轮检查。

仅 `READY_FOR_NEXT_STAGE` 可推进。遇 `BLOCKED_INCOMPLETE` 补证，`FUNCTIONAL_REGRESSION_HOLD` 核实功能损失，`ESCALATE_TO_HUMAN` 停止自动返工，`MUST_FIX_P0` 修复后重跑，`USER_DECISION_P1` 请设计者决定。仅经明确授权才能使用 `--allow-functional-regression` 或 `--accept-p1 "风险ID:理由"`。按规则码接受会覆盖同码风险，优先指定精确 ID。签核不代表允许打样或通电。

## 标准 4 步作业闭环

1. **第 1 步 · 按需取数与工程怀疑**：
   写代码执行 `analyze "<project_dir>" --compact --json`；审查电源与关键器件执行 `analyze "<project_dir>" --review --json`（仅在需要全量坐标图元时跑完整 `analyze "<project_dir>" --json`）。检查 `project_health`、`parse_warnings`、`diagnostics.issues`（含 `PIN_COUNT_MISMATCH`、`PCB_NET_MISMATCH`）及独立 **`power_on_review`**（永远把“草稿可生成”与“硬件可安全通电”严格解耦）；若缺工程文件、遇到多工程父目录（退出码 2 且 `code == "MULTI_PROJECT_PARENT_DIR"`）或发现 `error` 级故障，按「铁律 4」处理并立即停止写代码。若仅含 `warning` 或 `0 error`，继续交付工程草稿并记录所有隐患。
2. **第 2 步 · 读懂外设极性并核查手册**：
   直接读取输出中的 `mcu.pins[]`：结合 `role`、`peers`、`polarity_summary` 与 `drive_hints`，确定所有 LED 有效电平、按键上下拉需求、I2C 上拉电源轨、USB/SWD/晶振/复位等 `software_gpio: false` 专用脚及器件供电轨；条件允许时联网核查原厂数据手册，离线时显式声明「未联网核验原厂数据手册，待人工确认」。
3. **第 3 步 · 编写/升级固件草稿**：
   按「铁律 1」与「5 条校验红线」编写或升级 `<out_dir>/board_pins.h` 与 `<out_dir>/bringup_test.c`（HAL 桩默认不伪报通过）。
4. **第 4 步 · 强制双安检后交付草稿与审查清单**：
   运行 `verify "<project_dir>" --header "<out_dir>/board_pins.h" --source "<out_dir>/bringup_test.c" --json`，确认满足铁律 2 全部条件 后再向用户交付工程草稿、能力边界声明（不构成上电签核）、人工必查清单与数据手册核验状态。

---

## v0.4.0 接口审计与返工复核

`analyze` 的 P1 风险提前说明覆盖 Type-C 端接 `USBC_CC_RESISTOR_ISSUE`、I²C 上拉 `I2C_PULLUP_MISSING`、晶振负载 `XTAL_LOAD_CAP_ISSUE` 和稳压器去耦 `REGULATOR_DECOUPLING_MISSING`。先看 `targets` 与 `fix_hint_zh`，核实模块自带器件、协议芯片和手册要求。旧诊断会去重，CC 短接或共用提示仍需单独核查。

- 按改版顺序运行 `pinbridge convergence v1 v2 --label 初版 --label 复查 --out outputs/revisions --json`。至少提供两个工程或分析 JSON。省略 `--out` 时只打印，省略 `--json` 时显示 Markdown。核对各轮新增与解决项，避免总数相同掩盖回归。
- 运行 `pinbridge report project --out outputs/signoff.html --json` 导出单文件离线报告，可用 `--board`、`--mcu` 指定板与主控。两条命令均支持 `--min-power-mil`、`--min-signal-mil`、`--clearance-mil`。产物放在工程目录外。签核前仍需人工看图、核对手册并运行原生 ERC/DRC。

## v0.4.0 统一 CLI 命令速查（`pinbridge` 或 `python -m pinbridge_eda`）

`analyze --compact --json` 按实际字段 `component_count`、`net_count`、`schematic_count`、`pcb_count`、`mcu`、`diagnostics` 与 `power_on_review` 读取。需要排查重叠、丝印压焊盘、同面丝印文字互叠或查看局部图时使用 `pcb-view`。

离线 CLI 正常生成 `board_pins.h`、`bringup_test.c`、`report.md`（支持 `--hal generic|stm32` 输出独立 HAL 适配骨架与 7 行分项验证矩阵）。调用模型生成另含实际调用轨迹 `llm_trace.json`。Web 工作台导出按所选功能含 `verify_trace.log`。故障阻断仅出 `report.md`。PCB 图面检查输出整板及按问题裁剪的局部 SVG 与 JSON。Diff 输出 `diff_report.md` 与可选 `board_pins.patch`。

| 场景 | 标准命令 | 说明 |
| :--- | :--- | :--- |
| 需求草案 | `pinbridge req-init board --out outputs/requirements.json --json` | 人工确认后用 `--requirements` 核对 |
| 证据复核 | `pinbridge check-evidence board --report outputs/analysis.json --json` | 过期须重跑 |
| 阶段门禁 | `pinbridge agent-gate board --stage S2_SCH --run-dir outputs/run --native-report outputs/erc.json --json` | 可追加 `--evidence-report` |
| PCB 图面初筛 | `pcb-view "<dir>" --out-dir outputs/pcb_demo --json` | 输出总览与局部 SVG，可用 --board 选板 |
| 供电与图面审查 | `analyze "<dir>" --review --pcb-view-dir outputs/pcb_review --json` | 返回 layout_check 坐标告警与视图路径 |
| 精简查板（AI 写代码首选） | `analyze "<dir_or_epro2>" --compact --json` | 支持 `.eprj3` 目录与 `.epro2` 文件；~7–12 KB，省略全量清单与 `layout_preview` |
| 供电审查（中档防爆上下文） | `analyze "<dir>" --review --json` | ~10–25 KB，保留 `--compact` 全部内容及 `power_summary` / `key_components`，剔除 `wires` 与坐标 |
| 完整查板（全量坐标/图元） | `analyze "<dir>" --json` | 输出全量 `components`、`key_components`、`power_summary`、`wires`、`bounds` |
| 联动编辑器在线提取 | `analyze "<dir>" --live --json` | 读取运行中的嘉立创EDA专业版在线网表与 DRC |
| 指定主控芯片 | `analyze "<dir>" --mcu U1 --compact --json` | 多颗芯片时手动锁定主控位号 |
| 双安检（必跑） | `verify "<dir>" --header "<h>" --source "<c>" --json` | 引脚 `@pinbridge` 网表核验 + 本地 C 编译器检查 |
| 输出体检报告 / 基线 | `generate "<dir>" --out "<out>" [--hal stm32] [--pcb-view-dir "<p>"] --json` | 故障板返回 exit 1 仅产 `report.md`；支持 `--hal` 与 `--pcb-view-dir`；禁直接交模板 |
| 硬件改版 Diff（含补丁） | `diff "<v1>" "<v2>" --out "<out>" --json` | 过滤坐标噪音，输出语义 Diff 与 `board_pins.patch` |
| 硬件改版 Diff（仅报告） | `diff "<v1>" "<v2>" --out "<out>" --report-only --json` | 仅输出中文改版报告与差异 JSON，不生成 `.patch` 代码补丁 |
| 画布交叉高亮 | `highlight --components U1,U5 --nets IMU_CS` | 在嘉立创EDA中缩放高亮定位器件或网络 |
| 启动本地网页工作台 | `web --host 127.0.0.1 --port 8765` | 零第三方依赖可视化界面 |
| 探测本机环境 | `probe --json` | 一次探测 `lceda-pro` CLI、编辑器连通与 `c_compiler` 状态 |

---

## 合规与安全红线

- **Token Plan / Coding Plan**：订阅套餐（含 `sk-sp-` 密钥与订阅专属端点如阿里云百炼 Coding Plan `https://coding.dashscope.aliyuncs.com/v1`、火山方舟 Coding Plan `https://ark.cn-beijing.volces.com/api/coding/v3`）仅限个人在官方许可编程宿主内交互使用，**MUST NOT** 用于 `bench` 或 `benchmarks/run_benchmark.py` 自动化跑分压测。
- **密钥与编辑器安全**：**MUST NOT** 将任何 API Key 写入代码、日志或仓库；通过 `highlight` / `--project` 临时打开编辑器会话测试后，应使用 `--close-after` 清理，绝不关闭用户自己的编辑器窗口。

---

## 可选能力：调用模型生成与高级功能（非默认、按需触发）

- 常规电路体检、`board_pins.h` 与 `bringup_test.c` 任务中，**MUST NOT 主动调用** `generate --provider` 或额外运行 3 项高级功能（上电前安全核查 / 外设驱动模板 / BOM 优化与替代建议），防止拉长思考时间与浪费额度。
- 仅当用户**主动点名需要**上述某一项高级产出时才按需执行：
  - 严格基于 `analyze` 拿到的真实网表、极性摘要与 BOM（编写外设驱动模板时必须严格对齐 `board_pins.h` 引脚宏），严禁编造网表外引脚或物料；
  - **MUST** 在输出开头固定附注：`> 结果仅供参考，通电与打样前请人工复核。`

---

## 「本机缺件先询后装」交互协议

- 探测到本机缺少可选组件（如 C 编译器 `sdcc`/`gcc`/`clang` 或嘉立创客户端 `lceda-pro` CLI）时，**MUST NOT** 擅自下载/安装，也 **MUST NOT** 中断离线核心主流程。
- **MUST** 先用简洁人话告知用户「缺什么、装了多什么能力、不装也能跑完离线体检与代码生成」（如：缺 C 编译器时仍可跑静态语法核对，Windows 如需本机 C 编译器校验可运行 `setup_tools\一键安装_C编译器_SDCC.bat`），由用户自行决定安装或跳过。

### 离线可选检查

沿用上文零依赖 `python -m pinbridge_eda` 前缀，只读工程，输出置于工程外。

- `sch-view project --out-dir outputs/sch --json` 导出逐页 SVG。`review-pack project --out-dir outputs/review --json` 导出脱敏双图包。生成图片后仍须看图复核。
- `pcb-view project --out-dir outputs/pcb --clearance-mil 4.5 --min-power-mil 8 --min-signal-mil 6 --json`。间距范围 0.5–50 mil，线宽范围 0.5–100 mil，默认电源 8、信号关闭。`analyze --pcb-view-dir outputs/pcb` 同样支持这三项。
- `verify project --header outputs/board_pins.h --source outputs/bringup_test.c --target-compile --json` 可用 `--hal` 指定目标，提供 `--hal-source` 时优先编译该文件。单独记录 `target_compile.status`，缺工具链或 SDK 时不得声称已完成目标编译。编译失败停止交付。

## v0.4.0 结果判读与交付说明

Grok 反馈的 4 条 P1 修补涵盖以下情形。存在 `SKIPPED` 时须列明未执行项，不得宣称整板签核。工程含 PCB 但省略 `--pcb-view-dir` 时，查看 `skipped_checks` 警告。`BLOCKED_INCOMPLETE` 报告的待办与阻断理由保持一致。`native_drc` 为 `FAIL` 时，决策理由明确记录失败。

`STALE_EVIDENCE` 必须重跑。`parse_coverage` 区分主记录与已知忽略元数据，识别不代表参与电气计算。

- **孔边铜距**。第 8 项 PCB 深度体检 `PCB_NPTH_COPPER_INTRUSION` 测量走线、铜焊盘和过孔到显式 NPTH 圆孔或旋转槽孔边的最小距离。距离 `<= 0` 记 P0，正距离 `< clearance_mil` 记 P1。封装内及板级 `layerId=12` 的无网络 FILL 圆孔与闭合槽孔也纳入检查，按实例原点、镜像和旋转换算位置。无网 PTH 仍是金属化孔。检查不覆盖铺铜区域轮廓（`pours`）、独立未知 `HOLE` 图元及螺丝头、垫圈、外壳的三维干涉。
  默认间距仍为 `4.5 mil`（未放宽）。TRIO `04` 实测识别 9 孔并命中 3 处穿孔 P0（`J1` `e55`/`e56` `VBUS`、`K2` `e11` `GND`），TRIO `05` 识别 9 孔且 0 误报。30 入口只读校准为 `8 SKIPPED + 22 PASS + 0 HIT`，共识别 220 个 NPTH 孔（PAD 135 + 层 12 FILL 85），最小孔边铜距 `5.96 mil`。
- **检查执行状态**。`verify`、`analyze`、`repair_brief` 和 `html_report` 保留原字段，顶层新增 `check_statuses` 与 `all_requested_checks_passed`。报告顶部用五态徽章区分 `PASS / FAIL / SKIPPED / UNAVAILABLE / UNKNOWN`（通过、失败、跳过、不可用、未知）。`ok=true` 表示命令正常完成。仅当已请求的检查均执行且通过时，`all_requested_checks_passed=true`。未请求项可跳过。只要有非 `PASS` 项，就逐项说明，不能笼统写“全部检查通过”。
- **最小功能保持**。`convergence.py` 比较脱敏拓扑摘要，提示主控变更、器件位号增删（含总数不变的替换）、主控已连脚断连或改标 NC、固件有效信号数减少。端点完整保留的纯网络改名不报警。端点丢失、`KEY1↔KEY3` 映射互换、旧网名重绑定与多网合并会触发功能变化提醒，不计入 P0/P1。棒 41 的 `agent-gate` 宿主中间层随 v0.3.1 发布，默认将功能退化置为 `FUNCTIONAL_REGRESSION_HOLD`。
- **收敛复核**。`convergence` 将跳过 PCB 检查后消失的问题列入 `unverified`，不计为已解决。已执行的深检被跳过，或放宽间距、电源线宽、信号线宽阈值后原告警未按原标准复核时，即使末轮为零也不判收敛。恢复检查并按原标准或更严标准清零后可重新收敛。
- **色标与拼写**。`NET_TYPO_SUSPECT` 仅在 `_`、`-` 等分隔边界上恰有一段不同、该段两侧均为 `{R, G, B, W, Y}` 中的单字母且两网各连至少 2 脚时豁免色标变体。保留 `LED_CTRL`/`LED_CRTL`、`LED_RED`/`LED_RDE`、`LED_ON`/`LED_NO` 和单脚悬空的 `LED_R`/`LED_G` 告警。

**验证范围**。宿主机回归包含 47 个模块共 1091 项单测（验收目标 `1091/1091`）。路径 A 按量 API 实测 6 家，首轮 9/9。路径 B 的 Agent 宿主实测 9 款独立留证，不并入路径 A。内置适配模板覆盖 11 家，CLI `bench --list-providers` 列出 12 个提供方 ID。

四端零门槛交付（GitHub / PyPI / 零 CDN 在线展台 / 嘉立创扩展广场）+ Windows 免装便携包 + 演示视频。

## 离线验收证据与需求核对

- 用 `req-init board --out outputs/requirements.json --json` 生成需求草案。人工确认必留器件、供电轨和接口后保留基线。人工与实物项初始为 `pending`，核实后可改为 `verified`。给 `agent-gate` 或 `convergence` 加 `--requirements outputs/requirements.json` 核对当前轮或末轮。
- CASE-013 用 `check-evidence board --report outputs/analysis.json --json` 校验旧报告，或给 `agent-gate` 加 `--evidence-report outputs/analysis.json`。指纹过期（`STALE_EVIDENCE`）需重跑检查，缺指纹需补证。紧凑报告只能核对摘要与文件数。
- `parse_coverage` 表示日志记录识别范围。请单独查看跳过行、未处理类型与未识别内嵌文档。指纹一致或覆盖率 100% 均不授予通电许可。
