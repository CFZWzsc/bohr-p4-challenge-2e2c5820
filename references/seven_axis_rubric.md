# 七维实验可行性核查量表与四态资源口径

## 1. 七类约束判定矩阵（严格隔离 `not_reported` 与 `satisfied`）

| 轴码 | 约束维度 | 判 `satisfied` 门槛 | 缺项或违规处置 |
|---|---|---|---|
| `AX-01` | 假设与变量 | 明确给出可证伪假设，且自变量、因变量与量化终点成对绑定 | 仅具备半项→`conditionally_satisfied`；原文缺席→`not_reported` |
| `AX-02` | 对照与统计设计 | 空白/阴性对照与阳性/参比对照齐备；符合 CONSORT 2025 / ARRIVE 2.0（随机化、盲法、生物学/技术重复区分、四要素功效计算）且无 SAMPL 违规 | 缺功效或偏倚控制→`conditionally_satisfied`；裸 `NS` 或 `p<0.05`→`violated`；全缺→`not_reported` |
| `AX-03` | 设备与材料 | 核心设备、配件、耗材与样本均命中台账并处 `available` 态，库存量覆盖需求 | `procurement_required`/`outsourceable`/`not_reported`→`conditionally_satisfied`；`unavailable` 或样本缺口 `>50%`→`violated`（`blocker`） |
| `AX-04` | 时间与成本 | 四阶段 SOP 墙钟总工时 `<=` 单班预约上限、预约窗数 `<=` 上限且 Decimal 总经费 `<=` 预算上限 | 任一硬上限越界或明细加总矛盾→`violated`（`blocker`）；缺限额→`not_reported` |
| `AX-05` | 参数范围 | 全部设定参数落在有限参数域、步长网格、SOP 文本上限及耦合互斥约束内，量纲一致 | 越界、单位不可换算或触发互斥→`violated`（`blocker`）；恰贴安全上限→`boundary_warning` |
| `AX-06` | 风险与异常处置 | 明确列出典型故障/漂移/污染风险，并绑定量化降级阈值与转人工节点 | 只有风险描述缺降级阈值→`conditionally_satisfied`；未提及→`not_reported` |
| `AX-07` | 伦理与安全合规路径 | 无受监管触发项，或已持有效 IRB/IACUC/EHS 批件编号 | 审批中→`conditionally_satisfied`；触发但未申报→`not_reported`；审批被拒→`violated`（`blocker`） |

## 2. 设备与材料四态分类规则

- **`available`（已具备）**：本实验室在库可用，且可用机时/数量满足方案需求。
- **`outsourceable`（可外协）**：需依托校级共享平台或第三方机构检测，须核验外协排期周期与费用。
- **`procurement_required`（需采购）**：在库不足或待订购，须明确货期并写入开工前置条件。
- **`unavailable`（不具备）**：停机、报废、停产或本单位无法获取，若为核心组件直接判该候选版本 `infeasible`。
- **`not_reported`（台账未载）**：方案点名但台账缺行，绝不推定为 `available`，必须列入人工核实清单。

## 3. 伦理与安全审批路径要素

当方案触及人体受试者/临床标本/个人隐私（`IRB`）、脊椎动物实验（`IACUC`）或强酸强碱/有毒易燃/承压容器/生物安全因子（`EHS`）时，输出必须完整列明：
1. 对应审批层级（`approval_tier`）；
2. 必备送审材料清单（`required_documents`，如方案申请表、知情同意书、3Rs 说明、SDS 危化档案、废液处置规程）；
3. 预估审查周期（`estimated_lead_time`，若原文未载则诚实标注 `not_reported_confirm_with_compliance_office`）；
4. 当前审批状态（`approved_with_id` / `pending` / `not_reported` / `rejected`）。

## 4. 前瞻认识论红线与证据核验

- 本评估属于开工前条件核查，**严禁**将计划情景写成已完成湿实验、已取得未来实测响应、已锁定供应商实时商业报价或已代为签发伦理/安全正式批件。
- 每条非满足判定与阻断结论必须绑定精确 `locator`（如 `tff_ceramic_sop.md#L12`、`facility_inventory.csv#row=4`、`case.json#/parameter_domains/tmp_bar`）及原文连续逐字 `quote`，禁止改写拼凑。
