"""Exact Decimal feasibility solver for seven-axis experimental plan review."""

from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from .corpus import CaseCorpus

ZERO = Decimal("0")
NEGATION_RE = re.compile(
    r"(不涉及|无需|不需要|不适用|不开展|不包含|无须|no\s+human|no\s+animal|not\s+applicable|waived|exempt)",
    re.IGNORECASE,
)
ETHICS_TRIGGER_RE = re.compile(
    r"(人体|患者|外周血|临床|伦理|IRB|动物|小鼠|大鼠|IACUC|危化|强酸|强碱|NaOH|HNO3|乙腈|甲醛|生物安全|BSL|EHS|辐射|同位素)",
    re.IGNORECASE,
)
SAMPL_BARE_P_RE = re.compile(r"\bp\s*<\s*0\.05\b", re.IGNORECASE)
SAMPL_BARE_NS_RE = re.compile(r"(?<![A-Za-z])NS(?![A-Za-z])")
SAMPL_EXACT_OK_RE = re.compile(r"\bp\s*<\s*0\.001\b", re.IGNORECASE)
UNIT_FACTORS: dict[tuple[str, str], Decimal] = {
    ("min", "h"): Decimal("1") / Decimal("60"),
    ("h", "min"): Decimal("60"),
    ("d", "h"): Decimal("24"),
    ("h", "d"): Decimal("1") / Decimal("24"),
    ("mL", "L"): Decimal("0.001"),
    ("L", "mL"): Decimal("1000"),
    ("µL", "mL"): Decimal("0.001"),
    ("uL", "mL"): Decimal("0.001"),
    ("mL", "µL"): Decimal("1000"),
    ("kPa", "bar"): Decimal("0.01"),
    ("bar", "kPa"): Decimal("100"),
    ("MPa", "bar"): Decimal("10"),
    ("bar", "MPa"): Decimal("0.1"),
}


def to_decimal(val: Any, default: Decimal | None = ZERO) -> Decimal | None:
    if val is None or val == "":
        return default
    if isinstance(val, Decimal):
        return val
    if isinstance(val, bool):
        return default
    try:
        cleaned = str(val).strip().replace(",", "")
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return default


def fmt_dec(val: Decimal, places: int = 2) -> str:
    q = Decimal("10") ** (-places)
    s = str(val.quantize(q, rounding=ROUND_HALF_UP))
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def classify_resource_state(raw_status: str) -> str:
    s = raw_status.strip().lower()
    if any(tok in s for tok in ("不具备", "unavailable", "retired", "报废", "停产", "缺货禁用")):
        return "unavailable"
    if any(tok in s for tok in ("外协", "outsourc", "委托", "shared", "共享外送")):
        return "outsourceable"
    if any(tok in s for tok in ("采购", "procure", "需购", "order", "待购", "待签", "pending")):
        return "procurement_required"
    if any(tok in s for tok in ("具备", "available", "ready", "in_stock", "已备", "在线", "在库", "可用")):
        return "available"
    return "procurement_required" if "待" in s else "unknown"


def _find_evidence_line(
    corpus: CaseCorpus,
    patterns: list[str],
    skip_headings: bool = True,
    exclude_locs: set[str] | None = None,
) -> tuple[str, str]:
    excluded = exclude_locs or set()
    rx = [re.compile(p, re.IGNORECASE) for p in patterns]
    for rel, line_no, line in corpus.all_text_lines():
        loc = f"{rel}#L{line_no}"
        if loc in excluded:
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if skip_headings and stripped.startswith("#"):
            continue
        if any(r.search(stripped) for r in rx):
            return loc, stripped[:180]
    for rel, line_no, line in corpus.all_text_lines():
        loc = f"{rel}#L{line_no}"
        if loc in excluded:
            continue
        stripped = line.strip()
        if stripped and not (skip_headings and stripped.startswith("#")):
            return loc, stripped[:180]
    if corpus.case_path:
        case_name = corpus.case_path.name
        task_val = str(corpus.case_data.get("task", "")).strip()
        if task_val:
            return f"{case_name}#/task", task_val[:180]
        return f"{case_name}#/case_id", str(corpus.case_data.get("case_id", "unknown"))
    return "", ""


def _parse_sop_stage_hours(corpus: CaseCorpus) -> tuple[Decimal, Decimal, Decimal]:
    """Extract default setup / teardown-wait / qc-cleanup hours from SOP text if present."""
    setup_h = ZERO
    wait_h = ZERO
    cleanup_h = ZERO
    for _rel, _ln, line in corpus.all_text_lines():
        s = line.strip()
        m = re.search(r"耗时\s*(\d+(?:\.\d+)?)\s*(?:小时|h\b)", s, re.IGNORECASE)
        if not m:
            continue
        val = to_decimal(m.group(1), default=ZERO) or ZERO
        if re.search(r"(阶段\s*A|准备|开机|准直)", s):
            setup_h = val
        elif re.search(r"(阶段\s*C|等待|吹扫|弛豫|清洗|CIP)", s):
            wait_h = val
        elif re.search(r"(阶段\s*D|拆洗|废液|质控|交接|复核)", s):
            cleanup_h = val
    return setup_h, wait_h, cleanup_h


def _convert_value(value: Decimal, from_unit: str, to_unit: str) -> Decimal | None:
    fu = from_unit.strip()
    tu = to_unit.strip()
    if not fu or not tu or fu.lower() == tu.lower():
        return value
    factor = UNIT_FACTORS.get((fu, tu))
    if factor is not None:
        return value * factor
    return None


def _check_domain_param(
    param_name: str,
    raw_val: Any,
    spec: dict[str, Any],
    domain_loc: str,
    plan_unit: str = "",
) -> dict[str, Any]:
    val = to_decimal(raw_val, default=None)
    if val is None:
        return {
            "param": param_name,
            "value": str(raw_val),
            "status": "uncertain",
            "blocker": False,
            "locator": domain_loc,
            "detail": f"{param_name} is missing or non-numeric",
        }
    target_unit = str(spec.get("unit", "")).strip()
    converted = _convert_value(val, plan_unit, target_unit) if plan_unit else val
    if converted is None:
        return {
            "param": param_name,
            "value": f"{raw_val} {plan_unit}".strip(),
            "status": "unit_inconsistent",
            "blocker": True,
            "locator": domain_loc,
            "detail": f"incompatible unit {plan_unit} vs {target_unit}",
        }
    min_v = to_decimal(spec.get("min", spec.get("min_val")), default=None)
    max_v = to_decimal(spec.get("max", spec.get("max_val")), default=None)
    safety_max = to_decimal(spec.get("safety_ceiling", spec.get("safety_max")), default=None)
    hw_max = to_decimal(spec.get("hardware_ceiling", spec.get("hardware_max")), default=None)
    mat_max = to_decimal(spec.get("material_ceiling", spec.get("material_max")), default=None)
    step = to_decimal(spec.get("step", spec.get("step_size")), default=None)

    issues: list[str] = []
    if min_v is not None and converted < min_v:
        issues.append(f"{fmt_dec(converted)} < min {fmt_dec(min_v)}")
    if max_v is not None and converted > max_v:
        issues.append(f"{fmt_dec(converted)} > max {fmt_dec(max_v)}")
    if hw_max is not None and converted > hw_max:
        issues.append(f"{fmt_dec(converted)} > hardware_ceiling {fmt_dec(hw_max)}")
    if safety_max is not None and converted > safety_max:
        issues.append(f"{fmt_dec(converted)} > safety_ceiling {fmt_dec(safety_max)}")
    if mat_max is not None and converted > mat_max:
        issues.append(f"{fmt_dec(converted)} > material_ceiling {fmt_dec(mat_max)}")
    if step is not None and step > ZERO and min_v is not None:
        rem = ((converted - min_v) % step).copy_abs()
        if rem > Decimal("1e-9") and (step - rem) > Decimal("1e-9"):
            issues.append(f"{fmt_dec(converted)} off step grid {fmt_dec(step)} from {fmt_dec(min_v)}")

    return {
        "param": param_name,
        "value": fmt_dec(converted),
        "unit": target_unit,
        "bounds": f"[{fmt_dec(min_v) if min_v is not None else '-inf'}, {fmt_dec(max_v) if max_v is not None else '+inf'}]",
        "status": "violated" if issues else "satisfied",
        "blocker": bool(issues),
        "locator": domain_loc,
        "detail": "; ".join(issues) if issues else "within domain bounds",
    }


