# STM32F103C8T6 L5 交叉编译与链接验证报告

> **边界声明**：本目录仅收录纯文本脱敏编译日志与报告，**不含任何 `.elf`/`.bin`/`.eprj3` 二进制或实拍照片**。本结果仅证明 PinBridge-EDA 生成的固件与 HAL 适配骨架可搭配仓外官方 `STM32CubeF1` 驱动通过 `arm-none-eabi-gcc` 目标工具链真实编译与链接（**L5**），**不等于 L6 实物开发板烧录、上电或外设实测通过**，且与 `STC89C52RC` L6 实板验证严格分账记账。

- **验证日期**：2026-12-20
- **目标样例**：`examples/01_normal_stm32_board`（`STM32F103C8T6`，`--hal stm32`，`14/14` 信号脚 100.0% 覆盖，`10/10` GPIO 派生宏通过）
- **工具链**：`arm-none-eabi-gcc.exe (Arm GNU Toolchain 14.2.Rel1 (Build arm-14.52)) 14.2.1 20241119`（`objcopy`/`size` `2.43.1.20241119`）
- **外部驱动依赖（仅仓外引用，未拷入主仓）**：`STMicroelectronics/STM32CubeF1`（`CMSIS` / `CMSIS Device F1`：`Apache-2.0`；`STM32F1xx_HAL_Driver`：`BSD-3-Clause`）
- **脱敏原始日志**：[build.log](build.log)

## 编译与链接结果

| 阶段 / 产物 | 结果 | 关键指标 |
| :--- | :--- | :--- |
| `bringup_test.c`（`-std=c99 -O2 -Wall -Wextra`） | `exit=0` | 0 错误、0 警告 |
| `hal/stm32_hal.c`（`-std=c99 -O2 -Wall -Wextra`） | `exit=0` | 0 错误、0 警告 |
| `main.c`（`-std=c99 -O2 -Wall -Wextra`） | `exit=0` | 0 错误、0 警告 |
| `STM32CubeF1` 启动/系统/HAL（13 个文件） | `exit=0` | 全部编译通过 |
| `firmware.elf`（仓外产物，未入仓） | `exit=0` | **`19,736` bytes** |
| `firmware.bin`（仓外产物，未入仓） | `exit=0` | **`6,196` bytes** |
| `arm-none-eabi-size` | — | **`text=6176`, `data=20`, `bss=1752`, `dec=7948` (`0x1f0c`)** |

> 备注：Flash 占用 `6,196 / 65,536` bytes（`9.5%`），静态 RAM 占用 `1,772 / 20,480` bytes（`8.7%`）。3 个应用源文件（`bringup_test.c`、`hal/stm32_hal.c`、`l5_app/main.c`）在 `-Wall -Wextra` 下零错误零警告编译通过；目标平台链接成功产出 `firmware.elf` / `firmware.bin`，保留 5 条已知链接器警告（4 条标准 `newlib-nano` 桩函数 `_close`/`_lseek`/`_read`/`_write` + 1 条 `RWX LOAD` 段警告，详见 [build.log](build.log)）。

## 关键符号链接核验（`arm-none-eabi-nm --defined-only`）

| 地址 | 类型 | 符号 |
| :--- | :--- | :--- |
| `08000704` | `W` | `Reset_Handler` |
| `08000670` | `T` | `main` |
| `08000198` | `T` | `pinbridge_bringup_run` |
| `08000360` | `T` | `pinbridge_gpio_init` |
| `080005ac` | `T` | `pinbridge_i2c_probe` |
| `080004f0` | `T` | `pinbridge_stm32_bind_i2c` |
| `08000e68` | `T` | `HAL_GPIO_Init` |
| `080012d8` | `T` | `HAL_I2C_IsDeviceReady` |

## 自动化边界透明说明

1. **由 PinBridge 全自动生成的文件**：
   - `board_pins.h`（`14/14` 非电源信号脚 `@pinbridge` 锚点、`10/10` GPIO 派生宏三元组）
   - `bringup_test.c`（调用 `pinbridge_bringup_run()` 与 5 态返回码）
   - `pinbridge_hal.h` 与 `hal/stm32_hal.c`（190 行适配骨架，含 `GPIOA–K` 时钟使能、`pinbridge_stm32_bind_i2c` 与 `HAL_I2C_IsDeviceReady` 探测绑定）
   - `hal/generic.c`、`hal/Makefile.stm32.example`、`report.md` 及分项校验报告
2. **由人工/脚本编写的胶水适配部分**：
   - 最小启动应用胶水：`main.c`（58 行，负责 `HAL_Init`、HSI 最小系统时钟、`I2C1` 初始化、调用 `pinbridge_stm32_bind_i2c("I2C1", &hi2c1, 0x44U)` 与 `pinbridge_bringup_run()`）
   - 配套构建胶水：`main.h`、`stm32f1xx_hal_conf.h`、`STM32F103C8Tx_FLASH.ld` 以及绑定仓外 `STM32CubeF1` 路径的编译链接脚本
3. **适配中遇到的真实修改次数与耗时**：
   - 在正式交叉编译前完成 1 轮 HAL 生成器升级（补齐 `GPIOA–K` 端口时钟自动使能、`pinbridge_stm32_bind_i2c` 与 `PINBRIDGE_NO_MAIN` 入口分离），并组装 1 次最小 `main.c` 胶水工程；首次 `arm-none-eabi-gcc -std=c99 -O2 -Wall -Wextra` 下 3 个应用源文件（`bringup_test.c`、`hal/stm32_hal.c`、`l5_app/main.c`）零错误零警告编译通过，目标平台链接成功产出 `.elf/.bin`（保留 5 条标准 newlib 桩函数与 `RWX LOAD` 段已知链接器警告，完整记录于 [build.log](build.log)）。整体适配、构建与脱敏归档耗时约 **15–20 分钟**。
4. **目前仍需人工介入的步骤**：
   - 在本机准备并授权外部 `arm-none-eabi-gcc` 工具链与 `STM32CubeF1` 驱动库路径
   - 按真实目标板硬件配置系统时钟树、外设总线速率、I2C 从机地址与中断处理
   - 执行原生 ERC/DRC、原厂数据手册逐脚核对、SWD 烧录与实物上电实测（本次未执行 STM32F103 实板通电）
