# 开源硬件实测验证账本

> **16+1 块宽松许可开源硬件仅用于本地只读压测验证。本仓库不随仓分发任何第三方原理图、PCB、网表或截图。无显式许可或非宽松许可的工程不纳入本账本。**

本文记录在宿主机本地只读压测目录对 16 块显式宽松许可（MIT / Apache-2.0 / CERN-OHL-P-2.0）真实开源板卡及 1 块 MIT 旧格式 `.epro` 对照板执行的**全链路基线压测（`main@378c544`）→ 外科修复 → 宿主机二轮复验**脱敏结果。

- **修复前基线**：16 块常规工程中 15 块退出码 `0`（第 2 号因成对文档头解析阻断退出码 `2`）；存在键盘矩阵 `COL`/`ROW` 误判 `LED`、`CAN_RX`/`CAN_TX` 误判 `UART`、`LCD_SCK` 误判 `CLOCK`、纯无源电源轨去耦误报及 3 处 `pinout_preview` SVG 文字超宽候选。
- **修复后二轮复验**：**16/16 块常规工程全部退出码 `0`、0 崩溃**；第 17 号旧格式 `.epro` 按预期安全拦截（退出码 `2`，`LEGACY_EPRO_UNSUPPORTED`）；全部生成的 `pinout_preview` 与 `pcb_view` SVG 均 **0 `NaN`/`Infinity`**，全部 `pinout_preview` SVG **0 文字溢出候选、0 卡片 `y` 重叠**。第 10 号分体键盘的默认板（`Right`）与切板核心板（`--board core-nrf52`）分开记账，不重复计入工程数。

## 来源与署名

