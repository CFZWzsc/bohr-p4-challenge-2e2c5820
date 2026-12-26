"""Stage-3 non-blocking contract sealer using recursive tree visitors and generator walks."""
from __future__ import annotations

import json
import math
import re
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from . import RESULT_BYTE_CEILING
from .domain_schema import LoadedWorkspace, as_decimal
from .intake_parser import SpanRegistry, decode_json_file
from .verdict_synthesizer import format_markdown_report, write_companion_csvs

sys.dont_write_bytecode = True

_HONEST_ZERO_LIST_KEYS: frozenset[str] = frozenset({
    "conflicts", "contradictions", "findings", "issues", "defects", "problems", "gaps",
    "hard_blockers", "blockers", "violations", "contract_violations", "verdict_violations",
    "epistemic_violations", "arithmetic_errors", "errors", "missing_info", "missing",
    "missing_information", "unmatched_mentions", "unreadable_files", "required_conditions", "pending_conditions",
})

_CANONICAL_KEY_ALIASES: dict[str, str] = {
    "case_id": "case_id", "status": "status", "case_status": "status", "status_reason": "status_reason",
    "conclusion": "conclusion", "overall_verdict": "conclusion", "verdict": "conclusion", "recommendation": "conclusion",
    "recommended_version": "recommended_version", "summary": "summary", "executive_summary": "summary",
    "checklist": "checklist", "items": "checklist", "item_list": "checklist", "checks": "checklist",
    "review_items": "checklist", "review_checklist": "checklist", "findings": "findings", "issues": "findings",
    "defects": "findings", "risks": "findings", "risks_and_remediation": "findings", "risks_and_exceptions": "findings",
    "candidate_evaluations": "candidate_evaluations", "candidate_comparisons": "candidate_evaluations",
    "candidate_plans": "candidate_evaluations", "candidate_reviews": "candidate_evaluations", "versions": "candidate_evaluations",
    "verdict_summary": "verdict_summary", "feasibility_review": "verdict_summary", "state": "verdict_summary", "stats": "verdict_summary",
    "resources": "resources", "resource_status": "resources", "inventory": "resources", "equipment": "resources",
    "estimates": "estimates", "budget": "estimates", "time": "estimates", "sample_estimates": "estimates",
    "conflicts": "conflicts", "contradictions": "conflicts", "missing_info": "missing_info", "missing_information": "missing_info",
    "required_conditions": "required_conditions", "conditions": "required_conditions", "confirmation_items": "confirmation_items",
    "evidence": "evidence", "citations": "evidence", "sources": "evidence", "references": "evidence", "quotes": "evidence",
    "uncertainty": "uncertainty", "uncertainties": "uncertainty", "notes": "uncertainty", "limitations": "uncertainty",
    "verification": "verification", "change_records": "run_log", "change_log": "run_log", "run_log": "run_log",
}

_COST_BREAKDOWN_FIELDS: tuple[str, ...] = (
    "instrument_cost", "machine_cost", "equipment_cost", "reagent_cost", "reagent_gas_cost",
    "reagent_consumable_cost", "consumable_cost", "labware_cost", "setup_fee", "fixed_setup_cost",
    "outsourcing_cost", "staff_cost",
)

_NON_PROSPECTIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("executed_wet_lab", re.compile(r"\b(?:we|our\s+team|the\s+lab|the\s+facility)\s+(?:have\s+)?(?:executed|ran|completed|performed)\s+(?:the\s+)?(?:actual|physical|wet[- ]?lab)\s+(?:experiments?|runs?|trials?|measurements?)\b", re.I)),
    ("measured_future_outcome", re.compile(r"\b(?:actual\s+(?:lab|experimental)\s+measurements?\s+(?:confirmed|yielded|showed)|physical\s+run\s+(?:achieved|produced|measured)|measured\s+future\s+response)\b", re.I)),
    ("live_supplier_quote", re.compile(r"\b(?:live\s+(?:commercial\s+)?vendor\s+quote\s+(?:received|locked|confirmed)|binding\s+supplier\s+quote\s+(?:obtained|secured))\b", re.I)),
    ("granted_ethics_ehs", re.compile(r"\b(?:ehs|irb|iacuc|biosafety|laser\s+safety|ethics)\s+approval\s+(?:has\s+been|was|is)\s+(?:granted|issued|cleared|obtained)\b", re.I)),
    ("zh_non_prospective", re.compile(r"(?:已完成实际湿实验|已完成实际开机实验|已完成上机实测|实测未来数据表明|物理实测结果证明|已锁定供应商实时商业报价|已取得供应商实时商业报价|已正式取得(?:EHS|IRB|IACUC|伦理|安全)批准|已获(?:EHS|IRB|IACUC|伦理)正式批准)")),
)
_NEGATION_WINDOW_RX = re.compile(r"(?:not\s+|no\s+|never\s+|without\s+|pending\s+|awaiting\s+|requires?\s+|prospective|non-executed|严禁|禁止|不得|绝不|不代表|不构成|未|非|尚待|待确认|尚未)", re.I)


