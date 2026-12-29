# 四阶段 SOP 工时、精确 Decimal 算术、SAMPL 与无损压包规范

## 1. 四阶段 SOP 墙钟工时核算模型

实验单班耗时严禁只算核心反应或过滤时段，必须按四阶段墙钟时间以 `Decimal` 逐项累加：
1. **`setup`（准备与校准）**：开机预热、基线平衡、纯水通量校准、配液装样；
2. **`active`（运行与保温）**：连续过滤、反应恒温、样品采集或暴露时长 `H`；
3. **`teardown`（冷却与清洗）**：降温卸压、CIP 碱酸清洗、拆机消毒与废液复位；
4. **`qc_turnaround`（质控与周转）**：空白复测、数据核签与班次交接。

算式示例：`schedule_total_hours = setup(1.5) + active(15.0) + teardown(2.0) + qc_turnaround(1.0) = 19.5 h > 18.0 h` → 立即判定超单班预约上限硬阻断（`SOP_4STAGE_SCHEDULE_EXCEEDED`），并给出定量整改余量（缩短运行至少 `1.5 h` 或拆班预约）。若方案自带声明总时长与四阶段之和相差超过 `0.05 h`，标记算术矛盾。

## 2. 精确预算、预约窗与有限参数域

- **预算核验**：支持明细加总（校验 `|Σ分项 - declared_total_cost| <= 0.05`）与费率卡推导（`machine_hours × instrument_rate_per_hour + sample_count × (reagent + consumable) + setup_fee`），全部使用 `decimal.Decimal` 杜绝浮点误差。
- **预约窗口**：`booking_windows = ceil(sample_count / samples_per_window)`，核对 `<= max_booking_windows`。
- **参数域与 SOP 原文回退**：优先采用 JSON `parameter_domains`（区间、以 `min` 为锚点的步长网格、`safety_ceiling`、`linear_couplings` 与 `mutual_exclusions`）；同时扫描 SOP 文本中的“不得超过 / 范围 / 不得同时使用”条款作为回退硬界，并支持物理单位换算及 `unit_inconsistent` 拦截。

## 3. CONSORT 2025 / ARRIVE 2.0 与 SAMPL 统计严格性

- **偏倚与功效要素**：核查空白/阴性对照、阳性/参比对照、随机化顺序、盲法评估、生物学重复与技术重复隔离，以及样本量功效四元组（`alpha`、`1-beta`、`effect_size`、`attrition`）。未提及一律标 `not_reported`。
- **SAMPL 五元组红线**：当方案含统计计划或假设检验指标时，强制拦截裸写 `NS` / `not significant` 与阈限型 `p < 0.05` / `p < 0.01`（仅允许 `p < 0.001`）；检查前提检验（Shapiro-Wilk / Levene）、检验统计量及自由度 `df`、精确双侧 `p`、标准化效应量 + `95% CI` 与多重比较校正（BH-FDR / Holm）。

## 4. 无损压包铁律（`<= 21,500 B`）与叙事-JSON 阻断同步

- `result.json` 必须使用紧凑序列化 `separators=(',',':')` 且总字节不超过 `21,500 B`（硬顶 `22,528 B`）。
- **严禁破坏保护字段**：压缩过程仅允许去除缩进空白、去重完全重复条目、外置非契约诊断日志（`debug_trace` / `run_log` 至 `/app/work/audit_overflow.json`）及折叠非受保护冗余空格；**绝对禁止删除或截断任何 `quote`、`locator`、`evidence`、`required_condition`、`basis`、`verdict`、`blockers`、`hard_blockers` 或 `output_contract` 键**。
- **叙事与结构化一致**：核查阶段交叉比对 `.md` 报告与 `result.json` 阻断项，确保报告指出的全部硬阻断均完整落入 JSON，且对正常完成的可解案例绝不自贬为 `status="partial"`。
