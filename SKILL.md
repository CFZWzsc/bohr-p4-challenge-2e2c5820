---
name: exp-feasibility-seven-axis-auditor
description: 面向科研开工前单版本与多版本实验方案可行性复核的九项门禁审计技能：离线解析 case.json / input.json、task.md 及多格式方案、SOP、设备耗材台账、前瞻费率预约条款与有限参数域，以精确 Decimal 核算四阶段 SOP 墙钟工时、步骤分相时长、单机机时、预约窗口、样本容量与经费边界，并输出带原文定位回读校验、机器 verification 清单、无 raw JSON 脏块的中文审查报告与无损压控 <=21.5 KB 的 /app/output/result.json。
---

# 实验方案九项可行性门禁审计引擎（Exp-Feasibility Auditor）

## 1. 适用范围、前瞻边界与排除场景

- **核心用途**：在湿实验或台架试验开工前，对单版本协议或多版本候选计划（如 `v1/v2/v3`）执行逐条可复核的可行性审查。按设备、材料、样本、排期与经费、伦理安全、有限参数域及风险异常九项检查点核对原文与台账，给出 `satisfied / conditionally_satisfied / missing / conflict / not_reported` 判定、逐字原文定位、严重度、需补前置条件与可执行综合裁决。
- **适用条件**：
  - 输入至少包含一份可读方案材料（Markdown/Text/CSV/TSV/JSON/YAML/DOCX/XLSX/PDF）或 `case.json` 内嵌方案；
  - 需区分五态资源就绪度并在时间、样本、经费、离散参数域与合规路径下产出可复算结论。
- **不适用场景（严禁越界）**：
  - 仅要求润色文字、翻译或排版，无可行性评估需求；
  - 纯扫描影像 PDF 且无文本层（本技能不做 OCR，无法提取时如实记入 `uncertainty`）；
  - 联网检索供应商实时报价、货期或最新法规（本技能严格离线、确定性运行）；
  - 代替 IRB/IACUC/EHS 委员会出具批件，或臆造库存数量、实测响应与 SOP 条款。
- **前瞻认识论红线**：本审查仅限开工前条件论证，**严禁**宣称已完成实际湿实验、已取得未来实测数据、已锁定实时商业报价或已获正式批复；所有未决项均写入 `required_conditions`、`confirmation_items` 与 `uncertainty`。

## 2. 防空转禁令、三态输入形态与多案例支持

- **硬性防空转铁律**：
  - 严禁对 `/skills/weekly-skill/` 调用 `list_dir`，严禁读取 `scripts/*.py`、`scripts/feasibility_gate_lab/*.py` 或 `references/*.md` 源码；
  - 严禁运行 `python3 -c`、`cat`、`sed`、`grep`、`ls`、`head`、`find`、bash heredoc（`<<'EOF'`），严禁在 `/app/work` 或 `/app/output` 编写临时脚本；如需润色产物，**只允许使用 `write_file`**。
- **三种输入形态全兼容**（可选第三方解析库均以 `try/except ImportError` 包裹并配纯标准库回退）：

| 输入形态 | 调用方式 | 调度与写盘规则 |
|---|---|---|
| 单个案例文件 | `--case /input/case.json --output /app/output/result.json` | 读取该案例及其同目录材料，写盘 `result.json` 与配套报告/核查表 |
| 案例目录 | `--input /input --work /app/work --output /app/output` | 自动定位 `case.json`/`input.json`、协议文档、SOP 与台账表 |
| 环境多案例 | `environment/cases/<CASE>/input.json`（含 `interface-example*`） | 主目标写 `/app/output/result.json`，其余写 `/app/output/cases/<case_id>.json` 并于 `multi_case` 汇总 |

