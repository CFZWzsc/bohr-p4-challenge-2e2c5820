# 作品说明：七轴实验方案可行性审计引擎（Exp-Feasibility Seven-Axis Auditor）

## 好任务
真实科研开工前，实验方案在文献路线层面往往看似自洽，却频频在落地环节受阻：单班墙钟时间忽略了开机准备、碱酸清洗与质控周转，导致实际排期突破仪器预约上限；关键配件已停产或耗材货期长于开工窗口；参数设定隐含触发材料耐受或安全互锁越界；对照组缺位或统计计划仅写 `NS` / `p<0.05`；涉及人体、动物或危化品却未梳理对应审批层级与材料清单。若仅靠通用对话泛泛给出“建议进一步核实”，课题组无法直接据此决定立项、改版还是停工。本作品将开工前多版本可行性审查沉淀为可复跑、可回溯原文行号的确定性工程审计技能。

## 好作品
本作品采用干净室五模块分层架构（`scripts/feasibility_gate_lab/` + 轻量命令行入口 `scripts/run_skill.py`），面向多版本候选计划提供端到端确定性核验能力：
1. **多格式摄取与原文行号锚定（`intake_parser.py`）**：离线读取 `case.json`、`task.md` 及 MD/TXT/CSV/JSON/YAML/PDF/DOCX/XLSX，全部第三方解析库以 `try/except ImportError` 包裹并内置纯标准库回退，输出带精确 `locator` 的行号语料库与紧凑简报，并从 SOP 文本自动回退抽取参数上下限与互斥条款。
2. **四阶段 SOP 墙钟工时与精确 Decimal 求解器（`schedule_resource_solver.py`）**：显式累加 `setup + active + teardown + qc_turnaround` 四阶段时长（精准捕获如 `1.5 + 15.0 + 2.0 + 1.0 = 19.5 h > 18.0 h` 的单班超窗硬阻断），复核 `Decimal` 明细/费率总预算与 `ceil(样本/单窗)` 预约窗口，完成四态资源（`available / outsourceable / procurement_required / unavailable`）映射、物理量纲换算、安全上限/耦合互斥校验及三版本两两对比。
3. **七轴合标审计与前瞻诚实守卫（`seven_axis_auditor.py`）**：完整覆盖七类约束，融入 CONSORT 2025 / ARRIVE 2.0 对照、随机盲法与功效四元组核查及 SAMPL 统计严格门禁（拦截裸 `NS` 与 `p<0.05`，放行 `p<0.001`），生成伦理与 EHS 审批层级/材料/周期路径，并校验叙事报告与 `result.json` 阻断一致性及前瞻认识论边界。
4. **反截断无损压包器（`lossless_packager.py`）**：保证 `case_id` 与 `output_contract` 100% 覆盖且绝不将正常完成态误标为 `partial`；在将 `result.json` 压控至 `<= 21,500 B` 的同时，数学级守护全部 `quote`、`locator`、`evidence`、`required_condition`、`basis`、`verdict` 与阻断项零删减、零截断。
5. **独立中试样例与七项对抗自测（`selftest_runner.py` + `examples/membrane_filtration_feasibility/`）**：配套原创陶瓷超滤切向流三版本中试演示样例，覆盖超班硬阻断、设备不可得、预算越界、缺失/空输入、SAMPL 违规、叙事阻断回填及 28 KB 无损压包压力测试。

## 好效果
- **精准拦截隐蔽硬阻断**：通过四阶段 SOP 墙钟求和与 SOP 文本上限回退，稳定捕获单班超窗、安全越界、不可用设备与预算超支，避免把纸面可行的隐患方案放行开工。
- **零幻觉、零截断的可复核交付**：每条判断均以 `not_reported / satisfied / conditionally_satisfied / violated` 诚实区分，附带可回读校验的连续原文 `quote + locator`，并在 `<= 21.5 KB` 紧凑契约内完整保留全部证据链与整改条件。
- **开箱即用、三态稳健**：两步交互流（`intake -> audit --autofix`）与单命令离线流（`oneshot`）协同兼顾深度分析与批量复跑，命令行输出严控 `<= 2 KB`，面对缺失与空输入平稳降级退出码 0。
