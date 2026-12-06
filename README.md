# PinBridge-EDA

#嘉立创EDA AI生态热身赛

> 官方公开仓库：<https://github.com/yuki-z1/pinbridge-eda>

面向 **嘉立创EDA专业版（`.eprj3` 工程格式 + `lceda-pro` CLI / 扩展 API）** 的嵌入式软硬件协同 AI Agent —— 与“AI 从零画板工具”深度互补的**「硬件验收体检 + 软硬件零幻觉引脚桥梁」**，专治 AI/人工画完原理图后“不敢直接用、手抄引脚易错、改版后固件脱节”三大痛点：从真实原理图网表自动提取主控 MCU 与外设拓扑，一键生成防抄错引脚头文件（`board_pins.h`）、板级硬件自检代码（Bring-up Test）、嘉立创 SMT 基础/扩展库 BOM 友好度体检与改版语义 Diff 补丁，并在嘉立创EDA 编辑器画布中实时联动高亮定位对应器件。

## 解决的核心痛点

1. **手抄引脚极易出错**：对照原理图手动编写宏定义、查 LED 驱动极性、核对 I2C/SPI/UART 复用关系耗时且极易抄错。
2. **缺乏一键上电自检**：硬件焊好后缺少与当前原理图严格一致的最小板级验证代码（点灯、按键、串口、I2C/SPI 探测）。
3. **改版后软硬件脱节**：原理图换了引脚、封装或上下拉极性后，固件代码里的旧宏定义难以及时发现和同步更新。

## 核心特性

- **`.eprj3` 最终一致性纯文本解析器**：严格遵循 V3/V4 日志文档规范（按 `DOCHEAD` 隔离内嵌库与主文档、按最高 `ticket` 合并、`||""` 与 `DELETE_DOC` 删除处理、模板 `={Key}` 求值、损坏行安全容错）。
- **`lceda-pro` CLI 实时桥接**：通过 `lceda-pro open / invoke --ext-uuid eda` 调用 `SCH_ManufactureData.getNetlistFile` / `SCH_Netlist.getNetlist`、`SCH_PrimitiveComponent`、`SCH_Drc.check` 与 `SCH_SelectControl.doCrossProbeSelect` / `doSelectPrimitives` 画布高亮缩放定位。
- **确定性拓扑核验与零幻觉门禁**：存在解析告警或 `error` 级假连接/重复位号时主动阻断生成；生成的每一条引脚映射均对照真实网表做逐行 `@pinbridge` 一致性校验，并调用本机 C 编译器（`gcc`/`clang`/`sdcc`）执行编译核验，输出完整 `llm_trace.json` 纠错轨迹。
- **平价模型与旗舰模型同等高水准**：本地网表剪枝使提示词体积大幅压缩，结合“裁判拦截 + 自动自修复”闭环，让高性价比/轻量国产模型也能稳定达到 100% 零幻觉通过率，避免画板/写码场景下“只靠昂贵顶配模型才能跑通”的门槛。
- **嘉立创 BOM / SMT 贴片友好度体检**：自动统计立创基础库（`Basic Part`）与扩展库（`Extended Part`）占比，识别缺封装/缺 C 码器件并提示替换基础库降低贴片换料费用。
- **改版语义 Diff 引擎（`diff_engine.py`）**：彻底过滤器件/导线坐标移动、匿名网络编号抖动与 `ticket` 递增噪音，精准检出主控换脚、器件 BOM 增删改，输出标准 Unified Diff 补丁与画布联动高亮目标清单。
- **统一总入口 CLI（`pinbridge`）、`Agent Skill` 与零依赖本地网页工作台**：支持 `probe / analyze / generate / verify / diff / highlight / bench / web` 8 大子命令（全部支持 `--json`），提供离线双击可用的纯标准库本地工作台（`start_workbench.bat` / `pinbridge web`）、输入防呆与分级报错（孤立 `.eprj3` 真实文件清单、子目录自动向上定位、`--mcu` 手动指定、缺 PCB 跳过板图检查），内置 3 套公开可复现 `.eprj3` 样例（`examples/`）、分层跑分脚本（`benchmarks/`）与 11 家全球模型厂商兼容模板（含 `MiniMax M4`）。

## 目录结构