| 编号 | 板卡简称 | 类型 | 上游仓库 | 许可证 | 原作者署名或许可记录 |
|---:|---|---|---|---|---|
| 1 | `01_ra6e2_mcu_multipage` | RA6E2 多页主控板 | [easyeda/easyeda-viewer](https://github.com/easyeda/easyeda-viewer) | Apache-2.0 | EasyEDA |
| 2 | `02_reuseblock_a3967_hier_nomcu` | A3967 层次复用模块 | [easyeda/easyeda-viewer](https://github.com/easyeda/easyeda-viewer) | Apache-2.0 | EasyEDA |
| 3 | `03_esp32s31_zh_board` | ESP32-S31 大型主控板 | [easyeda/easyeda-viewer](https://github.com/easyeda/easyeda-viewer) | Apache-2.0 | EasyEDA |
| 4 | `06_555_breath_led_nomcu_eprj3` | 555 呼吸灯（`.eprj3`） | [linxi27667/agent-eda-flow](https://github.com/linxi27667/agent-eda-flow) | MIT | Copyright (c) 2026 Jeason Liu (linxi27667) |
| 5 | `01_stm32g431_bldc_esc` | 无刷电机电调 | [Prateek-elec/single-channel-bldc-esc](https://github.com/Prateek-elec/single-channel-bldc-esc) | MIT | Copyright (c) 2026 Prateek Sarkar |
| 6 | `02_stm32f103_dronecan_adapter` | DroneCAN 转接板 | [Prateek-elec/uart-to-can-gps-adapter](https://github.com/Prateek-elec/uart-to-can-gps-adapter) | MIT | Copyright (c) 2026 Prateek Sarkar |
| 7 | `03_zed_f9p_rtk_gps` | RTK 定位模块 | [Prateek-elec/zed-f9p-rtk-gps-module](https://github.com/Prateek-elec/zed-f9p-rtk-gps-module) | MIT | Copyright (c) 2026 Prateek Sarkar |
| 8 | `04_ip5310_power_bank_nomcu` | 移动电源模块 | [Prateek-elec/ip5310-power-bank-module](https://github.com/Prateek-elec/ip5310-power-bank-module) | MIT | Copyright (c) 2026 Prateek Sarkar |
| 9 | `08_pwm_fan_ctrl` | 四路 PWM 风扇控制板 | [YUAXI/HomeAssistant-PWM-Fan-Controlx4](https://github.com/YUAXI/HomeAssistant-PWM-Fan-Controlx4) | MIT | Copyright (c) 2024 HomeAssistant-PWM-Fan-Controlx4 |
| 10 | `09_zx66_nrf52_kbd` | 分体键盘与核心板 | [zongxin1993/zx66-keybord](https://github.com/zongxin1993/zx66-keybord) | MIT | Copyright (c) 2026 xin zong |
| 11 | `10_makey75_rp2040_kbd` | RP2040 75% 机械键盘 | [sanhua1/makey75](https://github.com/sanhua1/makey75) | Apache-2.0 | Apache-2.0 模板全文 |
| 12 | `01_piano_h7_stm32h7` | STM32H7 电子琴基板 | [ScherbakovAl/PIANO_H7](https://github.com/ScherbakovAl/PIANO_H7) | MIT | Copyright (c) 2025-2026 Aleksey Scherbakov |
| 13 | `02_stm32f103_min_sys` | STM32F103 最小系统 | [Sakinge/stm32-minimum-system-board](https://github.com/Sakinge/stm32-minimum-system-board) | MIT | Copyright (c) 2026 Sakinge |
| 14 | `03_fmc_lpc_ad9122_eprj3` | FMC-LPC 双通道波形卡（`.eprj3`） | [Qin202/FMC-LPC-AD9122](https://github.com/Qin202/FMC-LPC-AD9122) | CERN-OHL-P-2.0 | Copyright (c) 2026 Qin202 |
| 15 | `04_tinybot32_esp32` | ESP32-S3 机器人控制板 | [ZhaoXingPeng/TinyBot32](https://github.com/ZhaoXingPeng/TinyBot32) | MIT | Copyright (c) 2026 ZhaoXingPeng |
| 16 | `05_ch32v307_fc` | CH32V307 多旋翼飞控 | [012345kxy/ch32v307-multirotor-flight-controller](https://github.com/012345kxy/ch32v307-multirotor-flight-controller) | CERN-OHL-P-2.0 | 目录许可原文未列独立个人署名 |
| 17 | `05_muscle_sensor_legacy_epro` | 肌肉疲劳传感器（旧 `.epro`） | [lc-R5/muscle_fatigue_sensor](https://github.com/lc-R5/muscle_fatigue_sensor) | MIT | Copyright (c) 2026 Lluís Francesc Collell Erra |

## 修复后复验 · 解析与主控

压缩比按原始 SCH 字节数除以 Compact JSON 字节数计算。退出码 2 的响应为拦截/错误提示 JSON，不计入压缩比。诊断与 L4 括号均按错误数 / 警告数列示（`info` 级提示单独说明）。主控括号为已连信号脚 / 电源类脚。`—` 表示不适用。

| 编号 | CLI 退出 | Raw SCH → Compact (B) | 压缩比 | 耗时 (ms) | 器件 | 诊断（错/警） | 识别主控（信号/电源） | L4 家族（错/警） |
|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | 0 | 4,375,909 → 8,746 | 500.33× | 2,069.3 | 35 | 0/0 | `U1 R7FA6E2BB3CNE#BA0` (36/13) | `generic_pin_name_only` (0/0) |
| 2 | 0 | 691,483 → 1,684 | 410.62× | 1,189.6 | 8 | 0/0 | 无 MCU | `not_applicable` |
| 3 | 0 | 10,174,262 → 23,104 | 440.37× | 3,796.4 | 292 | 0/2 | `U4 ESP32-S31_QFN80(8*8)` (67/14) | `generic_pin_name_only` (0/0) |
| 4 | 0 | 258,513 → 1,925 | 134.29× | 1,132.9 | 10 | 0/0 | 无 MCU | `not_applicable` |
| 5 | 0 | 6,596,657 → 11,230 | 587.41× | 1,984.4 | 138 | 0/2 | `U3 STM32G431C6T6` (21/10) | `stm32_generic` (0/0) |
| 6 | 0 | 1,418,241 → 5,582 | 254.07× | 2,091.4 | 36 | 0/0 | `U1 STM32F103C8T6` (10/9) | `stm32_generic` (0/0) |
| 7 | 0 | 1,540,036 → 3,227 | 477.23× | 1,318.0 | 20 | 0/0 | 无 MCU | `not_applicable` |
| 8 | 0 | 1,438,916 → 3,012 | 477.73× | 1,209.5 | 38 | 0/0 | 无 MCU | `not_applicable` |
| 9 | 0 | 8,630,394 → 8,806 | 980.06× | 1,960.3 | 64 | 0/1 | `U4 ESP32-WROOM-32-N4` (19/5) | `esp32_classic` (0/2) |
| 10 默认 | 0 | 6,127,054 → 4,461 | 1,373.47× | 2,195.5 | 75 | 0/0 | `Right` 无 MCU | `not_applicable` |
| 10 切板 | 0 | — | — | — | 32 | 0/1 | `core-nrf52`：`U1 E73-2G4M08S1C` (34/6) | `generic_pin_name_only` (0/0) |
| 11 | 0 | 2,836,569 → 10,140 | 279.74× | 2,344.4 | 167 | 0/0 | `U1 RP2040-Tiny` (19/3) | `rp2040_rp2350` (0/4) |
| 12 | 0 | 4,959,724 → 16,295 | 304.37× | 2,405.9 | 90 | 0/1 | `U5 STM32H723VGT6` (25/75) | `stm32h7` (0/1) |
| 13 | 0 | 2,162,622 → 13,382 | 161.61× | 1,517.3 | 31 | 0/2 | `U2 STM32F 103C8T6` (39/9) | `stm32_generic` (0/2) |
| 14 | 0 | 4,432,860 → 6,545 | 677.29× | 1,720.7 | 150 | 0/6 | 无 MCU | `not_applicable` |
| 15 | 0 | 1,745,620 → 13,876 | 125.80× | 1,668.3 | 52 | 0/6 | `U_MCU ESP32-S3-WROOM-1U-N16R8` (29/4) | `esp32_s3` (0/2) |
| 16 | 0 | 6,149,487 → 16,547 | 371.64× | 2,100.7 | 137 | 0/0 | `U1 CH32V307VCT6` (55/17) | `ch32v30x` (0/0) |
| 17 | 2 | 117,141 → 255 | — | 942.6 | — | — | 旧格式拦截（`LEGACY_EPRO_UNSUPPORTED`） | — |

## 修复后复验 · Pinout Preview 与 PCB View

预演成功时列出 `viewBox` 宽 × 高（原点均为 `0 0`）与估算文字溢出数。PCB View 三列数字依次为生成 SVG 数（含总览及局部裁剪图）、异常 SVG 数（`NaN`/`Infinity`）与几何初筛问题数。

| 编号 | Pinout Preview | PCB View（图/异常/问题） | 基线 → 复验状态 |
|---:|---|---|---|
| 1 | 1040 × 1120，溢出 0，重叠 0 | 9 / 0 / 9 | ✅ 多页解析完成，通用脚名保守回退 |
| 2 | 无 MCU，`available=False` | 0 / 0 / 0 | ✅ 修复：`exit 2 → 0`，正确解析 8 器件（410.62×） |
| 3 | 1040 × 1984，溢出 0，重叠 0 | 4 / 0 / 3 | ✅ 修复：67 脚中心型号文字溢出 `1 → 0` |
| 4 | 无 MCU，`available=False` | 9 / 0 / 8 | ✅ 原理图与 PCB 独立检查无崩溃 |
| 5 | 1040 × 742，溢出 0，重叠 0 | 2 / 0 / 1 | ✅ 保留虚拟中性点双脚同网短接提醒（防推挽对顶） |
| 6 | 1040 × 418，溢出 0，重叠 0 | 4 / 0 / 3 | ✅ 修复：`CAN_RX`/`CAN_TX` 归 `CAN`（总线 0→2），L4 `2 warn → pass` |
| 7 | 无 MCU，`available=False` | 1 / 0 / 0 | ✅ 总览渲染无异常，0 布局告警 |
| 8 | 无 MCU，`available=False` | 7 / 0 / 6 | ✅ 无 MCU 礼貌跳过，6 条 `info` 缺 C 码保留 |
| 9 | 1040 × 688，溢出 0，重叠 0 | 4 / 0 / 3 | ✅ 保留 Type-C CC 下拉待核对提醒 |
| 10 | `Right` 不可用；`core-nrf52` 1040 × 1066，溢出 0，重叠 0 | 2 / 0 / 1 | ✅ 修复：默认板去耦误报消除（`warn 1 → 0`）；`core-nrf52` `LED 15 → 2` |
| 11 | 1040 × 688，溢出 0，重叠 0 | 9 / 0 / 83 | ✅ 修复：19 条矩阵线 `LED 19 → 0`，全部正确归 `GPIO` |
| 12 | 1040 × 850，溢出 0，重叠 0 | 3 / 0 / 2 | ✅ 修复：`PB3 LCD_SCK` 归 `SPI`（`CLOCK 12 → 11`、`SPI 0 → 1`），保留 JTAG 提醒 |
| 13 | 1040 × 1228，溢出 0，重叠 0 | 9 / 0 / 14 | ✅ 带空格型号命中 `stm32_generic`，保留封装与板级差异提示 |
| 14 | 无 MCU，`available=False` | 3 / 0 / 2 | ✅ 保留 FMC 连接器 6 条单端命名网络提醒 |
| 15 | 1040 × 958，溢出 0，重叠 0 | 无 PCB 页 | ✅ 修复：两条 Strapping 按键摘要溢出 `2 → 0` |
| 16 | 1040 × 1660，溢出 0，重叠 0 | 9 / 0 / 8 | ✅ 55 脚命中 `ch32v30x`（0/0），大脚数布局无重叠/溢出 |
| 17 | 未执行 | 未执行 | ✅ 持续安全拦截旧 `.epro`（`exit 2`，`LEGACY_EPRO_UNSUPPORTED`） |

## 本棒发现并修复的真实缺陷与回归测试映射

### 棒 18 · 7 项离线 PCB 深度体检终极封顶（16 块白名单大板复测）

在宿主机本地只读压测目录对上述 16 块白名单开源板（含第 10 号默认板与 `--board core-nrf52`，共 17 个检查入口）执行默认 `clearance_mil=4.5` 与 `4.0` 双档实测：**16/16 块（17/17 入口）全部零崩溃**，单板深度检查最大耗时 **`1.9212s`**（`03_esp32s31_zh_board`，修复 `POURED.pourFill` 10-mil 坐标比例与热焊盘辐条后由 `33.65s` 降至 `1.92s`）。全部 USB/DC `SLOT` 槽孔与 NPTH 安装孔均 **`0` 破环误报**，仅保留 2 处真实 P1 窄焊环提醒（`08_ip5310_power_bank_nomcu` 4 处焊盘焊环 `0.0750 mm`、`14_fmc_lpc_ad9122_eprj3` 7 处过孔焊环 `0.0701 mm`）。

| 编号 | 耗时 4.5 / 4.0 (ms) | 未布通断路网数 | 钻孔/焊环（错/警） | 间距风险 4.5 / 4.0 mil | 说明 |
|---:|---:|---:|---:|---:|---|
| 1 | 13.3 / 12.0 | 46 | 0 / 0 | 0 / 0 | 原图无走线 |
| 2 | 0.1 / 0.1 | 0 | 0 / 0 | 0 / 0 | 无 PCB |
| 3 | 1921.2 / 1641.6 | 0 | 0 / 0 | 212 / 57 | 6 层铺铜全通 |
| 4 | 2.3 / 4.0 | 8 | 0 / 0 | 0 / 0 | 原图无走线 |
| 5 | 395.2 / 457.4 | 0 | 0 / 0 | 18 / 0 | 4 层铺铜全通 |
| 6 | 99.9 / 115.2 | 1 | 0 / 0 | 6 / 1 | `Reset` 4 组无走线 |
| 7 | 172.9 / 151.9 | 0 | 0 / 0 | 5 / 0 | 铺铜全通 |
| 8 | 118.3 / 117.6 | 0 | 0 / 1 | 4 / 0 | 4 处焊盘窄焊环 `0.0750 mm` |
| 9 | 612.6 / 639.6 | 3 | 0 / 0 | 3 / 0 | `+12V`/`3V3`/`GND` 局部断路 |
| 10 默认 | 464.1 / 483.2 | 0 | 0 / 0 | 26 / 0 | 铺铜全通 |
| 10 切板 | 219.0 / 181.0 | 0 | 0 / 0 | 18 / 0 | `core-nrf52` 铺铜全通 |
| 11 | 145.3 / 95.0 | 0 | 0 / 0 | 14 / 1 | 铺铜全通 |
| 12 | 349.1 / 309.4 | 0 | 0 / 0 | 6 / 0 | 铺铜全通 |
| 13 | 173.4 / 168.9 | 0 | 0 / 0 | 3 / 0 | 铺铜全通 |
| 14 | 476.8 / 642.4 | 0 | 0 / 1 | 1 / 0 | 7 处过孔窄焊环 `0.0701 mm` |
| 15 | 0.0 / 0.0 | 0 | 0 / 0 | 0 / 0 | 无 PCB 页 |
| 16 | 619.0 / 587.7 | 1 | 0 / 0 | 2 / 2 | `SW3.2` 孤立 `GND` |

对应新增的 3 项纯离线合成回归测试位于 `tests/test_pcb_deep_rules.py`：`test_poured_ten_mil_scale_and_thermal_spokes_connect`、`test_poured_one_to_one_synthetic_not_overscaled` 与 `test_slot_hole_aligned_with_vertical_oval_pad_no_false_broken_ring`。

### 已修复并经真板二轮复验确认

全部 10 项纯离线合成回归测试位于 [tests/test_real_board_regressions.py](../tests/test_real_board_regressions.py)，零外部工程路径依赖。

| 涉及编号 | 根因与最小外科修复 | 对应回归测试 |
|---|---|---|
| 2 | `.epru` 展开器原先按 `(docType, uuid)` 一律拒绝重复头。修复后折叠字段一致且整数 `ticket` 严格递增的成对元数据头，并放行其后一条无 `ticket` 的正文头（支持嘉立创导出的 16 位十六进制子会话 `client` 字段，同时保留原 `META` 行不丢失）及多段 `BLOB` 图片容器；冲突正文、归属不同、序号倒退、非法 `client` 或无序号普通重复仍拒绝。 | `test_incrementing_headers_resolve_one_page_and_library`、`test_matching_snapshot_keeps_latest_header_and_body`、`test_conflicting_or_ambiguous_documents_still_rejected` |
| 10、11 | 角色规则曾凭 `ROW`/`COL` 子串直接归为 `LED`，极性规则又将多脚 `Keyboard` 接口按 `KEY` 前缀当作独立按键。现对编号矩阵行列默认归 `GPIO`（保留明确灯珠证据），多脚 `Keyboard` 归为 `CONNECTOR`，矩阵开关不从屏蔽/其他触点推断按键极性。 | `test_matrix_lines_have_no_led_or_button_polarity`、`test_true_led_and_single_key_keep_their_roles` |
| 6 | 通用 `TX`/`RX` 后缀抢先命中 `UART`，导致 `CAN_RX`/`CAN_TX` 连带触发 L4 `CAN_GPIO_CONFLICT`。现按词元优先识别 `CAN`/`FDCAN` 收发方向（沿用 L4 豁免，错误标成 `GPIO` 仍会报警，USB 差分保护不受影响）。 | `test_can_bus_and_usb_protection` |
| 12 | 串行时钟线连接 `X` 前缀连接器时，`_is_crystal_peer` 曾仅凭位号首字母 `X` 误判为晶振 `CLOCK`。现对 `SCK`/`SCLK` 网络区分接插件与明确晶振证据，同时保留 H7 的 `PB3` JTAG 复用提醒。 | `test_spi_clock_on_x_connector_and_real_crystal` |
| 3、15 | `pinout_preview` 固定字符上限忽略了芯片内框宽、卡片宽、中文全宽及锁图标占位。现按字号与混排像素预算动态缩字号并在超宽时省略，实板 16/16 溢出候选归零，并完成 64 脚合成大 MCU 无头 Edge 截图视觉核验。 | `test_model_and_strapping_labels_fit_in_full`、`test_large_previews_have_clear_cards_and_safe_svg` |
| 10 默认 | 纯接插件、开关及双端电阻/二极管构成的电源扇出曾仅凭引脚数触发 `POWER_RAIL_NO_DECOUPLING`。现仅当全部端点均明确属于上述无源/连接类别时免除数量触发，保留有源 IC、灯珠及未识别端点的去耦检查。 | `test_passive_fanout_and_active_rail_decoupling` |

### 审慎保留 · 真实工程风险提醒

- **5 号** `MCU_IO_SHORT_SUSPECT`：两个主控信号脚共享无刷电调虚拟中性点 `NEUTRAL`，保留提醒以防软件误配为相反电平推挽输出。
- **9 号** `TYPEC_CC_MISSING_PULLDOWN`：保留提醒，需结合原图核对 Type-C CC 下拉电阻与受电用途。
- **11 号** `PCB_SILKSCREEN_ON_PAD`（83 处）：均来自键盘矩阵二极管区域，未盲目放宽阈值掩盖潜在丝印压盘问题，待原生 DRC 与人工图面复核。
- **12 号** 75 个电源类脚：原图确将大量未用 IO 直接接地，分类忠实于图纸网表；`PB3` 仍保留 JTAG 复用风险提示。
- **14 号** 6 条 `SINGLE_PIN_NET`：均为 FMC 连接器单端命名网络，保留悬空/跨页标记核对提醒。

### 保守回退与人工复核说明

- **1、3、8 号** `MISSING_LCSC_ID` 为 `info` 级物料核对提示，仅凭位号形似信号/电源名不予静默过滤。
- **1、3、10（`core-nrf52`）号** 走 `generic_pin_name_only` 保守回退（`E73-2G4M08S1C` 模组型号本身不含 `nRF52` 字符串，不凭板名猜测芯片）。
- 未联网核验原厂数据手册，待人工确认。未执行 PCB 局部实图视觉复核。本账本记录的软件解析、规则初筛与 SVG 渲染结果不构成打样或通电安全签核。
