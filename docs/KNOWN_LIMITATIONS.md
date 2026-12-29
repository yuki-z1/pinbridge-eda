# 已知限制与验证边界

**工具 0 报错、网表一致或宿主编译通过，都不能作为打样或安全通电的签核依据。** 请分别核对输入是否完整、验证覆盖哪块板，以及哪些项目仍需人工复核。

## 工程输入

| 输入 | 处理方式 |
| --- | --- |
| `.eprj3` 文件夹或索引 | 需要同目录的 `sch/` 和原理图页。孤立索引无法恢复完整网表。 |
| `.epro2` / `.epru` | 离线解包可读的工程归档。加密或损坏时请重新导出无密码工程。 |
| 旧版 `.epro1` / `.epro` | 不解析、不转换。遇到阻断提示请用原编辑器另存为支持的格式。专用错误码 `LEGACY_EPRO_UNSUPPORTED` 仅匹配 `.epro`。 |
| 旧版 `.eprj2`（SQLite 单文件） | 不解析、不转换。CLI / MCP / Web 统一返回 `LEGACY_EPRJ2_UNSUPPORTED` 并提示导出 `.epro2` 后重试。 |
| 加密数据、未公开的私有二进制格式 | 不支持。改扩展名无法转换内容。 |

## 五套 HAL 的验证范围

| HAL | 已有证据 | 尚未覆盖 |
| --- | --- | --- |
| `generic` | 宿主 SDCC 4.5.0 编译通过 | 未接入的驱动桩返回 `PINBRIDGE_ERR_NOT_IMPLEMENTED`，无实板结论 |
| `stc51` | [STC89C52RC 旧样板](hardware_validation/stc89c52rc/validation.md) L6，烧录、串口按键和 I²C 探测闭环 | 仅限该旧样板，不能外推至其他板卡或改版 |
| `stm32` | [STM32F103C8T6](hardware_validation/stm32f103/validation.md) L5，交叉编译和链接完成，保留 5 条链接警告 | 未实板烧录 |
| `ch32` | [CH32V203C8T6](hardware_validation/ch32v203/validation.md) L5，交叉编译和链接完成 | 未实板烧录 |
| `esp32` | [ESP32-C3](hardware_validation/esp32/validation.md) L5-compile，仅交叉编译对象文件 | 未完成全量 ESP-IDF ROM 链接，未实板烧录 |

## 打样前仍需核查

- **原理图标题栏**。仅检查器件和端口中心。图框缺失、旋转、镜像或标题栏包围盒不可信时跳过。仍需人工确认器件轮廓、导线和文字是否遮挡标题栏。
- **PCB 几何**。离线 2D 初筛检查同面重叠、丝印压焊盘、同面丝印文字互叠（`PCB_SILKSCREEN_OVERLAP`）等。47 页参考板的器件本体疑似重叠误报降至 12 条（减少 84.6%），该比例仅适用于这次对照。逐条查看局部图，并用原厂原生 DRC 终审。
- **PCB 电气与机械**。初筛不覆盖 3D 干涉、阻抗或高速信号仿真，也不能完整验证多层铜皮的电气连通性。

### L4 引脚约束

**L4 规则按公开手册共性整理，未逐料号联网核验，量产须核对具体料号原厂 PDF**。

规则库覆盖 25 个具名 MCU 家族/子系，包含立创梁山派（GD32F470）、地猛星（STM32G0）、天猛星（MSPM0）及多款国产 MCU。具体子系优先匹配。未知型号仅按引脚名初筛，通用回退不计入 25 项。

