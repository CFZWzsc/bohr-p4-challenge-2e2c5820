"""Deterministic Decimal solver using `@classmethod`/`@staticmethod` methods and `yield` generator streams."""
from __future__ import annotations

import json
import math
import re
import sys
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Iterator, Mapping, Sequence

from .domain_schema import (
    DiscreteAxis,
    LoadedWorkspace,
    PlanRuling,
    PricingTerms,
    ReadinessTier,
    StockItem,
    as_decimal,
    as_json_number,
    classify_readiness,
    classify_resource_kind,
    convert_quantity,
    format_decimal,
    normalize_param_token,
    squish_text,
)
from .intake_parser import SpanRegistry, walk_json_pointers

sys.dont_write_bytecode = True

_GRID_EPS = Decimal("0.000000001")
_COST_EPS = Decimal("0.05")


@dataclass(slots=True, frozen=True)
class LedgerEngine:
    """Stateless Decimal solver for 5-state stock, rate cards, discrete axes, and candidate versions."""

    @staticmethod
    def pick_dec(bag: Mapping[str, Any], aliases: Sequence[str]) -> Decimal | None:
        if not isinstance(bag, Mapping):
            return None
        low_map = {str(k).strip().lower(): v for k, v in bag.items() if v is not None}
        return next(
            (d for k in aliases if (raw := low_map.get(k.lower())) is not None and (d := as_decimal(raw)) is not None),
            None,
        )

    @staticmethod
    def lookup_col(headers: Sequence[str], row: Sequence[str], patterns: Sequence[str]) -> str:
        norm_h = tuple(squish_text(h).lower() for h in headers)
        return next(
            (
                row[idx].strip()
                for pat in patterns
                for idx, h in enumerate(norm_h)
                if idx < len(row) and (h == (pl := pat.lower()) or pl in h)
            ),
            "",
        )

    @classmethod
    def iter_stock_items(cls, workspace: LoadedWorkspace, registry: SpanRegistry) -> Iterator[StockItem]:
        seen: set[str] = set()
        for sheet in workspace.sheets:
            if sheet.role_kind != "table":
                continue
            grids = tuple(sheet.named_sheets.values()) if sheet.named_sheets else (sheet.table_rows,)
            for grid in grids:
                if len(grid) < 2:
                    continue
                hdr = grid[0]
                for r_pos, row in enumerate(grid[1:], start=2):
                    if not any(c.strip() for c in row):
                        continue
                    title = cls.lookup_col(hdr, row, ("name", "item", "resource", "名称", "设备", "材料", "资源")) or row[0].strip()
                    if not title or title.lower() in seen:
                        continue
                    seen.add(title.lower())
                    raw_ln = sheet.lines[r_pos - 1] if (r_pos - 1) < len(sheet.lines) else ",".join(row)
                    loc = f"{sheet.rel_path}#row={r_pos}"
                    pin = registry.register(loc, raw_ln, source=sheet.rel_path, tag="table_row")
                    yield StockItem(
                        name=title,
                        category=classify_resource_kind(cls.lookup_col(hdr, row, ("category", "type", "类别", "类型")), title),
                        model=cls.lookup_col(hdr, row, ("model", "spec", "规格", "型号")),
                        status=classify_readiness(cls.lookup_col(hdr, row, ("status", "state", "availability", "状态", "可用性"))).value,
                        quantity=as_decimal(cls.lookup_col(hdr, row, ("quantity", "qty", "stock", "数量", "库存"))),
                        unit=cls.lookup_col(hdr, row, ("unit", "单位")),
                        available_hours=as_decimal(cls.lookup_col(hdr, row, ("available_hours", "max_hours", "可用机时", "机时"))),
                        hourly_rate=as_decimal(cls.lookup_col(hdr, row, ("hourly_rate", "rate_per_hour", "机时费", "费率"))),
                        unit_price=as_decimal(cls.lookup_col(hdr, row, ("unit_price", "price", "cost", "单价"))),
                        lead_time_days=as_decimal(cls.lookup_col(hdr, row, ("lead_time_days", "lead_days", "货期", "提前期"))),
                        note=cls.lookup_col(hdr, row, ("note", "notes", "remark", "备注")),
                        locator=loc,
                        quote=pin.quote,
                        pin_id=pin.pin_id,
                    )

        cp = workspace.case_payload
        for sec_k in ("resources", "inventory", "equipment", "materials"):
            for idx, rec in enumerate(cp.get(sec_k) or () if isinstance(cp.get(sec_k), list) else ()):
                if not isinstance(rec, dict):
                    continue
                title = str(rec.get("name") or rec.get("item") or rec.get("model") or "").strip()
                if not title or title.lower() in seen:
                    continue
                seen.add(title.lower())
                loc = f"case.json#/{sec_k}/{idx}"
                pin = registry.register(loc, json.dumps(rec, ensure_ascii=False), source="case.json", tag="json_stock")
                yield StockItem(
                    name=title,
                    category=classify_resource_kind(rec.get("category") or sec_k, title),
                    model=str(rec.get("model") or ""),
                    status=classify_readiness(rec.get("status") or rec.get("availability")).value,
                    quantity=as_decimal(rec.get("quantity", rec.get("stock"))),
                    unit=str(rec.get("unit") or ""),
                    available_hours=as_decimal(rec.get("available_hours")),
                    hourly_rate=as_decimal(rec.get("hourly_rate")),
                    unit_price=as_decimal(rec.get("unit_price")),
                    lead_time_days=as_decimal(rec.get("lead_time_days")),
                    note=str(rec.get("note") or ""),
                    locator=loc,
                    quote=pin.quote,
                    pin_id=pin.pin_id,
                )

        for pk in ("candidate_plans", "candidate_protocols", "versioned_plans", "plan_versions", "versions", "plans"):
            for p_idx, p_obj in enumerate(cp.get(pk) or () if isinstance(cp.get(pk), list) else ()):
                eq_map = (p_obj.get("equipment_status") or p_obj.get("resources_status")) if isinstance(p_obj, dict) else None
                if not isinstance(eq_map, dict):
                    continue
                for eq_nm, eq_st in eq_map.items():
                    if not eq_nm or eq_nm.lower() in seen:
                        continue
                    seen.add(eq_nm.lower())
                    loc = f"case.json#/{pk}/{p_idx}/equipment_status/{eq_nm}"
                    pin = registry.register(loc, str(eq_st), source="case.json", tag="candidate_resource")
                    yield StockItem(
                        name=eq_nm,
                        category=classify_resource_kind("设备", eq_nm),
                        model="",
                        status=classify_readiness(eq_st).value,
                        quantity=None,
                        unit="",
                        available_hours=None,
                        hourly_rate=None,
                        unit_price=None,
                        lead_time_days=None,
                        note=f"候选方案 {p_obj.get('version_id') or p_idx} 声明状态",
                        locator=loc,
                        quote=pin.quote,
                        pin_id=pin.pin_id,
                    )

    @classmethod
    def build_pricing(cls, workspace: LoadedWorkspace) -> PricingTerms:
        srcs = [workspace.case_payload, *(s.parsed_json for s in workspace.sheets if s.role_kind == "json" and isinstance(s.parsed_json, dict))]
        sec_keys = ("prospective_resource_contract", "prospective_contract", "resource_contract", "pricing_contract", "booking_contract", "pricing", "budget", "schedule")
        top_keys = ("time_window_h", "schedule_limit_hours", "max_duration_hours", "budget_limit", "max_budget", "max_booking_windows", "samples_per_window", "fixed_setup_hours", "currency")
        merged: dict[str, Any] = {}
        for src in srcs:
            if not isinstance(src, dict):
                continue
            for sk in sec_keys:
                if isinstance(sub := src.get(sk), dict):
                    merged = {**sub, **merged}
            for tk in top_keys:
                if src.get(tk) is not None and tk not in merged:
                    merged[tk] = src[tk]

        budget = cls.pick_dec(merged, ("budget_limit", "max_budget", "cost_limit", "budget_cap", "budget"))
        sched = cls.pick_dec(merged, ("schedule_limit_hours", "time_window_h", "max_duration_hours", "time_budget_h", "max_hours", "window_hours"))
        max_w = cls.pick_dec(merged, ("max_booking_windows", "max_booking_slots", "max_windows", "booking_window_limit"))
        spw = cls.pick_dec(merged, ("samples_per_window", "samples_per_slot", "throughput_per_slot", "capacity_per_window"))
        rate_h = cls.pick_dec(merged, ("instrument_rate_per_hour", "machine_hourly_rate", "hourly_rate", "equipment_rate"))
        hps = cls.pick_dec(merged, ("hours_per_sample", "machine_hours_per_sample", "machine_hours_per_run", "hours_per_run"))
        fix_h = cls.pick_dec(merged, ("fixed_setup_hours", "prep_hours", "setup_hours")) or Decimal("0")
        reag = cls.pick_dec(merged, ("reagent_cost_per_sample", "reagent_gas_per_sample", "reagent_cost_per_run", "reagent_per_sample")) or Decimal("0")
        cons = cls.pick_dec(merged, ("consumable_cost_per_sample", "consumable_per_sample", "consumable_cost_per_run", "labware_per_sample")) or Decimal("0")
        setup = cls.pick_dec(merged, ("setup_fee", "fixed_setup_cost", "calibration_fee")) or Decimal("0")

        return PricingTerms(
            currency=str(merged.get("currency") or merged.get("price_currency") or "CNY"),
            budget_limit=budget,
            schedule_limit_hours=sched,
            max_booking_windows=int(max_w) if max_w is not None else None,
            samples_per_window=int(spw) if (spw is not None and spw > 0) else None,
            instrument_rate_per_hour=rate_h,
            hours_per_sample=hps,
            fixed_setup_hours=fix_h,
            reagent_cost_per_sample=reag,
            consumable_cost_per_sample=cons,
            setup_fee=setup,
            has_explicit_terms=any(x is not None for x in (budget, rate_h, hps, max_w, spw)),
            disclaimer=str(merged.get("planning_disclaimer") or ""),
        )

    @classmethod
    def iter_axes(cls, workspace: LoadedWorkspace, registry: SpanRegistry) -> Iterator[tuple[str, DiscreteAxis]]:
        containers = frozenset({"finite_domains", "parameter_domains", "parameter_ranges", "operating_limits", "domains", "bounds", "limits"})
        for ptr, node in walk_json_pointers(workspace.case_payload):
            if ptr.rsplit("/", 1)[-1] not in containers:
                continue
            raw_pairs: list[tuple[str, dict[str, Any], str]] = (
                [
                    (nm, entry, f"case.json#{ptr}/{i}")
                    for i, entry in enumerate(node)
                    if isinstance(entry, dict) and (nm := str(entry.get("name") or entry.get("parameter") or entry.get("id") or entry.get("key") or "").strip())
                ]
                if isinstance(node, list)
                else (
                    [
                        (str(nm), entry if isinstance(entry, dict) else {"min_val": entry[0], "max_val": entry[1]}, f"case.json#{ptr}/{nm}")
                        for nm, entry in node.items()
                        if isinstance(entry, dict) or (isinstance(entry, list) and len(entry) == 2)
                    ]
                    if isinstance(node, dict)
                    else []
                )
            )
            for raw_nm, spec, loc in raw_pairs:
                lo = cls.pick_dec(spec, ("min_val", "lower_bound", "min", "minimum", "lower", "range_min"))
                hi = cls.pick_dec(spec, ("max_val", "upper_bound", "max", "maximum", "upper", "range_max"))
                rng = spec.get("range") or spec.get("bounds")
                if isinstance(rng, list) and len(rng) >= 2:
                    lo = lo if lo is not None else as_decimal(rng[0])
                    hi = hi if hi is not None else as_decimal(rng[1])
                step = cls.pick_dec(spec, ("step_size", "step", "increment", "grid_step"))
                hw_lo = cls.pick_dec(spec, ("hardware_floor", "equipment_min", "safe_min", "safety_floor"))
                hw_hi = cls.pick_dec(spec, ("hardware_ceiling", "equipment_limit", "equipment_max"))
                mat_hi = cls.pick_dec(spec, ("material_ceiling", "material_thermal_limit", "thermal_limit"))
                saf_hi = cls.pick_dec(spec, ("safety_ceiling", "safety_limit", "safe_max", "biosafety_limit"))
                raw_set = spec.get("allowed_values") or spec.get("allowed_set") or spec.get("discrete_values") or spec.get("values") or spec.get("levels")
                allowed = [d if (d := as_decimal(v)) is not None else str(v) for v in raw_set] if (isinstance(raw_set, list) and raw_set) else None
                if all(v is None for v in (lo, hi, hw_lo, hw_hi, mat_hi, saf_hi, allowed)):
                    continue
                canon = normalize_param_token(raw_nm)
                pin = registry.register(loc, json.dumps(spec, ensure_ascii=False), source="case.json", tag="finite_domain")
                yield canon, DiscreteAxis(
                    raw_name=raw_nm,
                    canonical=canon,
                    label_zh=str(spec.get("label_zh") or raw_nm),
                    unit=str(spec.get("unit") or spec.get("units") or ""),
                    min_val=lo,
                    max_val=hi,
                    step_size=step,
                    hardware_floor=hw_lo,
                    hardware_ceiling=hw_hi,
                    material_ceiling=mat_hi,
                    safety_ceiling=saf_hi,
                    allowed_values=allowed,
                    basis=str(spec.get("constraint_basis") or spec.get("basis") or spec.get("safety_note") or ""),
                    locator=loc,
                    pin_id=pin.pin_id,
                )