- **诚实状态机**：常规可解案例按 `output_contract.status` 允许枚举填写正向完成态（`completed` / `answered` / `complete` / `success`），同步记录 `case_status` 与 `status_reason`；**绝不因辅助 PDF 损坏将已完成主方案自贬为 `partial`**；仅在路径缺失、空 `{}` 或全部主材料不可读时如实降级。

## 3. 三轮抗空转执行流（恒退出码 0，stdout <= 2,048 B）

### 第 1 轮：一键求解并落盘完整交付物（`oneshot`）
```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py oneshot --input /input --work /app/work --output /app/output
```
等价支持单文件与离线自检入口：
```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py oneshot --case /input/case.json --output /app/output/result.json
python3 -B /skills/weekly-skill/scripts/run_skill.py --selftest
```
首轮即离线完成输入发现、九项核查、单/多版本 `Decimal` 工时经费与参数耦合求解、原文引文回读校验与无损压包，写出合法 `/app/output/result.json`、无 raw JSON 脏块的中文评估报告、全部契约 `.csv`/`.json` 路径产物，以及 `/app/work/feasibility_brief.md` 与 `/app/work/source_lines.txt`。

### 第 2 轮：单次并行通读两文并按需 `write_file` 精修
在同一轮仅调用 `read_file` 并行读取 `/input/case.json` 与 `/app/work/feasibility_brief.md`：
- 核对各版裁决、精确算式、耦合见证、逐项定位与契约交付文件名；
- **仅当存在案例特有的专业权衡或特殊契约补充细节时**，直接调用 `write_file` 精修报告或 `/app/output/result.json`；若首轮产物已完整覆盖全部细节，直接进入第 3 轮。

### 第 3 轮：非破坏性终审核链并立即停止（`audit --autofix`）
```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py audit --input /input --work /app/work --output /app/output --autofix
```
自动校验 `case_id`、`output_contract` 覆盖率、引文回读（`>= 0.88` 空白/标点微差自动贴齐）、叙事报告与 JSON 阻断同步、前瞻诚实边界及 `<= 21,500 B` 无损压包。回显 `"ok": true` 后**立即停止一切工具调用**，直接输出简明中文审查结论。

## 4. 七大约束九项核查体系（`CHK-01` 至 `CHK-09`）

默认九项目录位于 `assets/review_catalog.json`；案例自带 `checklist` 时优先采用并自动补齐缺失核心维度，同时记录 `checklist_source`。同项多条线索按最不利次序归并：**`conflict > missing > conditionally_satisfied > not_reported > satisfied`**；原文未写或台账缺行绝不默认满足。

