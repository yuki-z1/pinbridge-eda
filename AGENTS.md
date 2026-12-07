# PinBridge-EDA · Agent / Harness 极简速查表（AGENTS.md）

> 兼容 Skill / CLI 的本地 Agent（`dsh`、WorkBuddy、Antigravity、Codex、Claude Code 等）请**先只读本文件与 [SKILL.md](skills/pinbridge-eda/SKILL.md)**，严格通过黑盒 CLI 工作，**禁止递归扫描无关源码**。

## 1. 零依赖部署 & 跨目录黑盒调用
- **免 `pip install`**：若本机未克隆，执行 `git clone --depth 1 https://github.com/yuki-z1/pinbridge-eda.git`；确认 Python 3.10+ 可用即可（全程零第三方依赖，严禁 `pip install`）。
- **只看白名单**：`AGENTS.md`、`skills/pinbridge-eda/SKILL.md`、CLI 输出与用户指定 `.eprj3` 目录。
- **严禁扫描/读取/运行**：`src/`、`tests/`、`benchmarks/`、`docs/`、`setup_tools/`；严禁修改工具仓或写入用户原始工程目录（产物统一写至用户指定输出目录或 `outputs/`）。
- **Windows PowerShell**：`$env:PYTHONPATH = "<仓库路径>\src"; python -m pinbridge_eda <子命令> ...`
- **Linux / macOS**：`PYTHONPATH="<仓库路径>/src" python3 -m pinbridge_eda <子命令> ...`
- **PowerShell 退出码提示**：若 stderr 警告触发 `[exit code: 1]`，以 stdout 实际 JSON（如 `"ok": true`）或末行 `OK` 为准。

## 2. 一次探测与多工程父目录规则
- **起步探测**：运行 `probe --json` 一次获取客户端 `lceda-pro` 与本机 `c_compiler`（`available`/`compiler`/`path`）状态。
- **缺件先询后装**：缺少 `sdcc`/`gcc`/`clang` 或 `lceda-pro` 时**严禁擅自安装或中断离线主流程**；先跑完离线体检/静态校验，再用简洁人话告知缺件与可选安装方式（如 `setup_tools\一键安装_C编译器_SDCC.bat`）。
- **`MULTI_PROJECT_PARENT_DIR` 统一规则**：若用户已明确要求批量检查/处理全部工程，直接按 `discovered_projects` 逐个分析；若仅传父目录且未指明范围，则列出 `discovered_projects` 请用户选定。若返回 `suggested_diff_pairs`，可直接提示或调用 `diff` 对比改版。

## 3. 四步闭环与硬件硬约束
1. **精简取数**：`analyze "<工程路径>" --compact --json`（获取 `mcu.pins[]`、`polarity_summary`、`drive_hints`、`diagnostics.issues`）。
2. **异常分级处置**：
   - `is_orphan_index=true` / `status="incomplete"`：停手并请用户补全含 `sch/` 的完整工程文件夹。
   - 存在 `parse_warnings` 或 `severity=="error"`（如 `NET_CASE_MISMATCH`、`DUPLICATE_DESIGNATOR`）：禁止写代码，只输出人话定位与修复建议。
   - `I2C_MISSING_PULLUP` / `FLOATING_COMPONENT_TERMINAL` 等 `warning`：**不阻断生成**，但在报告与回复中显式提醒。
   - `mcu=null`（纯无源/电源板）：保留网表与 BOM 体检并跳过固件生成，提示冷门主控可用 `--mcu <位号>`。
3. **编写固件（禁偷懒交模板）**：依据真实极性与总线写入 `board_pins.h`（带 `/* @pinbridge pin=<num> net=<net> */`，100% 覆盖非 `POWER` 信号脚，不给 `POWER` 脚写 `@pinbridge`）与严格 ANSI C / `sdcc` 兼容的 `bringup_test.c`：
   - **`software_gpio: false` 专用硬件脚**（`NRST`/`RESET`、`BOOT0`、电源/地及实际接晶振/调试排针的复用脚，具体以 `analyze` 返回的 `software_gpio` 字段为准）**仅在 `board_pins.h` 声明锚点与注释，严禁在 `bringup_test.c` 调用任何 GPIO 配置/读写函数**（`PB2/BOOT1` 及作为普通 GPIO 复用的引脚保持 `true`）。
   - 外部传感器读取（如 I2C 状态字）应判别全 `0x00`/全 `0xFF` 异常回包，默认弱桩返回有效模拟值。
4. **强制双安检**：运行 `verify "<工程路径>" --header ... --source ... --json`，必须 `"ok": true` 且 `"signal_coverage": 1.0` 才可交付。

## 4. 按需高级功能（非默认）
- 常规任务**严禁主动调用** `generate --provider` 或生成「上电前安全核查 / 外设驱动模板 / BOM 优化与替代建议」；仅用户点名需要时按需生成，且开头固定附注：`> 结果仅供参考，通电与打样前请人工复核。`
