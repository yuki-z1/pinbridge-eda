---
name: pinbridge-eda
description: >-
  面向嘉立创EDA专业版（.eprj3 工程与 lceda-pro CLI）的嵌入式引脚提取、板级自检代码生成、
  硬件改版 Diff 同步与画布实时高亮技能。当用户需要将嘉立创原理图转为嵌入式引脚定义、检查
  引脚冲突/悬空网络、对比两版工程改版差异或在编辑器中高亮定位器件时启用。
---

# PinBridge-EDA Agent Skill

## 适用场景

1. 分析 `.eprj3` 工程目录，提取主控 MCU 与外设引脚连接关系、检测大小写/拼写假连接与损坏日志行。
2. 通过 `lceda-pro` CLI 驱动运行中的嘉立创EDA专业版，获取在线 `SCH_Netlist` 网表与 `SCH_Drc.check` 检查结果，并翻译为人话中文修复建议。
3. 生成与当前原理图严格一致的 `board_pins.h` 与最小板级自检代码（`bringup_test.c`），强制执行零幻觉校验门禁与 C 编译器语法校验。
4. 对比 V1/V2 工程的语义级引脚变更（彻底过滤坐标与 `ticket` 噪音），生成标准 Unified Diff 补丁并在编辑器画布中实时高亮定位受影响器件与网络。
5. 基于 OpenAI 兼容协议横向评测多厂商大模型在相同硬件工程上的引脚代码生成与自修复能力。

## 统一 CLI 命令速查

可直接通过 `pinbridge <subcommand>`（安装后）或 `python -m pinbridge_eda <subcommand>` 调用，所有子命令均支持 `--json` 输出结构化结果：

1. **探测本机 CLI 与扩展 API 环境**：
   ```powershell
   pinbridge probe --json
   ```
2. **离线 / 在线联动分析原理图与假连接体检**：
   ```powershell
   pinbridge analyze <project_dir>
   pinbridge analyze <project_dir> --live --json
   ```
3. **生成防抄错引脚头文件与板级自检代码**：
   ```powershell
   pinbridge generate <project_dir> --out <out_dir>
   ```
   - 存在 `parse_warnings` 或 `error` 级假连接/重复位号时，默认触发安全门禁阻断并返回退出码 `1`，仅输出中文 `report.md`。
4. **V1 → V2 改版语义 Diff 与编辑器联动高亮**：
   ```powershell
   pinbridge diff <v1_dir> <v2_dir> --out <out_dir>
   pinbridge diff <v1_dir> <v2_dir> --highlight
   ```
5. **编辑器画布实时交叉高亮定位**：
   ```powershell
   pinbridge highlight --components U1,U5 --nets IMU_CS
   pinbridge highlight --project <project.eprj3> --components U1 --close-after
   ```
6. **多模型实测与 Prompt 预览**：
   ```powershell
   pinbridge bench --list-providers --json
   pinbridge bench <project_dir> --dry-run
   pinbridge bench <project_dir> --provider aliyun_qwen --max-retries 1
   ```

## 安全与客观校验原则

- 严禁凭空猜测或虚构未在 `.eprj3` 或 `SCH_Netlist` 中出现的引脚连接；所有 `board_pins.h` 宏定义均须经 `verify_generated_header` 逐行核对 `@pinbridge` 标注。
- 遇到解析告警（损坏 JSON 行）、大小写/拼写假连接或重复位号时，必须先阻断并报告风险位置，不得静默输出误导性固件代码。
- 严禁将任何 API Key 写入代码、日志或仓库；`lceda-pro invoke` 必须始终携带 `--ext-uuid eda`；测试打开的临时会话结束后使用 `session close --destroy` 清理，绝不关闭用户自己的编辑器窗口。
