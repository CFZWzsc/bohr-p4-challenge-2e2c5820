#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Thin CLI entrypoint for the Seven-Axis Nine-Checkpoint Experimental Feasibility Auditor."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
SCRIPT_DIR = Path(__file__).resolve().parent
PKG_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from feasibility_gate_lab.intake_parser import (
    CaseIntakeEngine,
    discover_runtime_case_targets,
    write_numbered_source_dump,
)
from feasibility_gate_lab.lossless_packager import (
    HARD_RESULT_BYTE_BUDGET,
    audit_existing_outputs,
    build_canonical_deliverables,
    compact_losslessly,
    detect_contract_deliverables,
    json_compact_bytes,
)
from feasibility_gate_lab.schedule_resource_solver import ScheduleResourceSolver
from feasibility_gate_lab.selftest_runner import run_adversarial_selftest
from feasibility_gate_lab.seven_axis_auditor import SevenAxisAuditor, render_feasibility_brief

STDOUT_BYTE_CAP = 2048


def _emit_compact(payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    encoded = raw.encode("utf-8")
    if len(encoded) > STDOUT_BYTE_CAP - 4:
        slim = {
            "ok": payload.get("ok", payload.get("selftest_ok", False)),
            "mode": payload.get("mode", "cli"),
            "case_id": payload.get("case_id"),
            "status": payload.get("status"),
            "summary": raw[: STDOUT_BYTE_CAP - 180],
        }
        raw = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.write(raw + "\n")


def _safe_slug(name: str, fallback_idx: int) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z._-]+", "_", str(name or "")).strip("._-")
    return cleaned or f"case_{fallback_idx + 1}"


def _resolve_paths(args: argparse.Namespace) -> tuple[Path, Path, Path, Path | None]:
    in_raw = args.case or args.input or "/input"
    in_path = Path(in_raw)
    out_raw = args.output or args.out or "/app/output"
    out_path = Path(out_raw)
    if out_path.suffix.lower() == ".json":
        result_override: Path | None = out_path
        out_dir = out_path.parent
    else:
        result_override = None
        out_dir = out_path
    work_dir = Path(args.work) if args.work else (out_dir / ".work_feasibility")
    return in_path, out_dir, work_dir, result_override


