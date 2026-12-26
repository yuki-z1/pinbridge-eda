# PinBridge-EDA 公开可复现测试样例集

本目录提供 **6 套开箱即用的离线 `.eprj3` 样例**，无需个人工程即可复现。01–03 用于原理图体检、固件生成、异常阻断和改版 Diff。04 用于 PCB 排版初筛与 SVG 演示，禁止据此打样或上电。05 和 06 用于对照 CH32V203 与 ESP32 的引脚约束和 HAL 生成结果。

> 05、06 均为**纯手写 MIT 教学与门禁验证样例，禁止直接打样或通电**。

---

## 样例清单与一键复现命令

在仓库根目录执行。PowerShell 使用各段首行初始化，Bash 先执行下列命令，再运行各段的 Python 命令（按需将 `python` 换成 `python3`）。

```bash
export PYTHONPATH="$PWD/src"
```

### 1. `01_normal_stm32_board`（正常参考样例：STM32F103 全物理脚号多外设板）
- **校准边界与工程内容**：按 ST / Sensirion / Winbond 官方数据手册逐脚校准物理脚号，共 21 颗器件 / 18 条网络（全含封装与立创 C 码）：
  - `U1 (STM32F103C8T6 / LQFP-48, C8734)`：完整 48 脚物理编号（`NRST=7`、`PA0=10`、`PA1=11`、`PA4~PA7=14~17`、`PA9/PA10=30/31`、`SWDIO/SWCLK=34/37`、`PB6/PB7=42/43`、`BOOT0=44` 及标准 `VBAT`/`VDD`/`VSS`/`VDDA`/`VSSA`）；
  - `U2 (SHT30-DIS / DFN-8, C77052)`：完整 8 脚物理定义（`1=SDA, 2=ADDR(GND), 3=ALERT, 4=SCL, 5=VDD, 6=nRESET(经 R7 10k 上拉至 VCC_3V3), 7=R(GND), 8=VSS`）；
  - `U3 (W25Q64JVSSIQ / SOIC-8, C179171)`：完整 8 脚物理定义（`1=/CS(经 R8 10k 上拉至 VCC_3V3), 2=DO, 3=/WP, 4=GND, 5=DI, 6=CLK, 7=/HOLD, 8=VCC`）；
  - 外围包含极性明确（`A`/`K`）的 `LED1` + `R1(1k)`、按键 `SW1`、`I2C` 外部 `4.7kΩ` 上拉电阻 `R4/R5`、`NRST` 上拉与滤波 `R3/C4`、`BOOT0` 下拉 `R6`、SHT30 `nRESET` 上拉 `R7`、Flash `/CS` 上拉 `R8`、多路电源去耦电容 `C1~C3/C6/C7(100nF)` + `C5(1uF)` 及 `UART`/`SWD` 调试排针 `J1/J2`。
- **一键运行**：
  ```powershell
  $env:PYTHONPATH = "src"
  python -m pinbridge_eda analyze examples/01_normal_stm32_board
  python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/ex01_normal
  python -m pinbridge_eda verify examples/01_normal_stm32_board --header outputs/ex01_normal/board_pins.h --source outputs/ex01_normal/bringup_test.c
  ```
- **预期结果**：
  - `parse_warnings == []`、`diagnostics.issue_count == 0`（`0 error`、`0 warning`）；
  - 生成 `board_pins.h`（覆盖全部 14 路非电源信号引脚，`100%` 网表一致性校验通过）、ANSI C 自检代码 `bringup_test.c`（可通过本机 `sdcc` / `gcc` 编译）及含 **能力边界声明** 与 **嘉立创 BOM / SMT 贴片友好度摘要** 的 `report.md`。

