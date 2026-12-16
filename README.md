# Quant-Pilot

量化辅助决策与投研系统 — 基于 A 股 ETF 的量化辅助决策与投研系统（信号生成，人工执行；不自动下单）。

> **第一次使用？请先读 [`docs/user_guide.md`](docs/user_guide.md)** —— 从安装、配置、添加 ETF、
> 录入交易到读懂输出的完整手册。

> **状态**: Phase 0.5 与 Phase 1.1 已完成；**Phase 1 研究已完成（P1-M1–M6，2026-11-25）**；**P1.6 研究流水线补齐（M0–M6）已完成**（研究增强包）；Phase 1.5 未启动（需确认）。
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
| `uv run pytest tests/ -q` | 全量测试（751） |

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

## Phase 1 研究功能怎么用（M1–M6，2026-11-25）

> **先说明**：这些是**命令行研究工具**，面板（dashboard）里没有入口；输出用于研究与验证，
> **不生成买入建议、不自动交易**。运行前先 `uv sync`，并确保行情已通过 `uv run daily` 更新
> （当前 19 只 ETF，库内行情截至 2026-09-29）。

### 1) 研究价格：先解决"假跳变"（M1）

拆分/合并/分红会让原始价出现假跳变（如 159928 2021-06-25 原始收益 −74%），直接算因子会得到错误结论。

```powershell
uv run python scripts/materialize_research_prices.py
```

- 输出 `data/cleaned/research_prices/<代码>.parquet` + `_meta.json`，版本形如 `rp:v1:<hash>`。
- `tr_index`：**总收益指数**（首日 100；拆分/合并按官方比例、分红按现金加法）→ **算因子、看长期收益用这个**。
- `adj_open/high/low/close`：只做拆分/合并复权，**不含分红**；`quality_flag` 标记未核验跳变。
- 效果示例：512690 分红日 −27.06% → −0.60%；512100 合并日 +176.27% → +0.99%。
- ⚠️ `tr_index` **不是可成交价格**；回测/账本/面板估值仍用原始价。重跑幂等；数据或事件变化后版本会变。

### 2) 权益事件入账：纸面账户自动处理拆分/分红（M1）

脚本只读 `verified=TRUE` 的 13 条事件，按**事件日 00:00 之前的持仓**计算；拆分/合并 → 份额变动（成本不变），
分红 → 应收（事件日）+ 到账（次一工作日）；同一事件重复运行不会重复入账，失败整体回滚。

```powershell
# 先看会发生什么（默认 dry-run，不写库）
uv run python scripts/apply_equity_to_account.py --account <账户ID>
# 确认后写入纸面账户
uv run python scripts/apply_equity_to_account.py --account <账户ID> --apply
```

- 真实账户必须额外加 `--allow-real`——**真实账户启用 Gate 未触发，请勿使用**，除非你明确要人工入账。

### 3) 因子注册与评估：F1/F2 是否值得用（M2/M3）

- **F1 动量 12-1**：过去 12 个月收益，跳过最近 1 个月；**F2 低波 20**：过去 20 日波动率（越低越好）。
  两者都基于 `tr_index`，月末调仓研究口径。
- 修改因子代码或注册表后，先跑一致性校验（CI 同款）：

```powershell
uv run factor-check
```

- 评估（默认只出报告，不写库）：

```powershell
uv run python scripts/run_factor_eval.py            # dry-run
uv run python scripts/run_factor_eval.py --apply    # 写入 experiments 表
```

- 输出 `data/backtests/factor_eval/<实验ID>/summary.json + timeseries.csv + panel.parquet`；
  实验记录在 DuckDB `experiments` 表（`kind=factor_eval`）。
- **怎么读**：`ic_mean` = RankIC 均值（>0 表示因子值越高、未来 21 日收益越高，F2 已按反向调整）；
  `icir` = IC 均值/波动（本版本不年化）；`group_means` = 3 组平均收益，**单调性比单点 IC 更重要**。
- **当前结论（必须知道）**：F1/F2 在 dev/val/test 三段符号不一致 → **证据不足/不稳定**，
  不能当交易信号使用；测试集已于 M5 一次性运行（见 5)），不要重跑或调参。

### 4) 组合对照与消融：主动策略是否跑赢基准（M4）

```powershell
uv run python scripts/run_portfolio_compare.py            # dry-run
uv run python scripts/run_portfolio_compare.py --apply    # 写 experiments
```

- 8 条实验：B0/B1（固定 SAA 基准）、A（月度研究代理）、A_NO_MACRO / A_NO_ATR / A_EQUAL、F1/F2 Top-5；
  2019 预热，**2020-01-02–2024-12-31 计分**，10 万初始，`legacy_stress` 成本。
