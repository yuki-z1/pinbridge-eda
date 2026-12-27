# 第三方声明与许可范围

## 项目与公开样例

PinBridge-EDA 为个人独立开源参赛作品，非嘉立创 / EasyEDA 官方出品。主仓代码采用 [MIT License](LICENSE)。核心运行时仅依赖 Python ≥ 3.10 标准库，零第三方运行时依赖。可选构建依赖 `setuptools` 由用户构建环境提供，遵循其自身开源协议。

`examples/01`–`06` 六套公开样例均为本仓库原创或纯手写合成，采用 MIT 许可。**`examples/04_pcb_layout_demo`、`examples/05_riscv_ch32v203_board` 与 `examples/06_esp32_strapping_demo` 均为纯手写软件演示或门禁验证样例，严禁据此制作实物、打样或通电。**

## 仓外画板工具

[easyeda/easyeda-eprj3-skill](https://github.com/easyeda/easyeda-eprj3-skill)（v2.2.11，提交 `acb1ed3`）采用 MIT License，`Copyright (c) 2026 easyeda-eprj3-skill contributors`。第三方独立开源项目，非本项目自研、非嘉立创 / EasyEDA 官方出品。仅作[仓外联用演练](docs/upstream_ai_workflow.md)的上游参考，未拷入主仓，未随本仓分发。

## 仓外参考工程

以下工程仅作仓外本地对照验证，未将原图或源码拷入主仓，未随本仓分发。

- `rev3-4layer`（`prompt-badge-4layer`）来自 [EasyEDA 参考仓库](https://github.com/easyeda/using-easyeda-cli-to-design-pcb-with-ai)。当前公开仓库页面未检索到显式 License 文件，不能据此推定 MIT 授权。
- `pix-esp32-p4` 的[原硬件工程](https://oshwhub.com/li-chuang-kai-fa-ban/project_tboybngb)发布在立创开源硬件平台，硬件设计授权以原平台页面为准。[配套 GitHub 固件仓](https://github.com/BitBrow/pix-esp32-p4)采用 MIT License，该许可仅在此说明固件仓的授权。
- `easyeda-viewer` 样本（[easyeda/easyeda-viewer](https://github.com/easyeda/easyeda-viewer)）采用 Apache-2.0（含 `RA6E2`、`ReuseBlock_A3967`、`ESP32-S31` 等参考工程，未拷入主仓）。
- 路径 B 外部开源许可代表工程（仅本地对照验证，版权归各自权利人所有）：
  - `ScherbakovAl/PIANO_H7`（`STM32H723VGT6`）：MIT，`Copyright (c) 2025-2026 Aleksey Scherbakov`。
  - `zongxin1993/zx66-keybord`（`nRF52840`）：MIT，`Copyright (c) 2026 xin zong`。
  - `ZhaoXingPeng/TinyBot32`（`ESP32-S3-WROOM-1U-N16R8`）：MIT，`Copyright (c) 2026 ZhaoXingPeng`。
  - `012345kxy/ch32v307-multirotor-flight-controller`（`CH32V307VCT6`）：CERN-OHL-P-2.0（目录许可原文未列独立个人署名）。
  - `Prateek-elec/single-channel-bldc-esc`、`uart-to-can-gps-adapter`、`zed-f9p-rtk-gps-module`、`ip5310-power-bank-module`：MIT，`Copyright (c) 2026 Prateek Sarkar`。
  - `YUAXI/HomeAssistant-PWM-Fan-Controlx4`：MIT，`Copyright (c) 2024 HomeAssistant-PWM-Fan-Controlx4`。
  - `Sakinge/stm32-minimum-system-board`：MIT，`Copyright (c) 2026 Sakinge`。
  - `sanhua1/makey75`：Apache-2.0（标准模板全文）。
  - `linxi27667/agent-eda-flow`：MIT，`Copyright (c) 2026 Jeason Liu (linxi27667)`。
  - `lc-R5/muscle_fatigue_sensor`（旧版 `.epro`）：MIT，`Copyright (c) 2026 Lluís Francesc Collell Erra`。
  - `Qin202/FMC-LPC-AD9122`：双协议 CERN-OHL-P-2.0（原创硬件与设计文档）/ MIT（原创软件、测试与仿真），`Copyright (c) 2026 Qin202`。
  - `Epiphany-Leave/Switching-power-experimental-platform`（`DSP_C2000`）：目录随附 GPL-3.0（仅本地只读压测，不并入宽松开源许可表）。
- 4 批共 **27 块**仓外陌生公开工程（`6 + 6 + 10 + 5`）仅用于本地离线泛化回归，未拷入或再分发任何原图与源码片段。按目录随附许可文字统计：MIT **12** / Apache-2.0 **4** / CERN-OHL-P-2.0 **2** / GPL-3.0 **1** / 分项声明 **1** / 无显式许可证 **7**（其中 `STM32F411` 目录随附 MIT 文本署名为 `Copyright (c) 2017-2019 ARM Software`，未明确覆盖板图；`Microduck` 分项声明未覆盖所测 HAT，板图按无显式许可处理）。无显式许可证工程绝不推定开源协议。
- 外部交叉编译工具链与依赖（仅仓外引用，未拷入主仓）：`STMicroelectronics/STM32CubeF1`（`CMSIS` / `CMSIS Device F1`：`Apache-2.0`；`STM32F1xx_HAL_Driver`：`BSD-3-Clause`）、`arm-none-eabi-gcc`（Arm GNU Toolchain）、`xpack-riscv-none-elf-gcc`（xPack GNU RISC-V Embedded GCC）、`openwch/ch32v20x`（commit `b375bbb`；公开仓无显式顶级 LICENSE 文件，源文件含沁恒版权及芯片使用范围声明，仅仓外引用未拷入主仓）、`espressif/esp-idf` tag `v5.4` 公开头文件（`Apache-2.0`，仅仓外稀疏引用未拷入主仓）、`stcgal`。

## 可选软件、服务与公开评测数据

嘉立创EDA专业版客户端（`lceda-pro`）、C 编译器（SDCC / GCC / Clang）及各模型研发厂商和平台的名称与相关权利归各自权利人所有。上述软件与模型服务均未随本仓分发。

[公开评测结果](benchmarks/results/)与 [CLI 验证记录](docs/cli_verification.json)均为脱敏后的可追溯存证。