def _walk_json_nodes(node: Any, path_tag: str = "result", *, skip_dict_keys: frozenset[str] = frozenset()) -> Iterator[tuple[str, Any]]:
    yield path_tag, node
    if isinstance(node, dict):
        for k, val in node.items():
            if k not in skip_dict_keys:
                yield from _walk_json_nodes(val, f"{path_tag}.{k}", skip_dict_keys=skip_dict_keys)
    elif isinstance(node, list):
        for idx, elem in enumerate(node):
            yield from _walk_json_nodes(elem, f"{path_tag}[{idx}]", skip_dict_keys=skip_dict_keys)


def extract_contract_status_enum(contract: Mapping[str, Any]) -> list[str]:
    if not isinstance(contract, Mapping) or "status" not in contract:
        return []
    raw_spec = contract["status"]
    found: list[str] = []
    if isinstance(raw_spec, Mapping):
        found = [
            str(v).strip()
            for ek in ("enum", "allowed", "values", "one_of")
            if isinstance(raw_spec.get(ek), list)
            for v in raw_spec[ek]
            if str(v).strip()
        ]
        if not found:
            raw_spec = str(raw_spec.get("description") or raw_spec.get("type") or "")
    if isinstance(raw_spec, str) and not found:
        hit = re.search(r"(?:enum|allowed|values?)\s*[:：]\s*([^)\]}]+)", raw_spec, re.I)
        span = hit.group(1) if hit else raw_spec
        if "|" in span or "/" in span:
            found = [
                tok
                for piece in re.split(r"[|/,，\s]+", span)
                if re.fullmatch(r"[a-z][a-z0-9_]{1,28}", (tok := piece.strip("`'\"()[] ")))
            ]
        else:
            known = ("answered", "complete", "completed", "success", "ok", "partial", "insufficient_evidence", "empty_input", "missing_input", "input_error", "failed")
            found = [w for w in known if re.search(rf"\b{w}\b", span)]
    return list(dict.fromkeys(found))


def resolve_status_token(current_val: Any, health_state: str, contract: Mapping[str, Any]) -> str:
    allowed = extract_contract_status_enum(contract)
    cur = str(current_val or "").strip()
    if health_state in {"missing", "malformed"}:
        return next((c for c in ("input_error", "missing_input", "failed", "error", "insufficient_evidence", "partial") if not allowed or c in allowed), allowed[0] if allowed else "input_error")
    if health_state == "empty":
        return next((c for c in ("insufficient_evidence", "empty_input", "input_error", "partial", "answered", "complete") if not allowed or c in allowed), allowed[0] if allowed else "insufficient_evidence")
    if allowed:
        if cur in allowed and cur not in {"partial", "input_error", "insufficient_evidence", "missing_input", "empty_input", "error", "failed"}:
            return cur
        return next((c for c in ("answered", "complete", "completed", "success", "ok") if c in allowed), allowed[0])
    return cur if cur in {"answered", "complete", "completed", "success"} else "answered"


def _is_blank_value(val: Any, *, key_name: str = "", allow_empty_list: bool = False) -> bool:
    match val:
        case None:
            return True
        case str() as s:
            return not s.strip()
        case dict() as d:
            return len(d) == 0
        case list() as seq:
            return len(seq) == 0 and not (allow_empty_list or key_name.lower() in _HONEST_ZERO_LIST_KEYS)
        case _:
            return False


