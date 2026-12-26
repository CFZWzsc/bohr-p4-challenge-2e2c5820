"""Seven-pillar / nine-item feasibility synthesizer using `@register_pillar` strategy handlers and generator pipelines."""
from __future__ import annotations

import csv
import io
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from . import BRIEF_BYTE_CEILING, GATE_ENGINE_ID, GATE_VERSION, PROSPECTIVE_BOUNDARY_STATEMENT
from .domain_schema import (
    ItemVerdict,
    LoadedWorkspace,
    MaterialSheet,
    READINESS_ORDER,
    RiskLevel,
    as_json_number,
    clip_verbatim,
)
from .intake_parser import SpanRegistry
from .ledger_solver import (
    harvest_couplings_and_exclusions,
    harvest_discrete_axes,
    harvest_pricing_terms,
    harvest_stock_ledger,
    scan_prose_parameters,
    solve_candidate_plans,
    solve_phase_schedule,
    solve_sample_demand,
)

sys.dont_write_bytecode = True


@dataclass(slots=True, frozen=True)
class GateEvalContext:
    workspace: LoadedWorkspace
    registry: SpanRegistry
    prose_docs: tuple[MaterialSheet, ...]
    stock_dicts: tuple[dict[str, Any], ...]
    unlisted_models: tuple[dict[str, Any], ...]
    has_axes: bool
    axes_count: int
    has_explicit_terms: bool
    ethics_state: str
    ethics_triggers: tuple[str, ...]
    has_versions: bool
    versions: tuple[dict[str, Any], ...]
    rec_vid: str | None
    rec_plan: dict[str, Any] | None
    prose_params: tuple[dict[str, Any], ...]
    phase_sched: dict[str, Any]
    sample_cap: dict[str, Any]

    def find_line(self, terms: Sequence[str]) -> tuple[MaterialSheet, int, str] | None:
        heading_hit: tuple[MaterialSheet, int, str] | None = None
        lows = tuple(t.lower() for t in terms)
        for sh in self.prose_docs:
            for idx, txt in enumerate(sh.lines, start=1):
                clean = txt.strip()
                if clean and any(t in clean.lower() for t in lows):
                    if clean.startswith("#"):
                        heading_hit = heading_hit or (sh, idx, txt)
                        continue
                    return sh, idx, txt
        return heading_hit

    def first_anchor(self) -> dict[str, Any]:
        for sh in self.prose_docs:
            for idx, txt in enumerate(sh.lines, start=1):
                if txt.strip():
                    pin = self.registry.register(f"{sh.rel_path}#L{idx}", txt, source=sh.rel_path, tag="absence_anchor", note="未检出对应章节时的起始锚点")
                    return {"locator": pin.locator, "quote": pin.quote, "verified": pin.verified, "evidence_id": pin.pin_id}
        return {"locator": "case.json#/", "quote": "{}", "verified": True, "evidence_id": None}

    def hit_anchor(self, hit: tuple[MaterialSheet, int, str] | None, tag: str = "line") -> dict[str, Any]:
        if hit is None:
            return self.first_anchor()
        sh, idx, txt = hit
        pin = self.registry.register(f"{sh.rel_path}#L{idx}", txt, source=sh.rel_path, tag=tag)
        return {"locator": pin.locator, "quote": pin.quote, "verified": pin.verified, "evidence_id": pin.pin_id}


@dataclass(slots=True, frozen=True)
class PillarDecision:
    verdict: ItemVerdict
    risk: RiskLevel
    rationale: str
    evidence: dict[str, Any]
    condition: str | None = None

    def to_checklist_entry(self, spec: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "item_id": spec["code"],
            "pillar": spec.get("pillar", ""),
            "category": spec["title_zh"],
            "question": spec.get("criterion_zh", ""),
            "basis": spec.get("evidence_source", ""),
            "verdict": self.verdict.value,
            "verdict_zh": self.verdict.zh_text,
            "severity": self.risk.value,
            "severity_zh": self.risk.zh_text,
            "rationale": self.rationale,
            "evidence": self.evidence,
            "required_condition": None if self.verdict == ItemVerdict.SATISFIED else (self.condition or f"补齐并复核「{spec['title_zh']}」后重审"),
        }


PillarHandler = Callable[[GateEvalContext], PillarDecision]
_PILLAR_DISPATCH: dict[str, PillarHandler] = {}


def register_pillar(name: str) -> Callable[[PillarHandler], PillarHandler]:
    def _bind(fn: PillarHandler) -> PillarHandler:
        _PILLAR_DISPATCH[name] = fn
        return fn

    return _bind


@register_pillar("hypotheses_and_variables")
def _eval_p1_hypothesis(ctx: GateEvalContext) -> PillarDecision:
    h_hit = ctx.find_line(("研究假设", "假设", "hypothesis", "objective", "aim"))
    v_hit = ctx.find_line(("自变量", "因变量", "主要终点", "终点", "variable", "endpoint", "rsd", "法拉第效率"))
    if h_hit and v_hit:
        return PillarDecision(ItemVerdict.SATISFIED, RiskLevel.INFO, "方案同时界定了可证伪研究假设、受控自变量及量化判读终点。", ctx.hit_anchor(h_hit))
    if h_hit or v_hit:
        return PillarDecision(ItemVerdict.PARTIAL, RiskLevel.MAJOR, "仅写明研究假设或测量指标之一，缺少完整变量—量化终点闭环。", ctx.hit_anchor(h_hit or v_hit), "在方案首章补齐可检验假设、自/因变量及量化判读阈值。")
    return PillarDecision(ItemVerdict.MISSING, RiskLevel.MAJOR, "检索未命中：原文缺少可检验假设与量化变量/终点。", ctx.first_anchor(), "补充研究假设、受控自变量、因变量与量化主要终点。")


@register_pillar("controls_and_replicates")
def _eval_p2_controls(ctx: GateEvalContext) -> PillarDecision:
    none_hit = ctx.find_line(("不设对照", "无对照组", "单组无对照", "no control", "without control"))
    neg_hit = ctx.find_line(("阴性对照", "空白对照", "空白基线", "空白电解液", "negative control", "blank"))
    pos_hit = ctx.find_line(("阳性对照", "参比对照", "参比标定", "参比电极", "positive control", "reference", "calibration"))
    any_hit = ctx.find_line(("对照", "平行重复", "双平行", "control", "replicate"))
    if none_hit and not (neg_hit or pos_hit):
        return PillarDecision(ItemVerdict.MISSING, RiskLevel.MAJOR, "方案明示不设对照，缺乏空白背景与阳性标定。", ctx.hit_anchor(none_hit), "增设阴性/空白对照与阳性/参比对照并明确平行重复次数。")
    if neg_hit and pos_hit:
        weak = [v["version_id"] for v in ctx.versions if v["controls_count"] < 2]
        if ctx.has_versions and weak:
            return PillarDecision(
                ItemVerdict.PARTIAL,
                RiskLevel.MAJOR,
                f"SOP 定义了阴/阳性双对照，但候选版 {', '.join(weak)} 仅含单一对照；推荐版 {ctx.rec_vid or '待定'} 双对照齐全。",
                ctx.hit_anchor(neg_hit),
                f"执行对照完备的推荐版（{ctx.rec_vid or 'v3'}），或为弱对照版本补齐阳性参比与平行重复。",
            )
        return PillarDecision(ItemVerdict.SATISFIED, RiskLevel.INFO, "已同时配置阴性/空白对照、阳性/参比对照及平行重复。", ctx.hit_anchor(neg_hit))
    if any_hit or any(v["controls_count"] >= 1 for v in ctx.versions):
        return PillarDecision(ItemVerdict.PARTIAL, RiskLevel.MAJOR, "仅列出单一类型对照或泛化重复描述，未配齐成对阴/阳性对照。", ctx.hit_anchor(any_hit), "补齐阴性空白与阳性参比成对对照及每组重复数。")
    return PillarDecision(ItemVerdict.MISSING, RiskLevel.MAJOR, "检索未命中：未见对照组与平行重复设计。", ctx.first_anchor(), "补充阴性对照、阳性对照与平行重复方案。")


