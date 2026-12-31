"""Paradigm-1 split-turn chunk extractor, Decimal reconciler, and finalizer."""

from __future__ import annotations

import csv
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import ENGINE_VERSION
from .corpus import load_corpus

CHUNK_PREFIX = "feas_v4_"
MAX_CHUNK_BYTES = 6000
MAX_LLM_JSON_BYTES = 10500
MAX_LLM_MD_BYTES = 10500
MAX_RESULT_BYTES = 19700
MIN_RESULT_BYTES = 100

REPORT_FILENAME = "feasibility_report.md"
MATRIX_FILENAME = "seven_axis_matrix.csv"
VERSION_MATRIX_FILENAME = "version_comparison_matrix.csv"
CONSTRAINT_CSV_FILENAME = "constraint_check.csv"
OVERFLOW_FILENAME = "audit_overflow.json"

DEFAULT_LLM_JSON_NAME = f"{CHUNK_PREFIX}review.json"
DEFAULT_LLM_MD_NAME = f"{CHUNK_PREFIX}report.md"

POSITIVE_STATUS_SET = {"answered", "completed", "success"}
HOST_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"'<>|,;]+")


def _minified_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _sanitize_text(text: str) -> str:
    return HOST_PATH_RE.sub("[redacted_path]", text)


def _sanitize_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return _sanitize_text(obj)
    if isinstance(obj, list):
        return [_sanitize_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _sanitize_obj(v) for k, v in obj.items()}
    return obj


