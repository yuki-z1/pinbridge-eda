# ESP32（ESP32-C3 + 经典 ESP32 GPIO34 反例）L5-compile 交叉编译验证报告

> **验证分级诚实声明**：本目录记录的实际级别为 **`L5-compile`（真实 RISC-V 交叉编译器 + 官方 Apache-2.0 `espressif/esp-idf v5.4` 公开头文件 `-c` 目标对象实编通过）**。**未执行全量 ESP-IDF ROM 链接，未产出可烧录 `.elf`/`.bin`，也未执行实物开发板烧录与上电（非完整 L5 链接、非 L6）**。本目录仅收录纯文本脱敏日志与 JSON/Markdown 报告，不含任何二进制文件或第三方 SDK 源码。

- **验证日期**：2026-12-25
- **验证级别**：`L5-compile`（`full_rom_elf_linked: false`, `hardware_flashed: false`）
- **正例样例**：仓外 MIT 许可最小验证板 `Esp32c3MitBoard`（`ESP32-C3FH4`，依据乐鑫 QFN-32 数据手册引脚表构建，`--hal esp32`，`7/7` 信号脚 100.0% 覆盖）
- **反例样例**：仓外 MIT 许可最小验证板 `Esp32Gpio34NegBoard`（经典 `ESP32-WROOM-32E`，`GPIO34` 误接 LED 输出负载）
- **工具链**：`riscv-none-elf-gcc.exe (xPack GNU RISC-V Embedded GCC x86_64) 14.2.0`（`size`/`nm` `2.43.1`）
- **外部头文件（仅仓外引用，未拷入主仓）**：`espressif/esp-idf` tag `v5.4`（commit `67c1de1`，`Apache-2.0 License`，仅稀疏检出公开 `include` 目录并搭配最小编译期 `sdkconfig.h`）
- **脱敏原始日志**：[build.log](build.log)
- **结构化指标**：[build_summary.json](build_summary.json)

## 一、ESP32-C3（RISC-V）目标对象实编结果

| 源文件 | 编译命令参数 | 退出码 | 目标对象体积 (`size`) | 警告情况 |
| :--- | :--- | :---: | :--- | :--- |
| `bringup_test.c` | `-march=rv32imc_zicsr -mabi=ilp32 -std=gnu99 -O2 -Wall -Wextra -c` | `0` | `text=998`, `data=0`, `bss=0` | 0 错误、0 警告 |
| `hal/esp32_hal.c` | 同上 | `0` | `text=937`, `data=0`, `bss=52` | 0 错误、**0 条 PinBridge 警告、0 条 `driver/i2c.h` 弃用警告**（仅上游 IDF `spinlock.h` 单核分支 3 条 `-Wunused-parameter`） |

### 导出与绑定符号核验（`riscv-none-elf-nm`）
- **已编译导出符号（9 项）**：`pinbridge_bringup_run`、`pinbridge_delay_ms`、`pinbridge_esp32_bind_i2c`、`pinbridge_gpio_init`、`pinbridge_gpio_read`、`pinbridge_gpio_write`、`pinbridge_i2c_probe`、`pinbridge_log`、`pinbridge_spi_probe`。
- **精确绑定的官方 ESP-IDF v5.4 API 外部符号（6 项）**：`gpio_config`、`gpio_get_level`、`gpio_set_level`、`i2c_master_get_bus_handle`、`i2c_master_probe`、`vTaskDelay`。
- **反汇编确认**：`c3_esp32_hal.o` 中多处非法引脚 / 禁止输出分支真实生成 `li a0,-3`（`PINBRIDGE_ERR_INVALID_PIN`）。

## 二、经典 ESP32 `GPIO34` 纯输入脚反例三层拦截实证

| 防线层级 | 实测结果 | 证据摘要 |
| :--- | :--- | :--- |
| **1. L4 约束门禁** | `fail`（预期拦截） | 命中 `INPUT_ONLY_OUTPUT_FORBIDDEN`（`L4_ESP32_CLASSIC_INPUT_ONLY_OUTPUT`：`GPIO34` 接 `LED_BAD`），并对 `GPIO2` 给出 `STRAPPING_PIN_BOOT_SENSITIVE` 提醒 |
| **2. 生成期保护** | 自动隔离 | `hal/esp32_hal.c` 输出 `{ PIN_LED_BAD_NUM, GPIO_NUM_34, 0, "LED_BAD" }`（`can_output=0`）、`GPIO_NUM_2` 为 `1`；`bringup_test.c` 跳过输出驱动并记录 `MANUAL_CHECK` |
| **3. 防篡改校验** | 双重拦截 | 篡改 `can_output=1` 触发 `HAL_ESP32_INPUT_ONLY_OUTPUT_ENABLED`；强插 `gpio_set_level(GPIO_NUM_34, 1)` 触发 `L4_INPUT_ONLY_PIN_OUTPUT` |

> 注：经典 `ESP32-WROOM-32E` 为 Xtensa LX6 架构，当前环境未安装 Xtensa 工具链；交叉验证时将 `Esp32Gpio34NegBoard` 的 `esp32_hal.c` 误配至 `esp32c3` 头文件编译，如期报出 `GPIO_NUM_34`/`GPIO_NUM_35` 未声明（证实官方 IDF 头文件严格隔离芯片型号引脚集合）。

## 三、本轮解决的 ESP-IDF v5 兼容问题

1. 移除旧版无条件 `#include "driver/i2c.h"`（IDF v5.3+ 已弃用），改用 `__has_include("driver/i2c_master.h")` 条件编译并接入 `i2c_master_get_bus_handle` / `i2c_master_probe`。
2. `gpio_config_t` 改为 `memset(&cfg, 0, sizeof(cfg))` 清零后再赋值，适配 IDF v5 新增字段并避免 `-Wmissing-braces`。
3. `gpio_set_level` 显式转换 `(uint32_t)(level ? 1U : 0U)`，精确匹配官方签名。
4. 实测中确认官方 ESP-IDF v5.4 的 `riscv/csr.h` 使用 GNU `asm volatile`，需使用 `-std=gnu99`（ESP-IDF CMake 默认模式）。

## 四、后续待人工完成事项

- 在完整 `idf.py` 工具链（含 `riscv32-esp-elf-gcc` / `xtensa-esp32-elf-gcc`）环境下执行 `idf.py set-target esp32c3 && idf.py build` 完成全量 ROM 链接产出 `.elf`/`.bin`。
- 执行原生 ERC/DRC、原厂数据手册核验及实物烧录上电测试（L6）。
