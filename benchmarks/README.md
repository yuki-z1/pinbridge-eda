# 多厂商全球大模型分层横向评测指南

`PinBridge-EDA` 评估的核心标准是：**不止依赖最昂贵的顶级模型，而是让高性价比/轻量国产模型在「本地网表拓扑剪枝 + 确定性裁判门禁自修复 + C 编译器核验」闭环下同样稳定产出 100% 准确可用的嵌入式代码。**

---

## 1. 离线基线与压缩率检查（无需任何 API Key）

```powershell
python benchmarks/run_benchmark.py --dry-run
```

该命令将自动执行：
1. 检验 `examples/` 全部 3 套公开样例（正常生成与 `sdcc`/`gcc` 编译、异常阻断、V1→V2 噪音过滤 Diff）；
2. 统计 `.esch2` 原始文本到紧凑拓扑 Prompt 的压缩率；
3. 检查 [models_matrix.example.json](models_matrix.example.json) 中各环境变量的就绪状态，并生成 `benchmarks/results/benchmark_report.md`。

---

## 2. 运行真实模型横向对比

按您已配置的环境变量自动筛选并跑分（未设置 Key 的条目会安全跳过，**严禁将任何 Key 写入配置文件或仓库**）：

```powershell
# 示例：设置您要实测的模型环境变量后直接开跑
$env:DASHSCOPE_API_KEY = "<your-key>"
$env:ARK_API_KEY = "<your-key>"
python benchmarks/run_benchmark.py --providers aliyun_qwen_flagship,aliyun_qwen_economy,bytedance_doubao_flagship
```

如果使用统一的 OpenAI 兼容聚合网关测试多个厂商模型，可通过覆盖参数一次性批量执行：

```powershell
python benchmarks/run_benchmark.py `
  --base-url-override https://dashscope.aliyuncs.com/compatible-mode/v1 `
  --api-key-env-override DASHSCOPE_API_KEY `
  --providers aliyun_qwen_flagship,aliyun_qwen_economy,deepseek_economy,moonshot_kimi_flagship,zhipu_glm_flagship
```

---

## 3. 输出与可追溯轨迹

跑分完成后将在 `benchmarks/results/` 下生成：
- `benchmark_report.md`：包含「旗舰模型 vs 平价/轻量模型」的首轮通过率（Pass@1）、门禁自修复后总通过率、信号覆盖率、C 编译器实测结果、耗时与 Token 消耗对比表；
- `benchmark_summary.json`：完整结构化汇总数据；
- `traces/<id>_trace.json`：脱敏后的全过程决策与自修复审计轨迹（保留紧凑输入、大模型首轮输出、确定性门禁拦截错误原因、重试修复结果与编译器校验状态）。

---

## 4. 真实四层板 `rev3-4layer` 多模型实测战报（脱敏汇总）

- **测试工程**：嘉立创官方开源四层板 `rev3-4layer`（`prompt-badge-4layer` / `CH32V203C8T6`, LQFP-48，294 器件 / 74 网络 / 20 信号脚，独立本地参照未入仓）
- **复核环境**：`python -m pinbridge_eda verify` + 本机 `SDCC 4.5.0`（`verification_level: "compiled"`）

| 模型 ID | 档位 | 引脚覆盖率 (`board_pins.h`) | 自检代码编译 (`bringup_test.c`) | 7 件套产物与 ZIP 体积 | 专用脚保护与 HAL 桩审计 | 关键亮点与客观短板 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `qwen4-max` | 旗舰档 | `20/20` (`100%`) | `compiled` (`sdcc` 0 报错) | 7/7 完整 (`31,033 B`) | 自检全合规；驱动模板含 1 条 `sdcc` 优化器警告 | 报告与 3 项高级功能最详尽，全面覆盖 5V I²C FT 耐压、CC 5.1kΩ 与 294 器件对账；短板：驱动模板对 `BOOT0` 调用 GPIO 输入配置 |
| `kimi-k3.1-pro` | 旗舰档 | `20/20` (`100%`) | `compiled` (`sdcc` 0 报错) | 7/7 完整 (`20,449 B`) | 自检全合规；驱动 `sdcc` 0 报错 | 工程判断凝练克制，直指 5V I²C 上拉为首要复核项，并提醒 `F1` 不能替代直流电源限流；短板：驱动模板对 `BOOT0` 调用 GPIO 输入配置 |
| `glm-5.4` | 旗舰档 | `20/20` (`100%`) | `compiled` (`sdcc` 0 报错) | 7/7 完整 (`18,402 B`) | 自检全合规；驱动 `sdcc` 0 报错 | 586 行自检代码显式打印全部专用脚人工核查提示；短板：3 份报告文档篇幅偏简，`report.md` 未强调目标 SDK 编译边界，驱动模板对 `BOOT0` 做了 GPIO 配置 |
| `qwen3.8-flash` | 平价档 | `20/20` (`100%`) | `compiled` (`sdcc` 0 报错) | 7/7 完整 (`19,733 B`) | 自检全合规；驱动 `sdcc` 0 报错 | 平价模型在 3 份报告/核查/BOM 文档上详尽度媲美旗舰；短板：`board_pins.h` 为紧凑 20 行宏定义，无外设对端注释 |
| `deepseek-v4.1-flash-1017` | 平价档 | `20/20` (`100%`) | `compiled` (`sdcc` 0 报错) | 7/7 完整 (`23,622 B`) | 自检与驱动均彻底禁止对全部 8 根专用脚做 GPIO 操作 | 541 行驱动模板寄存器级细节最扎实（`HT16K33A` / `LSM6DS3` `0x6A` / 20ms 消抖）；短板：该次导出早于驱动 Prompt 宏裁剪，引用了 `PIN_KEY_GPIO_PORT` 导致模板联编报错（现已更新 Prompt 对齐 `_NUM` 宏） |

> 注：以上全部模型输出均受确定性网表门禁与 C 编译器核验，且不含任何明文密钥或本机隐私路径；模型生成内容仅供参考，通电与打样前请务必人工复核。