| 规则集 | 适用范围与复核重点 |
| --- | --- |
| 经典 ESP32、S2、S3、C3、C6、H2、P4 | 核对 Strapping 脚的复位偏置和外设负载，以及 USB、调试和纯输入脚限制。 |
| STM32 通用、G0、F1、F4、H7 | 核对调试口、启动选项与专用脚。F1 重点核对 PC13–PC15 弱驱动、PB2/BOOT1 和默认 JTAG。G0 的 PA14 合并提示 SWCLK 和 BOOT0 风险。 |
| GD32F30x、GD32F4xx、AT32F4xx、TI MSPM0 | 分别核对调试与启动脚。MSPM0 需确认 BSL 调用配置。 |
| CH32V 通用、V00x、V103、V30x | V00x 重点核对 PD1/SWIO 和复位通路，V203 沿用通用规则。 |
| STC89/8051、STC8H/G/A、STC12/15 与 STC32G、ATmega328 系列 | 核对 ISP 下载负载、复位配置或熔丝。`STC12`/`STC15` 并入 `stc8h_stc32g` 规则集（保持 25 个具名家族），传统 8051 的 P0 上拉提醒不套用于 STC8、STC12/15 或 STC32G。 |
| RP2040/RP2350、nRF52 | 分别核对 QSPI/ADC 和 NFC/复位脚复用。 |

ESP32-H2 的 GPIO2 在[旧版 ESP-IDF 文档](https://docs.espressif.com/projects/esp-idf/en/v5.1/esp32h2/api-reference/peripherals/gpio.html)中列为 Strapping 脚，[系列数据手册](https://documentation.espressif.com/esp32-h2_datasheet_en.pdf)的启动配置表仅列 GPIO8、GPIO9、GPIO25。GPIO2 保留浮空偏置核查提醒，请按芯片版本确认。

STM32、GD32、AT32、CH32V、MSPM0 的 5 V 外部上拉提醒依赖 `drive_hints`。请按封装、供电域和工作模式核对耐压标记及掉电倒灌风险，尤其注意 STM32H7 的 FT/TT/TT_a 与 VDD 域。没有告警也不能推定耐压。

当前[全量回归](acceptance_matrix.md)共 926 项单测，具体料号和实板验证范围仍以上述记录为准。

## 多模型评测如何计数

路径 A 只统计获授权的标准按量 API 评测。路径 B 单独记录编程宿主、样例和交互式验证结果。两条路径严格分账，厂商数、Pass@1、Token 成本与排名均不混算。模型生成的固件按草稿交付，仍需人工审图和目标板验证。

## 可选线宽与目标编译检查

`pcb-view` 和 `analyze --pcb-view-dir outputs/pcb` 支持 `--min-power-mil`（默认 8）和 `--min-signal-mil`（默认关闭），范围均为 0.5–100 mil。启用信号检查后，`PCB_SIGNAL_TRACE_THIN` 按网络和板面汇总为 P1，定位最窄段。MCP 和 Web 使用同名下划线参数。

`verify --target-compile` 按 `--hal` 或主控型号选工具链，优先编译 `--hal-source`，否则编译 `--source`。单独查看 `target_compile.status`。缺工具链或 SDK 头文件不阻断宿主校验，编译错误会阻断。目标对象编译通过仍需核对芯片配置、链接和实板行为。

## v0.3.0 接口审计、收敛与签核边界

- 四类接口仅按可识别的网络、符号和属性做启发式初筛，证据不足时保守放行。Type-C 的协议控制器、模块内置 I²C 上拉、晶振内部负载或寄生电容、稳压器稳定性与电容 ESR 均可能影响判断。P1 建议需按具体料号复核，不能替代原厂手册、SPICE 或实测。
- 收敛账本只追踪静态问题数及条目变化。网络改名、位号变更、规则阈值和输入完整度变化都会影响计数。旧 JSON 与会话快照不重新分析。工作台按路径保留最近 12 次成功分析，重复加载也计一轮，进程重启后清空。
- 单文件 HTML 根据磁盘工程重新生成，含网名、位号、BOM 与图面，外发前请核对可分享范围。导出不执行视觉复核，不等于上电放行。请在原生编辑器复查 ERC/DRC 并人工确认电气条件。