```text
pinbridge-eda/
├── benchmarks/
│   ├── README.md                  # 多厂商分层横向评测说明
│   ├── models_matrix.example.json # 11 家厂商（旗舰/平价对照）模板矩阵
│   └── run_benchmark.py           # 分层跑分脚本（压缩率/Pass@1/自修复/trace.json）
├── docs/
│   ├── cli_verification.json      # 脱敏 CLI、在线网表/DRC 与画布高亮实测存证
│   ├── proposal.md                # 项目立项方案与技术规划
│   ├── acceptance_matrix.md       # 目标验收表（G1-G5）
│   ├── architecture.md            # 系统分层架构说明
│   └── video_plan.md              # 演示视频分镜与实拍脚本
├── examples/
│   ├── README.md                  # 3 套公开测试样例一键复现指南
│   ├── 01_normal_stm32_board/     # 样例一：正常 STM32F103 多外设板
│   ├── 02_faulty_diagnostics_board/ # 样例二：含假连接/冲突/损坏行的故障板
│   └── 03_revision_v1_v2/         # 样例三：V1->V2 噪音过滤与改版 Diff 工程
├── skills/
│   └── pinbridge-eda/
│       └── SKILL.md           # Agent Skill 描述文件
├── src/
│   └── pinbridge_eda/
│       ├── __init__.py
│       ├── __main__.py        # python -m pinbridge_eda 入口
│       ├── cli.py             # 统一总入口 CLI（probe/analyze/generate/verify/diff/highlight/bench/web）
│       ├── cli_probe.py       # 本机 lceda-pro CLI 环境与 API 探测
│       ├── diff_engine.py     # 改版语义 Diff 引擎与 Unified Diff 补丁生成
│       ├── eda_bridge.py      # lceda-pro 会话、在线网表、DRC 与画布高亮桥接
│       ├── eprj3_parser.py    # .eprj3 多文档容器最终一致性解析器（含孤立索引防呆）
│       ├── firmware_gen.py    # board_pins.h / 自检代码生成、分级门禁与人话 DRC
│       ├── llm_client.py      # 零依赖多厂商模型客户端（OpenAI/Anthropic 与 sk-sp- 错配拦截）
│       ├── topology_engine.py # 确定性网表拓扑恢复、坐标提取与假连接体检引擎
│       ├── verifier.py        # 零幻觉校验门禁与 C 编译器语法检查
│       └── web/               # 零第三方依赖本地网页工作台（http.server 纯 JSON + 静态前端解耦）
├── tests/
│   └── test_cli.py            # 统一 CLI 6 个子命令单元测试
│   ├── test_diff_engine.py    # 噪音过滤、信号换脚与补丁生成单元测试
│   ├── test_eda_bridge.py     # CLI 会话桥接单元测试
│   ├── test_eprj3_parser.py   # 正常与异常场景单元测试
│   ├── test_examples_and_benchmark.py # 3 套公开样例与分层跑分脚本测试
│   ├── test_firmware_gen_and_verifier.py # 固件生成、门禁与模型自修复单元测试
│   └── test_topology_engine.py # 网表拓扑、MCU 识别与假连接单元测试
├── .gitignore
├── LICENSE                    # MIT 开源协议
├── pyproject.toml
└── README.md
```

## 快速上手

> 前置条件：Python >= 3.10（零第三方依赖），本机已安装嘉立创EDA专业版（`v4.1.60+`，内置 `lceda-pro` CLI）。

### 1. 安装与运行方式

- **方式 A（推荐，开发模式安装后直接使用 `pinbridge` 命令）**：
  ```powershell
  pip install -e .
  pinbridge probe
  ```
- **方式 B（免安装，通过模块方式直接运行）**：
  ```powershell
  $env:PYTHONPATH = "src"
  python -m pinbridge_eda probe
  ```

### 2. 运行全量单元测试

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

### 3. 常用核心命令（支持 `pinbridge` 或 `python -m pinbridge_eda`）

```powershell
$env:PYTHONPATH = "src"

# 1) 探测本机 lceda-pro CLI 与 API 环境
python -m pinbridge_eda probe

# 2) 解析 .eprj3 工程并执行假连接体检（支持 --project 别名、--mcu 手动指定主控、--live 在线兜底）
python -m pinbridge_eda analyze <project_dir> --mcu U1
python -m pinbridge_eda analyze --project <project_dir> --live

# 3) 生成 board_pins.h、bringup_test.c 与含 SMT 摘要的 report.md（可选 --provider 启用 LLM 自修复闭环）
python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/ex01_normal --mcu U1
python -m pinbridge_eda generate examples/01_normal_stm32_board --out outputs/ex01_llm --provider deepseek

# 3.1) 外部编程宿主编写固件后，一键过零幻觉与 C 编译校验
python -m pinbridge_eda verify <project_dir> --header outputs/ex01_normal/board_pins.h --source outputs/ex01_normal/bringup_test.c

# 4) 对比 V1/V2 工程改版语义差异，输出补丁并在编辑器中联动高亮
python -m pinbridge_eda diff examples/03_revision_v1_v2/v1 examples/03_revision_v1_v2/v2 --out outputs/ex03_diff
python -m pinbridge_eda diff <v1_dir> <v2_dir> --highlight

# 5) 在运行中的嘉立创EDA原理图画布中按位号/网络高亮定位
python -m pinbridge_eda highlight --components U1,U5 --nets IMU_CS

# 6) 查看预置的 11 家全球模型并执行分层横向跑分（仅限按量 API；--dry-run 可离线验证 3 套样例基线与压缩率）
python -m pinbridge_eda bench --list-providers
python benchmarks/run_benchmark.py --dry-run

# 7) 启动零第三方依赖本地网页工作台（也可在 Windows 双击根目录 start_workbench.bat）
python -m pinbridge_eda web --host 127.0.0.1 --port 8765
```