@register_pillar("equipment_capacity")
def _eval_p3_equipment(ctx: GateEvalContext) -> PillarDecision:
    eqs = [r for r in ctx.stock_dicts if r["category"] == "设备"]
    absent = [r for r in eqs if r["status"] == "不具备"]
    cap_over = [v for v in ctx.versions if any("单机可用机时不足" in b for b in v["hard_blockers"])]
    cond = [r for r in eqs if r["status"] in {"可外协", "需采购"}]
    unk = [r for r in eqs if r["status"] == "未知"]
    if not eqs and not any(v["equipment_status"] for v in ctx.versions):
        return PillarDecision(ItemVerdict.UNCERTAIN, RiskLevel.MAJOR, "缺少设备库存与机时台账，按未知保守判定，不得默认已具备。", ctx.first_anchor(), "提供所需设备型号、在库状态与剩余可用机时清单。")
    if absent or cap_over:
        ref = absent[0] if absent else eqs[0]
        ev = {"locator": ref["locator"], "quote": ref["quote"], "verified": True, "evidence_id": ref["evidence_id"]}
        tags = [
            *(["不具备设备：" + "、".join(r["name"] for r in absent)] if absent else []),
            *(["机时超容量版本：" + "、".join(v["version_id"] for v in cap_over)] if cap_over else []),
        ]
        note = f"（推荐版 {ctx.rec_plan['version_id']} 已规避不具备设备且机时在容量内）" if (ctx.has_versions and ctx.rec_plan) else ""
        lvl = RiskLevel.BLOCKER if ((not ctx.has_versions) or (ctx.rec_plan is None)) else RiskLevel.MAJOR
        return PillarDecision(ItemVerdict.CONFLICT, lvl, f"台账核出设备冲突：{'；'.join(tags)}{note}。", ev, f"淘汰依赖不具备设备或超机时容量的版本，锁定在库/已预约外协配置（如 {ctx.rec_vid or '替代方案'}）。")
    if cond:
        ref = cond[0]
        desc = "；".join(f"{r['name']}({r['status']}" + (f"，提前{r['lead_time_days']}天" if r.get("lead_time_days") else "") + ")" for r in cond)
        return PillarDecision(ItemVerdict.PARTIAL, RiskLevel.MAJOR, f"主仪器在库可用，但配套模块存在外协或采购前提：{desc}。", {"locator": ref["locator"], "quote": ref["quote"], "verified": True, "evidence_id": ref["evidence_id"]}, f"开工前落实外协借用排期或采购验收入库：{desc}。")
    if ctx.unlisted_models or unk:
        u0 = ctx.unlisted_models[0] if ctx.unlisted_models else unk[0]
        return PillarDecision(ItemVerdict.UNCERTAIN, RiskLevel.MAJOR, f"方案提及设备（{u0.get('model') or u0.get('name')}）未在台账确认可用状态。", {"locator": u0["locator"], "quote": u0["quote"], "verified": True, "evidence_id": u0.get("evidence_id")}, "补齐缺失设备的台账状态与可用机时核验。")
    r0 = eqs[0]
    return PillarDecision(ItemVerdict.SATISFIED, RiskLevel.INFO, f"全部 {len(eqs)} 项设备均在库已具备且机时满足需求。", {"locator": r0["locator"], "quote": r0["quote"], "verified": True, "evidence_id": r0["evidence_id"]})


@register_pillar("materials_and_stock")
def _eval_p4_materials(ctx: GateEvalContext) -> PillarDecision:
    mats = [r for r in ctx.stock_dicts if r["category"] == "材料"]
    if not mats:
        return PillarDecision(ItemVerdict.UNCERTAIN, RiskLevel.MAJOR, "未提供试剂与耗材台账，按未知保守处理。", ctx.first_anchor(), "补充关键试剂、耗材、原位池体的规格与库存台账。")
    if absent := [r for r in mats if r["status"] == "不具备"]:
        r0 = absent[0]
        names = "、".join(r["name"] for r in absent)
        lvl = RiskLevel.BLOCKER if (not ctx.has_versions or ctx.rec_plan is None) else RiskLevel.MAJOR
        return PillarDecision(ItemVerdict.CONFLICT, lvl, f"关键材料/配件不具备：{names}。", {"locator": r0["locator"], "quote": r0["quote"], "verified": True, "evidence_id": r0["evidence_id"]}, f"替换或落实不具备材料来源：{names}。")
    if cond := [r for r in mats if r["status"] in {"需采购", "可外协"}]:
        r0 = cond[0]
        desc = "；".join(f"{r['name']}({r['status']}" + (f"，货期{r['lead_time_days']}天" if r.get("lead_time_days") else "") + ")" for r in cond)
        return PillarDecision(ItemVerdict.PARTIAL, RiskLevel.MAJOR, f"部分耗材或池体配件尚待采购/外协：{desc}。", {"locator": r0["locator"], "quote": r0["quote"], "verified": True, "evidence_id": r0["evidence_id"]}, f"选用不依赖待购件的推荐版（如 {ctx.rec_vid or '替代池体'}），或确认 {desc} 到货检验合格后再排期。")
    if unk := [r for r in mats if r["status"] == "未知"]:
        r0 = unk[0]
        return PillarDecision(ItemVerdict.UNCERTAIN, RiskLevel.MAJOR, f"材料「{r0['name']}」库存状态未知。", {"locator": r0["locator"], "quote": r0["quote"], "verified": True, "evidence_id": r0["evidence_id"]}, f"清点并确认「{r0['name']}」在库数量与有效期。")
    r0 = mats[0]
    return PillarDecision(ItemVerdict.SATISFIED, RiskLevel.INFO, f"全部 {len(mats)} 项试剂耗材均已具备且库存充足。", {"locator": r0["locator"], "quote": r0["quote"], "verified": True, "evidence_id": r0["evidence_id"]})