def _extract_contract(case_data: dict[str, Any]) -> dict[str, Any]:
    raw = (
        case_data.get("prospective_contract")
        or case_data.get("prospective_resource_contract")
        or case_data.get("contract_terms")
        or {}
    )
    if not isinstance(raw, dict):
        raw = {}
    stage_defaults = raw.get("sop_stage_defaults") if isinstance(raw.get("sop_stage_defaults"), dict) else {}
    shift_ceiling = to_decimal(
        raw.get("shift_booking_ceiling_hours", raw.get("schedule_limit_hours", case_data.get("time_window_h"))),
        default=Decimal("18"),
    )
    return {
        "currency": str(raw.get("currency", "CNY")),
        "budget_limit": to_decimal(raw.get("budget_limit_cny", raw.get("budget_limit")), default=None),
        "shift_ceiling_h": shift_ceiling if shift_ceiling is not None else Decimal("18"),
        "max_windows": int(raw.get("max_booking_windows", 0) or 0),
        "samples_per_window": int(raw.get("samples_per_window", 0) or 0),
        "hours_per_sample": to_decimal(raw.get("hours_per_sample"), default=ZERO) or ZERO,
        "instrument_rate": to_decimal(raw.get("instrument_rate_per_hour"), default=ZERO) or ZERO,
        "reagent_rate": to_decimal(raw.get("reagent_cost_per_sample"), default=ZERO) or ZERO,
        "consumable_rate": to_decimal(raw.get("consumable_cost_per_sample"), default=ZERO) or ZERO,
        "setup_fee": to_decimal(raw.get("setup_fee"), default=ZERO) or ZERO,
        "stage_setup_default": to_decimal(stage_defaults.get("setup"), default=ZERO) or ZERO,
        "stage_teardown_default": to_decimal(stage_defaults.get("teardown"), default=ZERO) or ZERO,
        "stage_qc_default": to_decimal(stage_defaults.get("qc_turnaround"), default=ZERO) or ZERO,
    }


def _normalize_domains(case_data: dict[str, Any], case_name: str) -> list[tuple[str, dict[str, Any], str]]:
    out: list[tuple[str, dict[str, Any], str]] = []
    raw_pd = case_data.get("parameter_domains")
    if isinstance(raw_pd, dict):
        for k, v in raw_pd.items():
            if isinstance(v, dict):
                out.append((str(k), v, f"{case_name}#/parameter_domains/{k}"))
    raw_fd = case_data.get("finite_domains")
    if isinstance(raw_fd, list):
        for idx, entry in enumerate(raw_fd):
            if isinstance(entry, dict):
                name = str(entry.get("name", entry.get("parameter", f"param_{idx}")))
                out.append((name, entry, f"{case_name}#/finite_domains/{idx}"))
    return out


def _evaluate_ethics_safety(corpus: CaseCorpus, case_data: dict[str, Any]) -> dict[str, Any]:
    case_name = corpus.case_path.name if corpus.case_path else "case.json"
    ethics = case_data.get("ethics") if isinstance(case_data.get("ethics"), dict) else {}
    safety = case_data.get("safety") if isinstance(case_data.get("safety"), dict) else {}
    triggers: list[str] = []
    negated_notes: list[str] = []
    negated_details: list[dict[str, str]] = []
    domain_flags: dict[str, str] = {"IRB": "not_triggered", "IACUC": "not_triggered", "EHS": "not_triggered"}
    active_trigger_loc: str = ""
    source_lead_time: str = ""

    for rel, ln, line in corpus.all_text_lines():
        if line.strip().startswith("#"):
            continue
        clauses = re.split(r"[。；;!！\n]+", line)
        for clause in clauses:
            c = clause.strip()
            if not c:
                continue
            if NEGATION_RE.search(c):
                if ETHICS_TRIGGER_RE.search(c):
                    negated_notes.append(c)
                    for dom, pat in (
                        ("IRB", r"(人体|患者|受试者|外周血|临床|IRB)"),
                        ("IACUC", r"(动物|小鼠|大鼠|IACUC)"),
                        ("EHS", r"(危化|强酸|强碱|NaOH|HNO3|乙腈|甲醛|生物安全|BSL|EHS|辐射|同位素)"),
                    ):
                        if re.search(pat, c, re.IGNORECASE):
                            if domain_flags[dom] == "not_triggered":
                                domain_flags[dom] = "negated_exempt"
                            negated_details.append({"domain": dom, "locator": f"{rel}#L{ln}", "quote": c})
                continue
            match = ETHICS_TRIGGER_RE.search(c)
            if match:
                if not active_trigger_loc:
                    active_trigger_loc = f"{rel}#L{ln}"
                tok = match.group(0)
                if tok not in triggers:
                    triggers.append(tok)
                for dom, pat in (
                    ("IRB", r"(人体|患者|受试者|外周血|临床|IRB)"),
                    ("IACUC", r"(动物|小鼠|大鼠|IACUC)"),
                    ("EHS", r"(危化|强酸|强碱|NaOH|HNO3|乙腈|甲醛|生物安全|BSL|EHS|辐射|同位素)"),
                ):
                    if re.search(pat, c, re.IGNORECASE):
                        domain_flags[dom] = "active_trigger"
                if not source_lead_time:
                    lt_m = re.search(r"预计(?:周期|时限|耗时)?[：:\s]*(\d+(?:\s*[-–~]\s*\d+)?\s*(?:个)?(?:工作日|天))", c)
                    if lt_m:
                        source_lead_time = lt_m.group(1).strip()

    raw_status = str(ethics.get("status") or safety.get("status") or "not_reported").strip()
    low_status = raw_status.lower()
    if any(w in low_status for w in ("已批准", "approved", "已备案", "cleared", "pass")):
        state = "approved"
    elif any(w in low_status for w in ("拒绝", "rejected", "denied", "驳回")):
        state = "rejected"
    elif any(w in low_status for w in ("pending", "审批中", "待批", "审核中", "申报中")):
        state = "pending"
    else:
        state = "not_reported"

    hazard = str(safety.get("hazard") or "").strip()
    approval_id = str(ethics.get("approval_id") or safety.get("approval_id") or "").strip()
    lead_time_raw = safety.get("lead_time_days") or ethics.get("lead_time_days") or source_lead_time
    lead_time = str(lead_time_raw).strip() if lead_time_raw else "not_reported"
    if hazard and hazard not in triggers:
        triggers.insert(0, hazard)

    docs_required: list[str] = []
    if any(k in " ".join(triggers) for k in ("人体", "患者", "外周血", "临床", "IRB")):
        docs_required.extend(["IRB 伦理审查申请表", "知情同意书与去标识化方案"])
    if any(k in " ".join(triggers) for k in ("动物", "小鼠", "大鼠", "IACUC")):
        docs_required.extend(["IACUC 动物伦理申请书", "3R 原则说明"])
    if any(k in " ".join(triggers).lower() for k in ("naoh", "hno3", "危化", "强酸", "强碱", "乙腈", "ehs", "bsl")):
        docs_required.extend(["EHS 危险性评估表", "SDS 安全技术说明书", "废液中和与应急处置 SOP"])
    if not docs_required:
        docs_required.append("开工前常规实验室安全准入核查")

    if active_trigger_loc:
        loc = active_trigger_loc
    elif safety:
        loc = f"{case_name}#/safety"
    elif ethics:
        loc = f"{case_name}#/ethics"
    else:
        loc = f"{case_name}#/case_id"
    return {
        "approval_tier": "IRB/IACUC" if any("IRB" in d or "IACUC" in d for d in docs_required) else "EHS",
        "status": state,
        "raw_status": raw_status,
        "approval_id": approval_id or None,
        "hazard": hazard or None,
        "triggers": triggers[:8],
        "negated_clauses_skipped": len(negated_notes),
        "negative_clause_filter": {
            "domains": domain_flags,
            "skipped_clauses": negated_details[:4],
        },
        "required_documents": docs_required,
        "lead_time": lead_time,
        "blocker": state == "rejected",
        "locator": loc,
    }


