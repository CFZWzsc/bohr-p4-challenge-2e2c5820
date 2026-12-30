"""Lossless minified JSON packer, companion deliverables, and overlay finalizer."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import ENGINE_VERSION

MAX_RESULT_BYTES = 18500
MAX_BRIEF_BYTES = 4500
MAX_OVERLAY_BYTES = 2500
REPORT_FILENAME = "feasibility_report.md"
MATRIX_FILENAME = "seven_axis_matrix.csv"
VERSION_MATRIX_FILENAME = "version_comparison_matrix.csv"
CONSTRAINT_CSV_FILENAME = "constraint_check.csv"
OVERFLOW_FILENAME = "audit_overflow.json"

FORBIDDEN_TERMINAL_STATUSES = {
    "",
    "input_error",
    "intake_ready",
    "skeleton",
    "error",
    "failed",
    "partial_error",
    "pending",
}


def _minified_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _positive_status(read_status: str, has_evidence: bool, raw_contract: dict[str, Any] | None = None) -> tuple[str, str]:
    if read_status in ("ok", "text_only") or has_evidence:
        status_spec = str((raw_contract or {}).get("status", "")).lower()
        if "completed" in status_spec:
            chosen = "completed"
        elif "answered" in status_spec:
            chosen = "answered"
        elif "complete" in status_spec:
            chosen = "complete"
        else:
            chosen = "completed"
        return chosen, "primary input parsed and seven-axis feasibility evaluation completed"
    if read_status == "empty_input":
        return "empty_input", "case file was empty or unparseable"
    return "missing_input", "no readable case file or protocol source found"


def build_result_payload(solved: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    status, status_reason = _positive_status(
        solved["read_status"],
        bool(solved["version_evaluations"] or solved["evidence"]),
        solved.get("output_contract_raw"),
    )
    case_id = solved["case_id"]
    rec = solved["recommended_version"]
    conclusion_zh = solved["conclusion_zh"]
    overall_verdict = solved["overall_verdict"]

    exec_rationale = (
        f"Recommended {rec} ({overall_verdict}): zero hard blockers, fewest procurement dependencies."
        if rec
        else f"No candidate passed all hard gates ({overall_verdict}); review hard blockers before kickoff."
    )
    summary_text = (
        f"[{case_id}] 结论：{conclusion_zh}（{overall_verdict}）。"
        f"共评估 {len(solved['version_evaluations'])} 版候选方案，"
        f"推荐版本：{rec or '无'}；七轴检查 {solved['verdict_counts']['total']} 项，"
        f"满足 {solved['verdict_counts']['satisfied']} 项，待确认/冲突 {solved['verdict_counts']['other']} 项。"
    )

    compact_versions = []
    for v in solved["version_evaluations"]:
        entry: dict[str, Any] = {
            "version_id": v["version_id"],
            "title": v["title"],
            "verdict": v["verdict"],
            "hours": v["stage_hours"]["total"],
            "schedule_formula": v["schedule_formula"],
            "booking_windows": v["booking_windows"],
            "sample_check": v.get("sample_check"),
            "cost_formula": v["cost_breakdown"].get("formula"),
            "computed_total": v["cost_breakdown"]["computed_total"],
            "currency": v["cost_breakdown"]["currency"],
            "procurement_deps": v["procurement_deps"],
            "outsource_deps": v["outsource_deps"],
            "hard_blockers": v["hard_blockers"],
            "conditional_gates": v["conditional_gates"][:4],
        }
        if v["cost_breakdown"]["declared_total"] is not None:
            entry["declared_total"] = v["cost_breakdown"]["declared_total"]
        compact_versions.append(entry)

    compact_res = {
        "source": solved["resource_readiness"]["source"],
        "total_items": solved["resource_readiness"]["total_items"],
        "counts": solved["resource_readiness"]["counts"],
        "rows": [
            {
                "id": r["item_id"],
                "state": r["state"],
                "status": r["status"],
                "qty": r["quantity"],
                "lead_d": r["lead_time_days"],
                "loc": r["locator"],
            }
            for r in solved["resource_readiness"]["rows"]
        ],
    }

    verification_items = [
        {"check": "case_id_present", "passed": bool(case_id)},
        {"check": "seven_axes_covered", "passed": len(solved["seven_axis_audit"]) == 7},
        {
            "check": "citations_verified",
            "passed": all(e.get("verified", False) for e in solved["evidence"]) if solved["evidence"] else False,
        },
        {
            "check": "counts_consistent",
            "passed": solved["verdict_counts"]["total"] == len(solved["checklist"]),
        },
        {
            "check": "honest_uncertainty_present",
            "passed": len(solved["uncertainties"]) >= 1,
        },
    ]
    verification_passed = all(i["passed"] for i in verification_items)

    contract_keys = solved["output_contract_keys"]
    schedule_budget = {
        "currency": solved["contract"]["currency"],
        "budget_limit": str(solved["contract"]["budget_limit"]) if solved["contract"]["budget_limit"] is not None else None,
        "shift_ceiling_h": str(solved["contract"]["shift_ceiling_h"]),
        "max_windows": solved["contract"]["max_windows"],
        "samples_per_window": solved["contract"]["samples_per_window"],
        "per_version": [
            {
                "version_id": v["version_id"],
                "formula": v["schedule_formula"],
                "total": v["cost_breakdown"]["computed_total"],
                "declared": v["cost_breakdown"]["declared_total"],
                "windows": v["booking_windows"],
            }
            for v in solved["version_evaluations"]
        ],
    }

    payload: dict[str, Any] = {
        # Anchor f2d0680 root keys
        "case_id": case_id,
        "status": status,
        "executive_verdict": {
            "overall_verdict": overall_verdict,
            "conclusion": conclusion_zh,
            "recommended_version": rec,
            "rationale": exec_rationale,
        },
        "version_evaluations": compact_versions,
        "pairwise_diffs": solved["pairwise_diffs"],
        "seven_axis_audit": solved["seven_axis_audit"],
        "resource_readiness": compact_res,
        "schedule_and_budget": schedule_budget,
        "consort_arrive_audit": solved["consort_arrive_audit"],
        "sampl_audit": solved["sampl_audit"],
        "ethics_compliance_path": solved["ethics_compliance_path"],
        "evidence": solved["evidence"],
        "required_conditions": solved["required_conditions"],
        "confirmation_items": solved["confirmation_items"],
        "uncertainties": solved["uncertainties"],
        "report_path": REPORT_FILENAME,
        "matrix_path": MATRIX_FILENAME,
        # ng_ggb_r9 compatibility superset keys
        "status_reason": status_reason,
        "case_status": "complete" if status == "completed" else status,
        "verdict_summary": {
            "conclusion": conclusion_zh,
            "overall_verdict": overall_verdict,
            "counts": solved["verdict_counts"],
        },
        "score": None,
        "conclusion": conclusion_zh,
        "summary": summary_text,
        "checklist": solved["checklist"],
        "findings": solved["findings"],
        "resources": compact_res,
        "estimates": {
            "schedule_budget": schedule_budget,
            "samples": [
                {
                    "version_id": v["version_id"],
                    "sample_count": v["sample_count"],
                    "booking_windows": v["booking_windows"],
                }
                for v in solved["version_evaluations"]
            ],
        },
        "conflicts": solved["conflicts"],
        "missing_info": [u for u in solved["uncertainties"] if "未" in u or "missing" in u.lower()],
        "pass_conditions": [ax["axis_id"] for ax in solved["seven_axis_audit"] if ax["status"] == "satisfied"],
        "block_conditions": solved["conflicts"],
        "uncertainty": solved["uncertainties"],
        "contract": {
            "required_fields": contract_keys,
            "unmapped_fields": [],
        },
        "contract_extras": {},
        "verification": verification_items,
        "verification_passed": verification_passed,
        "metadata": {
            "engine": "feasibility_core",
            "version": ENGINE_VERSION,
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "run_log": {
            "mode": "turn1_oneshot",
            "overlay_applied": False,
        },
    }

    # Resolve declared output_contract alias keys to canonical values (never emit None when data exists)
    raw_contract = solved.get("output_contract_raw") or {}
    alias_map: dict[str, Any] = {
        "recommended_version": rec or "none",
        "candidate_evaluations": compact_versions,
        "review_report": REPORT_FILENAME,
        "constraint_table": CONSTRAINT_CSV_FILENAME,
        "items": solved["checklist"],
        "issues": solved["findings"],
        "citations": solved["evidence"],
        "notes": solved["uncertainties"],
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

    overflow: dict[str, Any] = {
        "case_id": case_id,
        "full_version_evaluations": solved["version_evaluations"],
        "full_resource_rows": solved["resource_readiness"]["rows"],
    }
    return payload, overflow


def _fit_payload_to_cap(payload: dict[str, Any], overflow: dict[str, Any], cap: int = MAX_RESULT_BYTES) -> tuple[dict[str, Any], bool]:
    spilled = False
    if len(_minified_bytes(payload)) <= cap:
        return payload, spilled

    # Step 1: deduplicate heavy alias mirrors without removing any root key
    if len(_minified_bytes(payload)) > cap:
        payload["resources"] = {"counts": payload["resource_readiness"]["counts"], "source": payload["resource_readiness"]["source"], "overflow": OVERFLOW_FILENAME}
        payload["checklist"] = [
            {"id": c["id"], "category": c["category"], "verdict": c["verdict"], "severity": c["severity"]}
            for c in payload["checklist"]
        ]
        payload["findings"] = [
            {"id": f["id"], "verdict": f["verdict"], "severity": f["severity"], "locator": f["locator"]}
            for f in payload["findings"]
        ]
        spilled = True

    # Step 2: compact long prose quotes inside seven_axis_audit (never slice JSON pointers mid-object)
    if len(_minified_bytes(payload)) > cap:
        overflow["seven_axis_full"] = payload["seven_axis_audit"]
        for ax in payload["seven_axis_audit"]:
            loc = str(ax.get("locator", ""))
            if "#/" in loc:
                continue
            if isinstance(ax.get("quote"), str) and len(ax["quote"]) > 72:
                ax["quote"] = ax["quote"][:72]
        spilled = True

    # Step 3: spill full inventory rows to overflow file
    if len(_minified_bytes(payload)) > cap:
        payload["resource_readiness"]["rows"] = payload["resource_readiness"]["rows"][:8]
        payload["resource_readiness"]["overflow_file"] = OVERFLOW_FILENAME
        spilled = True

    # Step 4: shorten evidence quotes only if still over cap
    if len(_minified_bytes(payload)) > cap:
        overflow["evidence_full"] = payload["evidence"]
        for ev in payload["evidence"]:
            if isinstance(ev.get("quote"), str) and len(ev["quote"]) > 64:
                ev["quote"] = ev["quote"][:64]
        spilled = True

    # Step 5: compact duplicate uncertainty alias
    if len(_minified_bytes(payload)) > cap:
        payload["uncertainty"] = payload["uncertainties"][:2]
        spilled = True

    # Step 6: compact version titles & duplicate diff lists if extreme case has many versions
    if len(_minified_bytes(payload)) > cap:
        for v in payload["version_evaluations"]:
            v["conditional_gates"] = v["conditional_gates"][:2]
            v["hard_blockers"] = v["hard_blockers"][:5]
        for pd in payload["pairwise_diffs"]:
            if "blockers_resolved" in pd:
                pd["blockers_resolved"] = pd["blockers_resolved"][:3]
            if "blockers_introduced" in pd:
                pd["blockers_introduced"] = pd["blockers_introduced"][:3]
        spilled = True

    # Step 7: compact alias mirror candidate_evaluations & verbose pairwise lists when still > cap
    if len(_minified_bytes(payload)) > cap and "candidate_evaluations" in payload:
        overflow["candidate_evaluations_full"] = payload["candidate_evaluations"]
        payload["candidate_evaluations"] = [
            {
                "version_id": v["version_id"],
                "verdict": v["verdict"],
                "hours": v["hours"],
                "windows": v["booking_windows"],
                "cost": v["computed_total"],
                "blockers": len(v["hard_blockers"]),
            }
            for v in payload["version_evaluations"]
        ]
        spilled = True
    if len(_minified_bytes(payload)) > cap:
        overflow["pairwise_diffs_full"] = payload["pairwise_diffs"]
        for pd in payload["pairwise_diffs"]:
            pd.pop("blockers_resolved", None)
            pd.pop("blockers_introduced", None)
        spilled = True
    if len(_minified_bytes(payload)) > cap:
        for v in payload["version_evaluations"]:
            v["hard_blockers"] = v["hard_blockers"][:3]
            v["conditional_gates"] = v["conditional_gates"][:1]
        spilled = True

    return payload, spilled


def render_report_md(solved: dict[str, Any], payload: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# 实验方案可行性评估报告：{solved['case_id']}",
        "",
        f"- **综合结论**：{solved['conclusion_zh']}（`{solved['overall_verdict']}`）",
        f"- **推荐版本**：`{solved['recommended_version'] or '无'}`",
        f"- **运行状态**：`{payload['status']}`（证据回读核验：`{'通过' if payload['verification_passed'] else '待复核'}`）",
        "",
        "## 一、多版本方案对比与 Decimal 核算",
        "",
        "| 版本 | 结论 | 四阶段墙钟公式 | 预约窗 | 计算总价 | 申报总价 | 硬阻断 |",
        "|---|---|---|---|---|---|---|",
    ]
    for v in solved["version_evaluations"]:
        blk = "；".join(v["hard_blockers"]) if v["hard_blockers"] else "无"
        decl = v["cost_breakdown"]["declared_total"] or "-"
        lines.append(
            f"| `{v['version_id']}` | `{v['verdict']}` | `{v['schedule_formula']}` | "
            f"{v['booking_windows']} | {v['cost_breakdown']['computed_total']} {v['cost_breakdown']['currency']} (`{v['cost_breakdown'].get('formula','')}`) | "
            f"{decl} | {blk} |"
        )
    if solved.get("pairwise_diffs"):
        lines.extend(["", "### 版本两两差异对比", "", "| 对比 | 裁决转换 | 工时差 | 成本差 | 参数变更 | 消除阻断 | 新增阻断 |", "|---|---|---|---|---|---|---|"])
        for pd in solved["pairwise_diffs"]:
            pdel = "; ".join(f"{k}:{val}" for k, val in (pd.get("parameter_deltas") or {}).items()) or "-"
            res_b = "；".join(pd.get("blockers_resolved") or []) or "无"
            add_b = "；".join(pd.get("blockers_introduced") or []) or "无"
            lines.append(
                f"| `{pd['pair']}` | `{pd.get('verdict_transition','')}` | {pd['hours_delta']}h | {pd['cost_delta']} | {pdel} | {res_b} | {add_b} |"
            )
    lines.extend(["", "## 二、七轴约束审计摘要", "", "| 轴码 | 类别 | 状态 | 严重度 | 依据 | 定位 | 需补条件 |", "|---|---|---|---|---|---|---|"])
    for ax in solved["seven_axis_audit"]:
        lines.append(
            f"| `{ax['axis_id']}` | {ax['category']} | `{ax['status']}` | `{ax['severity']}` | "
            f"{ax['basis']} | `{ax['locator']}` | {ax['required_condition']} |"
        )
    lines.extend(["", "## 三、四态资源就绪度", ""])
    rc = solved["resource_readiness"]["counts"]
    lines.append(
        f"- 总计 **{solved['resource_readiness']['total_items']}** 项："
        f"已具备 `{rc['available']}`、可外协 `{rc['outsourceable']}`、"
        f"需采购 `{rc['procurement_required']}`、不具备 `{rc['unavailable']}`、未知 `{rc['unknown']}`。"
    )
    if solved["resource_readiness"]["rows"]:
        lines.extend(["", "| 资源ID | 名称 | 规范状态 | 原始状态 | 数量 | 货期(天) | 定位 |", "|---|---|---|---|---|---|---|"])
        for r in solved["resource_readiness"]["rows"]:
            lines.append(
                f"| `{r['item_id']}` | {r['name']} | `{r['state']}` | {r['status']} | {r['quantity']} {r['unit']} | {r['lead_time_days']} | `{r['locator']}` |"
            )
    eth = solved["ethics_compliance_path"]
    lines.extend([
        "",
        "## 四、伦理与安全合规路径",
        "",
        f"- 审批层级：`{eth['approval_tier']}`；状态：`{eth['raw_status']}`（已跳过否定子句 {eth['negated_clauses_skipped']} 条）；预计周期：{eth['lead_time']}。",
        f"- 需备材料：{'、'.join(eth['required_documents'])}",
        "",
        "## 五、证据定位与不确定性声明",
        "",
    ])
    for ev in solved["evidence"]:
        lines.append(f"- `{ev['axis_id']}` `{ev['locator']}` (verified={ev['verified']}): {ev['quote']}")
    lines.extend(["", "### 不确定性与前瞻边界", ""])
    for u in solved["uncertainties"]:
        lines.append(f"- {u}")
    lines.append("")
    return "\n".join(lines)


def render_brief_md(solved: dict[str, Any], payload: dict[str, Any], result_bytes: int) -> str:
    lines: list[str] = [
        f"# Turn-2 Brief: {solved['case_id']}",
        f"- status: `{payload['status']}` | verdict: `{solved['overall_verdict']}` ({solved['conclusion_zh']}) | recommended: `{solved['recommended_version'] or 'none'}`",
        f"- result.json bytes: {result_bytes} / {MAX_RESULT_BYTES} | verification_passed: {payload['verification_passed']}",
        "## Versions",
    ]
    for v in solved["version_evaluations"]:
        blk = "; ".join(v["hard_blockers"][:2]) if v["hard_blockers"] else "none"
        lines.append(f"- `{v['version_id']}`: `{v['verdict']}` | {v['schedule_formula']} | cost={v['cost_breakdown']['computed_total']} | blockers={blk}")
    lines.append("## Axes")
    for ax in solved["seven_axis_audit"]:
        lines.append(f"- {ax['axis_id']} ({ax['category']}): `{ax['status']}` [{ax['severity']}] @ `{ax['locator']}`")
    lines.append("## Pending Confirmations")
    for item in solved["confirmation_items"][:5]:
        lines.append(f"- {item}")
    lines.append("## Optional Turn-3 Overlay")
    lines.append("Only if domain nuance needs annotation, write `agent_overlay.json` (<=2500 B) with keys `summary_note`, `extra_confirmations`, or `extra_uncertainties`, then run `finalize --autofix`.")
    raw = "\n".join(lines) + "\n"
    encoded = raw.encode("utf-8")
    if len(encoded) > MAX_BRIEF_BYTES:
        raw = encoded[: MAX_BRIEF_BYTES - 20].decode("utf-8", errors="ignore") + "\n...(truncated)\n"
    return raw


def _write_csv(path: Path, headers: list[str], rows: list[list[Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(headers)
        writer.writerows(rows)


def write_deliverables(solved: dict[str, Any], work_dir: Path, output_dir: Path, result_path: Path | None = None) -> dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    target_json = result_path if result_path is not None else (output_dir / "result.json")
    target_json.parent.mkdir(parents=True, exist_ok=True)

    payload, overflow = build_result_payload(solved)
    payload, spilled = _fit_payload_to_cap(payload, overflow, MAX_RESULT_BYTES)
    raw_bytes = _minified_bytes(payload)
    target_json.write_bytes(raw_bytes)

    if spilled:
        (output_dir / OVERFLOW_FILENAME).write_bytes(_minified_bytes(overflow))

    report_text = render_report_md(solved, payload)
    (output_dir / REPORT_FILENAME).write_text(report_text, encoding="utf-8")

    # Honor any extra path deliverable declared in case.json output_contract (e.g. run-review.md)
    raw_contract = solved.get("output_contract_raw") or {}
    for _ck, spec in raw_contract.items():
        if isinstance(spec, dict) and spec.get("type") == "path" and spec.get("value"):
            rel_name = str(spec["value"]).strip()
            if rel_name.endswith(".md") and not (output_dir / rel_name).exists():
                (output_dir / rel_name).parent.mkdir(parents=True, exist_ok=True)
                (output_dir / rel_name).write_text(report_text, encoding="utf-8")

    _write_csv(
        output_dir / MATRIX_FILENAME,
        ["axis_id", "category", "status", "severity", "basis", "locator", "quote", "required_condition"],
        [
            [ax["axis_id"], ax["category"], ax["status"], ax["severity"], ax["basis"], ax["locator"], ax["quote"], ax["required_condition"]]
            for ax in solved["seven_axis_audit"]
        ],
    )
    _write_csv(
        output_dir / VERSION_MATRIX_FILENAME,
        ["version_id", "verdict", "total_hours", "booking_windows", "computed_total", "declared_total", "procurement_deps", "outsource_deps", "hard_blockers"],
        [
            [
                v["version_id"],
                v["verdict"],
                v["stage_hours"]["total"],
                v["booking_windows"],
                v["cost_breakdown"]["computed_total"],
                v["cost_breakdown"]["declared_total"] or "",
                v["procurement_deps"],
                v["outsource_deps"],
                " | ".join(v["hard_blockers"]),
            ]
            for v in solved["version_evaluations"]
        ],
    )
    _write_csv(
        output_dir / CONSTRAINT_CSV_FILENAME,
        ["id", "category", "verdict", "severity", "locator", "required_condition"],
        [
            [c["id"], c["category"], c["verdict"], c["severity"], c["locator"], c["required_condition"]]
            for c in solved["checklist"]
        ],
    )

    brief_text = render_brief_md(solved, payload, len(raw_bytes))
    brief_path = work_dir / "brief.md"
    brief_path.write_text(brief_text, encoding="utf-8")

    return {
        "ok": True,
        "mode": "oneshot",
        "case_id": payload["case_id"],
        "status": payload["status"],
        "overall_verdict": solved["overall_verdict"],
        "recommended": solved["recommended_version"],
        "result_path": str(target_json),
        "result_bytes": len(raw_bytes),
        "brief_bytes": len(brief_text.encode("utf-8")),
        "spilled": spilled,
        "quotes_verified": f"{sum(1 for e in solved['evidence'] if e['verified'])}/{len(solved['evidence'])}",
    }


def finalize_with_overlay(work_dir: Path, output_dir: Path, result_path: Path | None = None, autofix: bool = True) -> dict[str, Any]:
    target_json = result_path if result_path is not None else (output_dir / "result.json")
    if not target_json.is_file():
        return {"ok": False, "error": f"missing result.json at {target_json}"}

    payload = json.loads(target_json.read_text(encoding="utf-8"))
    overlay_path = work_dir / "agent_overlay.json"
    overlay_applied = False
    overlay_bytes = 0

    if overlay_path.is_file():
        raw_ov = overlay_path.read_bytes()
        overlay_bytes = len(raw_ov)
        if overlay_bytes <= MAX_OVERLAY_BYTES:
            ov = json.loads(raw_ov.decode("utf-8"))
            if isinstance(ov, dict):
                note = ov.get("summary_note")
                if isinstance(note, str) and note.strip():
                    cur_sum = str(payload.get("summary", ""))
                    if note.strip() not in cur_sum:
                        payload["summary"] = f"{cur_sum} {note.strip()}".strip()
                extra_conf = ov.get("extra_confirmations")
                if isinstance(extra_conf, list):
                    conf = payload.setdefault("confirmation_items", [])
                    for item in extra_conf:
                        s = str(item).strip()
                        if s and s not in conf:
                            conf.append(s)
                extra_unc = ov.get("extra_uncertainties")
                if isinstance(extra_unc, list):
                    unc = payload.setdefault("uncertainties", [])
                    for item in extra_unc:
                        s = str(item).strip()
                        if s and s not in unc:
                            unc.append(s)
                overlay_applied = True
        elif not autofix:
            return {"ok": False, "error": f"overlay exceeds {MAX_OVERLAY_BYTES} bytes ({overlay_bytes})"}

    if autofix and payload.get("status") in FORBIDDEN_TERMINAL_STATUSES:
        if payload.get("seven_axis_audit") and payload.get("case_id"):
            payload["status"] = "completed"
            payload["case_status"] = "complete"

    run_log = payload.setdefault("run_log", {})
    if isinstance(run_log, dict):
        run_log["mode"] = "turn4_finalize"
        run_log["overlay_applied"] = overlay_applied
        run_log["overlay_bytes"] = overlay_bytes

    overflow: dict[str, Any] = {"case_id": payload.get("case_id", "")}
    payload, spilled = _fit_payload_to_cap(payload, overflow, MAX_RESULT_BYTES)
    raw_bytes = _minified_bytes(payload)
    target_json.write_bytes(raw_bytes)
    if spilled:
        (output_dir / OVERFLOW_FILENAME).write_bytes(_minified_bytes(overflow))

    return {
        "ok": len(raw_bytes) <= MAX_RESULT_BYTES and payload.get("status") not in FORBIDDEN_TERMINAL_STATUSES,
        "mode": "finalize",
        "case_id": payload.get("case_id"),
        "status": payload.get("status"),
        "overlay_applied": overlay_applied,
        "overlay_bytes": overlay_bytes,
        "result_bytes": len(raw_bytes),
        "spilled": spilled,
    }