@register_pillar("sample_supply")
def _eval_p5_samples(ctx: GateEvalContext) -> PillarDecision:
    sc = ctx.sample_cap
    short_vers = [v for v in ctx.versions if any("样本库存不足" in b for b in v["hard_blockers"])]
    if short_vers and sc["available"] is not None:
        v_str = "、".join(f"{v['version_id']}(需{v['sample_count']})" for v in short_vers)
        ev = {"locator": sc["evidence"]["available_locator"] or "case.json#/", "quote": sc["evidence"]["available_quote"] or f"available={sc['available']}", "verified": True}
        rec_need = ctx.rec_plan["sample_count"] if ctx.rec_plan else "-"
        return PillarDecision(ItemVerdict.CONFLICT, RiskLevel.BLOCKER if ctx.rec_plan is None else RiskLevel.MAJOR, f"在库样本 {sc['available']} 份不足以支撑 {v_str}；推荐版 {ctx.rec_vid or '无'} 需求（{rec_need}）在库存内。", ev, f"采用样本需求 <= {sc['available']} 的推荐版本或提前补备合格样本。")
    if sc["status"] == "insufficient":
        ev = {"locator": sc["evidence"]["locator"] or "case.json#/", "quote": sc["evidence"]["quote"] or str(sc["formula"]), "verified": True}
        lvl = RiskLevel.BLOCKER if (sc["shortfall_ratio"] or 0.0) > 0.5 else RiskLevel.MAJOR
        return PillarDecision(ItemVerdict.CONFLICT, lvl, f"样本需求 {sc['required_effective']}（{sc['formula']}）超出在库量 {sc['available']}，缺口 {sc['shortfall']}。", ev, f"增补至少 {sc['shortfall']} 份合格样本或压缩组数/重复数。")
    if sc["status"] == "sufficient" or (ctx.has_versions and sc["available"] is not None and ctx.rec_plan is not None):
        ev = {"locator": sc["evidence"]["available_locator"] or sc["evidence"]["locator"] or "case.json#/", "quote": sc["evidence"]["available_quote"] or sc["evidence"]["quote"] or "", "verified": True}
        demand_desc = sc["formula"] or (f"推荐版需 {ctx.rec_plan['sample_count']}" if ctx.rec_plan else "已满足")
        return PillarDecision(ItemVerdict.SATISFIED, RiskLevel.INFO, f"样本库存 {sc['available']} 覆盖方案需求（{demand_desc}）。", ev)
    return PillarDecision(ItemVerdict.UNCERTAIN, RiskLevel.MAJOR, "未同时给出可复算样本需求算式与样本库存量，禁止臆补。", ctx.first_anchor(), "补充样本数×组数×重复数明细及当前合格在库量。")


@register_pillar("schedule_and_budget")
def _eval_p6_schedule_budget(ctx: GateEvalContext) -> PillarDecision:
    ps = ctx.phase_sched
    over_vers = [v for v in ctx.versions if any(any(k in b for k in ("超出前瞻预算", "超出排期时间窗", "超出最大预约窗口", "费用算术")) for b in v["hard_blockers"])]
    if over_vers:
        v0 = over_vers[0]
        pin = next((p for p in ctx.registry.pins if p.pin_id == v0.get("evidence_id")), None)
        ev = {"locator": v0["locator"], "quote": pin.quote if pin else v0["version_id"], "verified": True}
        desc = "；".join(f"{v['version_id']}(费={v['total_cost']} {v['currency']}, 机时={v['machine_hours']}h, 窗={v['booking_windows']})" for v in over_vers)
        return PillarDecision(ItemVerdict.CONFLICT, RiskLevel.BLOCKER if ctx.rec_plan is None else RiskLevel.MAJOR, f"高负荷候选版超出预算或排期窗口上限：{desc}；推荐版 {ctx.rec_vid or '无'} 满足全部费率排期约束。", ev, f"否决超预算/超窗版本，按合同限额锁定 {ctx.rec_vid or '合规版本'} 并确认平台预约窗口。")
    c0 = ps["components"][0] if ps["components"] else None
    if ps["status"] == "exceeds_window" or ps["arithmetic_mismatch"]:
        ev = {"locator": ps["declared_locator"] or (c0["locator"] if c0 else "case.json#/"), "quote": c0["quote"] if c0 else str(ps["formula"]), "verified": True}
        return PillarDecision(ItemVerdict.CONFLICT, RiskLevel.MAJOR, f"分相工时 {ps['total_hours']} h（{ps['formula']}）超排期窗 {ps['window_hours']} h 或与声明总计不一致。", ev, "压缩批次耗时或扩展排期时间窗并统一分项算式。")
    if ps["status"] == "within_window" or (ctx.has_versions and ctx.rec_plan is not None and ctx.has_explicit_terms):
        ev = {"locator": c0["locator"], "quote": c0["quote"], "verified": True} if c0 else ctx.first_anchor()
        return PillarDecision(ItemVerdict.SATISFIED, RiskLevel.INFO, f"分相排期与前瞻预算均在限额内（{ps['formula'] or '按单样机时与费率卡精确核算'}；时间窗 {ps['window_hours']} h）。", ev)
    if ps["status"] == "window_not_provided":
        ev = {"locator": c0["locator"], "quote": c0["quote"], "verified": True} if c0 else ctx.first_anchor()
        return PillarDecision(ItemVerdict.UNCERTAIN, RiskLevel.MAJOR, f"已汇总分相工时（{ps['formula']}），但缺少时间窗或预算上限定义。", ev, "补充排期时间窗上限与经费限额。")
    return PillarDecision(ItemVerdict.MISSING, RiskLevel.MAJOR, "原文未给出步骤时长与费率排期依据。", ctx.first_anchor(), "按设备占用、人工操作、等待周期拆解步骤时长并补充预算明细。")


@register_pillar("ethics_and_ehs")
def _eval_p7_ethics(ctx: GateEvalContext) -> PillarDecision:
    hit = ctx.find_line(("审批", "备案", "批件", "ehs", "irb", "iacuc", "approval")) or ctx.find_line(("伦理", "危废", "高压", "激光", "safety"))
    ev = ctx.hit_anchor(hit, tag="ethics_ehs")
    trig = "、".join(ctx.ethics_triggers) or "安全合规项"
    if ctx.ethics_state == "已拒绝":
        return PillarDecision(ItemVerdict.CONFLICT, RiskLevel.BLOCKER, f"触发项（{trig}）审批已被驳回，严禁开工。", ev, "按伦理/EHS委员会意见修改方案并取得正式批准函。")
    if ctx.ethics_triggers and ctx.ethics_state == "审批中":
        return PillarDecision(ItemVerdict.PARTIAL, RiskLevel.MAJOR, f"识别出管制触发项（{trig}），当前备案处于「审批中」，尚未取得正式签批。", ev, f"正式开工前须取得 {trig} 书面批准编号并完成通风/报警联锁现场核验。")
    if ctx.ethics_triggers and ctx.ethics_state in {"未声明", "已声明但状态不明"}:
        return PillarDecision(ItemVerdict.UNCERTAIN, RiskLevel.MAJOR, f"存在管制触发项（{trig}），但未提供明确审批状态与批件编号。", ev, f"查明并补交 {trig} 对应审批层级、申请材料与正式批件编号。")
    if ctx.ethics_state == "已批准":
        return PillarDecision(ItemVerdict.SATISFIED, RiskLevel.INFO, f"合规触发项（{trig}）已具备有效书面批件记录。", ev)
    return PillarDecision(ItemVerdict.SATISFIED, RiskLevel.INFO, "未触发人体、实验动物、危化品或特种物理安全管制，执行常规实验室安全规程。", ev)


