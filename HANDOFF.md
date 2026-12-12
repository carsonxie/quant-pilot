# HANDOFF.md — Session 交接文档

> **生成时间**: 2026-11-25（Phase 1 M6 完成 / Phase 1 收官）| **分支**: `main` | **最新提交**: `7577032 phase 1 m5: frozen test, neighborhood, cost stress`（M6 未提交）
> **当前状态**: Phase 1.1 ✅ 完成；**Phase 1 ✅ 完成（P1-M0–M6）**；验收报告 `docs/phase1-acceptance.md`
> **下一步**: **P1.6-M5 完成**；**M6 独立复核/验收待启动**；P1.6 完成后再启动 Phase 1.5（不并行）；真实账户启用 Gate 未触发

## Phase 1 进度快照（2026-11-25）

- **任务文件**: `docs/task-phase1.md`（P1-M0–M6 批次 + P1-R1–R6 映射 + 评估契约预注册）
- **决策**: I-02 保持 3.14 + 自研（不装 vectorbt/alphalens）；F1 12-1 动量 + F2 20 日低波；样本 2019–22 / 23–24 / 25–26
- **权益事件（M1-01/M1-02）**: 13/13 官方核验并**已应用真实库**（13 verified；**512690 2021-12-31 = 0.35 元/份分红**；**512100 = 合并 0.36555**；510500 = 拆分 1.14542 补登记）；备份 `quant_pilot_20261125_221003_pre_equity_apply.duckdb`；报告 `equity_apply_report.json`
- **研究价格（M1-02）**: `src/data_pipeline/research_prices.py` + `scripts/materialize_research_prices.py`；版本 **`rp:v1:84b73c560c57`**；19 标的、13 事件、0 未核验跳变；输出 `data/cleaned/research_prices/`
- **权益入账（M1-03）**: `src/data_pipeline/equity_accounting.py` + `scripts/apply_equity_to_account.py`（默认 dry-run；真实账户 `--allow-real`）+ `scripts/rehearsal_m1_3.py`；副本演练 14 笔（12 份额变动 + 分红 2 笔），现金 66,157.00 / 应收 0 / 持仓全对；幂等 0 新增/14 去重；**真实库 0 账户未动**
- **状态化 ATR（M1-04）**: `custom_loop` 可选 `stateful_atr`（默认关）复用 daily `update_position_states`；T 收盘触发→T+1 开盘卖出、当日禁回补、冷却期禁买；510300 关闭偏差 0.043%（保持），开启首个止损 2019-03-08 且独立回放 `match=true`
- **口径/文档（M1-05）**: `CALIBER_NOTE` 明确"执行/估值用原始价、不注入分红/份额事件；研究总收益 rp:v1；权益入账独立"；README/HANDOFF/记忆同步；`register_equity_events.py --apply` 增加 **verified 保护**（不覆盖官方比例/分红）
- **因子注册（M2）**: F1 `momentum_12_1`（252/21，tr_index）+ F2 `low_vol_20`（20 日，反向）；`factor_registry.yaml` F1/F2（evaluating）；`uv run factor-check` 双向一致 + 冒烟；截面百分位 rank 预处理
- **因子评估（M3）**: F1/F2 × dev/val **4 条实验**（月末、21 日成熟标签、Spearman/ICIR/3 组）；F1 dev −0.033/val +0.151，F2 dev +0.005/val +0.142 → **证据不足/不稳定**；测试集未使用；`experiments` 4 条（幂等 4→4）；报告 `data/backtests/factor_eval/`
- **组合对照（M4）**: B0/B1/A + 3 项消融 + F1/F2 Top-5 共 **8 条实验**（2019 预热、**2020-01-02–2024-12-31 计分**、10 万初始、`legacy_stress` 成本）；**无主动策略优于 B1**（B1 7.72% / B0 4.69% / A −0.24% / A_NO_MACRO 2.46% / A_NO_ATR 3.90% / A_EQUAL 1.15% / F1 −3.14% / F2 0.49%）；ATR 消融：换手 50.4→12.9、费用 11.7k→3.2k（回撤略升）；描述性、不设门槛；`experiments` 12 条（重复 apply 幂等 12→12）；报告 `data/backtests/portfolio_compare/P1M4-20200102-20241231-C1c12bb4c/`
- **M5 冻结/测试（P1-M5）**: `data/backtests/m5/freeze.json`（freeze_id **`51f2181e0dfedb39`**，git `5f36835` dirty，rp:v1，max 2026-09-29）先于测试；测试一次性（`test_run.json`，未回改参数）：F1 IC **+0.0946**/ICIR 0.197，F2 **−0.1335**/−0.319（n=19）；组合 B0/B1 **13.79%**（B1 未触发再平衡）、A 1.58%、A_NO_MACRO −0.18%、A_NO_ATR 9.37%、A_EQUAL −2.03%、F1_TOP5 10.73%（回撤 −43.04%）、F2_TOP5 3.96%
- **M5 邻域/成本（P1-M5）**: 24 组 IC + 6 组 Top-N（仅 dev/val；0 失败）：F1 dev 全负/val 全正 → 段间符号翻转；F1 Top-N 4/5/6 年化 −9.77%/−3.14%/−3.66%；F2 仅 Top-4 正（1.98%）、Top-6 负（−1.95%）；成本压力 `research_stress_2x`：A **−2.30pp**、F1 −1.10pp、F2 −1.06pp、B0/B1 近似不变；50 组 0 失败；报告 `data/backtests/m5/M5_REPORT.md`
- **独立验证（M6）**: `independent_verify.py`（纯 numpy/pandas 因子/Spearman/目标排序/成交回放）+ `run_m6_verify.py`；**36 项逐点/逐事件核对全部通过**：F1/F2 各 34,282 点（0 不一致）、RankIC 全部决策日（0）、Top-5 权重 600/610（0）、A/F2 净值各 1,213 日（0）、B0/B1 各 1,212 日（最大差 4.9e-07 舍入）、费用 4 项（≤9.1e-12）；容差见报告 `data/backtests/m6/verification.md`
- **Phase 1 验收（M6）**: `docs/phase1-acceptance.md`（P1-R1–R6 + spec §8.3 对照 + 支持/限制矩阵）；结论：**证据不足/不支持主动策略升级**；真实账户 Gate 未触发
- **测试**: **751/751**（2026-11-25；M5 编排 5 例 + M6 独立验证 11 例）
- **证据**: `docs/phase1-acceptance.md`；`data/backtests/m5/`（freeze / test_run / M5_REPORT / neighborhood / cost_stress）；`data/backtests/m6/verification.json/md`；`data/backups/equity_event_verification_curated.json`
- **注意**: 库内行情截止 2026-09-29；如需更新走 daily 增量并处理权益事件阻断，勿全量 fetch-data 绕过

