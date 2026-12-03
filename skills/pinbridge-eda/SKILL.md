---
name: pinbridge-eda
description: >-
  面向嘉立创EDA专业版（.eprj3 工程与 lceda-pro CLI）的嵌入式引脚提取、板级自检代码生成、
  硬件改版 Diff 同步与画布实时高亮技能。当用户需要将嘉立创原理图转为嵌入式引脚定义、检查
  引脚冲突/悬空网络、对比两版工程改版差异或在编辑器中高亮定位器件时启用。
---

# PinBridge-EDA Agent Skill（初稿）

## 适用场景

1. 分析 `.eprj3` 工程目录，提取主控 MCU 与外设引脚连接关系、检测工程异常与损坏日志行。
2. 通过 `lceda-pro` CLI 驱动运行中的嘉立创EDA专业版，获取真实 `SCH_Netlist` 网表与 `SCH_Drc` 检查结果。
3. 生成与当前原理图严格一致的 `board_pins.h` 与最小板级自检代码（Bring-up Test）。
4. 对比 V1/V2 工程的语义级引脚变更，生成固件更新补丁并在编辑器中高亮相关器件。

## 运行前置检查

1. 探测本机 `lceda-pro` CLI 是否可用：
   ```powershell
   python -m pinbridge_eda.cli_probe
   ```
2. 若需联动实时编辑器会话（获取网表、运行 DRC 或画布高亮），确认嘉立创EDA专业版已打开或通过 `lceda-pro open --path <project.eprj3>` 创建会话，并在 `invoke` 时始终携带 `--ext-uuid eda`。

## 安全与客观校验原则

- 严禁凭空猜测或虚构未在 `.eprj3` 或 `SCH_Netlist` 中出现的引脚连接。
- 遇到解析告警（如损坏 JSON 行）、冲突引脚或悬空网络时，必须先如实报告风险位置，不得静默跳过或输出误导性固件宏定义。
- 涉及编辑器实时修改或高亮前，确认操作仅作用于指定目标工程会话。
