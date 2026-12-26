# RiscvCh32v203Board

> **纯手写 MIT 教学与门禁验证样例，禁止直接打样或通电**。

本工程用手写的 `.eprj3` 索引和 `sch/MainSch/P1.esch2` 日志测试离线解析、CH32 HAL 生成与校验。共 20 个器件、14 条网络，无 PCB。按[样例 05 的复现命令](../README.md)运行。

## 从物理脚号追到网络

`U1` 为 CH32V203C8T6（LQFP-48，[C3001172](https://www.lcsc.com/product-detail/C3001172.html)）。物理编号依据 [WCH CH32V203 数据手册第 3 章](https://datasheet.lcsc.com/datasheet/pdf/f35dfe12b06bb4ec437509801418cffd.pdf?productCode=C5372188#page=21)。例如 21 脚是 PB10，HAL 应使用 GPIOB 的第 10 位。

| U1 物理脚 | 网络与回路 |
| --- | --- |
| 1、9、24、36、48 | VBAT、VDDA 及数字电源接 `VCC_3V3`，C1–C4 各 100 nF，C_BULK 为 10 µF |
| 8、23、35、47 | VSSA 和 VSS 接 GND |
| 7、44 | NRST 经 R_RST 10 kΩ 上拉、C_RST 100 nF 接地，BOOT0 经 R_BOOT0 10 kΩ 下拉 |
| 10、11 | PA0 接 LED1 阳极，阴极经 R_LED 1 kΩ 接地。PA1 由 R_KEY 上拉，按下 SW1 接地 |
| 21、22 | PB10、PB11 分别接 I2C2_SCL、I2C2_SDA，各经 4.7 kΩ 上拉到 3.3 V |
| 30、31 | PA9、PA10 分别接 J_UART 的 2、3 脚，对应主控 TX、RX |
| 34、37 | PA13/SWDIO、PA14/SWCLK 接 J_SWD 的 2、3 脚，保留调试功能 |

两个排针均为 1×4（[C124378](https://www.lcsc.com/product-detail/C124378.html)），1、4 脚分别接 3.3 V 和地。

`U2` 为 [SHT30-DIS，DFN-8，C20622775](https://jlcpcb.com/partdetail/Sensirion-SHT30DIS/C20622775)。按 [Sensirion 表 7](https://sensirion.com/media/documents/213E6A3B/63A5A569/Datasheet_SHT3x_DIS.pdf#page=8)，1、4 脚接 SDA、SCL，2 脚 ADDR 和 7 脚 R 接地，3 脚 ALERT 留空，6 脚 nRESET 经 10 kΩ 上拉，5、8 脚之间接 100 nF 去耦。

## 验收边界

预期解析告警和诊断均为 0，L4 规则集 `ch32v` 无提醒。`hal/ch32_hal.c` 应引用 `ch32v20x.h` 并使能 GPIOA、GPIOB 时钟，构建示例为 `hal/Makefile.ch32.example`。校验覆盖 10 个非电源信号脚，其中 NRST、BOOT0、SWDIO、SWCLK 仅保留引脚定义。

本例只建模 3.3 V 网络。离线校验未验证供电时序、掉电倒灌、去耦布局或目标 SDK 构建，不能作为上电依据。
