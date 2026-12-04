# PinBridge-EDA 公开可复现测试样例集

本目录提供 **3 套开箱即用的 `.eprj3` 标准工程**，覆盖“硬件验收体检 → 零幻觉固件生成 → 异常安全阻断 → 改版 Diff 补丁”全流程，任何开发者无需配置个人工程即可一键复现。

---

## 样例清单与一键复现命令

> 在仓库根目录运行以下命令（安装后可用 `pinbridge` 替代 `python -m pinbridge_eda`）：

### 1. `01_normal_stm32_board`（正常场景：STM32F103 多外设板）
- **工程内容**：`STM32F103C8T6` 主控（`LQFP-48`, `C8734`）连接 LED 指示灯、按键、复位上拉、I2C 温湿度传感器（`SHT30-DIS`）、SPI Flash（`W25Q64JVSSIQ`）与 UART 调试口，共 9 颗器件（含立创 `Basic Part` 与 `Extended Part`）、15 个电气网络。
- **一键运行**：
  ```powershell
  $env:PYTHONPATH = "src"
  python -m pinbridge_eda analyze examples/01_normal_stm32_board
  python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/ex01_normal
  ```
- **预期结果**：
  - `parse_warnings == 0`、`diagnostics.issue_count == 0`；
  - 生成 `board_pins.h`（覆盖全部 11 路非电源信号引脚，`100%` 零幻觉校验通过）、ANSI C 自检代码 `bringup_test.c`（可通过本机 `sdcc` / `gcc` 编译）及含 **嘉立创 BOM / SMT 贴片友好度摘要** 的 `report.md`。

### 2. `02_faulty_diagnostics_board`（异常场景：假连接、冲突位号与损坏日志行）
- **工程内容**：刻意植入 5 类典型硬件翻车隐患：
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
  - 解析器不崩溃并精确报告损坏行号；
  - `generate` 触发安全门禁主动阻断（返回退出码 `1`），拒绝生成误导性 `board_pins.h`，仅输出包含中文修复建议的 `report.md`。

### 3. `03_revision_v1_v2`（改版场景：噪音过滤与语义 Diff 补丁）
- **工程内容**：
  - `v1/`：`LED_STATUS` 连接 `U1.1 (PA0)`，`LED1` 封装 `0603`；
  - `v2/`：整体原理图元件与导线坐标平移 `(+240, +240)`、所有记录 `ticket` 整体偏移 `+5000`（纯布局/版本噪音），同时真实将 `LED_STATUS` 改接到 `U1.2 (PA1)`、`LED1` 封装改为 `0805`、并新增上拉电阻 `R_PU` 与 `I2C1_SCL`（`PB6`）。
- **一键运行**：
  ```powershell
  $env:PYTHONPATH = "src"
  python -m pinbridge_eda diff examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --out outputs/ex03_diff
  ```
- **预期结果**：
  - 彻底过滤坐标与 `ticket` 噪音，仅检出 1 处换脚（`LED_STATUS: PA0 -> PA1`）、1 处新增信号（`I2C1_SCL`）与 2 处 BOM 变更，生成精确的 `board_pins.patch`、`diff_report.md` 与编辑器高亮目标清单。

---

## 大板压测推荐（官方 MIT 开源复杂多页工程）

除上述 3 套内置轻量样例外，推荐开发者在本地使用以下官方开源工程进行复杂多页原理图压测：
- **四层板样例**：`rev3-4layer`（`CH32V203C8T6`，294 器件、74 网络，已在仓库验收中实测 0 告警、0 误报且 `sdcc` 编译通过）。
- **六层板大工程样例**：立创开源硬件平台 `pix-esp32-p4`（MIT 协议，7 页原理图、134 器件、80 网络），可在嘉立创EDA 客户端克隆导出 `.eprj3` 后运行 `pinbridge analyze` 与 `pinbridge generate` 实测。
