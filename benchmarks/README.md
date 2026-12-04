# 多厂商全球大模型分层横向评测指南

`PinBridge-EDA` 评估的核心标准是：**不止依赖最昂贵的顶级模型，而是让高性价比/轻量国产模型在「本地网表拓扑剪枝 + 零幻觉裁判自修复 + C 编译器核验」闭环下同样稳定产出 100% 准确可用的嵌入式代码。**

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
- `traces/<id>_trace.json`：脱敏后的全过程决策与自修复审计轨迹（保留紧凑输入、大模型首轮输出、零幻觉裁判拦截错误原因、重试修复结果与编译器校验状态）。
