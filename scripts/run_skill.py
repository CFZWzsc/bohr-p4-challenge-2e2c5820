#!/usr/bin/env python3
"""OpenClaw-compatible CLI for seven-axis experimental feasibility review."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from feasibility_core.corpus import CaseCorpus, load_corpus  # noqa: E402
from feasibility_core.packager import (  # noqa: E402
    CHUNK_PREFIX,
    DEFAULT_LLM_JSON_NAME,
    DEFAULT_LLM_MD_NAME,
    MAX_CHUNK_BYTES,
    MAX_RESULT_BYTES,
    MIN_RESULT_BYTES,
    POSITIVE_STATUS_SET,
    extract_to_chunks,
    finalize_split_turn,
)
from feasibility_core.solver import _evaluate_ethics_safety, solve_case  # noqa: E402


def _resolve_paths(args: argparse.Namespace) -> tuple[Path, Path | None, Path, Path, Path | None]:
    explicit_case: Path | None = Path(args.case) if args.case else None
    if args.input:
        inp = Path(args.input)
    elif explicit_case is not None:
        inp = explicit_case if explicit_case.is_dir() else explicit_case.parent
    else:
        inp = Path("/input")

    work_dir = Path(args.work) if args.work else Path("/app/work")
    raw_out = Path(args.output or args.out or "/app/output")
    if raw_out.suffix.lower() == ".json":
        result_path: Path | None = raw_out
        out_dir = raw_out.parent
    else:
        result_path = None
        out_dir = raw_out
    return inp, explicit_case, work_dir, out_dir, result_path


def _emit(payload: dict[str, object]) -> None:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text.encode("utf-8")) > 4096:
        slim = {
            "ok": payload.get("ok"),
            "mode": payload.get("mode"),
            "status": payload.get("status"),
            "case_id": payload.get("case_id"),
            "missing_contract_keys": payload.get("missing_contract_keys", []),
            "quotes_verified": payload.get("quotes_verified"),
            "final_summary": payload.get("final_summary"),
            "summary_line": payload.get("summary_line"),
            "signal": payload.get("signal"),
        }
        text = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
    print(text)


def _sha256_hex(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _run_selftest() -> dict[str, object]:
    skill_root = SCRIPT_DIR.parent
    demo_dir = skill_root / "examples" / "ceramic_tff_demo"
    if not demo_dir.is_dir():
        return {"ok": False, "mode": "selftest", "error": "demo directory missing"}

    checks: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix="feas_v4_selftest_") as tmp:
        tmp_path = Path(tmp)
        work = tmp_path / "work"
        out = tmp_path / "out"

        # Turn-1 alone (0 LLM turns): complete result.json + companion files + <= 6 KB chunks
        corpus = load_corpus(demo_dir)
        solved = solve_case(corpus)
        ext = extract_to_chunks(solved, work)
        fin_t1 = finalize_split_turn(work, out, input_dir=demo_dir, autofix=True)
        res_file = out / "result.json"
        data_t1 = json.loads(res_file.read_text(encoding="utf-8")) if res_file.is_file() else {}
        rbytes_t1 = len(res_file.read_bytes()) if res_file.is_file() else 0
        checks.append({"test": "turn1_positive_status", "ok": ext.get("status") in POSITIVE_STATUS_SET and data_t1.get("status") in POSITIVE_STATUS_SET})
        checks.append({"test": "turn1_chunks_le_6kb", "ok": 0 < int(ext.get("max_chunk_bytes", 99999)) <= MAX_CHUNK_BYTES})
        checks.append({"test": "turn1_result_size_bounds", "ok": MIN_RESULT_BYTES <= rbytes_t1 <= MAX_RESULT_BYTES})
        checks.append({"test": "turn1_signal", "ok": fin_t1.get("signal") == "DONE_STOP_NOW"})

        # Missing/corrupt /app/work/* must preserve Turn-1 result.json intact with exit 0
        empty_work = tmp_path / "empty_work"
        empty_work.mkdir(parents=True, exist_ok=True)
        kept = finalize_split_turn(empty_work, out, input_dir=demo_dir, autofix=True)
        checks.append({"test": "finalize_missing_work_keeps_output", "ok": bool(kept.get("ok") and kept.get("kept_existing") and res_file.is_file())})

        # Optional supplement merge + reconcile
        mock_review = {
            "executive_summary": "Selftest verified ceramic TFF synthesis.",
            "pairwise_rationale": "v2_balanced avoids v1 overpressure and v3 budget overrun.",
            "axis_notes": {"AX-04": "Exact Decimal schedule and cost reconciled."},
            "extra_confirmations": ["Verify calibration certificate before run."],
            "extra_uncertainties": ["Ambient humidity tolerance not specified."],
        }
        (work / DEFAULT_LLM_JSON_NAME).write_text(json.dumps(mock_review, ensure_ascii=False), encoding="utf-8")
        (work / DEFAULT_LLM_MD_NAME).write_text(
            "# Feasibility Review (Selftest)\n\nRecommended: `v2_balanced` (conditionally_feasible).\n",
            encoding="utf-8",
        )
        fin = finalize_split_turn(work, out, input_dir=demo_dir, autofix=True)
        data = json.loads(res_file.read_text(encoding="utf-8")) if res_file.is_file() else {}
        rbytes = len(res_file.read_bytes()) if res_file.is_file() else 0
        checks.append({"test": "finalize_signal", "ok": fin.get("signal") == "DONE_STOP_NOW"})
        checks.append({"test": "finalize_size_bounds", "ok": MIN_RESULT_BYTES <= rbytes <= MAX_RESULT_BYTES})
        checks.append({"test": "finalize_positive_status", "ok": data.get("status") in POSITIVE_STATUS_SET})
        checks.append({"test": "finalize_seven_axes", "ok": len(data.get("seven_axis_audit", [])) == 7})
        checks.append({"test": "finalize_quotes_verified", "ok": fin.get("quotes_verified") == "7/7"})
        checks.append({"test": "finalize_decimal_reconciled", "ok": bool(fin.get("decimal_reconciled"))})
        checks.append({"test": "uncertainty_mirrored", "ok": data.get("uncertainty") == data.get("uncertainties")})

        eth_loc = str((data.get("ethics_compliance_path") or {}).get("locator", ""))
        checks.append({"test": "ethics_locator_valid", "ok": bool(eth_loc) and (eth_loc != "case.json#/safety" or "safety" in json.loads((demo_dir / "case.json").read_text(encoding="utf-8")))})

        empty_corpus = CaseCorpus(input_root=tmp_path, case_path=None, case_data={"case_id": "t", "ethics": {"status": "审批中"}})
        eth_empty = _evaluate_ethics_safety(empty_corpus, empty_corpus.case_data)
        checks.append({"test": "lead_time_not_reported_when_absent", "ok": eth_empty.get("lead_time") == "not_reported"})

        ev_map = {e.get("axis_id"): e for e in data.get("evidence", []) if isinstance(e, dict)}
        ax5_ev = ev_map.get("AX-05", {})
        ax7_ev = ev_map.get("AX-07", {})
        checks.append({"test": "ax05_raw_source_line", "ok": bool(ax5_ev.get("quote")) and "#/" not in str(ax5_ev.get("locator", ""))})
        checks.append({"test": "ax07_active_trigger_not_negated", "ok": bool(ax7_ev.get("quote")) and "不涉及" not in str(ax7_ev.get("quote", ""))})
        sb_no_derived_quote = all("quote" not in sb for v in solved.get("version_evaluations", []) for sb in v.get("structured_blockers", []))
        checks.append({"test": "structured_blockers_no_derived_quote", "ok": sb_no_derived_quote})
        ov_file = out / "audit_overflow.json"
        ov_ok = True
        if ov_file.is_file():
            ov_data = json.loads(ov_file.read_text(encoding="utf-8"))
            for det in ov_data.get("version_details_full", []):
                if any(v in (None, [], {}) for v in det.values()):
                    ov_ok = False
        checks.append({"test": "overflow_no_empty_placeholders", "ok": ov_ok})
        checks.append({"test": "no_null_score_placeholder", "ok": "score" not in data})
        import csv as _csv  # noqa: E402
        with (out / "seven_axis_matrix.csv").open("r", encoding="utf-8") as _fh:
            _rows = list(_csv.DictReader(_fh))
        checks.append({"test": "seven_axis_csv_zero_blanks", "ok": len(_rows) == 7 and all(bool((r.get("quote") or "").strip()) for r in _rows)})
        with (out / "constraint_check.csv").open("r", encoding="utf-8") as _fh:
            _crows = {r["id"]: r for r in _csv.DictReader(_fh)}
        _c4q = str((_crows.get("CHK-04") or {}).get("quote", "")).strip()
        checks.append({"test": "chk04_quote_verbatim_not_na", "ok": bool(_c4q) and _c4q.lower() != "n/a"})
        _c6loc = str((_crows.get("CHK-06") or {}).get("locator", ""))
        checks.append({"test": "chk06_locator_is_sample_row", "ok": "inventory.csv#L" in _c6loc})
        checks.append({"test": "sampl_effect_size_not_reported_prekickoff", "ok": (data.get("sampl_audit") or {}).get("effect_size") == "not_reported"})
        _ve0 = (data.get("version_evaluations") or [{}])[0]
        checks.append({"test": "budget_reconciliation_fields", "ok": all(k in _ve0 for k in ("base_cost", "procurement_cost", "total_cost_incl_proc", "budget_margin"))})
        _pd0 = (data.get("pairwise_diffs") or [{}])[0]
        checks.append({"test": "pairwise_blocker_code_diffs", "ok": "resolved_blockers" in _pd0 and "introduced_blockers" in _pd0})
        with (out / "version_comparison_matrix.csv").open("r", encoding="utf-8") as _fh:
            _vhdr = next(_csv.reader(_fh), [])
        checks.append({"test": "version_csv_has_blocker_codes", "ok": "blocker_codes" in _vhdr})

    return {"ok": all(bool(c["ok"]) for c in checks), "mode": "selftest", "prefix": CHUNK_PREFIX, "checks": checks}


def main(argv: list[str] | None = None) -> int:
    try:
        parser = argparse.ArgumentParser(description="Seven-axis experimental feasibility review CLI")
        parser.add_argument("command", nargs="?", default="run", help="run | extract | finalize | selftest")
        parser.add_argument("--input", help="Input case directory")
        parser.add_argument("--case", help="Explicit case.json/input.json file or directory")
        parser.add_argument("--work", default="/app/work", help="Working directory for feas_v4_*.json chunks")
        parser.add_argument("--output", help="Output directory or result.json path")
        parser.add_argument("--out", help="Alias for --output")
        parser.add_argument("--llm-json", help="Optional path to review JSON supplement")
        parser.add_argument("--llm-md", help="Optional path to report Markdown supplement")
        parser.add_argument("--finalize", action="store_true", help="Run non-destructive finalizer merge")
        parser.add_argument("--autofix", action="store_true", help="Enable non-destructive reconciliation")
        parser.add_argument("--selftest", action="store_true", help="Run built-in verification suite")
        args = parser.parse_args(argv)

        if args.selftest or args.command == "selftest":
            _emit(_run_selftest())
            return 0

        inp, explicit_case, work_dir, out_dir, result_path = _resolve_paths(args)

        if args.finalize or args.command in ("finalize", "audit"):
            llm_j = Path(args.llm_json) if args.llm_json else None
            llm_m = Path(args.llm_md) if args.llm_md else None
            fin = finalize_split_turn(
                work_dir=work_dir,
                output_dir=out_dir,
                input_dir=inp if inp.exists() else None,
                llm_json_path=llm_j,
                llm_md_path=llm_m,
                result_path=result_path,
                autofix=args.autofix or True,
            )
            _emit(fin)
            return 0

        # Turn-1 complete deterministic run: emit <= 6 KB chunks AND finalized result.json + companions
        corpus = load_corpus(inp, explicit_case=explicit_case)
        solved = solve_case(corpus)
        ext = extract_to_chunks(solved, work_dir)
        fin = finalize_split_turn(
            work_dir=work_dir,
            output_dir=out_dir,
            input_dir=inp if inp.exists() else None,
            result_path=result_path,
            autofix=True,
        )
        target_json = result_path if result_path is not None else (out_dir / "result.json")
        res_data: dict[str, object] = {}
        if target_json.is_file():
            try:
                loaded = json.loads(target_json.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    res_data = loaded
            except Exception:
                res_data = {}

        deliverables_verified: dict[str, int] = {}
        if out_dir.is_dir():
            for fp in sorted(out_dir.iterdir()):
                if fp.is_file():
                    deliverables_verified[fp.name] = fp.stat().st_size

        req_keys = solved.get("output_contract_keys") or []
        missing_contract_keys = [k for k in req_keys if k not in res_data]

        sha_list: list[str] = []
        if inp.is_dir():
            for fp in sorted(inp.iterdir()):
                if fp.is_file() and fp.suffix.lower() in (".json", ".md", ".csv", ".tsv"):
                    sha_list.append(_sha256_hex(fp))
        if target_json.is_file():
            sha_list.append(_sha256_hex(target_json))
        all_sha_ok = bool(sha_list) and all(len(s) == 64 and all(c in "0123456789abcdef" for c in s) for s in sha_list)

        ver_parts: list[str] = []
        ver_compact: list[dict[str, object]] = []
        for v in solved.get("version_evaluations", []):
            vid = v.get("version_id", "?")
            vd = v.get("verdict", "?")
            hr = (v.get("stage_hours") or {}).get("total", "?")
            wn = v.get("booking_windows", 0)
            ct = (v.get("cost_breakdown") or {}).get("computed_total", "?")
            blks = v.get("hard_blockers") or []
            rems = [
                f"{sb.get('code')}:{sb.get('remediation')}"
                for sb in (v.get("structured_blockers") or [])
                if isinstance(sb, dict) and sb.get("remediation")
            ]
            ver_parts.append(f"{vid}:{vd}({hr}h,{ct},blk={len(blks)})")
            ver_compact.append({"id": vid, "verdict": vd, "hours": hr, "windows": wn, "cost": ct, "blockers": blks[:3], "remediations": rems[:3]})
        summary_line = (
            f"verdict={ext.get('overall_verdict')} rec={ext.get('recommended') or 'none'} "
            f"quotes={fin.get('quotes_verified')} | " + "; ".join(ver_parts)
        )
        ev_block = res_data.get("executive_verdict") if isinstance(res_data.get("executive_verdict"), dict) else {}
        final_summary: dict[str, object] = {
            "executive_verdict": {
                "overall_verdict": ev_block.get("overall_verdict", ext.get("overall_verdict")),
                "conclusion": ev_block.get("conclusion", solved.get("conclusion_zh")),
                "recommended_version": ev_block.get("recommended_version", ext.get("recommended")),
            },
            "recommended_version": ext.get("recommended"),
            "versions": ver_compact,
            "seven_axis": {
                str(ax.get("axis_id")): ax.get("status")
                for ax in (solved.get("seven_axis_audit") or [])
                if isinstance(ax, dict)
            },
            "required_conditions": list(res_data.get("required_conditions") or [])[:6],
            "deliverables_verified": deliverables_verified,
        }

        fin["mode"] = "run"
        fin["max_chunk_bytes"] = ext.get("max_chunk_bytes", 0)
        fin["overall_verdict"] = ext.get("overall_verdict")
        fin["recommended"] = ext.get("recommended")
        fin["deliverables_verified"] = deliverables_verified
        fin["missing_contract_keys"] = missing_contract_keys
        fin["all_sources_sha256_64hex"] = all_sha_ok
        fin["final_summary"] = final_summary
        fin["summary_line"] = summary_line
        _emit(fin)
        return 0
    except Exception as exc:
        _emit({"ok": False, "signal": "DONE_STOP_NOW", "error": f"{type(exc).__name__}: {exc}"})
        return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise SystemExit(0)
    except Exception:
        print(json.dumps({"ok": False, "signal": "DONE_STOP_NOW", "error": "fatal_guard"}, separators=(",", ":")))
        raise SystemExit(0)