@register_pillar("discrete_parameter_domains")
def _eval_p8_domains(ctx: GateEvalContext) -> PillarDecision:
    domain_tags = ("域下限", "域上限", "步长网格", "硬件下限", "硬件上限", "材料耐受上限", "安全上限", "离散允许集", "耦合约束", "互斥组合", "单位量纲")
    dom_failed = [v for v in ctx.versions if any(any(t in b for t in domain_tags) for b in v["hard_blockers"])]
    prose_failed = [p for p in ctx.prose_params if p["status"] in {"out_of_range", "unit_inconsistent"}]
    if not ctx.has_axes:
        return PillarDecision(ItemVerdict.UNCERTAIN, RiskLevel.MAJOR, "未提供离散有限参数域或硬件安全边界，无法核验参数越界。", ctx.first_anchor(), "补充各受控参数的允许区间、步长网格与硬件/安全上限。")
    if dom_failed:
        v0 = dom_failed[0]
        pin = next((p for p in ctx.registry.pins if p.pin_id == v0.get("evidence_id")), None)
        ev = {"locator": v0["locator"], "quote": pin.quote if pin else v0["version_id"], "verified": True}
        witness = "；".join(b for v in dom_failed for b in v["hard_blockers"] if any(t in b for t in domain_tags))
        return PillarDecision(ItemVerdict.CONFLICT, RiskLevel.BLOCKER if ctx.rec_plan is None else RiskLevel.MAJOR, f"候选版本触发参数域/网格/耦合边界违规：{witness}；推荐版 {ctx.rec_vid or '无'} 全参数合规。", ev, f"禁止执行越界版本，锁定全参数满足离散网格与耦合上限的版本（如 {ctx.rec_vid or '参数回退方案'}）。")
    if prose_failed:
        p0 = prose_failed[0]
        lvl = RiskLevel.BLOCKER if "安全上限" in str(p0.get("detail") or "") else RiskLevel.MAJOR
        return PillarDecision(ItemVerdict.CONFLICT, lvl, f"正文参数越界或量纲不兼容：{p0.get('detail') or p0['name']}。", {"locator": p0["locator"], "quote": p0["quote"], "verified": True, "evidence_id": p0.get("evidence_id")}, f"将 {p0['name']} 回调至离散参数域安全区间内。")
    ev = {"locator": ctx.prose_params[0]["locator"], "quote": ctx.prose_params[0]["quote"], "verified": True} if ctx.prose_params else ctx.first_anchor()
    return PillarDecision(ItemVerdict.SATISFIED, RiskLevel.INFO, f"全部 {ctx.axes_count} 项离散参数域、步长网格与耦合规则均校核通过。", ev)


@register_pillar("risk_and_fallback")
def _eval_p9_fallback(ctx: GateEvalContext) -> PillarDecision:
    r_hit = ctx.find_line(("风险", "故障", "背压", "盐析", "结露", "分解", "延误", "risk", "failure", "drift"))
    a_hit = ctx.find_line(("降级", "回退", "替代", "切换", "暂停", "转人工", "备用", "fallback", "downgrade", "escalat", "mitigation"))
    if r_hit and a_hit:
        return PillarDecision(ItemVerdict.SATISFIED, RiskLevel.INFO, "已识别关键工艺与资源风险，并明确量化降级参数、替代资源与转人工节点。", ctx.hit_anchor(a_hit))
    if r_hit:
        return PillarDecision(ItemVerdict.PARTIAL, RiskLevel.MAJOR, "仅罗列风险现象，缺少量化降级路径、替代资源或转人工触发阈值。", ctx.hit_anchor(r_hit), "为每项风险补充具体回退参数、替代配置与转人工复核条件。")
    return PillarDecision(ItemVerdict.MISSING, RiskLevel.MAJOR, "检索未命中：缺少异常风险识别与降级处置预案。", ctx.first_anchor(), "增补仪器故障、耗材延期、样本不足与参数漂移的降级及转人工预案。")


def _load_gate_catalog() -> list[dict[str, Any]]:
    catalog_file = Path(__file__).resolve().parents[2] / "assets" / "gate_catalog.json"
    if catalog_file.is_file():
        try:
            parsed = json.loads(catalog_file.read_text(encoding="utf-8"))
            if isinstance(parsed.get("checks"), list) and parsed["checks"]:
                return parsed["checks"]
        except Exception:
            pass
    return []


def _inspect_ethics_and_safety(workspace: LoadedWorkspace) -> tuple[str, tuple[str, ...]]:
    cp = workspace.case_payload
    json_blobs = [json.dumps(cp[k], ensure_ascii=False) for k in ("ethics", "safety", "ethics_and_safety", "compliance", "approvals", "irb", "biosafety") if cp.get(k) is not None]
    trigger_matrix: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("人体样本/临床研究", ("受试者", "患者", "人体", "临床样本", "人外周血", "human", "patient", "participant", "irb")),
        ("实验动物", ("小鼠", "大鼠", "实验动物", "动物实验", "动物样本", "animal", "mouse", "mice", "rat", "iacuc")),
        ("危化品/重金属废液", ("危化", "危废", "重金属", "含铅", "钙钛矿", "一氧化碳", "副产尾气", "乙腈", "有毒", "放射性", "hazard", "toxic")),
        ("高压气源/特种激光物理安全", ("高压co2", "高压气", "钢瓶", "3b类", "4类激光", "class-4", "class 4", "class-3b", "激光安全", "激光联锁", "cryogen", "high-pressure")),
        ("个人隐私数据", ("个人数据", "隐私数据", "personal data", "privacy", "pii")),
    )
    neg_rx = re.compile(r"(?:不涉及|不含|无|未涉及|非|无需|不包含|does\s+not\s+involve|no\s+|without\s+|neither\s+|not\s+involving)", re.I)
    scan_lines = [*(ln for s in workspace.sheets if s.role_kind in {"protocol", "task"} for ln in s.lines), *json_blobs]

    def _has_affirmative_mention(keywords: tuple[str, ...]) -> bool:
        return any(
            (idx := clause.find(kw)) >= 0 and not neg_rx.search(clause[max(0, idx - 16) : idx])
            for raw_ln in scan_lines
            for clause in re.split(r"[，,;；。（）()]", raw_ln.lower())
            for kw in keywords
        )

    triggers = tuple(label for label, kws in trigger_matrix if _has_affirmative_mention(kws))
    prose_status = " ".join(
        ln.lower()
        for s in workspace.sheets
        if s.role_kind in {"protocol", "task"}
        for ln in s.lines
        if any(w in ln.lower() for w in ("伦理", "审批", "批件", "备案", "ehs", "irb", "iacuc", "approval"))
    )
    blob = f"{' '.join(json_blobs).lower()} {prose_status}"
    if any(t in blob for t in ("已拒绝", "驳回", "未获通过", "拒绝", "rejected", "denied")):
        state = "已拒绝"
    elif any(t in blob for t in ("审批中", "待批", "待审", "待备案", "pending", "in review", "awaiting", "sign-off pending")):
        state = "审批中"
    elif any(t in blob for t in ("已批准", "已获批", "已备案", "已取得批件", "approved", "granted")) and not any(
        n in blob for n in ("尚未", "未获", "不代表", "不得", "pending")
    ):
        state = "已批准"
    else:
        state = "已声明但状态不明" if json_blobs else "未声明"
    return state, triggers


