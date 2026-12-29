---
name: exp-feasibility-seven-axis-auditor
description: 面向科研开工前多版本实验方案可行性复核的七轴审计技能：首轮一键解析 /input/case.json、task.md 与多格式实验材料，以精确 Decimal 核算四阶段 SOP 墙钟工时、费率卡机时与仪器可用机时、预约窗口、分项经费、有限参数域与耦合互斥约束，并产出无 raw JSON 脏块的中文评估报告与无损压控 <=21.5 KB 的 /app/output/result.json。
---

# 七轴实验方案可行性审计引擎（Seven-Axis Feasibility Auditor）

## 1. 硬性防空转禁令与契约路径（前置锁定）
- **绝对禁止的探查行为（违反即浪费轮次）**：
  - 严禁对 `/skills/weekly-skill/` 调用 `list_dir`；
  - 严禁 `read_file` 或 `grep` 任何 `scripts/*.py`、`scripts/feasibility_gate_lab/*.py` 或 `references/*.md`；
  - 严禁运行 `python3 -c`、`cat`、`sed`、`grep`、`ls`、`head`、`find` 或在 `/app/work` 编写临时检查脚本。
- **只读输入与工作区**：读取 `/input/case.json`、`task.md` 及同级/子目录真实文档（MD/TXT/CSV/TSV/JSON/YAML/PDF/DOCX/XLSX）；简报输出至 `/app/work/feasibility_brief.md` 与 `/app/work/source_lines.txt`。
- **正式交付物**：
  - `/app/output/result.json`：原样保留 `case_id` 及 100% `output_contract` 顶层与嵌套键，采用紧凑 JSON 无损压控 `<= 21,500 B`（硬上限 `22,528 B`）；
  - 契约声明的全部 `.md`/`.csv`/`.json` 路径产物（严格保留大小写，默认 `feasibility_report.md` 与 `seven_axis_matrix.csv`）。
- **诚实状态机**：主方案与候选计划解析完成后，按契约枚举填写正向完成态（`completed` / `answered` / `complete` / `success`），**绝不因辅助 PDF 损坏自贬为 `partial`**；仅在输入缺失（`missing_input`）、空 JSON（`empty_input`）或全部主文档不可读时降级。

## 2. 极简三轮抗空转执行流（首轮即产出完整报告与 JSON）
全流程仅允许在第 1 轮与第 3 轮各调用一次固定 CLI（stdout 恒 `<= 2,048 B`）：

### 第 1 轮：一键求解并生成完整中文报告、核查表与 `result.json`（`oneshot`）
```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py oneshot --input /input --work /app/work --output /app/output
```
离线加载全部真实材料（可选第三方解析库均以 `try/except ImportError` 包裹并配纯标准库回退），精准核算各版 `Decimal` 机时（四阶段 SOP 墙钟或 `sample_count × hours_per_sample` 及仪器 `available_hours` 上限）、预约窗 `ceil(samples/per_window)`、分项/费率卡经费、有限参数域（真实定位如 `case.json#/finite_domains/0`，支持 `min/max`、`min_val/max_val`、步长网格与安全上限）及耦合互斥约束，**首轮即写齐完整无 raw JSON 脏块的中文报告、全部契约 `.csv`/`.json` 路径文件、合法 `/app/output/result.json` 与 `/app/work/feasibility_brief.md`**。

### 第 2 轮：只读核心两文并按需微调
在同一轮仅调用 `read_file` 并行读取 `/input/case.json` 与 `/app/work/feasibility_brief.md`（切勿翻阅脚本或运行任何 shell 探查命令）：
- 核对简报中的三版本裁决、耦合算式、硬阻断见证、精确原文定位及交付文件名；
- **仅当存在案例特有的专业权衡、补充判读细节或特殊契约字段时**，直接通过 `write_file` 润色报告或 `/app/output/result.json`（若首轮产物已完整覆盖全部契约与专业细节，无需重复重写）。

### 第 3 轮：非破坏性终审收口并立即停止（`audit --autofix`）
```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py audit --input /input --work /app/work --output /app/output --autofix
```
自动校验 `case_id`、`output_contract` 覆盖率、引文回读、叙事报告与 JSON 阻断同步、前瞻诚实边界及无损压包（**严格禁止删除或截断任何 `quote`、`locator`、`evidence`、`required_condition`、`basis`、`verdict` 或 `hard_blockers`**）。回显 `"ok": true` 后**立即停止一切工具调用**，直接输出简明中文审查总结。

