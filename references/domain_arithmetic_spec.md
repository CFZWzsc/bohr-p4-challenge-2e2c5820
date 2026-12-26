# 离散参数域与精确 Decimal 资源算术规范

本模块全部数值运算采用 `decimal.Decimal` 精确求值，拒绝二进制浮点误差，所有判定均输出人工可逐项复核的显式算式。

## 1. 前瞻费率、机时与预约窗口算术

1. **三类成本核算结构自适应**：
   - **明细加总态（`line_items` / 分项成本键）**：当候选方案给出分项明细（如 `instrument_cost`、`reagent_cost`、`consumable_cost`、`setup_fee`、`outsourcing_cost`）时，精确核验 `|Σ(分项) - total_cost| <= 0.05`；不一致即记为算术冲突阻断。
   - **台账单价联动态**：当方案指定各仪器占用工时或耗材用量且台账含 `hourly_rate` / `unit_price` 时，按各资源实际费率累加并计入固定准备费。
   - **标准前瞻费率卡公式**：
     - `machine_hours = fixed_setup_hours + sample_count × hours_per_sample`（无固定准备工时时 `fixed_setup_hours = 0`）
     - `instrument_cost = machine_hours × instrument_rate_per_hour`
     - `supply_cost = sample_count × (reagent_cost_per_sample + consumable_cost_per_sample)`
     - `total_cost = instrument_cost + supply_cost + (setup_fee if sample_count > 0 else 0)`
2. **预约窗口与容量上限**：
   - 当 `samples_per_window > 0` 且 `sample_count > 0` 时：`booking_windows = ceil(sample_count / samples_per_window)`。
   - 同时核对三道容量红线：`total_cost <= budget_limit`、`machine_hours <= schedule_limit_hours`、`booking_windows <= max_booking_windows`，以及单台仪器 `occupied_hours <= available_hours`。

## 2. SOP 步骤分相工时与样本容量算式

- **三相工时拆解**：仅提取方案步骤行明示的时长与单位（`s/秒`、`min/分钟`、`h/小时`、`d/天`），折算为小时并归入 `设备占用`、`人工操作`、`等待周期` 三相；自动剔除“总周期/时间窗/单样耗时/判读阈值”汇总行以免重复计入。若方案声明总工时与分项和偏差 `> 0.1 h`，标记算术矛盾。
- **样本需求与缺口分级**：按明示数字计算 `required = 样本数 × 组数 × 重复数`（缺省维度按 `1` 并在算式中显式标注，不臆补经验值）；与样本台账在库总量 `available` 比较，若 `required > available` 且缺口率 `(required - available) / required > 0.5`，严重度升为 `blocker`。

## 3. 五层离散参数域与耦合互斥检验

1. **物理量纲归一**：覆盖温度（`°C/K/°F`）、时间（`s/min/h/d`）、体积（`µL/mL/L`）、质量（`ng/µg/mg/g/kg`）、压力（`Pa/mbar/kPa/bar/MPa/psi`）、长度（`nm/µm/mm/cm`）、功率（`µW/mW/W`）、能量（`µJ/mJ/J`）与电流密度；量纲不兼容立即判 `unit_inconsistent`。
2. **离散集合与闭区间**：若定义 `allowed_values` 则须精确命中离散值；若定义 `[min_val, max_val]`（支持负数温区如 `[-25, -15]`）则须落入闭区间。
3. **基准锚点步长网格**：当 `step_size > 0` 时，优先以 `min_val`（次选 `hardware_floor`，均无时取 `0`）为唯一合法起点锚点 `anchor`，检验 `(value - anchor) mod step_size == 0`（容差 `1e-9`），杜绝负数奇数起点被 `0` 锚点误放行。
4. **硬件/材料/安全硬阈值**：逐一比对 `hardware_floor`、`hardware_ceiling`、`material_ceiling`、`safety_ceiling`；严格越界构成硬阻断，恰处 `safety_ceiling` 临界值则附加现场安全复核条件。
5. **多参数耦合与互斥**：对线性耦合不等式（如 `a + 1.5 * b <= 145`）及多条件布尔互斥逐条代入求值，违规时输出精确数值见证。
