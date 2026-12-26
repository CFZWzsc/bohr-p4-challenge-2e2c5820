---
name: shiyan-feasibility-gate
description: 面向科研实验方案与三版本候选计划的开工前可行性门禁工作台：结合方案文档、资源库存台账、前瞻费率排期约定与离散有限参数域，执行精确 Decimal 经费/机时/预约窗/样本核算、参数网格与耦合边界校核、七维九项核查及风险降级路径分析，产出中文评估报告、契约齐全且不超 22,528 B 的 result.json 与可复核核查表。
---

# 实验方案多版本可行性与资源门禁工作台（ShiyanFeasibilityGate）

## 1. 任务边界与前瞻规划红线

- **适用范围**：离线解析 `/input` 下的案例定义（`case.json` / `input.json`，含单案例、目录及 `environment/cases/*` 多案例形态）及实验 SOP、仪器耗材台账、费率预约条款与附件（MD/TXT/CSV/TSV/JSON/PDF/DOCX/XLSX/YAML），交付逐条带原文定位的可执行可行性裁决。
- **排除范围**：不执行纯扫描图片 OCR，不联网查询商业实时报价，不代写实验后统计代码，不冒充伦理或安全委员会签发正式批文。
- **前瞻认识论红线**：本审查仅限开工前条件论证。**严禁**宣称已完成实际湿实验或上机实测、已测得未来实验响应、已锁定供应商实时商业报价或已取得 EHS/IRB/IACUC 正式批准；凡待签批、待外协或待采购事项必须列入 `required_conditions` 与 `confirmation_items`。
- **零违规诚实表达**：当某候选版本或全局核查真实存在 `0` 项硬阻断、`0` 项冲突或 `0` 项未满足项时，对应列表（如 `hard_blockers`、`conflicts`、`findings`）必须输出诚实空数组 `[]`，严禁填充凑数占位条目。

## 2. 七维九项门禁与三版本择优准则

详细算式与判定细则见 `references/domain_arithmetic_spec.md`、`references/seven_pillar_verdict_rules.md` 与 `assets/gate_catalog.json`（常规运行直接读取阶段一简报即可，无需额外翻阅）：
1. **九项核查与最不利归并**：围绕假设与变量（`CHK-01`）、阴阳性对照与重复（`CHK-02`）、设备能力与机时（`CHK-03`）、试剂耗材库存（`CHK-04`）、样本需求与可得量（`CHK-05`）、分相工时与费用预约窗（`CHK-06`）、伦理与安全触发项（`CHK-07`）、离散参数域与耦合边界（`CHK-08`）、风险与降级转人工节点（`CHK-09`），按 `conflict > missing > partial > uncertain > satisfied` 判定；**原文未写或台账缺行严禁默认判为 `satisfied`**。
2. **资源五态隔离**：严格区分 `已具备 / 可外协 / 需采购 / 不具备 / 未知`；样本缺口 `> 50%`、核心设备 `不具备` 或伦理安全被拒直接升格为 `blocker`。
3. **有限参数域与精确算术**：全部数值采用 `Decimal` 核算，逐版检验单位换算、离散枚举、上下限区间、以 `min_val` 为基准的步长网格、硬件/材料/安全上限及多参数线性耦合或互斥规则，并复算机时、预约窗口 `ceil(样本数/单窗容量)` 与分项费用。
4. **三版本裁决与排序**：任一硬越界或超限版本必判 `infeasible`（`不可行`）；零硬阻断但含待采购/外协/审批项的版本判 `conditionally_feasible`（`有条件可行`）；全项就绪判 `feasible`（`可行`）。仅在非 `infeasible` 候选中按“零硬阻断 → 少采购依赖 → 对照完备 → 低成本高余量”择优推荐，并为受阻版本给出可执行参数回退或资源替代路径。

| 核查码 | 约束支柱 | 判定 `satisfied` 条件 | 非满足映射与风险定级 |
|---|---|---|---|
| `CHK-01` | 假设与变量 | 可证伪假设与自/因变量、量化终点齐备 | 缺一→`partial`；全缺→`missing`（`major`） |
| `CHK-02` | 对照与重复 | 阴性/空白与阳性/参比双对照及重复明确 | 单一对照→`partial`；无对照→`missing`（`major`） |
| `CHK-03` | 设备与机时 | 台账命中、`已具备`且占用机时 `<=` 可用容量 | 外协/采购→`partial`；不具备/超机时→`conflict` |
| `CHK-04` | 耗材与库存 | 关键试剂、池体与耗材在库充足 | 需采购→`partial`；不具备→`conflict`；缺台账→`uncertain` |
| `CHK-05` | 样本容量 | 明示样本数×组数×重复数且 `<=` 在库量 | 库存不足→`conflict`（缺口 `>50%` 升 `blocker`） |
| `CHK-06` | 排期与经费 | 分相工时、预约窗与总费用均在限额内 | 超限或分项加总矛盾→`conflict`；缺上限→`uncertain` |
| `CHK-07` | 伦理与安全 | 无管制触发项，或已获正式批文与编号 | 审批中→`partial`；未声明→`uncertain`；被拒→`blocker` |
| `CHK-08` | 离散参数域 | 符合区间、`min_val` 步长网格、安全上限与耦合式 | 越界/偏离网格→`conflict`；量纲不兼容→`unit_inconsistent` |
| `CHK-09` | 风险与降级 | 风险点配套量化回退参数、替代资源与转人工节点 | 仅列风险→`partial`；全缺→`missing`（`major`） |