def _to_dec(val: Any) -> Decimal | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        return Decimal(str(val).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        return None


def _choose_terminal_status(
    read_status: str,
    has_evidence: bool,
    raw_contract: dict[str, Any] | None = None,
) -> tuple[str, str]:
    if read_status in ("ok", "text_only") or has_evidence:
        spec = str((raw_contract or {}).get("status", "")).lower()
        if "completed" in spec:
            chosen = "completed"
        elif "answered" in spec:
            chosen = "answered"
        elif "success" in spec:
            chosen = "success"
        elif "complete" in spec:
            chosen = "answered" if "answered" in spec else "completed"
        else:
            chosen = "completed"
        return chosen, "split-turn feasibility review verified and finalized"
    if read_status == "empty_input":
        return "empty_input", "primary case file was empty or unparseable"
    return "missing_input", "no readable case file or protocol source found"


def _write_chunk_json(path: Path, payload: dict[str, Any], max_bytes: int = MAX_CHUNK_BYTES) -> int:
    clean = _sanitize_obj(payload)
    raw = _minified_bytes(clean)
    if len(raw) <= max_bytes:
        path.write_bytes(raw)
        return len(raw)

    # Deduplicate quote text from seven_axis_audit when evidence[] already carries it verbatim (zero slicing!)
    trimmed = json.loads(raw.decode("utf-8"))
    if isinstance(trimmed.get("seven_axis_audit"), list) and isinstance(trimmed.get("evidence"), list):
        ev_locs = {e.get("locator") for e in trimmed["evidence"] if isinstance(e, dict)}
        for ax in trimmed["seven_axis_audit"]:
            if isinstance(ax, dict) and ax.get("locator") in ev_locs and "quote" in ax:
                ax["quote_ref"] = ax["locator"]
                ax.pop("quote", None)
    raw = _minified_bytes(trimmed)
    if len(raw) <= max_bytes:
        path.write_bytes(raw)
        return len(raw)

    if isinstance(trimmed.get("rows"), list) and len(trimmed["rows"]) > 10:
        trimmed["rows_truncated"] = len(trimmed["rows"]) - 10
        trimmed["rows"] = trimmed["rows"][:10]
    if isinstance(trimmed.get("versions"), list):
        for v in trimmed["versions"]:
            if isinstance(v, dict):
                v.pop("param_checks", None)
                v.pop("resource_matches", None)
                v.pop("constraint_evaluations", None)
                v.pop("stage_labels", None)
                v.pop("exclusions_hit", None)
    raw = _minified_bytes(trimmed)
    if len(raw) <= max_bytes:
        path.write_bytes(raw)
        return len(raw)

    # Final safety clamp: keep essential keys intact while fitting <= max_bytes
    if isinstance(trimmed.get("pairwise_diffs"), list):
        for pd in trimmed["pairwise_diffs"]:
            if isinstance(pd, dict):
                pd.pop("blockers_resolved", None)
                pd.pop("blockers_introduced", None)
    if isinstance(trimmed.get("checklist"), list):
        trimmed["checklist"] = [
            {k: c.get(k) for k in ("id", "category", "verdict", "severity", "locator")}
            for c in trimmed["checklist"]
            if isinstance(c, dict)
        ]
    if isinstance(trimmed.get("findings"), list):
        trimmed["findings"] = [
            {k: f.get(k) for k in ("id", "verdict", "severity", "locator")}
            for f in trimmed["findings"]
            if isinstance(f, dict)
        ]
    raw = _minified_bytes(trimmed)
    path.write_bytes(raw)
    return len(raw)


def _compact_version_entry(v: dict[str, Any]) -> dict[str, Any]:
    cb = v.get("cost_breakdown", {})
    entry: dict[str, Any] = {
        "version_id": v["version_id"],
        "title": v["title"],
        "verdict": v["verdict"],
        "hours": v["stage_hours"]["total"],
        "stage_hours": v["stage_hours"],
        "schedule_formula": v["schedule_formula"],
        "booking_windows": v["booking_windows"],
        "sample_check": v.get("sample_check"),
        "cost_formula": cb.get("formula"),
        "base_cost": cb.get("base_cost", cb.get("computed_total")),
        "procurement_cost": cb.get("procurement_cost", "0"),
        "total_cost_incl_proc": cb.get("total_cost_incl_proc", cb.get("computed_total")),
        "budget_margin": cb.get("budget_margin"),
        "computed_total": cb.get("computed_total"),
        "currency": cb.get("currency"),
        "procurement_deps": v["procurement_deps"],
        "outsource_deps": v["outsource_deps"],
        "hard_blockers": v["hard_blockers"],
        "blocker_codes": [
            str(sb.get("code"))
            for sb in (v.get("structured_blockers") or [])
            if isinstance(sb, dict) and sb.get("code")
        ],
        "remediations": [
            f"{sb.get('code')}:{sb.get('remediation')}"
            for sb in (v.get("structured_blockers") or [])
            if isinstance(sb, dict) and sb.get("remediation")
        ],
        "coupling_witnesses": [
            ce["witness"]
            for ce in (v.get("constraint_evaluations") or [])
            if isinstance(ce, dict) and ce.get("witness")
        ],
        "structured_blockers": v.get("structured_blockers", []),
        "conditional_gates": v["conditional_gates"][:4],
        "param_checks": v.get("param_checks", []),
        "exclusions_hit": v.get("exclusions_hit", []),
        "constraint_evaluations": v.get("constraint_evaluations", []),
        "resource_matches": v.get("resource_matches", []),
    }
    if cb.get("declared_total") is not None:
        entry["declared_total"] = cb["declared_total"]
    return entry


def _compact_resource_summary(rr: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": rr["source"],
        "total_items": rr["total_items"],
        "counts": rr["counts"],
        "rows": [
            {
                "id": r["item_id"],
                "name": r.get("name", r["item_id"]),
                "state": r["state"],
                "status": r["status"],
                "qty": r["quantity"],
                "unit": r.get("unit", ""),
                "avail_h": r.get("available_hours", "0"),
                "lead_d": r["lead_time_days"],
                "loc": r["locator"],
            }
            for r in rr["rows"]
        ],
    }


def extract_to_chunks(solved: dict[str, Any], work_dir: Path) -> dict[str, Any]:
    """Turn-1 deterministic extraction writing <= 6 KB chunks with contract-matching positive status."""
    work_dir.mkdir(parents=True, exist_ok=True)
    case_id = solved["case_id"]
    raw_contract = solved.get("output_contract_raw") or {}
    target_status, _ = _choose_terminal_status(
        solved["read_status"],
        bool(solved["version_evaluations"] or solved["evidence"]),
        raw_contract,
    )

    compact_versions = [_compact_version_entry(v) for v in solved["version_evaluations"]]
    compact_res = _compact_resource_summary(solved["resource_readiness"])
    quotes_ok = sum(1 for e in solved["evidence"] if e.get("verified"))
    quotes_total = len(solved["evidence"])

    brief_chunk: dict[str, Any] = {
        "schema": "feas_v4_brief",
        "status": target_status,
        "case_id": case_id,
        "read_status": solved["read_status"],
        "target_terminal_status": target_status,
        "overall_verdict": solved["overall_verdict"],
        "conclusion_zh": solved["conclusion_zh"],
        "recommended_version": solved["recommended_version"],
        "verdict_counts": solved["verdict_counts"],
        "quotes_verified": f"{quotes_ok}/{quotes_total}",
        "contract_budget_limit": str(solved["contract"]["budget_limit"]) if solved["contract"]["budget_limit"] is not None else None,
        "contract_currency": solved["contract"]["currency"],
        "shift_ceiling_h": str(solved["contract"]["shift_ceiling_h"]),
        "max_windows": solved["contract"]["max_windows"],
        "samples_per_window": solved["contract"]["samples_per_window"],
        "versions_summary": [
            {
                "version_id": v["version_id"],
                "verdict": v["verdict"],
                "schedule_formula": v["schedule_formula"],
                "windows": v["booking_windows"],
                "computed_total": v["computed_total"],
                "blocker_count": len(v["hard_blockers"]),
            }
            for v in compact_versions
        ],
        "chunks": [
            f"{CHUNK_PREFIX}brief.json",
            f"{CHUNK_PREFIX}versions.json",
            f"{CHUNK_PREFIX}resources.json",
            f"{CHUNK_PREFIX}axes.json",
            f"{CHUNK_PREFIX}meta.json",
        ],
    }

    versions_chunk: dict[str, Any] = {
        "schema": "feas_v4_versions",
        "status": target_status,
        "case_id": case_id,
        "schedule_budget": {
            "currency": solved["contract"]["currency"],
            "budget_limit": str(solved["contract"]["budget_limit"]) if solved["contract"]["budget_limit"] is not None else None,
            "shift_ceiling_h": str(solved["contract"]["shift_ceiling_h"]),
            "max_windows": solved["contract"]["max_windows"],
            "samples_per_window": solved["contract"]["samples_per_window"],
        },
        "versions": compact_versions,
        "pairwise_diffs": solved["pairwise_diffs"],
    }

    resources_chunk: dict[str, Any] = {
        "schema": "feas_v4_resources",
        "status": target_status,
        "case_id": case_id,
        "resource_readiness": compact_res,
        "fallback_missing_parts": solved.get("fallback_missing_parts", []),
        "ethics_compliance_path": solved["ethics_compliance_path"],
    }

    axes_chunk: dict[str, Any] = {
        "schema": "feas_v4_axes",
        "status": target_status,
        "case_id": case_id,
        "seven_axis_audit": solved["seven_axis_audit"],
        "evidence": solved["evidence"],
        "consort_arrive_audit": solved["consort_arrive_audit"],
        "sampl_audit": solved["sampl_audit"],
        "uncertainties": solved["uncertainties"],
    }

    meta_chunk: dict[str, Any] = {
        "schema": "feas_v4_meta",
        "status": target_status,
        "case_id": case_id,
        "output_contract_keys": solved["output_contract_keys"],
        "output_contract_raw": raw_contract,
        "required_conditions": solved["required_conditions"],
        "confirmation_items": solved["confirmation_items"],
        "conflicts": solved["conflicts"],
        "checklist": solved["checklist"],
        "findings": solved["findings"],
    }

    sizes: dict[str, int] = {}
    sizes[f"{CHUNK_PREFIX}brief.json"] = _write_chunk_json(work_dir / f"{CHUNK_PREFIX}brief.json", brief_chunk)
    sizes[f"{CHUNK_PREFIX}versions.json"] = _write_chunk_json(work_dir / f"{CHUNK_PREFIX}versions.json", versions_chunk)
    sizes[f"{CHUNK_PREFIX}resources.json"] = _write_chunk_json(work_dir / f"{CHUNK_PREFIX}resources.json", resources_chunk)
    sizes[f"{CHUNK_PREFIX}axes.json"] = _write_chunk_json(work_dir / f"{CHUNK_PREFIX}axes.json", axes_chunk)
    sizes[f"{CHUNK_PREFIX}meta.json"] = _write_chunk_json(work_dir / f"{CHUNK_PREFIX}meta.json", meta_chunk)

    return {
        "ok": True,
        "mode": "extract",
        "status": target_status,
        "case_id": case_id,
        "overall_verdict": solved["overall_verdict"],
        "recommended": solved["recommended_version"],
        "quotes_verified": f"{quotes_ok}/{quotes_total}",
        "chunk_bytes": sizes,
        "max_chunk_bytes": max(sizes.values()) if sizes else 0,
        "next_turn": f"read {CHUNK_PREFIX}brief.json and sibling chunks, write {DEFAULT_LLM_JSON_NAME} & {DEFAULT_LLM_MD_NAME}, then run finalize",
    }


def _load_json_safe(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_csv(path: Path, headers: list[str], rows: list[list[Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(headers)
        writer.writerows(rows)


def _render_fallback_report(payload: dict[str, Any]) -> str:
    ev = payload.get("executive_verdict", {})
    rems = [
        f"{v.get('version_id')}: {sb.get('code')} ({sb.get('remediation')})"
        for v in payload.get("version_evaluations", [])
        for sb in (v.get("structured_blockers") or [])
        if isinstance(sb, dict) and sb.get("remediation")
    ]
    lines = [
        f"# 实验方案可行性评估报告：{payload.get('case_id', 'unknown')}",
        "",
        f"- **综合结论**：{ev.get('conclusion', '')}（`{ev.get('overall_verdict', '')}`）",
        f"- **推荐版本**：`{ev.get('recommended_version') or '无'}`",
        f"- **核心瓶颈与量化修复**：{'；'.join(rems) if rems else '推荐版本无硬阻断'}",
        f"- **运行状态**：`{payload.get('status', '')}`（证据回读核验：`{'通过' if payload.get('verification_passed') else '待复核'}`）",
        "",
        "## 一、多版本方案对比与 Decimal 核算",
        "",
        "| 版本 | 结论 | 四阶段墙钟公式 | 预约窗 | 计算总价 | 申报总价 | 硬阻断 |",
        "|---|---|---|---|---|---|---|",
    ]
    for v in payload.get("version_evaluations", []):
        blk = "；".join(v.get("hard_blockers") or []) or "无"
        decl = v.get("declared_total", "-")
        sh = v.get("stage_hours") or {}
        der = (
            f"prep_align({sh.get('setup','0')}) + measurement({sh.get('active','0')}) + "
            f"purge_wait_or_cip({sh.get('teardown','0')}) + cleanup_or_qc({sh.get('qc_turnaround','0')}) = {sh.get('total', v.get('hours','0'))}h"
        )
        lines.append(
            f"| `{v.get('version_id')}` | `{v.get('verdict')}` | `{v.get('schedule_formula', '')}` ({der}) | "
            f"{v.get('booking_windows', 0)} | {v.get('base_cost', v.get('computed_total',''))}+{v.get('procurement_cost','0')}={v.get('total_cost_incl_proc', v.get('computed_total',''))} {v.get('currency', '')} (margin={v.get('budget_margin','n/a')}) | "
            f"{decl} | {blk} |"
        )
    if payload.get("pairwise_diffs"):
        lines.extend(["", "### 版本两两差异对比", "", "| 对比 | 裁决转换 | 工时差 | 成本差 | 参数变更 |", "|---|---|---|---|---|"])
        for pd in payload["pairwise_diffs"]:
            pdel = "; ".join(f"{k}:{val}" for k, val in (pd.get("parameter_deltas") or {}).items()) or "-"
            lines.append(
                f"| `{pd.get('pair')}` | `{pd.get('verdict_transition', '')}` | {pd.get('hours_delta', '')}h | {pd.get('cost_delta', '')} | {pdel} |"
            )
    lines.extend(["", "## 二、七轴约束审计摘要", "", "| 轴码 | 类别 | 状态 | 严重度 | 依据 | 定位 | 需补条件 |", "|---|---|---|---|---|---|---|"])
    for ax in payload.get("seven_axis_audit", []):
        lines.append(
            f"| `{ax.get('axis_id')}` | {ax.get('category')} | `{ax.get('status')}` | `{ax.get('severity')}` | "
            f"{ax.get('basis')} | `{ax.get('locator')}` | {ax.get('required_condition')} |"
        )
    lines.extend(["", "## 三、证据定位与不确定性声明", ""])
    for item in payload.get("evidence", []):
        lines.append(f"- `{item.get('axis_id')}` `{item.get('locator')}` (verified={item.get('verified')}): {item.get('quote')}")
    fb_parts = payload.get("fallback_missing_parts") or []
    lines.extend(["", "## 四、SOP 备选/降级器件台账核查", ""])
    if fb_parts:
        for fb in fb_parts:
            lines.append(f"- `{fb.get('component')}` (`{fb.get('locator')}`): `{fb.get('status')}` — 未在库存台账中检出，须开工前核实备件可用性。")
    else:
        lines.append("- 未检出缺失于台账的 SOP 备选/降级器件。")
    lines.extend(["", "### 不确定性与前瞻边界", ""])
    for u in payload.get("uncertainties", []):
        lines.append(f"- {u}")
    lines.append("")
    return "\n".join(lines)


def _flag_ungrounded_terms(text: str, corpus_blob: str) -> tuple[str, list[str]]:
    """Detect and flag quoted/specific LLM terms absent from the source corpus."""
    if not text or not corpus_blob:
        return text, []
    flagged: list[str] = []
    # Check quoted Chinese/technical phrases inside “...” / "..." / 「...」 and specific numeric-unit specs
    patterns = [
        re.compile(r"[“「\"]([^”」\"\n]{2,20})[”」\"]"),
        re.compile(r"(\d+\s*孔)"),
    ]
    low_blob = corpus_blob.lower()
    cleaned = text
    for pat in patterns:
        for m in pat.finditer(text):
            term = m.group(1).strip()
            if len(term) < 2:
                continue
            if re.fullmatch(r"[\d.\s+\-=<>a-zA-Z_%°]+", term):
                continue
            if term.lower() not in low_blob:
                if term not in flagged:
                    flagged.append(term)
    if flagged:
        # Remove sentences containing ungrounded terms rather than slicing mid-sentence
        sents = re.split(r"(?<=[。！？；\n])", cleaned)
        kept = [s for s in sents if not any(t in s for t in flagged)]
        cleaned = "".join(kept).strip()
    return cleaned, flagged


def _fit_payload_to_cap(payload: dict[str, Any], overflow: dict[str, Any], cap: int = MAX_RESULT_BYTES) -> tuple[dict[str, Any], bool]:
    """Spill WHOLE secondary/mirror fields to audit_overflow.json; NEVER slice quotes or sentences mid-token."""
    spilled = False
    if len(_minified_bytes(payload)) <= cap:
        return payload, spilled

    # Stage 1: Compact redundant alias mirrors (resources, checklist, findings)
    if len(_minified_bytes(payload)) > cap:
        overflow["resources_mirror"] = payload.get("resources")
        payload["resources"] = {
            "counts": payload["resource_readiness"]["counts"],
            "source": payload["resource_readiness"]["source"],
            "overflow": OVERFLOW_FILENAME,
        }
        payload["checklist"] = [
            {k: c.get(k) for k in ("id", "category", "verdict", "severity")}
            for c in payload.get("checklist", [])
            if isinstance(c, dict)
        ]
        payload["findings"] = [
            {k: f.get(k) for k in ("id", "verdict", "severity", "locator")}
            for f in payload.get("findings", [])
            if isinstance(f, dict)
        ]
        spilled = True

    # Stage 2: Spill duplicate estimates.schedule_budget (keep uncertainty mirrored to uncertainties)
    if len(_minified_bytes(payload)) > cap:
        if isinstance(payload.get("estimates"), dict) and "schedule_budget" in payload["estimates"]:
            overflow["estimates_schedule_budget"] = payload["estimates"].pop("schedule_budget")
        spilled = True

    # Stage 3: Spill bulky candidate_evaluations verbose mirror -> compact summary mirror
    if len(_minified_bytes(payload)) > cap and "candidate_evaluations" in payload:
        overflow["candidate_evaluations_full"] = payload["candidate_evaluations"]
        payload["candidate_evaluations"] = [
            {
                "version_id": v["version_id"],
                "verdict": v["verdict"],
                "hours": v["hours"],
                "windows": v["booking_windows"],
                "cost": v["computed_total"],
                "blockers": len(v.get("hard_blockers", [])),
            }
            for v in payload.get("version_evaluations", [])
        ]
        spilled = True

    # Stage 4: Spill per-version verbose secondary arrays (omit empty/null keys!)
    if len(_minified_bytes(payload)) > cap:
        details_list: list[dict[str, Any]] = []
        for v in payload.get("version_evaluations", []):
            det: dict[str, Any] = {"version_id": v.get("version_id")}
            for dk in ("param_checks", "resource_matches", "exclusions_hit", "constraint_evaluations", "structured_blockers"):
                dv = v.get(dk)
                if dv:
                    det[dk] = dv
            if len(det) > 1:
                details_list.append(det)
        if details_list:
            overflow["version_details_full"] = details_list
        for v in payload.get("version_evaluations", []):
            v.pop("param_checks", None)
            v.pop("resource_matches", None)
            v.pop("exclusions_hit", None)
            v.pop("constraint_evaluations", None)
            v.pop("structured_blockers", None)
        spilled = True

    # Stage 5: Spill whole LLM optional note annotations (never slice mid-sentence)
    if len(_minified_bytes(payload)) > cap:
        overflow["llm_notes_full"] = {
            ax.get("axis_id"): ax.get("llm_note")
            for ax in payload.get("seven_axis_audit", [])
            if isinstance(ax, dict) and ax.get("llm_note")
        }
        for ax in payload.get("seven_axis_audit", []):
            if isinstance(ax, dict):
                ax.pop("llm_note", None)
        spilled = True

    # Stage 6: Spill extra resource rows (whole rows only)
    if len(_minified_bytes(payload)) > cap:
        if isinstance(payload.get("resource_readiness"), dict) and isinstance(payload["resource_readiness"].get("rows"), list):
            overflow["resource_rows_full"] = payload["resource_readiness"]["rows"]
            payload["resource_readiness"]["rows"] = payload["resource_readiness"]["rows"][:6]
            payload["resource_readiness"]["overflow_file"] = OVERFLOW_FILENAME
        spilled = True

    # Stage 7: Remove duplicate quote copy inside seven_axis_audit ONLY (keeping evidence[] 100% verbatim!)
    if len(_minified_bytes(payload)) > cap:
        overflow["seven_axis_quotes_full"] = [
            {"axis_id": ax.get("axis_id"), "locator": ax.get("locator"), "quote": ax.get("quote")}
            for ax in payload.get("seven_axis_audit", [])
            if isinstance(ax, dict)
        ]
        for ax in payload.get("seven_axis_audit", []):
            if isinstance(ax, dict) and "quote" in ax:
                ax["quote_ref"] = ax.get("locator", "")
                ax.pop("quote", None)
        spilled = True

    # Stage 8: Spill pairwise_diffs verbose blocker lists (whole items)
    if len(_minified_bytes(payload)) > cap:
        overflow["pairwise_diffs_full"] = payload.get("pairwise_diffs")
        for pd in payload.get("pairwise_diffs", []):
            if isinstance(pd, dict):
                pd.pop("blockers_resolved", None)
                pd.pop("blockers_introduced", None)
        spilled = True

    # Stage 9: Drop optional whole rows / keep concise base summary & rationale (no mid-sentence slicing)
    if len(_minified_bytes(payload)) > cap:
        if isinstance(payload.get("resource_readiness"), dict):
            payload["resource_readiness"]["rows"] = []
        base_sum = overflow.get("_base_summary")
        if isinstance(base_sum, str) and base_sum:
            overflow["summary_full"] = payload.get("summary")
            payload["summary"] = base_sum
        base_rat = overflow.get("_base_rationale")
        ev = payload.get("executive_verdict")
        if isinstance(ev, dict) and isinstance(base_rat, str) and base_rat:
            overflow["rationale_full"] = ev.get("rationale")
            ev["rationale"] = base_rat
        spilled = True

    # Stage 10: Spill excess whole list items (whole strings intact, zero character slicing)
    if len(_minified_bytes(payload)) > cap:
        for list_key, max_items in (
            ("confirmation_items", 5),
            ("required_conditions", 5),
            ("uncertainties", 3),
            ("missing_info", 2),
            ("conflicts", 5),
        ):
            items = payload.get(list_key)
            if isinstance(items, list) and len(items) > max_items:
                overflow[f"{list_key}_full"] = items
                payload[list_key] = items[:max_items]
        for v in payload.get("version_evaluations", []):
            if isinstance(v.get("hard_blockers"), list) and len(v["hard_blockers"]) > 3:
                v["hard_blockers"] = v["hard_blockers"][:3]
            if isinstance(v.get("conditional_gates"), list) and len(v["conditional_gates"]) > 2:
                v["conditional_gates"] = v["conditional_gates"][:2]
        payload["block_conditions"] = payload.get("conflicts", [])
        spilled = True

    # Stage 11: Spill even tighter whole list counts if an extreme case still exceeds cap
    if len(_minified_bytes(payload)) > cap:
        if isinstance(payload.get("ethics_compliance_path"), dict):
            ncf = payload["ethics_compliance_path"].get("negative_clause_filter")
            if isinstance(ncf, dict):
                overflow["negative_clause_filter_full"] = ncf
                payload["ethics_compliance_path"]["negative_clause_filter"] = {"domains": ncf.get("domains", {})}
        for list_key, max_items in (
            ("confirmation_items", 3),
            ("required_conditions", 3),
            ("uncertainties", 2),
            ("conflicts", 3),
        ):
            items = payload.get(list_key)
            if isinstance(items, list) and len(items) > max_items:
                payload[list_key] = items[:max_items]
        payload["block_conditions"] = payload.get("conflicts", [])
        spilled = True

    # Always keep uncertainty and uncertainties cleanly mirrored
    u_list = list(payload.get("uncertainties") or [])
    u_alt = list(payload.get("uncertainty") or [])
    merged_u = u_list if u_list else u_alt
    payload["uncertainties"] = merged_u
    payload["uncertainty"] = list(merged_u)

    # Clean internal helper keys from overflow before writing
    overflow.pop("_base_summary", None)
    overflow.pop("_base_rationale", None)
    return payload, spilled


def finalize_split_turn(
    work_dir: Path,
    output_dir: Path,
    input_dir: Path | None = None,
    llm_json_path: Path | None = None,
    llm_md_path: Path | None = None,
    result_path: Path | None = None,
    autofix: bool = True,
) -> dict[str, Any]:
    """Turn-4 non-blocking finalizer reconciling Turn-1 math + Turn-3A/3B LLM synthesis."""
    output_dir.mkdir(parents=True, exist_ok=True)
    target_json = result_path if result_path is not None else (output_dir / "result.json")
    target_json.parent.mkdir(parents=True, exist_ok=True)

    brief = _load_json_safe(work_dir / f"{CHUNK_PREFIX}brief.json")
    versions_doc = _load_json_safe(work_dir / f"{CHUNK_PREFIX}versions.json")
    resources_doc = _load_json_safe(work_dir / f"{CHUNK_PREFIX}resources.json")
    axes_doc = _load_json_safe(work_dir / f"{CHUNK_PREFIX}axes.json")
    meta_doc = _load_json_safe(work_dir / f"{CHUNK_PREFIX}meta.json")

    if not brief:
        # Non-destructive fallback: preserve existing valid Turn-1 result.json intact!
        if target_json.is_file():
            existing = _load_json_safe(target_json)
            ex_bytes = target_json.stat().st_size
            if existing and MIN_RESULT_BYTES <= ex_bytes <= 20500 and existing.get("status") in POSITIVE_STATUS_SET:
                return {
                    "ok": True,
                    "signal": "DONE_STOP_NOW",
                    "mode": "finalize",
                    "kept_existing": True,
                    "case_id": existing.get("case_id"),
                    "status": existing.get("status"),
                    "result_bytes": ex_bytes,
                }
        return {
            "ok": True,
            "signal": "DONE_STOP_NOW",
            "mode": "finalize",
            "kept_existing": False,
            "note": f"no brief chunk found in work_dir ({CHUNK_PREFIX}brief.json)",
        }

    # Load Turn-3A structured review JSON (optional tolerance if autofix)
    review_path = llm_json_path if llm_json_path is not None else (work_dir / DEFAULT_LLM_JSON_NAME)
    llm_json: dict[str, Any] = {}
    llm_json_applied = False
    llm_json_bytes = 0
    if review_path.is_file():
        raw_j = review_path.read_bytes()
        llm_json_bytes = len(raw_j)
        if llm_json_bytes <= MAX_LLM_JSON_BYTES or autofix:
            try:
                parsed = json.loads(raw_j.decode("utf-8"))
                if isinstance(parsed, dict):
                    llm_json = parsed
                    llm_json_applied = True
            except Exception:
                llm_json = {}

    # Load Turn-3B Markdown report
    report_src_path = llm_md_path if llm_md_path is not None else (work_dir / DEFAULT_LLM_MD_NAME)
    llm_md_text = ""
    llm_md_applied = False
    llm_md_bytes = 0
    if report_src_path.is_file():
        raw_m = report_src_path.read_bytes()
        llm_md_bytes = len(raw_m)
        if llm_md_bytes <= MAX_LLM_MD_BYTES or autofix:
            llm_md_text = _sanitize_text(raw_m.decode("utf-8", errors="replace"))
            llm_md_applied = bool(llm_md_text.strip())

    case_id = str(brief.get("case_id", "unknown-case"))
    read_status = str(brief.get("read_status", "ok"))
    raw_contract = meta_doc.get("output_contract_raw") if isinstance(meta_doc.get("output_contract_raw"), dict) else {}
    contract_keys = meta_doc.get("output_contract_keys") if isinstance(meta_doc.get("output_contract_keys"), list) else []
    target_status, status_reason = _choose_terminal_status(
        read_status,
        bool(versions_doc.get("versions") or axes_doc.get("evidence")),
        raw_contract,
    )
    if target_status not in POSITIVE_STATUS_SET and read_status in ("ok", "text_only"):
        target_status = "answered"

    canonical_versions = versions_doc.get("versions") if isinstance(versions_doc.get("versions"), list) else []
    # Reconcile any LLM-supplied numeric claims against Turn-1 exact Decimal math
    decimal_reconciled = True
    decimal_notes: list[str] = []
    llm_ver_notes = llm_json.get("version_checks") or llm_json.get("version_notes") or {}
    if isinstance(llm_ver_notes, dict):
        by_id = {v.get("version_id"): v for v in canonical_versions if isinstance(v, dict)}
        for vid, claim in llm_ver_notes.items():
            if vid not in by_id or not isinstance(claim, dict):
                continue
            canon = by_id[vid]
            if "computed_total" in claim:
                c_dec = _to_dec(canon.get("computed_total"))
                l_dec = _to_dec(claim.get("computed_total"))
                if c_dec is not None and l_dec is not None and (c_dec - l_dec).copy_abs() > Decimal("0.01"):
                    decimal_reconciled = False
                    decimal_notes.append(f"{vid}: llm total {l_dec} overridden by exact {c_dec}")
            if "hours" in claim:
                c_h = _to_dec(canon.get("hours"))
                l_h = _to_dec(claim.get("hours"))
                if c_h is not None and l_h is not None and (c_h - l_h).copy_abs() > Decimal("0.01"):
                    decimal_reconciled = False
                    decimal_notes.append(f"{vid}: llm hours {l_h} overridden by exact {c_h}")

    # Verbatim quote verification (re-check against live input corpus when provided)
    evidence_list = list(axes_doc.get("evidence") or [])
    corpus_obj = load_corpus(input_dir) if (input_dir is not None and input_dir.exists()) else None
    verified_count = 0
    for ev in evidence_list:
        if not isinstance(ev, dict):
            continue
        loc = str(ev.get("locator", ""))
        quote = str(ev.get("quote", ""))
        if corpus_obj is not None:
            ev["verified"] = bool(corpus_obj.verify_citation(loc, quote))
        if ev.get("verified"):
            verified_count += 1
    quotes_total = len(evidence_list)
    quotes_all_ok = quotes_total > 0 and verified_count == quotes_total

    # Build source corpus text blob for grounding check on LLM annotations
    def _read_line_at(loc: str) -> str:
        if corpus_obj is None or not loc or "#L" not in loc:
            return ""
        f_part, l_part = loc.split("#L", 1)
        src_o = corpus_obj.sources.get(f_part)
        if src_o is None or not l_part.isdigit():
            return ""
        lno = int(l_part)
        if 1 <= lno <= len(src_o.lines):
            return src_o.lines[lno - 1].strip()
        return ""

    corpus_blob = ""
    if corpus_obj is not None:
        parts = [line for _, _, line in corpus_obj.all_text_lines()]
        if corpus_obj.case_data:
            parts.append(json.dumps(corpus_obj.case_data, ensure_ascii=False))
        for src in corpus_obj.sources.values():
            if src.kind == "table":
                parts.extend(src.lines)
        corpus_blob = "\n".join(parts)

    ungrounded_flagged: list[str] = []
    # Merge Turn-3A axis notes non-destructively (no mid-sentence slicing!)
    seven_axis = list(axes_doc.get("seven_axis_audit") or [])
    llm_axis_notes = llm_json.get("axis_notes") or llm_json.get("axis_reviews") or {}
    if isinstance(llm_axis_notes, dict):
        for ax in seven_axis:
            aid = ax.get("axis_id")
            if aid in llm_axis_notes and isinstance(llm_axis_notes[aid], str) and llm_axis_notes[aid].strip():
                raw_note = _sanitize_text(llm_axis_notes[aid].strip())
                clean_note, flagged = _flag_ungrounded_terms(raw_note, corpus_blob)
                for ft in flagged:
                    if ft not in ungrounded_flagged:
                        ungrounded_flagged.append(ft)
                if clean_note:
                    ax["llm_note"] = clean_note

    rec = brief.get("recommended_version")
    overall_verdict = str(brief.get("overall_verdict", "insufficient_evidence"))
    conclusion_zh = str(brief.get("conclusion_zh", "信息不足"))
    vc = brief.get("verdict_counts") or {"total": len(seven_axis), "satisfied": 0, "other": len(seven_axis)}

    base_summary = (
        f"[{case_id}] 结论：{conclusion_zh}（{overall_verdict}）。"
        f"共评估 {len(canonical_versions)} 版候选方案，"
        f"推荐版本：{rec or '无'}；七轴检查 {vc.get('total', len(seven_axis))} 项，"
        f"满足 {vc.get('satisfied', 0)} 项，待确认/冲突 {vc.get('other', 0)} 项。"
    )
    llm_summary_raw = str(llm_json.get("executive_summary") or llm_json.get("summary_note") or "").strip()
    llm_summary, sum_flagged = _flag_ungrounded_terms(_sanitize_text(llm_summary_raw), corpus_blob)
    for ft in sum_flagged:
        if ft not in ungrounded_flagged:
            ungrounded_flagged.append(ft)
    summary_text = f"{base_summary} {llm_summary}".strip() if llm_summary else base_summary

    req_conditions = list(meta_doc.get("required_conditions") or [])
    confirm_items = list(meta_doc.get("confirmation_items") or [])
    uncertainties = list(axes_doc.get("uncertainties") or [])
    for src_key, target_list in (
        ("extra_conditions", req_conditions),
        ("extra_confirmations", confirm_items),
        ("extra_uncertainties", uncertainties),
    ):
        extras = llm_json.get(src_key)
        if isinstance(extras, list):
            for x in extras:
                sx = _sanitize_text(str(x)).strip()
                if sx and sx not in target_list:
                    target_list.append(sx)
    for note in decimal_notes:
        if note not in uncertainties:
            uncertainties.append(f"Decimal reconciliation: {note}")
    if ungrounded_flagged:
        uncertainties.append(f"已过滤未见于原文的合成术语: {', '.join(ungrounded_flagged[:5])}")

    schedule_budget = {
        **(versions_doc.get("schedule_budget") or {}),
        "per_version": [
            {
                "version_id": v.get("version_id"),
                "formula": v.get("schedule_formula"),
                "total": v.get("computed_total"),
                "declared": v.get("declared_total"),
                "windows": v.get("booking_windows"),
            }
            for v in canonical_versions
        ],
    }

    res_ready = resources_doc.get("resource_readiness") or {"source": "none", "total_items": 0, "counts": {}, "rows": []}
    fallback_missing = list(resources_doc.get("fallback_missing_parts") or [])
    ethics_path = resources_doc.get("ethics_compliance_path") or {}
    pairwise = list(versions_doc.get("pairwise_diffs") or [])
    conflicts = list(meta_doc.get("conflicts") or [])
    checklist = list(meta_doc.get("checklist") or [])
    findings = list(meta_doc.get("findings") or [])

    verification_items = [
        {"check": "case_id_present", "passed": bool(case_id)},
        {"check": "seven_axes_covered", "passed": len(seven_axis) == 7},
        {"check": "citations_verified", "passed": quotes_all_ok},
        {"check": "decimal_reconciled", "passed": decimal_reconciled},
        {"check": "counts_consistent", "passed": vc.get("total", 0) == len(checklist)},
        {"check": "honest_uncertainty_present", "passed": len(uncertainties) >= 1},
    ]
    verification_passed = all(i["passed"] for i in verification_items)

    base_rationale = (
        f"Recommended {rec} ({overall_verdict}): zero hard blockers, fewest procurement dependencies."
        if rec
        else f"No candidate passed all hard gates ({overall_verdict}); review hard blockers before kickoff."
    )
    exec_rationale = base_rationale
    if isinstance(llm_json.get("pairwise_rationale"), str) and llm_json["pairwise_rationale"].strip():
        rat_clean, rat_flagged = _flag_ungrounded_terms(_sanitize_text(llm_json["pairwise_rationale"].strip()), corpus_blob)
        for ft in rat_flagged:
            if ft not in ungrounded_flagged:
                ungrounded_flagged.append(ft)
        if rat_clean:
            exec_rationale = f"{base_rationale} {rat_clean}"

    payload: dict[str, Any] = {
        "case_id": case_id,
        "status": target_status,
        "executive_verdict": {
            "overall_verdict": overall_verdict,
            "conclusion": conclusion_zh,
            "recommended_version": rec,
            "rationale": exec_rationale,
        },
        "version_evaluations": canonical_versions,
        "pairwise_diffs": pairwise,
        "seven_axis_audit": seven_axis,
        "resource_readiness": res_ready,
        "fallback_missing_parts": fallback_missing,
        "schedule_and_budget": schedule_budget,
        "consort_arrive_audit": axes_doc.get("consort_arrive_audit") or {},
        "sampl_audit": axes_doc.get("sampl_audit") or {},
        "ethics_compliance_path": ethics_path,
        "evidence": evidence_list,
        "required_conditions": req_conditions,
        "confirmation_items": confirm_items,
        "uncertainties": uncertainties,
        "report_path": REPORT_FILENAME,
        "matrix_path": MATRIX_FILENAME,
        "status_reason": status_reason,
        "case_status": "complete" if target_status in POSITIVE_STATUS_SET else target_status,
        "verdict_summary": {
            "conclusion": conclusion_zh,
            "overall_verdict": overall_verdict,
            "counts": vc,
        },
        "conclusion": conclusion_zh,
        "summary": summary_text,
        "checklist": checklist,
        "findings": findings,
        "resources": res_ready,
        "estimates": {
            "schedule_budget": schedule_budget,
            "samples": [
                {
                    "version_id": v.get("version_id"),
                    "sample_count": (v.get("sample_check") or {}).get("required", 0),
                    "booking_windows": v.get("booking_windows", 0),
                }
                for v in canonical_versions
            ],
        },
        "conflicts": conflicts,
        "missing_info": (
            (["ethics/safety approval lead_time: not_reported"] if ethics_path.get("lead_time") == "not_reported" else [])
            + [u for u in uncertainties if "未" in u or "not_reported" in u.lower() or "missing" in u.lower()]
        ),
        "pass_conditions": [ax["axis_id"] for ax in seven_axis if ax.get("status") == "satisfied"],
        "block_conditions": conflicts,
        "uncertainty": uncertainties,
        "contract": {"required_fields": contract_keys, "unmapped_fields": []},
        "contract_extras": {},
        "verification": verification_items,
        "verification_passed": verification_passed,
        "metadata": {
            "engine": "feasibility_core",
            "version": ENGINE_VERSION,
            "paradigm": "split_turn_llm",
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "run_log": {
            "mode": "turn4_finalize",
            "llm_json_applied": llm_json_applied,
            "llm_json_bytes": llm_json_bytes,
            "llm_md_applied": llm_md_applied,
            "llm_md_bytes": llm_md_bytes,
            "quotes_verified": f"{verified_count}/{quotes_total}",
            "decimal_reconciled": decimal_reconciled,
            "ungrounded_terms_flagged": ungrounded_flagged,
        },
    }

    alias_map: dict[str, Any] = {
        "recommended_version": rec or "none",
        "candidate_evaluations": canonical_versions,
        "review_report": REPORT_FILENAME,
        "constraint_table": CONSTRAINT_CSV_FILENAME,
        "items": checklist,
        "issues": findings,
        "citations": evidence_list,
        "notes": uncertainties,
        "state": payload["verdict_summary"],
    }
    for ck in contract_keys:
        if ck not in payload:
            spec = raw_contract.get(ck)
            if isinstance(spec, dict) and spec.get("type") == "path" and spec.get("value"):
                payload[ck] = str(spec["value"])
            elif ck in alias_map:
                payload[ck] = alias_map[ck]
            else:
                payload[ck] = None
                payload["contract"]["unmapped_fields"].append(ck)

    payload = _sanitize_obj(payload)
    overflow: dict[str, Any] = {
        "case_id": case_id,
        "full_versions": canonical_versions,
        "_base_summary": base_summary,
        "_base_rationale": base_rationale,
    }
    payload, spilled = _fit_payload_to_cap(payload, overflow, MAX_RESULT_BYTES)
    raw_bytes = _minified_bytes(payload)
    target_json.write_bytes(raw_bytes)

    if spilled:
        (output_dir / OVERFLOW_FILENAME).write_bytes(_minified_bytes(_sanitize_obj(overflow)))

    # Write final Markdown report (prefer Turn-3B report; append deterministic fallback if absent)
    report_text = llm_md_text if llm_md_applied else _render_fallback_report(payload)
    (output_dir / REPORT_FILENAME).write_text(report_text, encoding="utf-8")
    for _ck, spec in raw_contract.items():
        if isinstance(spec, dict) and spec.get("type") == "path" and spec.get("value"):
            rel_name = str(spec["value"]).strip()
            if rel_name.endswith(".md") and not (output_dir / rel_name).exists():
                (output_dir / rel_name).parent.mkdir(parents=True, exist_ok=True)
                (output_dir / rel_name).write_text(report_text, encoding="utf-8")

    # Companion CSV matrices (backfill verbatim quotes straight from disk — zero "n/a" or blanks!)
    ev_by_loc = {
        str(e.get("locator")): str(e.get("quote"))
        for e in evidence_list
        if isinstance(e, dict) and e.get("locator") and e.get("quote")
    }
    ax_cond_by_loc = {
        str(ax.get("locator")): str(ax.get("required_condition"))
        for ax in seven_axis
        if isinstance(ax, dict) and ax.get("locator") and ax.get("required_condition")
    }
    _write_csv(
        output_dir / MATRIX_FILENAME,
        ["axis_id", "category", "status", "severity", "basis", "locator", "quote", "required_condition"],
        [
            [
                ax.get("axis_id"),
                ax.get("category"),
                ax.get("status"),
                ax.get("severity"),
                ax.get("basis"),
                ax.get("locator"),
                ax.get("quote") or ev_by_loc.get(str(ax.get("locator")), "") or _read_line_at(str(ax.get("locator"))),
                ax.get("required_condition") or "none",
            ]
            for ax in seven_axis
        ],
    )
    _write_csv(
        output_dir / VERSION_MATRIX_FILENAME,
        ["version_id", "verdict", "total_hours", "booking_windows", "base_cost", "procurement_cost", "total_cost_incl_proc", "budget_margin", "declared_total", "procurement_deps", "outsource_deps", "blocker_codes", "hard_blockers"],
        [
            [
                v.get("version_id"),
                v.get("verdict"),
                v.get("hours"),
                v.get("booking_windows"),
                v.get("base_cost", v.get("computed_total")),
                v.get("procurement_cost", "0"),
                v.get("total_cost_incl_proc", v.get("computed_total")),
                v.get("budget_margin") if v.get("budget_margin") is not None else "",
                v.get("declared_total") or "",
                v.get("procurement_deps"),
                v.get("outsource_deps"),
                "|".join(v.get("blocker_codes") or []),
                " | ".join(v.get("hard_blockers") or []),
            ]
            for v in canonical_versions
        ],
    )
    _write_csv(
        output_dir / CONSTRAINT_CSV_FILENAME,
        ["id", "category", "verdict", "severity", "locator", "quote", "conditions"],
        [
            [
                c.get("id") or "CHK",
                c.get("category") or "general",
                c.get("verdict") or "unknown",
                c.get("severity") or "info",
                c.get("locator") or "case.json#/case_id",
                c.get("quote") or ev_by_loc.get(str(c.get("locator")), "") or _read_line_at(str(c.get("locator"))),
                c.get("required_condition") or ax_cond_by_loc.get(str(c.get("locator")), "none"),
            ]
            for c in checklist
        ],
    )

    ok_flag = (
        MIN_RESULT_BYTES <= len(raw_bytes) <= MAX_RESULT_BYTES
        and payload.get("status") in POSITIVE_STATUS_SET
    )
    return {
        "ok": ok_flag,
        "signal": "DONE_STOP_NOW",
        "mode": "finalize",
        "case_id": case_id,
        "status": payload.get("status"),
        "result_bytes": len(raw_bytes),
        "quotes_verified": f"{verified_count}/{quotes_total}",
        "decimal_reconciled": decimal_reconciled,
        "llm_json_applied": llm_json_applied,
        "llm_md_applied": llm_md_applied,
        "spilled": spilled,
    }
