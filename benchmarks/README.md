# 多厂商全球大模型分层横向评测指南

> **路径 A · 标准按量 API 横向评测** 仅允许使用具备相应授权的按量 API。严禁使用 Token Plan / Coding Plan、个人订阅凭据或订阅专属端点执行 `bench` 或 `run_benchmark.py` 自动化跑分。
>
> **路径 B · 编程宿主交互式验证** 在授权宿主内交互完成工程任务，单独记录宿主、样例、校验结果与限制，不并入路径 A 的厂商数、Pass@1、Token 成本或排行榜。

在指定测试工程中，已测模型生成的引脚头文件达到 100% 信号脚覆盖，自检代码通过所列宿主 C 编译器检查；仍需目标 SDK 编译、驱动集成及真实硬件验证。

仓库提供 6 套公开样例（01–03 进入 Benchmark 离线基线，04 演示 PCB 2D 渲染与排版初筛，05/06 验证跨芯片 CH32V203 与 ESP32 L4 约束及 HAL 输出保护）。样例 01 当前 V3 强门禁按量评测从原始 `.esch2` 到紧凑模型 Prompt 为 `77,437 → 3,742 chars`，缩减 `95.2%`（2026-12-12 历史基线 `2,784 chars / 96.4%` 已归档至 [results/archive_20261212_pre_v3_report.md](results/archive_20261212_pre_v3_report.md)）。CLI `--compact --json` 含元信息，须另按相同单位比较字符数或字节数。

**保护历史存证**　`benchmarks/results/` 是已发布的历史存证目录。请在仓库根目录执行下列命令，每次新实验使用独立输出目录。`--merge` 必须使用相同目标工程、相同独立输出目录，按模型 ID 合并。

## 隐私与模型数据出站

离线确定性解析默认在本地完成，仅读取指定工程，不扫描用户个人工程目录。主动开启模型功能后，任务所需的工程网表摘要、器件名、网络名、代码和诊断信息会发送至所选模型服务商。禁止向未授权模型提交商业或保密工程。导出的轨迹、报告与截图可能含工程设计信息，公开分享前须人工复核。

离线或无法核查原厂 PDF 时继续主流程，报告须显式声明「未联网核验原厂数据手册，待人工确认」。

## 命令速查

12 家厂商、17 个预设条目，部分厂商提供双档对照。`analyze --live` 需显式触发并连接活跃编辑器会话。若需在线检查，先执行该命令，`generate` 无 `--live` 参数。DeepSeek 按量调用前在本地环境设置 `DEEPSEEK_API_KEY`，不要将密钥写入仓库。

```powershell
$env:PYTHONPATH = "src"
python -m pinbridge_eda analyze examples/01_normal_stm32_board --review --json
python -m pinbridge_eda analyze examples/04_pcb_layout_demo --pcb-view-dir outputs/pcb_review --json
python -m pinbridge_eda pcb-view examples/04_pcb_layout_demo --out-dir outputs/pcb_demo --json
python -m pinbridge_eda bench --list-providers
```

---

## 1. 离线基线与压缩率检查（无需任何 API Key）

```powershell
python benchmarks/run_benchmark.py --dry-run --out-dir outputs/bench_dry_run
```

该命令将自动执行：
1. 检验 `examples/` 01–03 三套公开样例（正常生成与 `sdcc`/`gcc` 编译、异常阻断、V1→V2 噪音过滤 Diff）；
2. 统计 `.esch2` 原始文本到紧凑拓扑 Prompt 的压缩率；
3. 检查 [models_matrix.example.json](models_matrix.example.json) 中各环境变量的就绪状态，并生成 `outputs/bench_dry_run/benchmark_report.md`。

---

## 2. 运行真实模型横向对比

按您已配置的环境变量自动筛选并跑分（未设置 Key 的条目会安全跳过，**严禁将任何 Key 写入配置文件或仓库**；脚本固定使用 `stream=False` 以稳定统计 `usage` Token 消耗）：

```powershell
# 示例 1：先直连跑国内按量模型（use_proxy=false 的条目强制直连，不吃代理）
$env:DASHSCOPE_API_KEY = "<your-key>"
$env:DEEPSEEK_API_KEY = "<your-key>"
python benchmarks/run_benchmark.py --providers aliyun_qwen_flagship,aliyun_qwen_economy,deepseek_economy --out-dir outputs/bench_live

# 示例 2 在同一目录合并 Google 批次
$env:GEMINI_API_KEY = "<your-key>"
python benchmarks/run_benchmark.py --providers google_gemini_flagship,google_gemini_economy --merge --out-dir outputs/bench_live
```

若要使用独立的聚合配置或指定外部工程目录（如本地四层板），可通过 `--config` 与 `--project` 参数指定：

```powershell
python benchmarks/run_benchmark.py --config benchmarks/models_matrix.example.json --project examples/01_normal_stm32_board --out-dir outputs/bench_custom
```

---

## 3. 输出与可追溯轨迹

在 `--out-dir` 指定的目录检查以下文件。
- `benchmark_report.md`：包含「研发厂商 / 接入渠道 / 旗舰 vs 平价模型」首轮通过率（Pass@1）、门禁自修复后总通过率、信号覆盖率、C 编译器实测结果、耗时、Token 消耗及按 `vendor` 去重统计的 `passed_vendor_count`；
- `benchmark_summary.json`：完整结构化汇总数据（含 `target_project`、`passed_vendors`、`passed_vendor_count` 与相对 `trace_file` 路径）；
- `traces/<id>_trace.json`：脱敏后的全过程决策与自修复审计轨迹（保留紧凑输入、大模型首轮输出、确定性门禁拦截错误原因、重试修复结果与脱敏后编译器校验状态）。