## 3. 三阶段五轮标准执行流（严禁探查脚本与空壳占盘）

运行约束：64 次请求 / 900 秒 / 单轮 16,384 tokens；`/input` 只读，中间底稿写 `/app/work`，正式交付写 `/app/output`。
**严格工具禁令**：严禁执行 `ls`、`head`、`cat`、`find`、`grep`、`wc`、`python3 -c` 或 `list_dir`，**严禁在 `/app/work` 编写或运行任何临时 `.py` 辅助/检查脚本**，严禁读取 `scripts/*.py` 或 `scripts/shiyan_gate/*.py` 源码。**全程 `run_python_or_shell` 仅允许在第 1 轮与第 5 轮各执行一次下列固定命令**！

### 阶段一（第 1 轮）：确定性离散域核查与精确资源算术（不预写空 `result.json`）
```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py stage1 --input /input --work /app/work --output /app/output
```
离线提取 `/input` 全部真实材料，完成三版本 `Decimal` 费用/机时/预约窗/库存核验、离散参数域与耦合不等式求解及九项初筛，仅在 `/app/work/` 生成两份无截断底稿：`feasibility_brief.md`（`<= 6.2 KB`，含原样 `output_contract`、三版本完整费用算式与阻断见证、九项初筛及原文锚点）与带行号摘录 `numbered_sources.txt`（第 1 轮绝不预写空壳 `/app/output/result.json`）。

### 阶段二（第 2–4 轮）：单次并读底稿与工程权衡精炼成文
1. **第 2 轮（仅并行 `read_file` 两份底稿）**：同一轮并行读取 `/app/work/feasibility_brief.md` 与 `/app/work/numbered_sources.txt`；读完立即进入第 3 轮写作，**严禁再调用 `read_file` 或编写临时脚本**。
2. **第 3 轮（单独 `write_file` 写评估报告）**：直接调用一次 `write_file` 写出结构化中文报告 `/app/output/run-review.md`（若 `output_contract` 指定其他 `.md` 报告路径则写入该路径；勿与 JSON 同轮双写以免截断），完整呈现综合裁决、三版本工程权衡与参数降级方案、九项核查表、五态资源清册与前置签批清单。
3. **第 4 轮（单独 `write_file` 写 `result.json`）**：直接调用一次 `write_file` 写出 `/app/output/result.json`（目标 `10–17 KB`，硬上限 `22,528 B`）：
   - 原样保留 `case_id`，`status` 对齐契约枚举（常规完成填 `"answered"` 或契约指定正向值），100% 覆盖 `output_contract` 全部顶层与嵌套键（`type: "path"` 字段填对应相对文件名字符串如 `"run-review.md"`、`"constraint_check.csv"`）；
   - 逐版列出精确费用/机时/预约窗算式、参数校验、硬阻断见证与整改动作；每条非满足核查项附可执行 `required_condition` 及逐字源于 `numbered_sources.txt` 的 `locator + quote`（如 `electro_atr_protocol.md#L7`、`facility_stock.csv#row=4`、`case.json#/finite_domains/0`）；0 违规数组保持诚实 `[]`。

### 阶段三（第 5 轮）：非阻塞 `--autofix` 定稿与契约核链（恒 `exit 0`）
```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py finalize --input /input --work /app/work --output /app/output --autofix
```
非破坏性校验并自动对齐 `status` 枚举、提升嵌套契约键、自动生成并同步 `constraint_check.csv` 等全部 `type: "path"` 交付文件、回读校验 `quote`（`>= 0.88` 标点空白微差自动贴齐原文）、复算 `Decimal` 分项加总、拦截非前瞻越界措辞，并在超限时无损压紧至 `<= 22,528 B`。见到 `"ok": true` 后**立即停止调用任何工具**，直接输出简明中文审查结论；若 `"ok": false`，仅按 `fail_reasons` 修补一次并复跑阶段三。

## 4. 异常降级与离线自检

- **三态安全兜底（恒 `exit 0`）**：输入路径缺失或 JSON 损坏 → `input_error`；空对象 `{}` 或无可读方案材料 → `insufficient_evidence`（综合结论标 `信息不足`，保留全部 `output_contract` 键且绝不臆造实验参数）；不可读二进制附件记入 `uncertainty`。
- **离线自检**：所有可选解析库均带 `try ... except ImportError` 标准库降级保护；运行 `python3 -B scripts/run_skill.py --selftest` 可基于 `samples/electro-flow-case/` 合成示例完成十项对抗自检。