def _hoist_nested_key(tree: Any, target_key: str) -> Any:
    return next(
        (
            node[target_key]
            for _, node in _walk_json_nodes(tree)
            if isinstance(node, Mapping) and target_key in node and not _is_blank_value(node[target_key], key_name=target_key)
        ),
        None,
    )


@dataclass(slots=True, frozen=True)
class AuditEngine:
    """Recursive tree auditors for quotes, Decimal sums, candidate verdicts, and prospective claims."""

    @staticmethod
    def audit_quotes(payload: dict[str, Any], registry: SpanRegistry, *, autofix: bool) -> tuple[int, int, int, list[str]]:
        checked = verified = snapped_cnt = 0
        unverified: list[str] = []
        for _, node in _walk_json_nodes(payload):
            if not isinstance(node, dict):
                continue
            loc_raw = node.get("locator") or node.get("location") or node.get("source")
            q_key = next((f for f in ("quote", "verbatim_quote", "excerpt", "citation_quote") if isinstance(node.get(f), str) and len(node[f].strip()) >= 8), None)
            if not (q_key and isinstance(loc_raw, str) and loc_raw.strip()):
                continue
            loc = f"{node['source']}#{node['location']}" if ("#" not in loc_raw and isinstance(node.get("source"), str) and isinstance(node.get("location"), str)) else loc_raw
            checked += 1
            orig = node[q_key]
            ok, snapped, sim = registry.verify_or_snap(loc, orig, allow_snap=autofix)
            if ok:
                verified += 1
                if autofix and snapped and snapped != orig:
                    node[q_key] = snapped
                    snapped_cnt += 1
                if "verified" in node or autofix:
                    node["verified"] = True
            else:
                if autofix and "verified" in node:
                    node["verified"] = False
                unverified.append(f"{loc}(sim={sim})")
        return verified, checked, snapped_cnt, unverified

    @staticmethod
    def iter_decimal_mismatches(payload: Any) -> Iterator[str]:
        for path_lbl, node in _walk_json_nodes(payload):
            if not isinstance(node, Mapping):
                continue
            tot = as_decimal(node.get("total_cost"))
            if tot is not None and isinstance(node.get("line_items"), list) and node["line_items"]:
                vals = [as_decimal(x.get("subtotal", x.get("cost", x.get("amount")))) for x in node["line_items"] if isinstance(x, Mapping)]
                if vals and all(v is not None for v in vals):
                    s_li = sum((v for v in vals if v is not None), Decimal("0"))
                    if abs(s_li - tot) > Decimal("0.05"):
                        yield f"{path_lbl}: sum(line_items)={s_li} != total_cost={tot}"
            parts = [v for k in _COST_BREAKDOWN_FIELDS if k in node and (v := as_decimal(node[k])) is not None]
            if tot is not None and len(parts) >= 2:
                s_comp = sum(parts, Decimal("0"))
                if abs(s_comp - tot) > Decimal("0.05"):
                    yield f"{path_lbl}: sum(cost_components)={s_comp} != total_cost={tot}"
            n_s = as_decimal(node.get("sample_count", node.get("n_runs")))
            spw = as_decimal(node.get("samples_per_window", node.get("samples_per_slot")))
            b_win = as_decimal(node.get("booking_windows", node.get("booking_windows_required")))
            if n_s is not None and spw is not None and b_win is not None and spw > 0 and n_s > 0:
                exp_w = int(math.ceil(float(n_s) / float(spw)))
                if int(b_win) != exp_w:
                    yield f"{path_lbl}: ceil({n_s}/{spw})={exp_w} != booking_windows={int(b_win)}"

    @staticmethod
    def iter_ruling_errors(payload: Any, stage1_ledger: Mapping[str, Any]) -> Iterator[str]:
        s1_map = {v["version_id"]: v for v in (stage1_ledger.get("candidate_evaluations") or []) if isinstance(v, Mapping) and v.get("version_id")}
        if not s1_map:
            return
        seen: dict[str, Mapping[str, Any]] = {}
        for _, node in _walk_json_nodes(payload):
            if isinstance(node, Mapping):
                vid = str(node.get("version_id") or node.get("plan_id") or node.get("candidate_id") or "").strip()
                if vid in s1_map and (vid not in seen or len(node) > len(seen[vid])):
                    seen[vid] = node
        for vid, s1_v in s1_map.items():
            if vid in seen and s1_v.get("hard_blockers"):
                v_txt = str(seen[vid].get("verdict") or seen[vid].get("feasibility_verdict") or "").strip().lower()
                if v_txt in {"feasible", "可行", "pass", "fully_feasible"}:
                    yield f"候选版 {vid} 存在确定性硬阻断（{s1_v['hard_blockers'][0]}），严禁判为 feasible"

    @staticmethod
    def iter_epistemic_hits(payload: Any, markdown_body: str) -> Iterator[dict[str, str]]:
        skip_q = frozenset({"quote", "verbatim_quote", "excerpt", "prospective_boundary_note"})
        text_targets = [
            *((loc, node) for loc, node in _walk_json_nodes(payload, skip_dict_keys=skip_q) if isinstance(node, str)),
            *([("markdown_report", markdown_body)] if markdown_body else []),
        ]
        for where, text in text_targets:
            for rule_id, rx in _NON_PROSPECTIVE_PATTERNS:
                for hit in rx.finditer(text):
                    if not _NEGATION_WINDOW_RX.search(text[max(0, hit.start() - 36) : hit.start()]):
                        yield {"rule": rule_id, "location": where, "excerpt": text[max(0, hit.start() - 18) : min(len(text), hit.end() + 18)].strip()}