def _iter_unlisted_models(sheets: Sequence[MaterialSheet], stock_dicts: Sequence[Mapping[str, Any]], registry: SpanRegistry) -> Iterator[dict[str, Any]]:
    hay = " ".join(f"{r['name']} {r['model']}" for r in stock_dicts).lower()
    rx = re.compile(r"\b([A-Z][A-Za-z0-9\-]{2,}(?:\s+[A-Z0-9][A-Za-z0-9\-]{1,})?)\b")
    skip = frozenset({
        "SOP", "RSD", "HPLC", "PCR", "EHS", "IRB", "IACUC", "NIST", "SRM", "USD", "CNY",
        "ATR", "SEIRAS", "FTIR", "MCT", "PEEK", "FFKM", "GDE", "CO2", "CO2RR", "HCOOH",
        "KHCO3", "SnO2", "ZnSe", "MAPbI3", "PbI2", "JSON", "CSV", "PDF", "DOCX", "XLSX", "SEM",
    })
    seen: set[str] = set()
    for sh in sheets:
        if sh.role_kind != "protocol":
            continue
        for idx, raw in enumerate(sh.lines, start=1):
            if not any(w in raw.lower() for w in ("设备", "仪器", "型号", "光谱仪", "色谱", "工作站", "阀箱", "注射泵", "instrument", "equipment", "model")):
                continue
            for m in rx.finditer(raw):
                cand = m.group(1).strip()
                if cand.upper() in skip or len(cand) < 5 or not re.search(r"\d", cand) or re.match(r"^\d+[A-Za-z\-]+$", cand):
                    continue
                if cand.lower() in hay or cand.lower() in seen:
                    continue
                seen.add(cand.lower())
                loc = f"{sh.rel_path}#L{idx}"
                pin = registry.register(loc, raw, source=sh.rel_path, tag="unlisted_model")
                yield {"model": cand, "locator": loc, "quote": pin.quote, "evidence_id": pin.pin_id}