---

## 新会话开局必读（按序）

1. `AGENTS.md` — 仓库最高准则（v3.0）
2. **本文件 HANDOFF.md** — 收官状态、已知限制与恢复路径、下一步
3. **`docs/task-phase1.md` — Phase 1 任务、评估契约与证据**（P1-M0–M6 ✅；Phase 1 已收官）
4. **`docs/phase1-acceptance.md` — Phase 1 验收报告**（P1-R1–R6 / spec §8.3 对照 / 独立验证 / 支持与限制矩阵）
5. **`docs/task-phase1.5.md` — Phase 1.5 任务与口径**（已创建；**P1.6 完成后再启动，不并行**）
6. **`docs/task-phase1.6.md` — 日频研究流水线补齐（v5）**（统一研究计划已确认；F1–F5 同代码/数据重跑；2025–2026 降级已观察；M0 进行中）
7. `docs/task-phase1.1.md` — §11 验收与交接报告（P11-A1–A10 对照 / 在线演示 / 支持矩阵 / 历史参考）
8. `docs/PROJECT_MEMORY.md` — EV-028…EV-044、I-01…I-09、§七常用命令
9. `docs/spec.md`（v3.1）— 业务定义（§8.3 = Phase 1；§8.4 = Phase 1.1；§8.5 = Phase 1.5）
10. `docs/plan-phase1.1.md` — Phase 1.1 实施方法（已执行完毕，历史参考）
11. `docs/task-phase0.5.md` + `docs/phase0.5-audit.md` — Phase 0.5 历史与审计

