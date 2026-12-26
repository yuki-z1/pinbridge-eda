# Esp32StrappingDemo

> **纯手写 MIT 教学与门禁验证样例，禁止直接打样或通电**。

本工程手写 `.eprj3` 索引和 `sch/MainSch/P1.esch2` 日志，共 19 个器件、13 条网络，无 PCB。按[样例 06 的复现命令](../README.md)运行。**R_STR12 故意把 GPIO12 上拉到 3.3 V**，用于复现复位采样冲突，可能改变 VDD_SDIO 电压选择并导致 Flash 启动失败。

## 模组与采样条件

`U1` 为 ESP32-WROOM-32E，示例物料选用 [N4 版本 C701341](https://www.lcsc.com/product-detail/C701341.html)。依据[乐鑫数据手册 v2.1 图 3、表 3 与第 4 章](https://documentation.espressif.com/esp32-wroom-32e_esp32-wroom-32ue_datasheet_en.pdf#page=10)，符号包含 38 个边缘焊盘和 39 号接地散热焊盘。17–22、32 脚均为 NC，未接线。

| 物理脚 | 连接 | 预期检查结果 |
| --- | --- | --- |
| 3 / EN | R_EN 10 kΩ 上拉，C_EN 1 µF 接地 | 专用使能脚，`software_gpio=false` |
| 6 / GPIO34 | KEY_USER 经 R_KEY 10 kΩ 上拉，按下 SW1 接地 | 纯输入，HAL 拒绝输出初始化和写电平 |
| 14 / GPIO12 | AUX_FLAG 接 J_AUX，R_STR12 10 kΩ 上拉 | 与默认弱下拉冲突，命中 `L4_ESP32_CLASSIC_STRAPPING_PULL_CONFLICT` |
| 24 / GPIO2 | LED_STATUS 接 LED1 阳极，阴极经 R_LED 1 kΩ 接地 | 命中 `L4_ESP32_CLASSIC_STRAPPING_PERIPHERAL_DRIVE` |
| 25 / GPIO0 | KEY_DOWNLOAD 经 SW_BOOT 接地 | 默认弱上拉，复位时按键会影响启动采样 |
| 33、36 / GPIO21、GPIO22 | I2C_SDA、I2C_SCL 各经 4.7 kΩ 上拉到 3.3 V | 开漏总线 |
| 37 / GPIO23 | LED_RUN 接 LED2 阳极，阴极经 R_RUN 1 kΩ 接地 | 可输出，与 GPIO34 对照 |

`U2` 选用 [SHT30-DIS，DFN-8，C20622775](https://jlcpcb.com/partdetail/Sensirion-SHT30DIS/C20622775)。按 [Sensirion 表 7](https://sensirion.com/media/documents/213E6A3B/63A5A569/Datasheet_SHT3x_DIS.pdf#page=8)，1、4 脚接 SDA、SCL，2、7、8 脚接地，3 脚留空，5 脚接 3.3 V，6 脚经 10 kΩ 上拉。C_SHT 和 C1 各为 100 nF，C_BULK 为 10 µF。

## 验收边界

预期 `analyze --compact --json` 无解析告警和错误级诊断。`generate --hal esp32 --json` 的 `l4_constraints` 应显示 `esp32_classic`、`manual_check` 和三条 `STRAPPING_PIN_BOOT_SENSITIVE` 提醒。检查 `hal/esp32_hal.c` 中 GPIO34 与 GPIO23 的 `can_output` 分别为 0 和 1，构建示例位于 `hal/CMakeLists.txt.esp32.example`。

信号覆盖 8/8 只说明生成的定义与网表一致。离线检查未验证模组启动、供电瞬态、天线净空或 ESP-IDF 构建。
