# Quant-Pilot

量化辅助决策与投研系统 — 基于 A 股 ETF 的量化辅助决策与投研系统（信号生成，人工执行；不自动下单）。

> **第一次使用？请先读 [`docs/user_guide.md`](docs/user_guide.md)** —— 从安装、配置、添加 ETF、
> 录入交易到读懂输出的完整手册。

> **状态**: Phase 0.5 与 Phase 1.1 已完成；**Phase 1 研究进行中**（P1-M1/M2/M3 已完成；M4 对照与消融待启动）。
> **仅为研究与模拟用途** —— 未接入真实账户、不构成投资建议；阶段完成 ≠ 允许实盘，
> 真实账户启用需另行评估（见文末"安全边界"）。

## 快速开始

```powershell
# 安装依赖 (uv)
uv sync
# 激活虚拟环境
.venv\Scripts\activate
# 初始化数据库并拉取数据 (首次: 全量; 之后用 daily 增量)
uv run fetch-data
# 每日盘后流程 (增量取数 → 质检 → 五层漏斗 → 信号落库 → 推送)
uv run daily
```

## 常用命令

| 命令 | 用途 |
| --- | --- |
| `uv run daily` | 每日盘后主流程（推送需 `PUSHPLUS_TOKEN` 环境变量；未配置时安全跳过） |
| `uv run fetch-data` | 全量/增量取数（历史重建；⚠️ 勿用于绕过拆分日阻断, 见"数据问题"） |
| `uv run backtest` | 回测（510300 买入持有偏差 <1% + T+0/T+1 交收对照；状态化 ATR 默认关闭） |
| `uv run factor-check` | 因子注册表 ↔ 代码双向校验（F1/F2；CI） |
| `uv run baseline --strategy B0\|B1` | B0/B1 基准模拟（研究示例配置; `--write-account` 落库模拟账户） |
| `uv run account-import ...` | 账户事件录入（真实成交/出入金唯一通道） |
| `uv run streamlit run dashboard/app.py` | 面板：账户与信号（只读）＋ **单标的诊断**（Phase 1.1；刷新/观察名单经受控写入口） |
| `uv run pytest tests/ -q` | 全量测试（729） |

## 账户事件录入（Phase 0.5）

真实账户的成交/出入金**由用户录入**（系统不连接券商、不自动下单）。
标准 CSV 模板：`docs/account_events_template.csv`；重复导入自动去重；记录错误用"更正"事件。

```powershell
uv run account-import --account REAL-1 --name "项目账户" --mode real --csv events.csv
```

- 事件类型：initial / deposit / withdrawal / trade / fee / dividend_accrual / dividend_payment / share_change / correction
- 同一笔成交只走一个通道：直接记事件（本命令）**或**执行反馈联动入账（M4 起），二者不可同时使用
- 写入并发约束：daily / account-import / 基准模拟 / 迁移同一时间只运行一个（DuckDB 单写进程）
- 未录入真实账户时系统保持 research 模式运行（面板与推送均标注模拟）
- 录入后，把账户 ID 写入 `config/settings.yaml → rebalancing.account`，daily 才会生成可执行建议

## 基准模拟 B0/B1（Phase 0.5 M5）

固定研究配置（`config/settings.yaml → baselines`，**研究示例**：股 70% / 黄金 10% / 现金 20%，
来源 docs/讨论2.md，**不是**用户的真实 SAA）在**独立模拟账户**上运行：

```powershell
uv run baseline --strategy B0 --start 2019-01-02 --end 2026-09-11    # 买入持有
uv run baseline --strategy B1                                        # 固定目标 + 阈值再平衡 (默认全区间)
uv run baseline --strategy B0 --write-account                        # 同时把模拟账户写入数据库
```

- B0/B1 共用同一执行基础（T+1 开盘成交、整手、佣金/最低收费、批次可卖、现金约束）
- B1 检查日 = 每周最后交易日；`band_points`（5pp 示例）由实际权重漂移触发（目标不变也检查）
- 结果：`data/backtests/<experiment_id>.parquet`（NAV 序列）+ `.json`（摘要）；实验记录写 `experiments` 表（含失败留痕）
- 成本情景命名来自 `trading_cost.scenario`（当前 `legacy_stress` = 旧压力情景，非校准）
- 已知限制：B0/B1 仍按 Sina 不复权价执行/估值（未注入分红/份额事件）；研究因子使用 `research_prices` 总收益序列

## 绩效口径（Phase 0.5 M6）