def harvest_stock_ledger(workspace: LoadedWorkspace, registry: SpanRegistry) -> list[StockItem]:
    return list(LedgerEngine.iter_stock_items(workspace, registry))


def harvest_pricing_terms(workspace: LoadedWorkspace) -> PricingTerms:
    return LedgerEngine.build_pricing(workspace)


def harvest_discrete_axes(workspace: LoadedWorkspace, registry: SpanRegistry) -> dict[str, DiscreteAxis]:
    return dict(LedgerEngine.iter_axes(workspace, registry))


def harvest_couplings_and_exclusions(workspace: LoadedWorkspace) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cp = workspace.case_payload
    couplings = [
        {**item, "locator": item.get("locator") or f"case.json#/{ck}/{i}"}
        for ck in ("coupled_constraints", "linear_constraints", "cross_constraints")
        if isinstance(cp.get(ck), list)
        for i, item in enumerate(cp[ck])
        if isinstance(item, dict)
    ]
    exclusions: list[dict[str, Any]] = []
    for ek in ("mutual_exclusions", "forbidden_combinations", "incompatibilities"):
        for i, item in enumerate(cp.get(ek) or () if isinstance(cp.get(ek), list) else ()):
            if isinstance(item, dict):
                tagged = {**item, "locator": item.get("locator") or f"case.json#/{ek}/{i}"}
                (exclusions if isinstance(item.get("conditions"), list) else couplings).append(tagged)
    return couplings, exclusions


