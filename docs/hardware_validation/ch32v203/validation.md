# CH32V203C8T6 L5 RISC-V 交叉编译与全量链接验证报告

> **边界声明**：本目录仅收录纯文本脱敏编译日志、结构化指标与说明报告，**不含任何 `.elf`/`.bin`/`.o`/`.eprj3` 二进制或第三方 SDK 源码**。本结果仅证明 PinBridge-EDA 生成的 CH32 固件与 HAL 适配骨架可搭配仓外 `openwch/ch32v20x` 标准外设库，通过 `xPack GNU RISC-V Embedded GCC 14.2.0` 完成真实目标架构交叉编译与全量链接（**L5**），**不等于 L6 实物开发板烧录、上电或外设实测通过**，并与 `STM32F103C8T6` L5、`STC89C52RC` L6 及 `ESP32` `L5-compile` 严格分账记账。

- **验证日期**：2026-12-25
- **验证级别**：`L5_target_sdk_cross_compile_and_link`（未实板烧录）
- **目标样例**：仓外 MIT 许可最小验证板 `Ch32v203MitBoard`（依据 WCH《CH32V203》LQFP-48 数据手册引脚校准，不含任何无显式许可板工程；`--hal ch32`，`8/8` 信号脚 100.0% 覆盖，`4/4` GPIO 派生宏通过；`NRST`/`SWDIO`/`SWCLK`/`BOOT0` 均已跳过映射表）
- **工具链**：`riscv-none-elf-gcc.exe (xPack GNU RISC-V Embedded GCC x86_64) 14.2.0`（`size`/`nm` `2.43.1`）
- **外部驱动依赖（仅仓外引用，未拷入主仓）**：`openwch/ch32v20x`（commit `b375bbb`；公开仓库无显式顶级 `LICENSE` 文件，源文件头部含沁恒版权及芯片使用范围声明，绝未拷入本仓库）
- **脱敏原始日志**：[build.log](build.log)
- **结构化指标**：[build_summary.json](build_summary.json)

## 编译与链接结果

| 阶段 / 产物 | 结果 | 关键指标 |
| :--- | :--- | :--- |
| `bringup_test.c`（`-O2 -Wall -Wextra`） | `exit=0` | 0 错误、0 警告（严格 `-std=c99` 与 `-std=gnu99` 均通过） |
| `hal/ch32_hal.c`（`-std=gnu99 -O2 -Wall -Wextra`） | `exit=0` | 0 错误、0 警告 |
| `app/main.c`（`-std=gnu99 -O2 -Wall -Wextra`） | `exit=0` | 0 错误、0 警告 |
| WCH `ch32v20x` 启动/系统/外设库（8 个对象） | `exit=0` | 全部编译通过 |
| `firmware.elf`（仓外产物，未入仓） | `exit=0` | **`13,252` bytes**（0 链接警告） |
| `firmware.bin`（仓外产物，未入仓） | `exit=0` | **`3,884` bytes** |
| `riscv-none-elf-size` | — | **`text=3884`, `data=0`, `bss=2108`, `dec=5992` (`0x1768`)** |

> Flash 占用 `3,884 / 65,536` bytes（`5.9%`），静态 RAM 占用 `2,108 / 20,480` bytes（`10.3%`）。

## 关键符号链接核验（`riscv-none-elf-nm --defined-only`）

| 地址 | 类型 | 符号 |
| :--- | :--- | :--- |
| `00000000` | `T` | `_start` |
| `00000652` | `T` | `main` |
| `00000100` | `T` | `pinbridge_bringup_run` |
| `000002aa` | `T` | `pinbridge_gpio_init` |
| `0000046a` | `T` | `pinbridge_ch32_bind_i2c` |
| `00000530` | `T` | `pinbridge_i2c_probe` |
| `0000096c` | `T` | `GPIO_Init` |
| `00000930` | `T` | `RCC_APB2PeriphClockCmd` |
| `00000c32` | `T` | `I2C_GenerateSTART` |
| `00000c7e` | `T` | `I2C_CheckEvent` |

## 实测抓出的真实工具链兼容问题与修复

1. **WCH `core_riscv.h` 依赖 GNU `asm` 关键字**：在严格 `-std=c99` 下编译 `ch32_hal.c` 时触发 `core_riscv.h:293: error: 'asm' undeclared`。已同步将 `render_ch32_makefile_example` 更新为 `-std=gnu99`（而 PinBridge 自身生成的 `bringup_test.c` 仍兼容严格 `-std=c99`）。
2. **GCC 12+ 需显式启用 `zifencei` 扩展**：WCH `core_riscv.h:186` 使用 `fence.i` 指令，`-march=rv32imac_zicsr` 在 GCC 14.2 下汇编失败（`unrecognized opcode 'fence.i'`）。已同步将 `render_ch32_makefile_example` 更新为 `-march=rv32imac_zicsr_zifencei`。

## 自动化边界透明说明

- **由 PinBridge 自动生成**：`board_pins.h`、`bringup_test.c`、`pinbridge_hal.h`、`hal/ch32_hal.c`（含 `PINBRIDGE_CH32_HEADER` 设备头覆盖与 `PINBRIDGE_CH32_USED_APB2_CLOCKS` 端口时钟去重）、`hal/Makefile.ch32.example` 与 `report.md`。
- **由仓外胶水提供**：最小 `app/main.c`（初始化 `I2C2`、调用 `pinbridge_ch32_bind_i2c("I2C2_SCL", I2C2, 0x44U)` 与 `pinbridge_bringup_run()`）及仓外引用的 WCH 官方 `system_ch32v20x.c` / `ch32v20x_conf.h` / `startup_ch32v20x_D6.S` / `Link.ld`。
- **仍需人工完成**：对照真实目标板核验时钟树、外设速率与数据手册引脚、执行原生 ERC/DRC、使用 WCH-Link 烧录并完成 L6 实物上电实测。
