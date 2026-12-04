# PinBridge-EDA 项目立项方案与技术规划

> 说明：以下内容为 PinBridge-EDA 参与嘉立创EDA「AI驱动硬件开发 工具生态热身赛」（AI Agent 赛道）的项目立项方案与技术实现规划，覆盖用户痛点、CLI/API 与 `.eprj3` 实质接入方式、量化验收标准、测试样例及多厂商全球大模型实测矩阵。

---

## 1. 基础信息

- **参赛赛道**：AI Agent 赛道
- **项目名称**：`PinBridge-EDA`
- **开源仓库地址**：<https://github.com/yuki-z1/pinbridge-eda>
- **一句话简介**：面向嘉立创EDA `.eprj3` 工程的「原理图 → 嵌入式引脚定义、板级自检代码与改版同步」AI Agent，打通真实网表提取、固件生成验证与编辑器实时高亮定位闭环。
- **当前实测与工程进展**：已完成核心架构与统一 CLI（`pinbridge probe / analyze / generate / diff / highlight / bench`）开发，在 `JLCEDA Pro 4.1.78` 跑通 `lceda-pro doctor`、`invoke --ext-uuid eda`、在线 Protel2 网表导出、`SCH_Drc.check` 与 `SCH_SelectControl` 原理图画布高亮（脱敏日志见 [cli_verification.json](cli_verification.json)）；并在官方四层板 `rev3-4layer` 上实测还原 `CH32V203C8T6` 294 器件全引脚拓扑、100% 信号覆盖校验及本机 `sdcc` 编译通过（20 项单元测试全部通过）。

---

## 2. 用户任务与目标场景

### 目标用户
使用嘉立创EDA专业版设计单片机/嵌入式硬件（如 STM32、ESP32、CH32、STC/51 等）的电子工程师、高校学生及开源硬件复刻开发者。

### 解决的真实痛点
1. **手抄引脚宏定义极易出错**：硬件画完后写固件时，开发者需要人工对照密密麻麻的原理图逐个查找 MCU 引脚与 LED、按键、UART/I2C/SPI/ADC 等外设的网络对应关系，还要肉眼判断 LED 是高电平还是低电平有效、按键是否有外接上下拉电阻，既耗时又极易抄错。
2. **网络标签大小写/近似拼写“假连接”与 DRC 晦涩难定位**：在嘉立创EDA专业版中手抖把 `VCC_3V3` 写成 `Vcc_3V3`、或 `UART1_TX` 写成 `UART_TX1`，表面看像连上了但网表实际断开；原生 DRC 报错又偏晦涩，用户很难快速定位并理解如何修复。
3. **缺乏开箱即用的板级自检（Bring-up）固件**：拿到打样焊接好的新板子后，开发者往往需要临时手写点灯、串口回环、I2C 地址扫描和按键检测代码来验证硬件是否焊好。
4. **硬件改版后软硬件脱节**：原理图换了引脚、调整了串口或改了驱动极性后，固件头文件里的旧宏定义不会自动告警，极易在联调阶段引发隐蔽 Bug。

### 典型使用方式
开发者只需提供本地 `.eprj3` 工程目录（或打开的编辑器会话），通过命令行工具或 `Agent Skill` 对 `PinBridge-EDA` 下达自然语言指令（如“生成当前工程的引脚头文件与自检代码”“对比 V1/V2 改版引脚变更并生成固件补丁”“在编辑器中高亮所有悬空或冲突的 GPIO 引脚”），即可完成全流程解析、代码生成、一致性核验与画布高亮联动。

---

## 3. 嘉立创EDA CLI / API 与 `.eprj3` 实质接入方式

本项目深度结合 `.eprj3` 文件夹化源码解析与 `lceda-pro` CLI 实时控制，**不使用预设结果替代真实运行**，核心接入链路如下：

1. **`.eprj3` 双向同步工程源码解析**：
   - 遵循 V3 最终一致性日志格式（`{"type","id","ticket"}||{...}|`），按 `(type, id)` 取最大 `ticket` 并过滤 `||""` 与 `DELETE_DOC` 删除记录，直接读取 `.eprj3`、`sch/<名称>/*.esch2` 与 `pcb/*.epcb2` 中的元件、属性、引脚、导线及网络标签。
2. **`lceda-pro` CLI 会话控制与扩展 API 调用**：
   - 通过 `lceda-pro open --path <project.eprj3>` 与 `lceda-pro invoke --session <id> --ext-uuid eda` 驱动本地嘉立创EDA专业版客户端：
   - **`SCH_Netlist.getNetlist()` / `SCH_ManufactureData.getNetlistFile()`**：获取编辑器官方生成的精确原理图网表，作为外设拓扑与引脚映射的唯一客观真值源；
   - **`SCH_PrimitiveComponent.getAll()` 与 `SCH_PrimitiveComponent.getAllPinsByPrimitiveId()`**：读取器件位号、器件属性、LCSC 编号及引脚准确电气属性；
   - **`SCH_Drc.check()`**：触发真实原理图电气规则检查，提前拦截未连接、网络冲突或驱动风险；
   - **`SCH_SelectControl.doSelectPrimitives()` / `doCrossProbeSelect()` 与 `PCB_SelectControl.doCrossProbeSelect()`**：在嘉立创EDA 原理图与 PCB 编辑器中实时高亮并交叉定位存在冲突、悬空或改版变更的关键器件；
   - **`SCH_ManufactureData.getPngFile()`**：导出原理图渲染图用于报告归档与复核留痕。