def evaluate_axis_value(
    param_label: str,
    raw_val: Decimal,
    val_unit: str,
    axis: DiscreteAxis,
) -> tuple[str, str | None, bool, str | None]:
    """Validate parameter against DiscreteAxis; return (status, violation_msg, is_hard_blocker, boundary_condition)."""
    working = raw_val
    if axis.unit and val_unit:
        converted, conv_err = convert_quantity(raw_val, val_unit, axis.unit)
        if converted is None:
            return "unit_inconsistent", f"{param_label} 单位量纲不兼容（{conv_err}）", True, None
        working = converted

    grid_origin = axis.min_val if axis.min_val is not None else (axis.hardware_floor if axis.hardware_floor is not None else Decimal("0"))
    off_grid = False
    if axis.step_size is not None and axis.step_size > 0:
        rem = (working - grid_origin) % axis.step_size
        off_grid = not (abs(rem) <= _GRID_EPS or abs(rem - axis.step_size) <= _GRID_EPS)

    off_set = bool(
        axis.allowed_values
        and not any(
            (isinstance(x, Decimal) and abs(x - working) <= _GRID_EPS) or (not isinstance(x, Decimal) and str(x).strip() == format_decimal(working))
            for x in axis.allowed_values
        )
    )

    checks: tuple[tuple[bool, str], ...] = (
        (off_set, f"{param_label}={format_decimal(working)} 不在离散允许集 {[format_decimal(x) if isinstance(x, Decimal) else x for x in (axis.allowed_values or ())]} 内"),
        (axis.min_val is not None and working < axis.min_val - _GRID_EPS, f"{param_label}={format_decimal(working)} < 域下限 {format_decimal(axis.min_val)}"),
        (axis.max_val is not None and working > axis.max_val + _GRID_EPS, f"{param_label}={format_decimal(working)} > 域上限 {format_decimal(axis.max_val)}"),
        (off_grid, f"{param_label}={format_decimal(working)} 偏离步长网格（起点 {format_decimal(grid_origin)}，步长 {format_decimal(axis.step_size)}）"),
        (axis.hardware_floor is not None and working < axis.hardware_floor - _GRID_EPS, f"{param_label}={format_decimal(working)} < 硬件下限 {format_decimal(axis.hardware_floor)}"),
        (axis.hardware_ceiling is not None and working > axis.hardware_ceiling + _GRID_EPS, f"{param_label}={format_decimal(working)} > 硬件上限 {format_decimal(axis.hardware_ceiling)}"),
        (axis.material_ceiling is not None and working > axis.material_ceiling + _GRID_EPS, f"{param_label}={format_decimal(working)} > 材料耐受上限 {format_decimal(axis.material_ceiling)}"),
        (axis.safety_ceiling is not None and working > axis.safety_ceiling + _GRID_EPS, f"{param_label}={format_decimal(working)} > 安全上限 {format_decimal(axis.safety_ceiling)}"),
    )
    violations = [msg for triggered, msg in checks if triggered]
    if violations:
        return "out_of_range", "；".join(violations), True, None

    boundary_note = (
        f"{param_label}={format_decimal(working)} {axis.unit} 恰处安全上限临界值，开工前须完成现场安全边界点检与签批"
        if (axis.safety_ceiling is not None and abs(working - axis.safety_ceiling) <= _GRID_EPS)
        else None
    )
    return "in_range", None, False, boundary_note