### ⚠️ 状态认知（务必先消化）

- **Phase 0.5 + M8 完成**（2026-09-20）；**Phase 1.1 完成**（2026-09-29）；**Phase 1 M1–M5 已提交**（`5a69f20`/`adce8e8`/`aadcba1`/`5f36835`/`7577032`）；**M6 已完成、待提交**（P1-R1–R6 ✅，Phase 1 收官）。
- **后续阶段**：**P1.6 M0–M5 完成**（v5；指标/信号/频率/滚动/成本）；**M6 独立复核/验收待启动**；P1.6 完成后再启动 Phase 1.5（不并行）；不自动进入 Phase 2。
- 真实库：schema **v8**；19 只 ETFs（行情至 **2026-09-29**）；`equity_events` **13 条全部 verified**（官方拆分/合并比例 + 1 条分红 0.35 元/份）；诊断数据：`securities` 7179 / `diag_price_daily` 11,943 / `diagnostic_snapshots` 6 / `watchlist` 3（含 603237）；**0 账户 / 0 建议 / 22 条实验（6 factor_eval + 16 portfolio_compare/ablation）**。
- 研究规则声明：技术评分（diag-v0.1-research）与条件阈值（cond-v0.1-research）均为**研究示例**，未经有效性验证，页面已标注；缺失不视为低风险。
- 研究口径（P1-M1）：研究总收益序列 `rp:v1:84b73c560c57`（`data/cleaned/research_prices/`，不用于成交）；权益入账仅模拟账户验证（真实账户需 `--allow-real`）；回测引擎执行/估值仍用原始价，**未注入分红/份额事件**。
- **Phase 1 结论**: F1/F2 三段（dev/val/test）符号不一致 → **证据不足/不稳定**；测试段主动策略最高 F1_TOP5 10.73%，仍低于 B0/B1 13.79%，且回撤 −43.04% → **不支持主动策略升级**；独立验证 36/36 通过；测试集只运行一次，未回改参数；样本外预期按 50% 折算。
- **未提交改动**: M6（`src/backtest/independent_verify.py`、`scripts/run_m6_verify.py`、`tests/test_m6_verify.py`、`docs/phase1-acceptance.md`、HANDOFF/README/PROJECT_MEMORY/task-phase1/user_guide 文档）。**不要丢弃**；提交前跑 `uv run pytest tests/ -q`（751）+ `uv run ruff check`（新文件零告警）+ `uv run factor-check`。

---

## Phase 1.1 交付摘要（P11-M0–M6）

| 批次 | 交付 | 关键证据 |
| --- | --- | --- |
| M0 | 起点核对 + 任务初始化（用户确认） | task-phase1.1 §1；task-phase0.5 残留修正 |
| M1 | 36 项接口实测 + 能力表固化 | 探针脚本 + 3 份 JSON（`data/backups/probe_phase11_20260928_*.json`） |
| M2 | schema v8 五表 + 身份解析 + 统一取数/日历/权益事件 | `rehearsal_v8` 副本演练 + 真实库应用；股票口径 hfq |
| M3 | 指标库 + 冻结规则卡 + 计分/三态 + 快照状态机 + 统一服务 | 600519 警戒 37.7 / 510300 正常 23.9 / 513100 事件暂停 |
| M5 | 双模块面板 + 三入口 + 六个月 K 线 + 刷新冷却 | AppTest 双模块 + 详情快照渲染；headless health=ok |
| M4 | 条件检查（股票 9 项 / ETF 8 项）+ 名录兜底加固 | 600519 全未触发 / 601398 银行不适用 / 513100 折溢价 unknown |
| M6 | 验收对照 + 在线演示 + 回归 + 交接 | 全量 **663/663**；`m6_e2e_demo_20260929_2246.json`；`rehearsal_m7` ALL_OK |

---

## 环境与验证命令

