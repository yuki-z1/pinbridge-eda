# PinBridge-EDA 目标验收表

> 用于项目开发过程中的自我验收与开源交付核对，逐项跟踪客观运行证据。

## 一、核心交付目标（G1–G5）

| 目标 ID | 目标名称 | 权重 | 核心验收指标 | 预期产物与客观验证证据 | 当前状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **G1** | `.eprj3` V3/V4 容器日志规范解析与容错 | 20% | 正确按 `DOCHEAD` 隔离库与主文档、按最高 `ticket` 合并、`\|\|""` 与 `DELETE_DOC` 删除语义；损坏 JSON 行与孤立 `.eprj3` 索引不崩溃 | `src/pinbridge_eda/eprj3_parser.py` 及 `tests/test_eprj3_parser.py`（官方四层板实测 0 告警；孤立索引与多工程父目录防呆全通） | ✅ 已完成并经真板校准 |
| **G2** | `lceda-pro` CLI 实时连接、网表拓扑与假连接体检 | 20% | 成功探测 CLI、提取在线网表与 `SCH_Drc.check`，恢复精确原理图网表、识别主控引脚拓扑；检出大小写/近似拼写假连接且对对称通道 0 误报 | `eda_bridge.py`、`topology_engine.py`、`tests/test_topology_engine.py` 与 `docs/cli_verification.json`（在线 Protel2 网表 + DRC + 离线四层板全通） | ✅ 离线与在线实测全通 |
| **G3** | 引脚头文件与自检代码生成 + 网表一致性校验 | 25% | 准确识别外设驱动极性，生成 `board_pins.h` 与 Bring-up 自检代码；确定性校验器断言 100% 匹配真实网表并通过 C 编译检查；无 MCU 板优雅跳过固件生成 | `firmware_gen.py`、`verifier.py`、`tests/test_firmware_gen_and_verifier.py` 及官方四层板实测（20/20 信号引脚 `100%` 覆盖、`sdcc` 编译通过） | ✅ 核心生成与门禁已完成 |
| **G4** | 改版语义 Diff 固件同步、统一 CLI 与编辑器实时高亮 | 20% | 过滤坐标/ticket/匿名网络噪音提取 V1→V2 引脚与 BOM 变更并生成 `.patch`；注册统一 `pinbridge` CLI 并实测调用 `SCH_SelectControl` 实时高亮 | `diff_engine.py`、`cli.py`、`tests/test_diff_engine.py`、`tests/test_cli.py` 及 `docs/cli_verification.json`（真机 `doCrossProbeSelect`/`doSelectPrimitives` 实测通过） | ✅ 引擎、CLI 与真机高亮已完成 |
| **G5** | 多厂商全球大模型横向实测与双形态交付 | 15% | 同一套测试用例横向实测申报的多家全球模型厂商（重点对比旗舰 vs 平价模型通过率，确保 ≥ 6 家全量通过）；公开 `examples/` 样例集、完善中文 `README`、`AGENTS.md`、`SKILL.md`、零依赖工作台与演示视频 | [benchmarks/results/benchmark_report.md](../benchmarks/results/benchmark_report.md)、[benchmark_summary.json](../benchmarks/results/benchmark_summary.json) 与 `benchmarks/results/traces/*_trace.json`（实测 `6` 家厂商 / `9` 个模型首轮 Pass@1 `100%` + `sdcc` 编译 `100%` 通过，`examples/01` 拓扑压缩率 `96.4%`）；演示视频 [`BV1krCizAE5V`](https://www.bilibili.com/video/BV1krCizAE5V/)；`examples/` + `AGENTS.md` + `SKILL.md` + `web/` + `72/72` 单测全绿 | ✅ 已完成（6 家厂商双档真机跑分 + 演示视频 + 全量单测全绿） |

---

## 二、官方四要素闭环核对

| 四要素 | 闭环落点 | 验收方式 |
| :--- | :--- | :--- |
| **输入** | `.eprj3` 工程目录（单/多页原理图与可选 PCB），或 V1/V2 对比工程 | `tests/test_eprj3_parser.py`、`tests/test_examples_and_benchmark.py` |
| **EDA 操作** | 离线 `.eprj3` 拓扑解析与体检；有客户端时自动联动 `lceda-pro` 在联网表、`SCH_Drc` 与画布高亮 | `docs/cli_verification.json`、`tests/test_eda_bridge.py` |
| **输出** | `board_pins.h`、`bringup_test.c`、`report.md`、`verify_trace.log`、`board_pins.patch` 及按需 3 项高级功能 | `tests/test_firmware_gen_and_verifier.py`、`tests/test_web_server.py` |
| **验收方法** | `@pinbridge` 100% 网表逐行核验 + 本机 `sdcc`/`gcc`/`clang` 编译（无编译器则静态语法检查） | `PYTHONPATH=src python -m unittest discover -s tests -v`（72/72 通过） |

---

## 三、跨芯片架构 / 跨板型复用实证

| 测试工程 | 芯片架构与主控 | 来源与协议 | 实测结果摘要 |
| :--- | :--- | :--- | :--- |
| `examples/01_normal_stm32_board` | ARM Cortex-M3 (`STM32F103C8T6`) | 本仓公开样例 (`MIT`) | 21 器件 / 18 网络 / 14 信号脚，`14/14` 引脚 100% 覆盖，`sdcc` 编译 `PASS` |
| `examples/02_faulty_diagnostics_board` | ARM Cortex-M3 (`STM32F103C8T6`) | 本仓公开样例 (`MIT`) | 5 器件 / 7 网络；检出损坏行、`NET_CASE_MISMATCH`、`DUPLICATE_DESIGNATOR`、`PIN_COUNT_MISMATCH` 等并安全阻断（exit 1） |
| `examples/03_revision_v1_v2` | ARM Cortex-M3 (`STM32F103C8T6`) | 本仓公开样例 (`MIT`) | V1: 3 器件 / 5 网络 → V2: 4 器件 / 6 网络；过滤坐标与 ticket 噪音，检出 `PA0→PA1` 换脚、2 处 BOM 变更与 `FOOTPRINT_LCSC_MISMATCH` |
| `rev3-4layer`（四层开源大板） | **RISC-V** (`CH32V203C8T6`) | 嘉立创官方仓库 `using-easyeda-cli-to-design-pcb-with-ai` (`MIT`，独立对照) | **294 器件 / 74 网络 / 717 焊盘 0 误报**，`20/20` 引脚 100% 覆盖、`sdcc` 0 报错；`JLCEDA Pro 4.1.123` 在联网表 `407,558` chars、`336` 在线图元与高亮实测通过（见 [cli_verification.json](cli_verification.json)） |
| `pix-esp32-p4`（六层板压测） | RISC-V (`ESP32-P4`) | 立创开源平台 (`MIT`) | *后续大板压测计划（尚未实施）* |

---

## 四、适用边界与异常处理实测证据（真实 CLI 输出）

1. **孤立 `.eprj3` 索引文件（缺同目录 `sch/`）**：
   - `analyze "<temp>/OrphanDemo.eprj3"` 输出：`提示: 检测到当前 .eprj3 缺少同目录配套原理图文件，请保留完整工程文件夹后再打开。`
   - `generate "<temp>/OrphanDemo.eprj3" --out "<temp>/out_orphan"` 返回退出码 `1`，拦截分类 `INCOMPLETE_PROJECT`，不误报主控缺失，仅产出提示完整的 `report.md`。
2. **无主控 / 纯电源或转接板优雅降级**：
   - `analyze "<temp>/passive_demo"` 输出：`识别主控: 未检测到主控 MCU（已保留网表与 BOM 体检结果；如为冷门主控可通过 --mcu <位号> 手动指定）`
   - `generate "<temp>/passive_demo" --out "<temp>/out_passive"` 输出：`提示: 未检测到主控 MCU，已保留网表与 BOM 体检结果并自动跳过固件生成；如为冷门主控可通过 --mcu <位号> 手动指定。` 并生成完整连续编号的网表/BOM `report.md`。
3. **无 C 编译器 / 无嘉立创客户端离线降级**：
   - 工作台 `/api/status` 返回 `c_compiler_available: false, lceda_available: false` 并以可关闭温和提示指路 `setup_tools\一键安装_C编译器_SDCC.bat`；`check_c_syntax` 自动切换静态语法核对并返回 `ok: true, compiler_checked: false`。
4. **多模型实测存证（G5 已完成）**：已使用 `benchmarks/run_benchmark.py` 对 `examples/01_normal_stm32_board` 执行路径 A 统一真机跑分（原始 `.esch2` `77,437` chars → 紧凑拓扑 Prompt `2,784` chars，体积直降 `96.4%`），覆盖阿里云（通义千问）、月之暗面（Kimi）、智谱AI（GLM）、MiniMax（稀宇科技）、DeepSeek（深度求索）与 Google（Gemini）共 **6 家研发厂商 / 9 项已实测模型**（含 `flagship` 6 项、`economy` 3 项），全员首轮 Pass@1 `100%` 且 `sdcc` 编译 `100%` 通过；脱敏结果与轨迹见 [benchmark_report.md](../benchmarks/results/benchmark_report.md)、[benchmark_summary.json](../benchmarks/results/benchmark_summary.json) 及 `benchmarks/results/traces/*_trace.json`。
