# 证据定位、输出契约、机器校验与异常处理规范

## 1. 四类标准证据定位格式与引文回读规则

所有非满足项与核心证据均使用 `<相对文件>#<片段>` 格式并由 `scripts/run_skill.py` 回读原文件核验（`verified=true`）：

| 证据来源 | 标准定位格式示例 | 校验规则 |
|---|---|---|
| Markdown / 文本 / PDF / DOCX 正文 | `protocol.md#L43`、`protocol.md#L28-L31`、`sop.pdf#page=2:L14`、`spec.docx#P5` | `quote` 须为定位行/段的连续逐字原文，禁止改写、拼接或省略号，严禁以 `# 标题` 或表格表头冒充正文证据 |
| CSV / TSV / XLSX 台账行 | `inventory.csv#row=4`、`stock.xlsx#Sheet1!row=6` | `row` 为文件实际行号（含表头），直接对应资源状态与库存量 |
| JSON 参数域 / 合同 / 候选方案 | `case.json#/parameter_domains/column_temp`、`case.json#/finite_domains/0`、`case.json#/prospective_resource_contract` | 沿 JSON Pointer 精确解析并核验引文片段 |
| 内嵌 SOP / 手册 / 伦理条款 | `case.json#/documents/0/clauses/0/text` | 直接关联规范编号、条款号与条款原文 |

- **缺席证据规则（Absence Evidence）**：因章节缺失判 `missing` 时，定位至方案首个可读正文行（严禁落到 CSV 表头行），在 `summary` 中明示检索未命中，绝不伪造原文。

## 2. 输出契约、机器自检（`verification`）与伴随产物

- **顶层强制保留**：精确 `case_id`、诚实 `status`（对齐 `output_contract.status` 允许枚举；正常完成绝不因辅助 PDF 损坏自贬为 `partial`）、`case_status`、`status_reason` 以及 **100% `output_contract` 根键与嵌套键**；别名映射与未知键记录在 `contract`（未知键不编造数值）。
- **核心规范锚点常驻**：即使 `output_contract` 仅声明极简路径键，`result.json` 仍自动保留 `verdict_summary`、`checklist`、`evidence`、`required_conditions`、`uncertainty`、`sources`、`change_records`、`verification` 与 `verification_passed`，确保独立可复核。
- **十项机器校验（`verification`）**：自动核验契约键齐全、`case_id` 保留、`counts.total == len(checklist)`、`findings` 与非满足项一致、引文按 `locator` 回读通过、每条非满足项具备 `required_condition`、时间与样本算式齐备、已读到可读材料、未违反前瞻诚实边界。
- **伴随产物精确大小写落盘**：默认生成中文评估报告（`feasibility_report.md` 或契约指定 `.md`）、九项核查表（`seven_axis_matrix.csv` 或契约指定 `.csv`）及多版本对比表（`version_comparison_matrix.csv`）；若 `output_contract` 声明 `type: "path"` 文件（如 `run-review.md`、`constraint_check.csv`、`candidate-feasibility-audit.json`、`bottleneck-remediation-plan.json`），全部按原大小写真实写盘且零空行。
- **多案例支持**：当环境在 `environment/cases/<CASE>/input.json`（或 `interface-example*`）暴露多个案例时，主目标写入 `/app/output/result.json`，其余案例写入 `/app/output/cases/<case_id>.json` 并于 `result.json.multi_case` 汇总。

## 3. 无损压包（`<= 21,500 B`）与十类异常降级矩阵

压包仅使用紧凑 JSON、去重、外置大台账（`resource_inventory_full.csv`）及非契约溢出键（`audit_overflow.json`），**数学级禁止删减或截断任何 `quote`、`locator`、`evidence`、`required_condition`、`basis`、`verdict`、`hard_blockers` 或契约键**。

| 异常情形 | 确定性降级处理（CLI 恒退出 0） |
|---|---|
| 缺章节（无假设/无对照/无风险） | 判 `missing`，定位至方案首条可读正文行并明示检索未命中，不伪造引文 |
| 缺参数域或参数值 | 判 `not_reported`（无数值参数判 `missing`），列出缺项，不默认在范围内 |
| 参数单位不一致 | 先做物理量纲换算；维度不可换算判 `conflict` 并记 `unit_inconsistent` |
| 方案前后或声明合计矛盾 | 判 `conflict` 并保留冲突定位（如分项合计 vs 声明总时长/总经费），按最不利裁决 |
| 无 `case.json` 但有可读方案材料 | 仍完整读取材料并按默认九项目录审查；`status_reason` 诚实标注缺 `case.json` |
| `case.json` 损坏或非对象 | 写降级结构化 `result.json`（`missing_input`/`input_error`），不推断缺失键 |
| 无资源/库存清单 | 设备、材料与样本相关项判 `not_reported`，绝不默认已具备 |
| 无 `output_contract` | 输出完整规范字段集合，`contract.required_fields` 为空数组 `[]` |
| 辅助 PDF/DOCX/XLSX 提取失败 | 记入 `uncertainty`（`unreadable_source`），不对该文件猜测内容，不降级已完成主方案状态 |
| 输出目录不可写或意外异常 | 捕获顶层异常、在可写路径落盘兜底结果、stdout 保持 `<= 2,048 B`、恒退出码 `0` |
