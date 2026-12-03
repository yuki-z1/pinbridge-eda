# PinBridge-EDA

#嘉立创EDA AI生态热身赛

> 官方公开仓库：<https://github.com/yuki-z1/pinbridge-eda>

面向 **嘉立创EDA专业版（`.eprj3` 工程格式 + `lceda-pro` CLI / 扩展 API）** 的嵌入式软硬件协同 AI Agent：从真实原理图网表自动提取主控 MCU 与外设拓扑，一键生成防抄错的引脚头文件（`board_pins.h`）、板级硬件自检代码（Bring-up Test）、改版语义 Diff 固件补丁，并在嘉立创EDA 编辑器画布中实时联动高亮定位对应器件。

## 解决的核心痛点

1. **手抄引脚极易出错**：对照原理图手动编写宏定义、查 LED 驱动极性、核对 I2C/SPI/UART 复用关系耗时且极易抄错。
2. **缺乏一键上电自检**：硬件焊好后缺少与当前原理图严格一致的最小板级验证代码（点灯、按键、串口、I2C 扫描）。
3. **改版后软硬件脱节**：原理图换了引脚或上下拉极性后，固件代码里的旧宏定义难以及时发现和同步更新。

## 核心特性（规划与实现）

- **`.eprj3` 最终一致性纯文本解析器**：严格遵循 V3 日志文档规范（`{"type","id","ticket"}||{...}|`、按 `ticket` 取最新、`||""` 与 `DELETE_DOC` 删除处理、损坏行安全容错）。
- **`lceda-pro` CLI 实时桥接**：通过 `lceda-pro open / invoke --ext-uuid eda` 调用 `SCH_Netlist.getNetlist()`、`SCH_PrimitiveComponent`、`SCH_Drc.check()` 与 `SCH_SelectControl` / `PCB_SelectControl` 交叉高亮。
- **确定性拓扑核验门禁**：生成的每一条引脚映射均对照真实网表做客观一致性校验，绝不允许模型凭空捏造不存在的引脚。
- **多模型统一评测**：基于 OpenAI 兼容协议接入并横向对比 **通义千问（Qwen 3.8 Max）、Kimi（K2.6）、DeepSeek、GLM** 四家模型在相同测试集上的实测表现。
- **双形态交付**：同时提供命令行工具与标准 `Agent Skill`（[SKILL.md](skills/pinbridge-eda/SKILL.md)），便于社区开发者直接复用。

## 目录结构

```text
pinbridge-eda/
├── docs/
│   ├── cli_verification.json  # 脱敏 CLI 与实时会话 invoke 验证存证
│   ├── proposal.md            # 官网报名立项申报完整文案
│   ├── acceptance_matrix.md   # 目标验收表（正常/异常/改版用例）
│   └── architecture.md        # 系统分层架构说明
├── skills/
│   └── pinbridge-eda/
│       └── SKILL.md           # Agent Skill 描述文件初稿
├── src/
│   └── pinbridge_eda/
│       ├── __init__.py
│       ├── cli_probe.py       # 本机 lceda-pro CLI 环境与 API 探测
│       ├── eda_bridge.py      # lceda-pro 会话、网表、DRC 与高亮桥接
│       ├── eprj3_parser.py    # .eprj3 多文档容器最终一致性解析器
│       ├── firmware_gen.py    # board_pins.h / 自检代码生成与人话 DRC
│       ├── llm_client.py      # 零依赖 OpenAI 兼容多厂商模型客户端
│       ├── topology_engine.py # 确定性网表拓扑恢复与假连接体检引擎
│       └── verifier.py        # 零幻觉校验门禁与 C 编译器语法检查
├── tests/
│   ├── fixtures/              # 干净的合成 .eprj3 测试工程样例
│   ├── test_eda_bridge.py     # CLI 会话桥接单元测试
│   ├── test_eprj3_parser.py   # 正常与异常场景单元测试
│   ├── test_firmware_gen_and_verifier.py # 固件生成、门禁与模型自修复单元测试
│   └── test_topology_engine.py # 网表拓扑、MCU 识别与假连接单元测试
├── .gitignore
├── pyproject.toml
└── README.md
```

## 快速试跑（当前前置阶段）

> 前置条件：Python >= 3.10，本机已安装嘉立创EDA专业版（`v4.1.60+`，内置 `lceda-pro` CLI）。

### 1. 探测本机 `lceda-pro` CLI 与 API 元数据

```powershell
$env:PYTHONPATH = "src"
python -m pinbridge_eda.cli_probe
```

### 2. 运行 `.eprj3` 解析器单元测试

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

## 当前阶段进度

- [x] 项目骨架、目录结构与隐私合规忽略规则
- [x] 报名立项申报材料（[proposal.md](docs/proposal.md)）与《目标验收表》（[acceptance_matrix.md](docs/acceptance_matrix.md)）
- [x] `lceda-pro` CLI 环境探测器（`cli_probe.py`）与实时会话桥接层（`eda_bridge.py`）
- [x] `JLCEDA Pro 4.1.78` 真实会话 `invoke --ext-uuid eda` 实测验证（[cli_verification.json](docs/cli_verification.json)）
- [x] `.eprj3` 最终一致性日志解析器与确定性网表拓扑/假连接体检引擎（已在官方四层板 `rev3-4layer` 实测还原 `CH32V203C8T6` 全引脚拓扑与 0 误报）
- [x] 引脚头文件 `board_pins.h`、Bring-up 自检代码生成、人话 DRC 与零幻觉校验门禁（15 项单元测试全绿，官方四层板实测信号引脚覆盖率 `100%` 且通过 `sdcc 4.5.0` 编译检查）
- [x] 零外部依赖多厂商 OpenAI 兼容客户端与门禁纠错自修复闭环（`llm_client.py`）
- [ ] 编辑器实时高亮定位与改版 Diff 补丁生成器
- [ ] 多厂商全球大模型（≥ 6 家，冲刺 10 家）实测对比报告与演示视频