def _eval_coupling_expr(rule: Mapping[str, Any], canon_params: Mapping[str, Decimal]) -> str | None:
    terms = rule.get("terms")
    op = str(rule.get("op") or "<=").strip()
    lim = as_decimal(rule.get("limit"))
    expr = str(rule.get("expression") or rule.get("rule") or "")
    if not isinstance(terms, Mapping) and expr and (m := re.match(r"^\s*(.+?)\s*(<=|>=|<|>|==)\s*([+-]?\d+(?:\.\d+)?)\s*$", expr)):
        op, lim = m.group(2), as_decimal(m.group(3))
        terms = {
            normalize_param_token(tok.group(3)): (Decimal("-1") if tok.group(1) == "-" else Decimal("1")) * (as_decimal(tok.group(2)) or Decimal("1"))
            for tok in re.finditer(r"([+-]?)\s*(?:(\d+(?:\.\d+)?)\s*\*\s*)?([A-Za-z_][A-Za-z0-9_]*)", m.group(1))
        }
    if not isinstance(terms, Mapping) or lim is None:
        return None
    normalized_terms = [(normalize_param_token(str(k)), as_decimal(w) or Decimal("1")) for k, w in terms.items()]
    if any(ck not in canon_params for ck, _ in normalized_terms):
        return None
    lhs = sum((w * canon_params[ck] for ck, w in normalized_terms), Decimal("0"))
    expr_parts = [format_decimal(canon_params[ck]) if w == Decimal("1") else f"{format_decimal(w)}*{format_decimal(canon_params[ck])}" for ck, w in normalized_terms]
    ok = {"<=": lhs <= lim + _GRID_EPS, "<": lhs < lim - _GRID_EPS, ">=": lhs >= lim - _GRID_EPS, ">": lhs > lim + _GRID_EPS, "==": abs(lhs - lim) <= _GRID_EPS}.get(op, True)
    return None if ok else f"耦合约束越界({rule.get('name') or rule.get('id') or expr}): {' + '.join(expr_parts)} = {format_decimal(lhs)}，违反 {op} {format_decimal(lim)}"


def _eval_exclusion_expr(rule: Mapping[str, Any], canon_params: Mapping[str, Decimal]) -> str | None:
    clauses = rule.get("conditions")
    if not isinstance(clauses, list) or not clauses:
        return None
    witnesses: list[str] = []
    for cl in clauses:
        if not isinstance(cl, Mapping):
            return None
        pk, thr = normalize_param_token(str(cl.get("parameter") or cl.get("name") or "")), as_decimal(cl.get("value"))
        if pk not in canon_params or thr is None:
            return None
        op, cur = str(cl.get("op") or ">=").strip(), canon_params[pk]
        if not {">=": cur >= thr - _GRID_EPS, ">": cur > thr + _GRID_EPS, "<=": cur <= thr + _GRID_EPS, "<": cur < thr - _GRID_EPS, "==": abs(cur - thr) <= _GRID_EPS}.get(op, False):
            return None
        witnesses.append(f"{pk}={format_decimal(cur)}{op}{format_decimal(thr)}")
    return f"互斥组合违规({rule.get('id') or rule.get('name') or 'MX'}): {' 且 '.join(witnesses)}（{rule.get('description') or rule.get('basis') or '禁止组合'}）"


def scan_prose_parameters(workspace: LoadedWorkspace, axes: Mapping[str, DiscreteAxis], registry: SpanRegistry) -> list[dict[str, Any]]:
    rx = re.compile(r"^\s*[-*•]?\s*([A-Za-z\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff_()（）/\-· ]{1,34}?)\s*[:：=]\s*([-+]?\d+(?:\.\d+)?)\s*([A-Za-z°℃µμ/%·\-0-9]{0,14})")
    skip_rx = re.compile(r"时间窗|总时长|总周期|总预算|预算上限|单窗|窗口|判读|阈值|RSD|偏移|上限为|高于|超过|window|deadline|budget", re.I)
    signals = ("电流密度", "流速", "流量", "控温", "柱温", "温度", "进样", "功率", "湿度", "压力", "转速", "电压", "剂量", "浓度", "ph", "temp", "flow", "power", "pressure", "humidity")

    def _gen() -> Iterator[dict[str, Any]]:
        for sh in workspace.sheets:
            if sh.role_kind not in {"protocol", "task"}:
                continue
            for idx, ln in enumerate(sh.lines, start=1):
                if skip_rx.search(ln) or not any(s in ln.lower() for s in signals) or (m := rx.match(ln)) is None:
                    continue
                lbl, num, unit = squish_text(m.group(1)), as_decimal(m.group(2)), squish_text(m.group(3))
                if num is None:
                    continue
                ck = normalize_param_token(lbl)
                ax = axes.get(ck) or axes.get(lbl.lower())
                loc = f"{sh.rel_path}#L{idx}"
                pin = registry.register(loc, ln, source=sh.rel_path, tag="prose_param")
                st, msg, hard, _ = evaluate_axis_value(lbl, num, unit, ax) if ax else ("no_domain", None, False, None)
                yield {
                    "name": lbl, "canonical": ck, "value": as_json_number(num), "unit": unit,
                    "status": st, "detail": msg, "is_hard_blocker": hard,
                    "domain_locator": ax.locator if ax else None, "locator": loc, "quote": pin.quote, "evidence_id": pin.pin_id,
                }

    return list(_gen())