def _run_intake(in_path: Path, work_dir: Path) -> dict[str, Any]:
    engine = CaseIntakeEngine(pkg_root=PKG_ROOT)
    bundle = engine.ingest(in_path)
    solver = ScheduleResourceSolver()
    solved = solver.solve(bundle)
    auditor = SevenAxisAuditor()
    audit_rep = auditor.audit(bundle, solved)

    work_dir.mkdir(parents=True, exist_ok=True)
    src_dump = write_numbered_source_dump(bundle, work_dir)
    rep_name, mat_name, path_delivs = detect_contract_deliverables(bundle.output_contract)
    deliv_map = {"report": rep_name, "matrix": mat_name, **path_delivs}
    brief_path = render_feasibility_brief(bundle, solved, audit_rep, work_dir, deliverable_files=deliv_map)
    parsed_json = work_dir / "parsed_bundle.json"
    parsed_json.write_text(
        json.dumps(
            {"bundle": bundle.to_dict(), "solved": solved.to_dict(), "audit": audit_rep.to_dict()},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    return {
        "ok": True,
        "mode": "intake",
        "case_id": bundle.case_id,
        "input_state": bundle.input_state,
        "sources": len(bundle.documents),
        "plans": len(solved.plan_results),
        "recommended": solved.recommended_version,
        "overall_verdict": audit_rep.overall_verdict,
        "brief": str(brief_path),
        "source_lines": str(src_dump),
        "parsed_bundle": str(parsed_json),
    }


def _run_audit(in_path: Path, out_dir: Path, work_dir: Path, autofix: bool) -> dict[str, Any]:
    engine = CaseIntakeEngine(pkg_root=PKG_ROOT)
    bundle = engine.ingest(in_path)
    solver = ScheduleResourceSolver()
    solved = solver.solve(bundle)
    auditor = SevenAxisAuditor()
    audit_rep = auditor.audit(bundle, solved)
    res = audit_existing_outputs(bundle, solved, audit_rep, out_dir, work_dir, autofix=autofix)
    return {
        "ok": res.ok,
        "mode": "audit",
        "case_id": res.case_id,
        "status": res.status,
        "result_bytes": res.result_bytes,
        "missing_contract_keys": res.contract_missing_keys,
        "quotes": f"{res.quotes_verified}/{res.quotes_checked}",
        "verification_passed": res.verification_passed,
        "blocker_synced": res.blocker_sync.get("synchronized"),
        "honesty_ok": res.prospective_honesty.get("passed"),
        "sampl_violations": res.sampl_violations,
        "issues": res.issues[:8],
    }


def _run_oneshot(in_path: Path, out_dir: Path, work_dir: Path, result_override: Path | None) -> dict[str, Any]:
    engine = CaseIntakeEngine(pkg_root=PKG_ROOT)
    solver = ScheduleResourceSolver()
    auditor = SevenAxisAuditor()

    targets = discover_runtime_case_targets(in_path, skill_root=PKG_ROOT)
    primary_target = targets[0] if targets else {"dir": in_path, "case_file": None, "label": "input"}
    primary_input = primary_target["case_file"] if primary_target.get("case_file") is not None else primary_target["dir"]

    bundle = engine.ingest(primary_input)
    solved = solver.solve(bundle)
    audit_rep = auditor.audit(bundle, solved)

    work_dir.mkdir(parents=True, exist_ok=True)
    write_numbered_source_dump(bundle, work_dir)
    rep_name, mat_name, path_delivs = detect_contract_deliverables(bundle.output_contract)
    deliv_map = {"report": rep_name, "matrix": mat_name, **path_delivs}
    render_feasibility_brief(bundle, solved, audit_rep, work_dir, deliverable_files=deliv_map)
    primary_payload, pkg_res = build_canonical_deliverables(
        bundle, solved, audit_rep, out_dir, work_dir, result_file_override=result_override
    )

    # Multi-case handling when runtime exposes environment/cases/<CASE>/input.json siblings
    if len(targets) > 1:
        cases_root = out_dir / "cases"
        cases_root.mkdir(parents=True, exist_ok=True)
        mc_rows: list[dict[str, Any]] = [
            {
                "case_id": bundle.case_id,
                "status": pkg_res.status,
                "overall_verdict": audit_rep.overall_verdict,
                "result_file": "result.json",
            }
        ]
        used_slugs: set[str] = set()
        for idx, tgt in enumerate(targets[1:], start=1):
            sib_in = tgt["case_file"] if tgt.get("case_file") is not None else tgt["dir"]
            sb = engine.ingest(sib_in)
            ss = solver.solve(sb)
            sa = auditor.audit(sb, ss)
            slug = _safe_slug(sb.case_id, idx)
            if slug in used_slugs:
                slug = f"{slug}_{idx}"
            used_slugs.add(slug)
            sib_out_dir = cases_root / slug
            sib_json = cases_root / f"{slug}.json"
            _, s_res = build_canonical_deliverables(
                sb, ss, sa, sib_out_dir, work_dir / slug, result_file_override=sib_json
            )
            mc_rows.append(
                {
                    "case_id": sb.case_id,
                    "status": s_res.status,
                    "overall_verdict": sa.overall_verdict,
                    "result_file": f"cases/{slug}.json",
                }
            )
        primary_payload["multi_case"] = {"cases_reviewed": len(mc_rows), "cases": mc_rows}
        compacted_mc, comp_mc_rep = compact_losslessly(
            primary_payload, bundle.output_contract, work_dir=work_dir, byte_budget=HARD_RESULT_BYTE_BUDGET
        )
        target_json = result_override if result_override is not None else (out_dir / "result.json")
        target_json.write_bytes(json_compact_bytes(compacted_mc) + b"\n")
        pkg_res.result_bytes = comp_mc_rep.final_bytes

    return {
        "ok": pkg_res.ok,
        "mode": "oneshot",
        "case_id": pkg_res.case_id,
        "status": pkg_res.status,
        "overall_verdict": audit_rep.overall_verdict,
        "recommended": solved.recommended_version,
        "result_bytes": pkg_res.result_bytes,
        "deliverables": deliv_map,
        "quotes": f"{pkg_res.quotes_verified}/{pkg_res.quotes_checked}",
        "verification_passed": pkg_res.verification_passed,
        "cases": len(targets),
        "issues": pkg_res.issues[:6],
    }


def _write_emergency_fallback(out_dir: Path, result_override: Path | None, reason: str) -> None:
    target = result_override if result_override is not None else (out_dir / "result.json")
    fallback = {
        "case_id": "",
        "status": "input_error",
        "case_status": "input_error",
        "status_reason": reason,
        "conclusion": "信息不足",
        "summary": "入口发生不可恢复异常，已按降级口径写盘且未编造任何参数。",
        "evidence": [],
        "uncertainty": [{"type": "runtime_error", "detail": reason}],
        "verification": [{"check": "fallback_written", "passed": True, "detail": reason}],
        "verification_passed": False,
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(json_compact_bytes(fallback) + b"\n")
    except OSError:
        pass


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Seven-Axis Nine-Checkpoint Experimental Feasibility Gate CLI")
    ap.add_argument("command", nargs="?", choices=("intake", "audit", "oneshot"), default="oneshot")
    ap.add_argument("--input", default=None, help="Input directory containing case.json and source materials")
    ap.add_argument("--case", default=None, help="Explicit path to case.json or case directory")
    ap.add_argument("--work", default=None, help="Working directory for brief and parsed bundle")
    ap.add_argument("--output", "--out", dest="output", default=None, help="Output directory or result.json file path")
    ap.add_argument("--autofix", action="store_true", help="Backfill missing blockers/contract fields and compact losslessly")
    ap.add_argument("--selftest", action="store_true", help="Run adversarial self-test suite")
    return ap


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.selftest:
        report = run_adversarial_selftest(PKG_ROOT)
        _emit_compact(report)
        return 0 if report.get("selftest_ok") else 1

    in_path, out_dir, work_dir, result_override = _resolve_paths(args)
    try:
        if args.command == "intake":
            summary = _run_intake(in_path, work_dir)
            _emit_compact(summary)
            return 0
        if args.command == "audit":
            summary = _run_audit(in_path, out_dir, work_dir, autofix=args.autofix)
            _emit_compact(summary)
            return 0
        summary = _run_oneshot(in_path, out_dir, work_dir, result_override)
        _emit_compact(summary)
        return 0
    except Exception as exc:  # noqa: BLE001
        reason = f"cli_fallback:{type(exc).__name__}:{exc}"
        _write_emergency_fallback(out_dir, result_override, reason)
        _emit_compact({"ok": False, "mode": args.command, "status": "input_error", "error": reason[:200]})
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