| 项码 | 约束类别 | 判定 `satisfied` 门槛 | 非满足情形处置与专业红线 |
|---|---|---|---|
| `CHK-01` | 假设与变量 | 可证伪假设、自/因变量与量化终点成对绑定（跳过标题行） | 缺一→`conditionally_satisfied`；全缺→`missing`（`major`） |
| `CHK-02` | 对照与设计 | 阴性/空白与阳性/参比双对照齐备；临床/功效试验符合 CONSORT 2025 / ARRIVE 2.0 且无 SAMPL 违规；台架满足空白/参比与验收判据 | 明示不设对照→`missing`；SAMPL 裸 `NS` 或 `p<0.05`（仅放行 `p<0.001`）→`conflict`；缺部分对照/功效四元组→`conditionally_satisfied` |
| `CHK-03` | 设备与机时 | 点名型号命中台账、`available` 且机时 `<=` 单机 `available_hours` | `unavailable`/待校准/超单机机时→`conflict`（`blocker`）；外协/采购→`conditionally_satisfied`；无清单或未匹配型号→`not_reported` |
| `CHK-04` | 材料与耗材 | 试剂、耗材、色谱柱与配件规格及库存覆盖消耗 | `unavailable`→`conflict`（`blocker`）；`procurement_required`→`conditionally_satisfied`；无台账→`not_reported` |
| `CHK-05` | 样本容量 | 原文明示 `样本数 × 组数 × 重复数 <=` 在库总量 | 不足→`conflict`（缺口 `>50%` 或全版超库为 `blocker`，单版 `<=50%` 为 `major`）；数字或库存缺省→`not_reported` |
| `CHK-06` | 排期与经费 | 分相/四阶段 SOP 工时与声明一致且 `<=` 时间窗，预约窗与 Decimal 经费在限额内 | 超限或加总矛盾→`conflict`（多版越界或超窗 `>50%` 为 `blocker`）；无时间窗→`not_reported`；无时长→`missing` |
| `CHK-07` | 伦理与安全 | 经分句否定过滤（跳过“不涉及人体/动物、无需 IRB/IACUC”）无触发项，或已持有效批件编号 | 被拒→`conflict`（`blocker`）；触发未声明→`not_reported`（`blocker`）；审批中→`conditionally_satisfied` 并列审批层级/材料/周期 |
| `CHK-08` | 有限参数域 | 单位换算后落在区间、离散集、步长网格、软硬上下限与耦合互斥式内 | 越界、偏离网格、耦合/互斥冲突或量纲不兼容→`conflict`；恰贴 `safety_ceiling`→`conditionally_satisfied`；缺域→`not_reported`；无参数→`missing` |
| `CHK-09` | 风险与异常 | 故障、污染、漂移、批次差异或货期延误均绑定量化降级阈值、替代路径与转人工节点 | 只有风险缺处置→`conditionally_satisfied`；全缺→`missing`（`major`） |

详尽细则分载于 `references/seven_axis_rubric.md`、`references/sop_schedule_and_sampl_rules.md` 与 `references/contract_and_evidence_spec.md`。

## 5. 四级结论、严重度、算式口径与多版本择优

### 5.1 四级结论、计数一致与四级严重度
- **`feasible`（可行）**：九项全满足且零硬阻断。
- **`conditionally_feasible`（有条件可行）**：无未闭环 `blocker`（多版本场景至少存在 1 个零硬阻断版本），存在非 `satisfied` 项或待办条件，必出 `required_conditions`。
- **`infeasible`（不可行）**：至少一项 `blocker` 未满足，或多版本全员命中硬阻断。
- **`insufficient_evidence`（信息不足）**：无可读方案材料或输入为空 `{}`。
- **严格一致性**：`verdict_summary.counts.total == len(checklist)`，`len(findings) ==` 非满足项数；等权总分在存在未满足 `blocker` 时上限封顶 `59.9`。
- **严重度分级**：`blocker`（阻断开工：伦理被拒/未申报、关键设备不具备、样本缺口 `>50%`、硬边界越界）、`major`（影响结论或须修订：不设对照、一般越界/缺口、审批中、待采/外协）、`minor`（复现性提示）、`info`（已满足记录）。
- **多版本择优次序**：硬阻断版本必判 `infeasible` 并给出量化整改阈值；零硬阻断候选中按 **无条件可行优先 → 少采购依赖 → 对照完备 → 少前置条件 → 低经费高余量** 锁定 `recommended_version`。

### 5.2 只用输入明示数字（`Decimal` 精确算式）
- **工时三模**：① 四阶段 SOP 墙钟 `setup + active + teardown + qc_turnaround`；② 步骤分相提取（`h/小时/min/分钟/d/天` 归入设备占用/人工操作/等待周期，跳过总时长/时间窗/判读标准行，与声明总时长差 `>0.1 h` 记冲突）；③ 费率卡机时 `fixed_setup_hours + sample_count × hours_per_sample` 及单机 `available_hours` 上限校验。
- **样本与预约窗**：`required = 样本数 × 组数 × 重复数`（缺省维度显式标 `× 1`）；预约窗 `ceil(sample_count / samples_per_window) <= max_booking_windows`。
- **经费与参数域**：兼容明细加总（容差 `<=0.05`）与费率卡别名（`reagent_cost_per_sample / reagent_gas_per_sample`、`consumable_cost_per_sample / consumable_per_sample`、`setup_fee`）；参数经中英文同义归一与物理量纲换算，校核 `allowed_values`、`[min/min_val, max/max_val]`、`hardware_floor / safety_floor`、`safety/hardware/material_ceiling`、`step_size` 网格（锚定 `min_val` 及显式 `hardware_floor`）、`coupled_constraints`、`mutual_exclusions` 与 SOP 文本硬界回退。

