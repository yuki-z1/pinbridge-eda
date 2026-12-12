# PinBridge-EDA 多厂商全球大模型横向评测报告

> 生成时间（UTC）：2026-12-12T10:55:42.337777+00:00 ｜ 模式：`live（真实模型推理）` ｜ 评测工程：`NormalStm32Board`
> 合规说明：本跑分脚本仅支持标准按量 API Key，系统会自动拦截 Token Plan / Coding Plan（含 `sk-sp-` 密钥与订阅专属端点），严禁将个人编程订阅用于自动化批量压测。

## 1. 公开测试样例基线与本地拓扑压缩率

- **原始原理图 `.esch2` 字符数（`01_normal_stm32_board`）**：`77437` chars
- **本地剪枝后发送给大模型的紧凑拓扑 Prompt**：`2784` chars（体积直降 **`96.4%`**）
- **样例一（正常 STM32 板）**：`PASS`（信号覆盖 `100.0%`, compiler=`sdcc`）
- **样例二（异常故障板阻断）**：`PASS`
- **样例三（V1→V2 噪音过滤 Diff）**：`PASS`

## 2. 旗舰模型 vs 平价/轻量模型横向对比表

| 研发厂商 | 接入渠道 | 模型 | 层级 | 状态 | 首轮通过 (Pass@1) | 门禁自修复后通过 | 信号覆盖 | C 编译核验 | 总耗时 (ms) | 总 Token |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 阿里云（通义千问） | 阿里云百炼（官方按量） | `qwen4-max` | `flagship` | 已实测 | ✅ | ✅ | 100.0% | ✅ (sdcc) | 12597.5 | 2253 |
| 阿里云（通义千问） | 阿里云百炼（官方按量） | `qwen3.8-flash` | `economy` | 已实测 | ✅ | ✅ | 100.0% | ✅ (sdcc) | 9579.3 | 2164 |
| 月之暗面（Kimi） | 阿里云百炼（按量托管） | `kimi-k3` | `flagship` | 已实测 | ✅ | ✅ | 100.0% | ✅ (sdcc) | 29007.2 | 2758 |
| 智谱AI（GLM） | 阿里云百炼（按量托管） | `glm-5.4` | `flagship` | 已实测 | ✅ | ✅ | 100.0% | ✅ (sdcc) | 39283.4 | 3356 |
| MiniMax（稀宇科技） | 阿里云百炼（按量托管） | `MiniMax-M2.5` | `flagship` | 已实测 | ✅ | ✅ | 100.0% | ✅ (sdcc) | 46112.3 | 4298 |
| MiniMax（稀宇科技） | 阿里云百炼（按量托管） | `MiniMax/MiniMax-M3.1-Flash` | `economy` | HTTP 400 请求失败: {"error":{"message":"The product is not activated, please confirm that you have activated products and try again after activation.","type":"invalid_request_error","param":null,"code":"invalid_parameter_error"},"request_id":"29259fb9-0f18-9128-a455-fbbf3d3f33a6"} | - | - | - | - | - | - |
| DeepSeek（深度求索） | 阿里云百炼（按量托管） | `deepseek-v4-pro` | `flagship` | 已实测 | ✅ | ✅ | 100.0% | ✅ (sdcc) | 32192.2 | 2125 |
| DeepSeek（深度求索） | 阿里云百炼（按量托管） | `deepseek-v4.1-flash` | `economy` | 已实测 | ✅ | ✅ | 100.0% | ✅ (sdcc) | 5156.2 | 1908 |
| Google（Gemini） | Google 官方按量 (OpenAI 兼容) | `gemini-4-carbon` | `flagship` | 已实测 | ✅ | ✅ | 100.0% | ✅ (sdcc) | 14206.9 | 3066 |
| Google（Gemini） | Google 官方按量 (OpenAI 兼容) | `gemini-3.8-flash` | `economy` | 已实测 | ✅ | ✅ | 100.0% | ✅ (sdcc) | 10149.4 | 3012 |

## 3. G5 多厂商通过率汇总（旗舰 vs 平价模型）

- **已全量通过厂商数**：`6` 家（G5 目标 ≥ 6 家） ｜ 通过厂商：阿里云（通义千问）、月之暗面（Kimi）、智谱AI（GLM）、MiniMax（稀宇科技）、DeepSeek（深度求索）、Google（Gemini）
- **`flagship` 层级**：已实测 `6` 项 ｜ 首轮通过 `6` ｜ 门禁自修复后总通过 `6` ｜ C 编译通过 `6`
- **`economy` 层级**：已实测 `3` 项 ｜ 首轮通过 `3` ｜ 门禁自修复后总通过 `3` ｜ C 编译通过 `3`