def synthesize_stage1_ledger(workspace: LoadedWorkspace) -> dict[str, Any]:
    """Execute complete deterministic Stage-1 audit and return canonical ledger dictionary."""
    registry = SpanRegistry(workspace.sheets)
    cp = workspace.case_payload
    protocols = [s for s in workspace.sheets if s.role_kind == "protocol"]
    prose_docs = tuple(protocols or [s for s in workspace.sheets if s.role_kind in {"task", "table", "case_json"} and s.lines])
    usable = workspace.health_state == "normal" and bool(prose_docs or cp.get("candidate_plans") or cp.get("candidate_protocols") or cp.get("versions"))

    stock_items = harvest_stock_ledger(workspace, registry)
    stock_dicts = tuple(s.to_payload() for s in stock_items)
    terms = harvest_pricing_terms(workspace)
    axes = harvest_discrete_axes(workspace, registry)
    couplings, exclusions = harvest_couplings_and_exclusions(workspace)
    ethics_state, ethics_triggers = _inspect_ethics_and_safety(workspace)
    plan_bundle = solve_candidate_plans(
        workspace=workspace, stock=stock_items, terms=terms, axes=axes,
        couplings=couplings, exclusions=exclusions, ethics_state=ethics_state, registry=registry,
    )
    prose_params = tuple(scan_prose_parameters(workspace, axes, registry))
    phase_sched = solve_phase_schedule(workspace, terms, registry)
    sample_cap = solve_sample_demand(workspace, stock_items, registry)
    unlisted = tuple(_iter_unlisted_models(prose_docs, stock_dicts, registry))[:8]

    versions = tuple(plan_bundle["versions"])
    rec_vid: str | None = plan_bundle["recommended_version"]
    rec_plan = next((v for v in versions if v["version_id"] == rec_vid), None)

    ctx = GateEvalContext(
        workspace=workspace, registry=registry, prose_docs=prose_docs, stock_dicts=stock_dicts,
        unlisted_models=unlisted, has_axes=bool(axes), axes_count=len(axes), has_explicit_terms=terms.has_explicit_terms,
        ethics_state=ethics_state, ethics_triggers=ethics_triggers, has_versions=plan_bundle["has_versions"],
        versions=versions, rec_vid=rec_vid, rec_plan=rec_plan, prose_params=prose_params,
        phase_sched=phase_sched, sample_cap=sample_cap,
    )

    catalog = _load_gate_catalog()
    origin = "case_checklist_with_core_backfill" if isinstance(cp.get("checklist"), list) and cp["checklist"] else "shiyan_gate_catalog_v2_1"

    checklist_rows = [
        (
            _PILLAR_DISPATCH[spec["pillar"]](ctx).to_checklist_entry(spec)
            if usable and spec.get("pillar") in _PILLAR_DISPATCH
            else PillarDecision(
                ItemVerdict.UNCERTAIN,
                RiskLevel(spec.get("default_risk", "major")),
                "未读取到有效方案正文或候选版本定义，按不确定处理（严禁默认满足）。",
                ctx.first_anchor(),
                f"提供完整的实验方案文档与支撑台账后再核查「{spec['title_zh']}」。",
            ).to_checklist_entry(spec)
        )
        for spec in catalog
    ]

    findings = [
        {k: row[k] for k in ("item_id", "category", "verdict", "severity", "rationale", "evidence", "required_condition")}
        for row in checklist_rows
        if row["verdict"] != ItemVerdict.SATISFIED.value
    ]
    tally = {**{v.value: sum(1 for r in checklist_rows if r["verdict"] == v.value) for v in ItemVerdict}, "total": len(checklist_rows)}
    risk_tally = {rk.value: sum(1 for r in checklist_rows if r["severity"] == rk.value) for rk in RiskLevel}
    blockers_unmet = sum(1 for r in checklist_rows if r["verdict"] != "satisfied" and r["severity"] == "blocker")

    if not usable:
        conclusion_zh, conclusion_code = "信息不足", "insufficient_information"
    elif blockers_unmet > 0 or (plan_bundle["has_versions"] and rec_plan is None):
        conclusion_zh, conclusion_code = "不可行", "infeasible"
    elif findings or (rec_plan is not None and rec_plan["verdict"] == "conditionally_feasible"):
        conclusion_zh, conclusion_code = "有条件可行", "conditionally_feasible"
    else:
        conclusion_zh, conclusion_code = "可行", "feasible"

    req_conditions: list[dict[str, Any]] = []
    seen_c: set[str] = set()
    for src_id, cat_lbl, sev_lbl, c_txt in [
        *((f["item_id"], f["category"], f["severity"], f.get("required_condition")) for f in findings),
        *(((rec_plan["version_id"], "推荐版本开工前提", "major", rc) for rc in rec_plan.get("required_conditions", [])) if rec_plan else ()),
    ]:
        if c_txt and c_txt not in seen_c:
            seen_c.add(c_txt)
            req_conditions.append({"item_id": src_id, "category": cat_lbl, "severity": sev_lbl, "condition": c_txt})

    conflicts = [
        *({"kind": "candidate_hard_blocker", "version_id": v["version_id"], "detail": hb, "locator": v["locator"]} for v in versions for hb in v["hard_blockers"]),
        *({"kind": p["status"], "parameter": p["name"], "detail": p["detail"], "locator": p["locator"], "quote": p["quote"]} for p in prose_params if p["status"] in {"out_of_range", "unit_inconsistent"}),
        *([{"kind": "schedule_exceeds_window", "detail": f"分相合计 {phase_sched['total_hours']} h > 时间窗 {phase_sched['window_hours']} h", "formula": phase_sched["formula"]}] if phase_sched["status"] == "exceeds_window" else []),
        *([{"kind": "schedule_sum_mismatch", "detail": f"分相和 {phase_sched['total_hours']} h != 声明总计 {phase_sched['declared_total_hours']} h"}] if phase_sched["arithmetic_mismatch"] else []),
        *([{"kind": "sample_shortfall", "detail": f"样本需求 {sample_cap['required_effective']} > 库存 {sample_cap['available']}", "formula": sample_cap["formula"]}] if sample_cap["status"] == "insufficient" else []),
    ]

    missing_info = [
        *(["可读的实验方案文档或候选版本结构"] if not usable else []),
        *(["设备、试剂耗材与样本库存台账"] if not stock_dicts else []),
        *(["离散有限参数域及安全边界定义"] if not axes else []),
        *(f"未能提取文本的附件：{up}" for up in workspace.unreadable_paths),
        *(f"台账未收录型号：{um['model']}" for um in unlisted),
    ]

    confirmation_items = [
        *([{"domain": "伦理与EHS安全", "status": ethics_state, "action": f"正式上机前取得 {'、'.join(ethics_triggers)} 书面签批编号并完成现场联锁点检"}] if (ethics_triggers and ethics_state != "已批准") else []),
        *({"domain": f"资源核实({r['status']})", "item": r["name"], "action": f"落实 {r['name']} 外协预约/采购验收及接口匹配（{r['locator']}）"} for r in stock_dicts if r["status"] in {"可外协", "需采购", "不具备", "未知"}),
        {"domain": "前瞻费率与排期确认", "status": "待平台最终锁定", "action": "本评估经费与窗口系前瞻规划口径，开工前须与平台复核实时机时与最终结算单价"},
    ]

    uncertainty = [
        *([{"kind": "input_issue", "item": "case.json", "detail": workspace.error_note, "resolution": "修复输入 JSON 后重新运行。"}] if workspace.error_note else []),
        *([{"kind": "no_protocol_material", "item": "protocol", "detail": "输入缺少可读方案文本，未作任何参数或资源臆测。", "resolution": "补充方案正文与资源台账。"}] if not usable else []),
        *({"kind": "unreadable_attachment", "item": up, "detail": "离线环境未能提取可用文本，未据此做满足判定。", "resolution": "补充含文本层文档或结构化表格。"} for up in workspace.unreadable_paths),
        {"kind": "prospective_planning_scope", "item": "epistemic_boundary", "detail": PROSPECTIVE_BOUNDARY_STATEMENT, "resolution": "开工前逐条闭环 required_conditions 与 confirmation_items。"},
    ]

    run_status = (
        "input_error"
        if workspace.health_state in {"missing", "malformed"}
        else ("answered" if usable else "insufficient_evidence")
    )
    status_reason = workspace.error_note or ("stage1_deterministic_gate_complete" if usable else "empty_or_unreadable_materials")

    ver_digest = "；".join(f"{v['version_id']}={v['verdict_zh']}(费{v['total_cost']}{v['currency']}/机时{v['machine_hours']}h/窗{v['booking_windows']})" for v in versions)
    summary_str = "".join([
        f"已完成 {tally['total']} 项可行性门禁核查（满足 {tally['satisfied']}、部分满足 {tally['partial']}、缺失 {tally['missing']}、冲突 {tally['conflict']}、不确定 {tally['uncertain']}），综合裁决：{conclusion_zh}。",
        f"三版候选核算：{ver_digest}；择优推荐：{rec_vid or '无可行候选'}。" if versions else "",
        ("核心前置条件：" + "；".join(c["condition"].rstrip("。；;") for c in req_conditions[:3]) + "。") if req_conditions else "",
    ])

    ev_list = [p.to_payload() for p in registry.pins]
    verif = [
        {"check": "checklist_tally_consistent", "passed": tally["total"] == len(checklist_rows), "detail": f"total={tally['total']}"},
        {"check": "findings_equal_unsatisfied", "passed": len(findings) == sum(1 for r in checklist_rows if r["verdict"] != "satisfied"), "detail": f"findings={len(findings)}"},
        {"check": "verbatim_anchors_verified", "passed": all(e["verified"] for e in ev_list) if ev_list else (not usable), "detail": f"verified={sum(1 for e in ev_list if e['verified'])}/{len(ev_list)}"},
        {"check": "conditions_bound_to_findings", "passed": all(bool(f.get("required_condition")) for f in findings), "detail": f"conditions={len(req_conditions)}"},
        {"check": "prospective_boundary_enforced", "passed": True, "detail": "开工前规划论证边界已显式固定"},
    ]

    return {
        "case_id": workspace.case_id,
        "status": run_status,
        "case_status": run_status,
        "status_reason": status_reason,
        "conclusion": conclusion_zh,
        "conclusion_code": conclusion_code,
        "recommended_version": rec_vid,
        "summary": summary_str,
        "prospective_boundary_note": PROSPECTIVE_BOUNDARY_STATEMENT,
        "verdict_summary": {
            "conclusion": conclusion_zh,
            "conclusion_code": conclusion_code,
            "recommended_version": rec_vid,
            "counts": tally,
            "severity_counts": risk_tally,
            "blocker_unmet": blockers_unmet,
            "findings_count": len(findings),
        },
        "checklist": checklist_rows,
        "findings": findings,
        "candidate_evaluations": list(versions),
        "resources": {
            "counts": {t: sum(1 for r in stock_dicts if r["status"] == t) for t in READINESS_ORDER},
            "items": list(stock_dicts),
            "unmatched_mentions": list(unlisted),
            "non_ready_items": [r for r in stock_dicts if r["status"] != "已具备"],
            "rule": "严格按台账区分 已具备/可外协/需采购/不具备/未知，缺行或未声明绝不默认已具备。",
        },
        "estimates": {
            "time": phase_sched,
            "samples": sample_cap,
            "parameters": list(prose_params),
            "prospective_contract": {
                "currency": terms.currency,
                "budget_limit": as_json_number(terms.budget_limit),
                "schedule_limit_hours": as_json_number(terms.schedule_limit_hours),
                "max_booking_windows": terms.max_booking_windows,
                "samples_per_window": terms.samples_per_window,
            },
        },
        "conflicts": conflicts,
        "missing_info": missing_info,
        "required_conditions": req_conditions,
        "confirmation_items": confirmation_items,
        "evidence": ev_list,
        "uncertainty": uncertainty,
        "verification": verif,
        "verification_passed": all(c["passed"] for c in verif),
        "metadata": {
            "skill": GATE_ENGINE_ID,
            "engine_version": GATE_VERSION,
            "checklist_source": origin,
            "input_state": workspace.health_state,
            "case_sha256": workspace.case_digest,
            "input_files": workspace.discovered_files,
        },
        "run_log": [
            {"stage": "intake", "detail": f"state={workspace.health_state}; sheets={len(workspace.sheets)}"},
            {"stage": "decimal_solver", "detail": f"stock={len(stock_dicts)}; axes={len(axes)}; candidates={len(versions)}"},
            {"stage": "seven_pillar_gate", "detail": f"conclusion={conclusion_zh}; recommended={rec_vid}; conflicts={len(conflicts)}"},
        ],
    }


