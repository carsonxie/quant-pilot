# P1.6-M0 起点核对与口径冻结

> **生成**: 2026-12-08 | **状态**: M0 完成；M1 待启动 | **freeze_id**: `b2957a44eef9ee24`
> **范围**: 只读核对 + 口径冻结 + 统一研究计划合并方案；未写业务代码；未动真实账户。
> **依据**: `docs/task-phase1.6.md` v5；`docs/spec.md` §8.3/§8.5；`docs/phase1-acceptance.md`。

## 1. 实测事实（2026-12-08）

| 项目 | 实测 | 说明 |
| :--- | :--- | :--- |
| 最新提交 | `35fc572`（工作区 dirty，M0 文档/settings 未提交） | 不 reset、不丢弃 |
| 全量测试 | **751/751** 通过（81.9s） | 加 `settings.phase16` 后复跑 |
| schema | **v8** | DuckDB 只读查询 |
| 行情 | 19 只 ETF；2019-01-02–2026-09-29；34,282 行 | 约 7.75 年；无债券 ETF |
| 权益事件 | 13 条，全部 `verified` | 研究价格 `rp:v1:84b73c560c57` |
| 研究价格 | 19 标的；max 2026-09-29；13 事件 | `data/cleaned/research_prices/_meta.json` |
| 账户 | **0 账户 / 0 建议 / 0 反馈 / 0 strategy_states** | 执行偏差暂不可评估 |
| 实验 | **22 条**：6 `factor_eval` + 10 `portfolio_compare` + 6 `ablation` | 统一研究计划将新增 P1.6 实验 |
| 标的池 | 宽基 6 / 行业 7 / 跨境商品 6 | 固定池，非全市场 |
| 成本 | `legacy_stress`：佣金 0.075%、滑点下限 0.15%、冲击 0.5%、印花税 0 | 旧压力情景，非校准 |
| 基准 | 初始 10 万；B1 band 5pp；固定 SAA（股 70/金 10/现金 20） | 研究示例，非用户真实 SAA |

## 2. 能力矩阵

| 能力 | 现有实现 | 缺口 | P1.6 批次 |
| :--- | :--- | :--- | :--- |
| 数据/存储 | DuckDB、Parquet、质检、`tr_index`、权益事件 | 无债券 ETF；历史 7.75 年；无 rp:v2 | M5 可选 |
| 指标 | `custom_loop._compute_metrics`：年化/回撤/费用；`nav_metrics`：年化/波动/MDD/换手/费用；`performance.py`：TWR/盈亏核对 | 无 Sharpe/Calmar/回撤恢复/持仓周期/分年度/分品种/零摩擦 | **M1** |
| 日权重 | `BacktestResult.nav` 只有现金/持仓市值/总净值 | **无分品种日权重**；P1.5 也需要 | **M1-02** |
| 信号 | F1 12-1 动量、F2 20 日低波；`technical.py` 有 SMA/MA 偏离/动量/波动/RSI/布林 | 无 F3 波动率调整动量、F4 MA200、F5 反转；无合成 | **M2** |
| 频率 | 因子/A 月末；B1 周度 band；T+1 开盘 | 无日/周/月网格；`custom_loop` 无 buffer band | **M3** |
| 滚动验证 | 固定 dev/val/test；M5 一次性测试；M6 独立验证 36/36 | 无 rolling/expanding；无 purge/embargo | **M4** |
| 成本 | 佣金/最低收费/滑点/冲击；2× 压力 | 无零摩擦对照、无 break-even | **M1/M5** |
| 独立验证 | `independent_verify.py` + `run_m6_verify.py`（36 项） | 新指标/信号/频率/滚动需扩展 | **M6** |
| 面板 | 账户与信号、单标的诊断 | 无归因/治理视图（P1.5） | P1.5 |

## 3. 已冻结决策