def _audit_single_candidate(
    *,
    idx: int,
    plan: Mapping[str, Any],
    ploc: str,
    stock_by_name: Mapping[str, StockItem],
    has_sample_ledger: bool,
    total_sample_stock: Decimal,
    terms: PricingTerms,
    axes: Mapping[str, DiscreteAxis],
    couplings: Sequence[Mapping[str, Any]],
    exclusions: Sequence[Mapping[str, Any]],
    ethics_state: str,
    registry: SpanRegistry,
) -> dict[str, Any]:
    vid = str(plan.get("version_id") or plan.get("plan_id") or plan.get("id") or plan.get("version") or f"v{idx + 1}").strip()
    label = str(plan.get("label") or plan.get("title") or vid).strip()
    n_s = as_decimal(plan.get("sample_count", plan.get("n_samples", plan.get("n_runs")))) or Decimal("0")
    raw_params = plan.get("parameters") if isinstance(plan.get("parameters"), Mapping) else {}

    canon_vals: dict[str, Decimal] = {}
    blockers: list[str] = []
    conds: list[str] = []
    rems: list[str] = []
    p_checks: list[dict[str, Any]] = []

    for pk, pv in raw_params.items():
        if (dv := as_decimal(pv)) is None:
            continue
        ck = normalize_param_token(str(pk))
        canon_vals[ck] = dv
        ax = axes.get(ck) or axes.get(str(pk).lower())
        if ax is None:
            p_checks.append({"parameter": str(pk), "value": as_json_number(dv), "unit": "", "status": "no_domain", "detail": "未定义参数域上限"})
            continue
        st, err, is_hard, b_note = evaluate_axis_value(str(pk), dv, ax.unit, ax)
        p_checks.append({"parameter": str(pk), "value": as_json_number(dv), "unit": ax.unit, "status": st, "detail": err or b_note})
        if err and is_hard:
            blockers.append(err)
            caps = [x for x in (ax.max_val, ax.hardware_ceiling, ax.material_ceiling, ax.safety_ceiling) if x is not None]
            rems.append(
                f"将 {pk} 从 {format_decimal(dv)} 下调至 <= {format_decimal(min(caps))} {ax.unit}"
                if (caps and dv > min(caps))
                else f"将 {pk} 对齐至离散参数域网格/区间内"
            )
        elif err or b_note:
            conds.append(str(err or b_note))

    for cr in couplings:
        if hit := _eval_coupling_expr(cr, canon_vals):
            blockers.append(hit)
            rems.append(f"协同回退耦合参数使其满足 {cr.get('expression') or cr.get('name') or '耦合上限'}")
    for xr in exclusions:
        if hit := _eval_exclusion_expr(xr, canon_vals):
            blockers.append(hit)
            rems.append(f"解除互斥参数组合（{xr.get('id') or '互斥项'}）")

    hps = as_decimal(plan.get("hours_per_sample")) or terms.hours_per_sample
    fix_h = as_decimal(plan.get("fixed_setup_hours", plan.get("prep_hours")))
    fix_h = terms.fixed_setup_hours if fix_h is None else fix_h
    rate_h = as_decimal(plan.get("instrument_rate_per_hour")) or terms.instrument_rate_per_hour
    reag_p = as_decimal(plan.get("reagent_cost_per_sample")) if plan.get("reagent_cost_per_sample") is not None else terms.reagent_cost_per_sample
    cons_p = as_decimal(plan.get("consumable_cost_per_sample")) if plan.get("consumable_cost_per_sample") is not None else terms.consumable_cost_per_sample
    setup_f = as_decimal(plan.get("setup_fee")) if plan.get("setup_fee") is not None else terms.setup_fee

    decl_mh = as_decimal(plan.get("total_machine_hours", plan.get("machine_hours", plan.get("total_hours"))))
    calc_mh = (fix_h + n_s * hps) if (hps is not None and n_s > 0) else None
    mh = decl_mh if decl_mh is not None else calc_mh

    decl_cost = as_decimal(plan.get("total_cost"))
    tot_cost, cost_form = decl_cost, None
    if isinstance(plan.get("line_items"), list) and plan["line_items"]:
        subs = [as_decimal(li.get("subtotal", li.get("cost", li.get("amount")))) for li in plan["line_items"] if isinstance(li, Mapping)]
        if subs and all(v is not None for v in subs):
            s_val = sum((v for v in subs if v is not None), Decimal("0"))
            cost_form = " + ".join(format_decimal(v) for v in subs) + f" = {format_decimal(s_val)} {terms.currency}"
            if decl_cost is not None and abs(decl_cost - s_val) > _COST_EPS:
                blockers.append(f"分项费用算术矛盾: 明细加总 {format_decimal(s_val)} != 声明总计 {format_decimal(decl_cost)}")
            tot_cost = s_val
    elif mh is not None and rate_h is not None:
        inst_c = (n_s * hps if (hps is not None and fix_h == 0) else mh) * rate_h
        var_c = n_s * ((reag_p or Decimal("0")) + (cons_p or Decimal("0")))
        fix_c = (setup_f or Decimal("0")) if n_s > 0 else Decimal("0")
        comp_c = inst_c + var_c + fix_c
        cost_form = f"{format_decimal(n_s)}*{format_decimal(hps or mh)}*{format_decimal(rate_h)}({format_decimal(inst_c)}) + {format_decimal(n_s)}*({format_decimal(reag_p)}+{format_decimal(cons_p)})({format_decimal(var_c)}) + {format_decimal(fix_c)} = {format_decimal(comp_c)} {terms.currency}"
        if decl_cost is not None and abs(decl_cost - comp_c) > _COST_EPS:
            blockers.append(f"费用算术不一致: 费率核算 {format_decimal(comp_c)} != 声明总计 {format_decimal(decl_cost)}")
        tot_cost = comp_c

    spw = terms.samples_per_window
    wins = int(math.ceil(float(n_s) / spw)) if (spw and n_s > 0) else None
    sched_form = (
        (f"{f'{format_decimal(fix_h)} + ' if fix_h > 0 else ''}{format_decimal(n_s)} 样本 × {format_decimal(hps)} h/样本 = {format_decimal(mh)} h" if hps is not None else f"计划机时 = {format_decimal(mh)} h")
        + (f"；预约窗 ceil({format_decimal(n_s)}/{spw}) = {wins} 窗" if (wins is not None and spw) else "")
    ) if mh is not None else None

    if tot_cost is not None and terms.budget_limit is not None and tot_cost > terms.budget_limit + _COST_EPS:
        blockers.append(f"超出前瞻预算上限: {format_decimal(tot_cost)} > {format_decimal(terms.budget_limit)} {terms.currency}（超支 {format_decimal(tot_cost - terms.budget_limit)}）")
        rems.append(f"缩减样本数或测试批次使总费用回落至 <= {format_decimal(terms.budget_limit)} {terms.currency}")
    if mh is not None and terms.schedule_limit_hours is not None and mh > terms.schedule_limit_hours + _GRID_EPS:
        blockers.append(f"超出排期时间窗上限: {format_decimal(mh)} h > {format_decimal(terms.schedule_limit_hours)} h")
        rems.append(f"压缩单批样本数使总机时 <= {format_decimal(terms.schedule_limit_hours)} h")
    if wins is not None and terms.max_booking_windows is not None and wins > terms.max_booking_windows:
        blockers.append(f"超出最大预约窗口上限: {wins} > {terms.max_booking_windows} 窗")
        rems.append(f"减少样本数以控制在 {terms.max_booking_windows} 个预约窗以内")
    if has_sample_ledger and n_s > total_sample_stock:
        blockers.append(f"样本库存不足: 需求 {format_decimal(n_s)} > 在库 {format_decimal(total_sample_stock)}")
        rems.append(f"将批次样本数下调至 <= {format_decimal(total_sample_stock)} 或补备合格样本入库")

    eq_raw = plan.get("equipment_status") or plan.get("resources_status")
    eq_hrs_map = plan.get("equipment_hours") if isinstance(plan.get("equipment_hours"), Mapping) else {}
    eq_norm: dict[str, str] = {}
    for eq_nm, raw_st in (eq_raw.items() if isinstance(eq_raw, Mapping) else ()):
        item = stock_by_name.get(str(eq_nm).lower())
        tier = classify_readiness(raw_st)
        tier = classify_readiness(item.status) if (tier == ReadinessTier.UNKNOWN and item is not None) else tier
        eq_norm[str(eq_nm)] = tier.value
        lead = f"（预计提前期 {as_json_number(item.lead_time_days)} 天）" if (item and item.lead_time_days) else ""
        if tier == ReadinessTier.ABSENT:
            blockers.append(f"核心设备/资源不具备: {eq_nm}")
            rems.append(f"移除对不具备资源「{eq_nm}」的依赖，改用平台在库或可外协替代方案")
        elif tier == ReadinessTier.PROCURE:
            conds.append(f"需完成采购到货与验收: {eq_nm}{lead}")
        elif tier == ReadinessTier.OUTSOURCE:
            conds.append(f"需落实共享/外协预约单与联机接口: {eq_nm}{lead}")
        elif tier == ReadinessTier.UNKNOWN:
            conds.append(f"需核实台账缺失资源状态: {eq_nm}")

        occ_h = as_decimal(eq_hrs_map.get(eq_nm)) or mh
        if item and item.available_hours is not None and item.available_hours > 0 and occ_h is not None and occ_h > item.available_hours + _GRID_EPS and tier != ReadinessTier.ABSENT:
            blockers.append(f"单机可用机时不足: {eq_nm} 需占 {format_decimal(occ_h)} h > 剩余可用 {format_decimal(item.available_hours)} h")
            rems.append(f"下调样本量使「{eq_nm}」占用机时 <= {format_decimal(item.available_hours)} h")

    ctrls = [str(c) for c in plan.get("controls_specified", [])] if isinstance(plan.get("controls_specified"), list) else []
    if len(ctrls) < 2:
        conds.append("补齐阴性/空白对照与阳性/参比对照及平行重复" if not ctrls else "当前仅设单一对照，开工前须增补阳性/参比对照与平行重复")

    for s_txt in (plan.get("safety_prerequisites") or () if isinstance(plan.get("safety_prerequisites"), list) else ()):
        if any(tok in str(s_txt).lower() for tok in ("pending", "审批中", "待", "sign-off", "备案")):
            conds.append(f"完成安全/合规前置签批: {s_txt}")

    if ethics_state == "已拒绝":
        blockers.append("伦理或EHS安全审批已被驳回，禁止开工")
        rems.append("按伦理/EHS审查意见整改方案并重新获批后再排期")
    elif ethics_state in {"审批中", "未声明", "已声明但状态不明"}:
        ec = f"正式上机前须取得伦理/EHS书面批准并留存批件号（当前：{ethics_state}）"
        if ec not in conds:
            conds.append(ec)

    ruling = PlanRuling.INFEASIBLE if blockers else (PlanRuling.CONDITIONAL if conds else PlanRuling.FEASIBLE)
    if not rems:
        rems.append(f"开工前逐项闭环 {len(conds)} 项采购/外协预约与EHS签批前置条件" if conds else "上机前执行标准仪器标定与安全联锁例行点检")
    pin = registry.register(ploc, json.dumps(plan, ensure_ascii=False), source="case.json", tag="candidate_plan")
    return {
        "version_id": vid, "label": label, "verdict": ruling.value, "verdict_zh": ruling.zh_text,
        "sample_count": as_json_number(n_s), "machine_hours": as_json_number(mh),
        "booking_windows": wins, "samples_per_window": spw, "total_cost": as_json_number(tot_cost),
        "currency": terms.currency, "cost_formula": cost_form, "schedule_formula": sched_form,
        "equipment_status": eq_norm, "controls_count": len(ctrls), "parameter_checks": p_checks,
        "hard_blockers": blockers, "required_conditions": conds, "remediation_actions": rems,
        "locator": ploc, "evidence_id": pin.pin_id,
    }


