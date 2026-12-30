#!/usr/bin/env python3
"""Unified Harbor-strict CLI for seven-axis experimental feasibility review."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from feasibility_core.corpus import load_corpus  # noqa: E402
from feasibility_core.packager import (  # noqa: E402
    MAX_RESULT_BYTES,
    finalize_with_overlay,
    write_deliverables,
)
from feasibility_core.solver import solve_case  # noqa: E402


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


def _run_selftest() -> dict[str, object]:
    skill_root = SCRIPT_DIR.parent
    demo_dir = skill_root / "examples" / "ceramic_tff_demo"
    if not demo_dir.is_dir():
        return {"ok": False, "error": f"demo directory missing: {demo_dir}"}

    checks: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix="feasibility_selftest_") as tmp:
        tmp_path = Path(tmp)
        work = tmp_path / "work"
        out = tmp_path / "out"
        corpus = load_corpus(demo_dir)
        solved = solve_case(corpus)
        summary = write_deliverables(solved, work, out)
        res_file = out / "result.json"
        data = json.loads(res_file.read_text(encoding="utf-8"))
        checks.append({"test": "demo_oneshot_size", "ok": 0 < summary["result_bytes"] <= MAX_RESULT_BYTES})
        checks.append({"test": "positive_status", "ok": data.get("status") == "completed"})
        checks.append({"test": "seven_axes", "ok": len(data.get("seven_axis_audit", [])) == 7})
        checks.append({"test": "recommended_version", "ok": bool(data["executive_verdict"]["recommended_version"])})

        overlay_file = work / "agent_overlay.json"
        overlay_file.write_text(
            json.dumps({"summary_note": "selftest overlay verified", "extra_confirmations": ["check EHS ticket"]}, ensure_ascii=False),
            encoding="utf-8",
        )
        fin = finalize_with_overlay(work, out, autofix=True)
        data_after = json.loads(res_file.read_text(encoding="utf-8"))
        checks.append({"test": "overlay_finalize", "ok": bool(fin.get("ok") and fin.get("overlay_applied") and "selftest overlay verified" in data_after.get("summary", ""))})

    return {"ok": all(bool(c["ok"]) for c in checks), "mode": "selftest", "checks": checks}


def _emit(payload: dict[str, object]) -> None:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text.encode("utf-8")) > 2048:
        text = json.dumps({"ok": payload.get("ok"), "mode": payload.get("mode"), "case_id": payload.get("case_id")}, ensure_ascii=False)
    print(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seven-axis experimental feasibility review CLI")
    parser.add_argument("command", nargs="?", default="oneshot", help="oneshot | finalize | audit | selftest")
    parser.add_argument("--input", help="Input case directory")
    parser.add_argument("--case", help="Explicit case.json/input.json file or directory")
    parser.add_argument("--work", default="/app/work", help="Working directory for brief.md and agent_overlay.json")
    parser.add_argument("--output", help="Output directory or result.json path")
    parser.add_argument("--out", help="Alias for --output")
    parser.add_argument("--finalize", action="store_true", help="Run Turn-4 overlay finalize mode")
    parser.add_argument("--autofix", action="store_true", help="Enable non-destructive autofix checks")
    parser.add_argument("--selftest", action="store_true", help="Run built-in verification suite")
    args = parser.parse_args(argv)

    if args.selftest or args.command == "selftest":
        report = _run_selftest()
        _emit(report)
        return 0 if report.get("ok") else 1

    inp, explicit_case, work_dir, out_dir, result_path = _resolve_paths(args)

    if args.finalize or args.command in ("finalize", "audit"):
        report = finalize_with_overlay(work_dir, out_dir, result_path=result_path, autofix=args.autofix or True)
        _emit(report)
        return 0

    corpus = load_corpus(inp, explicit_case=explicit_case)
    solved = solve_case(corpus)
    summary = write_deliverables(solved, work_dir, out_dir, result_path=result_path)
    _emit(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
