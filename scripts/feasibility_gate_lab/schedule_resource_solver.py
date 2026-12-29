"""Exact Decimal solver for 4-stage SOP schedules, costs, 4-state resources, domains, and version diffs."""
from __future__ import annotations

import ast
import math
import re
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP
from enum import Enum
from typing import Any

from .intake_parser import CandidatePlan, InventoryEntry, ParsedBundle


class ResourceState(str, Enum):
    AVAILABLE = "available"
    OUTSOURCEABLE = "outsourceable"
    PROCUREMENT_REQUIRED = "procurement_required"
    UNAVAILABLE = "unavailable"
    NOT_REPORTED = "not_reported"


STATUS_LEXICON: tuple[tuple[ResourceState, tuple[str, ...]], ...] = (
    (ResourceState.UNAVAILABLE, ("不具备", "缺失", "停机", "报废", "无此设备", "待校准", "维护中", "unavailable", "broken", "decommissioned", "missing", "out_of_service", "awaiting_calibration", "uncalibrated", "under_maintenance", "offline")),
    (ResourceState.PROCUREMENT_REQUIRED, ("需采购", "待采购", "订购", "缺货", "采购", "procurement_required", "to_order", "backorder", "purchase")),
    (ResourceState.OUTSOURCEABLE, ("可外协", "外协", "外送", "共享平台", "outsourceable", "outsource", "core_facility", "external")),
    (ResourceState.AVAILABLE, ("已具备", "在库", "可用", "现成", "就绪", "available", "in_stock", "ready", "operational")),
)
STATE_SEVERITY: dict[ResourceState, int] = {
    ResourceState.AVAILABLE: 0,
    ResourceState.NOT_REPORTED: 1,
    ResourceState.OUTSOURCEABLE: 2,
    ResourceState.PROCUREMENT_REQUIRED: 3,
    ResourceState.UNAVAILABLE: 4,
}

UNIT_GROUPS: dict[str, tuple[str, Decimal]] = {
    "s": ("time", Decimal("1")),
    "sec": ("time", Decimal("1")),
    "min": ("time", Decimal("60")),
    "h": ("time", Decimal("3600")),
    "hr": ("time", Decimal("3600")),
    "hours": ("time", Decimal("3600")),
    "小时": ("time", Decimal("3600")),
    "分钟": ("time", Decimal("60")),
    "d": ("time", Decimal("86400")),
    "天": ("time", Decimal("86400")),
    "pa": ("pressure", Decimal("1")),
    "mbar": ("pressure", Decimal("100")),
    "kpa": ("pressure", Decimal("1000")),
    "bar": ("pressure", Decimal("100000")),
    "mpa": ("pressure", Decimal("1000000")),
    "psi": ("pressure", Decimal("6894.757")),
    "ul": ("volume", Decimal("0.000001")),
    "µl": ("volume", Decimal("0.000001")),
    "μl": ("volume", Decimal("0.000001")),
    "ml": ("volume", Decimal("0.001")),
    "l": ("volume", Decimal("1")),
    "ng": ("mass", Decimal("0.000000001")),
    "ug": ("mass", Decimal("0.000001")),
    "µg": ("mass", Decimal("0.000001")),
    "mg": ("mass", Decimal("0.001")),
    "g": ("mass", Decimal("1")),
    "kg": ("mass", Decimal("1000")),
    "nm": ("length", Decimal("0.000000001")),
    "um": ("length", Decimal("0.000001")),
    "µm": ("length", Decimal("0.000001")),
    "mm": ("length", Decimal("0.001")),
    "cm": ("length", Decimal("0.01")),
    "m": ("length", Decimal("1")),
    "cm/s": ("velocity", Decimal("0.01")),
    "m/s": ("velocity", Decimal("1")),
    "ul/min": ("flow", Decimal("0.001")),
    "µl/min": ("flow", Decimal("0.001")),
    "ml/min": ("flow", Decimal("1")),
    "l/h": ("flow", Decimal("16.6666667")),
    "mg/ml": ("conc", Decimal("1")),
    "g/l": ("conc", Decimal("1")),
    "%": ("percent", Decimal("1")),
    "rpm": ("rot", Decimal("1")),
}
TEMP_ALIASES: dict[str, str] = {"°c": "c", "℃": "c", "c": "c", "k": "k", "°f": "f", "f": "f"}


def to_decimal(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, int):
        return Decimal(raw)
    if isinstance(raw, float):
        if math.isnan(raw) or math.isinf(raw):
            return None
        return Decimal(str(raw))
    s = str(raw).strip().replace(",", "")
    if not s:
        return None
    m = re.match(r"^(-?\d+(?:\.\d+)?)", s)
    if not m:
        return None
    try:
        return Decimal(m.group(1))
    except InvalidOperation:
        return None


def fmt_dec(val: Decimal | None, places: int = 2) -> str:
    if val is None:
        return "null"
    q = Decimal("1").scaleb(-places)
    norm = val.quantize(q, rounding=ROUND_HALF_UP).normalize()
    s = format(norm, "f")
    return s[:-1] if s.endswith(".") else s


def ceil_windows(samples: Decimal, per_window: Decimal) -> int:
    if samples <= 0 or per_window <= 0:
        return 0
    return int((samples / per_window).to_integral_value(rounding=ROUND_CEILING))


class UnitConverter:
    """Exact Decimal physical unit converter with dimension mismatch reporting."""

    @staticmethod
    def _clean(unit: str) -> str:
        return unit.strip().lower().replace(" ", "")

    @classmethod
    def convert(cls, value: Decimal, src_unit: str, dst_unit: str) -> tuple[Decimal | None, str]:
        s = cls._clean(src_unit)
        d = cls._clean(dst_unit)
        if not s or not d or s == d:
            return value, "ok"
        if s in TEMP_ALIASES and d in TEMP_ALIASES:
            ts, td = TEMP_ALIASES[s], TEMP_ALIASES[d]
            kelvin = value + Decimal("273.15") if ts == "c" else ((value - Decimal("32")) * Decimal("5") / Decimal("9") + Decimal("273.15") if ts == "f" else value)
            out = kelvin - Decimal("273.15") if td == "c" else ((kelvin - Decimal("273.15")) * Decimal("9") / Decimal("5") + Decimal("32") if td == "f" else kelvin)
            return out, "ok"
        if s in UNIT_GROUPS and d in UNIT_GROUPS:
            gs, fs = UNIT_GROUPS[s]
            gd, fd = UNIT_GROUPS[d]
            if gs != gd:
                return None, f"unit_inconsistent:{src_unit}->{dst_unit}"
            return (value * fs) / fd, "ok"
        return None, f"unit_inconsistent:{src_unit}->{dst_unit}"


class SafeLinearEvaluator:
    """Evaluates simple linear coupling expressions over numeric parameter maps without eval()."""

    _ALLOWED_BINOPS = {
        ast.Add: lambda a, b: a + b,
        ast.Sub: lambda a, b: a - b,
        ast.Mult: lambda a, b: a * b,
        ast.Div: lambda a, b: a / b if b != 0 else Decimal("Infinity"),
    }

    @classmethod
    def evaluate_inequality(cls, expr: str, env: dict[str, Decimal]) -> tuple[bool | None, str]:
        for op_tok in ("<=", ">=", "<", ">", "=="):
            if op_tok in expr:
                lhs_s, rhs_s = expr.split(op_tok, 1)
                lhs = cls._eval_expr(lhs_s.strip(), env)
                rhs = cls._eval_expr(rhs_s.strip(), env)
                if lhs is None or rhs is None:
                    return None, f"unresolvable_variables:{expr}"
                checks = {
                    "<=": lhs <= rhs,
                    ">=": lhs >= rhs,
                    "<": lhs < rhs,
                    ">": lhs > rhs,
                    "==": abs(lhs - rhs) <= Decimal("1e-9"),
                }
                return checks[op_tok], f"{fmt_dec(lhs)} {op_tok} {fmt_dec(rhs)}"
        return None, f"unsupported_expression:{expr}"

    @classmethod
    def _eval_expr(cls, text: str, env: dict[str, Decimal]) -> Decimal | None:
        try:
            tree = ast.parse(text, mode="eval")
        except SyntaxError:
            return None
        return cls._walk(tree.body, env)

    @classmethod
    def _walk(cls, node: ast.AST, env: dict[str, Decimal]) -> Decimal | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return Decimal(str(node.value))
        if isinstance(node, ast.Name):
            return env.get(node.id)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            v = cls._walk(node.operand, env)
            return -v if v is not None else None
        if isinstance(node, ast.BinOp) and type(node.op) in cls._ALLOWED_BINOPS:
            left = cls._walk(node.left, env)
            right = cls._walk(node.right, env)
            if left is None or right is None:
                return None
            return cls._ALLOWED_BINOPS[type(node.op)](left, right)
        return None


