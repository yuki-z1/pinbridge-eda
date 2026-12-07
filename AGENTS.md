# PinBridge-EDA · Agent / Harness 入口速查（AGENTS.md）

> **致所有兼容 Skill / CLI 的本地 Agent / Harness**（如 DeepSeek Harness `dsh`、WorkBuddy、Antigravity、OpenAI Codex、Claude Code 等）：
> 请先按第 0 节在用户电脑完成零依赖部署，再阅读第 1 节白名单与核心技能说明书 [SKILL.md](skills/pinbridge-eda/SKILL.md)，**严格按黑盒 CLI 调用**，严禁扫描无关源码或测试目录。

---

## 0. 零依赖一键部署（首次在用户电脑上运行）

1. **检查或浅克隆仓库**（若用户电脑尚未下载本仓库）：
   ```bash
   git clone --depth 1 https://github.com/yuki-z1/pinbridge-eda.git
   ```
   （如本机无 `git`，可下载仓库 ZIP 解压至英文短路径目录。）
2. **确认 Python 3.10+ 环境**：运行 `python --version`（或 `py -3 --version` / `python3 --version`）。**本项目全程零第三方依赖，严禁执行 `pip install`**。
3. **处理多工程总文件夹（如 `桌面\项目文件`）**：若用户直接传入包含多个测试项目的总文件夹，`analyze` 会返回 `code: "MULTI_PROJECT_PARENT_DIR"` 与 `discovered_projects` 列表；请按用户需求逐个分析或向用户确认目标子工程路径。

---

## 1. Agent 读写范围白名单 / 严禁扫描黑名单（强制）

### ✅ 只需看（白名单）
- `AGENTS.md`（本入口速查）与 [skills/pinbridge-eda/SKILL.md](skills/pinbridge-eda/SKILL.md)（唯一核心说明书）。
- 直接以黑盒命令调用 CLI，只读 CLI 输出结果与**用户明确指定的目标 `.eprj3` 工程目录**（或 `examples/` 下用户指定样例）。

### ⛔ 严禁主动扫描、通读或执行（黑名单，避免浪费思考时间与 Token）
- `setup_tools/`（仅供人类双击安装可选件，Agent 严禁读取或运行）。
- `src/pinbridge_eda/web/` 及网页前端静态文件（与 CLI Agent 调用无关）。
- `src/pinbridge_eda/` 内部 Python 源码（常规硬件任务直接调 CLI；除非用户明确要求开发改代码或修 Bug，否则不要逐个翻读源码）。
- `tests/`（开发用单元测试，常规帮用户体检/写代码时不要读也不要跑）。
- `benchmarks/`（多模型批量压测脚本，严禁读取或擅自运行消耗用户额度）。
- `docs/`（赛事立项、验收与历史文档，执行硬件任务时无需查阅）。

---

## 2. 跨目录黑盒调用（支持“GitHub 网址 + 外部本地板子目录”）

当用户只给你本仓库 GitHub URL 与本地任意路径下的 `.eprj3` 工程时：
1. 将本仓库浅克隆到临时或常用工具目录（或定位到本地已有的 `pinbridge-eda` 仓库路径），**无需把用户的板子拷贝进本仓库**。
2. 无需执行 `pip install`，直接通过 `PYTHONPATH` 跨目录黑盒调用（注意：绝不往用户的原始板子目录写入任何生成文件，生成产物输出到用户指定目录或仓库 `outputs/` 下）：

- **Windows PowerShell**：
  ```powershell
  $env:PYTHONPATH = "<pinbridge仓库路径>\src"
  python -m pinbridge_eda analyze "<用户板子路径>" --compact --json
  python -m pinbridge_eda verify "<用户板子路径>" --header "<输出目录>\board_pins.h" --source "<输出目录>\bringup_test.c" --json
  ```
