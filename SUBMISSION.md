# 作品交付说明：实验方案九项可行性门禁审计引擎（Exp-Feasibility Auditor）

## 好任务
科研实验方案在文献路线层面常看似完整，但真正决定能否安全开工的往往是分散在 SOP、设备耗材台账、前瞻费率预约卡、离散参数域与合规备案表中的硬约束：例如单班排期遗漏准备/清洗/质控周转阶段而超出预约上限、单机可用机时不足、样本总量未按“样本数×组数×重复数”核对致库存缺口、设定参数越过设备或材料耐受边界及耦合上限、实验未设对照或统计计划残留裸 `NS` / 阈限 `p<0.05`、以及涉及人体/动物/危化品却缺少对应审批层级与送审材料清单。通用对话往往仅泛泛给出“建议进一步确认”，无法直接支撑立项、改版或停工决策。本作品将开工前单版本与多版本方案可行性评估固化为离线、确定性、逐条可按原文定位复核的工程门禁技能。

## 好作品
本作品采用清晰解耦的五模块分层架构（`scripts/feasibility_gate_lab/` + 轻量 CLI `scripts/run_skill.py`），并配套标准核查目录 `assets/review_catalog.json`、三份领域规范参考文档 `references/*.md`、环境清单 `environment/resources.yaml` 与原创中试演示样例 `examples/membrane_filtration_feasibility/`：
1. **多格式摄取与协议抽取引擎（`intake_parser.py`）**：离线读取 `case.json`/`input.json`、`task.md` 及 MD/TXT/CSV/TSV/JSON/YAML/PDF/DOCX/XLSX（含 `environment/cases/*` 多案例发现）；所有可选第三方库均以 `try/except ImportError` 包裹并配纯标准库回退；支持中英文参数同义抽取、步骤分相工时与样本公式提取、台账匹配与未载型号识别、内嵌 `documents` 条款定位及案例自定义 `checklist` 合并。
2. **精确 Decimal 工时、经费、资源与参数域求解器（`schedule_resource_solver.py`）**：统一采用 `decimal.Decimal` 核算四阶段 SOP 墙钟工时、步骤分相时长、费率卡机时（含 `reagent_gas_per_sample` / `consumable_per_sample` 等别名）、预约窗口 `ceil(n/per_window)` 与分项经费加总；支持五态资源映射、物理量纲换算、区间/离散集/`hardware_floor` 步长网格/硬件材料安全上限/线性耦合与互斥规则校验，以及多版本两两差分与择优排序。
3. **九项合标审计与前瞻诚实守卫（`seven_axis_auditor.py`）**：完整核查 `CHK-01` 至 `CHK-09`（兼顾单版本协议明示“不设对照”识别、理化台架与 CONSORT 2025 / ARRIVE 2.0 + SAMPL 双模式、分句否定过滤防误报 IRB/IACUC），输出 `verdict_summary` 计数、分类等权评分、前瞻认识论合规扫描及叙事-JSON 阻断一致性比对。
4. **契约校验、引文回读与无损压包器（`lossless_packager.py`）**：保障 100% `output_contract` 顶层与嵌套键覆盖、精确大小写伴随文件落盘、基于文件行号与 JSON Pointer 的逐字引文回读、10 项机器 `verification` 清单，以及面向 35+ 资源压力场景的 `<= 21,500 B` 无损压包（数学级守护全部 `quote`、`locator`、`verdict`、`hard_blockers` 与 `formula` 零删减）。
5. **十场景对抗自检套件（`selftest_runner.py`）**：覆盖三版本 TFF 19.5 h 超班硬阻断、缺失与空输入三态降级、SAMPL 违规/合规对照、叙事-JSON 阻断回填与假 `partial` 修复、前瞻越界措辞拦截、28 KB 超大结果无损压包、SOP 回退上限与互斥规则、35 资源并发压力与损坏辅助 PDF 容错、单版本中文协议参数/样本/无对照全链路抽取，以及 `hardware_floor` 网格与极简路径契约丰富度验证。

## 好效果
- **全场景无损兼容**：无论输入为单版本协议+台账（如 HPLC 方法验证）、三版本候选计划+耦合约束（如电化学流池与陶瓷超滤中试）还是极简路径型 `output_contract`（如低温光学台架），均稳定给出精确 `Decimal` 算式、正确推荐版本、全部阻断见证与 100% 回读通过的原文定位。
- **零空转、零幻觉、三态稳健**：支持单命令 `oneshot` 与三轮 `oneshot -> read/write_file -> audit --autofix` 精修流，命令行输出恒 `<= 2,048 B`、零标准错误输出、恒定退出码 `0`；严格恪守前瞻边界与离线标准库兜底，不编造任何缺失数据或审批结论。
