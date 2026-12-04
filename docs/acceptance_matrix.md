# PinBridge-EDA 目标验收表

> 用于项目开发过程中的自我验收与开源交付核对，逐项跟踪客观运行证据。

| 目标 ID | 目标名称 | 权重 | 核心验收指标 | 预期产物与客观验证证据 | 当前状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **G1** | `.eprj3` V3/V4 容器日志规范解析与容错 | 20% | 正确按 `DOCHEAD` 隔离库与主文档、按最高 `ticket` 合并、`\|\|""` 与 `DELETE_DOC` 删除语义；损坏 JSON 行不崩溃 | `src/pinbridge_eda/eprj3_parser.py` 及 `tests/test_eprj3_parser.py`（官方四层板实测 0 告警） | ✅ 已完成并经真板校准 |
| **G2** | `lceda-pro` CLI 实时连接、网表拓扑与假连接体检 | 20% | 成功探测 CLI、提取在线网表与 `SCH_Drc.check`，恢复精确原理图网表、识别主控引脚拓扑；检出大小写/近似拼写假连接且对对称通道 0 误报 | `eda_bridge.py`、`topology_engine.py`、`tests/test_topology_engine.py` 与 `docs/cli_verification.json`（在线 Protel2 网表 + DRC + 离线四层板全通） | ✅ 离线与在线实测全通 |
| **G3** | 引脚头文件与自检代码生成 + 零幻觉校验 | 25% | 准确识别外设驱动极性，生成 `board_pins.h` 与 Bring-up 自检代码；确定性校验器断言 100% 匹配真实网表并通过 C 编译检查 | `firmware_gen.py`、`verifier.py`、`tests/test_firmware_gen_and_verifier.py` 及官方四层板实测（20/20 信号引脚 `100%` 覆盖、`sdcc` 编译通过） | ✅ 核心生成与门禁已完成 |
| **G4** | 改版语义 Diff 固件同步、统一 CLI 与编辑器实时高亮 | 20% | 过滤坐标/ticket/匿名网络噪音提取 V1→V2 引脚与 BOM 变更并生成 `.patch`；注册统一 `pinbridge` CLI 并实测调用 `SCH_SelectControl` 实时高亮 | `diff_engine.py`、`cli.py`、`tests/test_diff_engine.py`、`tests/test_cli.py` 及 `docs/cli_verification.json`（真机 `doCrossProbeSelect`/`doSelectPrimitives` 实测通过） | ✅ 引擎、CLI 与真机高亮已完成 |
| **G5** | 多厂商全球大模型横向实测与双形态交付 | 15% | 同一套测试用例横向实测申报的多家全球模型厂商（重点对比旗舰 vs 平价模型通过率，确保 ≥ 6 家全量通过）；公开 `examples/` 样例集、完善中文 `README`、`SKILL.md` 与演示视频 | `benchmarks/run_benchmark.py`（含 `trace.json` 轨迹）+ `examples/`（3 套工程）+ `SKILL.md` + `docs/video_plan.md` + 实测对比表与视频 | ⏳ 进行中（`examples/` 3 套公开样例、`benchmarks/run_benchmark.py` 含 `trace.json` 审计轨迹、`SKILL.md` 与 `video_plan.md` 已落地，待执行多厂商真机 API 跑分与录制演示视频） |