- **macOS / Linux / Bash**：
  ```bash
  PYTHONPATH="<pinbridge仓库路径>/src" python3 -m pinbridge_eda analyze "<用户板子路径>" --compact --json
  PYTHONPATH="<pinbridge仓库路径>/src" python3 -m pinbridge_eda verify "<用户板子路径>" --header "<输出目录>/board_pins.h" --source "<输出目录>/bringup_test.c" --json
  ```

> **Windows PowerShell 退出码提示**：若因 stderr 警告导致终端出现 `[exit code: 1]`，请以 stdout 实际输出的 JSON 内容（如 `"ok": true`）或末行 `OK` 为准。

---

## 3. 四步标准作业流与异常处置

1. **取数体检**：执行 `analyze "<用户板子路径>" --compact --json` 拿回精简网表、极性摘要与诊断结果。
2. **异常即停**：
   - 若返回 `is_orphan_index=true` / `status="incomplete"`：立即停手，明确告知用户「当前 `.eprj3` 缺少同目录配套原理图文件（`sch/`）」，请求用户提供完整工程文件夹后再继续。
   - 若返回 `MULTI_PROJECT_PARENT_DIR`：直接把 `discovered_projects` 列表展示给用户选定子工程。
   - 若存在 `parse_warnings` 或 `error` 级诊断（如 `NET_CASE_MISMATCH`、`DUPLICATE_DESIGNATOR`）：禁止编造固件代码，仅输出人话故障定位与修复建议。
   - 若图纸完整但 `mcu` 为 `null`（纯电源/模拟或转接板）：正常交付网表与 BOM 体检结果，说明自动跳过固件生成，并提示冷门主控可通过 `--mcu <位号>` 指定。
3. **编写固件**：在用户指定输出目录或 `outputs/` 下编写包含 `@pinbridge` 注解的 `board_pins.h` 与严格 ANSI C / SDCC 兼容的 `bringup_test.c`。
4. **强制双安检**：交付代码前必须运行 `verify "<用户板子路径>" --header ... --source ... --json`，确认 `"ok": true` 且 `"signal_coverage": 1.0`。

---

## 4. 可选能力：AI 增强生成与 3 项高级功能（非默认、按需触发）

- 在常规电路体检、引脚定义 `board_pins.h` 与上电自检 `bringup_test.c` 任务中，**严禁主动调用**「AI 增强生成（`generate --provider`）」或额外的 3 项高级分析内容，以免拉长耗时与浪费额度。
- **仅当用户主动点名需要**以下任一高级输出时才按需基于 `analyze --compact --json`（及 `board_pins.h`）生成，且**必须在输出开头固定附注**：`> 结果仅供参考，通电与打样前请人工复核。`
  1. **上电前安全核查**（电源对地短路测量顺序、上下拉状态与调试口接线核对）
  2. **外设驱动模板**（严格对齐 `board_pins.h` 引脚宏定义的传感器/总线驱动模板）
  3. **BOM 优化与替代建议**（基于真实 BOM 与立创基础/扩展库分布排查阻容合并与替代方案）

---

## 5. 「本机缺件先询后装」交互协议

当调用 `verify` 或 `probe` 探测到本机缺少以下**可选组件**时，**严禁擅自下载或安装任何软件，也严禁中断离线核心主流程**：
- 缺少 C 编译器（`sdcc` / `gcc` / `clang`）：先完成基于标准库的静态语法核对与网表校验，再用简洁人话告知用户「本机未检测到 C 编译器，已用本地静态语法核对跑完主流程；若想解锁真机编译验证，可安装 SDCC（Windows 可双击项目 `setup_tools\一键安装_C编译器_SDCC.bat`）」，由用户决定安装或跳过。
- 缺少嘉立创客户端 CLI（`lceda-pro` / `easyeda-pro`）：明确告知用户「未检测到嘉立创客户端，离线 `.eprj3` 体检与代码生成已完整跑通；仅在需要编辑器画布实时高亮或在线网表时才需要安装嘉立创EDA专业版」，由用户决定。