- 结果（描述性，不设门槛）：B1 年化 7.72% / B0 4.69% / A −0.24% / A_NO_MACRO 2.46% /
  A_NO_ATR 3.90% / A_EQUAL 1.15% / F1 −3.14% / F2 0.49% → **本样本中无主动策略优于 B1**。
- 报告 `data/backtests/portfolio_compare/P1M4-20200102-20241231-C1c12bb4c/`（comparison.md/json + 各策略 NAV）。
- 口径限制：A 为月度研究代理（月末 ≤T 数据 + T+1 开盘），不是 daily 账户全流程复刻；
  B0/B1 固定 SAA 与 A/F 19 只 ETF 池存在产品范围差异，报告中已披露。

### 5) 一次性测试与稳健性报告（M5）

```powershell
uv run python scripts/run_m5.py freeze        # 测试前写冻结记录（代码/配置/数据版本）
uv run python scripts/run_m5.py neighborhood  # 参数邻域 ±20%（仅 dev/val）
uv run python scripts/run_m5.py cost-stress   # 基线 vs research_stress_2x（仅 dev/val）
uv run python scripts/run_m5.py test          # 测试集一次性；已运行，勿重跑
uv run python scripts/run_m5.py report        # 汇总 M5_REPORT.md
```

- 测试集 2025-01-02–2026-09-29 **只运行一次**（`test_run.json` 标记；未回改参数）：
  F1 IC **+0.0946** / ICIR 0.20，F2 IC **−0.1335** / −0.32（n=19）。
- 测试组合：B0/B1 **13.79%**（B1 未触发再平衡）、A 1.58%、A_NO_ATR 9.37%、
  F1_TOP5 10.73%（回撤 −43.04%）、F2_TOP5 3.96%。
- 邻域（仅 dev/val）：F1 dev 全负、val 全正 → 段间符号翻转；F2 对 Top-N 敏感（Top-4 +1.98%、Top-6 −1.95%）。
- 成本压力：`research_stress_2x`（佣金/滑点/冲击各 2×）下 A **−2.30pp**、F1 −1.10pp、F2 −1.06pp、B0/B1 近似不变。
- 结论：F1/F2 三段符号不一致 → **证据不足/不稳定**；主动策略未超 B0/B1 → **不支持升级**；报告
  `data/backtests/m5/M5_REPORT.md`。若 `test` 检测到 `test_run.json` 会拒绝重跑——这是纪律要求。

### 6) 独立验证与验收（M6）

```powershell
uv run python scripts/run_m6_verify.py        # 只读；报告 data/backtests/m6/
```

- **36 项逐点/逐事件核对全部通过**：F1/F2 各 34,282 点（0 不一致）；RankIC dev/val/test
  全部决策日；Top-5 权重 600/610 点；A/F2 净值各 1,213 日、B0/B1 各 1,212 日；费用 4 项。
- 容差：因子 atol 1e-10 / rtol 1e-9；IC 1e-10；权重 1e-12；净值/费用 0.01 元；超容差退出码 1。
- 验收报告：`docs/phase1-acceptance.md`（P1-R1–R6 对照、spec §8.3 验收清单、支持/限制矩阵）。
- 结论：F1/F2 与主动策略**证据不足/不支持升级**；Phase 1 完成 ≠ 实盘授权，真实账户 Gate 未触发。

### 这些结果在哪里看？

- 面板目前只展示账户/信号与单标的诊断（Phase 0.5/1.1）；**M1–M6 研究结果不在面板中**。
- 直接看报告目录 `data/backtests/`；实验记录在 `experiments` 表（只读查询，勿与账户/建议混淆）。
- 口径边界：执行/估值用原始价；研究因子用总收益序列；回测引擎仍不注入分红/份额事件；真实账户 Gate 未触发。

## 数据问题与操作约束

- **I-09 未调整拆分/权益事件**：历史数据含跳变。已建**权益事件登记表**（`equity_events`，schema v8）与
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

- Phase 0 / 0.5 / 1.1 已完成；**Phase 1 研究已完成（P1-M1–M6，2026-11-25）**，验收报告 `docs/phase1-acceptance.md`；**P1.6 研究流水线补齐已完成（M0–M6）**，验收 `docs/phase1.6-acceptance.md`；Phase 1.5 未启动（需确认）。
- 后续：Phase 1.5（风险/因子归因与策略治理，任务文件 `docs/task-phase1.5.md` 已创建、**未启动**，需用户确认）、Phase 2（可选 ML）、Phase 3（远期）。
- **Gate**：工程 Gate（公式/时序/账本/错误处理）与 P05 验收已完成；**真实账户启用 Gate 未触发** ——
  需账户核对、明确配置、缺陷关闭、前瞻运行证据与用户明确启用，均不随本阶段完成自动满足。