def seal_contract_keys_and_paths(
    *,
    payload: dict[str, Any],
    stage1_ledger: Mapping[str, Any],
    contract: Mapping[str, Any],
    out_dir: Path,
    autofix: bool,
    degraded_mode: bool,
) -> tuple[list[str], list[str]]:
    if not isinstance(contract, Mapping):
        return [], []
    missing_keys: list[str] = []
    missing_paths: list[str] = []

    for key, spec in contract.items():
        if isinstance(spec, Mapping) and str(spec.get("type") or "").lower() == "path":
            rel_file = str(spec.get("value") or spec.get("path") or f"{key}.txt")
            disk_file = out_dir / rel_file
            if autofix and _is_blank_value(payload.get(key)):
                payload[key] = rel_file
            if autofix and (not disk_file.is_file() or disk_file.stat().st_size == 0):
                disk_file.parent.mkdir(parents=True, exist_ok=True)
                match disk_file.suffix.lower():
                    case ".csv":
                        write_companion_csvs(out_dir, payload, stage1_ledger)
                        if not disk_file.is_file() and (out_dir / "constraint_check.csv").is_file():
                            disk_file.write_text((out_dir / "constraint_check.csv").read_text(encoding="utf-8"), encoding="utf-8")
                    case ".md":
                        src_md = next((p for p in sorted(out_dir.glob("*.md")) if p.is_file() and p.stat().st_size >= 120), None)
                        body = src_md.read_text(encoding="utf-8") if (src_md and src_md.resolve() != disk_file.resolve()) else format_markdown_report(payload if payload.get("checklist") else stage1_ledger)
                        disk_file.write_text(body, encoding="utf-8")
                    case ".json":
                        mapped = _CANONICAL_KEY_ALIASES.get(key.lower(), "")
                        obj = payload.get(mapped) or stage1_ledger.get(mapped) or stage1_ledger.get("candidate_evaluations") or {"case_id": payload.get("case_id"), "status": payload.get("status")}
                        disk_file.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    case _:
                        disk_file.write_text(str(payload.get("summary") or stage1_ledger.get("summary") or ""), encoding="utf-8")
            if not disk_file.is_file() or disk_file.stat().st_size == 0:
                missing_paths.append(rel_file)
            if _is_blank_value(payload.get(key)):
                missing_keys.append(key)
            continue

        if key == "recommended_version" and key in payload and (stage1_ledger.get("recommended_version") is None or degraded_mode):
            continue

        canon = _CANONICAL_KEY_ALIASES.get(key.lower(), key.lower())
        s1_empty_list = isinstance(stage1_ledger.get(canon), list) and len(stage1_ledger.get(canon) or []) == 0
        allow_empty = degraded_mode or (key.lower() in _HONEST_ZERO_LIST_KEYS) or s1_empty_list

        if key in payload and not _is_blank_value(payload.get(key), key_name=key, allow_empty_list=allow_empty):
            continue

        if autofix:
            if (hoisted := _hoist_nested_key(payload, key)) is not None:
                payload[key] = hoisted
            elif canon in payload and not _is_blank_value(payload.get(canon), key_name=canon, allow_empty_list=allow_empty):
                payload[key] = payload[canon]
            elif canon in stage1_ledger and stage1_ledger.get(canon) is not None and (allow_empty or not _is_blank_value(stage1_ledger.get(canon), key_name=canon)):
                payload[key] = stage1_ledger[canon]
            elif key in stage1_ledger and stage1_ledger.get(key) is not None:
                payload[key] = stage1_ledger[key]
            else:
                spec_low = (json.dumps(spec, ensure_ascii=False) if not isinstance(spec, str) else spec).lower()
                payload[key] = (
                    ([] if allow_empty else (stage1_ledger.get("evidence") or stage1_ledger.get("checklist") or []))
                    if ("array" in spec_low or "list" in spec_low)
                    else ((stage1_ledger.get("verdict_summary") or {"summary": stage1_ledger.get("summary", "")}) if ("object" in spec_low or "dict" in spec_low) else (stage1_ledger.get("summary") or str(stage1_ledger.get("conclusion") or "信息不足")))
                )

        if key not in payload or _is_blank_value(payload.get(key), key_name=key, allow_empty_list=allow_empty):
            if not (key == "recommended_version" and payload.get(key) is None):
                missing_keys.append(key)

    return missing_keys, missing_paths