## 6. 证据定位、输出契约、十项机器校验与无损压包

- **四类标准定位与回读**：正文 `protocol.md#L43` / `#L28-L31` / `sop.pdf#page=2:L14`；表格 `inventory.csv#row=4`（含表头实际行号）；JSON `case.json#/parameter_domains/column_temp` / `case.json#/finite_domains/0`；内嵌条款 `case.json#/documents/0/clauses/0/text`。`quote` 须为连续完整原文句子，严禁指向 `# 标题` 或 CSV 表头；缺章节项以首条可读正文作 absence evidence 并明示检索未命中。
- **契约与机器校验**：顶层保留精确 `case_id`、`status`、`case_status`、`status_reason` 与 100% `output_contract` 顶层及嵌套键（别名与未知键记入 `contract`，未知键绝不编造）；即使契约极简仍保留 `verdict_summary`、`checklist`、`evidence`、`required_conditions`、`uncertainty`、`sources`、`change_records` 与 10 项机器校验 `verification`（含 `verification_passed`）。
- **伴随产物与无损压包**：原样保留大小写写盘所有 `type: "path"` 文件（默认 `feasibility_report.md`、`seven_axis_matrix.csv`、`version_comparison_matrix.csv`，零空行、报告无 raw JSON）；35+ 项大台账自动外置 `resource_inventory_full.csv` 与 `audit_overflow.json`，稳控 `result.json <= 21,500 B` 且受保护证据/裁决/阻断/算式零删减。

## 7. 异常处理矩阵与交付前七点核查

| 异常情形 | 确定性处置（CLI 恒退出 0） | 异常情形 | 确定性处置（CLI 恒退出 0） |
|---|---|---|---|
| 缺章节 | 判 `missing`，定首行正文并注检索未命中 | `case.json` 损坏 | 写降级结构化结果，不推断缺失字段 |
| 参数或域缺失 | 判 `not_reported`/`missing`，不默认合格 | 无资源清单 | 设备/材料/样本判 `not_reported` |
| 单位不一致 | 先换算；维度冲突判 `conflict`（`unit_inconsistent`） | 无 `output_contract` | 输出全套规范键，`required_fields=[]` |
| 前后声明矛盾 | 判 `conflict` 并列双方定位，从严裁决 | PDF/DOCX/XLSX 损坏 | 记 `uncertainty`，不降级已完成主方案 |
| 无 `case.json` | 仍读协议材料并按九项审查，标注缺件原因 | 输出目录不可写 | 捕获异常、兜底写盘或静默退出 0 |

### 交付前七点快速自检
1. `result.json` 含精确 `case_id`、正向完成 `status`、100% `output_contract` 键且 `<= 21,500 B`；
2. `verdict_summary.counts.total == len(checklist)` 且 `findings` 与非满足项一致；
3. 每条非满足项均含可执行 `required_condition` 与 `verified=true` 逐字引文（零 `# 标题` / 表头定位）；
4. 时间、样本与经费算式仅使用输入明示数字，零臆造经验值；
5. 否定子句零误报 IRB/IACUC，`uncertainty` 非空且叙事报告与 JSON 阻断完全同步；
6. 全部契约路径产物按原始大小写落盘、CSV 零空行、报告无 raw JSON 脏块；
7. 合成演示样例 `examples/membrane_filtration_feasibility/` 仅作离线验证，不冒充正式案例结果。
