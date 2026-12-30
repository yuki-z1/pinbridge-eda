# 更新日志

## 0.3.2

- 扩展、工作台、CLI 与 MCP 版本同步至 `0.3.2`。
- 配套核心更新。CASE-013 用 `check-evidence` 或 `agent-gate --evidence-report` 将报告指纹与工程绑定，发现 `STALE_EVIDENCE` 须重跑检查。`parse_coverage` 分两层统计 34 种主记录类型与 20 种已知忽略的非电气元数据。2A 原始需求清单由 `req-init` 起草，确认后用 `--requirements` 检查功能保持。永久故障回归库覆盖 `CASE-001` 至 `CASE-013` 共 13 项。
- Grok 反馈的 4 条 P1 修补涵盖以下情形。存在 `SKIPPED` 时须列明未执行项，不得宣称整板签核。工程含 PCB 但省略 `--pcb-view-dir` 时，查看 `skipped_checks` 警告。`BLOCKED_INCOMPLETE` 报告的待办与阻断理由保持一致。`native_drc` 为 `FAIL` 时，决策理由明确记录失败。
- 验证范围为 46 个模块共 1036 项单测（验收目标 `1036/1036`）。路径 A 按量 API 实测 6 家 9/9。路径 B 编程宿主独立留证 9 款，新增 `Grok Build` / `Grok 4.7`，不并入路径 A。

## 0.3.1

- 扩展、工作台、CLI 与 MCP 版本同步至 `0.3.1`。配套核心将封装及板级第 12 层无网络 `FILL` 圆孔和闭合槽孔纳入 `PCB_NPTH_COPPER_INTRUSION` 孔边铜距检查（默认阈值 `4.5 mil` 未放宽；TRIO `04` 实测识别 9 孔命中 3 处穿孔 P0，TRIO `05` 9 孔 0 误报；30 入口只读校准为 `8 SKIPPED + 22 PASS + 0 HIT`，共 220 孔，最小孔边铜距 `5.96 mil`）。仍不覆盖铺铜轮廓（`pours`）及三维紧固件。
- 收敛账本标出跳检未复核（`unverified`）、放宽阈值标准变化（防降阈假收敛）及网络映射互换（`KEY1↔KEY3` 等），纯网络改名 0 误报；随本版发布的 `agent-gate` 宿主中间层在功能退化时暂停推进（`FUNCTIONAL_REGRESSION_HOLD`）。

## 0.3.0

扩展清单、桥接脚本、面板、Python 包与 MCP 服务端同步至 v0.3.0。以下检查由配套工作台和 CLI 提供。

- **孔边铜距**。第 8 项 PCB 深度体检 `PCB_NPTH_COPPER_INTRUSION` 测量走线、铜焊盘和过孔到显式 NPTH 圆孔或旋转槽孔边的最小距离。距离 `<= 0` 记 P0，正距离 `< clearance_mil` 记 P1。无网 PTH 仍是金属化孔。检查不覆盖铺铜区域轮廓（`pours`）、独立未知 `HOLE` 图元及螺丝头、垫圈、外壳的三维干涉。
  30 个入口只读校准结果为 `8 SKIPPED + 22 PASS`，识别 135 个显式 NPTH，样本内 0 误报。抽查最小孔边铜距 `>= 9.92 mil`，默认阈值仍为 `4.5 mil`。
- **检查执行状态**。`verify`、`analyze`、`repair_brief` 和 `html_report` 保留原字段，顶层新增 `check_statuses` 与 `all_requested_checks_passed`。报告顶部用五态徽章区分 `PASS / FAIL / SKIPPED / UNAVAILABLE / UNKNOWN`（通过、失败、跳过、不可用、未知）。`ok=true` 表示命令正常完成。仅当已请求的检查均执行且通过时，`all_requested_checks_passed=true`。未请求项可跳过。只要有非 `PASS` 项，就逐项说明，不能笼统写“全部检查通过”。
- **最小功能保持**。`convergence.py` 比较脱敏拓扑摘要，提示主控变更、器件位号增删（含总数不变的替换）、主控已连脚断连或改标 NC、固件有效信号数减少。比较完整网络端点集合可区分纯改名与改名时外设掉线。`convergence.md`、`convergence.svg` 和 Web 收敛面板突出显示提醒，不阻断，也不计入 P0/P1。
- **色标与拼写**。`NET_TYPO_SUSPECT` 仅在 `_`、`-` 等分隔边界上恰有一段不同、该段两侧均为 `{R, G, B, W, Y}` 中的单字母且两网各连至少 2 脚时豁免色标变体。保留 `LED_CTRL`/`LED_CRTL`、`LED_RED`/`LED_RDE`、`LED_ON`/`LED_NO` 和单脚悬空的 `LED_R`/`LED_G` 告警。

**验证范围**。宿主机基线为 42 个模块共 958 项单测（`958/958`）。路径 A 按量 API 实测 6 家，首轮 9/9。路径 B 的 Agent 宿主实测 8 款独立留证，不并入路径 A。内置适配模板覆盖 11 家，CLI `bench --list-providers` 列出 12 个提供方 ID。

四端零门槛交付（GitHub / PyPI / 零 CDN 在线展台 / 嘉立创扩展广场）+ Windows 免装便携包 + 演示视频。

## 0.2.1

- 补充扩展详情页功能演示图与 GIF 动图，便于审核与用户了解核心工作流。
- 提供本地工作台面板、当前工程体检、返工单复制、冲突器件高亮和原生 DRC 复核入口；代码草稿与报告可在完整工作台查看。
- 修复 V4.1.140 中宿主 `eda` 词法绑定导致菜单静默的问题，并调整扩展入口。真机验证了导入、关于弹窗、面板连接、缺少工程路径提示及空测试板的原生 DRC 调用。
- 本地工作台支持 HTTP/1.1 chunked 请求体的严格解析，并区分连接故障与服务端业务错误；相关边界已进行离线回归。
- 原生 DRC 的结果须在编辑器中复核；测试板反馈不代表具体工程可直接打样通电。