```powershell
uv run pytest tests/ -q                      # 全量测试 (751)
uv run streamlit run dashboard/app.py        # 面板（侧边栏切换"账户与信号 / 单标的诊断"）
#   QUANT_PILOT_DB=<path> 可指向演练副本（默认 settings.storage.db_path）
uv run python scripts/rehearsal_m7.py         # Phase 0.5 隔离演练（迁移/回滚/重跑/恢复; ALL_OK=True）
uv run python scripts/rehearsal_v8.py --apply # schema v8 演练+应用（已完成, 幂等可重跑）
uv run python scripts/probe_phase11_interfaces.py   # 接口探针（可选复跑）
uv run python scripts/run_m5.py report        # P1-M5 报告（data/backtests/m5/M5_REPORT.md）
#   M5 已完成 freeze/test/neighborhood/cost-stress；test 为一次性，不自动重跑
uv run python scripts/run_m6_verify.py        # P1-M6 独立验证（36 项；data/backtests/m6/）
uv run daily / fetch-data / backtest / baseline / account-import  # 既有命令不变
```

项目内导入规则（EV-003，flat layout）：`from data_pipeline.duckdb_manager import DuckDBManager` /
`from orchestration.diagnosis_service import run_diagnosis` / `from factor_engineering.technical import compute_indicators`。

---

## 已知限制与恢复路径

### 未实现/暂缓（登记，不隐藏）

| 事项 | 现状 | 归属 |
| --- | --- | --- |
| I-02 Python 3.14 vs vectorbt/alphalens | 不兼容；**已决策：保持 3.14 + 自研**（不装 vectorbt/alphalens） | 已关闭 |
| I-03 跨境 ETF 缺 NAV | 诊断折溢价 unknown（**不解除既有禁买**）；14/19 可买 | NAV 数据接入（专项） |
| I-09 权益事件 | 12 条 inferred 待核验（512100 优先）；**方案2 入账 = P1-R1**；510500 2022-08-29 边界项待核验 | P1-R1 |
| ETF 跟踪质量 / 底层估值映射 | 诊断中显式"不适用 + 暂缓原因"，不补造 | 后续按数据可得性 |
| 诊断外发推送（P11-M5-08） | 默认关闭；接线点=trigger 变化 + 既有 notifier | 可选后续 |
| 名录冷启动 | 深交所站点可能超时 → 新浪全量快照兜底（首次 ≈20s，随后缓存） | 已加固 |

### 数据问题操作约束（必须遵守）

- **拆分/权益事件阻断**: 每日增量遇未调整拆分日 → critical 阻断且不自动放行; 人工核验后登记; **禁止用全量 `fetch-data` 绕过**（I-09）。
- **单写进程约束**: daily / account-import / 基准模拟 / 迁移演练 / 诊断刷新写库同一时间只运行一个（DuckDB 单写；面板读取为只读连接，跨进程安全）。
- **推送 token**: 仅环境变量 `PUSHPLUS_TOKEN`。
- 诊断链**不写**账户事件/目标/建议/执行反馈/策略池成员（有测试与演示证据）。

### 恢复方法（演练已验证，plan §5）

1. 备份: `data/backups/quant_pilot_<date>_pre_*.duckdb`；事件渠道 CSV 为真实事实原始凭据。
2. 恢复: 从备份恢复后**必须重放备份点之后全部真实事件**并核对指纹（`scripts/rehearsal_m7.py` 复现该流程）。
3. 迁移: 任何 schema 变更先在隔离副本演练（`rehearsal_v8.py` 模式）；真实库应用后核对 counts 不变。
4. 重跑: 同日重跑确定性去重（信号/建议/事件/诊断快照均以确定性 ID），不重复计账。

---

## 不要重复的坑（会话交接必读）