@dataclass
class ScheduleAssessment:
    setup_hours: str
    active_hours: str
    teardown_hours: str
    qc_turnaround_hours: str
    schedule_total_hours: str
    booking_ceiling_hours: str | None
    margin_hours: str | None
    formula: str
    declared_total_hours: str | None
    arithmetic_consistent: bool
    booking_windows: int | None
    max_booking_windows: int | None
    hours_formula: str = ""
    windows_formula: str = ""
    blockers: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class BudgetAssessment:
    currency: str
    line_items: dict[str, str]
    computed_total_cost: str | None
    declared_total_cost: str | None
    budget_limit: str | None
    margin_cost: str | None
    formula: str
    arithmetic_consistent: bool
    cost_formula: str = ""
    extra_procurement_cost: str = ""
    blockers: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ParameterCheckItem:
    param: str
    value: Any
    unit: str
    domain_rule: str
    status: str
    severity: str
    locator: str
    quote: str
    detail: str


@dataclass
class ResourceMatchItem:
    requested: str
    matched_name: str
    state: str
    quantity: str
    lead_time_days: str
    locator: str
    quote: str
    note: str
    available_hours: str = ""
    unit_cost: str = ""


@dataclass
class PlanSolveResult:
    version_id: str
    title: str
    schedule: ScheduleAssessment
    budget: BudgetAssessment
    parameters: list[ParameterCheckItem]
    resources: list[ResourceMatchItem]
    sample_check: dict[str, Any]
    hard_blockers: list[dict[str, Any]]
    conditional_gates: list[dict[str, Any]]
    verdict: str
    verdict_zh: str
    score_tuple: tuple[int, int, int, int, float]
    coupling_witnesses: list[str] = field(default_factory=list)
    remediation_thresholds: str = ""