## 已购 Token Plan / Coding Plan 用户零额外花费接入指南

如果您已订阅编程套餐（例如阿里云百炼 Coding Plan / Token Plan 或火山方舟 Coding Plan），**无需任何反代、破译或额外按量充值**：

1. **推荐工作流（零反代直接复用个人编程宿主）**：直接在您个人合法授权的编程宿主（CLI / IDE 插件等）中启用本仓库 [Agent Skill](skills/pinbridge-eda/SKILL.md)，让宿主通过标准命令调用本地硬件工具完成取数与校验：
   - `pinbridge analyze <project_dir> --json`（本地提取网表拓扑与诊断，无大模型费用）
   - `pinbridge diff <v1_dir> <v2_dir> --json`（改版差异对比）
   - `pinbridge highlight ...`（联动嘉立创画布定位）
   - `pinbridge verify <project_dir> --header board_pins.h --source bringup_test.c`（编程宿主写完固件后过零幻觉与 C 编译核验）
2. **工作台 / `generate` 直连专属端点与防错配拦截**：
   - 阿里云百炼 Coding Plan（密钥常以 `sk-sp-` 开头）：
     - OpenAI 兼容：`https://coding.dashscope.aliyuncs.com/v1`
     - Anthropic 兼容：`https://coding.dashscope.aliyuncs.com/apps/anthropic`
   - 火山方舟 Coding Plan：
     - OpenAI 兼容：`https://ark.cn-beijing.volces.com/api/coding/v3`
     - Anthropic 兼容：`https://ark.cn-beijing.volces.com/api/coding`
   - 系统内置 `sk-sp-` 错配拦截：一旦检测到 `sk-sp-` 订阅密钥被填写到按量计费地址（如 `dashscope.aliyuncs.com/compatible-mode/v1`），工作台与客户端会在请求发出前硬阻断并提示改填订阅专属地址，避免产生意外按量扣费。
3. **合规红线**：
   - **严禁将 Token Plan / Coding Plan 订阅密钥或专属端点用于 `pinbridge bench` 或 `benchmarks/run_benchmark.py` 等自动化批量压测**（CLI 与跑分脚本已内置自动拦截）。订阅套餐仅限于您个人在官方许可环境下交互式开发使用。

## 安全与隐私说明

- **工程访问边界**：仅读取用户在命令参数中显式指定的 `.eprj3` 工程目录，绝不扫描或上传用户的个人本地工程目录。
- **凭据安全**：所有大模型 API Key 仅通过标准环境变量动态读取，绝不写入源码、日志或版本库；公开测试存证（[cli_verification.json](docs/cli_verification.json)）均已做脱敏处理。
- **编辑器会话隔离**：仅对临时测试会话执行 `close --destroy`，绝不关闭用户手动打开的编辑器窗口。

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。

## 当前阶段进度

- [x] 项目骨架、项目立项方案（[proposal.md](docs/proposal.md)）、架构说明（[architecture.md](docs/architecture.md)）与《目标验收表》（[acceptance_matrix.md](docs/acceptance_matrix.md)）
- [x] `lceda-pro` CLI 环境探测器（`cli_probe.py`）与实时会话桥接层（`eda_bridge.py`）
- [x] `JLCEDA Pro 4.1.123` 真实会话 `invoke --ext-uuid eda`、官方四层板在联网表（`407,558` chars / `336` 在线图元）、`SCH_Drc.check` 与 `doCrossProbeSelect` / `doSelectPrimitives` 画布高亮实测存证（[cli_verification.json](docs/cli_verification.json)）
- [x] `.eprj3` 最终一致性日志解析器与确定性网表拓扑/假连接体检引擎（已在官方四层板 `rev3-4layer` 实测还原 `CH32V203C8T6` 294 器件全引脚拓扑与 0 误报）
- [x] 引脚头文件 `board_pins.h`、Bring-up 自检代码生成、人话 DRC 与零幻觉校验门禁（官方四层板信号引脚覆盖率 `100%` 且通过 `sdcc 4.5.0` 编译检查）
- [x] 改版语义 Diff 引擎（`diff_engine.py`）、统一总入口 CLI（`cli.py`）与完善版 `Agent Skill`
- [x] 3 套公开可复现 `.eprj3` 样例（[examples/](examples/README.md)）、嘉立创 BOM SMT 友好度报告与旗舰/平价模型分层跑分脚本（[benchmarks/](benchmarks/README.md)）
- [x] 输入防呆与门禁分级报错、`verify` 校验子命令、Token Plan / Coding Plan 合规防错配护栏与零依赖本地网页工作台（`pinbridge web` / `start_workbench.bat`，34 项单元测试全绿）
- [ ] 多厂商真实 API 跑分数据归档与项目演示视频录制（[video_plan.md](docs/video_plan.md)）