| 坑 | 说明 |
| :--- | :--- |
| 读写连接混用（同进程） | 同一进程内已持读写了某 DuckDB 文件时，不能再开 `read_only` 连接（会报 configuration 冲突）；读取层函数须在写连接关闭后调用（测试/脚本同理） |
| 旧测试"实现自证" | 修正公式时测试改为独立期望值（spec §9.1） |
| 不可无痕覆盖 | 旧信号/建议/基准结果/诊断快照保留版本与口径标注 |
| DB 备份 | 不复制正在写入的库；迁移前停止写入或一致方式（plan §5） |
| 推送 token | 只走环境变量；不写配置与文档（EV-012） |
| Windows GBK 控制台 | CLI 入口 `sys.stdout.reconfigure(encoding="utf-8", errors="replace")` |
| ruff 基线 | 旧文件存量 UP045/UP035/B007；新代码 `X \| None` 零新增 |
| 宏观重算性能 | 面板 step=5 采样，勿改回逐日（EV-014） |
| 拆分/权益事件阻断 | 每日增量遇未登记拆分日阻断且不自动放行；勿全量 fetch-data 绕过（I-09） |
| 单写进程 | daily / account-import / 基准模拟 / 迁移演练 / 诊断刷新同一时间只运行一个 |
| 名录接口脆性 | `stock_info_a_code_name` 依赖深交所站点（实测超时）→ 已加新浪快照兜底；不要在兜底下再叠加重试风暴 |
| pandas NaN | 报表解析统一 `parse_float`（NaN/Inf→None），勿直接把 `or 0.0` 用于可能为 NaN 的值 |
| YAML 科学计数 | PyYAML(1.1) 不解析 `5.0e6`（需带符号或写全数字）；规则卡用整数/小数全写 |
| 真实库可变状态 | 针对真实库的 UI/数据测试不要假设"名单为空/无账户"永远成立；用 `QUANT_PILOT_DB` + 临时库隔离断言 |
| 测试值手工重算 | 改测试期望先手算（整手/最低收费/顺序分配/起点日约定会改变结果） |
| 不提前开发 | 不启动 Phase 2；P1.5/P1.6 按用户确认执行；新阶段需用户确认 |

---

## 下一步（由用户确认）

- **Phase 1.5（P1.6 完成后再启动，不并行）**：任务文件 `docs/task-phase1.5.md` 已创建（P15-R1–R5、D1–D9、M0–M5）；等 P1.6 验收后再开始；M1 的日权重可复用 P1.6-M1-02。
- **P1.6（统一研究计划 v5，M5 完成 / M6 待启动）**：M0 审计 `docs/phase1.6-m0-audit.md`、freeze `data/backtests/phase16/m0/freeze.json`（`b2957a44eef9ee24`）；M1 指标 `src/backtest/metrics.py`、日权重导出、`scripts/run_metrics_report.py`；M2 F3–F5 注册 + `scripts/run_phase16_signals.py`；M3 `custom_loop.buffer_band` + `scripts/run_phase16_frequency.py`；M4 `scripts/run_phase16_rolling.py`；M5 `scripts/run_phase16_cost.py`；报告 `data/backtests/phase16/{metrics,signals,frequency,rolling,cost}/`；全量 787/787。
- **P1.6-M6（待启动）**：独立复核指标/信号/频率/rolling/cost；`docs/phase1.6-acceptance.md`；文档同步；真实账户 Gate 未触发；随后 Phase 1.5。
- Phase 1 验收已完成：`docs/phase1-acceptance.md`（P1-R1–R6 + spec §8.3 对照 + 支持/限制矩阵）；独立验证 `data/backtests/m6/verification.md`（36/36）。
- 可选准备：录入真实账户（`account-import`）写入 `settings.rebalancing.account`，观察 paper 运行（真实账户启用 Gate 的前瞻证据）。
- 可选：打开面板体验单标的诊断（真实库已有 6 份演示快照与 3 条观察名单，可直接查看）。
- 权益事件：13 条全部 verified（官方比例 + 1 条分红）；512100/510500 已核验。
- M4 复跑：`uv run python scripts/run_portfolio_compare.py --apply`（幂等；报告 `data/backtests/portfolio_compare/P1M4-20200102-20241231-C1c12bb4c/`）。
- M5 报告：`data/backtests/m5/M5_REPORT.md`（冻结/测试/邻域/成本压力）；测试集已一次性运行，不重跑。

---

## 收尾说明

- Phase 1.1 / Phase 1（M1–M6）完成 ≠ 允许实盘、≠ 自动进入下一阶段：真实账户启用 Gate 未触发（需用户明确启用 + 账户核对 + 前瞻运行证据）。
- 提交建议：`uv run pytest tests/ -q`（751）+ `uv run ruff check`（新文件零告警，存量除外）+ `uv run factor-check` 后统一提交。