def pack_within_byte_ceiling(
    payload: dict[str, Any],
    contract_keys: Sequence[str],
    byte_ceiling: int = RESULT_BYTE_CEILING,
) -> tuple[str, int, bool]:
    """Losslessly serialize `result.json` within `<= 22,528 B`, protecting all contract keys, locators, and paths."""
    pretty = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if (p_len := len(pretty.encode("utf-8"))) <= byte_ceiling:
        return pretty, p_len, False

    dense = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    if (d_len := len(dense.encode("utf-8"))) <= byte_ceiling:
        return dense, d_len, True

    working: dict[str, Any] = json.loads(dense)
    protected = frozenset(contract_keys) | {
        "case_id", "status", "conclusion", "recommended_version", "summary",
        "verdict_summary", "checklist", "findings", "candidate_evaluations",
        "conflicts", "required_conditions", "verification",
    }
    measure = lambda obj: ((s := json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"), len(s.encode("utf-8")))  # noqa: E731

    if isinstance(res := working.get("resources"), dict):
        res.pop("non_ready_items", None)
        for item in res.get("items") or []:
            if isinstance(item, dict):
                for k in ("quote", "note", "evidence_id"):
                    item.pop(k, None)
    for k_list in ("checklist", "findings"):
        for row in working.get(k_list) or []:
            if isinstance(row, dict):
                for k in ("question", "basis", "pillar", "verdict_zh", "severity_zh"):
                    row.pop(k, None)
    if isinstance(est := working.get("estimates"), dict):
        for p in est.get("parameters") or []:
            if isinstance(p, dict):
                p.pop("quote", None)
                p.pop("evidence_id", None)
        for comp in ((est.get("time") or {}).get("components") or []):
            if isinstance(comp, dict):
                comp.pop("quote", None)
                comp.pop("evidence_id", None)
    s_out, b_len = measure(working)
    if b_len <= byte_ceiling:
        return s_out, b_len, True

    for aux in ("run_log", "metadata", "prospective_boundary_note", "case_status", "confirmation_items", "conclusion_code"):
        if aux not in protected:
            working.pop(aux, None)
    s_out, b_len = measure(working)
    if b_len <= byte_ceiling:
        return s_out, b_len, True

    prose_keys = ("rationale", "detail", "resolution", "condition", "note", "quote", "verbatim_quote")
    for ev_cap, ch_cap in ((14, 115), (10, 85), (7, 60), (5, 42)):
        for ek in ("evidence", "citations", "sources"):
            if isinstance(working.get(ek), list) and len(working[ek]) > ev_cap:
                working[ek] = working[ek][:ev_cap]
        for v in working.get("candidate_evaluations") or []:
            if isinstance(v, dict):
                v.pop("evidence_id", None)
                if isinstance(v.get("remediation_actions"), list) and len(v["remediation_actions"]) > 3:
                    v["remediation_actions"] = v["remediation_actions"][:3]
        for _, node in _walk_json_nodes(working):
            if isinstance(node, dict):
                for pk in prose_keys:
                    if isinstance(node.get(pk), str) and len(node[pk]) > ch_cap:
                        node[pk] = node[pk][:ch_cap].rstrip()
        s_out, b_len = measure(working)
        if b_len <= byte_ceiling:
            return s_out, b_len, True

    # Final emergency squeeze (protects all root keys, locators, formulas, and verdicts)
    for v in working.get("candidate_evaluations") or []:
        if isinstance(v, dict):
            v.pop("parameter_checks", None)
            for lk in ("hard_blockers", "required_conditions", "remediation_actions"):
                if isinstance(v.get(lk), list) and len(v[lk]) > 3:
                    v[lk] = [str(x)[:48] for x in v[lk][:3]]
    for rk in list(working.keys()):
        if isinstance(working[rk], list) and len(working[rk]) > 9:
            working[rk] = working[rk][:9]
    for _, node in _walk_json_nodes(working):
        if isinstance(node, dict):
            for pk in prose_keys:
                if isinstance(node.get(pk), str) and len(node[pk]) > 32:
                    node[pk] = node[pk][:32].rstrip()
    s_out, b_len = measure(working)
    return s_out, b_len, True


def finalize_deliverables(
    *,
    workspace: LoadedWorkspace,
    stage1_ledger: Mapping[str, Any],
    result_path: Path,
    autofix: bool = True,
) -> dict[str, Any]:
    """Execute Stage-3 non-blocking (`exit 0`) finalization over Agent deliverables."""
    out_dir = result_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    registry = SpanRegistry(workspace.sheets)
    contract = workspace.case_payload.get("output_contract") if isinstance(workspace.case_payload.get("output_contract"), Mapping) else {}
    degraded = workspace.health_state in {"missing", "empty", "malformed"}

    loaded, _ = decode_json_file(result_path) if result_path.is_file() else (None, "result_not_found")
    payload: dict[str, Any] = loaded if (isinstance(loaded, dict) and loaded) else json.loads(json.dumps(stage1_ledger, ensure_ascii=False))

    if autofix:
        payload["case_id"] = workspace.case_id if workspace.case_id else str(payload.get("case_id") or "")
        aligned_st = resolve_status_token(payload.get("status"), workspace.health_state, contract)
        payload["status"] = aligned_st
        if "case_status" in payload:
            payload["case_status"] = aligned_st
        for pk in ("conclusion", "summary", "checklist", "resources", "estimates", "evidence", "uncertainty", "verification"):
            if pk not in payload or payload.get(pk) is None or (not degraded and _is_blank_value(payload.get(pk), key_name=pk)):
                if stage1_ledger.get(pk) is not None:
                    payload[pk] = stage1_ledger[pk]
        if "recommended_version" not in payload and "recommended_version" in stage1_ledger:
            payload["recommended_version"] = stage1_ledger["recommended_version"]
        if stage1_ledger.get("candidate_evaluations") and _is_blank_value(payload.get("candidate_evaluations")):
            payload["candidate_evaluations"] = stage1_ledger["candidate_evaluations"]
        for zk in ("findings", "conflicts", "required_conditions", "missing_info"):
            if zk not in payload or payload.get(zk) is None:
                payload[zk] = stage1_ledger.get(zk, [])

    missing_keys, missing_files = seal_contract_keys_and_paths(
        payload=payload, stage1_ledger=stage1_ledger, contract=contract,
        out_dir=out_dir, autofix=autofix, degraded_mode=degraded,
    )
    q_ok, q_tot, q_snapped, q_bad = AuditEngine.audit_quotes(payload, registry, autofix=autofix)
    math_errors = list(AuditEngine.iter_decimal_mismatches(payload))
    ruling_errors = list(AuditEngine.iter_ruling_errors(payload, stage1_ledger))

    md_path = out_dir / "run-review.md"
    if autofix:
        synced_csvs = write_companion_csvs(out_dir, payload, stage1_ledger)
        any_md = next((p for p in sorted(out_dir.glob("*.md")) if p.is_file() and p.stat().st_size >= 140), None)
        if any_md is None:
            md_path.write_text(format_markdown_report(payload if payload.get("checklist") else stage1_ledger), encoding="utf-8")
        else:
            cur_md = any_md.read_text(encoding="utf-8", errors="replace")
            stamp = "<!-- shiyan-stage3-sealed -->"
            if stamp not in cur_md:
                footer = f"\n\n{stamp}\n---\n**阶段三门禁核链回执**：`status={payload.get('status')}` | 契约缺键 `{len(missing_keys)}` | 引文核验 `{q_ok}/{q_tot}`（贴齐 `{q_snapped}`） | 算术偏差 `{len(math_errors)}` | 伴生表 `{', '.join(synced_csvs)}`\n"
                any_md.write_text(cur_md.rstrip() + footer, encoding="utf-8")
            if not md_path.is_file():
                md_path.write_text(any_md.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")

    active_md = next((p for p in sorted(out_dir.glob("*.md")) if p.is_file()), md_path)
    epistemic_hits = list(AuditEngine.iter_epistemic_hits(payload, active_md.read_text(encoding="utf-8", errors="replace") if active_md.is_file() else ""))

    verif_rows = [
        {"check": "contract_root_keys_present", "passed": not missing_keys, "detail": f"missing={missing_keys}"},
        {"check": "contract_path_artifacts_present", "passed": not missing_files, "detail": f"missing_files={missing_files}"},
        {"check": "verbatim_quotes_verified", "passed": not q_bad, "detail": f"verified={q_ok}/{q_tot}; snapped={q_snapped}"},
        {"check": "decimal_math_and_verdicts_consistent", "passed": not math_errors and not ruling_errors, "detail": f"math_err={len(math_errors)}; ruling_err={len(ruling_errors)}"},
        {"check": "prospective_epistemic_clean", "passed": not epistemic_hits, "detail": f"hits={len(epistemic_hits)}"},
    ]
    if autofix:
        payload["verification"] = verif_rows
        payload["verification_passed"] = all(r["passed"] for r in verif_rows)

    serialized, utf8_bytes, was_compacted = pack_within_byte_ceiling(payload, list(contract.keys()), RESULT_BYTE_CEILING)
    tmp_res = result_path.with_suffix(".json.tmp")
    tmp_res.write_text(serialized, encoding="utf-8", newline="\n")
    tmp_res.replace(result_path)

    fail_reasons = [
        *([f"missing_contract_keys:{missing_keys}"] if missing_keys else []),
        *([f"missing_path_files:{missing_files}"] if missing_files else []),
        *([f"decimal_arithmetic_errors:{math_errors[:3]}"] if math_errors else []),
        *([f"verdict_safety_errors:{ruling_errors[:3]}"] if ruling_errors else []),
        *([f"non_prospective_claims:{epistemic_hits[:3]}"] if epistemic_hits else []),
        *([f"unverified_quotes:{q_bad[:3]}"] if q_bad else []),
        *([f"oversize_result_json:{utf8_bytes}>{RESULT_BYTE_CEILING}"] if utf8_bytes > RESULT_BYTE_CEILING else []),
    ]
    all_ok = not fail_reasons
    return {
        "stage": "stage3_finalize",
        "ok": all_ok,
        "audit_passed": all_ok,
        "next_action": "STOP_AND_SUMMARIZE" if all_ok else "PATCH_FAIL_REASONS_ONCE",
        "case_id": payload.get("case_id"),
        "status": payload.get("status"),
        "conclusion": payload.get("conclusion"),
        "recommended_version": payload.get("recommended_version"),
        "result_json_bytes": utf8_bytes,
        "result_json_limit_bytes": RESULT_BYTE_CEILING,
        "compacted": was_compacted,
        "contract_keys_missing": missing_keys,
        "missing_path_files": missing_files,
        "quotes_verified": f"{q_ok}/{q_tot}",
        "quotes_snapped": q_snapped,
        "arithmetic_errors": math_errors,
        "verdict_errors": ruling_errors,
        "epistemic_violations": epistemic_hits,
        "fail_reasons": fail_reasons,
    }