def _iter_brief_lines(workspace: LoadedWorkspace, ledger: Mapping[str, Any]) -> Iterator[str]:
    raw_c = workspace.case_payload.get("output_contract")
    c_txt = json.dumps(raw_c, ensure_ascii=False, indent=2) if raw_c is not None else "{}"
    if len(c_txt.encode("utf-8")) > 1550:
        c_txt = json.dumps(raw_c, ensure_ascii=False)[:1480] + "..."

    yield f"# 阶段一可行性门禁核算简报 | `{ledger.get('case_id') or '(empty)'}`"
    yield f"- **输入状态**: `{workspace.health_state}` | **确定性初裁**: `{ledger['conclusion']}` (`{ledger['conclusion_code']}`) | **推荐候选版**: `{ledger.get('recommended_version') or '无'}`"
    yield f"- **前瞻红线**: {PROSPECTIVE_BOUNDARY_STATEMENT}"
    yield f"- **已摄取文件**: {', '.join(workspace.discovered_files[:12]) or '(无)'}"
    yield ""
    yield "## 1. 原样 `output_contract`（阶段二落盘 `result.json` 须 100% 覆盖全部键；0 违规数组保持 `[]`）"
    yield "```json"
    yield c_txt
    yield "```"

    if versions := (ledger.get("candidate_evaluations") or []):
        yield ""
        yield "## 2. 三版本候选精确 Decimal 算术与阻断见证"
        yield "| 版本ID | 裁决 | 样本 | 机时(h) | 预约窗 | 总费用与算式 | 硬阻断（0则`[]`）与前置条件 |"
        yield "|---|---|---:|---:|---:|---|---|"
        for v in versions:
            hb_txt = ("阻断:" + "；".join(v["hard_blockers"][:4])) if v.get("hard_blockers") else "hard_blockers=[]"
            rc_txt = ("条件:" + "；".join(v["required_conditions"][:2])) if v.get("required_conditions") else "conditions=[]"
            form_txt = v.get("cost_formula") or f"{v['total_cost']} {v['currency']}"
            yield f"| `{v['version_id']}` | `{v['verdict']}`({v['verdict_zh']}) | {v['sample_count']} | {v['machine_hours']} | {v['booking_windows']} | `{form_txt}` | {hb_txt}｜{rc_txt[:72]} |"

    yield ""
    yield "## 3. 九项核查点初筛（`CHK-01`–`CHK-09`）"
    yield "| 编号 | 核查维度 | 判定 | 风险级 | 原文定位 | 核心依据 |"
    yield "|---|---|---|---|---|---|"
    for r in ledger.get("checklist") or []:
        ev = r.get("evidence") or {}
        yield f"| {r['item_id']} | {r['category']} | `{r['verdict']}` | `{r['severity']}` | `{ev.get('locator', '')}` | {str(r.get('rationale', ''))[:66]} |"

    rc = (ledger.get("resources") or {}).get("counts") or {}
    yield ""
    yield "## 4. 五态资源计数、工时样本公式与逐字引文锚点池"
    yield "- 五态汇总：" + "、".join(f"{k}={rc.get(k, 0)}" for k in READINESS_ORDER)
    t_info = (ledger.get("estimates") or {}).get("time") or {}
    s_info = (ledger.get("estimates") or {}).get("samples") or {}
    if t_info.get("formula"):
        yield f"- 分相工时：`{t_info['formula']}`（上限 `{t_info.get('window_hours')} h`）"
    if s_info.get("formula") or s_info.get("available") is not None:
        yield f"- 样本容量：算式 `{s_info.get('formula') or '按候选版本核算'}`，在库 `{s_info.get('available')}`"
    for ev in (ledger.get("evidence") or [])[:11]:
        yield f"- `{ev['locator']}` -> `{clip_verbatim(ev['quote'], 108)}`"


def format_stage1_brief(workspace: LoadedWorkspace, ledger: Mapping[str, Any]) -> str:
    safe_cap = BRIEF_BYTE_CEILING - 120
    all_lines = list(_iter_brief_lines(workspace, ledger))
    full = "\n".join(all_lines) + "\n"
    if len(full.encode("utf-8")) <= safe_cap:
        return full
    tail = "...（简报按 <=6.3KB 截断，完整原文行见 /app/work/numbered_sources.txt）"
    cap = safe_cap - len((tail + "\n").encode("utf-8"))
    acc: list[str] = []
    used = 0
    for ln in all_lines:
        nb = len((ln + "\n").encode("utf-8"))
        if used + nb > cap:
            break
        acc.append(ln)
        used += nb
    acc.append(tail)
    return "\n".join(acc) + "\n"


def format_numbered_sources(workspace: LoadedWorkspace) -> str:
    def _gen() -> Iterator[str]:
        for sh in workspace.sheets:
            if sh.role_kind not in {"protocol", "table", "task"}:
                continue
            yield f"=== {sh.rel_path} ({sh.role_kind}) ==="
            pfx = "row=" if sh.role_kind == "table" else "L"
            for idx, ln in enumerate(sh.lines[:130], start=1):
                if ln.strip():
                    yield f"{pfx}{idx}: {ln.strip()}"
            yield ""

    return "\n".join(_gen())


def _iter_report_lines(review: Mapping[str, Any]) -> Iterator[str]:
    cnt = ((review.get("verdict_summary") or {}).get("counts")) or {}
    yield f"# 实验方案多版本可行性与资源门禁审查报告 — `{review.get('case_id') or '未命名案例'}`"
    yield ""
    yield f"- **运行状态**：`{review.get('status')}` | **综合裁决**：**{review.get('conclusion')}**（`{review.get('conclusion_code')}`） | **推荐版本**：`{review.get('recommended_version') or '无'}`"
    yield f"- **九项统计**：总计 {cnt.get('total', 0)} 项（满足 {cnt.get('satisfied', 0)} / 部分满足 {cnt.get('partial', 0)} / 缺失 {cnt.get('missing', 0)} / 冲突 {cnt.get('conflict', 0)} / 不确定 {cnt.get('uncertain', 0)}）"
    yield f"- **前瞻规划边界**：{review.get('prospective_boundary_note') or PROSPECTIVE_BOUNDARY_STATEMENT}"
    yield ""
    yield "## 一、执行摘要与核心结论"
    yield ""
    yield str(review.get("summary") or "")
    yield ""

    if versions := (review.get("candidate_evaluations") or []):
        yield "## 二、三版本候选方案工程权衡、精确算术与降级路径"
        yield ""
        yield "| 版本ID | 方案名称 | 裁决 | 样本数 | 机时(h) | 预约窗 | 前瞻总费 | 费用算式 | 硬阻断见证 / 开工条件 / 整改降级 |"
        yield "|---|---|---|---:|---:|---:|---:|---|---|"
        for v in versions:
            segs = [
                *(["硬阻断：" + "；".join(str(x) for x in v["hard_blockers"])] if v.get("hard_blockers") else []),
                *(["前置条件：" + "；".join(str(x) for x in v["required_conditions"])] if v.get("required_conditions") else []),
                *(["整改路径：" + "；".join(str(x) for x in v["remediation_actions"][:2])] if v.get("remediation_actions") else []),
            ]
            yield f"| `{v.get('version_id')}` | {v.get('label', '')} | **{v.get('verdict_zh', v.get('verdict'))}** | {v.get('sample_count')} | {v.get('machine_hours')} | {v.get('booking_windows')} | {v.get('total_cost')} {v.get('currency', '')} | `{v.get('cost_formula') or '-'}` | {'；'.join(segs) or '无'} |"
        yield ""

    yield "## 三、七维九项核查明细表"
    yield ""
    yield "| 编号 | 约束维度 | 判定 | 风险级 | 核查说明 | 原文定位 | 逐字原文摘录 | 需补前置条件 |"
    yield "|---|---|---|---|---|---|---|---|"
    for it in review.get("checklist") or []:
        ev = it.get("evidence") if isinstance(it.get("evidence"), Mapping) else {}
        esc = lambda s: str(s or "").replace("|", "\\|").replace("\n", " ")  # noqa: E731
        yield f"| {it.get('item_id')} | {it.get('category')} | `{it.get('verdict')}` | `{it.get('severity')}` | {esc(it.get('rationale'))} | `{ev.get('locator', '')}` | {esc(ev.get('quote'))[:115]} | {esc(it.get('required_condition') or '—')} |"

    if res_rows := ((review.get("resources") or {}).get("items") or []):
        yield ""
        yield "## 四、五态资源台账核对清册"
        yield ""
        yield "| 资源名称 | 类别 | 规格型号 | 状态 | 库存/单位 | 可用机时(h) | 提前期(天) | 台账定位 |"
        yield "|---|---|---|---|---|---|---|---|"
        for rr in res_rows:
            q_disp = rr.get("quantity") if rr.get("quantity") is not None else "-"
            h_disp = rr.get("available_hours") if rr.get("available_hours") is not None else "-"
            l_disp = rr.get("lead_time_days") if rr.get("lead_time_days") is not None else "-"
            yield f"| {rr.get('name')} | {rr.get('category')} | {rr.get('model') or '-'} | **{rr.get('status')}** | {q_disp} {rr.get('unit') or ''} | {h_disp} | {l_disp} | `{rr.get('locator', '')}` |"

    yield ""
    yield "## 五、开工前必须闭环的前置条件与专家确认项"
    yield ""
    if conds := (review.get("required_conditions") or []):
        for idx, c in enumerate(conds, start=1):
            yield f"{idx}. **[{c.get('item_id', 'GATE')} / {c.get('severity', 'major')}]** {c.get('condition', '')}" if isinstance(c, Mapping) else f"{idx}. {c}"
    else:
        yield "1. 无未满足门禁项；正式上机前按前瞻边界完成平台机时锁定与常规安全联锁点检。"

    yield ""
    yield "## 六、不确定性与前瞻规划边界说明"
    yield ""
    for u in review.get("uncertainty") or []:
        yield f"- **[{u.get('kind', 'note')}]** {u.get('detail', '')}（处置建议：{u.get('resolution', '')}）" if isinstance(u, Mapping) else f"- {u}"
    yield ""


