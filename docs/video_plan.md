# PinBridge-EDA 演示视频脚本与实拍规划

> 目标片长：**3 分 30 秒 – 4 分钟** ｜ 分辨率：**1920×1080（30 fps）** ｜ 发布渠道：B 站 / 立创社区试用帖（发布时 `@嘉立创EDA` 官方账号获取官方转发推荐）。

---

## 1. 实拍硬规则（真实优先）

1. **真实界面与终端**：影片中的所有终端命令、返回 JSON、嘉立创EDA 专业版原理图窗口、`SCH_Drc` 检查结果、`doCrossProbeSelect` 高亮定位以及 `sdcc` 编译输出，全部使用真实运行画面与实测日志，不拼接虚假效果。
2. **隐私与会话隔离**：只打开 `examples/` 或独立复制的英文路径测试副本，**绝不录制用户个人本地工程目录与任何 API Key**。
3. **直观字幕**：屏幕上方/下方用简短双行字幕说明当前正在调用的工具（如 `pinbridge analyze`、`lceda-pro invoke --ext-uuid eda`、`SCH_SelectControl.doCrossProbeSelect`），让零硬件背景和资深工程师都能 3 秒看懂。

---

## 2. 分镜时间轴（约 3 分 45 秒）

| 时段 | 时长 | 段落定位 | 画面内容与实操动作 | 口播/字幕核心话术 |
| :--- | :--- | :--- | :--- | :--- |
| **0:00 - 0:25** | 25s | **痛点钩子** | 左半屏：密密麻麻的四层板 `rev3-4layer` 原理图；右半屏：手写 `board_pins.h` 写错引脚 + 写错 `VCC_3V3/Vcc_3V3` 导致虚焊断路的报错特写。 | “AI 或人画完原理图不等于真能直接用！今天介绍 **PinBridge-EDA**——和 AI 画板互补的硬件验收体检 + 软硬件引脚桥梁。” |
| **0:25 - 0:50** | 25s | **CLI 连通与环境体检** | 终端运行 `pinbridge probe`，展示 `JLCEDA Pro` 连接 `connected: true`、`bridgeVersion` 与扩展 API 元数据。 | “原生直连嘉立创EDA 客户端 `lceda-pro` CLI 无头/交互桥接，不依赖过时的浏览器插件。” |
| **0:50 - 1:35** | 45s | **样例一 + 官方四层板实测** | 终端依次跑 `pinbridge analyze examples/01_normal_stm32_board` 和 `pinbridge generate ... --out ...`，展示 `report.md` 里的 **嘉立创 Basic/Extended Part SMT 贴片友好度摘要**、`100%` 引脚网表核对及本机 **`sdcc` 编译 0 报错通过**；顺带展示官方 294 器件四层板解析。 | “本地拓扑引擎把几万行 `.esch2` 剪枝压缩 70%+ 后交给大模型，自带裁判门禁逐脚核对 + `sdcc` 真机编译，平价模型也能 100% 跑通。” |
| **1:35 - 2:20** | 45s | **样例二故障拦截 + 画布高亮** | 运行 `pinbridge generate examples/02_faulty_diagnostics_board --out ...`，展示被安全门禁直接阻断（退出码 1）；切换到运行中的嘉立创EDA 窗口，运行 `pinbridge highlight` 展示画布瞬间高亮定位对应器件并居中。 | “遇到 `VCC_3V3` vs `Vcc_3V3` 假连接、位号冲突或损坏日志行时，拒绝瞎编头文件，翻译成人话提示并在嘉立创画布上直接亮灯定位。” |
| **2:20 - 3:00** | 40s | **样例三改版语义 Diff** | 运行 `pinbridge diff examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --out ...` 与 `--highlight`，终端打印彻底过滤 `+240` 坐标移动噪音、精准产出 `board_pins.patch`（`PA0 -> PA1`）与改版高亮。 | “原理图挪位置不算改，真换了 GPIO 引脚直接出 `Unified Diff` 补丁，软硬件再也不脱节。” |
| **3:00 - 3:45** | 45s | **多模型横评 + 开源引导** | 运行 `python benchmarks/run_benchmark.py`，展示「旗舰模型 vs 平价国产模型」对比表、自修复 `trace.json` 与 GitHub 开源地址 / `SKILL.md` 使用方式。 | “已实测多厂商旗舰与平价模型对比并开源完整工程与 `Agent Skill`，欢迎下载试用和 Star 反馈！” |

---

## 3. 录制前检查清单

- [ ] 本机已手动覆盖安装官网最新稳定版 `JLCEDA Pro`，并重跑通过 `pinbridge probe --json`。
- [ ] 终端字号调大至 `14pt+`，关闭多余桌面通知与隐私人名/文件夹窗口。
- [ ] 已完成多厂商真实 API 横向跑分并生成最新 `benchmarks/results/benchmark_report.md`。
- [ ] 发布 B 站与立创社区试用帖时附上 GitHub 仓库链接，并在简介与动态中 **`@嘉立创EDA`**。