## 3. 七类约束审计矩阵与专业标准
| 轴码 | 约束类别 | 核心核验红线与专业标准 | 判定原则（未提及一律记 `not_reported`） |
|---|---|---|---|
| `AX-01` | 假设与变量 | 可证伪假设、自/因变量与量化主要终点成对绑定（跳过纯标题行定位正文） | 缺一→`conditionally_satisfied`；未写→`not_reported` |
| `AX-02` | 对照与质控 | 临床/动物/功效试验按 **CONSORT 2025 / ARRIVE 2.0** 核验随机、盲法与功效四元组，并用 **SAMPL** 禁裸 `NS` 与 `p<0.05`（仅放行 `p<0.001`）；理化工程台架方案按空白/阴性与阳性/参比对照、平行重复、校准漂移与量化验收指标核验 | SAMPL 违规→`violated`；缺对照或质控→`conditionally_satisfied`；未写→`not_reported` |
| `AX-03` | 设备与材料 | 融合 `equipment_status` 与台账分四态：`available` / `outsourceable` / `procurement_required` / `unavailable`；核对样本库存与需求 | `unavailable`/`待校准`/样本缺口→`blocker`；采购/外协/未载→前置条件 |
| `AX-04` | 时间与成本 | 四阶段 SOP 墙钟（`setup + active + teardown + qc_turnaround`）与费率卡机时均须 `<=` 单班上限与单机 `available_hours`；精确 `Decimal` 经费与预约窗校核 | 超机时、超单班上限、超预算、超窗或加总矛盾→`blocker` |
| `AX-05` | 参数范围 | 有限参数域（`min/max`、`min_val/max_val`、锚点步长网格、硬件/材料/安全上限、量纲换算）、耦合不等式（`coupled_constraints`）与 SOP 文本上限回退 | 越界、偏离网格、量纲不兼容或触发耦合互斥→`blocker` |
| `AX-06` | 风险与异常 | 故障、污染、漂移与样本不足配套 SOP 原文量化降级阈值、替代资源与转人工停机节点 | 只有风险缺降级阈值→`conditionally_satisfied`；未写→`not_reported` |
| `AX-07` | 伦理与安全 | 分句级否定过滤（跳过“不涉及人体/动物、无需 IRB/IACUC”子句），精准识别真实 IRB/IACUC/EHS 安全触发项并列明审批层级、材料、周期与状态 | 被拒→`blocker`；审批中/未申报→写入 `confirmation_items` 与 `uncertainty` |

- **三版本择优次序**：任一硬阻断版本必判 `infeasible`；仅在无硬阻断候选中按“零硬阻断 → 少采购依赖（优先 `available`/`outsourceable`）→ 少前置条件 → 低成本高余量”推荐最优方案。

## 4. 前瞻认识论红线、压力压包与离线自检
| 场景或红线 | 确定性处置规则（CLI 恒退出 0） |
|---|---|
| 前瞻认识论与不确定性 | 仅作开工前条件论证，严禁宣称已完成实际湿实验、测得未来数据或锁定实时报价；`uncertainty` 必含前瞻费率边界、待批 EHS 与采购/外协周期 |
| 缺失 / 空输入 / 损坏附件 | 缺失→`missing_input`，空 `{}`→`empty_input`；损坏辅助 PDF 记入 `uncertainty` 而不降级已完成主方案状态 |
| 大台账压力输入（35+ 项） | 完整台账自动外置 `resource_inventory_full.csv`，同态前置条件按态分组、非契约顶层键外置 `audit_overflow.json`，稳控 `<= 21,500 B` |
| 离线入口与合成样例 | 支持 `--input <dir> --output <dir>`、`--case <case.json> --output <result.json>` 与 `--selftest`（8 项对抗自检）；`examples/membrane_filtration_feasibility/` 仅为独立合成演示 |

## 5. 交付前快速核对要点
1. `result.json` 含精确 `case_id`、正向完成 `status`、100% `output_contract` 顶层与嵌套键且总字节 `<= 21,500 B`；
2. 全部 `type: "path"` 交付文件（保留原始大小写）均已落盘，中文报告内无 raw JSON 脏块且呈现各版耦合算式与 SOP 降级阈值；
3. 引文 `quote` 与 `locator` 100% 指向真实正文行与 JSON 真实容器路径（如 `case.json#/finite_domains/0`），零 `# 标题` 引文；
4. 否定子句不误报 IRB/IACUC，`uncertainty` 非空且叙事报告与 `result.json` 阻断项完全同步。