| 编号 | 决策 |
| :--- | :--- |
| D1 | 指标模块 `src/backtest/metrics.py` + `scripts/run_metrics_report.py` |
| D2 | 日频算术收益、252 年化、rf 默认 0；Sharpe 日超额 |
| D3 | 零摩擦反事实（同目标/期间跑零成本）vs 基线；披露路径差 |
| D4 | F3 波动率调整动量 60（`(TR/TR_{t−60}−1)/σ20`）；F4 `tr_index` MA200；F5 反转 5 |
| D5 | 合成 F1/F2/F5 截面 rank 等权；F3/F4 独立/门控；相关性披露、不选优 |
| D6 | 日/周/月；T+1 开盘；buffer 2pp/5pp；因子 ATR 关、A ATR 开；退出优先 |
| D7 | 滚动 3 年训练/1 年测试/步长 1 年；固定参数；purge 21 日 |
| D8 | Phase 1 + P1.6 统一研究计划；2025–2026 已观察；2026-10+（rp:v2）前瞻 |
| D9 | 零摩擦/legacy/2×；break-even `k∈[0,10]`、tol 1e-4；不称校准 |
| D10 | 全网格报告、披露总数、不选最优格、不据此升级/降权 |

Q1–Q6 均已确认：统一研究计划；先不改池；`metrics.py`；零摩擦双跑；频率只做因子/合成分；P1.6 先、P1.5 后（不并行）。

## 4. 统一研究计划合并方案（M0-05）

- **合并对象**：Phase 1 的 F1/F2 与 P1.6 的 F3–F5；同一面板、同一日期、同一 rank 预处理、同一评估器。
- **历史标注**：Phase 1 的 `factor_eval`/`portfolio_compare` 结果保留为历史；P1.6 **不拼接**旧结果，M2-06 统一重跑并生成新实验 ID。
- **实验 ID 约定**：
  - `P16-EVAL-<factor>-<split>-H21-C<codehash>`
  - `P16-METRICS-<run>-C<codehash>`
  - `P16-FREQ-<run>-C<codehash>`
  - `P16-ROLL-<run>-C<codehash>`
  - `P16-COST-<run>-C<codehash>`
  - 旧 `P1M3-*`/`P1M4-*`/`P1M5-*` 保持历史，不覆盖。
- **主分析**：月频、无 buffer、`legacy_stress`、F1–F5 + 合成分；频率/buffer/成本为次要稳健性。
- **滚动稳定性**：3 年训练/1 年测试/步长 1 年；2022–2024 折；2025–2026 已观察；purge 21 日。
- **前瞻 OOS**：2026-10+ 新数据，`rp:v2` + 事件重核验；数据足够后一次性运行；不延长 rp:v1。
- **P1.5**：P1.6 完成后再启动；P1.6-M1-02 日权重导出供其复用。

## 5. 冻结产物

| 产物 | 路径 |
| :--- | :--- |
| 冻结记录 | `data/backtests/phase16/m0/freeze.json`（freeze_id `b2957a44eef9ee24`） |
| 审计原始数据 | `data/backtests/phase16/m0/audit_raw.json` |
| 配置新增 | `config/settings.yaml` → `phase16`（研究参数，不改 live 交易参数） |
| 任务文件 | `docs/task-phase1.6.md` v5 |

## 6. M0 状态与下一步

- M0-01 任务文件 ✅
- M0-02 起点核对/能力矩阵 ✅
- M0-03 Q1–Q6 确认 ✅
- M0-04 口径/配置冻结 ✅（`settings.phase16` 已加；751 测试通过）
- M0-05 统一研究计划合并方案 ✅
- **M0 完成；M1 2026-12-09；M2 2026-12-10；M3 2026-12-11；M4 2026-12-12；M5 2026-12-12 完成**：指标/零摩擦/日权重；F3–F5 注册与 F1–F5 统一评估；日/周/月 + buffer；滚动稳定性（2022–2024 折 + 2025–2026 已观察）；成本情景/break-even；见 `docs/task-phase1.6.md` M1–M5 与 `data/backtests/phase16/{metrics,signals,frequency,rolling,cost}/`。

## 7. 风险与开放问题

| 风险 | 处理 |
| :--- | :--- |
| 2025–2026 已被 Phase 1 看过 | 统一计划降级“已观察”；主证据=滚动稳定性；新数据 rp:v2 前瞻 |
| F3/F4 与 F1/F2 相关 | 相关性矩阵；>0.8 只标注非独立；不选优 |
| 0 真实账户 | 执行偏差 `not_evaluable`；P1.5 再处理 |
| 债券 ETF 整手粒度 | 可选；100 份×百元≈10% NAV，2pp buffer 无意义；需提高资金/单独规则 |
| 日频换手爆炸 | buffer + 成本对照；全网格、不选最优 |
| 指标口径与旧 `nav_metrics` 不一致 | M1-06 交叉核对；MDD 符号/换手口径预注册 |