@dataclass
class SolverOutput:
    plan_results: list[PlanSolveResult]
    inventory_summary: dict[str, Any]
    pairwise_diffs: list[dict[str, Any]]
    recommended_version: str | None
    recommendation_rationale: str
    sop_stage_breakdown: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ScheduleResourceSolver:
    """Runs deterministic Decimal schedule, budget, domain, resource, and pairwise version calculations."""

    def solve(self, bundle: ParsedBundle) -> SolverOutput:
        inv_summary = self._classify_inventory(bundle.inventory)
        sop_stage_defaults = self._extract_sop_default_stages(bundle)
        comp_tier_label, comp_approval_id = self._infer_active_compliance(bundle)

        # Check whether any plan or SOP specifies both negative & positive controls
        any_plan_has_pos = any(
            any(tok in str(p.controls).lower() for tok in ("阳性", "参比", "标准", "标定", "positive", "reference", "sham"))
            for p in bundle.candidate_plans
        )
        results: list[PlanSolveResult] = []
        for plan in bundle.candidate_plans:
            sched = self._solve_schedule(plan, bundle.pricing_contract, sop_stage_defaults)
            budget = self._solve_budget(plan, bundle.pricing_contract, sched)
            param_checks = self._solve_parameters(plan, bundle)
            res_matches = self._solve_resources(plan, bundle.inventory)
            sample_chk = self._solve_samples(plan, bundle.inventory)

            hard_blockers: list[dict[str, Any]] = []
            cond_gates: list[dict[str, Any]] = []

            hard_blockers.extend(sched.blockers)
            hard_blockers.extend(budget.blockers)
            for pc in param_checks:
                if pc.status == "violated" and pc.severity == "blocker":
                    hard_blockers.append(
                        {
                            "category": "parameter_ranges",
                            "code": f"PARAM_VIOLATION:{pc.param}",
                            "detail": pc.detail,
                            "locator": pc.locator,
                            "quote": pc.quote,
                            "required_condition": f"将 {pc.param} 调入允许域（{pc.domain_rule}）。",
                        }
                    )
                elif pc.status in {"violated", "boundary_warning", "not_reported"}:
                    cond_gates.append(
                        {
                            "category": "parameter_ranges",
                            "code": f"PARAM_{pc.status.upper()}:{pc.param}",
                            "detail": pc.detail,
                            "locator": pc.locator,
                            "quote": pc.quote,
                            "required_condition": f"按允许域（{pc.domain_rule}）核验或修订 {pc.param}。",
                        }
                    )

            sched_total_dec = to_decimal(sched.schedule_total_hours) or Decimal("0")
            for rm in res_matches:
                if rm.available_hours:
                    avail_h = to_decimal(rm.available_hours)
                    if avail_h is not None and avail_h > 0 and sched_total_dec > avail_h:
                        over_h = sched_total_dec - avail_h
                        hard_blockers.append(
                            {
                                "category": "time_and_cost",
                                "code": f"INSTRUMENT_HOURS_EXCEEDED:{rm.requested}",
                                "detail": f"计划机时 {fmt_dec(sched_total_dec)}h 超出「{rm.matched_name}」上限 {fmt_dec(avail_h)}h（+{fmt_dec(over_h)}h）。",
                                "locator": rm.locator,
                                "quote": rm.quote,
                                "required_condition": f"将「{rm.matched_name}」机时压降至 <= {fmt_dec(avail_h)}h 或分周期预约。",
                            }
                        )
                if rm.state == ResourceState.UNAVAILABLE.value:
                    hard_blockers.append(
                        {
                            "category": "equipment_and_materials",
                            "code": f"RESOURCE_UNAVAILABLE:{rm.requested}",
                            "detail": f"「{rm.requested}」当前不具备（{rm.note}）。",
                            "locator": rm.locator,
                            "quote": rm.quote,
                            "required_condition": f"替换「{rm.requested}」为可用替代项或落实合规外协后再开工。",
                        }
                    )
                elif rm.state in {ResourceState.PROCUREMENT_REQUIRED.value, ResourceState.OUTSOURCEABLE.value, ResourceState.NOT_REPORTED.value}:
                    act_zh = "外协预约" if rm.state == ResourceState.OUTSOURCEABLE.value else ("采购到货" if rm.state == ResourceState.PROCUREMENT_REQUIRED.value else "可用性核验")
                    cond_gates.append(
                        {
                            "category": "equipment_and_materials",
                            "code": f"RESOURCE_{rm.state.upper()}:{rm.requested}",
                            "detail": f"「{rm.requested}」状态={rm.state}（周期={rm.lead_time_days or '未明'}天）。",
                            "locator": rm.locator,
                            "quote": rm.quote,
                            "required_condition": f"开工前落实「{rm.requested}」{act_zh}确认。",
                        }
                    )

            if sample_chk.get("status") == "blocker":
                hard_blockers.append(
                    {
                        "category": "equipment_and_materials",
                        "code": "SAMPLE_DEFICIT_GT_50PCT",
                        "detail": sample_chk["detail"],
                        "locator": sample_chk["locator"],
                        "quote": sample_chk["quote"],
                        "required_condition": "补充合格样本或削减分组/样本量至在库余量以内。",
                    }
                )
            elif sample_chk.get("status") == "deficit":
                hard_blockers.append(
                    {
                        "category": "equipment_and_materials",
                        "code": "SAMPLE_DEFICIT",
                        "detail": sample_chk["detail"],
                        "locator": sample_chk["locator"],
                        "quote": sample_chk["quote"],
                        "required_condition": "补充合格样本库存或将样本量压降至在库上限以内。",
                    }
                )

            # Per-candidate control completeness check
            if plan.controls:
                ctrl_blob = str(plan.controls).lower()
                p_has_neg = any(tok in ctrl_blob for tok in ("空白", "阴性", "基线", "blank", "negative", "vehicle", "water"))
                p_has_pos = any(tok in ctrl_blob for tok in ("阳性", "参比", "标准", "标定", "positive", "reference", "sham"))
                if any_plan_has_pos and not p_has_pos:
                    cond_gates.append(
                        {
                            "category": "controls_and_design",
                            "code": "MISSING_POSITIVE_CONTROL",
                            "detail": f"{plan.version_id} 缺失阳性/参比对照配置。",
                            "locator": plan.locator,
                            "quote": plan.quote,
                            "required_condition": f"为 {plan.version_id} 补齐阳性/参比标准对照与平行测定。",
                        }
                    )
                if not p_has_neg:
                    cond_gates.append(
                        {
                            "category": "controls_and_design",
                            "code": "MISSING_NEGATIVE_CONTROL",
                            "detail": f"{plan.version_id} 缺失空白/阴性对照配置。",
                            "locator": plan.locator,
                            "quote": plan.quote,
                            "required_condition": f"为 {plan.version_id} 补齐空白/阴性基线对照。",
                        }
                    )

            # Check plan-level ethics/safety triggers with dynamic tier wording (zero bogus IRB/IACUC mention)
            eth_status = str(plan.ethics_safety.get("status") or bundle.case_payload.get("ethics", {}).get("status") or "").lower()
            if any(tok in eth_status for tok in ("reject", "denied", "被拒", "否决")):
                hard_blockers.append(
                    {
                        "category": "ethics_and_safety",
                        "code": "ETHICS_REJECTED",
                        "detail": f"{comp_tier_label} 审批已被驳回（状态：{eth_status}）。",
                        "locator": plan.locator,
                        "quote": plan.quote,
                        "required_condition": f"按评审意见修订方案并重新取得 {comp_tier_label} 正式批准。",
                    }
                )
            elif any(tok in eth_status for tok in ("pending", "审批中", "待备案", "待批", "unapproved", "not_submitted")):
                id_clause = f"（{comp_approval_id}）" if comp_approval_id else ""
                cond_gates.append(
                    {
                        "category": "ethics_and_safety",
                        "code": "ETHICS_OR_EHS_PENDING",
                        "detail": f"{comp_tier_label} 备案审批中{id_clause}。",
                        "locator": plan.locator,
                        "quote": plan.quote,
                        "required_condition": f"取得 {comp_tier_label} 书面签批{id_clause}并完成安全联锁点检，批文前严禁上机。",
                    }
                )

            if hard_blockers:
                verdict, verdict_zh = "infeasible", "不可行"
            elif cond_gates:
                verdict, verdict_zh = "conditionally_feasible", "有条件可行"
            else:
                verdict, verdict_zh = "feasible", "可行"

            # Attach extra procurement unit costs (if any) without altering rate-card budget total
            extra_proc = Decimal("0")
            extra_proc_names: list[str] = []
            for rm in res_matches:
                if rm.state == ResourceState.PROCUREMENT_REQUIRED.value and rm.unit_cost:
                    uc = to_decimal(rm.unit_cost)
                    if uc is not None and uc > 0:
                        extra_proc += uc
                        extra_proc_names.append(rm.matched_name)
            if extra_proc > 0:
                budget.extra_procurement_cost = f"+{fmt_dec(extra_proc)} {budget.currency} ({'、'.join(extra_proc_names[:2])})"

            coup_witnesses = self._extract_coupling_witnesses(plan, bundle, param_checks)
            rem_thresh = (
                self._build_remediation_thresholds(plan, bundle, sched, budget, param_checks, res_matches, sample_chk, cond_gates)
                if hard_blockers
                else ""
            )

            cost_dec = to_decimal(budget.computed_total_cost or budget.declared_total_cost)
            proc_count = sum(1 for rm in res_matches if rm.state == ResourceState.PROCUREMENT_REQUIRED.value)
            score_tuple = (
                0 if verdict == "feasible" else (1 if verdict == "conditionally_feasible" else 2),
                len(hard_blockers),
                proc_count,
                len(cond_gates),
                float(cost_dec) if cost_dec is not None else 999999999.0,
            )
            results.append(
                PlanSolveResult(
                    version_id=plan.version_id,
                    title=plan.title,
                    schedule=sched,
                    budget=budget,
                    parameters=param_checks,
                    resources=res_matches,
                    sample_check=sample_chk,
                    hard_blockers=hard_blockers,
                    conditional_gates=cond_gates,
                    verdict=verdict,
                    verdict_zh=verdict_zh,
                    score_tuple=score_tuple,
                    coupling_witnesses=coup_witnesses,
                    remediation_thresholds=rem_thresh,
                )
            )

        diffs = self._build_pairwise_diffs(bundle.candidate_plans, results)
        recommended, rationale = self._select_recommended(results)
        sop_breakdown = self._extract_sop_stage_breakdown(bundle)
        return SolverOutput(
            plan_results=results,
            inventory_summary=inv_summary,
            pairwise_diffs=diffs,
            recommended_version=recommended,
            recommendation_rationale=rationale,
            sop_stage_breakdown=sop_breakdown,
        )

    @staticmethod
    def _infer_active_compliance(bundle: ParsedBundle) -> tuple[str, str]:
        """Determines active compliance tier label strictly from non-negated clauses (never citing IRB/IACUC unless triggered)."""
        neg_re = re.compile(r"(?:不涉及|无需|无须|不含|非动物|exempt|no\s+human|no\s+animal|not\s+involve)", re.IGNORECASE)
        irb_re = re.compile(r"(?:人体|受试者|临床样本|外周血|患者|\bhuman\s+subjects?\b|\bclinical\s+trial\b|\birb\b)", re.IGNORECASE)
        iacuc_re = re.compile(r"(?:小鼠|大鼠|动物实验|实验动物|\bmouse\b|\bmice\b|\brats?\b|\biacuc\b|\bin\s+vivo\b)", re.IGNORECASE)
        ehs_re = re.compile(r"(?:强酸|强碱|气瓶|钢瓶|尾气|危废|危险|有毒|易燃|承压|生物安全|\behs\b|\bnaoh\b|\bhno3\b|\bcorrosive\b)", re.IGNORECASE)

        prose = "\n".join(sl.text for d in bundle.documents if d.readable for sl in d.lines)
        eth_blk = bundle.case_payload.get("ethics") if isinstance(bundle.case_payload.get("ethics"), dict) else {}
        saf_blk = bundle.case_payload.get("safety") if isinstance(bundle.case_payload.get("safety"), dict) else {}
        scope_blob = prose + "\n" + str(eth_blk.get("scope") or "") + "\n" + str(saf_blk.get("hazards") or "") + "\n" + str(saf_blk.get("hazard") or "")

        active: list[str] = []
        for lbl, rgx, check_neg in (("IRB 人体伦理", irb_re, True), ("IACUC 实验动物伦理", iacuc_re, True), ("EHS 安全环保", ehs_re, False)):
            hit = False
            for cl in re.split(r"[。；;！!\n]", scope_blob):
                if rgx.search(cl):
                    if check_neg and neg_re.search(cl):
                        continue
                    hit = True
                    break
            if hit:
                active.append(lbl)
        label = " / ".join(active) if active else "EHS 安全合规"
        approval_id = str(eth_blk.get("approval_id") or saf_blk.get("approval_id") or "").strip()
        return label, approval_id

    @staticmethod
    def classify_resource_state(raw_status: str) -> ResourceState:
        low = raw_status.strip().lower()
        for state, tokens in STATUS_LEXICON:
            if any(tok in low for tok in tokens):
                return state
        return ResourceState.NOT_REPORTED

    def _classify_inventory(self, entries: list[InventoryEntry]) -> dict[str, Any]:
        counts = {s.value: 0 for s in ResourceState}
        rows: list[dict[str, Any]] = []
        for ent in entries:
            st = self.classify_resource_state(ent.raw_status)
            counts[st.value] += 1
            rows.append(
                {
                    "item_id": ent.item_id,
                    "name": ent.name,
                    "category": ent.category,
                    "state": st.value,
                    "raw_status": ent.raw_status,
                    "quantity": ent.quantity,
                    "unit": ent.unit,
                    "unit_cost": ent.unit_cost,
                    "available_hours": ent.available_hours,
                    "lead_time_days": ent.lead_time_days,
                    "locator": ent.locator,
                    "quote": ent.quote,
                }
            )
        return {"total_items": len(rows), "state_counts": counts, "items": rows}

    @staticmethod
    def _extract_sop_stage_breakdown(bundle: ParsedBundle) -> dict[str, Any]:
        """Extracts explicit 4-stage SOP wall-clock phase lines (e.g. 阶段 A/B/C/D or 阶段 1/2/3/4) for reporting."""
        phase_line_re = re.compile(r"(?:阶段\s*[A-D1-4一二三四]|stage\s*[1-4A-D])", re.IGNORECASE)
        dur_re = re.compile(r"(\d+(?:\.\d+)?)\s*(h|hr|hours|小时|min|分钟)", re.IGNORECASE)
        phases: list[dict[str, str]] = []
        total = Decimal("0")
        for doc in bundle.documents:
            if doc.kind not in {"md", "markdown", "txt", "pdf", "docx"} or not doc.readable:
                continue
            for sl in doc.lines:
                if not phase_line_re.search(sl.text):
                    continue
                durs = list(dur_re.finditer(sl.text))
                if not durs:
                    continue
                last_m = durs[-1]
                val = to_decimal(last_m.group(1))
                if val is None:
                    continue
                unit = last_m.group(2).lower()
                hrs = (val / Decimal("60")) if unit in {"min", "分钟"} else val
                total += hrs
                phases.append({"label": sl.text.strip()[:72], "hours": fmt_dec(hrs), "locator": sl.locator})
        if not phases:
            return {}
        formula = " + ".join(p["hours"] for p in phases) + f" = {fmt_dec(total)} h"
        return {"phases": phases, "total_hours": fmt_dec(total), "formula": formula}

    @staticmethod
    def _extract_sop_default_stages(bundle: ParsedBundle) -> dict[str, Decimal]:
        defaults: dict[str, Decimal] = {}
        raw = bundle.pricing_contract.get("sop_stage_defaults") or bundle.case_payload.get("sop_stage_defaults") or {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                d = to_decimal(v)
                if d is not None:
                    defaults[k] = d
        # Verbatim SOP stage fallback parsing (e.g. "准备 1.5 h", "清洗/冷却 2.0 h", "质控/周转 1.0 h")
        stage_regexes = {
            "setup": re.compile(r"(?:准备|预热|开机校准|平衡|setup|warm[- ]?up)[^0-9\n]{0,20}(\d+(?:\.\d+)?)\s*(h|hr|hours|小时|min|分钟)", re.IGNORECASE),
            "teardown": re.compile(r"(?:冷却|降温|清洗|CIP|复位|拆机|cooldown|cleanup|teardown)[^0-9\n]{0,20}(\d+(?:\.\d+)?)\s*(h|hr|hours|小时|min|分钟)", re.IGNORECASE),
            "qc_turnaround": re.compile(r"(?:质控|复核|交接|周转|空白通量|qc|turnaround)[^0-9\n]{0,20}(\d+(?:\.\d+)?)\s*(h|hr|hours|小时|min|分钟)", re.IGNORECASE),
        }
        for doc in bundle.documents:
            if doc.kind not in {"md", "markdown", "txt", "pdf", "docx"} or not doc.readable:
                continue
            for sl in doc.lines:
                for st_key, rgx in stage_regexes.items():
                    if st_key in defaults:
                        continue
                    m = rgx.search(sl.text)
                    if m:
                        val = to_decimal(m.group(1))
                        if val is not None:
                            unit = m.group(2).lower()
                            defaults[st_key] = (val / Decimal("60")) if unit in {"min", "分钟"} else val
        return defaults

    def _solve_schedule(
        self, plan: CandidatePlan, pricing: dict[str, Any], sop_defaults: dict[str, Decimal]
    ) -> ScheduleAssessment:
        has_explicit_stages = bool(plan.stage_hours) or bool(pricing.get("sop_stage_defaults"))
        sc_for_rate = to_decimal(plan.sample_count)
        hps = to_decimal(pricing.get("hours_per_sample"))
        rate_card_mode = (not has_explicit_stages) and (sc_for_rate is not None) and (hps is not None)

        if rate_card_mode:
            s_setup = to_decimal(pricing.get("fixed_setup_hours")) or Decimal("0")
            s_active = sc_for_rate * hps
            s_teardown = Decimal("0")
            s_qc = Decimal("0")
        else:
            s_setup = to_decimal(plan.stage_hours.get("setup"))
            if s_setup is None:
                s_setup = sop_defaults.get("setup") or to_decimal(pricing.get("fixed_setup_hours")) or Decimal("0")

            s_active = to_decimal(plan.stage_hours.get("active"))
            if s_active is None:
                s_active = (sc_for_rate * hps) if (sc_for_rate is not None and hps is not None) else Decimal("0")

            s_teardown = to_decimal(plan.stage_hours.get("teardown"))
            if s_teardown is None:
                s_teardown = sop_defaults.get("teardown") or Decimal("0")

            s_qc = to_decimal(plan.stage_hours.get("qc_turnaround"))
            if s_qc is None:
                s_qc = sop_defaults.get("qc_turnaround") or Decimal("0")

        total = s_setup + s_active + s_teardown + s_qc
        ceiling = None
        for ck in ("shift_booking_ceiling_hours", "schedule_limit_hours", "time_window_h", "max_booking_hours"):
            if ck in pricing and pricing[ck] is not None:
                ceiling = to_decimal(pricing[ck])
                if ceiling is not None:
                    break

        decl_total = to_decimal(plan.declared_total_hours)
        arith_ok = True
        blockers: list[dict[str, Any]] = []
        if decl_total is not None and abs(decl_total - total) > Decimal("0.05"):
            arith_ok = False
            blockers.append(
                {
                    "category": "time_and_cost",
                    "code": "SCHEDULE_ARITHMETIC_MISMATCH",
                    "detail": f"Declared total hours {fmt_dec(decl_total)} h != 4-stage SOP sum {fmt_dec(total)} h.",
                    "locator": plan.locator,
                    "quote": plan.quote,
                    "required_condition": f"Reconcile declared total hours with 4-stage sum ({fmt_dec(total)} h).",
                }
            )

        margin = (ceiling - total) if ceiling is not None else None
        if rate_card_mode:
            hours_formula = (
                f"{fmt_dec(s_setup)}+{fmt_dec(sc_for_rate, 0)}*{fmt_dec(hps)}={fmt_dec(total)}h"
                if s_setup > 0
                else f"{fmt_dec(sc_for_rate, 0)}*{fmt_dec(hps)}={fmt_dec(total)}h"
            )
            formula = f"setup({fmt_dec(s_setup)}) + active({fmt_dec(sc_for_rate, 0)}*{fmt_dec(hps)}={fmt_dec(s_active)}) = {fmt_dec(total)} h"
        else:
            hours_formula = f"{fmt_dec(s_setup)}+{fmt_dec(s_active)}+{fmt_dec(s_teardown)}+{fmt_dec(s_qc)}={fmt_dec(total)}h"
            formula = f"setup({fmt_dec(s_setup)}) + active({fmt_dec(s_active)}) + teardown({fmt_dec(s_teardown)}) + qc_turnaround({fmt_dec(s_qc)}) = {fmt_dec(total)} h"
        contract_avail_h = to_decimal(pricing.get("available_hours"))
        if contract_avail_h is not None and contract_avail_h > 0 and total > contract_avail_h:
            blockers.append(
                {
                    "category": "time_and_cost",
                    "code": "CONTRACT_AVAILABLE_HOURS_EXCEEDED",
                    "detail": f"Planned machine time {fmt_dec(total)} h exceeds contract available_hours {fmt_dec(contract_avail_h)} h.",
                    "locator": plan.locator,
                    "quote": plan.quote,
                    "required_condition": f"Reduce total machine hours to <= {fmt_dec(contract_avail_h)} h.",
                }
            )
        if ceiling is not None:
            formula += f" vs ceiling {fmt_dec(ceiling)} h"
            if total > ceiling:
                overrun = total - ceiling
                blockers.append(
                    {
                        "category": "time_and_cost",
                        "code": "SOP_4STAGE_SCHEDULE_EXCEEDED",
                        "detail": f"4-stage SOP wall-clock {fmt_dec(total)} h exceeds booking ceiling {fmt_dec(ceiling)} h by +{fmt_dec(overrun)} h ({formula}).",
                        "locator": pricing.get("_ceiling_locator") or plan.locator,
                        "quote": pricing.get("_ceiling_quote") or plan.quote,
                        "required_condition": f"Reduce active run duration by at least {fmt_dec(overrun)} h or split across two validated booking shifts.",
                    }
                )

        # Booking windows calculation
        spw = to_decimal(pricing.get("samples_per_window"))
        max_win = to_decimal(pricing.get("max_booking_windows"))
        sc = to_decimal(plan.sample_count)
        windows = ceil_windows(sc, spw) if (sc is not None and spw is not None and spw > 0) else None
        windows_formula = f"ceil({fmt_dec(sc, 0)}/{fmt_dec(spw, 0)})={windows}" if windows is not None else ""
        max_win_int = int(max_win) if max_win is not None else None
        if windows is not None and max_win_int is not None and windows > max_win_int:
            blockers.append(
                {
                    "category": "time_and_cost",
                    "code": "BOOKING_WINDOWS_EXCEEDED",
                    "detail": f"Required booking windows ceil({fmt_dec(sc, 0)}/{fmt_dec(spw, 0)}) = {windows} > max_booking_windows {max_win_int}.",
                    "locator": plan.locator,
                    "quote": plan.quote,
                    "required_condition": f"Cap sample count at <= {int(max_win_int * spw)} or request additional booking slots.",
                }
            )

        return ScheduleAssessment(
            setup_hours=fmt_dec(s_setup),
            active_hours=fmt_dec(s_active),
            teardown_hours=fmt_dec(s_teardown),
            qc_turnaround_hours=fmt_dec(s_qc),
            schedule_total_hours=fmt_dec(total),
            booking_ceiling_hours=fmt_dec(ceiling) if ceiling is not None else None,
            margin_hours=fmt_dec(margin) if margin is not None else None,
            formula=formula,
            declared_total_hours=fmt_dec(decl_total) if decl_total is not None else None,
            arithmetic_consistent=arith_ok,
            booking_windows=windows,
            max_booking_windows=max_win_int,
            hours_formula=hours_formula,
            windows_formula=windows_formula,
            blockers=blockers,
        )

    def _solve_budget(
        self, plan: CandidatePlan, pricing: dict[str, Any], sched: ScheduleAssessment
    ) -> BudgetAssessment:
        currency = str(pricing.get("currency") or ("CNY" if "budget_limit_cny" in pricing else "USD"))
        limit = None
        for lk in ("budget_limit", "budget_limit_cny", "budget_limit_usd", "max_budget"):
            if lk in pricing and pricing[lk] is not None:
                limit = to_decimal(pricing[lk])
                if limit is not None:
                    break

        items_dec: dict[str, Decimal] = {}
        for k, v in plan.cost_items.items():
            dv = to_decimal(v)
            if dv is not None:
                items_dec[k] = dv

        formula = ""
        cost_formula = ""
        computed: Decimal | None = None
        if items_dec:
            computed = sum(items_dec.values(), Decimal("0"))
            parts = " + ".join(f"{k}({fmt_dec(v)})" for k, v in items_dec.items())
            formula = f"{parts} = {fmt_dec(computed)} {currency}"
            cost_formula = " + ".join(fmt_dec(v) for v in items_dec.values()) + f" = {fmt_dec(computed)} {currency}"
        else:
            rate_hr = to_decimal(pricing.get("instrument_rate_per_hour"))
            reag_ps = to_decimal(pricing.get("reagent_cost_per_sample")) or Decimal("0")
            cons_ps = to_decimal(pricing.get("consumable_cost_per_sample")) or Decimal("0")
            setup_fee = to_decimal(pricing.get("setup_fee")) or Decimal("0")
            hps = to_decimal(pricing.get("hours_per_sample"))
            sc = to_decimal(plan.sample_count)
            tot_h = to_decimal(sched.schedule_total_hours)
            if rate_hr is not None and tot_h is not None and tot_h > 0:
                inst_cost = tot_h * rate_hr
                items_dec["instrument_cost"] = inst_cost
                supply_cost = (sc * (reag_ps + cons_ps)) if sc is not None else Decimal("0")
                if supply_cost > 0:
                    items_dec["supply_cost"] = supply_cost
                if setup_fee > 0:
                    items_dec["setup_fee"] = setup_fee
                computed = sum(items_dec.values(), Decimal("0"))
                inst_term = (
                    f"{fmt_dec(sc, 0)}*{fmt_dec(hps)}*{fmt_dec(rate_hr)}"
                    if (sc is not None and hps is not None and sc * hps == tot_h)
                    else f"{fmt_dec(tot_h)}*{fmt_dec(rate_hr)}"
                )
                c_parts = [inst_term]
                if supply_cost > 0 and sc is not None:
                    c_parts.append(f"{fmt_dec(sc, 0)}*{fmt_dec(reag_ps + cons_ps)}")
                if setup_fee > 0:
                    c_parts.append(fmt_dec(setup_fee))
                cost_formula = " + ".join(c_parts) + f" = {fmt_dec(computed)} {currency}"
                formula = (
                    f"instrument({fmt_dec(tot_h)}h*{fmt_dec(rate_hr)}={fmt_dec(inst_cost)})"
                    + (f" + supply({fmt_dec(sc, 0)}*{fmt_dec(reag_ps + cons_ps)}={fmt_dec(supply_cost)})" if supply_cost > 0 else "")
                    + (f" + setup_fee({fmt_dec(setup_fee)})" if setup_fee > 0 else "")
                    + f" = {fmt_dec(computed)} {currency}"
                )

        decl = to_decimal(plan.declared_total_cost)
        arith_ok = True
        blockers: list[dict[str, Any]] = []
        if computed is not None and decl is not None and abs(computed - decl) > Decimal("0.05"):
            arith_ok = False
            blockers.append(
                {
                    "category": "time_and_cost",
                    "code": "BUDGET_ARITHMETIC_MISMATCH",
                    "detail": f"Declared total cost {fmt_dec(decl)} {currency} != computed sum {fmt_dec(computed)} {currency}.",
                    "locator": plan.locator,
                    "quote": plan.quote,
                    "required_condition": f"Reconcile budget total with exact Decimal line-item sum ({fmt_dec(computed)} {currency}).",
                }
            )

        effective = computed if computed is not None else decl
        margin = (limit - effective) if (limit is not None and effective is not None) else None
        if limit is not None and effective is not None and effective > limit:
            overrun = effective - limit
            blockers.append(
                {
                    "category": "time_and_cost",
                    "code": "BUDGET_CEILING_EXCEEDED",
                    "detail": f"前瞻总经费 {fmt_dec(effective)} {currency} 超出预算上限 {fmt_dec(limit)} {currency}（超支 +{fmt_dec(overrun)} {currency}）。",
                    "locator": str(pricing.get("_budget_locator") or plan.locator),
                    "quote": str(pricing.get("_budget_quote") or plan.quote),
                    "required_condition": f"削减至少 {fmt_dec(overrun)} {currency} 经费（如缩减样本批次或调整耗材/外协范围）。",
                }
            )

        return BudgetAssessment(
            currency=currency,
            line_items={k: fmt_dec(v) for k, v in items_dec.items()},
            computed_total_cost=fmt_dec(computed) if computed is not None else None,
            declared_total_cost=fmt_dec(decl) if decl is not None else None,
            budget_limit=fmt_dec(limit) if limit is not None else None,
            margin_cost=fmt_dec(margin) if margin is not None else None,
            formula=formula or "not_reported",
            arithmetic_consistent=arith_ok,
            cost_formula=cost_formula or formula or "not_reported",
            blockers=blockers,
        )

    def _solve_parameters(self, plan: CandidatePlan, bundle: ParsedBundle) -> list[ParameterCheckItem]:
        checks: list[ParameterCheckItem] = []
        numeric_env: dict[str, Decimal] = {}
        for pk, pv in plan.parameters.items():
            dv = to_decimal(pv.get("value") if isinstance(pv, dict) else pv)
            if dv is not None:
                numeric_env[pk] = dv
                numeric_env[pk.lower()] = dv

        # Merge explicit JSON domains with verbatim SOP fallback domains (JSON takes precedence if same key)
        merged_domains: dict[str, dict[str, Any]] = {}
        for pname, spec in bundle.parameter_domains.items():
            if isinstance(spec, dict):
                merged_domains[pname] = {
                    **spec,
                    "_locator": str(spec.get("_locator") or f"case.json#/parameter_domains/{pname}"),
                    "_quote": str(spec.get("_quote") or f'"{pname}"'),
                }
        for fb in bundle.sop_fallback_domains:
            norm_k = re.sub(r"\s+", "_", str(fb.get("param", "")).strip().lower())
            if norm_k and norm_k not in {k.lower() for k in merged_domains}:
                merged_domains[fb["param"]] = {
                    "min": fb.get("min"),
                    "max": fb.get("max"),
                    "unit": fb.get("unit", ""),
                    "_locator": fb.get("locator", ""),
                    "_quote": fb.get("quote", ""),
                }

        plan_params_low = {k.lower(): (k, v) for k, v in plan.parameters.items()}
        for pname, spec in merged_domains.items():
            dom_unit = str(spec.get("unit") or "")
            loc = str(spec.get("_locator") or plan.locator)
            qte = str(spec.get("_quote") or plan.quote)
            hit = plan_params_low.get(pname.lower())
            if hit is None:
                # Only report missing for explicit JSON parameter_domains (not noisy SOP text hits)
                if pname in bundle.parameter_domains:
                    checks.append(
                        ParameterCheckItem(
                            param=pname,
                            value=None,
                            unit=dom_unit,
                            domain_rule=self._describe_domain(spec),
                            status="not_reported",
                            severity="major",
                            locator=loc,
                            quote=qte,
                            detail=f"Parameter '{pname}' defined in domain contract is not reported in {plan.version_id}.",
                        )
                    )
                continue

            _, raw_val = hit
            val_unit = dom_unit
            if isinstance(raw_val, dict):
                val_num = to_decimal(raw_val.get("value"))
                val_unit = str(raw_val.get("unit") or dom_unit)
            else:
                val_num = to_decimal(raw_val)
                m_u = re.match(r"^-?\d+(?:\.\d+)?\s*([A-Za-z°℃µμ/%]+)$", str(raw_val).strip())
                if m_u:
                    val_unit = m_u.group(1)

            # Allowed discrete non-numeric string check
            allowed = spec.get("allowed_values")
            if isinstance(allowed, list) and val_num is None:
                ok_str = str(raw_val) in {str(x) for x in allowed}
                checks.append(
                    ParameterCheckItem(
                        param=pname,
                        value=raw_val,
                        unit=val_unit,
                        domain_rule=f"allowed={allowed}",
                        status="satisfied" if ok_str else "violated",
                        severity="info" if ok_str else "blocker",
                        locator=loc,
                        quote=qte,
                        detail=f"{pname}={raw_val} {'in' if ok_str else 'not in'} allowed set {allowed}.",
                    )
                )
                continue

            if val_num is None:
                continue

            conv_val, conv_msg = UnitConverter.convert(val_num, val_unit, dom_unit)
            if conv_val is None:
                checks.append(
                    ParameterCheckItem(
                        param=pname,
                        value=raw_val,
                        unit=val_unit,
                        domain_rule=self._describe_domain(spec),
                        status="violated",
                        severity="blocker",
                        locator=loc,
                        quote=qte,
                        detail=f"{pname} unit mismatch ({conv_msg}).",
                    )
                )
                continue

            numeric_env[pname] = conv_val
            numeric_env[pname.lower()] = conv_val

            v_issues: list[str] = []
            severity = "info"
            status = "satisfied"

            if isinstance(allowed, list):
                allowed_dec = [to_decimal(x) for x in allowed]
                if not any(ad is not None and abs(conv_val - ad) <= Decimal("1e-9") for ad in allowed_dec):
                    v_issues.append(f"{fmt_dec(conv_val)} not in discrete set {allowed}")
                    status, severity = "violated", "blocker"

            d_min = to_decimal(spec.get("min") if spec.get("min") is not None else spec.get("min_val"))
            d_max = to_decimal(spec.get("max") if spec.get("max") is not None else spec.get("max_val"))
            if d_min is not None and conv_val < d_min:
                v_issues.append(f"{fmt_dec(conv_val)} < min {fmt_dec(d_min)} {dom_unit}")
                status, severity = "violated", "blocker"
            if d_max is not None and conv_val > d_max:
                v_issues.append(f"{fmt_dec(conv_val)} > max {fmt_dec(d_max)} {dom_unit}")
                status, severity = "violated", "blocker"

            for ceil_key in ("safety_ceiling", "hardware_ceiling", "material_ceiling"):
                cval = to_decimal(spec.get(ceil_key))
                if cval is not None:
                    if conv_val > cval:
                        v_issues.append(f"{fmt_dec(conv_val)} > {ceil_key} {fmt_dec(cval)} {dom_unit}")
                        status, severity = "violated", "blocker"
                    elif ceil_key == "safety_ceiling" and conv_val == cval and status == "satisfied":
                        v_issues.append(f"{fmt_dec(conv_val)} equals safety_ceiling {fmt_dec(cval)} (requires interlock verification)")
                        status, severity = "boundary_warning", "major"

            step = to_decimal(spec.get("step") or spec.get("step_size"))
            if step is not None and step > 0 and status == "satisfied":
                anchor = d_min if d_min is not None else Decimal("0")
                rem = abs((conv_val - anchor) % step)
                if rem > Decimal("1e-9") and abs(step - rem) > Decimal("1e-9"):
                    v_issues.append(f"{fmt_dec(conv_val)} off step grid (anchor={fmt_dec(anchor)}, step={fmt_dec(step)})")
                    status, severity = "violated", "blocker"

            checks.append(
                ParameterCheckItem(
                    param=pname,
                    value=fmt_dec(conv_val),
                    unit=dom_unit,
                    domain_rule=self._describe_domain(spec),
                    status=status,
                    severity=severity,
                    locator=loc,
                    quote=qte,
                    detail="; ".join(v_issues) if v_issues else f"{pname}={fmt_dec(conv_val)} {dom_unit} within domain.",
                )
            )

        # Linear & coupled constraints checks
        for ckey in ("coupled_constraints", "linear_couplings", "parameter_couplings"):
            couplings = bundle.case_payload.get(ckey) or []
            if not isinstance(couplings, list):
                continue
            for idx, cp in enumerate(couplings):
                if isinstance(cp, dict):
                    cid = str(cp.get("id") or cp.get("name") or f"coupling_{idx + 1}")
                    expr = str(cp.get("expression") or "").strip()
                    if not expr and isinstance(cp.get("terms"), dict) and cp.get("limit") is not None:
                        terms_str = " + ".join(f"{coeff} * {var}" for var, coeff in cp["terms"].items())
                        expr = f"{terms_str} {cp.get('op', '<=')} {cp['limit']}"
                else:
                    cid = f"coupling_{idx + 1}"
                    expr = str(cp).strip()
                if not expr:
                    continue
                ok_c, witness = SafeLinearEvaluator.evaluate_inequality(expr, numeric_env)
                if ok_c is False:
                    checks.append(
                        ParameterCheckItem(
                            param=cid,
                            value=witness,
                            unit="",
                            domain_rule=expr,
                            status="violated",
                            severity="blocker",
                            locator=f"case.json#/{ckey}/{idx}",
                            quote=expr,
                            detail=f"耦合约束 {cid} 越界：{witness}。",
                        )
                    )
                elif ok_c is True:
                    checks.append(
                        ParameterCheckItem(
                            param=cid,
                            value=witness,
                            unit="",
                            domain_rule=expr,
                            status="satisfied",
                            severity="info",
                            locator=f"case.json#/{ckey}/{idx}",
                            quote=expr,
                            detail=f"Coupled constraint {cid} satisfied: {witness}.",
                        )
                    )

        # Structured mutual-exclusion checks
        for idx, me in enumerate(bundle.mutual_exclusions):
            if "if_param" in me and "forbid_resource" in me:
                p_key = str(me["if_param"]).lower()
                p_val = numeric_env.get(p_key)
                thresh = to_decimal(me.get("gt") or me.get("gte") or me.get("eq"))
                forbid_r = str(me["forbid_resource"]).lower()
                has_res = any(forbid_r in r.lower() for r in plan.required_resources) or (forbid_r in plan.raw_text.lower())
                triggered = False
                if p_val is not None and thresh is not None:
                    if "gt" in me:
                        triggered = p_val > thresh
                    elif "gte" in me:
                        triggered = p_val >= thresh
                    elif "eq" in me:
                        triggered = p_val == thresh
                if triggered and has_res:
                    checks.append(
                        ParameterCheckItem(
                            param=f"mutual_exclusion_{idx + 1}",
                            value=f"{me['if_param']}={fmt_dec(p_val)} + {me['forbid_resource']}",
                            unit="",
                            domain_rule=str(me.get("rule_text") or me),
                            status="violated",
                            severity="blocker",
                            locator=str(me.get("locator") or f"case.json#/mutual_exclusions/{idx}"),
                            quote=str(me.get("quote") or me.get("rule_text") or me),
                            detail=f"Mutual exclusion violated: {me['if_param']}={fmt_dec(p_val)} incompatible with {me['forbid_resource']}.",
                        )
                    )
        return checks

    @staticmethod
    def _describe_domain(spec: dict[str, Any]) -> str:
        parts: list[str] = []
        lo = spec.get("min") if spec.get("min") is not None else spec.get("min_val")
        hi = spec.get("max") if spec.get("max") is not None else spec.get("max_val")
        if lo is not None or hi is not None:
            parts.append(f"[{lo if lo is not None else '-inf'}, {hi if hi is not None else '+inf'}]")
        if spec.get("step") or spec.get("step_size"):
            parts.append(f"step={spec.get('step') or spec.get('step_size')}")
        for ck, lbl in (("safety_ceiling", "safety"), ("hardware_ceiling", "hw"), ("material_ceiling", "mat")):
            if spec.get(ck) is not None:
                parts.append(f"{lbl}<={spec[ck]}")
        if spec.get("allowed_values"):
            parts.append(f"set={spec['allowed_values']}")
        if spec.get("unit"):
            parts.append(str(spec["unit"]))
        return " ".join(parts) or "specified"

    def _solve_resources(self, plan: CandidatePlan, inventory: list[InventoryEntry]) -> list[ResourceMatchItem]:
        matches: list[ResourceMatchItem] = []
        if not plan.required_resources and not plan.equipment_status:
            return matches
        all_reqs = list(dict.fromkeys(list(plan.required_resources) + list(plan.equipment_status.keys())))
        for req in all_reqs:
            req_low = req.strip().lower()
            best: InventoryEntry | None = None
            for ent in inventory:
                if req_low in ent.item_id.lower() or req_low in ent.name.lower() or ent.item_id.lower() in req_low or ent.name.lower() in req_low:
                    best = ent
                    break
            plan_raw_st = plan.equipment_status.get(req)
            plan_st = self.classify_resource_state(plan_raw_st) if plan_raw_st else None

            if best is None:
                eff_st = plan_st if plan_st is not None else ResourceState.NOT_REPORTED
                matches.append(
                    ResourceMatchItem(
                        requested=req,
                        matched_name=req if plan_st is not None else "not_found_in_inventory",
                        state=eff_st.value,
                        quantity="",
                        lead_time_days="",
                        locator=plan.locator,
                        quote=f'"{req}": "{plan_raw_st}"' if plan_raw_st else plan.quote,
                        note=f"plan_status={plan_raw_st}" if plan_raw_st else "unmatched_resource_never_assumed_available",
                    )
                )
            else:
                inv_st = self.classify_resource_state(best.raw_status)
                eff_st = inv_st
                if plan_st is not None and STATE_SEVERITY[plan_st] > STATE_SEVERITY[inv_st]:
                    eff_st = plan_st
                matches.append(
                    ResourceMatchItem(
                        requested=req,
                        matched_name=best.name,
                        state=eff_st.value,
                        quantity=best.quantity,
                        lead_time_days=best.lead_time_days,
                        locator=best.locator,
                        quote=best.quote,
                        note=f"raw_status={best.raw_status}" + (f";plan={plan_raw_st}" if plan_raw_st and plan_raw_st != best.raw_status else ""),
                        available_hours=best.available_hours,
                        unit_cost=best.unit_cost,
                    )
                )
        return matches

    @staticmethod
    def _solve_samples(plan: CandidatePlan, inventory: list[InventoryEntry]) -> dict[str, Any]:
        sc = to_decimal(plan.sample_count)
        gc = to_decimal(plan.group_count) or Decimal("1")
        rc = to_decimal(plan.replicates) or Decimal("1")
        if sc is None:
            return {"status": "not_reported", "required": None, "available": None, "formula": "sample_count not reported", "detail": "Sample count not reported.", "locator": plan.locator, "quote": plan.quote}
        required = sc * gc * rc
        sample_rows = [
            e for e in inventory
            if any(tok in (e.category + " " + e.name).lower() for tok in ("sample", "样本", "serum", "plasma", "whey", "feed", "aliquot", "specimens"))
        ]
        if not sample_rows:
            return {
                "status": "not_reported",
                "required": fmt_dec(required, 0),
                "available": None,
                "formula": f"{fmt_dec(sc, 0)} * {fmt_dec(gc, 0)} * {fmt_dec(rc, 0)} = {fmt_dec(required, 0)}",
                "detail": "No sample inventory row found; availability cannot be assumed.",
                "locator": plan.locator,
                "quote": plan.quote,
            }
        avail = sum((to_decimal(e.quantity) or Decimal("0") for e in sample_rows), Decimal("0"))
        formula = f"required={fmt_dec(sc, 0)}*{fmt_dec(gc, 0)}*{fmt_dec(rc, 0)}={fmt_dec(required, 0)} vs available={fmt_dec(avail, 0)}"
        if avail >= required:
            return {"status": "sufficient", "required": fmt_dec(required, 0), "available": fmt_dec(avail, 0), "formula": formula, "detail": "Sample stock sufficient.", "locator": sample_rows[0].locator, "quote": sample_rows[0].quote}
        deficit_ratio = (required - avail) / required if required > 0 else Decimal("1")
        sev = "blocker" if deficit_ratio > Decimal("0.5") else "deficit"
        return {
            "status": sev,
            "required": fmt_dec(required, 0),
            "available": fmt_dec(avail, 0),
            "deficit_ratio": fmt_dec(deficit_ratio * Decimal("100"), 1) + "%",
            "formula": formula,
            "detail": f"样本缺口：{fmt_dec(required, 0)}>{fmt_dec(avail, 0)}（缺口 {fmt_dec(deficit_ratio * Decimal('100'), 1)}%）。",
            "locator": sample_rows[0].locator,
            "quote": sample_rows[0].quote,
        }

    @staticmethod
    def _build_pairwise_diffs(plans: list[CandidatePlan], solved: list[PlanSolveResult]) -> list[dict[str, Any]]:
        diffs: list[dict[str, Any]] = []
        plan_map = {p.version_id: p for p in plans}
        for i in range(len(solved)):
            for j in range(i + 1, len(solved)):
                a, b = solved[i], solved[j]
                pa, pb = plan_map.get(a.version_id), plan_map.get(b.version_id)
                param_deltas: dict[str, dict[str, Any]] = {}
                if pa and pb:
                    for pk in sorted(set(pa.parameters) | set(pb.parameters)):
                        if pa.parameters.get(pk) != pb.parameters.get(pk):
                            param_deltas[pk] = {"from": pa.parameters.get(pk), "to": pb.parameters.get(pk)}
                a_codes = {x["code"] for x in a.hard_blockers}
                b_codes = {x["code"] for x in b.hard_blockers}
                ha, hb = to_decimal(a.schedule.schedule_total_hours), to_decimal(b.schedule.schedule_total_hours)
                ca = to_decimal(a.budget.computed_total_cost or a.budget.declared_total_cost)
                cb = to_decimal(b.budget.computed_total_cost or b.budget.declared_total_cost)
                diffs.append(
                    {
                        "pair": f"{a.version_id} -> {b.version_id}",
                        "verdict_transition": f"{a.verdict} -> {b.verdict}",
                        "schedule_hours_delta": fmt_dec(hb - ha) if (ha is not None and hb is not None) else None,
                        "cost_delta": fmt_dec(cb - ca) if (ca is not None and cb is not None) else None,
                        "parameter_deltas": param_deltas,
                        "blockers_resolved": sorted(a_codes - b_codes),
                        "blockers_introduced": sorted(b_codes - a_codes),
                    }
                )
        return diffs

    @staticmethod
    def _select_recommended(results: list[PlanSolveResult]) -> tuple[str | None, str]:
        if not results:
            return None, "未检测到候选方案版本。"
        viable = sorted([r for r in results if r.verdict != "infeasible"], key=lambda r: r.score_tuple)
        if not viable:
            best = min(results, key=lambda r: (len(r.hard_blockers), len(r.conditional_gates)))
            return None, f"全部 {len(results)} 个候选版本均存在硬阻断；最接近可整改方案为 {best.version_id}（{len(best.hard_blockers)} 项硬阻断）。"
        winner = viable[0]
        w_cost = winner.budget.computed_total_cost or winner.budget.declared_total_cost or "-"
        base = f"推荐 {winner.version_id}（{winner.verdict_zh}）：0 项硬阻断，工时 {winner.schedule.schedule_total_hours} h、经费 {w_cost} {winner.budget.currency}"
        if len(viable) >= 2:
            alt = viable[1]
            wc = to_decimal(winner.budget.computed_total_cost or winner.budget.declared_total_cost)
            ac = to_decimal(alt.budget.computed_total_cost or alt.budget.declared_total_cost)
            wh = to_decimal(winner.schedule.schedule_total_hours)
            ah = to_decimal(alt.schedule.schedule_total_hours)
            w_proc = sum(1 for rm in winner.resources if rm.state == ResourceState.PROCUREMENT_REQUIRED.value)
            a_proc = sum(1 for rm in alt.resources if rm.state == ResourceState.PROCUREMENT_REQUIRED.value)
            deltas: list[str] = []
            if wc is not None and ac is not None and ac > wc:
                deltas.append(f"省 {fmt_dec(ac - wc)} {winner.budget.currency}")
            if wh is not None and ah is not None and ah > wh:
                deltas.append(f"省 {fmt_dec(ah - wh)} h")
            if w_proc < a_proc:
                deltas.append("避开需采购长货期依赖")
            ws_req = to_decimal(winner.sample_check.get("required"))
            ws_av = to_decimal(winner.sample_check.get("available"))
            if ws_req is not None and ws_av is not None and ws_av > ws_req:
                deltas.append(f"留 {fmt_dec(ws_av - ws_req, 0)} 份样本余量")
            if deltas:
                base += f"；较备选 {alt.version_id}（{'、'.join(deltas)}）综合更优。"
            else:
                base += f"；综合余量优于备选 {alt.version_id}。"
        else:
            blocked_ids = [r.version_id for r in results if r.verdict == "infeasible"]
            if blocked_ids:
                base += f"；其余版本（{'、'.join(blocked_ids)}）存在硬阻断。"
            else:
                base += "。"
        return winner.version_id, base

    @staticmethod
    def _extract_coupling_witnesses(
        plan: CandidatePlan, bundle: ParsedBundle, param_checks: list[ParameterCheckItem]
    ) -> list[str]:
        """Builds explicit substituted coupling witnesses for EVERY candidate (both passing and failing)."""
        witnesses: list[str] = []
        p_vals: dict[str, str] = {}
        for k, v in plan.parameters.items():
            dv = to_decimal(v.get("value") if isinstance(v, dict) else v)
            if dv is not None:
                p_vals[k] = fmt_dec(dv)
        for pc in param_checks:
            if pc.unit != "" or not pc.domain_rule or pc.param.startswith("mutual_exclusion"):
                continue
            val_str = str(pc.value or "").strip()
            # Format failed `lhs <= rhs` cleanly as `lhs>rhs (FAIL)` and passing as `lhs<=rhs (PASS)`
            lhs_expr = pc.domain_rule.split("<=")[0].split(">=")[0].split("<")[0].split(">")[0].strip()
            sub_lhs = lhs_expr
            for pk, pv in sorted(p_vals.items(), key=lambda kv: -len(kv[0])):
                sub_lhs = re.sub(rf"\b{re.escape(pk)}\b", pv, sub_lhs)
            sub_lhs = re.sub(r"\s+", "", sub_lhs)
            if pc.status == "violated":
                cmp_disp = val_str.replace(" <= ", ">").replace(" < ", ">=").replace(" >= ", "<").replace(" > ", "<=").replace(" ", "")
                tag = "FAIL"
            else:
                cmp_disp = val_str.replace(" ", "")
                tag = "PASS"
            if sub_lhs and sub_lhs != cmp_disp and not any(ch.isalpha() for ch in sub_lhs):
                witnesses.append(f"{pc.param}: {sub_lhs}={cmp_disp} ({tag})")
            else:
                witnesses.append(f"{pc.param}: {cmp_disp} ({tag})")
        return witnesses

    @staticmethod
    def _build_remediation_thresholds(
        plan: CandidatePlan,
        bundle: ParsedBundle,
        sched: ScheduleAssessment,
        budget: BudgetAssessment,
        param_checks: list[ParameterCheckItem],
        res_matches: list[ResourceMatchItem],
        sample_chk: dict[str, Any],
        cond_gates: list[dict[str, Any]],
    ) -> str:
        """Dynamically derives concrete numeric remediation thresholds from ceilings, inventory, and domain bounds."""
        parts: list[str] = []
        pricing = bundle.pricing_contract
        hps = to_decimal(pricing.get("hours_per_sample"))
        rate_hr = to_decimal(pricing.get("instrument_rate_per_hour"))
        reag_ps = to_decimal(pricing.get("reagent_cost_per_sample")) or Decimal("0")
        cons_ps = to_decimal(pricing.get("consumable_cost_per_sample")) or Decimal("0")
        setup_fee = to_decimal(pricing.get("setup_fee")) or Decimal("0")
        b_lim = to_decimal(budget.budget_limit)
        spw = to_decimal(pricing.get("samples_per_window"))
        max_w = to_decimal(pricing.get("max_booking_windows"))

        caps: list[int] = []
        avail_stock = to_decimal(sample_chk.get("available"))
        if avail_stock is not None and avail_stock > 0:
            caps.append(int(avail_stock))
        if hps is not None and hps > 0:
            h_caps: list[Decimal] = []
            c_h = to_decimal(sched.booking_ceiling_hours)
            if c_h is not None and c_h > 0:
                h_caps.append(c_h)
            for rm in res_matches:
                ah = to_decimal(rm.available_hours)
                if ah is not None and ah > 0:
                    h_caps.append(ah)
            if h_caps:
                min_h = min(h_caps)
                caps.append(int(min_h // hps))
            if b_lim is not None and rate_hr is not None:
                per_sample_cost = hps * rate_hr + reag_ps + cons_ps
                if per_sample_cost > 0 and b_lim > setup_fee:
                    caps.append(int((b_lim - setup_fee) // per_sample_cost))
        if spw is not None and max_w is not None and spw > 0 and max_w > 0:
            caps.append(int(spw * max_w))

        cur_sc = to_decimal(plan.sample_count)
        if caps and (cur_sc is None or cur_sc > min(caps)):
            max_n = max(1, min(caps))
            meta_bits: list[str] = []
            if hps is not None and hps > 0:
                meta_bits.append(f"机时<={fmt_dec(Decimal(max_n) * hps)}h")
                if rate_hr is not None:
                    est_c = Decimal(max_n) * (hps * rate_hr + reag_ps + cons_ps) + setup_fee
                    meta_bits.append(f"费用<={fmt_dec(est_c)}{budget.currency}")
            suffix = f"({','.join(meta_bits)})" if meta_bits else ""
            parts.append(f"样本<={max_n}{suffix}")
        elif sched.booking_ceiling_hours and to_decimal(sched.schedule_total_hours) and to_decimal(sched.schedule_total_hours) > to_decimal(sched.booking_ceiling_hours):
            parts.append(f"总工时<={sched.booking_ceiling_hours}h")

        for pc in param_checks:
            if pc.status == "violated":
                if pc.unit == "" and pc.domain_rule:
                    parts.append(f"满足{pc.param}({pc.domain_rule.replace(' ', '')})")
                else:
                    spec = bundle.parameter_domains.get(pc.param) or {}
                    ceils = [to_decimal(spec.get(k)) for k in ("safety_ceiling", "hardware_ceiling", "material_ceiling", "max_val", "max")]
                    ceils_ok = [c for c in ceils if c is not None]
                    step = to_decimal(spec.get("step") or spec.get("step_size"))
                    if "step grid" in pc.detail and step is not None:
                        lim_s = f"<={fmt_dec(min(ceils_ok))}{pc.unit}" if ceils_ok else ""
                        parts.append(f"{pc.param}按步进{fmt_dec(step)}{lim_s}")
                    elif ceils_ok:
                        parts.append(f"{pc.param}<={fmt_dec(min(ceils_ok))}{pc.unit}")
                    else:
                        parts.append(f"{pc.param}调入允许域")

        unav_names = [rm.requested for rm in res_matches if rm.state == ResourceState.UNAVAILABLE.value]
        if unav_names:
            parts.append(f"移除不具备资源({'、'.join(unav_names[:2])})")
        if any(g["code"] == "MISSING_POSITIVE_CONTROL" for g in cond_gates):
            parts.append("补全阳性参比对照")
        if any(g["code"] == "MISSING_NEGATIVE_CONTROL" for g in cond_gates):
            parts.append("补全空白阴性对照")
        return "，".join(parts)