### 2. `02_faulty_diagnostics_board`（故障阻断演示样例：假连接、冲突位号与损坏日志行）
- **校准边界与工程内容**：`U1 (STM32F103C8T6)` 采用简化演示符号，关键脚号已对齐真实物理编号（如 `NRST=7`、`PA0=10`、`PA1=11`、`PB6/PB7=42/43`、`PA9/PA10=30/31`、`PA4~PA7=14~17`、`VDD_1=24`、`VSS_1=23`），故意保留简化符号以触发 `PIN_COUNT_MISMATCH` 防呆告警，并植入 5 类典型硬件翻车隐患：
  1. 电源网络大小写不一致假连接：`VCC_3V3` vs `Vcc_3V3`（`NET_CASE_MISMATCH`, `error`）
  2. 信号网络手抖换位：`UART_TX` vs `URAT_TX`（`NET_TYPO_SUSPECT`）
  3. 单脚悬空网络：`LED_ORPHAN`（`SINGLE_PIN_NET`）
  4. 重复位号：`R1` 出现两次（`DUPLICATE_DESIGNATOR`, `error`）
  5. 缺封装缺 C 码器件 `TP_BAD`，以及 `.esch2` 文件末尾混入截断损坏 JSON 行
- **一键运行**：
  ```powershell
  $env:PYTHONPATH = "src"
  python -m pinbridge_eda analyze examples/02_faulty_diagnostics_board
  python -m pinbridge_eda generate examples/02_faulty_diagnostics_board --out outputs/ex02_faulty
  ```
- **预期结果**：
  - 5 类植入场景产生 10 条诊断与 1 条解析告警，解析器报告损坏行号。
  - `generate` 触发安全门禁主动阻断（返回退出码 `1`），拒绝生成误导性 `board_pins.h`，仅输出包含中文修复建议的 `report.md`。

### 3. `03_revision_v1_v2`（改版对比演示样例：噪音过滤与语义 Diff 补丁）

本样例专用于改版 Diff，不作为零告警参考板。

- **校准边界与工程内容**：采用对齐真实物理脚号子集的简化演示符号（`PA0=10`、`PA1=11`、`PB6=42`），专门用于测试改版噪音屏蔽与语义 Diff 精确度：
  - `v1/`：`LED_STATUS` 连接 `U1.10 (PA0)`，`LED1` 封装 `0603`；
  - `v2/`：整体原理图元件与导线坐标平移 `(+240, +240)`、所有记录 `ticket` 整体偏移 `+5000`（纯布局/版本噪音），同时真实将 `LED_STATUS` 改接到 `U1.11 (PA1)`、`LED1` 封装改为 `0805`、并新增上拉电阻 `R_PU` 与 `I2C1_SCL`（`PB6`, Pin 42）。
- **一键运行**：
  ```powershell
  $env:PYTHONPATH = "src"
  python -m pinbridge_eda diff examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --out outputs/ex03_diff
  python -m pinbridge_eda diff examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --out outputs/ex03_report_only --report-only
  ```
- **预期结果**：
  - 彻底过滤坐标与 `ticket` 噪音，仅检出 1 处换脚（`LED_STATUS: Pin 10 PA0 -> Pin 11 PA1`）、1 处新增信号（`I2C1_SCL`）、2 处 BOM 变更以及 1 条封装/料号一致性告警（`FOOTPRINT_LCSC_MISMATCH`: `LED1` 封装改为 `0805` 但仍沿用 `0603` 物料 `C2286`），生成精确的 `board_pins.patch`、`diff_report.md` 与编辑器高亮目标清单（追加 `--report-only` 时仅输出报告与 JSON，不生成 `.patch`）。

---

### 4. `04_pcb_layout_demo`（PCB 排版初筛与 SVG 局部放大）