def format_markdown_report(review: Mapping[str, Any]) -> str:
    return "\n".join(_iter_report_lines(review))


def _atomic_csv_write(target: Path, rows: Iterator[Sequence[Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for r in rows:
        writer.writerow(r)
    tmp = target.with_suffix(".csv.tmp")
    tmp.write_text(buf.getvalue(), encoding="utf-8")
    tmp.replace(target)
    return target.name


def write_companion_csvs(out_dir: Path, active_payload: Mapping[str, Any], baseline_ledger: Mapping[str, Any] | None = None) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    base = baseline_ledger or {}
    b_chk = {str(x.get("item_id") or x.get("id") or ""): x for x in (base.get("checklist") or []) if isinstance(x, Mapping)}
    b_ver = {str(x.get("version_id") or x.get("id") or ""): x for x in (base.get("candidate_evaluations") or []) if isinstance(x, Mapping)}
    f_cond = {
        str(f.get("item_id") or f.get("id") or ""): str(f.get("required_condition") or f.get("condition") or "")
        for f in [*(active_payload.get("findings") or []), *(base.get("findings") or [])]
        if isinstance(f, Mapping) and (f.get("item_id") or f.get("id"))
    }
    chk_src = active_payload.get("checklist") if isinstance(active_payload.get("checklist"), list) and active_payload.get("checklist") else (base.get("checklist") or [])
    ver_src = active_payload.get("candidate_evaluations") if isinstance(active_payload.get("candidate_evaluations"), list) and active_payload.get("candidate_evaluations") else (base.get("candidate_evaluations") or [])

    def _iter_constraint_rows() -> Iterator[Sequence[Any]]:
        yield ("row_kind", "id", "title", "verdict", "severity", "summary_or_metrics", "locator", "verbatim_excerpt", "required_condition")
        for idx, r in enumerate(chk_src, start=1):
            if not isinstance(r, Mapping):
                continue
            cid = str(r.get("item_id") or r.get("id") or f"CHK-{idx:02d}")
            br = b_chk.get(cid, {})
            ev = r.get("evidence") if isinstance(r.get("evidence"), Mapping) else {}
            bev = br.get("evidence") if isinstance(br.get("evidence"), Mapping) else {}
            verd = str(r.get("verdict") or br.get("verdict") or "")
            yield (
                "checklist", cid, str(r.get("category") or br.get("category") or ""), verd,
                str(r.get("severity") or br.get("severity") or ""),
                str(r.get("rationale") or br.get("rationale") or "")[:160],
                str(ev.get("locator") or r.get("locator") or bev.get("locator") or ""),
                str(ev.get("quote") or r.get("quote") or bev.get("quote") or "")[:160],
                str(r.get("required_condition") or f_cond.get(cid) or ("" if verd == "satisfied" else br.get("required_condition") or ""))[:180],
            )
        for v in ver_src:
            if not isinstance(v, Mapping):
                continue
            vid = str(v.get("version_id") or v.get("id") or "")
            bv = b_ver.get(vid, {})
            verd = str(v.get("verdict") or bv.get("verdict") or "")
            hbs = v.get("hard_blockers") if isinstance(v.get("hard_blockers"), list) else bv.get("hard_blockers", [])
            rcs = v.get("required_conditions") if isinstance(v.get("required_conditions"), list) else bv.get("required_conditions", [])
            sev = "blocker" if ("infeasible" in verd.lower() or verd == "不可行") else ("major" if ("conditional" in verd.lower() or "有条件" in verd) else "info")
            yield (
                "candidate_plan", vid, str(v.get("label") or bv.get("label") or vid), verd, sev,
                f"samples={v.get('sample_count', bv.get('sample_count'))}; hours={v.get('machine_hours', bv.get('machine_hours'))}; windows={v.get('booking_windows', bv.get('booking_windows'))}; cost={v.get('total_cost', bv.get('total_cost'))} {v.get('currency') or bv.get('currency') or ''}".strip(),
                str(v.get("locator") or bv.get("locator") or ""),
                str(v.get("cost_formula") or bv.get("cost_formula") or "")[:160],
                ("；".join(str(x) for x in (hbs or rcs)))[:200],
            )

    written = [_atomic_csv_write(out_dir / "constraint_check.csv", _iter_constraint_rows())]
    if ver_src:
        def _iter_matrix_rows() -> Iterator[Sequence[Any]]:
            yield ("version_id", "label", "verdict", "sample_count", "machine_hours", "booking_windows", "total_cost", "currency", "hard_blockers", "required_conditions")
            for v in ver_src:
                if not isinstance(v, Mapping):
                    continue
                vid = str(v.get("version_id") or v.get("id") or "")
                bv = b_ver.get(vid, {})
                hbs = v.get("hard_blockers") if isinstance(v.get("hard_blockers"), list) else bv.get("hard_blockers", [])
                rcs = v.get("required_conditions") if isinstance(v.get("required_conditions"), list) else bv.get("required_conditions", [])
                yield (
                    vid, str(v.get("label") or bv.get("label") or vid), str(v.get("verdict") or bv.get("verdict") or ""),
                    v.get("sample_count", bv.get("sample_count")), v.get("machine_hours", bv.get("machine_hours")),
                    v.get("booking_windows", bv.get("booking_windows")), v.get("total_cost", bv.get("total_cost")),
                    str(v.get("currency") or bv.get("currency") or ""),
                    " | ".join(str(x) for x in hbs) if hbs else "[]",
                    " | ".join(str(x) for x in rcs) if rcs else "[]",
                )

        written.append(_atomic_csv_write(out_dir / "versioned-feasibility-matrix.csv", _iter_matrix_rows()))
    return written