- 金额核对：**期末权益 − 调整起点 − 净外部入金 = 投资盈亏**；持仓/现金贡献、分红、费用分项单列，未解释差额显式（应为 0）
- 入金/出金不计收益；分红计收益；费用只以账本 fee 进入现金（参考价滑点不二次扣）
- 只有日线数据时，现金流时点按"日终估值点"近似并随报告标注，不把未知时点当作精确 TWR
- 面板（只读连接）提供：实际 vs 目标、待处理建议与反馈、B0/B1/A 净值对照（各账户独立，不相加）

## Phase 1 研究基础设施（P1-M1/M2/M3，2026-11-25）

- **因子注册（P1-M2）**：F1 12-1 动量 + F2 20 日低波（`config/factor_registry.yaml`，status=evaluating）；
  `uv run factor-check` 做注册表↔代码双向校验（含 320 点冒烟）。
- **因子评估（P1-M3）**：`uv run python scripts/run_factor_eval.py --apply` → F1/F2 × dev/val 4 条实验
  （RankIC/ICIR/3 组；结论证据不足、不宣称有效）；报告 `data/backtests/factor_eval/`。
- **研究价格（总收益）**：`uv run python scripts/materialize_research_prices.py` → `data/cleaned/research_prices/`
  （版本 `rp:v1:<hash>`；`tr_index` 为总收益指数、`adj_*` 为拆分复权；**不用于成交/账本**）。
- **权益事件入账（模拟账户）**：`uv run python scripts/apply_equity_to_account.py --account <paper>`（默认 dry-run；
  `--apply` 写入纸面账户；真实账户必须 `--allow-real` 且由用户明确启用）。
  - 拆分/合并 → `share_change`；分红 → `dividend_accrual` + `dividend_payment`；权益按事件日前持仓计算。
- **状态化 ATR 回测对照**：`uv run python scripts/rehearsal_m1_4.py`（510300 关闭偏差 <1%；开启后 T 日收盘触发、
  T+1 开盘卖出；独立回放对齐）。
- **事件核验证据**：`data/backups/equity_event_verification_curated.json`（13/13 verified）；研究价格版本 `rp:v1:84b73c560c57`。
- **口径边界**：执行/估值用原始价；研究因子用总收益序列；回测引擎仍不注入分红/份额事件；真实账户 Gate 未触发。

## 数据问题与操作约束

- **I-09 未调整拆分/权益事件**：历史数据含跳变。已建**权益事件登记表**（`equity_events`, schema v7）与
  **拆分感知质检**：命中已登记事件（日期+比例一致）→ 记为 info 不阻断；未登记跳变仍按 critical 隔离。
  - 当前 **13 条全部 verified**（12 条原事件 + 510500 2022-08-29）：11 条官方拆分/合并比例 + 1 条分红
    （512690 2021-12-31 = 0.35 元/份，非份额折算）；512100 2022-09-05 为 2022-09-02 份额合并（0.36555）。
  - 查看未登记跳变：`uv run python scripts/register_equity_events.py --check`
  - `--apply` 仅登记/补齐未核验跳变；**不会覆盖已核验事件**（verified 保护）。
  - ⚠️ 仍**不得用全量 `fetch-data` 绕过**未登记跳变；应人工核验后登记，再让 daily 正常通过。
- **I-03 跨境 ETF 缺 NAV**：溢价检查为必需的产品缺 NAV → 禁新买（unknown 记录），持仓保留；
  解锁需接入 NAV 数据（`nav_daily` 表已就绪）。
- **数据质检**：价格为负 / 超出产品涨跌板（含容差）→ 阻断；20% 板产品用 overrides；真实极端行情不被改写。
- **推送 token**：只走环境变量 `PUSHPLUS_TOKEN`；token 不写入配置与日志。

## 开发阶段与安全边界

- Phase 0 / 0.5 / 1.1 已完成；**Phase 1 研究进行中**（P1-M1 数据/账本/回测前置 + P1-M2 因子注册 + P1-M3 因子评估完成；M4 对照与消融待启动）。
- 后续：Phase 1（F1/F2 因子、RankIC/ICIR、B0/B1/A 对照）、Phase 1.5（风险/因子归因与策略治理）、Phase 2（可选 ML）、Phase 3（远期）。
- **Gate**：工程 Gate（公式/时序/账本/错误处理）与 P05 验收已完成；**真实账户启用 Gate 未触发** ——
  需账户核对、明确配置、缺陷关闭、前瞻运行证据与用户明确启用，均不随本阶段完成自动满足。
