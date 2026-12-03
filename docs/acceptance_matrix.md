# PinBridge-EDA 目标验收表

> 用于项目开发过程中的自我验收与赛事提交时供 AI 评审、专家评审逐项核对运行证据。

| 目标 ID | 目标名称 | 权重 | 核心验收指标 | 预期产物与客观验证证据 | 当前状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **G1** | `.eprj3` V3 日志规范解析器与异常容错 | 20% | 正确解析 `type/id/ticket`、按最高 `ticket` 合并、`||""` 与 `DELETE_DOC` 删除语义；损坏 JSON 行不崩溃并输出行号告警 | `src/pinbridge_eda/eprj3_parser.py` 及 `tests/test_eprj3_parser.py` 全部通过 | ✅ 已完成基础版 |
| **G2** | `lceda-pro` CLI 实时连接、网表体检与人话 DRC | 20% | 成功探测 CLI 版本、打开 `.eprj3` 会话并调用 `SCH_Netlist.getNetlist()`、`SCH_PrimitiveComponent` 与 `SCH_Drc.check()`；检出网络标签大小写/近似拼写假连接并输出人话版 DRC 诊断 | `cli_probe.py`、`eda_bridge.py` 探测与实时会话 `invoke` 成功（存证见 [cli_verification.json](cli_verification.json)） | ✅ 实时会话已通（待接工程网表） |
| **G3** | 网表拓扑推断、引脚头文件与自检代码生成 + 零幻觉校验 | 25% | 准确识别 MCU 引脚与外设驱动极性，生成 `board_pins.h` 与 Bring-up 自检代码；确定性校验器断言 100% 匹配真实网表 | 3 套完整测试工程的生成文件 + 自动化一致性断言测试通过 | ⏳ 待开发 |
| **G4** | 改版语义 Diff 固件同步与编辑器实时高亮 | 20% | 过滤坐标/ticket 噪音提取 V1→V2 引脚变更并生成固件补丁；调用 `SCH_SelectControl` / `PCB_SelectControl` 实时高亮器件 | V1→V2 变更报告、补丁文件及编辑器高亮截图/演示视频 | ⏳ 待开发 |
| **G5** | 四大国产模型横向实测与双形态交付 | 15% | 同一套病例跑通 **通义千问 3.8 Max、Kimi K2.6、DeepSeek、GLM**；完善中文 `README`、`Agent Skill` 与演示视频 | `benchmarks/` 四模型实测日志对比表 + `SKILL.md` + 公开仓库与演示视频 | ⏳ 待开发 |