def solve_candidate_plans(
    *,
    workspace: LoadedWorkspace,
    stock: Sequence[StockItem],
    terms: PricingTerms,
    axes: Mapping[str, DiscreteAxis],
    couplings: Sequence[Mapping[str, Any]],
    exclusions: Sequence[Mapping[str, Any]],
    ethics_state: str,
    registry: SpanRegistry,
) -> dict[str, Any]:
    cp = workspace.case_payload
    plan_entries = next(
        (
            [(p, f"case.json#/{k}/{i}") for i, p in enumerate(arr) if isinstance(p, dict)]
            for k in ("candidate_plans", "candidate_protocols", "versioned_plans", "plan_versions", "versions", "plans")
            if isinstance(arr := cp.get(k), list) and any(isinstance(x, dict) for x in arr)
        ),
        [],
    )
    if not plan_entries:
        return {"has_versions": False, "versions": [], "recommended_version": None}

    stock_by_name = {s.name.lower(): s for s in stock}
    s_rows = [s for s in stock if s.category == "样本" and s.quantity is not None]
    tot_stock = sum((s.quantity or Decimal("0")) for s in s_rows)

    audits = [
        _audit_single_candidate(
            idx=idx, plan=p, ploc=ploc, stock_by_name=stock_by_name,
            has_sample_ledger=bool(s_rows), total_sample_stock=tot_stock,
            terms=terms, axes=axes, couplings=couplings, exclusions=exclusions,
            ethics_state=ethics_state, registry=registry,
        )
        for idx, (p, ploc) in enumerate(plan_entries)
    ]
    viable = sorted(
        (a for a in audits if a["verdict"] != PlanRuling.INFEASIBLE.value),
        key=lambda a: (
            0 if a["verdict"] == PlanRuling.FEASIBLE.value else 1,
            sum(1 for st in a["equipment_status"].values() if st in {ReadinessTier.PROCURE.value, ReadinessTier.UNKNOWN.value}),
            0 if a["controls_count"] >= 2 else 1,
            len(a["required_conditions"]),
            a["total_cost"] if a["total_cost"] is not None else 1e12,
            a["machine_hours"] if a["machine_hours"] is not None else 1e12,
        ),
    )
    return {"has_versions": True, "versions": audits, "recommended_version": viable[0]["version_id"] if viable else None}


