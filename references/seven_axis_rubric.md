# 九项约束核查体系、结论口径与五态资源规范

## 1. 七大维度九项检查点判定表（严格隔离 `not_reported` / `missing` 与 `satisfied`）

核心目录见 `assets/review_catalog.json`；若案例 `case.json` 自带自定义 `checklist`，优先采用案例项并自动补齐缺失核心维度，同时记录 `checklist_source`。同一检查点存在多条线索时，严格按最不利优先序归并：**`conflict > missing > conditionally_satisfied > not_reported > satisfied`**。

| 项码 | 约束类别 | 判定 `satisfied` 最低门槛 | 非满足情形与默认严重度 |
|---|---|---|---|
| `CHK-01` | 假设与变量 | 可证伪假设、受控自变量、因变量与量化主要终点同时明确 | 仅写其一→`conditionally_satisfied`；全缺→`missing`（`major`） |
| `CHK-02` | 对照与统计设计 | 阴性/空白对照与阳性/参比对照齐备；临床/功效试验符合 CONSORT 2025 / ARRIVE 2.0 且无 SAMPL 违规；理化台架满足空白/参比、平行重复与量化验收判据 | 明示不设对照→`missing`（`major`）；SAMPL 裸 `NS` 或 `p<0.05`→`conflict`（`major`）；缺部分对照或功效要素→`conditionally_satisfied` |
| `CHK-03` | 设备状态与机时 | 点名仪器均命中台账、`available` 且占用机时 `<=` 单机 `available_hours` | `unavailable`/超单机机时→`conflict`（`blocker`）；`outsourceable`/`procurement_required`→`conditionally_satisfied`；缺台账或未匹配型号→`not_reported` |
| `CHK-04` | 材料耗材与配件 | 试剂、耗材、色谱柱与定制件规格及在库数量覆盖需求 | `unavailable`→`conflict`（`blocker`）；`procurement_required`→`conditionally_satisfied`；缺台账→`not_reported` |
| `CHK-05` | 样本来源与容量 | 原文明示 `样本数 × 组数 × 重复数 <=` 在库可得量，保存条件清晰 | 库存不足→`conflict`（缺口 `>50%` 或全版超库升格 `blocker`，单版 `<=50%` 为 `major`）；数字或库存缺省→`not_reported` |
| `CHK-06` | 排期工时与经费 | 步骤分相/四阶段 SOP 工时合计与声明一致且 `<=` 时间窗上限，预约窗 `<=` 上限，Decimal 经费 `<=` 预算上限 | 超限或加总矛盾→`conflict`（多版本超硬上限或单版超窗 `>50%` 为 `blocker`）；无时间窗→`not_reported`；全无时长→`missing` |
| `CHK-07` | 伦理与安全合规 | 经分句否定过滤无受控触发项，或已持覆盖本方案的有效 IRB/IACUC/EHS 批件编号 | 审批被拒→`conflict`（`blocker`）；触发但完全未声明→`not_reported`（`blocker`）；审批中→`conditionally_satisfied`（`major`） |
| `CHK-08` | 有限参数域与耦合 | 参数经单位归一后符合区间、离散集、步长网格、硬件/材料/安全上下限及全部耦合互斥式 | 越界、偏离网格、耦合/互斥违规或量纲不兼容→`conflict`（安全/硬件硬界及多版本越界为 `blocker`）；恰贴 `safety_ceiling`→`conditionally_satisfied`；缺参数域→`not_reported`；全无数值参数→`missing` |
| `CHK-09` | 风险识别与降级 | 同时列明典型运行风险（故障/污染/漂移/货期延误）与量化降级阈值、替代路径及转人工停机节点 | 只有风险缺处置→`conditionally_satisfied`；全缺→`missing`（`major`） |

## 2. 四级综合结论、定量评分与严重度分级

- **综合结论口径**：
  - **`feasible`（可行）**：九项全部 `satisfied` 且零硬阻断。
  - **`conditionally_feasible`（有条件可行）**：无未闭环 `blocker`（多版本场景至少存在 1 个零硬阻断候选版），但存在至少一项非 `satisfied` 检查点或待办前置条件；必须输出可执行 `required_conditions`。
  - **`infeasible`（不可行）**：至少一项 `blocker` 未满足（伦理被拒或未声明、关键设备不具备、样本缺口 `>50%`、安全/硬件硬界越界），或多版本场景下全部候选版均命中硬阻断。
  - **`insufficient_evidence`（信息不足）**：缺少可读方案材料或输入为空 `{}` 时的降级结论，不强行判可行/不可行。
- **计数与评分一致**：`verdict_summary.counts.total == len(checklist)`，`len(findings) ==` 非 `satisfied` 条目数；分类等权分值按 `satisfied=100 / conditionally_satisfied=60 / not_reported=50 / missing=40 / conflict=0` 汇总，存在未满足 `blocker` 或 `infeasible` 裁决时总分封顶 `59.9`。
- **四级严重度**：`blocker`（阻断开工：伦理被拒/未申报、核心设备不具备、样本缺口 `>50%`、硬上限越界）、`major`（影响结论或须修订：不设对照、一般参数/样本缺口、审批中、待采购/外协）、`minor`（影响复现性：单位不全、豁免确认）、`info`（已满足项提示）。

## 3. 五态资源分类与伦理安全审批路径

- **五态隔离**：`available`（已具备，在库可用）、`outsourceable`（可外协，须提前锁定共享/外部平台排期）、`procurement_required`（需采购，须核验单价与货期早于开工日）、`unavailable`（不具备/停机/报废/待校准，核心项直接判该版 `infeasible`）、`not_reported`（台账缺载或未匹配型号，绝不推定为 `available`）。
- **分句否定过滤**：对“不涉及人体受试者/临床样本/实验动物，无需 IRB/IACUC”等否定子句严格排除，仅对真实非否定触发项生成对应 `approval_tier`（`IRB` / `IACUC` / `EHS`）、必备送审材料、预估周期及当前批件状态。