---

## 4. 核心目标与量化验收标准

| 目标编号 | 核心目标 | 量化验收方法 |
| :--- | :--- | :--- |
| **G1** | **`.eprj3` V3 日志规范解析与容错** | 支持真实 `.eprj3` 目录结构、高 `ticket` 覆盖、`\|\|""` 与 `DELETE_DOC` 删除语义；遇到损坏 JSON 行不崩溃并输出结构化诊断告警。 |
| **G2** | **CLI 真实网表提取、假连接体检与人话 DRC** | 通过 `lceda-pro` 成功拉取 `SCH_Netlist` 与 `SCH_Drc` 结果，构建 `MCU引脚 ↔ 网络 ↔ 外设器件` 拓扑图，自动检出重复引脚、悬空网络、网络标签大小写/近似拼写假连接（如 `VCC_3V3` vs `Vcc_3V3`）与缺失位号/封装异常，并将 DRC 报错翻译为可定位的修复建议。 |
| **G3** | **零幻觉引脚定义与 Bring-up 代码生成** | 基于真实网表拓扑生成 `board_pins.h` 引脚宏定义与板级最小自检代码（LED/按键/UART/I2C），并通过确定性一致性校验器断言：生成代码中的每个引脚名、外设极性 100% 源自网表。 |
| **G4** | **改版语义 Diff 与编辑器高亮联动** | 对比两版 `.eprj3` 工程过滤坐标/ticket 噪音，输出引脚与外设变更清单及固件 Diff 补丁，并调用 `SCH_SelectControl` / `PCB_SelectControl` 在编辑器中实时高亮变更或异常器件。 |
| **G5** | **多厂商全球大模型实测与 Skill 交付** | 在同一套测试用例上横向实测 **10 家全球主流大模型厂商（确保 ≥ 6 家全量通过）**，提供统一 `pinbridge` CLI 与标准 `Agent Skill` 双形态交付，附完整可复现运行日志、对比报告与演示视频。 |

---

## 5. 正常与异常场景验收样例规划（≥ 3 套）

1. **样例一（正常场景）：典型 MCU + 多外设 `.eprj3` 工程端到端生成**
   - **输入**：包含主控 MCU（含 GPIO、UART、I2C、电源网络）、限流电阻+LED（含高/低电平驱动）、上拉按键与传感器的完整 `.eprj3` 工程。
   - **预期**：CLI 正常打开会话并跑通 `SCH_Drc.check()` 与 `SCH_Netlist.getNetlist()`；正确识别 MCU 与外设极性；生成无语法错误的 `board_pins.h` 与自检固件代码；一致性校验 100% 通过；编辑器中成功高亮主控与关联外设。
2. **样例二（异常场景）：含假连接、电气缺陷与损坏日志行的故障 `.eprj3` 工程安全降级**
   - **输入**：人为构造包含**同一 MCU 引脚冲突复用、网络标签大小写/近似拼写假连接（如 `VCC_3V3` 与 `Vcc_3V3`）、悬空未连接网络标签、器件缺失封装/位号、以及 `.esch2` 文件中混入截断损坏 JSON 行**的异常工程。
   - **预期**：解析器不崩溃并精确报告损坏行号与异常原因；拓扑体检精准标出冲突引脚、疑似拼写假连接网络与悬空网络，给出人话版 DRC 解读；`PinBridge-EDA` 拒绝生成误导性宏定义并输出风险修复清单，同时通过 `SCH_SelectControl` 在画布中高亮问题器件。
3. **样例三（改版场景）：V1 → V2 原理图引脚变更语义 Diff 与固件补丁同步**
   - **输入**：V2 工程相较 V1 修改了 LED 所在 GPIO 引脚、反转了驱动极性并调整了串口网络命名（同时包含纯移动元件坐标的无影响改动）。
   - **预期**：精确过滤纯坐标/ticket 噪音，只报告实质电气连接变更，并自动生成针对原 `board_pins.h` 的精确更新 Diff 补丁，在编辑器中联动高亮受影响器件。

---

## 6. 多厂商全球大模型接入与实测矩阵

- **接入方式**：通过零第三方依赖的标准 OpenAI 兼容客户端（`src/pinbridge_eda/llm_client.py`）接入多厂商推理 API，支持低 Token 拓扑压缩与零幻觉校验门禁自动纠错闭环，并封装为标准 `Agent Skill`（`skills/pinbridge-eda/SKILL.md`）。
- **实测厂商矩阵（10 家全球模型，确保 ≥ 6 家全量通过）**：使用完全相同的 3 套测试工程与统一评估脚本，横向实测以下 10 家全球主流大模型厂商并保留首轮通过率、自修复后通过率、耗时与 Token 消耗日志：
  1. **Google**（Gemini 系列）
  2. **Anthropic**（Claude 系列）
  3. **阿里云**（通义千问 / Qwen 系列）
  4. **月之暗面**（Kimi 系列）
  5. **DeepSeek**（深度求索）
  6. **智谱 AI**（GLM 系列）
  7. **字节跳动**（豆包 / Doubao 系列）
  8. **阶跃星辰**（StepFun 系列）
  9. **腾讯**（混元 / Hunyuan 系列）
  10. **小米**（MiMo 系列）