def solve_phase_schedule(workspace: LoadedWorkspace, terms: PricingTerms, registry: SpanRegistry) -> dict[str, Any]:
    span_rx = re.compile(r"(\d+(?:\.\d+)?)\s*(小时|分钟|天|秒|hrs?|h|mins?|min|days?|d|sec|s)(?![A-Za-z])", re.I)
    scales = {
        "小时": Decimal("1"), "h": Decimal("1"), "hr": Decimal("1"), "hrs": Decimal("1"),
        "分钟": Decimal("1") / Decimal("60"), "min": Decimal("1") / Decimal("60"), "mins": Decimal("1") / Decimal("60"),
        "天": Decimal("24"), "d": Decimal("24"), "day": Decimal("24"), "days": Decimal("24"),
        "秒": Decimal("1") / Decimal("3600"), "s": Decimal("1") / Decimal("3600"), "sec": Decimal("1") / Decimal("3600"),
    }
    skip_rx = re.compile(r"总时长|总周期|总耗时|总排期|时间窗|上限|截止|单样|每样本|判读|阈值|超过|逾\s*\d+|window|deadline|per\s+sample|total\s+time", re.I)
    decl_rx = re.compile(r"(?:总时长|总耗时|总工时|计划总计|合计耗时)[^0-9]{0,12}(\d+(?:\.\d+)?)\s*(小时|h|hrs?)", re.I)

    phases: list[dict[str, Any]] = []
    buckets = {"设备占用": Decimal("0"), "人工操作": Decimal("0"), "等待周期": Decimal("0")}
    decl_tot: Decimal | None = None
    decl_loc: str | None = None

    for sh in workspace.sheets:
        if sh.role_kind not in {"protocol", "task"}:
            continue
        for idx, ln in enumerate(sh.lines, start=1):
            if md := decl_rx.search(ln):
                decl_tot, decl_loc = as_decimal(md.group(1)), f"{sh.rel_path}#L{idx}"
                continue
            if skip_rx.search(ln) or not any(w in ln.lower() for w in ("阶段", "步骤", "耗时", "操作", "采谱", "极化", "等待", "准备", "冲洗", "step", "phase", "duration", "incubat")):
                continue
            hits = list(span_rx.finditer(ln))
            if not hits:
                continue
            last = hits[-1]
            num, ut = as_decimal(last.group(1)), last.group(2).lower()
            if num is None or ut not in scales:
                continue
            hrs = num * scales[ut]
            low = ln.lower()
            b_name = (
                "等待周期" if any(k in low for k in ("等待", "平衡", "静置", "孵育", "老化", "弛豫", "吹扫平衡", "wait", "incubat", "equilibrat"))
                else ("设备占用" if any(k in low for k in ("设备占用", "采谱", "上机", "极化", "扫描", "测定", "色谱运行", "machine", "acquisition", "scan")) else "人工操作")
            )
            buckets[b_name] += hrs
            loc = f"{sh.rel_path}#L{idx}"
            pin = registry.register(loc, ln, source=sh.rel_path, tag="phase_duration")
            phases.append({"phase": b_name, "hours": as_json_number(hrs), "raw_mention": f"{format_decimal(num)} {last.group(2)}", "locator": loc, "quote": pin.quote, "evidence_id": pin.pin_id})

    tot_h = sum(buckets.values(), Decimal("0")) if phases else None
    win_h = terms.schedule_limit_hours
    st = "not_reported" if tot_h is None else ("window_not_provided" if win_h is None else ("exceeds_window" if tot_h > win_h + _GRID_EPS else "within_window"))
    form = (" + ".join(f"{p['phase']}:{p['hours']}h" for p in phases) + f" = {format_decimal(tot_h)} h") if tot_h is not None else None
    return {
        "status": st, "total_hours": as_json_number(tot_h), "window_hours": as_json_number(win_h),
        "declared_total_hours": as_json_number(decl_tot), "declared_locator": decl_loc,
        "arithmetic_mismatch": bool(tot_h is not None and decl_tot is not None and abs(tot_h - decl_tot) > Decimal("0.1")),
        "phase_breakdown": {k: as_json_number(v) for k, v in buckets.items()}, "formula": form, "components": phases,
    }


