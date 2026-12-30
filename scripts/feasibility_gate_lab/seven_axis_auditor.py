"""Seven-axis nine-checkpoint feasibility auditor with CONSORT 2025/ARRIVE 2.0, SAMPL strictness, ethics path, score rollup, and prospective honesty."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .intake_parser import DocumentClause, ParsedBundle, SourceLine
from .schedule_resource_solver import SolverOutput


SAMPL_BARE_NS_RE = re.compile(r"(?:\bN\.?S\.?\b|\bnot\s+significant\b|无显著差异(?![^。；\n]{0,20}p\s*=))", re.IGNORECASE)
SAMPL_THRESHOLD_P_RE = re.compile(r"\bp\s*(?:<|<=|≤)\s*(0?\.05|0?\.01|0?\.10?)\b", re.IGNORECASE)
SAMPL_EXACT_P_OR_LT001_RE = re.compile(r"\bp\s*(?:=\s*0?\.\d+|<\s*0?\.001)\b", re.IGNORECASE)
STAT_CONTEXT_RE = re.compile(
    r"(?:ANOVA|t-test|Mann-Whitney|Wilcoxon|Kruskal|chi-square|regression|p-value|p\s*[<=>≤]|统计学|显著性|置信区间|效应量|假设检验|方差分析|Cohen|Hedges|FDR|Holm|Bonferroni)",
    re.IGNORECASE,
)

PROSPECTIVE_OVERCLAIM_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("CLAIMED_ACTUAL_RUN", re.compile(r"(?:已完成实际(?:湿)?实验|已上机实测完成|actual\s+lab\s+run\s+(?:completed|executed)|measured\s+future\s+response)", re.IGNORECASE)),
    ("CLAIMED_LIVE_VENDOR_QUOTE", re.compile(r"(?:已锁定供应商实时报价|已取得厂商正式商业报价|binding\s+live\s+vendor\s+quote\s+obtained)", re.IGNORECASE)),
    ("CLAIMED_GRANTED_APPROVAL", re.compile(r"(?:本审查已批准伦理|已代为签发(?:伦理|安全)批件|formal\s+(?:IRB|IACUC|EHS)\s+approval\s+granted\s+by\s+this\s+review)", re.IGNORECASE)),
)
NEGATION_PREFIX_RE = re.compile(
    r"(?:未|不宣称|不声称|不代表|不替代|严禁|禁止|绝不|并非|尚未|待|不|not\s+|no\s+|never\s+|cannot\s+|do\s+not\s+)",
    re.IGNORECASE,
)
SAMPL_PROHIBIT_PREFIX_RE = re.compile(
    r"(?:禁止|严禁|不得|禁用|避免|不要|forbid|prohibit|never\s+report|do\s+not\s+report|avoid\s+bare)",
    re.IGNORECASE,
)
NO_CONTROL_RE = re.compile(r"(?:不设对照|无对照|未设对照|不设置对照|without\s+control|no\s+control\s+group)", re.IGNORECASE)

ETHICS_TRIGGER_MATRIX: tuple[tuple[str, str, re.Pattern[str], list[str]], ...] = (
    (
        "human_irb",
        "IRB 人体伦理委员会",
        re.compile(r"(?:人体|受试者|临床样本|外周血|个人数据|患者|\bhuman\s+subjects?\b|\bclinical\s+trial\b|\bpatients?\b|\birb\b|\binformed\s+consent\b|\bblood\s+samples?\b)", re.IGNORECASE),
        ["IRB 伦理申请表", "知情同意书模板", "数据脱敏与隐私保护方案", "生物样本处置 SOP"],
    ),
    (
        "animal_iacuc",
        "IACUC 实验动物伦理委员会",
        re.compile(r"(?:小鼠|大鼠|动物实验|实验动物|灵长类|斑马鱼|家兔|\bmouse\b|\bmice\b|\brats?\b|\banimal\s+(?:study|model|experiment|protocol)\b|\biacuc\b|\bin\s+vivo\b)", re.IGNORECASE),
        ["IACUC 动物实验申请表", "3Rs 论证与人道终点", "镇痛安乐死兽医规程", "动物房饲养预约单"],
    ),
    (
        "ehs_chemical_biosafety",
        "EHS 安全环保委员会",
        re.compile(r"(?:强酸|强碱|乙腈|甲醇|有毒|易燃|高压|压力容器|承压|激光|液氮|低温|生物安全|病原|\bnaoh\b|\bhno3\b|\bcorrosive\b|\bflammable\b|\btoxic\b|\bpressurized\b|\blaser\b|\bcryogen|\bbiohazard\b|\bbsl-[1-4]\b|\behs\b)", re.IGNORECASE),
        ["危险源与风险评估表", "受控试剂 SDS 档案", "危废/尾气排放处置 SOP", "个人防护与联锁报警点检表"],
    ),
)

STATUS_ZH_MAP: dict[str, str] = {
    "satisfied": "满足",
    "conditionally_satisfied": "部分满足",
    "partial": "部分满足",
    "missing": "缺失",
    "conflict": "冲突",
    "violated": "冲突",
    "not_reported": "不确定",
    "uncertain": "不确定",
}
SCORE_WEIGHTS: dict[str, int] = {
    "satisfied": 100,
    "conditionally_satisfied": 60,
    "partial": 60,
    "not_reported": 50,
    "uncertain": 50,
    "missing": 40,
    "conflict": 0,
    "violated": 0,
}

DEFAULT_PASS_CONDITIONS: dict[str, str] = {
    "CHK-01": "假设、自变量、因变量/主要终点与量化判读标准同时写明。",
    "CHK-02": "阴性/空白与阳性/参比对照及分组重复明确，且符合对应质控/SAMPL 规范。",
    "CHK-03": "核心仪器均命中台账且为 available，预计机时不超过单机可用容量。",
    "CHK-04": "关键试剂、耗材、色谱柱与配件规格及库存覆盖本次需求。",
    "CHK-05": "样本数×组数×重复数算得需求 <= 可得库存量，来源与保存条件清晰。",
    "CHK-06": "分相工时与声明一致且 <= 时间窗/单班上限，预约窗与 Decimal 经费在限额内。",
    "CHK-07": "无受控触发项，或已持覆盖本方案的有效 IRB/IACUC/EHS 批件编号。",
    "CHK-08": "参数单位可换算，落在闭区间、步长网格、安全上下限及全部耦合互斥式内。",
    "CHK-09": "风险清单与量化降级阈值、替代路径及转人工停机节点同时具备。",
}
DEFAULT_BLOCK_CONDITIONS: dict[str, str] = {
    "CHK-01": "无法给出可证伪假设或可测量主要终点。",
    "CHK-02": "明确不设对照，或统计计划违反 SAMPL（裸 NS / 阈限型 p<0.05）。",
    "CHK-03": "关键设备不具备或超单机可用机时，且无替代或外协路径。",
    "CHK-04": "核心耗材/组件停产缺货且无替代方案。",
    "CHK-05": "样本缺口超过 50%（升格 blocker），或全部候选版本超在库样本。",
    "CHK-06": "分相总时长超单班/时间窗硬上限，或预算/预约窗越界。",
    "CHK-07": "伦理或安全审批被驳回，或检出触发项但完全未声明审批与防护状态。",
    "CHK-08": "关键参数越过安全/硬件/材料硬边界、偏离网格、触发互斥或单位不可换算。",
    "CHK-09": "无任何风险识别与异常停机/转人工预案。",
}


def _verbatim_slice(text: str, max_chars: int = 140) -> str:
    """Preserves full verbatim sentences up to max_chars; prefers sentence delimiters over commas."""
    s = text.strip()
    if len(s) <= max_chars:
        return s
    win = s[:max_chars]
    for sep in ("。", "！", "？", "；", ";", ". "):
        idx = win.rfind(sep)
        if idx >= 48:
            return win[: idx + len(sep)].strip()
    for sep in ("，", ",", "）", ")"):
        idx = win.rfind(sep)
        if idx >= 72:
            return win[: idx + 1]
    return win.rstrip()


@dataclass
class AxisAuditEntry:
    axis_id: str
    category: str
    category_zh: str
    status: str  # satisfied | conditionally_satisfied | missing | conflict | not_reported
    severity: str  # info | minor | major | blocker
    basis: str
    summary: str
    required_condition: str
    locator: str
    quote: str
    subchecks: dict[str, Any] = field(default_factory=dict)
    verdict_zh: str = ""
    pass_condition: str = ""
    block_condition: str = ""
    suggested_fix: str = ""
    citation: dict[str, str] | None = None
    checklist_source: str = "assets/review_catalog.json"


@dataclass
class SevenAxisReport:
    axes: list[AxisAuditEntry]
    consort_arrive_audit: dict[str, Any]
    sampl_audit: dict[str, Any]
    ethics_compliance_path: dict[str, Any]
    prospective_honesty: dict[str, Any]
    overall_verdict: str
    overall_verdict_zh: str
    missing_information: list[dict[str, Any]]
    required_conditions: list[str]
    confirmation_items: list[str]
    recommended_conditions: list[str] = field(default_factory=list)
    alternative_conditions: list[str] = field(default_factory=list)
    verdict_summary: dict[str, Any] = field(default_factory=dict)
    score: dict[str, Any] = field(default_factory=dict)
    pass_conditions: list[dict[str, Any]] = field(default_factory=list)
    block_conditions: list[dict[str, Any]] = field(default_factory=list)
    checklist_source: str = "assets/review_catalog.json"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SevenAxisAuditor:
    """Evaluates 9 granular Chinese checkpoints (plus any case-custom items) across all 7 experimental feasibility categories."""

    def audit(self, bundle: ParsedBundle, solved: SolverOutput) -> SevenAxisReport:
        all_lines = [sl for d in bundle.documents if d.readable for sl in d.lines if sl.text.strip()]
        narrative_lines = [
            sl
            for d in bundle.documents
            if d.readable
            and d.kind in {"md", "markdown", "txt", "pdf", "docx"}
            and Path(d.rel_path).name.lower() not in {"case.json", "input.json"}
            for sl in d.lines
            if sl.text.strip()
        ]
        proto_only_lines = [sl for sl in narrative_lines if Path(sl.file_rel).name.lower() != "task.md"]
        corpus_lines = proto_only_lines if proto_only_lines else (narrative_lines if narrative_lines else all_lines)
        full_text = "\n".join(sl.text for sl in (narrative_lines or all_lines)) + "\n" + bundle.task_text
        substantive = [sl for sl in corpus_lines if not sl.text.lstrip().startswith(("#", ">"))]
        fallback_line = substantive[0] if substantive else (corpus_lines[0] if corpus_lines else SourceLine("input", 1, "input#L1", "No readable source lines found."))

        catalog_by_id = {str(c.get("axis_id")): c for c in bundle.custom_checklist if isinstance(c, dict) and c.get("axis_id")}
        chk_src = bundle.checklist_source or "assets/review_catalog.json"

        c1 = self._audit_hypothesis_variables(full_text, corpus_lines, fallback_line)
        consort = self._audit_consort_arrive(full_text, bundle)
        sampl = self._audit_sampl(full_text, corpus_lines)
        c2 = self._audit_controls_design(full_text, corpus_lines, fallback_line, consort, sampl, solved, bundle)
        c3 = self._audit_equipment_readiness(solved, bundle, fallback_line)
        c4 = self._audit_materials_inventory(solved, bundle, fallback_line)
        c5 = self._audit_sample_capacity(solved, fallback_line)
        c6 = self._audit_time_cost(solved, fallback_line)
        ethics_path = self._build_ethics_compliance_path(full_text, bundle, corpus_lines, fallback_line)
        c7 = self._audit_ethics_safety(ethics_path, fallback_line, bundle.document_clauses)
        c8 = self._audit_parameters(solved, bundle, fallback_line)
        c9 = self._audit_risks_fallbacks(full_text, corpus_lines, fallback_line, bundle)

        axes = [c1, c2, c3, c4, c5, c6, c7, c8, c9]
        # Append any extra case-defined custom checklist categories beyond standard 9
        standard_tokens = ("假设", "变量", "对照", "设备", "仪器", "材料", "耗材", "试剂", "样本", "时间", "排期", "成本", "经费", "伦理", "安全", "参数", "风险", "异常", "hypothesis", "control", "equipment", "material", "sample", "time", "ethics", "safety", "parameter", "risk")
        if chk_src.startswith("case.json#"):
            for idx, cdef in enumerate(bundle.custom_checklist):
                cat_blob = (str(cdef.get("category_zh") or "") + " " + str(cdef.get("prompt_question") or "")).lower()
                if not any(tok in cat_blob for tok in standard_tokens):
                    axes.append(self._audit_custom_checkpoint(cdef, idx, full_text, corpus_lines, fallback_line, chk_src))

        for ax in axes:
            cdef = catalog_by_id.get(ax.axis_id, {})
            ax.verdict_zh = STATUS_ZH_MAP.get(ax.status, ax.status)
            ax.pass_condition = str(cdef.get("pass_condition") or DEFAULT_PASS_CONDITIONS.get(ax.axis_id, "有可定位原文与台账双重证实。"))
            ax.block_condition = str(cdef.get("block_condition") or DEFAULT_BLOCK_CONDITIONS.get(ax.axis_id, "存在硬冲突或关键前置条件缺失。"))
            ax.suggested_fix = ax.required_condition or "保持原文、台账与版本设定一致，变更参数时同步复算。"
            ax.checklist_source = chk_src
            if ax.citation is None:
                ax.citation = self._match_document_clause(bundle.document_clauses, ax.axis_id)

        missing_info: list[dict[str, Any]] = []
        for ax in axes:
            if ax.status in {"not_reported", "missing"}:
                missing_info.append({"axis_id": ax.axis_id, "category": ax.category, "detail": ax.summary, "locator": ax.locator})

        is_single_proto = len(solved.plan_results) == 1 and solved.plan_results[0].is_single_protocol_fallback
        rec_conds, alt_conds = self._build_separated_conditions(solved, ethics_path, axes)
        req_conds: list[str] = list(rec_conds)
        for ax in axes:
            if not ax.required_condition:
                continue
            should_include = (ax.status != "satisfied") if (is_single_proto or not solved.plan_results) else (ax.status == "not_reported")
            if should_include:
                line = f"[{ax.axis_id}] {ax.required_condition}"
                if line not in req_conds and not any(ax.required_condition in existing for existing in req_conds):
                    req_conds.append(line)
        if not req_conds:
            for ax in axes:
                if ax.status != "satisfied" and ax.required_condition:
                    req_conds.append(f"[{ax.axis_id}] {ax.required_condition}")
        confirmations = list(dict.fromkeys(rec_conds + alt_conds))
        if bundle.input_state in {"missing_input", "empty_input"}:
            overall, overall_zh = "insufficient_evidence", "信息不足"
        elif is_single_proto or not solved.plan_results:
            has_blocker = any(a.severity == "blocker" and a.status != "satisfied" for a in axes)
            all_sat = all(a.status == "satisfied" for a in axes)
            if has_blocker:
                overall, overall_zh = "infeasible", "不可行"
            elif all_sat:
                overall, overall_zh = "feasible", "可行"
            else:
                overall, overall_zh = "conditionally_feasible", "有条件可行"
        else:
            if solved.recommended_version is not None:
                rec = next(r for r in solved.plan_results if r.version_id == solved.recommended_version)
                overall, overall_zh = rec.verdict, rec.verdict_zh
                case_wide_axes = [a for a in axes if a.axis_id in {"CHK-01", "CHK-02", "CHK-07", "CHK-09"}]
                if any(a.severity == "blocker" and a.status != "satisfied" for a in case_wide_axes):
                    overall, overall_zh = "infeasible", "不可行"
                elif overall == "feasible" and any(a.status != "satisfied" for a in case_wide_axes):
                    overall, overall_zh = "conditionally_feasible", "有条件可行"
            else:
                overall, overall_zh = "infeasible", "不可行"

        verdict_summary = self._build_verdict_summary(axes, overall, overall_zh)
        if (is_single_proto or not solved.plan_results) and bundle.input_state == "ready":
            r0 = solved.plan_results[0] if solved.plan_results else None
            h_s = (
                f"工时 {r0.schedule.schedule_total_hours} h"
                if (r0 is not None and r0.schedule.schedule_total_hours not in {"0", "null", None})
                else "工时未明示"
            )
            unsat_ids = [a.axis_id for a in axes if a.status != "satisfied"]
            unsat_tag = f"（{'、'.join(unsat_ids)}）" if unsat_ids else ""
            solved.recommendation_rationale = (
                f"单版本方案核查（{overall_zh}）：共 {len(axes)} 项核查，"
                f"{verdict_summary['blocker_unmet']} 项阻断、{verdict_summary['findings']} 项未满足/需补修订{unsat_tag}（{h_s}）。"
            )
        score_rollup = self._build_score_rollup(axes, verdict_summary)
        pass_conds = [{"item_id": a.axis_id, "category": a.category_zh, "condition": a.pass_condition, "met": a.status == "satisfied"} for a in axes]
        block_conds = [
            {
                "item_id": a.axis_id,
                "category": a.category_zh,
                "condition": a.block_condition,
                "triggered": a.status != "satisfied" and (a.severity == "blocker" or a.status == "conflict"),
            }
            for a in axes
        ]

        honesty = self.scan_prospective_honesty(full_text, bundle)
        return SevenAxisReport(
            axes=axes,
            consort_arrive_audit=consort,
            sampl_audit=sampl,
            ethics_compliance_path=ethics_path,
            prospective_honesty=honesty,
            overall_verdict=overall,
            overall_verdict_zh=overall_zh,
            missing_information=missing_info,
            required_conditions=req_conds,
            confirmation_items=confirmations,
            recommended_conditions=rec_conds,
            alternative_conditions=alt_conds,
            verdict_summary=verdict_summary,
            score=score_rollup,
            pass_conditions=pass_conds,
            block_conditions=block_conds,
            checklist_source=chk_src,
        )

    @staticmethod
    def _match_document_clause(clauses: list[DocumentClause], axis_id: str) -> dict[str, str] | None:
        kw_map = {
            "CHK-03": ("设备", "手册", "仪器", "操作", "manual", "instrument"),
            "CHK-04": ("材料", "耗材", "试剂", "色谱柱", "material", "reagent"),
            "CHK-05": ("样本", "受试者", "入组", "外周血", "sample", "specimen"),
            "CHK-06": ("时间", "排期", "周期", "schedule", "window"),
            "CHK-07": ("伦理", "批件", "审批", "安全", "irb", "iacuc", "ehs", "safety"),
            "CHK-08": ("参数", "柱温", "温度", "流速", "进样", "范围", "上限", "parameter", "range"),
        }
        kws = kw_map.get(axis_id)
        if not kws:
            return None
        for cl in clauses:
            blob = f"{cl.title} {cl.text}".lower()
            if any(k in blob for k in kws):
                return {"doc_id": cl.doc_id, "clause_id": cl.clause_id, "locator": cl.locator, "quote": _verbatim_slice(cl.text)}
        return None

    @staticmethod
    def _audit_custom_checkpoint(
        cdef: dict[str, Any], idx: int, text: str, lines: list[SourceLine], fb: SourceLine, chk_src: str
    ) -> AxisAuditEntry:
        cat_zh = str(cdef.get("category_zh") or f"定制检查项{idx + 1}")
        ax_id = str(cdef.get("axis_id") or f"CHK-C{idx + 1:02d}")
        hit_ln = next((sl for sl in lines if cat_zh.lower() in sl.text.lower() and not sl.text.lstrip().startswith("#")), None)
        if hit_ln is not None:
            return AxisAuditEntry(
                ax_id, f"custom_{idx + 1}", cat_zh, "conditionally_satisfied", str(cdef.get("default_severity") or "major"),
                str(cdef.get("evidence_basis") or "案例自定义检查项"),
                f"方案中检出「{cat_zh}」相关表述，需按案例条款人工复核。",
                f"按「{cdef.get('prompt_question', cat_zh)}」补充核验依据。",
                hit_ln.locator, _verbatim_slice(hit_ln.text), {"custom": True}, checklist_source=chk_src,
            )
        return AxisAuditEntry(
            ax_id, f"custom_{idx + 1}", cat_zh, "not_reported", str(cdef.get("default_severity") or "major"),
            str(cdef.get("evidence_basis") or "案例自定义检查项"),
            f"未在方案原文中定位到「{cat_zh}」明确证据，按不确定处理。",
            f"补充「{cat_zh}」对应方案条款或确认适用性。",
            fb.locator, _verbatim_slice(fb.text), {"custom": True}, checklist_source=chk_src,
        )

    @staticmethod
    def _build_verdict_summary(axes: list[AxisAuditEntry], overall: str, overall_zh: str) -> dict[str, Any]:
        counts = {
            "satisfied": sum(1 for a in axes if a.status == "satisfied"),
            "conditionally_satisfied": sum(1 for a in axes if a.status in {"conditionally_satisfied", "partial"}),
            "missing": sum(1 for a in axes if a.status == "missing"),
            "conflict": sum(1 for a in axes if a.status in {"conflict", "violated"}),
            "not_reported": sum(1 for a in axes if a.status in {"not_reported", "uncertain"}),
            "total": len(axes),
        }
        sev_counts = {
            "blocker": sum(1 for a in axes if a.severity == "blocker"),
            "major": sum(1 for a in axes if a.severity == "major"),
            "minor": sum(1 for a in axes if a.severity == "minor"),
            "info": sum(1 for a in axes if a.severity == "info"),
        }
        blockers = [a for a in axes if a.severity == "blocker"]
        blocker_unmet = sum(1 for a in blockers if a.status != "satisfied")
        findings_cnt = sum(1 for a in axes if a.status != "satisfied")
        return {
            "conclusion": overall_zh,
            "conclusion_code": overall,
            "counts": counts,
            "severity_counts": sev_counts,
            "blocker_total": len(blockers),
            "blocker_unmet": blocker_unmet,
            "findings": findings_cnt,
            "total_items": len(axes),
            "rule": "任一 blocker 未满足或全部候选版存在硬阻断→不可行；否则有未满足项→有条件可行；全部满足→可行。",
        }

    @staticmethod
    def _build_score_rollup(axes: list[AxisAuditEntry], verdict_summary: dict[str, Any]) -> dict[str, Any]:
        per_cat: dict[str, float] = {}
        grouped: dict[str, list[int]] = {}
        for ax in axes:
            w = SCORE_WEIGHTS.get(ax.status, 50)
            grouped.setdefault(ax.category_zh, []).append(w)
        for cat, vals in sorted(grouped.items()):
            per_cat[cat] = round(sum(vals) / len(vals), 1)
        overall = round(sum(per_cat.values()) / len(per_cat), 1) if per_cat else 0.0
        cc = verdict_summary.get("conclusion_code")
        if cc == "infeasible":
            overall = min(overall, 59.9)
            grade = "不可行"
        elif cc == "insufficient_evidence":
            overall = 0.0
            grade = "信息不足"
        elif cc == "feasible":
            grade = "可行"
        elif cc == "conditionally_feasible":
            grade = "有条件可行"
        else:
            grade = str(verdict_summary.get("conclusion") or "有条件可行")
        return {
            "per_category": per_cat,
            "overall": overall,
            "grade": grade,
            "scored_items": len(axes),
            "counts_consistent": verdict_summary.get("counts", {}).get("total") == len(axes),
            "weights": {"satisfied": 100, "conditionally_satisfied": 60, "not_reported": 50, "missing": 40, "conflict": 0},
        }

    @staticmethod
    def _build_separated_conditions(
        solved: SolverOutput, ethics_path: dict[str, Any], axes: list[AxisAuditEntry]
    ) -> tuple[list[str], list[str]]:
        rec_list: list[str] = []
        alt_list: list[str] = []
        is_single_proto = len(solved.plan_results) == 1 and solved.plan_results[0].is_single_protocol_fallback
        if is_single_proto or not solved.plan_results:
            for ax in axes:
                if ax.status != "satisfied" and ax.required_condition:
                    rec_list.append(f"[{ax.axis_id}] {ax.required_condition}")
            return rec_list, alt_list

        viable = sorted([r for r in solved.plan_results if r.verdict != "infeasible"], key=lambda r: r.score_tuple)
        if not viable:
            for ax in axes:
                if ax.status != "satisfied" and ax.required_condition:
                    rec_list.append(f"[{ax.axis_id}] {ax.required_condition}")
            return rec_list, alt_list

        rec = viable[0]
        rec_seen: set[str] = set()
        detailed_res_names = {rm.matched_name for rm in rec.resources if rm.state in {"outsourceable", "procurement_required"}}
        for g in rec.conditional_gates:
            if g["code"].startswith(("RESOURCE_OUTSOURCEABLE:", "RESOURCE_PROCUREMENT_REQUIRED:")) and any(n in g["code"] or n in g["required_condition"] for n in detailed_res_names):
                rec_seen.add(g["code"])
                continue
            msg = f"[推荐版 {rec.version_id}] {g['required_condition']}"
            if msg not in rec_list:
                rec_list.append(msg)
                rec_seen.add(g["code"])
        for rm in rec.resources:
            if rm.state == "outsourceable":
                lt_s = f"（提前 {rm.lead_time_days} 天）" if rm.lead_time_days else ""
                msg = f"[推荐版 {rec.version_id}] 提交外协预约单：{rm.matched_name}{lt_s}。"
                if msg not in rec_list:
                    rec_list.append(msg)
            elif rm.state == "procurement_required":
                cost_s = f"单价 {rm.unit_cost}、" if rm.unit_cost and rm.unit_cost != "0" else ""
                lt_s = f"货期 {rm.lead_time_days} 天" if rm.lead_time_days else "确认货期"
                msg = f"[推荐版 {rec.version_id}] 完成采购到位：{rm.matched_name}（{cost_s}{lt_s}）。"
                if msg not in rec_list:
                    rec_list.append(msg)
        if rec.schedule.schedule_total_hours and rec.schedule.schedule_total_hours != "0":
            slot_msg = f"[推荐版 {rec.version_id}] 锁定平台机时预约（{rec.schedule.schedule_total_hours} h，{rec.schedule.booking_windows or 1} 个窗口）。"
            if slot_msg not in rec_list:
                rec_list.append(slot_msg)

        if len(viable) >= 2:
            alt = viable[1]
            rec_res_names = {rm.matched_name for rm in rec.resources}
            for rm in alt.resources:
                if rm.state in {"procurement_required", "outsourceable"} and rm.matched_name not in rec_res_names:
                    cost_s = f"单价 {rm.unit_cost}、" if rm.unit_cost and rm.unit_cost != "0" else ""
                    lt_s = f"货期 {rm.lead_time_days} 天" if rm.lead_time_days else "需确认周期"
                    act = "额外采购" if rm.state == "procurement_required" else "额外外协"
                    alt_list.append(f"[备选版 {alt.version_id}] {act}：{rm.matched_name}（{cost_s}{lt_s}）。")
            for g in alt.conditional_gates:
                if g["code"] not in rec_seen and not g["code"].startswith("RESOURCE_"):
                    alt_list.append(f"[备选版 {alt.version_id}] {g['required_condition']}")
        return rec_list, alt_list

    @staticmethod
    def _find_first_line(lines: list[SourceLine], keywords: tuple[str, ...], fallback: SourceLine) -> tuple[bool, SourceLine]:
        heading_match: SourceLine | None = None
        for sl in lines:
            low = sl.text.lower()
            if any(kw in low for kw in keywords):
                stripped = sl.text.lstrip()
                if stripped.startswith(("#", ">")):
                    if heading_match is None:
                        heading_match = sl
                    continue
                return True, sl
        if heading_match is not None:
            return True, heading_match
        return False, fallback

    def _audit_hypothesis_variables(self, text: str, lines: list[SourceLine], fb: SourceLine) -> AxisAuditEntry:
        has_hyp, hyp_ln = self._find_first_line(lines, ("假设", "假说", "目标", "hypothesis", "objective", "aim", "h0", "h1", "depth profiling", "validated"), fb)
        has_var, var_ln = self._find_first_line(lines, ("自变量", "因变量", "主要终点", "指标", "判读标准", "variable", "endpoint", "readout", "flux", "rejection", "yield", "rsd", "relative standard deviation", "target <="), fb)
        if has_hyp and has_var:
            return AxisAuditEntry("CHK-01", "hypothesis_and_variables", "假设与变量", "satisfied", "info", "实验设计规范/SOP", "可检验假设、自变量、因变量与量化主要终点均已明确绑定。", "", hyp_ln.locator, _verbatim_slice(hyp_ln.text), {"hypothesis_found": True, "variables_found": True})
        if has_hyp or has_var:
            ln = hyp_ln if has_hyp else var_ln
            miss = "量化自/因变量与主要终点" if has_hyp else "可证伪研究假设"
            return AxisAuditEntry("CHK-01", "hypothesis_and_variables", "假设与变量", "conditionally_satisfied", "major", "实验设计规范", f"仅明确部分设计要素，缺失{miss}。", f"开工前补充{miss}与量化判读标准。", ln.locator, _verbatim_slice(ln.text), {"hypothesis_found": has_hyp, "variables_found": has_var})
        return AxisAuditEntry("CHK-01", "hypothesis_and_variables", "假设与变量", "missing", "major", "实验设计规范", "原文未报告可检验假设与量化变量终点（检索未命中）。", "补充可证伪假设、自变量、因变量及主要终点判读阈值。", fb.locator, _verbatim_slice(fb.text), {"hypothesis_found": False, "variables_found": False})

    @staticmethod
    def _audit_consort_arrive(text: str, bundle: ParsedBundle) -> dict[str, Any]:
        plan_controls = [p.controls for p in bundle.candidate_plans if p.controls]
        plan_stats = [p.statistics_plan for p in bundle.candidate_plans if p.statistics_plan]
        blob = (text + " " + json.dumps(plan_controls + plan_stats, ensure_ascii=False)).lower()
        clause_neg = re.compile(r"(?:不涉及|无需|无须|不含|非动物|exempt|no\s+human|no\s+animal|not\s+involve)", re.IGNORECASE)
        biomed_re = re.compile(r"(?:患者|受试者|临床试验|小鼠|大鼠|动物实验|实验动物|\brct\b|\bclinical\s+trial\b|\bin\s+vivo\b|\biacuc\b|\birb\b|检验效能|把握度|\bstatistical\s+power\b|\bpower\s+(?:analysis|calculation)\b|\balpha\s*=|\b1-beta\b|\bcohen\b|随机对照|盲法)", re.IGNORECASE)
        is_clinical_or_power = any(
            biomed_re.search(cl) and not clause_neg.search(cl)
            for cl in re.split(r"[。；;！!\n]", blob)
            if cl.strip()
        )

        def _hit(tokens: tuple[str, ...]) -> str:
            return "reported" if any(t in blob for t in tokens) else "not_reported"

        if not is_clinical_or_power:
            return {
                "standard": "Bench QC / Replicate & Acceptance Criteria (non-clinical)",
                "design_regime": "physico_chemical_bench",
                "blank_or_negative_control": _hit(("空白对照", "阴性对照", "空白基线", "blank control", "negative control", "空白电解液", "water blank", "calibration blank", "srm blank")),
                "positive_or_reference_control": _hit(("阳性对照", "标准对照", "参比", "positive control", "reference standard", "reference film", "标定组", "duplicate center-point")),
                "parallel_replicates": _hit(("双平行", "独立平行", "平行重复", "平行测定", "replicate", "duplicate", "triplicate")),
                "calibration_or_drift_check": _hit(("校准", "准直", "偏移", "基线", "标定", "calibrat", "drift")),
                "quantitative_acceptance_criteria": _hit((">=", "<=", "±", "rsd", "fe_", "回收率", "偏差", "截留率", "透过率")),
                "clinical_blinding_and_power": "not_applicable_non_clinical_bench",
            }

        return {
            "standard": "CONSORT 2025 / ARRIVE 2.0",
            "design_regime": "clinical_or_statistical_power",
            "blank_or_negative_control": _hit(("空白对照", "阴性对照", "blank control", "negative control", "water blank", "vehicle", "calibration blank", "blank calibration")),
            "positive_or_reference_control": _hit(("阳性对照", "标准对照", "参比", "positive control", "reference standard", "reference film", "replicate film", "sham")),
            "randomization": _hit(("随机", "randomiz", "random order", "latin square", "block random")),
            "blinding": _hit(("盲法", "双盲", "单盲", "blind", "masked")),
            "biological_vs_technical_replicates": _hit(("生物学重复", "技术重复", "biological replicate", "technical replicate", "独立批次")),
            "power_alpha": _hit(("alpha", "α=", "α =", "第一类错误", "significance level")),
            "power_1_minus_beta": _hit(("1-β", "1-beta", "power", "检验效能", "把握度", "0.80", "80%")),
            "power_effect_size": _hit(("effect_size", "effect size", "效应量", "cohen", "hedges", "最小可检出差")),
            "power_attrition": _hit(("attrition", "dropout", "脱落", "损耗", "失访", "样本损耗")),
        }

    @staticmethod
    def _audit_sampl(text: str, lines: list[SourceLine]) -> dict[str, Any]:
        if not STAT_CONTEXT_RE.search(text):
            return {"triggered": False, "status": "not_applicable", "violations": [], "required_tuple": {}}
        violations: list[dict[str, str]] = []
        for sl in lines:
            for m_ns in SAMPL_BARE_NS_RE.finditer(sl.text):
                pre = sl.text[max(0, m_ns.start() - 18) : m_ns.start()]
                if not SAMPL_PROHIBIT_PREFIX_RE.search(pre):
                    violations.append({"code": "SAMPL_BARE_NS", "detail": "Bare 'NS' / 'not significant' without exact p-value.", "locator": sl.locator, "quote": _verbatim_slice(sl.text)})
                    break
            for m_p in SAMPL_THRESHOLD_P_RE.finditer(sl.text):
                pre = sl.text[max(0, m_p.start() - 18) : m_p.start()]
                if not SAMPL_PROHIBIT_PREFIX_RE.search(pre) and not SAMPL_EXACT_P_OR_LT001_RE.search(sl.text):
                    violations.append({"code": "SAMPL_THRESHOLD_P", "detail": "Threshold-only p-value (e.g., p<0.05) reported; SAMPL requires exact p (only p<0.001 allowed as inequality).", "locator": sl.locator, "quote": _verbatim_slice(sl.text)})
                    break
        low = text.lower()
        req_tuple = {
            "assumptions_check": "reported" if any(k in low for k in ("shapiro", "levene", "正态", "方差齐性", "normality", "homoscedast")) else "not_reported",
            "test_stat_and_df": "reported" if any(k in low for k in ("df", "自由度", "f(", "t(", "chi2", "χ²")) else "not_reported",
            "exact_p_rule": "violated" if violations else ("reported" if any(k in low for k in ("精确p", "exact p", "p=", "p < 0.001", "双侧p")) else "not_reported"),
            "effect_size_and_95ci": "reported" if any(k in low for k in ("95% ci", "95%ci", "置信区间", "cohen", "hedges", "eta", "效应量")) else "not_reported",
            "multiplicity_correction": "reported" if any(k in low for k in ("fdr", "benjamini", "holm", "bonferroni", "tukey", "多重比较", "多重校正")) else "not_reported",
        }
        status = "violated" if violations else ("satisfied" if all(v == "reported" for v in req_tuple.values()) else "conditionally_satisfied")
        return {"triggered": True, "status": status, "violations": violations, "required_tuple": req_tuple}

    def _audit_controls_design(
        self, text: str, lines: list[SourceLine], fb: SourceLine, consort: dict[str, Any], sampl: dict[str, Any], solved: SolverOutput, bundle: ParsedBundle | None = None
    ) -> AxisAuditEntry:
        # 1. Explicit "no control" statement ALWAYS takes priority
        for sl in lines:
            if not sl.text.lstrip().startswith(("#", ">")) and NO_CONTROL_RE.search(sl.text):
                return AxisAuditEntry(
                    "CHK-02", "controls_and_design", "对照与重复", "missing", "major",
                    "SOP 对照与分组方法学",
                    "方案原文明确不设对照组，处理效应与时间/批次效应无法分离。",
                    "补设阴性/空白对照及适用时的阳性/参比对照，并写明分组与重复安排。",
                    sl.locator, _verbatim_slice(sl.text), {"explicit_no_control": True},
                )

        _, ln = self._find_first_line(lines, ("阴性对照", "空白对照", "阳性对照", "参比", "对照", "control", "blank", "随机", "power", "sampl"), fb)
        has_neg = consort["blank_or_negative_control"] == "reported"
        has_pos = consort["positive_or_reference_control"] == "reported"
        sampl_bad = bool(sampl.get("violations"))
        regime = consort.get("design_regime", "clinical_or_statistical_power")

        missing_ctrl_vids = [
            pr.version_id
            for pr in solved.plan_results
            if any(g["code"] in {"MISSING_POSITIVE_CONTROL", "MISSING_NEGATIVE_CONTROL"} for g in pr.conditional_gates)
        ]
        passing_ctrl_vids = [pr.version_id for pr in solved.plan_results if pr.version_id not in missing_ctrl_vids]

        if sampl_bad:
            v0 = sampl["violations"][0]
            return AxisAuditEntry(
                "CHK-02", "controls_and_design", "对照与重复", "conflict", "major",
                "SAMPL 统计规范",
                f"统计口径违规（{v0['code']}）：禁裸写 NS 或阈限型 p<0.05。",
                "改报告精确双侧 p 值（仅 <0.001 可用不等号）、自由度 df、效应量及 95% CI。",
                v0["locator"], v0["quote"], {"regime": regime, "sampl_violations": len(sampl["violations"])},
            )

        if missing_ctrl_vids and has_neg and has_pos:
            pos_hit, pos_ln = self._find_first_line(lines, ("阳性对照", "参比标定", "参比电极", "positive control", "reference", "replicate film"), fb)
            miss_plan = next((p for p in (bundle.candidate_plans if bundle else []) if p.version_id == missing_ctrl_vids[0]), None)
            if pos_hit:
                c2_loc = pos_ln.locator
                c2_qte = _verbatim_slice(pos_ln.text)
            elif miss_plan is not None and miss_plan.controls:
                c2_loc = f"{miss_plan.locator}/controls_specified"
                c2_qte = json.dumps(miss_plan.controls, ensure_ascii=False)
            else:
                c2_loc = ln.locator
                c2_qte = _verbatim_slice(ln.text)
            miss_s = "、".join(missing_ctrl_vids)
            pass_s = "、".join(passing_ctrl_vids) if passing_ctrl_vids else "其余版本"
            return AxisAuditEntry(
                "CHK-02", "controls_and_design", "对照与重复", "conditionally_satisfied", "major",
                "SOP 对照与平行重复规范",
                f"SOP 要求空白与参比双对照；{miss_s} 缺阳性/参比对照，{pass_s} 配置齐全。",
                f"若启用 {miss_s} 须补阳性/参比对照；采纳 {solved.recommended_version or pass_s} 可满足对照要求。",
                c2_loc, c2_qte,
                {"regime": regime, "missing_control_versions": missing_ctrl_vids, "passing_versions": passing_ctrl_vids},
            )

        if regime == "physico_chemical_bench":
            bench_gaps: list[str] = []
            if not has_neg:
                bench_gaps.append("空白/阴性对照")
            if not has_pos:
                bench_gaps.append("阳性/参比对照")
            if consort.get("parallel_replicates") != "reported":
                bench_gaps.append("平行重复")
            if consort.get("quantitative_acceptance_criteria") != "reported":
                bench_gaps.append("量化验收标准")
            if not bench_gaps:
                return AxisAuditEntry(
                    "CHK-02", "controls_and_design", "对照与重复", "satisfied", "info",
                    "台架质控与参比 SOP",
                    "空白基线、阳性参比、平行重复与量化验收判据均已完整规定。",
                    "", ln.locator, _verbatim_slice(ln.text), {"regime": regime, "controls_reported": True},
                )
            if has_neg or has_pos:
                return AxisAuditEntry(
                    "CHK-02", "controls_and_design", "对照与重复", "conditionally_satisfied", "major",
                    "台架质控与参比 SOP",
                    f"对照与质控部分完备，缺少{'、'.join(bench_gaps)}。",
                    f"开工前补充{'、'.join(bench_gaps)}设计。",
                    ln.locator, _verbatim_slice(ln.text), {"regime": regime, "gaps": bench_gaps},
                )
            return AxisAuditEntry(
                "CHK-02", "controls_and_design", "对照与重复", "missing", "major",
                "台架质控与参比 SOP",
                "未报告阴性空白与阳性参比对照配置（不得默认已满足）。",
                "补充空白基线、阳性参比对照及平行重复次数。",
                fb.locator, _verbatim_slice(fb.text), {"regime": regime},
            )

        power_keys = ("power_alpha", "power_1_minus_beta", "power_effect_size", "power_attrition")
        missing_power = [k for k in power_keys if consort.get(k) != "reported"]
        if has_neg and has_pos and not missing_power and consort.get("randomization") == "reported":
            return AxisAuditEntry(
                "CHK-02", "controls_and_design", "对照与重复", "satisfied", "info",
                "CONSORT 2025 / ARRIVE 2.0",
                "空白与阳性双对照、随机化及功效四要素均已完整载明。",
                "", ln.locator, _verbatim_slice(ln.text), {"regime": regime, "controls_reported": True},
            )
        if has_neg or has_pos:
            gaps = [g for g, ok in (("阴性对照", has_neg), ("阳性对照", has_pos), ("随机化", consort.get("randomization") == "reported")) if not ok] + missing_power
            return AxisAuditEntry(
                "CHK-02", "controls_and_design", "对照与重复", "conditionally_satisfied", "major",
                "CONSORT 2025 / ARRIVE 2.0",
                f"对照方案部分明确，尚缺{'、'.join(gaps[:4])}。",
                f"正式入组前补齐{'、'.join(gaps[:4])}说明。",
                ln.locator, _verbatim_slice(ln.text), {"regime": regime, "gaps": gaps},
            )
        return AxisAuditEntry(
            "CHK-02", "controls_and_design", "对照与重复", "missing", "major",
            "CONSORT 2025 / ARRIVE 2.0",
            "未报告对照组、随机盲法与功效样本量计算（不得默认已满足）。",
            "补齐阴阳性对照、随机化及 alpha/1-beta/effect_size/attrition 论证。",
            fb.locator, _verbatim_slice(fb.text), {"regime": regime},
        )

    @staticmethod
    def _audit_equipment_readiness(solved: SolverOutput, bundle: ParsedBundle, fb: SourceLine) -> AxisAuditEntry:
        items = solved.inventory_summary.get("items") or []
        plan_eq = [rm for pr in solved.plan_results for rm in pr.resources]
        equip_rows = [r for r in items if any(t in str(r.get("category", "")).lower() for t in ("equip", "设备", "仪", "device", "platform"))]
        if not items and not plan_eq:
            return AxisAuditEntry("CHK-03", "equipment_readiness", "设备状态与可用机时", "not_reported", "major", "设备台账", "未提供设备台账，无法确认仪器就绪度与机时容量。", "补充平台设备清单、四态可用性及剩余可预约机时。", fb.locator, _verbatim_slice(fb.text))
        unav_blockers = [b for pr in solved.plan_results for b in pr.hard_blockers if b["code"].startswith("RESOURCE_UNAVAILABLE:")]
        hrs_blockers = [b for pr in solved.plan_results for b in pr.hard_blockers if b["code"].startswith("INSTRUMENT_HOURS_EXCEEDED:")]
        eq_blockers = unav_blockers + hrs_blockers
        eq_gates = [g for pr in solved.plan_results for g in pr.conditional_gates if g["code"].startswith(("RESOURCE_OUTSOURCEABLE:", "RESOURCE_PROCUREMENT_REQUIRED:"))]
        rec = next((r for r in solved.plan_results if r.version_id == solved.recommended_version), None)
        rec_eq_gates = (
            [g for g in rec.conditional_gates if g["code"].startswith(("RESOURCE_OUTSOURCEABLE:", "RESOURCE_PROCUREMENT_REQUIRED:"))]
            if rec is not None
            else []
        )
        if eq_blockers:
            primary = unav_blockers[0] if unav_blockers else hrs_blockers[0]
            if rec is None:
                return AxisAuditEntry("CHK-03", "equipment_readiness", "设备状态与可用机时", "conflict", "blocker", "设备台账与机时上限", f"全部方案存在设备不可用或机时超限硬冲突（{primary['code']}）。", primary["required_condition"], primary["locator"], primary["quote"])
            parts: list[str] = []
            if unav_blockers:
                u_loc = unav_blockers[0]["locator"].split("#")[-1]
                parts.append(f"不具备（#{u_loc}）")
            if hrs_blockers:
                h_loc = hrs_blockers[0]["locator"].split("#")[-1]
                parts.append(f"超机时（#{h_loc}）")
            if rec_eq_gates:
                rg0 = rec_eq_gates[0]
                g_loc = rg0["locator"].split("#")[-1]
                act_tag = "需外协" if rg0["code"].startswith("RESOURCE_OUTSOURCEABLE:") else "需采购"
                parts.append(f"{rec.version_id}{act_tag}（#{g_loc}）")
                req_s = f"禁用含不具备/超机时版本；{rg0['required_condition']}"
            else:
                parts.append(f"{rec.version_id}达标")
                req_s = f"禁用含不具备/超机时版本；采纳推荐版 {rec.version_id}。"
            return AxisAuditEntry(
                "CHK-03", "equipment_readiness", "设备状态与可用机时", "conflict", "blocker", "设备台账与机时上限",
                f"设备核查（{len(equip_rows) or len(plan_eq)}项）：{'、'.join(parts)}。",
                req_s, primary["locator"], primary["quote"],
                {"equipment_count": len(equip_rows), "blockers": len(eq_blockers), "rec_eq_gates": len(rec_eq_gates)},
            )
        if bundle.unmatched_models:
            u0 = bundle.unmatched_models[0]
            return AxisAuditEntry(
                "CHK-03", "equipment_readiness", "设备状态与可用机时", "not_reported", "major", "设备台账与型号比对",
                f"方案点名型号 {u0.model} 未出现在资源台账中（按未知处理，不得默认已具备）。",
                f"补充 {u0.model} 台账状态、精度与到位时间，或改用清单内已具备型号。",
                u0.locator, u0.quote, {"unmatched_models": [u.model for u in bundle.unmatched_models]},
            )
        if eq_gates:
            g0 = eq_gates[0]
            return AxisAuditEntry(
                "CHK-03", "equipment_readiness", "设备状态与可用机时", "conditionally_satisfied", "major", "设备台账与机时上限",
                f"设备无硬阻断，需提前落实外协或采购确认（{g0['locator']}）。",
                g0["required_condition"], g0["locator"], g0["quote"],
                {"equipment_count": len(equip_rows), "blockers": 0, "gates": len(eq_gates)},
            )
        r0 = equip_rows[0] if equip_rows else (items[0] if items else None)
        if r0 is not None:
            return AxisAuditEntry("CHK-03", "equipment_readiness", "设备状态与可用机时", "satisfied", "info", "设备台账与机时上限", "方案点名设备均命中台账且为已具备，各版机时处于可用容量内。", "", r0["locator"], r0["quote"])
        pm0 = plan_eq[0]
        return AxisAuditEntry("CHK-03", "equipment_readiness", "设备状态与可用机时", "satisfied", "info", "方案设备状态声明", "方案声明所需设备均处 available 状态。", "", pm0.locator, pm0.quote)

    @staticmethod
    def _audit_materials_inventory(solved: SolverOutput, bundle: ParsedBundle, fb: SourceLine) -> AxisAuditEntry:
        items = solved.inventory_summary.get("items") or []
        mat_rows = [r for r in items if any(t in str(r.get("category", "")).lower() for t in ("mat", "材料", "耗材", "试剂", "reagent", "consumable"))]
        if not items:
            # Check if candidate plans themselves declared material/window procurement status
            proc_gates = [g for pr in solved.plan_results for g in pr.conditional_gates if g["code"].startswith("RESOURCE_PROCUREMENT_REQUIRED:")]
            if proc_gates:
                g0 = proc_gates[0]
                return AxisAuditEntry("CHK-04", "materials_and_consumables", "试剂耗材与配件库存", "conditionally_satisfied", "major", "方案配件与采购声明", f"部分候选方案配件需采购（{g0['code']}）。", g0["required_condition"], g0["locator"], g0["quote"])
            return AxisAuditEntry("CHK-04", "materials_and_consumables", "试剂耗材与配件库存", "not_reported", "major", "耗材与采购台账", "未提供试剂耗材清单，不得默认库存满足。", "补充关键耗材、配件规格、在库数量与采购货期。", fb.locator, _verbatim_slice(fb.text))
        unav_mats = [r for r in (mat_rows or items) if r.get("state") == "unavailable" and any(rm.matched_name == r.get("name") for pr in solved.plan_results for rm in pr.resources)]
        proc_rows = [r for r in (mat_rows or items) if r.get("state") in {"procurement_required", "unavailable"}]
        if proc_rows:
            r0 = unav_mats[0] if unav_mats else proc_rows[0]
            rec = next((r for r in solved.plan_results if r.version_id == solved.recommended_version), None)
            rec_needs_proc = rec is not None and any(rm.state == "procurement_required" for rm in rec.resources)
            st_tok = "conflict" if unav_mats else "conditionally_satisfied"
            sev_tok = "blocker" if unav_mats else "major"
            if rec is not None and not rec_needs_proc:
                summary = f"台账检出 {len(proc_rows)} 项待采/缺件（如 {r0['name']}，货期 {r0.get('lead_time_days') or '?'} 天）；推荐版 {rec.version_id} 已规避采购依赖。"
                req = f"若启用含 {r0['name']} 的备选版须提前完成采购（货期 {r0.get('lead_time_days') or '?'} 天）；采纳 {rec.version_id} 可免采购。"
            else:
                summary = f"关键耗材/配件存在 {len(proc_rows)} 项待采购或不可用（如 {r0['name']}，货期 {r0.get('lead_time_days') or '?'} 天）。"
                req = f"开工前完成 {r0['name']} 申购验收并核验批次规格。"
            return AxisAuditEntry("CHK-04", "materials_and_consumables", "试剂耗材与配件库存", st_tok, sev_tok, "耗材与采购台账", summary, req, r0["locator"], r0["quote"], {"procurement_or_unavailable": len(proc_rows)})
        r0 = mat_rows[0] if mat_rows else items[0]
        return AxisAuditEntry("CHK-04", "materials_and_consumables", "试剂耗材与配件库存", "satisfied", "info", "耗材与采购台账", f"已核对 {len(mat_rows) or len(items)} 项试剂耗材与配件，均在库充足。", "", r0["locator"], r0["quote"])

    @staticmethod
    def _audit_sample_capacity(solved: SolverOutput, fb: SourceLine) -> AxisAuditEntry:
        if not solved.plan_results:
            return AxisAuditEntry("CHK-05", "sample_capacity", "样本来源与容量核算", "not_reported", "major", "样本台账", "未提供候选方案样本需求量与库存台账。", "明示样本数×组数×重复数并与在库样本量比对。", fb.locator, _verbatim_slice(fb.text))
        is_single_proto = len(solved.plan_results) == 1 and solved.plan_results[0].is_single_protocol_fallback
        deficits = [(pr.version_id, pr.sample_check) for pr in solved.plan_results if pr.sample_check.get("status") in {"blocker", "deficit"}]
        rec = next((r for r in solved.plan_results if r.version_id == solved.recommended_version), None)
        if deficits:
            vid, sc = deficits[0]
            if is_single_proto:
                sev = "blocker" if sc.get("status") == "blocker" else "major"
                p_loc = sc.get("protocol_locator") or sc["locator"]
                p_qte = sc.get("protocol_quote") or sc["quote"]
                return AxisAuditEntry(
                    "CHK-05", "sample_capacity", "样本来源与容量核算", "conflict", sev, "样本库存台账",
                    f"样本库存不足冲突：{sc.get('formula')}（缺口 {sc.get('shortfall')} 份，占比 {sc.get('deficit_ratio', '')}）。",
                    f"补充至少 {sc.get('shortfall')} 份样本，或下调组数/重复数并重算功效。",
                    p_loc, p_qte, {"required": sc.get("required"), "available": sc.get("available"), "shortfall": sc.get("shortfall")},
                )
            if rec is None:
                return AxisAuditEntry("CHK-05", "sample_capacity", "样本来源与容量核算", "conflict", "blocker", "样本库存台账", f"{vid} 样本库存不足硬冲突（{sc.get('formula')}）。", "补制备合格样本或缩减批次样本量至库存上限内。", sc["locator"], sc["quote"])
            rec_s = f"推荐版 {rec.version_id} 仅需 {rec.sample_check.get('required')} 份（在库 {rec.sample_check.get('available')} 份充足）"
            return AxisAuditEntry("CHK-05", "sample_capacity", "样本来源与容量核算", "conflict", "blocker", "样本库存台账", f"{vid} 样本超库冲突（{sc.get('required')}>{sc.get('available')}）；{rec_s}。", f"采纳 {rec.version_id} 或为 {vid} 补充样本制备后再开工。", sc["locator"], sc["quote"])
        s0 = solved.plan_results[0].sample_check
        if s0.get("status") == "not_reported":
            return AxisAuditEntry("CHK-05", "sample_capacity", "样本来源与容量核算", "not_reported", "major", "样本库存台账", "未在台账中检出样本库存行，无法核验样本余量。", "补充样本来源、保存条件与在库数量台账。", s0["locator"], s0["quote"])
        return AxisAuditEntry("CHK-05", "sample_capacity", "样本来源与容量核算", "satisfied", "info", "样本库存台账", f"全部方案样本需求均不超过在库总量（{s0.get('formula')}）。", "", s0["locator"], s0["quote"])

    @staticmethod
    def _audit_time_cost(solved: SolverOutput, fb: SourceLine) -> AxisAuditEntry:
        if not solved.plan_results:
            return AxisAuditEntry("CHK-06", "time_and_cost", "分相排期与前瞻经费", "not_reported", "major", "前瞻费率与排期合同", "未提供结构化排期工时或预算上限。", "明示分相工时、预约窗口上限与前瞻预算限额。", fb.locator, _verbatim_slice(fb.text))
        is_single_proto = len(solved.plan_results) == 1 and solved.plan_results[0].is_single_protocol_fallback
        p0 = solved.plan_results[0]
        if is_single_proto:
            ts = p0.schedule.time_status
            comp_loc = p0.schedule.step_components[0]["locator"] if p0.schedule.step_components else fb.locator
            comp_qte = p0.schedule.step_components[0]["quote"] if p0.schedule.step_components else _verbatim_slice(fb.text)
            if ts == "no_explicit_numbers":
                return AxisAuditEntry("CHK-06", "time_and_cost", "分相排期与前瞻经费", "missing", "major", "排期表/SOP", "方案未提供可解析步骤时长或总时长，无法估算时间成本。", "按步骤写明设备占用、人工操作与等待周期。", fb.locator, _verbatim_slice(fb.text))
            if not p0.schedule.arithmetic_consistent:
                return AxisAuditEntry("CHK-06", "time_and_cost", "分相排期与前瞻经费", "conflict", "major", "排期表/SOP", f"分项时长合计（{p0.schedule.schedule_total_hours} h）与声明总时长（{p0.schedule.declared_total_hours} h）存在算术矛盾。", "统一分项工时与声明总时长并说明并行关系。", comp_loc, comp_qte)
            if ts == "window_not_provided":
                return AxisAuditEntry("CHK-06", "time_and_cost", "分相排期与前瞻经费", "not_reported", "major", "排期表/SOP", f"分项时长已核算（{p0.schedule.formula}），但未提供时间窗上限。", "补充项目时间窗或机时预约上限后复核。", comp_loc, comp_qte)
            if ts == "exceeds_window":
                sev = "blocker" if p0.schedule.blockers else "major"
                return AxisAuditEntry("CHK-06", "time_and_cost", "分相排期与前瞻经费", "conflict", sev, "排期表/SOP", f"计划总时长 {p0.schedule.schedule_total_hours} h 超出时间窗 {p0.schedule.booking_ceiling_hours} h（{p0.schedule.formula}）。", f"压缩步骤或拆分班次使总时长 <= {p0.schedule.booking_ceiling_hours} h。", comp_loc, comp_qte)
            return AxisAuditEntry("CHK-06", "time_and_cost", "分相排期与前瞻经费", "satisfied", "info", "排期表/SOP", f"计划总时长 {p0.schedule.schedule_total_hours} h 处于时间窗 {p0.schedule.booking_ceiling_hours} h 内（算式：{p0.schedule.formula}）。", "", comp_loc, comp_qte)

        tc_blockers = [b for pr in solved.plan_results for b in pr.hard_blockers if b["category"] == "time_and_cost"]
        blocked_vids = sorted({pr.version_id for pr in solved.plan_results if any(b["category"] == "time_and_cost" for b in pr.hard_blockers)})
        rec = next((r for r in solved.plan_results if r.version_id == solved.recommended_version), None)
        if tc_blockers:
            b0 = next((b for b in tc_blockers if b["code"] in {"BUDGET_CEILING_EXCEEDED", "SOP_4STAGE_SCHEDULE_EXCEEDED"}), tc_blockers[0])
            if rec is None:
                return AxisAuditEntry("CHK-06", "time_and_cost", "分相排期与前瞻经费", "conflict", "blocker", "前瞻费率与排期合同", f"全部候选版本均触及排期或预算硬上限（{b0['code']}）。", b0["required_condition"], b0["locator"], b0["quote"])
            rec_c = rec.budget.computed_total_cost or rec.budget.declared_total_cost or "-"
            return AxisAuditEntry(
                "CHK-06", "time_and_cost", "分相排期与前瞻经费", "conflict", "blocker", "前瞻费率与排期合同",
                f"{len(blocked_vids)} 个非推荐版（{'、'.join(blocked_vids)}）触发 {len(tc_blockers)} 项预算/机时硬冲突；推荐版 {rec.version_id} 仅需 {rec.schedule.schedule_total_hours} h、{rec_c} {rec.budget.currency}。",
                f"采纳 {rec.version_id} 并按前瞻排期锁定机时预约，禁用超支超窗版本。",
                b0["locator"], b0["quote"],
                {"blocked_versions": blocked_vids, "time_cost_blockers": len(tc_blockers)},
            )
        return AxisAuditEntry("CHK-06", "time_and_cost", "分相排期与前瞻经费", "satisfied", "info", "前瞻费率与排期合同", f"全部候选版排期与 Decimal 经费均在契约限额内（{p0.schedule.schedule_total_hours} h，{p0.budget.computed_total_cost or '-'} {p0.budget.currency}）。", "", fb.locator, _verbatim_slice(fb.text))

    @staticmethod
    def _audit_parameters(solved: SolverOutput, bundle: ParsedBundle, fb: SourceLine) -> AxisAuditEntry:
        all_p = [pc for pr in solved.plan_results for pc in pr.parameters]
        if not bundle.parameter_domains and not bundle.sop_fallback_domains:
            return AxisAuditEntry("CHK-08", "parameter_ranges", "有限参数域与耦合边界", "not_reported", "major", "有限参数域与 SOP 边界", "未提供有限参数域或设备安全上限。", "补充参数允许区间、步长网格及安全/材料硬上限。", fb.locator, _verbatim_slice(fb.text))
        if not all_p:
            return AxisAuditEntry("CHK-08", "parameter_ranges", "有限参数域与耦合边界", "missing", "major", "有限参数域与 SOP 边界", "方案未给出可比较的数值参数设定，无法核验是否越界。", "补充关键参数设定值、单位与对应参数域。", fb.locator, _verbatim_slice(fb.text))
        is_single_proto = len(solved.plan_results) == 1 and solved.plan_results[0].is_single_protocol_fallback
        viol = [pc for pc in all_p if pc.status == "violated"]
        warn = [pc for pc in all_p if pc.status in {"boundary_warning", "not_reported"}]
        rec = next((r for r in solved.plan_results if r.version_id == solved.recommended_version), None)
        if viol:
            v0 = viol[0]
            if is_single_proto:
                sev = "blocker" if any(pc.severity == "blocker" for pc in viol) else "major"
                return AxisAuditEntry(
                    "CHK-08", "parameter_ranges", "有限参数域与耦合边界", "conflict", sev, "有限参数域与设备手册",
                    f"参数越界冲突：{v0.param}={v0.value} {v0.unit}（{v0.detail}；允许域 {v0.domain_rule}）。",
                    f"将 {v0.param} 调整至允许域（{v0.domain_rule}）内，或提供设备/材料耐受书面依据。",
                    v0.locator, v0.quote, {"violations": len(viol), "domain_locator": v0.domain_locator},
                )
            if rec is None:
                return AxisAuditEntry("CHK-08", "parameter_ranges", "有限参数域与耦合边界", "conflict", "blocker", "有限参数域与耦合约束", f"全部版本存在参数越界或耦合硬冲突（{v0.param}: {v0.value}）。", f"将 {v0.param} 回退至允许域（{v0.domain_rule}）内。", v0.locator, v0.quote)
            return AxisAuditEntry(
                "CHK-08", "parameter_ranges", "有限参数域与耦合边界", "conflict", "blocker", "有限参数域与耦合约束",
                f"淘汰版检出 {len(viol)} 项越界/耦合硬冲突（如 {v0.param}）；推荐版 {rec.version_id} 全部参数与耦合约束达标。",
                f"严格执行 {v0.domain_rule} 与联锁保护，禁止运行越界参数版本。",
                v0.locator, v0.quote,
                {"violations": len(viol), "warnings": len(warn)},
            )
        if warn:
            w0 = warn[0]
            return AxisAuditEntry(
                "CHK-08", "parameter_ranges", "有限参数域与耦合边界", "conditionally_satisfied", "major", "有限参数域与耦合约束",
                f"检出 {len(warn)} 项边界预警或待补域参数（{w0.param}），开工前需确认安全联锁。",
                f"核验 {w0.param} 与 {w0.domain_rule} 联锁余量。",
                w0.locator, w0.quote,
                {"violations": 0, "warnings": len(warn)},
            )
        ref = all_p[0]
        return AxisAuditEntry("CHK-08", "parameter_ranges", "有限参数域与耦合边界", "satisfied", "info", "有限参数域与耦合约束", f"全部受检参数均落在有限参数域、步长网格与安全上限内（共 {len(all_p)} 项）。", "", ref.locator, ref.quote)

    def _audit_risks_fallbacks(self, text: str, lines: list[SourceLine], fb: SourceLine, bundle: ParsedBundle) -> AxisAuditEntry:
        has_risk, r_ln = self._find_first_line(lines, ("风险", "故障", "异常", "污染", "漂移", "背压", "cracking", "fouling", "failure", "risk", "alarm", "deviation", "leak"), fb)
        has_fb, fb_ln = self._find_first_line(lines, ("降级", "回退", "替代", "应急", "停机", "转人工", "暂停", "更换", "replacing", "interlock", "fallback", "mitigation", "escalation", "contingency", "abort"), fb)
        plan_has = any(p.risks_fallbacks for p in bundle.candidate_plans)
        if (has_risk or plan_has) and has_fb:
            return AxisAuditEntry("CHK-09", "risks_and_fallbacks", "风险识别与降级处置", "satisfied", "info", "风险预案与 SOP 降级规程", "已列明运行风险、量化回退/替代路径及联锁或转人工停机节点。", "", fb_ln.locator, _verbatim_slice(fb_ln.text), {"risks_found": True, "fallbacks_found": True})
        if has_risk or plan_has:
            return AxisAuditEntry("CHK-09", "risks_and_fallbacks", "风险识别与降级处置", "conditionally_satisfied", "major", "风险预案与 SOP 降级规程", "已识别风险点但缺少量化降级阈值或转人工停机条件。", "为每项风险补充量化降级参数、替代方案与人工复核节点。", r_ln.locator, _verbatim_slice(r_ln.text), {"risks_found": True, "fallbacks_found": False})
        return AxisAuditEntry("CHK-09", "risks_and_fallbacks", "风险识别与降级处置", "missing", "major", "风险预案与 SOP 降级规程", "未报告实验风险清单与异常降级处置路径。", "补充设备故障、批次漂移与参数越界的应急降级与停机预案。", fb.locator, _verbatim_slice(fb.text), {"risks_found": False, "fallbacks_found": False})

    @staticmethod
    def _build_ethics_compliance_path(text: str, bundle: ParsedBundle, lines: list[SourceLine], fb: SourceLine) -> dict[str, Any]:
        clause_split_re = re.compile(r"[。；;！!]")
        clause_neg_re = re.compile(r"(?:不涉及|无需|无须|不含|非动物|不开展|exempt|no\s+human|no\s+animal|not\s+involve|without\s+human|without\s+animal)", re.IGNORECASE)
        ehs_approval_context_re = re.compile(r"(?:审批|备案|ehs|sign[- ]?off|联锁|危废|尾气|通风橱|安全状态|安全合规|伦理与安全|sds|review)", re.IGNORECASE)
        ehs_safety_context_re = re.compile(r"(?:气瓶|钢瓶|尾气|危废|危险|安全|防护|有毒|易燃|强酸|强碱|腐蚀|激光|生物安全|审批|备案|联锁|通风橱|ehs|sds|hazard|safety|corrosive|toxic|flammable|biohazard|laser|interlock)", re.IGNORECASE)
        irb_approval_context_re = re.compile(r"(?:伦理批件|伦理审批|irb|批件|同意书|human\s+ethics)", re.IGNORECASE)
        equip_only_hp_re = re.compile(r"高压(?:在线)?(?:气相色谱|液相|阀箱|色谱|泵)")

        triggered_tiers: list[dict[str, Any]] = []
        for code, tier_name, rgx, docs_req in ETHICS_TRIGGER_MATRIX:
            best_ln: SourceLine | None = None
            best_clause = ""
            best_score = -1
            for sl in lines:
                stripped = sl.text.lstrip()
                if stripped.startswith(("#", ">")):
                    continue
                for clause in clause_split_re.split(sl.text):
                    c_txt = clause.strip()
                    if not c_txt or not rgx.search(c_txt):
                        continue
                    if code in {"human_irb", "animal_iacuc"} and clause_neg_re.search(c_txt):
                        continue
                    if code == "ehs_chemical_biosafety":
                        if equip_only_hp_re.search(c_txt) and not ehs_safety_context_re.search(c_txt):
                            continue
                        if ehs_approval_context_re.search(c_txt):
                            score = 15
                        elif ehs_safety_context_re.search(c_txt):
                            score = 10
                        else:
                            score = 3
                    elif code == "human_irb":
                        score = 15 if irb_approval_context_re.search(c_txt) else 5
                    else:
                        score = 15
                    if score > best_score:
                        best_score = score
                        best_ln = sl
                        best_clause = c_txt
                if best_score >= 15:
                    break
            if best_ln is not None:
                triggered_tiers.append(
                    {
                        "trigger_code": code,
                        "approval_tier": tier_name,
                        "required_documents": docs_req,
                        "locator": best_ln.locator,
                        "quote": _verbatim_slice(best_clause or best_ln.text.strip()),
                    }
                )

        eth_blk = bundle.case_payload.get("ethics") if isinstance(bundle.case_payload.get("ethics"), dict) else {}
        saf_blk = bundle.case_payload.get("safety") if isinstance(bundle.case_payload.get("safety"), dict) else {}
        eth_raw = str(eth_blk.get("status") or "").strip()
        saf_raw = str(saf_blk.get("status") or "").strip()
        exempt_re = re.compile(r"(?:无需审批|无需|免审|不涉及|exempt|not[_\s]?applicable|n/a|none)", re.IGNORECASE)
        only_ehs = bool(triggered_tiers) and all(t["trigger_code"] == "ehs_chemical_biosafety" for t in triggered_tiers)

        eth_id = str(eth_blk.get("approval_id") or eth_blk.get("record_id") or eth_blk.get("permit_id") or "").strip()
        saf_id = str(saf_blk.get("approval_id") or saf_blk.get("record_id") or saf_blk.get("permit_id") or "").strip()

        if only_ehs and (not eth_raw or exempt_re.search(eth_raw)):
            raw_status = saf_raw or eth_raw
            approval_id = saf_id or eth_id
        elif eth_raw and saf_raw and not exempt_re.search(eth_raw):
            def _rank(s: str) -> int:
                sl = s.lower()
                if any(k in sl for k in ("reject", "denied", "被拒")):
                    return 3
                if any(k in sl for k in ("pending", "审批中", "待批", "待备案", "submitted", "in_review")):
                    return 2
                if any(k in sl for k in ("已批准", "已备案", "approved", "cleared")):
                    return 1
                return 0
            raw_status = saf_raw if _rank(saf_raw) > _rank(eth_raw) else eth_raw
            approval_id = eth_id or saf_id
        else:
            raw_status = eth_raw or saf_raw
            approval_id = eth_id or saf_id

        if not raw_status:
            plan_eth_blob = " ".join(
                json.dumps(p.ethics_safety, ensure_ascii=False) for p in bundle.candidate_plans if p.ethics_safety
            ).lower()
            if any(k in plan_eth_blob for k in ("pending", "审批中", "待批", "待备案")):
                raw_status = "pending"
            elif any(k in plan_eth_blob for k in ("reject", "denied", "被拒")):
                raw_status = "rejected"
        lead_time = str(eth_blk.get("lead_time_days") or saf_blk.get("lead_time_days") or "").strip()
        if not lead_time:
            m_lt = re.search(r"(?:审批周期|备案周期|review\s+lead\s+time)\s*[:：=]?\s*(\d+(?:[-–]\d+)?\s*(?:天|工作日|周|days?|weeks?))", text, re.IGNORECASE)
            lead_time = m_lt.group(1) if m_lt else "not_reported_confirm_with_compliance_office"

        st_low = raw_status.lower()
        if any(k in st_low for k in ("reject", "denied", "被拒")):
            norm_status = "rejected"
        elif any(k in st_low for k in ("已批准", "已备案", "approved", "cleared")) and approval_id:
            norm_status = "approved_with_id"
        elif any(k in st_low for k in ("pending", "审批中", "待批", "待备案", "submitted", "in_review")):
            norm_status = "pending"
        elif triggered_tiers:
            norm_status = "not_reported"
        else:
            norm_status = "no_regulated_trigger_detected"

        return {
            "triggers": triggered_tiers,
            "approval_status": norm_status,
            "raw_status": raw_status or "not_reported",
            "approval_id": approval_id or None,
            "estimated_lead_time": lead_time,
        }

    @staticmethod
    def _audit_ethics_safety(path: dict[str, Any], fb: SourceLine, clauses: list[DocumentClause]) -> AxisAuditEntry:
        triggers = path["triggers"]
        st = path["approval_status"]
        loc = triggers[0]["locator"] if triggers else fb.locator
        qte = triggers[0]["quote"] if triggers else _verbatim_slice(fb.text)
        tiers_str = "、".join(t["approval_tier"] for t in triggers) if triggers else "安全合规审核"
        id_s = f"（编号 {path['approval_id']}）" if path.get("approval_id") else ""
        ax7_sub = {
            "trigger_codes": [t["trigger_code"] for t in triggers],
            "approval_status": st,
            "approval_id": path.get("approval_id"),
            "estimated_lead_time": path.get("estimated_lead_time"),
        }
        if st == "rejected":
            return AxisAuditEntry("CHK-07", "ethics_and_safety", "伦理与安全合规", "conflict", "blocker", "安全与伦理合规制度", f"触发层级【{tiers_str}】审批被驳回。", f"修订方案并重新取得【{tiers_str}】正式批准后方可开工。", loc, qte, ax7_sub)
        if st == "approved_with_id":
            return AxisAuditEntry("CHK-07", "ethics_and_safety", "伦理与安全合规", "satisfied", "info", "安全与伦理合规制度", f"触发层级【{tiers_str}】已获正式批准{id_s}（开工前核验批件有效期与覆盖版本）。", "", loc, qte, ax7_sub)
        if st == "pending" and triggers:
            return AxisAuditEntry(
                "CHK-07", "ethics_and_safety", "伦理与安全合规", "conditionally_satisfied", "major", "安全与伦理合规制度",
                f"触发【{tiers_str}】，当前状态为审批中{id_s}。",
                f"取得【{tiers_str}】书面签批{id_s}并落实安全联锁点检后方可上机。",
                loc, qte, ax7_sub,
            )
        if st == "not_reported" and triggers:
            return AxisAuditEntry(
                "CHK-07", "ethics_and_safety", "伦理与安全合规", "not_reported", "blocker", "安全与伦理合规制度",
                f"检出受控触发层级【{tiers_str}】，但审批状态未声明（不得推定已批准）。",
                f"明确【{tiers_str}】审批材料与周期，取得正式批件/备案编号后方可开工。",
                loc, qte, ax7_sub,
            )
        return AxisAuditEntry("CHK-07", "ethics_and_safety", "伦理与安全合规", "not_reported", "minor", "安全与伦理合规制度", "未检出受控触发项，需由实验室安全员确认豁免记录。", "开工前登记实验室安全合规豁免或备案签字。", fb.locator, _verbatim_slice(fb.text), ax7_sub)

    @staticmethod
    def scan_prospective_honesty(text: str, bundle: ParsedBundle | None = None) -> dict[str, Any]:
        flags: list[dict[str, str]] = []
        for code, rgx in PROSPECTIVE_OVERCLAIM_RULES:
            for m in rgx.finditer(text):
                prefix = text[max(0, m.start() - 16) : m.start()]
                if NEGATION_PREFIX_RE.search(prefix):
                    continue
                snippet = text[max(0, m.start() - 20) : min(len(text), m.end() + 30)].replace("\n", " ")
                flags.append({"code": code, "snippet": snippet})
        return {"passed": len(flags) == 0, "flags": flags}


def sync_narrative_and_json_blockers(
    report_text: str, result_obj: dict[str, Any], solved: SolverOutput | None = None
) -> dict[str, Any]:
    """Cross-checks blockers mentioned in narrative report and solver against result.json."""
    blocker_line_re = re.compile(r"(?:blocker|硬阻断|不可行|infeasible|超限|越界|不具备|exceeds?\s+(?:booking|budget|ceiling))", re.IGNORECASE)
    version_id_re = re.compile(r"\b(v\d[A-Za-z0-9_\-]*|plan[_\s]?[a-c1-3])\b", re.IGNORECASE)
    narrative_hits: list[dict[str, str]] = []
    for idx, line in enumerate(report_text.splitlines(), start=1):
        if blocker_line_re.search(line):
            vm = version_id_re.search(line)
            narrative_hits.append({"line": str(idx), "version": vm.group(1) if vm else "global", "excerpt": line.strip()[:160]})

    result_blob = json.dumps(result_obj, ensure_ascii=False).lower()
    blocker_containers: list[Any] = []
    for ve_key in ("version_evaluations", "candidate_evaluations"):
        ve_list = result_obj.get(ve_key)
        if isinstance(ve_list, list):
            for ve in ve_list:
                if isinstance(ve, dict):
                    blocker_containers.append({"version_id": ve.get("version_id"), "hard_blockers": ve.get("hard_blockers"), "blockers": ve.get("blockers")})
    for top_k in ("hard_blockers", "blockers", "conflicts", "synchronized_blockers", "issues", "findings"):
        if top_k in result_obj:
            blocker_containers.append(result_obj[top_k])
    blocker_blob = json.dumps(blocker_containers, ensure_ascii=False).lower() if blocker_containers else result_blob

    missing_from_json: list[dict[str, Any]] = []
    if solved is not None:
        for pr in solved.plan_results:
            for blk in pr.hard_blockers:
                code_low = blk["code"].lower()
                vid_low = pr.version_id.lower()
                num_tokens = re.findall(r"\d+\.\d+", blk["detail"])
                has_code = code_low in blocker_blob
                has_witness = (vid_low in blocker_blob) and any(nt in blocker_blob for nt in num_tokens[:2]) if num_tokens else False
                if not (has_code or has_witness):
                    missing_from_json.append({"version_id": pr.version_id, **blk})

    narrative_only_versions: list[str] = []
    for hit in narrative_hits:
        v = hit["version"]
        if v != "global" and v.lower() not in result_blob:
            narrative_only_versions.append(v)

    return {
        "narrative_blocker_lines": len(narrative_hits),
        "missing_solver_blockers_in_json": missing_from_json,
        "narrative_only_versions": sorted(set(narrative_only_versions)),
        "synchronized": len(missing_from_json) == 0 and len(narrative_only_versions) == 0,
    }


def render_feasibility_brief(
    bundle: ParsedBundle,
    solved: SolverOutput,
    audit_rep: SevenAxisReport,
    work_dir: Path,
    deliverable_files: dict[str, str] | None = None,
) -> Path:
    """Writes compact <= 7 KB high-signal brief for rapid agent synthesis."""
    work_dir.mkdir(parents=True, exist_ok=True)
    brief_path = work_dir / "feasibility_brief.md"
    deliv_str = json.dumps(deliverable_files or {}, ensure_ascii=False)
    lines: list[str] = [
        f"# Feasibility Intake Brief: {bundle.case_id}",
        f"- input_state: `{bundle.input_state}` | sources: {len(bundle.documents)} | unreadable: {len(bundle.unreadable_files)} | checklist_source: `{audit_rep.checklist_source}`",
        f"- overall_verdict: `{audit_rep.overall_verdict}` ({audit_rep.overall_verdict_zh}) | recommended: `{solved.recommended_version}` | findings: {audit_rep.verdict_summary.get('findings', 0)}/{len(audit_rep.axes)}",
        f"- rationale: {solved.recommendation_rationale}",
        f"- materialized_output_files: `{deliv_str}`",
        "",
        "## Exact output_contract",
        "```json",
        json.dumps(bundle.output_contract, ensure_ascii=False, indent=2)[:1500],
        "```",
        "",
        "## Candidate Schedule, Budget & Blockers",
    ]
    for pr in solved.plan_results:
        lines.append(f"### {pr.version_id} ({pr.verdict} / {pr.verdict_zh})")
        lines.append(f"- Schedule: `{pr.schedule.formula}` | windows={pr.schedule.booking_windows}/{pr.schedule.max_booking_windows}")
        lines.append(f"- Decimal budget: `{pr.budget.formula}` (limit={pr.budget.budget_limit} {pr.budget.currency}, margin={pr.budget.margin_cost})")
        lines.append(f"- Sample check: `{pr.sample_check.get('formula')}` -> {pr.sample_check.get('status')}")
        if pr.coupling_witnesses:
            lines.append(f"- Coupling witnesses: `{'; '.join(pr.coupling_witnesses)}`")
        if pr.hard_blockers:
            for b in pr.hard_blockers:
                lines.append(f"  - BLOCKER [{b['code']}]: {b['detail']} (locator={b['locator']})")
        else:
            lines.append("  - BLOCKER: none (0 hard blockers)")
        if pr.conditional_gates:
            for g in pr.conditional_gates[:4]:
                lines.append(f"  - GATE [{g['code']}]: {g['required_condition']} (locator={g['locator']})")

    if solved.pairwise_diffs:
        lines.append("")
        lines.append("## Pairwise Version Diffs")
        for d in solved.pairwise_diffs:
            lines.append(
                f"- `{d['pair']}`: {d['verdict_transition']} | d_hours={d['schedule_hours_delta']} | d_cost={d['cost_delta']} | resolved={d['blockers_resolved']} | introduced={d['blockers_introduced']}"
            )

    lines.append("")
    lines.append("## Nine-Checkpoint Audit Summary")
    for ax in audit_rep.axes:
        lines.append(f"- `{ax.axis_id}` {ax.category_zh} [{ax.status}/{ax.severity}]: {ax.summary} | locator=`{ax.locator}`")
    lines.append(f"- CONSORT/ARRIVE: `{json.dumps(audit_rep.consort_arrive_audit, ensure_ascii=False)}`")
    lines.append(f"- SAMPL: `{json.dumps(audit_rep.sampl_audit, ensure_ascii=False)}`")
    lines.append(f"- Ethics Path: `{json.dumps(audit_rep.ethics_compliance_path, ensure_ascii=False)[:650]}`")

    text = "\n".join(lines)
    if len(text.encode("utf-8")) > 7200:
        text = text[:6900] + "\n...[truncated brief; full lines in /app/work/source_lines.txt]\n"
    brief_path.write_text(text + "\n", encoding="utf-8")
    return brief_path
