# STC89C52RC L6 实板串口闭环验证报告

> **验证边界与分账声明**：本目录仅收录纯文本脱敏日志与 JSON/Markdown 报告，**不含任何实拍照片、原私板 `.eprj3`/`.esch2` 工程或 `.hex`/`.elf`/`.bin` 二进制**。本结果记录的是 `STC89C52RC-40I-PDIP40`（`12T @ 11.0592MHz`）本地脱敏样板的 **L6 实机串口闭环**，与 [STM32F103C8T6 L5 交叉编译链接报告](../stm32f103/validation.md)严格分账记账，不混为 STM32 实物板上电。

- **验证日期**：2026-12-20
- **脱敏原始日志**：[serial.log](serial.log)
- **结构化指标**：[build_summary.json](build_summary.json)

## 实测结果摘要

| 验证环节 | 实测结果 | 关键数据 |
| :--- | :--- | :--- |
| 网表解析与人工确认 | `ok=true`、`0` 告警 | `STC89C52RC-40I-PDIP40`（`DIP-40`），`39` 器件 / `28` 网络，`15/15`（`100.0%`）信号脚覆盖；隔离确认排除 `1/PWM_FAN_MCU`、`2/BUZZ_MCU`（PNP `SS8550CTA` 上电强制置高关断）及 `10/UART_RXD`、`11/UART_TXD` |
| 固件编译打包 | `SDCC 4.5.0` 零错误零警告 | `pinbridge_stc51_bringup.hex`（`7,177 B`，实片 Flash **`2,521 / 8,192 B`、`30.8%`**；注：SDCC `.mem` 默认按 64KB 寻址空间统计，实片为 8KB Flash，栈余量 `223 B`） |
| 冷启动烧录 | `stcgal 1.10` `exit=0` | 识别 `STC89C52RC/LE52RC`（Magic `F002`，BSL `6.6C`，实测 `11.088 MHz`，`cpu_6t_enabled=False` 严守 `12T`），写入 `2,521 B`（擦除 10 blocks，填充写入 `2,688 B`、`710.11 B/s`） |
| 串口开机与心跳 | `COM6` `9600 8N1` | 分属两轮抓包完整捕获 `[BOOT]` / `[VERIFY]` / `[EXCLUDE]` / `[READY]` 与 `[HB]` `#1`–`#5`，`LED1(pin3)` / `LED2(pin4)`（`ACTIVE_LOW`）交替翻转正常 |
| 三键实测 | **`3/3` 全命中** | `KEY1(pin12)`、`KEY2(pin13)`、`KEY3(pin14)` 按压触发与 LED 翻转回执全部命中 |
| OLED I2C 探测 | **`0x3C ACK` / `0x3D NACK`** | `SCL=pin21(P2.0)` / `SDA=pin22(P2.1)`，SSD1306 OLED 在 `0x3C` 真实物理应答，`0x3D` 正常无应答 |
| 原固件恢复 | `RESTORE_RC=0` | 测毕以 `stcgal 1.10`（`12T`，`cpu_6t_enabled=False`）无损刷回原固件备份（`4,562 B`） |

## 关键串口回执摘录（完整内容见 [serial.log](serial.log)）

```text
# --- Capture #2 (cold-boot & I2C, [HB] #1-#2) ---
[13:00:50.882] [BOOT] PinBridge-EDA L6 STC89C52RC Demo
[13:00:50.882] [VERIFY] board_pins.h netlist coverage: 15/15 (100.0%) PASS
[13:00:51.159] [EXCLUDE] 1/PWM_FAN_MCU=OFF(HIGH), 2/BUZZ_MCU=OFF(HIGH), 10/UART_RXD, 11/UART_TXD
[13:00:51.159] [I2C] addr=0x3C (SCL=pin21, SDA=pin22) -> ACK
[13:00:51.160] [I2C] addr=0x3D (SCL=pin21, SDA=pin22) -> NACK
# --- Capture #1 (initial KEY1..KEY3 & [HB] #1-#5, earlier session) ---
[12:57:57.737] [KEY] #1 KEY1 (pin12) PRESSED -> LED=G_OFF/R_ON
[12:58:02.769] [KEY] #2 KEY2 (pin13) PRESSED -> LED=G_ON/R_OFF
[12:58:07.792] [KEY] #3 KEY3 (pin14) PRESSED -> LED=G_ON/R_OFF
```

## 自动化边界透明说明

1. **由 PinBridge 全自动生成的文件**：
   - 脱敏工程的网表拓扑提取与体检（`39` 器件 / `28` 网络 / `0` 告警）
   - `board_pins.h`（`15/15` 非电源信号脚 `@pinbridge` 锚点，覆盖率 `100.0%`）
   - `report.md`（分项验证表与隔离排除记录）以及工程外隔离保存的 `pin_overrides.json`（5 项人工确认与 4 脚排除）
2. **由人工/脚本编写的胶水适配部分**：
   - 基于 `#include "board_pins.h"` 编写的 8051 最小自检胶水固件（`273` 行）：DIP-40 物理脚号 → `P0/P1/P2/P3` SFR 位映射（含 `P0` 口逆序）、Timer1 `9600 bps` 串口收发、软件模拟 I2C 探测、排除脚上电 PNP 安全置高关断、按键轮询与心跳主循环
   - `stcgal 1.10` 冷启动烧录/恢复脚本与 `pyserial` 串口抓包脚本（隔离运行环境，未污染主仓）
3. **适配中遇到的真实修改次数与耗时**：
   - 编译阶段：修正 **1 次** SDCC 多行 `__asm ... __endasm;` 内联汇编语法报错后零错误零警告编通
   - 抓包阶段：首轮抓包获心跳与三键 `3/3` 全命中后，发现 OLED 排针未插稳导致开机 I2C 回执未落盘，**断电插稳 OLED 后补抓 1 次** `18 s` 冷启动窗口，成功捕获完整 `[BOOT]` 与 `0x3C ACK` / `0x3D NACK` 回执，随后无损恢复原固件
   - 全流程（脱敏解析 → 编译修正 → 烧录 → 两轮抓包 → 恢复原固件与脱敏归档）合计耗时约 **25–30 分钟**
4. **目前仍需人工介入的步骤**：
   - OLED 等外设排针物理接插与接触检查
   - 对照原理图人工核实 PNP 驱动极性（上电强制置高关断）及需排除自检的引脚清单
   - 物理拨动 `SW1` 开关执行断电再上电，配合 `stcgal` 完成冷启动握手与原固件恢复
   - 人工逐个按压 `KEY1`–`KEY3` 并肉眼确认 `LED1`/`LED2` 物理翻转状态，以及复核未知极性引脚