def solve_sample_demand(workspace: LoadedWorkspace, stock: Sequence[StockItem], registry: SpanRegistry) -> dict[str, Any]:
    s_rows = [r for r in stock if r.category == "样本" and r.quantity is not None]
    avail = sum((r.quantity or Decimal("0")) for r in s_rows) if s_rows else None
    mult_rx = re.compile(r"(\d+)\s*(?:个|种)?\s*(?:梯度|条件|实验|剂量)?组\s*[×xX*]\s*(?:每组\s*)?(\d+)\s*(?:片|份|例|个|只)[A-Za-z\u4e00-\u9fff]*\s*[×xX*]\s*(\d+)\s*(?:次|个)?[A-Za-z\u4e00-\u9fff]*(?:平行|重复)", re.I)
    dir_rx = re.compile(r"(?:样本需求|共需样本|总样本数|至少需)\s*[:：为]?\s*(\d+)\s*(?:片|份|例|个|只)", re.I)

    req: Decimal | None = None
    form: str | None = None
    ev_loc: str | None = None
    ev_q: str | None = None

    for sh in workspace.sheets:
        if sh.role_kind not in {"protocol", "task"}:
            continue
        for idx, ln in enumerate(sh.lines, start=1):
            if m3 := mult_rx.search(ln):
                g, n, r = Decimal(m3.group(1)), Decimal(m3.group(2)), Decimal(m3.group(3))
                req, form, ev_loc = g * n * r, f"{format_decimal(n)} 样本/组 × {format_decimal(g)} 组 × {format_decimal(r)} 重复 = {format_decimal(g * n * r)}", f"{sh.rel_path}#L{idx}"
                ev_q = registry.register(ev_loc, ln, source=sh.rel_path, tag="sample_formula").quote
                break
            if req is None and (m1 := dir_rx.search(ln)):
                nb = Decimal(m1.group(1))
                req, form, ev_loc = nb, f"{format_decimal(nb)} × 1(组数按1) × 1(重复按1) = {format_decimal(nb)}", f"{sh.rel_path}#L{idx}"
                ev_q = registry.register(ev_loc, ln, source=sh.rel_path, tag="sample_formula").quote
        if ev_loc and "按1" not in (form or ""):
            break

    cp = workspace.case_payload
    if req is None and (sn := as_decimal(cp.get("sample_count", cp.get("samples_per_group")))) is not None:
        gn = as_decimal(cp.get("group_count", cp.get("n_groups"))) or Decimal("1")
        rn = as_decimal(cp.get("replicates", cp.get("n_replicates"))) or Decimal("1")
        req, form, ev_loc, ev_q = sn * gn * rn, f"{format_decimal(sn)} × {format_decimal(gn)} × {format_decimal(rn)} = {format_decimal(sn * gn * rn)}", "case.json#/sample_count", format_decimal(sn)

    shortfall = (req - avail) if (req is not None and avail is not None and req > avail) else (Decimal("0") if (req is not None and avail is not None) else None)
    ratio = round(float(shortfall / req), 4) if (shortfall is not None and req and req > 0) else None
    st = "insufficient" if (shortfall is not None and shortfall > 0) else ("sufficient" if shortfall is not None else ("demand_by_version" if avail is not None else "uncertain"))
    return {
        "status": st, "required_effective": as_json_number(req), "available": as_json_number(avail),
        "shortfall": as_json_number(shortfall), "shortfall_ratio": ratio, "formula": form,
        "evidence": {"locator": ev_loc, "quote": ev_q, "available_locator": s_rows[0].locator if s_rows else None, "available_quote": s_rows[0].quote if s_rows else None},
    }
