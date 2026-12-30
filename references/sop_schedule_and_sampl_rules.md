# 工时排期、样本容量、精确 Decimal 经费与参数域求解规范

## 1. 只用输入明示数字与双模式工时核算

所有数值估算严格基于输入明示数字，全部采用 `decimal.Decimal` 精确计算并输出可独立复算的 `formula`；缺失数字一律保留 `null` 并标 `not_reported`，绝不凭经验补造。

1. **模式 A — 四阶段 SOP 墙钟工时**（适用于带 `stage_hours` 或四阶段 SOP 的方案）：
   - `schedule_total_hours = setup（准备校准） + active（运行保温） + teardown（冷却清洗 CIP） + qc_turnaround（质控周转）`
   - 核对 `schedule_total_hours <= shift_booking_ceiling_hours / schedule_limit_hours / time_window_h`，并与 `declared_total_hours` 交叉比对（偏差 `> 0.05 h` 判 `SCHEDULE_ARITHMETIC_MISMATCH`）。
2. **模式 B — 步骤分相工时提取**（适用于单版本文本协议如 `protocol.md`）：
   - 提取步骤行明示时长与单位（`s/秒`、`min/分钟`、`h/小时`、`d/天`）折算为小时，按关键词归入 **设备占用 / 等待周期 / 人工操作** 三相并逐项相加；
   - 自动跳过“总时长/总周期/时间窗/判读标准/验收阈值”行防止重复计入；与声明总时长偏差 `> 0.1 h` 记算术冲突。
3. **模式 C — 费率卡机时与单机容量**：
   - `machine_hours = fixed_setup_hours + sample_count × hours_per_sample`；
   - 同时核对 `machine_hours <= schedule_limit_hours`、合同 `available_hours` 以及单台已匹配仪器的 `available_hours`（超限即判 `INSTRUMENT_HOURS_EXCEEDED`）。

## 2. 样本容量与预约窗口算式

- **样本需求公式**：`required = 样本数 × 组数 × 重复数`；未写组数或重复数时按 `1` 处理并在公式中显式展示（如 `12 × 1 × 3 = 36`），支持从协议正文与 `case.json#/samples` 提取；可得量取样本库存行 `quantity` 合计。
- **缺口定级**：`available >= required` → `sufficient`；不足且缺口 `<= 50%` → 单版本判 `major` 冲突（多版本场景淘汰超库候选版）；缺口 `> 50%` → 直接升格 `blocker`。
- **预约窗口**：`booking_windows = ceil(sample_count / samples_per_window)`，须满足 `<= max_booking_windows`。

## 3. 精确 Decimal 经费与费率卡别名归一

- **明细加总**：当方案给出 `cost_items` / `line_items`（`instrument_cost`、`reagent_cost`、`consumable_cost`、`setup_fee`、`outsourcing_cost` 等）时，校验 `|Σ分项 - declared_total_cost| <= 0.05` 且 `<= budget_limit`。
- **费率卡推导**：兼容 `instrument_rate_per_hour / hourly_rate`、`reagent_cost_per_sample / reagent_gas_per_sample / gas_cost_per_sample`、`consumable_cost_per_sample / consumable_per_sample`、`setup_fee / fixed_setup_fee`，按 `machine_hours × rate + sample_count × (reagent + consumable) + setup_fee` 精确核算并输出 `cost_formula`；额外需采购配件单价单列为 `extra_procurement_cost` 以便决策参考而不污染费率卡总额。

## 4. 有限参数域、量纲归一、耦合互斥与 SAMPL 门禁

- **同义名与量纲转换**：对中英文参数名做同义归一（如 `柱温 -> column_temp`、`流速/流量 -> flow_rate`、`进样量 -> injection_volume`、`跨膜压 -> tmp_bar`、`压力`、`温度`、`pH`、`浓度`、`转速`）；先执行精确物理量纲换算（时间、压力、体积、质量、长度、流速、速度、能量、功率、电流密度、温度 `°C/K/°F`），维度不兼容立即判 `unit_inconsistent`。
- **五层边界校验**：
  1. 离散枚举 `allowed_values / values / allowed / levels`；
  2. 闭区间 `[min/min_val, max/max_val]`（支持负数温区）；
  3. 硬件/材料/安全上下限（`hardware_floor / safety_floor`、`safety_ceiling / hardware_ceiling / material_ceiling`；严越为 `blocker`，恰贴 `safety_ceiling` 记 `boundary_warning`）；
  4. 离散步长网格 `step / step_size`（以 `min/min_val` 及显式 `hardware_floor` 为合法物理锚点，容差 `1e-9`）；
  5. 多参数线性耦合（`coupled_constraints / linear_couplings`）与参数-资源互斥（`mutual_exclusions`），叠加 SOP 正文上下限条款回退扫描。
- **统计与质控严格性**：仅当存在推断统计或生物医学/功效试验语境时触发 CONSORT 2025 / ARRIVE 2.0 与 SAMPL 五元组（禁裸 `NS` 与阈限 `p<0.05/0.01`，仅放行 `p<0.001`）；理化工程台架方案自动切换台架空白/参比与平行重复质控口径。