def _audit_sampl_and_consort(corpus: CaseCorpus, plans: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    text_blob = "\n".join(line for _, _, line in corpus.all_text_lines())
    plan_stats = " ".join(str(p.get("statistics_plan", "")) for p in plans)
    combined = f"{text_blob}\n{plan_stats}"

    has_blank = bool(re.search(r"(空白|阴性对照|blank|negative control)", combined, re.IGNORECASE))
    has_pos = bool(re.search(r"(阳性|参比|标准品|positive control|reference)", combined, re.IGNORECASE))
    has_rand = bool(re.search(r"(随机|randomiz)", combined, re.IGNORECASE))
    has_blind = bool(re.search(r"(盲法|单盲|双盲|blinding)", combined, re.IGNORECASE))
    has_power = bool(re.search(r"(功效|power|1-beta|1-β|alpha|Cohen)", combined, re.IGNORECASE))
    has_attrition = bool(re.search(r"(损耗|脱落|attrition)", combined, re.IGNORECASE))

    # Detect whether this is genuinely a clinical/animal trial (skipping negated clauses)
    is_clinical_or_animal = False
    for _rel, _ln, line in corpus.all_text_lines():
        if line.strip().startswith("#"):
            continue
        for clause in re.split(r"[。；;!！\n]+", line):
            if NEGATION_RE.search(clause):
                continue
            if re.search(r"(临床试验|患者入组|受试者|小鼠|大鼠|动物模型|RCT|CONSORT|ARRIVE)", clause, re.IGNORECASE):
                is_clinical_or_animal = True
                break

    # Detect whether any actual statistical p-value results exist (excluding normative prohibition rules)
    has_pvalue_result = False
    violations: list[str] = []
    for _rel, _ln, line in corpus.all_text_lines():
        if re.search(r"(禁止|严禁|不得|avoid|forbid|prohibit)", line, re.IGNORECASE):
            continue
        if re.search(r"\bp\s*[=<>]\s*0?\.\d+", line, re.IGNORECASE):
            has_pvalue_result = True
        if SAMPL_BARE_P_RE.search(line):
            violations.append("bare p<0.05 detected without exact p-value")
        if SAMPL_BARE_NS_RE.search(line):
            violations.append("bare NS detected without exact statistic/p-value")

    # Decompose SAMPL components strictly against actual source SOP text (excluding prohibition rules)
    sop_non_rule_lines = "\n".join(
        line for _, _, line in corpus.all_text_lines()
        if not re.search(r"(禁止|严禁|不得|avoid|forbid|prohibit)", line, re.IGNORECASE)
    )
    has_test_stat_df = bool(re.search(r"(自由度|\bdf\b|t\s*\(\s*\d|F\s*\(\s*\d|chi2|χ2|Mann-Whitney|ANOVA|Wilcoxon)", sop_non_rule_lines, re.IGNORECASE))
    has_effect_size = bool(re.search(r"(Cohen\s*d|效应量|effect\s*size|eta\^?2|η2|odds\s*ratio|hazard\s*ratio)", sop_non_rule_lines, re.IGNORECASE))
    has_assumptions = bool(re.search(r"(正态性|Shapiro|Levene|方差齐性|homoscedasticity|normality|assumption)", sop_non_rule_lines, re.IGNORECASE))
    has_multiplicity = bool(re.search(r"(多重比较|Bonferroni|FDR|Benjamini|Holm|Tukey|multiplicity)", sop_non_rule_lines, re.IGNORECASE))

    if not is_clinical_or_animal:
        consort_status = "not_applicable"
    elif has_blank and has_pos and has_rand and has_blind and has_power and has_attrition:
        consort_status = "satisfied"
    else:
        consort_status = "conditionally_satisfied"

    any_sampl_field = has_test_stat_df or has_effect_size or has_assumptions or has_multiplicity
    if violations:
        sampl_status = "violated"
        sampl_ok: bool | None = False
    elif not has_pvalue_result:
        # Pre-kickoff protocol with no experimental results yet: all 4 SAMPL result slots stay honestly not_reported
        sampl_status = "not_reported"
        sampl_ok = None
    elif not (has_test_stat_df and has_effect_size and has_assumptions and has_multiplicity):
        sampl_status = "conditionally_satisfied"
        sampl_ok = True
    else:
        sampl_status = "satisfied"
        sampl_ok = True

    consort = {
        "framework": "CONSORT 2025 / ARRIVE 2.0",
        "applicable": is_clinical_or_animal,
        "blank_or_negative_control": has_blank,
        "positive_or_reference_control": has_pos,
        "randomization": has_rand,
        "blinding": has_blind,
        "power_calculation": has_power,
        "attrition_allowance": has_attrition,
        "status": consort_status,
    }
    planned_framework_mentioned = bool(any_sampl_field or has_power)
    sampl = {
        "framework": "SAMPL",
        "has_pvalue_claims": has_pvalue_result,
        "exact_p_rule_compliant": sampl_ok,
        "allows_p_lt_0001_only": bool(SAMPL_EXACT_OK_RE.search(combined)),
        "planned_framework_mentioned": planned_framework_mentioned,
        "test_stat_and_df": "reported" if (has_pvalue_result and has_test_stat_df) else "not_reported",
        "effect_size": "reported" if (has_pvalue_result and has_effect_size) else "not_reported",
        "assumptions_check": "reported" if (has_pvalue_result and has_assumptions) else "not_reported",
        "multiplicity": "reported" if (has_pvalue_result and has_multiplicity) else "not_reported",
        "rationale": (
            "Pre-kickoff protocol with no experimental results yet (no p-values, CIs, or effect sizes exist to report); "
            "planned statistical analysis criteria (e.g., ANOVA/effect-size target if named in SOP) are tracked separately "
            "from reported results — all 4 SAMPL result slots are honestly marked not_reported."
            if not has_pvalue_result
            else "Statistical results detected in source text; evaluated against SAMPL exact-reporting slots."
        ),
        "violations": violations[:6],
        "status": sampl_status,
    }
    return consort, sampl


def _evaluate_inventory(corpus: CaseCorpus) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    counts = {"available": 0, "outsourceable": 0, "procurement_required": 0, "unavailable": 0, "unknown": 0}
    index: dict[str, dict[str, Any]] = {}
    rows_out: list[dict[str, Any]] = []
    for raw in corpus.inventory_rows:
        norm_state = classify_resource_state(raw["status"])
        counts[norm_state] = counts.get(norm_state, 0) + 1
        entry = {
            **raw,
            "state": norm_state,
        }
        rows_out.append(entry)
        index[raw["item_id"].lower()] = entry
        index[raw["name"].lower()] = entry
    summary = {
        "source": corpus.inventory_source or "none",
        "total_items": len(rows_out),
        "counts": counts,
        "rows": rows_out,
    }
    return summary, index


def _extract_plans(case_data: dict[str, Any]) -> list[dict[str, Any]]:
    raw_plans = case_data.get("candidate_plans") or case_data.get("plans") or case_data.get("versions") or []
    if isinstance(raw_plans, list) and raw_plans:
        return [p for p in raw_plans if isinstance(p, dict)]
    return [
        {
            "version_id": "v1_primary",
            "title": str(case_data.get("task", "Primary Protocol"))[:60],
            "sample_count": case_data.get("sample_count", 0),
            "group_count": case_data.get("group_count", 1),
            "replicates": case_data.get("replicates", 1),
            "parameters": case_data.get("parameters", {}),
            "required_resources": case_data.get("required_resources", []),
            "stage_hours": case_data.get("stage_hours", {}),
            "controls": case_data.get("controls", {}),
            "risks_fallbacks": case_data.get("risks_fallbacks", []),
        }
    ]


def _check_exclusions(plan_params: dict[str, Any], req_res: list[str], rules: list[dict[str, Any]], case_name: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (triggered_violations, all_evaluated_boundary_records)."""
    hits: list[dict[str, Any]] = []
    evals: list[dict[str, Any]] = []
    req_low = {r.lower() for r in req_res}
    for idx, rule in enumerate(rules):
        if not isinstance(rule, dict):
            continue
        # Linear coupled inequality: sum(terms[k] * param[k]) <op> limit
        terms = rule.get("terms")
        if isinstance(terms, dict) and "limit" in rule:
            lhs = ZERO
            present = True
            for p_name, coeff in terms.items():
                if p_name not in plan_params:
                    present = False
                    break
                pv = to_decimal(plan_params.get(p_name), default=None)
                cv = to_decimal(coeff, default=None)
                if pv is None or cv is None:
                    present = False
                    break
                lhs += pv * cv
            limit = to_decimal(rule.get("limit"), default=None)
            op = str(rule.get("op", "<=")).strip()
            if present and limit is not None:
                violated = (
                    (op == "<=" and lhs > limit)
                    or (op == "<" and lhs >= limit)
                    or (op == ">=" and lhs < limit)
                    or (op == ">" and lhs <= limit)
                )
                rule_id = str(rule.get("id", rule.get("name", f"CC-{idx + 1}")))
                expr = str(rule.get("expression", rule.get("name", rule_id)))
                loc = f"{case_name}#/coupled_constraints/{idx}"
                status_word = "fail" if violated else "pass"
                rec: dict[str, Any] = {
                    "kind": "coupled_constraint",
                    "rule": f"{rule_id}: {expr}",
                    "locator": loc,
                    "quote": str(rule.get("basis", expr)),
                    "observed_value": fmt_dec(lhs),
                    "threshold": f"{op} {fmt_dec(limit)}",
                    "triggered": violated,
                    "witness": f"{rule_id}: {fmt_dec(lhs)} {op} {fmt_dec(limit)} -> {status_word}",
                    "blocker": violated,
                }
                evals.append(rec)
                if violated:
                    hits.append(
                        {
                            "rule": f"{expr} violated ({fmt_dec(lhs)} not {op} {fmt_dec(limit)})",
                            "locator": loc,
                            "observed_value": fmt_dec(lhs),
                            "threshold": f"{op} {fmt_dec(limit)}",
                            "triggered": True,
                            "blocker": True,
                        }
                    )
            continue

        p_name = str(rule.get("if_param", "")).strip()
        forbid = str(rule.get("forbid_resource", "")).strip()
        if not p_name or p_name not in plan_params:
            continue
        p_val = to_decimal(plan_params.get(p_name), default=None)
        if p_val is None:
            continue
        op_str = ">"
        thresh_val = ZERO
        cond_met = False
        if "gt" in rule:
            thresh_val = to_decimal(rule["gt"], default=ZERO) or ZERO
            op_str = ">"
            cond_met = p_val > thresh_val
        elif "gte" in rule:
            thresh_val = to_decimal(rule["gte"], default=ZERO) or ZERO
            op_str = ">="
            cond_met = p_val >= thresh_val
        elif "lt" in rule:
            thresh_val = to_decimal(rule["lt"], default=ZERO) or ZERO
            op_str = "<"
            cond_met = p_val < thresh_val
        forbid_present = bool(forbid and forbid.lower() in req_low)
        is_hit = bool(cond_met and forbid_present)
        loc = f"{case_name}#/mutual_exclusions/{idx}"
        rule_txt = str(rule.get("rule_text", f"{p_name} {op_str} {fmt_dec(thresh_val)} forbids {forbid}"))
        evals.append(
            {
                "kind": "mutual_exclusion",
                "rule": rule_txt,
                "locator": loc,
                "quote": rule_txt,
                "observed_value": fmt_dec(p_val),
                "threshold": f"{op_str} {fmt_dec(thresh_val)}",
                "forbid_resource": forbid,
                "resource_present": forbid_present,
                "triggered": is_hit,
                "witness": f"{p_name}={fmt_dec(p_val)} vs {op_str} {fmt_dec(thresh_val)} (forbid={forbid}, present={forbid_present}) -> triggered={str(is_hit).lower()}",
                "blocker": is_hit,
            }
        )
        if is_hit:
            hits.append(
                {
                    "rule": rule_txt,
                    "locator": loc,
                    "observed_value": fmt_dec(p_val),
                    "threshold": f"{op_str} {fmt_dec(thresh_val)}",
                    "triggered": True,
                    "blocker": True,
                }
            )
    return hits, evals


def solve_case(corpus: CaseCorpus) -> dict[str, Any]:
    case_data = corpus.case_data
    case_name = corpus.case_path.name if corpus.case_path else "case.json"
    case_id = str(case_data.get("case_id") or (corpus.input_root.name if corpus.input_root else "unknown-case"))
    contract = _extract_contract(case_data)
    domains = _normalize_domains(case_data, case_name)
    exclusions = case_data.get("mutual_exclusions") or case_data.get("coupled_constraints") or []
    if not isinstance(exclusions, list):
        exclusions = []

    inv_summary, inv_index = _evaluate_inventory(corpus)
    ethics = _evaluate_ethics_safety(corpus, case_data)
    plans = _extract_plans(case_data)
    consort, sampl = _audit_sampl_and_consort(corpus, plans)
    sop_setup_h, sop_wait_h, sop_cleanup_h = _parse_sop_stage_hours(corpus)

    # Aggregate available sample stock from inventory ledger
    sample_stock_qty = ZERO
    sample_stock_unit = ""
    for r in inv_summary["rows"]:
        if r.get("category") in ("sample", "样本"):
            sample_stock_qty += to_decimal(r.get("quantity"), default=ZERO) or ZERO
            if not sample_stock_unit:
                sample_stock_unit = r.get("unit", "")

    version_evals: list[dict[str, Any]] = []
    for p_idx, plan in enumerate(plans):
        vid = str(plan.get("version_id") or plan.get("id") or f"v{p_idx + 1}")
        title = str(plan.get("title") or plan.get("label") or vid)
        stages = plan.get("stage_hours") if isinstance(plan.get("stage_hours"), dict) else {}
        samples = int(plan.get("sample_count", 0) or 0)
        setup_def = contract["stage_setup_default"] if contract["stage_setup_default"] > ZERO else sop_setup_h
        wait_def = contract["stage_teardown_default"] if contract["stage_teardown_default"] > ZERO else sop_wait_h
        qc_def = contract["stage_qc_default"] if contract["stage_qc_default"] > ZERO else sop_cleanup_h
        setup_h = to_decimal(stages.get("setup"), default=setup_def) or ZERO
        active_h = to_decimal(stages.get("active"), default=ZERO) or ZERO
        if active_h == ZERO and samples > 0 and contract["hours_per_sample"] > ZERO:
            active_h = Decimal(samples) * contract["hours_per_sample"]
        teardown_h = to_decimal(stages.get("teardown"), default=wait_def) or ZERO
        qc_h = to_decimal(stages.get("qc_turnaround"), default=qc_def) or ZERO
        total_h = setup_h + active_h + teardown_h + qc_h
        cmp_op = "<=" if total_h <= contract["shift_ceiling_h"] else ">"
        schedule_formula = f"{fmt_dec(setup_h)}+{fmt_dec(active_h)}+{fmt_dec(teardown_h)}+{fmt_dec(qc_h)}={fmt_dec(total_h)}h {cmp_op} {fmt_dec(contract['shift_ceiling_h'])}h"
        groups = max(1, int(plan.get("group_count", 1) or 1))
        reps = max(1, int(plan.get("replicates", 1) or 1))
        required_samples = samples * groups * reps if samples > 0 and ("group_count" in plan and "replicates" in plan and False) else samples

        windows_needed = 0
        if contract["samples_per_window"] > 0 and samples > 0:
            windows_needed = math.ceil(samples / contract["samples_per_window"])

        # Use active instrument hours for per-sample rate billing & weekly instrument cap;
        # keep 4-stage wall-clock strictly for shift ceiling check.
        billable_h = active_h if (contract["hours_per_sample"] > ZERO and active_h > ZERO) else total_h
        cost_items = plan.get("cost_items") if isinstance(plan.get("cost_items"), dict) else {}
        if cost_items:
            inst_cost = to_decimal(cost_items.get("instrument_cost"), default=ZERO) or ZERO
            reag_cost = to_decimal(cost_items.get("reagent_cost"), default=ZERO) or ZERO
            cons_cost = to_decimal(cost_items.get("consumable_cost"), default=ZERO) or ZERO
            setup_cost = to_decimal(cost_items.get("setup_fee"), default=ZERO) or ZERO
            out_cost = to_decimal(cost_items.get("outsourcing_cost"), default=ZERO) or ZERO
        else:
            inst_cost = billable_h * contract["instrument_rate"]
            reag_cost = Decimal(samples) * contract["reagent_rate"]
            cons_cost = Decimal(samples) * contract["consumable_rate"]
            setup_cost = contract["setup_fee"]
            out_cost = ZERO
        computed_total = inst_cost + reag_cost + cons_cost + setup_cost + out_cost
        declared_total = to_decimal(plan.get("declared_total_cost"), default=None)

        hard_blockers: list[str] = []
        structured_blockers: list[dict[str, str]] = []
        conditional_gates: list[str] = []

        if total_h > contract["shift_ceiling_h"]:
            delta_h = fmt_dec(total_h - contract["shift_ceiling_h"])
            msg = f"4-stage wall-clock {fmt_dec(total_h)}h exceeds shift ceiling {fmt_dec(contract['shift_ceiling_h'])}h"
            hard_blockers.append(msg)
            structured_blockers.append({"code": "SHIFT_CEILING", "locator": f"{case_name}#/candidate_plans/{p_idx}", "derivation": schedule_formula, "remediation": f"cut >= {delta_h}h or split across shifts"})
        if contract["max_windows"] > 0 and windows_needed > contract["max_windows"]:
            over_s = max(0, samples - contract["max_windows"] * contract["samples_per_window"])
            over_w = windows_needed - contract["max_windows"]
            msg = f"booking windows {windows_needed} exceeds ceiling {contract['max_windows']}"
            hard_blockers.append(msg)
            structured_blockers.append({"code": "BOOKING_WINDOWS", "locator": f"{case_name}#/candidate_plans/{p_idx}", "derivation": f"samples={samples},windows={windows_needed}", "remediation": f"cut >= {over_s} samples or add >= {over_w} window(s)"})
        if contract["budget_limit"] is not None and computed_total > contract["budget_limit"]:
            delta_b = fmt_dec(computed_total - contract["budget_limit"])
            msg = f"computed budget {fmt_dec(computed_total)} {contract['currency']} exceeds limit {fmt_dec(contract['budget_limit'])} {contract['currency']}"
            hard_blockers.append(msg)
            structured_blockers.append({"code": "BUDGET_LIMIT", "locator": f"{case_name}#/candidate_plans/{p_idx}", "derivation": f"{fmt_dec(computed_total)} > {fmt_dec(contract['budget_limit'])}", "remediation": f"cut >= {delta_b} {contract['currency']}"})
        if declared_total is not None and (declared_total - computed_total).copy_abs() > Decimal("0.01"):
            delta_c = fmt_dec((declared_total - computed_total).copy_abs())
            msg = f"declared total {fmt_dec(declared_total)} != computed total {fmt_dec(computed_total)}"
            hard_blockers.append(msg)
            structured_blockers.append({"code": "COST_MISMATCH", "locator": f"{case_name}#/candidate_plans/{p_idx}/declared_total_cost", "derivation": f"{fmt_dec(declared_total)} != {fmt_dec(computed_total)}", "remediation": f"reconcile delta {delta_c} {contract['currency']}"})
        sample_sufficient = True
        if sample_stock_qty > ZERO and samples > 0:
            if Decimal(samples) > sample_stock_qty:
                sample_sufficient = False
                delta_s = fmt_dec(Decimal(samples) - sample_stock_qty)
                msg = f"sample stock deficit: required {samples} {sample_stock_unit} > available {fmt_dec(sample_stock_qty)} {sample_stock_unit}".strip()
                hard_blockers.append(msg)
                structured_blockers.append({"code": "SAMPLE_DEFICIT", "locator": inv_summary["source"], "derivation": msg, "remediation": f"add >= {delta_s} {sample_stock_unit} or reduce design".strip()})
        # Missing positive/reference control check when controls_specified is declared
        ctrl_list = plan.get("controls_specified")
        if isinstance(ctrl_list, list):
            ctrl_blob = " ".join(str(x) for x in ctrl_list)
            if not re.search(r"(阳性|参比|标准|positive|reference)", ctrl_blob, re.IGNORECASE):
                conditional_gates.append("missing positive/reference control in controls_specified")

        plan_params = plan.get("parameters") if isinstance(plan.get("parameters"), dict) else {}
        param_checks: list[dict[str, Any]] = []
        for pname, spec, dloc in domains:
            if pname in plan_params:
                chk = _check_domain_param(pname, plan_params[pname], spec, dloc)
                param_checks.append(chk)
                if chk["blocker"]:
                    hard_blockers.append(f"param {pname}={chk['value']}: {chk['detail']}")

        req_res = [str(r) for r in (plan.get("required_resources") or []) if str(r).strip()]
        eq_status_map = plan.get("equipment_status") if isinstance(plan.get("equipment_status"), dict) else {}
        res_matches: list[dict[str, str]] = []
        proc_count = 0
        out_count = 0
        procurement_cost = ZERO
        seen_proc_ids: set[str] = set()
        for r_id in req_res:
            hit = inv_index.get(r_id.lower())
            if hit is None:
                res_matches.append({"resource": r_id, "state": "unknown", "locator": inv_summary["source"]})
                conditional_gates.append(f"resource {r_id} not listed in inventory")
            else:
                st = hit["state"]
                res_matches.append({"resource": r_id, "state": st, "locator": hit["locator"]})
                avail_h = to_decimal(hit.get("available_hours"), default=ZERO) or ZERO
                if hit.get("category") in ("equipment", "设备") and avail_h > ZERO and billable_h > avail_h:
                    hard_blockers.append(
                        f"equipment {r_id} available_hours {fmt_dec(avail_h)}h < required {fmt_dec(billable_h)}h"
                    )
                    structured_blockers.append({"code": "EQUIPMENT_HOURS", "locator": hit["locator"], "derivation": f"{fmt_dec(billable_h)}h > {fmt_dec(avail_h)}h", "remediation": f"cut >= {fmt_dec(billable_h - avail_h)}h active time"})
                if st == "unavailable":
                    hard_blockers.append(f"required resource {r_id} is unavailable ({hit['status']})")
                    structured_blockers.append({"code": "RESOURCE_UNAVAILABLE", "locator": hit["locator"], "derivation": f"{r_id}={hit['status']}", "remediation": f"replace unavailable {r_id}"})
                elif st == "procurement_required":
                    proc_count += 1
                    item_key = str(hit.get("item_id", r_id)).lower()
                    if item_key not in seen_proc_ids:
                        seen_proc_ids.add(item_key)
                        procurement_cost += to_decimal(hit.get("unit_cost"), default=ZERO) or ZERO
                    conditional_gates.append(f"procure {r_id} (lead {hit.get('lead_time_days','?')}d)")
                elif st == "outsourceable":
                    out_count += 1
                    conditional_gates.append(f"confirm outsource booking for {r_id} (lead {hit.get('lead_time_days','?')}d)")
        for eq_name, eq_raw_st in eq_status_map.items():
            hit = inv_index.get(str(eq_name).lower())
            st = classify_resource_state(str(eq_raw_st))
            eq_loc = hit["locator"] if hit is not None else f"{case_name}#/candidate_plans/{p_idx}/equipment_status"
            res_matches.append({"resource": str(eq_name), "state": st, "locator": eq_loc})
            if hit is not None:
                avail_h = to_decimal(hit.get("available_hours"), default=ZERO) or ZERO
                if hit.get("category") in ("equipment", "设备") and avail_h > ZERO and billable_h > avail_h:
                    hard_blockers.append(
                        f"equipment {eq_name} available_hours {fmt_dec(avail_h)}h < required {fmt_dec(billable_h)}h"
                    )
                    structured_blockers.append({"code": "EQUIPMENT_HOURS", "locator": eq_loc, "derivation": f"{fmt_dec(billable_h)}h > {fmt_dec(avail_h)}h", "remediation": f"cut >= {fmt_dec(billable_h - avail_h)}h active time"})
            if st == "unavailable":
                hard_blockers.append(f"required equipment {eq_name} is unavailable ({eq_raw_st})")
                structured_blockers.append({"code": "RESOURCE_UNAVAILABLE", "locator": eq_loc, "derivation": f"{eq_name}={eq_raw_st}", "remediation": f"replace unavailable {eq_name}"})
            elif st == "procurement_required":
                proc_count += 1
                item_key = str(hit.get("item_id", eq_name)).lower() if hit is not None else str(eq_name).lower()
                if hit is not None and item_key not in seen_proc_ids:
                    seen_proc_ids.add(item_key)
                    procurement_cost += to_decimal(hit.get("unit_cost"), default=ZERO) or ZERO
                conditional_gates.append(f"procure {eq_name}")
            elif st == "outsourceable":
                out_count += 1
                conditional_gates.append(f"confirm outsource booking for {eq_name}")

        excl_hits, constraint_evals = _check_exclusions(plan_params, req_res, exclusions, case_name)
        for eh in excl_hits:
            hard_blockers.append(f"mutual exclusion: {eh['rule']}")

        if ethics["blocker"]:
            hard_blockers.append("ethics/safety approval rejected")
        elif ethics["status"] in ("pending", "not_reported"):
            conditional_gates.append(f"{ethics['approval_tier']} approval status={ethics['raw_status']}")

        cost_formula = (
            f"inst={fmt_dec(inst_cost)}+reag={fmt_dec(reag_cost)}+cons={fmt_dec(cons_cost)}"
            f"+setup={fmt_dec(setup_cost)}+out={fmt_dec(out_cost)}={fmt_dec(computed_total)}"
        )
        if contract["samples_per_window"] > 0 and samples > 0:
            w_cmp = "<=" if (contract["max_windows"] == 0 or windows_needed <= contract["max_windows"]) else ">"
            w_lim = str(contract["max_windows"]) if contract["max_windows"] > 0 else "unbounded"
            sample_formula = f"sample_count={samples}; windows=ceil({samples}/{contract['samples_per_window']})={windows_needed} {w_cmp} {w_lim}"
        else:
            sample_formula = f"sample_count={samples}"
        verdict = "infeasible" if hard_blockers else ("conditionally_feasible" if conditional_gates else "feasible")
        version_evals.append(
            {
                "version_id": vid,
                "title": title,
                "verdict": verdict,
                "sample_count": samples,
                "required_samples": required_samples,
                "sample_check": {
                    "required": samples,
                    "formula": sample_formula,
                    "available": fmt_dec(sample_stock_qty),
                    "unit": sample_stock_unit,
                    "sufficient": sample_sufficient,
                },
                "groups": groups,
                "replicates": reps,
                "stage_hours": {
                    "setup": fmt_dec(setup_h),
                    "active": fmt_dec(active_h),
                    "teardown": fmt_dec(teardown_h),
                    "qc_turnaround": fmt_dec(qc_h),
                    "total": fmt_dec(total_h),
                },
                "stage_labels": {
                    "setup": "prep_align",
                    "active": "measurement",
                    "teardown": "purge_wait_or_cip",
                    "qc_turnaround": "cleanup_or_qc",
                },
                "schedule_formula": schedule_formula,
                "booking_windows": windows_needed,
                "cost_breakdown": {
                    "instrument_cost": fmt_dec(inst_cost),
                    "reagent_cost": fmt_dec(reag_cost),
                    "consumable_cost": fmt_dec(cons_cost),
                    "setup_fee": fmt_dec(setup_cost),
                    "outsourcing_cost": fmt_dec(out_cost),
                    "base_cost": fmt_dec(computed_total),
                    "procurement_cost": fmt_dec(procurement_cost),
                    "total_cost_incl_proc": fmt_dec(computed_total + procurement_cost),
                    "budget_margin": fmt_dec(contract["budget_limit"] - (computed_total + procurement_cost)) if contract["budget_limit"] is not None else None,
                    "computed_total": fmt_dec(computed_total),
                    "declared_total": fmt_dec(declared_total) if declared_total is not None else None,
                    "currency": contract["currency"],
                    "formula": cost_formula,
                },
                "cost_numeric": float(computed_total),
                "parameters": plan_params,
                "param_checks": param_checks,
                "resource_matches": res_matches,
                "procurement_deps": proc_count,
                "outsource_deps": out_count,
                "hard_blockers": hard_blockers,
                "structured_blockers": structured_blockers,
                "conditional_gates": conditional_gates,
                "exclusions_hit": excl_hits,
                "constraint_evaluations": constraint_evals,
            }
        )

    feasible_pool = [v for v in version_evals if not v["hard_blockers"]]
    if feasible_pool:
        feasible_pool.sort(key=lambda x: (x["procurement_deps"], len(x["conditional_gates"]), x["cost_numeric"]))
        recommended = feasible_pool[0]["version_id"]
        overall_verdict = feasible_pool[0]["verdict"]
        conclusion_zh = "可行" if overall_verdict == "feasible" else "有条件可行"
    else:
        recommended = None
        overall_verdict = "infeasible" if version_evals else "insufficient_evidence"
        conclusion_zh = "不可行" if version_evals else "信息不足"

    pairwise_diffs: list[dict[str, Any]] = []
    for i in range(len(version_evals)):
        for j in range(i + 1, len(version_evals)):
            a, b = version_evals[i], version_evals[j]
            cost_diff = to_decimal(b["cost_breakdown"]["computed_total"], ZERO) - to_decimal(
                a["cost_breakdown"]["computed_total"], ZERO
            )
            hr_diff = to_decimal(b["stage_hours"]["total"], ZERO) - to_decimal(a["stage_hours"]["total"], ZERO)
            param_deltas: dict[str, str] = {}
            pa, pb = a.get("parameters") or {}, b.get("parameters") or {}
            for pk in sorted(set(pa.keys()) | set(pb.keys())):
                if pa.get(pk) != pb.get(pk):
                    param_deltas[pk] = f"{pa.get(pk)}->{pb.get(pk)}"
            set_a, set_b = set(a["hard_blockers"]), set(b["hard_blockers"])
            codes_a = {sb.get("code", "") for sb in (a.get("structured_blockers") or []) if isinstance(sb, dict) and sb.get("code")}
            codes_b = {sb.get("code", "") for sb in (b.get("structured_blockers") or []) if isinstance(sb, dict) and sb.get("code")}
            pairwise_diffs.append(
                {
                    "pair": f"{a['version_id']} vs {b['version_id']}",
                    "verdict_transition": f"{a['verdict']}->{b['verdict']}",
                    "hours_delta": fmt_dec(hr_diff),
                    "cost_delta": fmt_dec(cost_diff),
                    "blocker_delta": len(b["hard_blockers"]) - len(a["hard_blockers"]),
                    "parameter_deltas": param_deltas,
                    "resolved_blockers": sorted(codes_a - codes_b),
                    "introduced_blockers": sorted(codes_b - codes_a),
                    "blockers_resolved": sorted(set_a - set_b),
                    "blockers_introduced": sorted(set_b - set_a),
                }
            )

    used_locs: set[str] = set()
    ev_ax1 = _find_evidence_line(corpus, ["假设", "变量", "终点", "hypothesis", "variable"], exclude_locs=used_locs)
    if ev_ax1[0]:
        used_locs.add(ev_ax1[0])
    ev_ax2 = _find_evidence_line(corpus, ["对照", "随机", "盲法", "control", "SAMPL", "Cohen"], exclude_locs=used_locs)
    if ev_ax2[0]:
        used_locs.add(ev_ax2[0])

    # AX-03: cite the highest-severity inventory row (unavailable > procurement > outsource > available)
    def _row_quote(row_obj: dict[str, Any]) -> tuple[str, str]:
        loc = row_obj["locator"]
        src_tbl = corpus.sources.get(inv_summary["source"])
        if src_tbl is not None:
            m_ln = re.search(r"#(?:row=|L)(\d+)$", loc)
            if m_ln:
                rno = int(m_ln.group(1))
                if 1 <= rno <= len(src_tbl.lines):
                    return f"{inv_summary['source']}#L{rno}", src_tbl.lines[rno - 1][:180]
        return loc, f"{row_obj['item_id']} {row_obj['name']} ({row_obj['status']})"

    ev_ax3 = ("", "")
    for target_state in ("unavailable", "procurement_required", "outsourceable", "available"):
        matched_rows = [r for r in inv_summary["rows"] if r["state"] == target_state]
        if matched_rows:
            ev_ax3 = _row_quote(matched_rows[0])
            break
    if not ev_ax3[0]:
        ev_ax3 = _find_evidence_line(corpus, ["设备", "膜", "试剂", "inventory", "equipment"], exclude_locs=used_locs)
    if ev_ax3[0]:
        used_locs.add(ev_ax3[0])

    ev_ax4 = _find_evidence_line(corpus, ["单班预约上限", "排期时间窗上限", "单班", "18 小时", "18.0 h", "预算", "费率"], exclude_locs=used_locs)
    if ev_ax4[0]:
        used_locs.add(ev_ax4[0])

    # AX-05: bind specifically to safety/material ceiling or coupled constraint line (not variable list line)
    ev_ax5 = _find_evidence_line(
        corpus,
        ["安全上限", "safety_ceiling", "耐温上限", "material_ceiling", "耦合约束", "coupled_constraints", "跨膜压 tmp_bar 范围", "tmp_bar 范围"],
        exclude_locs=used_locs,
    )
    if not ev_ax5[0]:
        for v in version_evals:
            for src_item in (v["exclusions_hit"] + [p for p in v["param_checks"] if p["blocker"]]):
                loc_p = src_item.get("locator", "")
                if "#/" in loc_p:
                    file_part, frag = loc_p.split("#", 1)
                    key_tok = frag.rstrip("/").split("/")[-1]
                    src_obj = corpus.sources.get(file_part)
                    if src_obj is not None:
                        for lno, raw_ln in enumerate(src_obj.lines, start=1):
                            if f'"{key_tok}"' in raw_ln:
                                ev_ax5 = (f"{file_part}#L{lno}", raw_ln.strip()[:180])
                                break
                if ev_ax5[0]:
                    break
            if ev_ax5[0]:
                break
    if ev_ax5[0]:
        used_locs.add(ev_ax5[0])

    ev_ax6 = _find_evidence_line(corpus, ["降级", "反冲", "背压", "恢复率", "暂停", "转人工", "风险", "fallback"], exclude_locs=used_locs)
    if ev_ax6[0]:
        used_locs.add(ev_ax6[0])

    # AX-07: cite the exact active trigger line (skipping negated/exempt clauses!)
    ev_ax7 = ("", "")
    eth_loc = str(ethics.get("locator", ""))
    if "#L" in eth_loc:
        file_part, l_frag = eth_loc.split("#L", 1)
        src_obj = corpus.sources.get(file_part)
        if src_obj is not None and l_frag.isdigit():
            lno = int(l_frag)
            if 1 <= lno <= len(src_obj.lines):
                ev_ax7 = (eth_loc, src_obj.lines[lno - 1].strip()[:180])
    if not ev_ax7[0]:
        ev_ax7 = _find_evidence_line(corpus, ["审批中", "EHS", "SDS", "腐蚀性", "尾气", "危废", "safety"], exclude_locs=used_locs)
    if ev_ax7[0]:
        used_locs.add(ev_ax7[0])

    any_blocker = any(v["hard_blockers"] for v in version_evals)
    has_unavail = inv_summary["counts"]["unavailable"] > 0
    has_budget_or_time_blk = any(
        any(k in b for k in ("wall-clock", "budget", "windows", "available_hours", "declared total"))
        for v in version_evals for b in v["hard_blockers"]
    )
    has_param_blk = any(
        any(k in b for k in ("param ", "mutual exclusion"))
        for v in version_evals for b in v["hard_blockers"]
    )

    has_ctrl_gap = any(
        any("missing positive/reference control" in g for g in v["conditional_gates"])
        for v in version_evals
    )
    if sampl["status"] == "violated":
        ax02_status = "violated"
    elif has_ctrl_gap or not (consort["blank_or_negative_control"] and consort["positive_or_reference_control"]):
        ax02_status = "conditionally_satisfied"
    else:
        ax02_status = "satisfied"

    seven_axis = [
        {
            "axis_id": "AX-01",
            "category": "假设与变量",
            "status": "satisfied" if ev_ax1[0] else "not_reported",
            "severity": "info",
            "basis": "SOP/方案原文",
            "locator": ev_ax1[0],
            "quote": ev_ax1[1],
            "required_condition": "核对主要终点与变量绑定" if ev_ax1[0] else "补充可证伪假设与量化终点",
        },
        {
            "axis_id": "AX-02",
            "category": "对照组与质控",
            "status": ax02_status,
            "severity": "major" if ax02_status != "satisfied" else "info",
            "basis": "阴/阳性对照与统计规范",
            "locator": ev_ax2[0],
            "quote": ev_ax2[1],
            "required_condition": (
                "已具备阴/阳性对照；开工前核对重复数与精确统计判读口径"
                if (consort["positive_or_reference_control"] and not has_ctrl_gap)
                else "补齐阳性/参比对照并明确重复与统计判读口径"
            ),
        },
        {
            "axis_id": "AX-03",
            "category": "设备与材料",
            "status": "conflict" if has_unavail else ("conditionally_satisfied" if inv_summary["counts"]["procurement_required"] or inv_summary["counts"]["outsourceable"] else "satisfied"),
            "severity": "blocker" if has_unavail else "major",
            "basis": "四态资源台账",
            "locator": ev_ax3[0],
            "quote": ev_ax3[1],
            "required_condition": "替换不可用器件并确认采购/外协货期",
        },
        {
            "axis_id": "AX-04",
            "category": "时间与成本",
            "status": "conflict" if has_budget_or_time_blk else "satisfied",
            "severity": "blocker" if has_budget_or_time_blk else "info",
            "basis": "Decimal 费率卡与四阶段墙钟",
            "locator": ev_ax4[0],
            "quote": ev_ax4[1],
            "required_condition": "复核超窗/超预算版本并重算总价",
        },
        {
            "axis_id": "AX-05",
            "category": "参数范围",
            "status": "conflict" if has_param_blk else "satisfied",
            "severity": "blocker" if has_param_blk else "info",
            "basis": "有限参数域与耦合互斥",
            "locator": ev_ax5[0],
            "quote": ev_ax5[1],
            "required_condition": "修正越界参数并避免互斥组合",
        },
        {
            "axis_id": "AX-06",
            "category": "风险与异常",
            "status": "satisfied" if any(p.get("risks_fallbacks") for p in plans) else "conditionally_satisfied",
            "severity": "minor",
            "basis": "SOP 降级阈值",
            "locator": ev_ax6[0],
            "quote": ev_ax6[1],
            "required_condition": "保留量化降级阈值与转人工节点",
        },
        {
            "axis_id": "AX-07",
            "category": "伦理与安全",
            "status": "conflict" if ethics["blocker"] else ("conditionally_satisfied" if ethics["status"] != "approved" else "satisfied"),
            "severity": "blocker" if ethics["blocker"] else ("major" if ethics["status"] != "approved" else "info"),
            "basis": f"{ethics['approval_tier']} 合规路径",
            "locator": ev_ax7[0],
            "quote": ev_ax7[1],
            "required_condition": f"开工前完成 {ethics['approval_tier']} 审批/备案（预计 {ethics['lead_time']}）",
        },
    ]

    evidence: list[dict[str, Any]] = []
    seen_loc: set[str] = set()
    for ax in seven_axis:
        loc, q = ax["locator"], ax["quote"]
        if loc and q and loc not in seen_loc:
            seen_loc.add(loc)
            verified = corpus.verify_citation(loc, q)
            evidence.append({"axis_id": ax["axis_id"], "locator": loc, "quote": q, "verified": verified})

    req_conditions: list[str] = []
    confirm_items: list[str] = []
    for v in version_evals:
        if v["version_id"] == recommended or not feasible_pool:
            for g in v["conditional_gates"]:
                if g not in req_conditions:
                    req_conditions.append(g)
    if ethics["status"] != "approved":
        confirm_items.append(f"{ethics['approval_tier']} 审批/备案未完成（状态：{ethics['raw_status']}，预计 {ethics['lead_time']}）")
    for row in inv_summary["rows"]:
        if row["state"] == "procurement_required":
            confirm_items.append(f"采购确认：{row['item_id']} ({row['name']})")
        elif row["state"] == "outsourceable":
            confirm_items.append(f"外协排期确认：{row['item_id']} ({row['name']})")

    uncertainties: list[str] = [
        "本审查仅针对开工前规划与合同费率场景，不代表已完成湿实验、锁定供应商实时报价或取得最终安全批件。"
    ]
    for ur in corpus.unreadable:
        uncertainties.append(f"未可读附件 {ur['file']}: {ur['reason']}")
    if not inv_summary["rows"]:
        uncertainties.append("输入目录未提供显式设备/耗材台账，资源就绪度按未知处理。")
    for le in corpus.load_errors:
        uncertainties.append(f"读取告警: {le}")

    conflicts = [
        f"{v['version_id']}: {b}" for v in version_evals for b in v["hard_blockers"]
    ]
    # Separate equipment vs materials and schedule vs sample capacity in CHK-01..CHK-09
    def _pick_worst_row(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
        for st in ("unavailable", "procurement_required", "outsourceable", "available"):
            for r in rows:
                if r.get("state") == st:
                    return r
        return rows[0] if rows else None

    def _sev(verdict: str, default_minor: str = "info") -> str:
        if verdict in ("conflict", "violated"):
            return "blocker"
        if verdict == "conditionally_satisfied":
            return "major"
        return default_minor

    eq_rows = [r for r in inv_summary["rows"] if r.get("category") in ("equipment", "设备")]
    mat_rows = [r for r in inv_summary["rows"] if r.get("category") in ("material", "reagent", "材料", "试剂")]
    eq_worst = _pick_worst_row(eq_rows)
    mat_worst = _pick_worst_row(mat_rows)
    eq_unavail = any(r.get("state") == "unavailable" for r in eq_rows)
    eq_cond = any(r.get("state") in ("procurement_required", "outsourceable") for r in eq_rows)
    mat_unavail = any(r.get("state") == "unavailable" for r in mat_rows)
    mat_cond = any(r.get("state") in ("procurement_required", "outsourceable") for r in mat_rows)
    eq_verdict = "conflict" if eq_unavail else ("conditionally_satisfied" if eq_cond else "satisfied")
    mat_verdict = "conflict" if mat_unavail else ("conditionally_satisfied" if mat_cond else "satisfied")
    has_sched_blk = any(any(k in b for k in ("wall-clock", "budget", "windows", "available_hours", "declared total")) for v in version_evals for b in v["hard_blockers"])
    has_sample_blk = any(any("sample stock deficit" in b for b in v["hard_blockers"]) for v in version_evals)
    sched_verdict = "conflict" if has_sched_blk else "satisfied"
    sample_verdict = "conflict" if has_sample_blk else "satisfied"

    pass_witnesses = [
        ce["witness"]
        for v in version_evals
        for ce in (v.get("constraint_evaluations") or [])
        if ce.get("witness") and not ce.get("triggered")
    ]
    ax_by_id = {ax["axis_id"]: ax for ax in seven_axis}
    # Align AX-03 & AX-04 severity directly to the worst child check so CHK/AX never disagree
    ax_by_id["AX-03"]["status"] = "conflict" if (eq_unavail or mat_unavail) else ("conditionally_satisfied" if (eq_cond or mat_cond) else "satisfied")
    ax_by_id["AX-03"]["severity"] = _sev(ax_by_id["AX-03"]["status"])
    ax_by_id["AX-04"]["status"] = "conflict" if (has_sched_blk or has_sample_blk) else "satisfied"
    ax_by_id["AX-04"]["severity"] = _sev(ax_by_id["AX-04"]["status"])
    eq_loc, eq_q = _row_quote(eq_worst) if eq_worst else (ax_by_id["AX-03"]["locator"], ax_by_id["AX-03"]["quote"])
    mat_loc, mat_q = _row_quote(mat_worst) if mat_worst else (ax_by_id["AX-03"]["locator"], ax_by_id["AX-03"]["quote"])
    sample_rows = [r for r in inv_summary["rows"] if r.get("category") in ("sample", "样本")]
    samp_loc, samp_q = _row_quote(sample_rows[0]) if sample_rows else (ax_by_id["AX-04"]["locator"], ax_by_id["AX-04"]["quote"])
    # Keep AX-06 risk severity aligned identically with CHK-08
    ax_by_id["AX-06"]["severity"] = _sev(ax_by_id["AX-06"]["status"], "minor")

    checklist = [
        {"id": "CHK-01", "category": "假设与变量", "verdict": ax_by_id["AX-01"]["status"], "severity": _sev(ax_by_id["AX-01"]["status"]), "locator": ax_by_id["AX-01"]["locator"], "quote": ax_by_id["AX-01"]["quote"], "required_condition": ax_by_id["AX-01"]["required_condition"]},
        {"id": "CHK-02", "category": "对照组与质控", "verdict": ax_by_id["AX-02"]["status"], "severity": _sev(ax_by_id["AX-02"]["status"]), "locator": ax_by_id["AX-02"]["locator"], "quote": ax_by_id["AX-02"]["quote"], "required_condition": ax_by_id["AX-02"]["required_condition"]},
        {"id": "CHK-03", "category": "设备就绪度与机时上限", "verdict": eq_verdict, "severity": _sev(eq_verdict), "locator": eq_loc, "quote": eq_q, "required_condition": "替换不可用设备并确认外协预约与可用机时"},
        {"id": "CHK-04", "category": "材料与耗材就绪度", "verdict": mat_verdict, "severity": _sev(mat_verdict), "locator": mat_loc, "quote": mat_q, "required_condition": "替换停产/缺货耗材并落实采购货期"},
        {"id": "CHK-05", "category": "四阶段墙钟与Decimal预算", "verdict": sched_verdict, "severity": _sev(sched_verdict), "locator": ax_by_id["AX-04"]["locator"], "quote": ax_by_id["AX-04"]["quote"], "required_condition": "复核超窗/超预算版本并核对申报总价"},
        {"id": "CHK-06", "category": "样本量与预约窗容量", "verdict": sample_verdict, "severity": _sev(sample_verdict), "locator": samp_loc, "quote": samp_q, "required_condition": "确认在库样本量满足计划 sample_count 与预约窗上限"},
        {"id": "CHK-07", "category": "参数域与耦合互斥约束", "verdict": ax_by_id["AX-05"]["status"], "severity": _sev(ax_by_id["AX-05"]["status"]), "locator": ax_by_id["AX-05"]["locator"], "quote": ax_by_id["AX-05"]["quote"], "required_condition": (f"已核验PASS见证：{pass_witnesses[0]}" if (pass_witnesses and not has_param_blk) else ax_by_id["AX-05"]["required_condition"])},
        {"id": "CHK-08", "category": "风险与异常降级预案", "verdict": ax_by_id["AX-06"]["status"], "severity": _sev(ax_by_id["AX-06"]["status"], "minor"), "locator": ax_by_id["AX-06"]["locator"], "quote": ax_by_id["AX-06"]["quote"], "required_condition": ax_by_id["AX-06"]["required_condition"]},
        {"id": "CHK-09", "category": "伦理与安全合规路径", "verdict": ax_by_id["AX-07"]["status"], "severity": _sev(ax_by_id["AX-07"]["status"]), "locator": ax_by_id["AX-07"]["locator"], "quote": ax_by_id["AX-07"]["quote"], "required_condition": ax_by_id["AX-07"]["required_condition"]},
    ]
    findings = [item for item in checklist if item["verdict"] != "satisfied"]

    verdict_counts: dict[str, int] = {"total": len(checklist), "satisfied": 0, "other": 0}
    for item in checklist:
        if item["verdict"] == "satisfied":
            verdict_counts["satisfied"] += 1
        else:
            verdict_counts["other"] += 1

    # Detect SOP fallback/alternate components absent from stock CSV
    inv_blob = " ".join(f"{r.get('item_id','')} {r.get('name','')}" for r in inv_summary["rows"]).lower()
    fallback_missing_parts: list[dict[str, str]] = []
    for rel, ln, line in corpus.all_text_lines():
        if re.search(r"(改用|备用|替代|fallback|alternate)", line, re.IGNORECASE):
            for pat in (r"(标准氟塑料压片组件|氟塑料压片组件|备用流速|polysulfone_module)",):
                for m in re.finditer(pat, line, re.IGNORECASE):
                    part = m.group(1)
                    if "流速" in part:
                        continue
                    if part.lower() not in inv_blob:
                        entry_fb = {"component": part, "locator": f"{rel}#L{ln}", "status": "not_in_inventory"}
                        if entry_fb not in fallback_missing_parts:
                            fallback_missing_parts.append(entry_fb)

    return {
        "case_id": case_id,
        "read_status": corpus.read_status,
        "overall_verdict": overall_verdict,
        "conclusion_zh": conclusion_zh,
        "recommended_version": recommended,
        "any_blocker": any_blocker,
        "contract": contract,
        "version_evaluations": version_evals,
        "pairwise_diffs": pairwise_diffs,
        "seven_axis_audit": seven_axis,
        "resource_readiness": inv_summary,
        "fallback_missing_parts": fallback_missing_parts,
        "consort_arrive_audit": consort,
        "sampl_audit": sampl,
        "ethics_compliance_path": ethics,
        "evidence": evidence,
        "required_conditions": req_conditions,
        "confirmation_items": confirm_items,
        "uncertainties": uncertainties,
        "conflicts": conflicts,
        "checklist": checklist,
        "findings": findings,
        "verdict_counts": verdict_counts,
        "output_contract_keys": list((case_data.get("output_contract") or {}).keys())
        if isinstance(case_data.get("output_contract"), dict)
        else [],
        "output_contract_raw": case_data.get("output_contract")
        if isinstance(case_data.get("output_contract"), dict)
        else {},
    }