---

## 4. 真实四层板 `rev3-4layer` 多模型实测战报（脱敏汇总）

当前 CLI 默认预设与 `models_matrix.example.json` 已升级为 `deepseek-v4.1-flash-1214`。历史评测表保留当时实际使用的模型 ID（`deepseek-v4-pro`、`deepseek-v4.1-flash`、`deepseek-v4.1-flash-1017`），历史存证不随预设更新。

- **测试工程**：嘉立创公开参考四层板 `rev3-4layer`（`prompt-badge-4layer` / `CH32V203C8T6`, LQFP-48，294 器件 / 74 网络 / 20 信号脚，独立本地参照未入仓）
- **复核环境**：`python -m pinbridge_eda verify` + 本机 `SDCC 4.5.0`（`verification_level: "compiled"`）

| 模型 ID | 档位 | 引脚覆盖率 (`board_pins.h`) | 自检代码编译 (`bringup_test.c`) | 7 件套产物与 ZIP 体积 | 专用脚保护与 HAL 桩审计 | 关键亮点与客观短板 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `qwen4-max` | 旗舰档 | `20/20` (`100%`) | `compiled` (`sdcc` 0 报错) | 7/7 完整 (`31,033 B`) | 自检全合规；驱动模板含 1 条 `sdcc` 优化器警告 | 报告与 3 项高级功能最详尽，全面覆盖 5V I²C FT 耐压、CC 5.1kΩ 与 294 器件对账；短板：驱动模板对 `BOOT0` 调用 GPIO 输入配置 |
| `kimi-k3.1-pro` | 旗舰档 | `20/20` (`100%`) | `compiled` (`sdcc` 0 报错) | 7/7 完整 (`20,449 B`) | 自检全合规；驱动 `sdcc` 0 报错 | 工程判断凝练克制，直指 5V I²C 上拉为首要复核项，并提醒 `F1` 不能替代直流电源限流；短板：驱动模板对 `BOOT0` 调用 GPIO 输入配置 |
| `glm-5.4` | 旗舰档 | `20/20` (`100%`) | `compiled` (`sdcc` 0 报错) | 7/7 完整 (`18,402 B`) | 自检全合规；驱动 `sdcc` 0 报错 | 586 行自检代码显式打印全部专用脚人工核查提示；短板：3 份报告文档篇幅偏简，`report.md` 未强调目标 SDK 编译边界，驱动模板对 `BOOT0` 做了 GPIO 配置 |
| `qwen3.8-flash` | 平价档 | `20/20` (`100%`) | `compiled` (`sdcc` 0 报错) | 7/7 完整 (`19,733 B`) | 自检全合规；驱动 `sdcc` 0 报错 | 平价模型在 3 份报告/核查/BOM 文档上详尽度媲美旗舰；短板：`board_pins.h` 为紧凑 20 行宏定义，无外设对端注释 |
| `deepseek-v4.1-flash-1017` | 平价档 | `20/20` (`100%`) | `compiled` (`sdcc` 0 报错) | 7/7 完整 (`23,622 B`) | 自检与驱动均彻底禁止对全部 8 根专用脚做 GPIO 操作 | 541 行驱动模板寄存器级细节最扎实（`HT16K33A` / `LSM6DS3` `0x6A` / 20ms 消抖）；短板：该次导出早于驱动 Prompt 宏裁剪，引用了 `PIN_KEY_GPIO_PORT` 导致模板联编报错（现已更新 Prompt 对齐 `_NUM` 宏） |

> 注：以上全部模型输出均受确定性网表门禁与 C 编译器核验，且不含任何明文密钥或本机隐私路径；模型生成内容仅供参考，通电与打样前请务必人工复核。

---

## 5. `examples/01_normal_stm32_board` 路径 A 6 家研发厂商按量跑分存证

- 已完成 6 家研发厂商（阿里云通义千问、月之暗面 Kimi、智谱 AI GLM、MiniMax、DeepSeek、Google Gemini）共 9 个已实测模型（6 旗舰 + 3 平价/轻量）在 **2026-12-25 V3 强门禁**下的统一按量跑分，紧凑 Prompt 压缩口径 `77,437 → 3,742 chars`（缩减 `95.2%`），全员首轮 `Pass@1` `100%` 且 `sdcc` 编译 `100%` 通过。
- **历史基线归档说明**：早期 2026-12-12 存证（`2,784 chars / 96.4%`）已单独归档至 [results/archive_20261212_pre_v3_report.md](results/archive_20261212_pre_v3_report.md) 以保持可追溯。
- 完整对比表、结构化汇总与脱敏轨迹见：[results/benchmark_report.md](results/benchmark_report.md)、[results/benchmark_summary.json](results/benchmark_summary.json) 与 `results/traces/*_trace.json`。
- **路径 B 编程宿主独立留证（严格分账）**：在 2026-12-25 V3 强门禁同口径下，另完成 8 款编程宿主模型的独立子目录闭卷留证，全员首轮 0 返工且通过 `sdcc` 编译；路径 A 与路径 B 双轨合计覆盖 11 家主流研发厂商，但严格分账，绝不将路径 B 并入路径 A 的厂商数、Pass@1、Token 成本或排行榜（完整明细见 [README.md 路径 B 实测表](../README.md#路径-b2026-12-25-v3-强门禁同口径多宿主闭卷实测表独立记账不计入路径-a)）。
