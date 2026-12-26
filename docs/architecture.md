# PinBridge-EDA 系统分层架构说明

> 以 `969859f` 为代码基线。离线分析和固件草稿生成可独立运行，编辑器联动与模型调用按需开启。

## 1. 设计原则

- **确定性真值优先，LLM 负责语义推理**：所有器件清单、引脚编号、网络连通性、电气规则结果均由 `.eprj3`/`.epro2` 源码解析器与 `lceda-pro` 原生 API 确定性提供；大模型只负责外设角色归类、极性解释、固件代码生成与改版风险总结，不让模型凭空猜测硬件连接。
- **可校验闭环**：大模型输出的每一条引脚映射与代码宏定义，必须经过“网表一致性校验门禁”反向核对（确认主控引脚存在、网络名称一致、无重复冲突、GPIO 派生宏成套且位宽安全），不通过则自动修正或阻断告警。
- **低 Token 消耗与多模型兼容**：将冗余坐标与图元噪音在本地拓扑提取层全部剪枝，仅向 LLM 发送精简结构化网表摘要，降低 API 消耗；当前预设支持 12 家提供方 ID（示例评测矩阵 17 项），统一通过 OpenAI 兼容或 Anthropic 协议调用。

## 2. 分层架构图

```text
+-------------------------------------------------------------------+
| 5. 交互与交付层                                                   |
|    - 独立 CLI Agent（pinbridge: probe / pcb-view / analyze /      |
|      generate / verify / diff / highlight / bench / web / mcp）   |
|    - 零依赖本地网页工作台（src/pinbridge_eda/web/）               |
|    - 标准 Agent Skill（skills/pinbridge-eda/SKILL.md）            |
+-------------------------------------------------------------------+
                                  │
                                  ▼
+-------------------------------------------------------------------+
| 4. AI 推理、固件生成与门禁验证层                                  |
|    - llm_client.py：多厂商适配、视觉能力判定与带错自修复闭环      |
|    - firmware_gen.py & hal_adapters.py：board_pins.h / bringup    |
|      / 五套 HAL 适配 / 7 行分项验证矩阵 / 人话 DRC               |
|    - verifier.py：@pinbridge 覆盖、GPIO 三元组、C 编译与约束门禁  |
|    - l4_pin_constraints.py：L4 确定性硬件引脚约束初筛             |
|    - pin_overrides.py：工程外五元组引脚确认持久化                 |
+-------------------------------------------------------------------+
          ▲                                         │
          │ 精简网表拓扑 + 体检报告                 ▼
+-------------------------------------------------------------------+
| 3. 确定性硬件拓扑、PCB 几何与 Diff 引擎                           |
|    - topology_engine.py 兼容门面与 topology/ 六个实现模块         |
|    - pcb_layout.py：mil 几何解析、SAT 碰撞初筛与 2D SVG 渲染      |
|    - diff_engine.py：语义 Diff、换封装忘改 C 码与 .patch 生成     |
+-------------------------------------------------------------------+
          ▲                                         │ 高亮/检查指令
          │                                         ▼
+----------------------------------+  +-----------------------------+
| 1. .eprj3 / .epro2 容器解析层    |  | 2. lceda-pro CLI 桥接层     |
|    - epro2_loader.py：安全解包   |  |    - cli_probe.py /         |
|    - eprj3_parser.py：DOCHEAD、  |  |      eda_bridge.py          |
|      ticket 合并、多板与损坏容错 |  |    - SCH_Netlist / SCH_Drc  |
|                                  |  |    - SCH/PCB_SelectControl  |
+----------------------------------+  +-----------------------------+
```

## 3. 核心数据流（单工程分析流程）

1. **工程扫描**：读取目标 `.eprj3` 文件夹，通过 `eprj3_parser.py` 按 `DOCHEAD` 隔离内嵌库与主文档，解析模板属性、图框过滤、导线 `NET` 属性与全局电源端口（已在官方四层板 `rev3-4layer` 验证：0 告警准确识别 294 个真实器件与 74 个唯一导线网络）。
2. **会话联调（可选/推荐）**：调用 `lceda-pro open` 打开工程获取 `sessionId`，执行 `SCH_Drc.check()` 与 `SCH_Netlist.getNetlist()`，拿到编辑器权威网表与 DRC 问题列表。
3. **拓扑压缩**：把动辄数万行的 `.esch2` 数据压缩为几十行的“主控-引脚-外设连接摘要 JSON”。
4. **固件生成**：使用本地模板或按需调用模型生成 `board_pins.h`、最小自检固件与人话解读报告，并经过确定性一致性断言。
5. **编辑器联动验收（可选）**：将异常器件或关注外设的 `primitiveId` 传给 `SCH_SelectControl.doSelectPrimitives()` / `doCrossProbeSelect()`，在嘉立创EDA 画布中实时高亮定位。

## 4. 拓扑兼容门面与六个实现模块

[`topology_engine.py`](../src/pinbridge_eda/topology_engine.py) 保留原有导入路径和 `main()` 入口。它显式重新导出 `analyze_project`、历史辅助函数、正则和常量，调用方无需更改导入。具体实现位于 [`topology/`](../src/pinbridge_eda/topology/)。

| 模块 | 职责 |
| --- | --- |
| `netlist_builder.py` | 变换引脚坐标，按几何连接恢复单页网表，跨页合并网络别名和器件引脚 |
| `signal_rules.py` | 识别网络名称、供电轨、引脚复用与信号角色 |
| `mcu_classifier.py` | 为主控候选评分，提取主控引脚映射 |
| `polarity_analyzer.py` | 沿网表追踪外设与无源器件的端接关系，推断有效电平和驱动方式 |
| `diagnostics_rules.py` | 检查原理图连接、封装脚数、物料完整性与电气风险 |
| `project_analysis.py` | 由 `analyze_project` 汇总拓扑、诊断、PCB 网表一致性、布局预览与通电前审查 |

## 5. GitHub Pages 静态展台

1. 在仓库根目录运行 `python scripts/build_pages_demo.py`。[构建脚本](../scripts/build_pages_demo.py) 从 `src/` 导入本地模块，在临时目录生成样例 01 的固件和样例 02 的阻断报告，计算样例 03 的 Diff，渲染样例 04 的整板与局部 SVG。
2. 构建时读取脱敏的评测和硬件记录，分开展示路径 A、路径 B 与各板验证等级。样例的 C 检查只展示公共静态结果，避免宿主编译器差异影响页面。写入前检查私有路径和凭据特征。
3. [`site/index.html`](../site/index.html) 内联 CSS、JavaScript 和 SVG。标签切换、局部图查看与复制均在浏览器内完成，无外部 CDN 或运行时 API 请求。页面只展示构建快照，不能分析访客工程。
4. [CI](../.github/workflows/ci.yml) 使用 `--output`（等价于 `--output-dir`）指定临时目录，将新生成的 `index.html` 与仓库文件逐字节比较。样例或构建逻辑改变时需同步重建。CI 不负责发布。

编译、链接与实板验证的适用范围见[已知限制](KNOWN_LIMITATIONS.md)。