> **边界声明（仅用于软件演示，禁止据此打样或上电）**：该样例为纯手写 MIT 轻量合成样本，专用于验证 PinBridge 离线 2D SVG 渲染与排版体检规则（**非嘉立创客户端原生导出**，不可直接投产或实板验证；真实客户端打开与复杂多层板验证请见下方仓外 `rev3-4layer` / `pix-esp32-p4`）。U1 使用合成测试映射；按 [ST 数据手册 DS12991 图 3](https://www.st.com/resource/en/datasheet/stm32g030j6.pdf#page=29)，STM32G030J6M6 的 SO8N 封装未引出 PA0、PA1，NRST 位于 4 脚，网表一致仅说明两个演示文件相互匹配。

本样例按 MIT 许可发布。原理图、封装及板图均为手工合成，未引用第三方板图。可先对比网表，再查看板图上的两处预设问题。

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m pinbridge_eda analyze examples/04_pcb_layout_demo --review --json
python -m pinbridge_eda pcb-view examples/04_pcb_layout_demo --out-dir outputs/04_pcb_layout_demo --json
```

- `analyze` 应检出 10 个器件、9 条网络，原理图诊断为 0，28 个引脚与 PCB 焊盘网络全部匹配。
- 打开输出目录中的 `pcb_overview.svg`。红色虚线框 #1 标出 R2 与 C3 的 NRST 焊盘重叠（`crop_1_overlap.svg`），橙色虚线框 #2 标出 R3 丝印压住自身 1 号焊盘（`crop_2_silk.svg`）。

也可运行 `python -m pinbridge_eda web` 启动本地工作台，选择 `examples/04_pcb_layout_demo` 工程目录。

---

### 5. [`05_riscv_ch32v203_board`](05_riscv_ch32v203_board/)（CH32V203 与 RISC-V HAL）

完整的 LQFP-48 主控连接 I2C2 温湿度传感器、串口和调试排针。预期解析告警和原理图诊断均为 0，生成结果的 L4 规则集为 `ch32v`，校验覆盖 10/10 个信号脚。

```powershell
$env:PYTHONPATH = "src"
python -m pinbridge_eda analyze examples/05_riscv_ch32v203_board --compact --json
python -m pinbridge_eda generate examples/05_riscv_ch32v203_board --hal ch32 --out outputs/ex05 --json
python -m pinbridge_eda verify examples/05_riscv_ch32v203_board --header outputs/ex05/board_pins.h --source outputs/ex05/bringup_test.c --hal ch32 --hal-source outputs/ex05/hal/ch32_hal.c --json
```

### 6. [`06_esp32_strapping_demo`](06_esp32_strapping_demo/)（ESP32 启动配置与纯输入脚）

预期解析告警为 0，无错误级诊断。查看 `generate --json` 的 `l4_constraints`，GPIO0、GPIO2、GPIO12 各有一条启动采样提醒。GPIO12 的外部上拉冲突是刻意植入的。校验覆盖 8/8 个信号脚，生成的 HAL 禁止 GPIO34 输出，允许 GPIO23 输出。

```powershell
$env:PYTHONPATH = "src"
python -m pinbridge_eda analyze examples/06_esp32_strapping_demo --compact --json
python -m pinbridge_eda generate examples/06_esp32_strapping_demo --hal esp32 --out outputs/ex06 --json
python -m pinbridge_eda verify examples/06_esp32_strapping_demo --header outputs/ex06/board_pins.h --source outputs/ex06/bringup_test.c --hal esp32 --hal-source outputs/ex06/hal/esp32_hal.c --json
```

在仓库根目录设置好 `PYTHONPATH` 后，可用一条命令回归两套样例。

```powershell
python -m unittest discover -s tests -p "test_cross_chip_examples.py" -v
```

---

## 仓外大板压测

以下工程仅作仓外本地对照，未随仓库分发。详见[第三方声明](../THIRD_PARTY_NOTICES.md)。
- **四层板样例**：`rev3-4layer`（`CH32V203C8T6`，294 器件、74 网络，已在仓库验收中实测 0 告警、0 误触发告警且 `sdcc` 编译通过）。公开仓库页面未检索到显式 License 文件。
- **六层板大工程样例**：立创开源硬件平台 `pix-esp32-p4`（[`li-chuang-kai-fa-ban/project_tboybngb`](https://oshwhub.com/li-chuang-kai-fa-ban/project_tboybngb) & [`BitBrow/pix-esp32-p4`](https://github.com/BitBrow/pix-esp32-p4)，硬件授权以原平台页面为准，配套固件仓采用 MIT License，7 页原理图 / 134 器件 / 80 网络 / 490 焊盘），现已支持在本地直接对网页另存的 `.epro2` 文件（或导出的 `.eprj3` 文件夹）执行 `pinbridge analyze`、`generate` 与 `verify` 实测（0 焊盘网络差异 / 0 误触发告警 / `signal_coverage=100%`）。
