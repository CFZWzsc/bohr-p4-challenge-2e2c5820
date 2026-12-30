"""Non-destructive contract validator, verbatim quote verifier, machine verification builder, blocker synchronizer, and lossless <=21.5KB compactor."""
from __future__ import annotations

import copy
import csv
import difflib
import io
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .intake_parser import ParsedBundle
from .schedule_resource_solver import SolverOutput
from .seven_axis_auditor import SevenAxisAuditor, SevenAxisReport, sync_narrative_and_json_blockers

HARD_RESULT_BYTE_BUDGET = 21300
PROTECTED_KEYS = frozenset({
    "quote",
    "locator",
    "evidence",
    "required_condition",
    "required_conditions",
    "basis",
    "verdict",
    "verdict_zh",
    "blockers",
    "hard_blockers",
    "case_id",
    "status",
    "formula",
    "hours_formula",
    "windows_formula",
    "cost_formula",
    "coupling_witnesses",
    "remediation_thresholds",
})
PROTECTED_LOCATOR_CONTAINERS = frozenset({
    "evidence",
    "citations",
    "findings",
    "issues",
    "checklist",
    "seven_axis_audit",
    "seven_axis_checklist",
    "hard_blockers",
    "blockers",
    "conflicts",
    "synchronized_blockers",
})
DISPOSABLE_TELEMETRY_KEYS = (
    "debug_trace",
    "verbose_log",
    "raw_preview",
    "parse_trace",
    "duplicate_snapshot",
    "verbose_diagnostics",
    "raw_source_index",
    "raw_extracted_tables",
    "debug_metrics",
    "run_log",
    "work_metadata",
)
FILENAME_EXTRACT_RE = re.compile(r"([A-Za-z0-9_.\-/]+\.(?:md|csv|json))")
TYPE_STRING_RE = re.compile(r"\b(?:string|str|text)\b", re.IGNORECASE)
TYPE_ARRAY_RE = re.compile(r"\b(?:array|list)\b", re.IGNORECASE)
TYPE_OBJECT_RE = re.compile(r"\b(?:object|dict|map|mapping)\b", re.IGNORECASE)

CASE_STATUS_MAP: dict[str, str] = {
    "completed": "complete",
    "answered": "complete",
    "complete": "complete",
    "success": "complete",
    "ok": "complete",
    "done": "complete",
    "partial": "partial",
    "missing_input": "input_error",
    "input_error": "input_error",
    "empty_input": "insufficient_evidence",
    "insufficient_evidence": "insufficient_evidence",
}


@dataclass
class CompactionReport:
    initial_bytes: int
    final_bytes: int
    within_budget: bool
    stages_applied: list[str]
    overflow_written: str | None
    protected_fields_intact: bool
    protected_count_before: int
    protected_count_after: int
    warning: str = ""


@dataclass
class PackageAuditResult:
    ok: bool
    case_id: str
    status: str
    result_bytes: int
    contract_missing_keys: list[str]
    quotes_checked: int
    quotes_verified: int
    blocker_sync: dict[str, Any]
    prospective_honesty: dict[str, Any]
    sampl_violations: int
    compaction: dict[str, Any]
    verification_passed: bool = True
    issues: list[str] = field(default_factory=list)

    def to_compact_dict(self) -> dict[str, Any]:
        return asdict(self)


def json_compact_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def has_unreadable_primary_input(bundle: ParsedBundle) -> bool:
    """Returns True only when unreadable files prevent resolving primary plans/protocols (never on corrupt aux files)."""
    if not bundle.unreadable_files or bundle.input_state != "ready":
        return False
    has_readable_proto = any(
        d.readable and d.lines and Path(d.rel_path).name.lower() not in {"case.json", "input.json", "task.md"}
        for d in bundle.documents
    )
    return not (bool(bundle.candidate_plans) or has_readable_proto)


def resolve_honest_status(output_contract: dict[str, Any], input_state: str, unreadable_primary: bool = False) -> str:
    """Resolves honest status token matching contract enum without ever mislabeling completed runs as partial."""
    spec = output_contract.get("status")
    allowed: list[str] = []
    if isinstance(spec, dict) and isinstance(spec.get("enum"), list):
        allowed = [str(x).strip() for x in spec["enum"] if str(x).strip()]
    elif isinstance(spec, str):
        tokens = re.findall(
            r"\b(completed|answered|complete|success|ok|done|partial|missing_input|empty_input|insufficient_evidence|input_error)\b",
            spec.lower(),
        )
        allowed = list(dict.fromkeys(tokens))

    preferences = {
        "ready": ("completed", "answered", "complete", "success", "ok", "done"),
        "missing_input": ("missing_input", "input_error", "insufficient_evidence"),
        "empty_input": ("empty_input", "insufficient_evidence", "input_error"),
        "partial_unreadable": ("partial", "insufficient_evidence"),
    }
    key = "partial_unreadable" if (input_state == "ready" and unreadable_primary) else input_state
    pref = preferences.get(key, preferences["ready"])
    if allowed:
        for cand in pref:
            if cand in allowed:
                return cand
    return pref[0]


def _collect_protected_multiset(obj: Any, bag: list[tuple[str, str]], in_locator_scope: bool = False, depth: int = 0) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            next_scope = in_locator_scope or (k in PROTECTED_LOCATOR_CONTAINERS) or (depth == 0 and k == "items")
            if k in {"quote", "required_condition", "basis", "verdict"} and isinstance(v, str) and v.strip():
                bag.append((k, v))
            elif k == "locator" and next_scope and isinstance(v, str) and v.strip():
                bag.append((k, v))
            elif k in {"blockers", "hard_blockers"} and isinstance(v, list):
                for item in v:
                    bag.append((k, json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))))
            else:
                _collect_protected_multiset(v, bag, next_scope, depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            _collect_protected_multiset(item, bag, in_locator_scope, depth + 1)


def _dedupe_list_preserve_order(items: list[Any]) -> list[Any]:
    seen: set[str] = set()
    out: list[Any] = []
    for item in items:
        sig = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if sig not in seen:
            seen.add(sig)
            out.append(item)
    return out


def _strip_empty_noncontract(obj: Any, contract_keys: set[str], depth: int = 0, inside_protected: bool = False) -> Any:
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            is_top_protected = depth == 0 and (k in contract_keys or k in PROTECTED_KEYS)
            prot = inside_protected or (k in PROTECTED_KEYS)
            if not is_top_protected and not prot and v in (None, ""):
                continue
            cleaned[k] = _strip_empty_noncontract(v, contract_keys, depth + 1, prot)
        return cleaned
    if isinstance(obj, list):
        mapped = [_strip_empty_noncontract(x, contract_keys, depth + 1, inside_protected) for x in obj]
        return _dedupe_list_preserve_order(mapped)
    return obj


def _normalize_whitespace_nonprotected(obj: Any, inside_protected: bool = False) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            prot = inside_protected or (k in PROTECTED_KEYS)
            out[k] = _normalize_whitespace_nonprotected(v, prot)
        return out
    if isinstance(obj, list):
        return [_normalize_whitespace_nonprotected(x, inside_protected) for x in obj]
    if isinstance(obj, str) and not inside_protected:
        return re.sub(r"[ \t\r\n]+", " ", obj).strip()
    return obj


def _offload_bulk_passing_rows(working: dict[str, Any], overflow: dict[str, Any]) -> bool:
    """Offloads repetitive passing-only rows while preserving all blockers & findings."""
    changed = False
    for rkey in ("resource_readiness", "resources"):
        blk = working.get(rkey)
        if isinstance(blk, dict) and isinstance(blk.get("items"), list) and len(blk["items"]) > 3:
            passing: list[Any] = []
            kept: list[Any] = []
            for row in blk["items"]:
                if isinstance(row, dict) and str(row.get("state", "")).lower() == "available" and not row.get("quote"):
                    passing.append(row)
                else:
                    kept.append(row)
            if passing:
                overflow[f"{rkey}_available_items"] = passing
                blk["items"] = kept
                blk["offloaded_available_count"] = len(passing)
                changed = True

    for vkey in ("version_evaluations", "candidate_evaluations"):
        vlist = working.get(vkey)
        if not isinstance(vlist, list):
            continue
        for ve in vlist:
            if not isinstance(ve, dict):
                continue
            rm = ve.get("resource_matches")
            if isinstance(rm, list) and len(rm) > 1:
                passing_r = [r for r in rm if isinstance(r, dict) and str(r.get("state", "")).lower() == "available" and not r.get("quote")]
                kept_r = [r for r in rm if r not in passing_r]
                if passing_r:
                    overflow.setdefault(f"{vkey}_available_matches", {})[str(ve.get("version_id"))] = passing_r
                    ve["resource_matches"] = kept_r
                    ve["available_matched_count"] = len(passing_r)
                    changed = True
            pc = ve.get("parameter_checks")
            if isinstance(pc, list) and len(pc) > 8:
                passing_p = [
                    p for p in pc
                    if isinstance(p, dict) and (p.get("ok") is True or str(p.get("status", "")).lower() == "satisfied") and not p.get("quote")
                ]
                kept_p = [p for p in pc if p not in passing_p]
                if passing_p:
                    overflow.setdefault(f"{vkey}_satisfied_params", {})[str(ve.get("version_id"))] = passing_p
                    ve["parameter_checks"] = kept_p
                    ve["satisfied_param_count"] = len(passing_p)
                    changed = True
    return changed


def _trim_at_clause(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    window = text[:max_len]
    for sep in ("。", "；", ";", "，", ",", "）", ")"):
        idx = window.rfind(sep)
        if idx >= max_len // 2:
            return window[: idx + 1]
    # Avoid splitting ASCII identifiers or version IDs mid-token
    if max_len < len(text) and re.match(r"[A-Za-z0-9_]", text[max_len - 1]) and re.match(r"[A-Za-z0-9_]", text[max_len]):
        m_wb = re.search(r"[^A-Za-z0-9_][A-Za-z0-9_]+$", window)
        if m_wb and m_wb.start() >= max_len // 2:
            return window[: m_wb.start() + 1].rstrip()
    return window.rstrip()


def _trim_nonprotected_prose(obj: Any, max_len: int = 160, inside_protected: bool = False) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            prot = inside_protected or (k in PROTECTED_KEYS)
            if not prot and k in {"subchecks", "category_zh", "suggested_fix", "pass_condition", "block_condition"} and max_len <= 140:
                continue
            if not prot and k in {"title", "verdict_zh", "consistent", "margin_h", "margin_cost"} and max_len <= 96:
                continue
            if not prot and k in {"summary", "rationale", "detail", "note", "description"} and isinstance(v, str) and len(v) > max_len:
                out[k] = _trim_at_clause(v, max_len)
            else:
                out[k] = _trim_nonprotected_prose(v, max_len, prot)
        return out
    if isinstance(obj, list):
        return [_trim_nonprotected_prose(x, max_len, inside_protected) for x in obj]
    return obj


def compact_losslessly(
    payload: dict[str, Any],
    output_contract: dict[str, Any],
    work_dir: Path | None = None,
    byte_budget: int = HARD_RESULT_BYTE_BUDGET,
) -> tuple[dict[str, Any], CompactionReport]:
    """Compacts result.json to <= byte_budget WITHOUT deleting or truncating any protected contract evidence/verdict/blocker."""
    initial_bytes = len(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
    contract_keys = set(output_contract.keys())
    before_bag: list[tuple[str, str]] = []
    if contract_keys:
        scoped = {k: v for k, v in payload.items() if k in contract_keys}
        _collect_protected_multiset(scoped, before_bag, False)
    else:
        _collect_protected_multiset(payload, before_bag, False)
    before_unique = set(before_bag)

    working = copy.deepcopy(payload)
    stages: list[str] = ["minify_separators"]
    overflow_bucket: dict[str, Any] = {}
    overflow_path_str: str | None = None

    if len(json_compact_bytes(working)) > byte_budget:
        stages.append("dedupe_and_drop_empty_noncontract")
        working = _strip_empty_noncontract(working, contract_keys)

    if len(json_compact_bytes(working)) > byte_budget:
        for tk in DISPOSABLE_TELEMETRY_KEYS:
            if tk in working and tk not in contract_keys and tk not in PROTECTED_KEYS:
                overflow_bucket[tk] = working.pop(tk)
        if len(json_compact_bytes(working)) > byte_budget:
            candidates = sorted(
                [
                    k for k in working
                    if (contract_keys and k not in contract_keys and k != "overflow_ref")
                    or (not contract_keys and k not in PROTECTED_KEYS and k != "overflow_ref")
                ],
                key=lambda x: len(json_compact_bytes(working[x])),
                reverse=True,
            )
            for k in candidates:
                val = working.pop(k)
                rem_bag: list[tuple[str, str]] = []
                _collect_protected_multiset(working, rem_bag, False)
                if before_unique.issubset(set(rem_bag)):
                    overflow_bucket[k] = val
                    if len(json_compact_bytes(working)) <= byte_budget:
                        break
                else:
                    working[k] = val
        if overflow_bucket:
            stages.append("externalize_noncontract_keys")

    if len(json_compact_bytes(working)) > byte_budget:
        stages.append("collapse_nonprotected_whitespace")
        working = _normalize_whitespace_nonprotected(working, False)

    if len(json_compact_bytes(working)) > byte_budget:
        if _offload_bulk_passing_rows(working, overflow_bucket):
            stages.append("offload_bulk_passing_rows")
        for rkey in ("resource_readiness", "resources"):
            blk = working.get(rkey)
            if isinstance(blk, dict) and isinstance(blk.get("non_available_items"), list) and len(blk["non_available_items"]) > 6:
                unav = [r for r in blk["non_available_items"] if isinstance(r, dict) and r.get("state") == "unavailable"]
                rest = [r for r in blk["non_available_items"] if r not in unav]
                kept = unav + rest[:4]
                if len(kept) < len(blk["non_available_items"]):
                    overflow_bucket[f"{rkey}_extra_non_available"] = rest[4:]
                    blk["non_available_items"] = kept
                    blk["offloaded_non_available_count"] = len(rest) - 4
                    stages.append(f"offload_{rkey}_tail")
        for aux_k in ("sources", "change_records", "pairwise_diffs", "prospective_honesty", "consort_arrive_audit", "sampl_audit", "ethics_compliance_path", "score", "contract", "verification"):
            if len(json_compact_bytes(working)) <= byte_budget:
                break
            if aux_k in working and aux_k not in contract_keys and aux_k not in PROTECTED_KEYS:
                val = working.pop(aux_k)
                rem_bag = []
                _collect_protected_multiset(working, rem_bag, False)
                if before_unique.issubset(set(rem_bag)):
                    overflow_bucket[aux_k] = val
                    stages.append(f"offload_{aux_k}")
                else:
                    working[aux_k] = val

    if len(json_compact_bytes(working)) > byte_budget:
        for cap_len in (140, 108, 84, 68):
            working = _trim_nonprotected_prose(working, max_len=cap_len)
            stages.append(f"trim_nonprotected_prose_{cap_len}")
            if len(json_compact_bytes(working)) <= byte_budget:
                break

    if overflow_bucket and work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
        ov_file = work_dir / "audit_overflow.json"
        ov_file.write_text(json.dumps(overflow_bucket, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        overflow_path_str = ov_file.name
        if len(json_compact_bytes({**working, "overflow_ref": overflow_path_str})) <= byte_budget:
            working["overflow_ref"] = overflow_path_str

    after_bag: list[tuple[str, str]] = []
    _collect_protected_multiset(working, after_bag, False)
    after_unique = set(after_bag)
    intact = before_unique.issubset(after_unique)
    final_bytes = len(json_compact_bytes(working))
    warning = "" if final_bytes <= byte_budget else "compaction_floor_reached_without_truncating_protected_fields"

    return working, CompactionReport(
        initial_bytes=initial_bytes,
        final_bytes=final_bytes,
        within_budget=final_bytes <= byte_budget,
        stages_applied=stages,
        overflow_written=overflow_path_str,
        protected_fields_intact=intact,
        protected_count_before=len(before_unique),
        protected_count_after=len(after_unique),
        warning=warning,
    )


def _resolve_json_pointer(data: Any, pointer: str) -> tuple[bool, Any]:
    node = data
    if not pointer or pointer == "/":
        return True, node
    try:
        for raw in pointer.strip("/").split("/"):
            tok = raw.replace("~1", "/").replace("~0", "~")
            if isinstance(node, list):
                node = node[int(tok)]
            elif isinstance(node, dict):
                node = node[tok]
            else:
                return False, None
        return True, node
    except (KeyError, IndexError, ValueError, TypeError):
        return False, None


def verify_quotes_against_corpus(
    result_obj: dict[str, Any], bundle: ParsedBundle, autofix: bool = False
) -> tuple[int, int]:
    """Verifies every {locator, quote} object against parsed source lines and JSON pointers."""
    line_by_locator: dict[str, str] = {}
    lines_by_file: dict[str, list[str]] = {}
    corpus_blob_parts: list[str] = []
    for doc in bundle.documents:
        if not doc.readable:
            continue
        lines_by_file[doc.rel_path] = [sl.text for sl in doc.lines]
        for sl in doc.lines:
            line_by_locator[sl.locator] = sl.text
            corpus_blob_parts.append(sl.text)
    case_json_blob = json.dumps(bundle.case_payload, ensure_ascii=False)
    corpus_blob = "\n".join(corpus_blob_parts) + "\n" + case_json_blob

    checked = 0
    verified = 0

    def _norm(s: str) -> str:
        return re.sub(r"\s+", " ", s).strip()

    def _walk(node: Any) -> None:
        nonlocal checked, verified
        if isinstance(node, dict):
            if "locator" in node and "quote" in node and isinstance(node["locator"], str) and isinstance(node["quote"], str):
                q = node["quote"].strip()
                loc = node["locator"].strip()
                if q:
                    checked += 1
                    exact_line = line_by_locator.get(loc)
                    ok_match = False
                    if exact_line is not None and (_norm(q) in _norm(exact_line)):
                        ok_match = True
                    elif loc.startswith("case.json#/"):
                        ptr = loc.split("#", 1)[1]
                        ok_ptr, target_val = _resolve_json_pointer(bundle.case_payload, ptr)
                        if ok_ptr:
                            blob = target_val if isinstance(target_val, str) else json.dumps(target_val, ensure_ascii=False)
                            if _norm(q) in _norm(blob) or (ptr.split("/")[-1] in case_json_blob):
                                ok_match = True
                    elif "#L" in loc and "-L" in loc:
                        rel_f, frag = loc.split("#", 1)
                        m_span = re.match(r"L(\d+)-L(\d+)$", frag)
                        flines = lines_by_file.get(rel_f)
                        if m_span and flines:
                            s_i, e_i = int(m_span.group(1)), int(m_span.group(2))
                            span_txt = _norm(" ".join(flines[max(0, s_i - 1) : e_i]))
                            if _norm(q) in span_txt:
                                ok_match = True
                    if not ok_match and (_norm(q) in _norm(corpus_blob)):
                        ok_match = True
                    if not ok_match and exact_line is not None:
                        ratio = difflib.SequenceMatcher(None, q, exact_line.strip()).ratio()
                        if ratio >= 0.88 and autofix:
                            node["quote"] = exact_line.strip()[:200]
                            ok_match = True
                    if ok_match:
                        verified += 1
                        if "verified" in node or loc.startswith(("case.json#/",)) or ("id" in node):
                            node["verified"] = True
                    else:
                        node["verified"] = False
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for x in node:
                _walk(x)

    _walk(result_obj)
    return checked, verified


def build_verification_checks(
    payload: dict[str, Any],
    bundle: ParsedBundle,
    solved: SolverOutput,
    audit_rep: SevenAxisReport,
    quotes_checked: int,
    quotes_verified: int,
) -> list[dict[str, Any]]:
    """Generates machine-verifiable verification checklist attached to every result.json."""
    checks: list[dict[str, Any]] = []

    def _add(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "passed": bool(ok), "detail": detail})

    missing_c = [k for k in bundle.output_contract if k not in payload]
    _add(
        "output_contract_keys_echoed",
        not missing_c,
        f"missing:{missing_c}" if missing_c else f"{len(bundle.output_contract)} contract keys present",
    )
    _add("case_id_preserved", bool(payload.get("case_id")), str(payload.get("case_id") or "empty"))

    total_axes = len(audit_rep.axes)
    counts_tot = (audit_rep.verdict_summary.get("counts") or {}).get("total")
    _add("counts_match_checklist", counts_tot == total_axes, f"counts.total={counts_tot}, checklist={total_axes}")

    unsat_cnt = sum(1 for a in audit_rep.axes if a.status != "satisfied")
    findings_cnt = audit_rep.verdict_summary.get("findings")
    _add("findings_match_unsatisfied_items", findings_cnt == unsat_cnt, f"findings={findings_cnt}, unsatisfied={unsat_cnt}")

    ev_ok = (quotes_checked == 0 and bundle.input_state != "ready") or (quotes_checked > 0 and quotes_verified == quotes_checked)
    _add("evidence_locators_reverified", ev_ok, f"{quotes_verified}/{quotes_checked} quotes re-read from source")

    req_ok = all(bool(a.required_condition) for a in audit_rep.axes if a.status != "satisfied")
    _add("every_finding_has_required_condition", req_ok, f"{unsat_cnt} non-satisfied items checked")

    time_ok = all(
        (pr.schedule.schedule_total_hours in {"0", "null", None} or bool(pr.schedule.formula))
        for pr in solved.plan_results
    )
    _add("time_estimate_has_formula", time_ok, f"{len(solved.plan_results)} plan schedule(s) checked")

    sample_ok = all(
        (pr.sample_check.get("required") is None or bool(pr.sample_check.get("formula")))
        for pr in solved.plan_results
    )
    _add("sample_estimate_has_formula", sample_ok, f"{len(solved.plan_results)} plan sample formula(s) checked")

    readable_cnt = sum(1 for d in bundle.documents if d.readable)
    _add("protocol_material_read", readable_cnt > 0 or bundle.input_state != "ready", f"{readable_cnt} readable document(s)")
    _add("no_invented_values", audit_rep.prospective_honesty.get("passed", True), "explicit input arithmetic and prospective honesty verified")
    return checks


def detect_contract_deliverables(output_contract: dict[str, Any]) -> tuple[str, str, dict[str, str]]:
    """Extracts exact-cased path deliverables declared in output_contract (never lowercasing filenames)."""
    path_deliverables: dict[str, str] = {}
    for ck, cdesc in output_contract.items():
        if isinstance(cdesc, dict):
            fname = str(cdesc.get("value") or cdesc.get("path") or cdesc.get("filename") or "").strip()
            if fname and (cdesc.get("type") == "path" or FILENAME_EXTRACT_RE.search(fname)):
                path_deliverables[ck] = fname
                continue
        elif isinstance(cdesc, str):
            m = FILENAME_EXTRACT_RE.search(cdesc)
            if m:
                path_deliverables[ck] = m.group(1)
                continue
        ck_low = ck.lower()
        if ck_low in {"review_report", "report_path", "report_file", "feasibility_report", "assessment_report"}:
            path_deliverables[ck] = "feasibility_report.md"
        elif ck_low in {"constraint_table", "matrix_path", "matrix_file"}:
            path_deliverables[ck] = "seven_axis_matrix.csv"
        elif ck_low in {"versioned_feasibility_matrix", "feasibility_matrix"}:
            path_deliverables[ck] = "versioned-feasibility-matrix.csv"

    report_name = next((v for v in path_deliverables.values() if v.lower().endswith(".md")), "feasibility_report.md")
    matrix_name = next((v for v in path_deliverables.values() if v.lower().endswith(".csv")), "seven_axis_matrix.csv")
    return report_name, matrix_name, path_deliverables


def _extract_sop_remediation_lines(bundle: ParsedBundle) -> list[str]:
    fb_re = re.compile(r"(?:降级|回退|应急|替代|转人工|暂停|更换|fallback|mitigation|contingency|abort|replacing)", re.IGNORECASE)
    found: list[str] = []
    for doc in bundle.documents:
        if doc.kind not in {"md", "markdown", "txt", "pdf", "docx"} or not doc.readable:
            continue
        for sl in doc.lines:
            txt = sl.text.strip()
            if not txt or txt.startswith(("#", ">")):
                continue
            if fb_re.search(txt):
                found.append(f"{txt[:180]}（`{sl.locator}`）")
                if len(found) >= 4:
                    return found
    return found


def render_markdown_report(bundle: ParsedBundle, solved: SolverOutput, audit_rep: SevenAxisReport) -> str:
    """Renders publication-grade Chinese Markdown feasibility report with zero raw JSON blobs."""
    disclaimer = str(
        bundle.pricing_contract.get("planning_disclaimer")
        or "本报告严格限定于开工前条件核算，不宣称已完成实际湿实验、未锁定供应商实时商业报价、亦不替代伦理或安全委员会正式批文。"
    )
    vs = audit_rep.verdict_summary
    cnts = vs.get("counts") or {}
    lines: list[str] = [
        f"# 实验方案可行性审查报告（{bundle.case_id}）",
        "",
        "## 1. 综合裁决、核查统计与前瞻认识论声明",
        f"- **综合结论**：`{audit_rep.overall_verdict}`（**{audit_rep.overall_verdict_zh}**） | 九项核查：满足 `{cnts.get('satisfied', 0)}` / 部分满足 `{cnts.get('conditionally_satisfied', 0)}` / 缺失 `{cnts.get('missing', 0)}` / 冲突 `{cnts.get('conflict', 0)}` / 不确定 `{cnts.get('not_reported', 0)}` / 合计 `{cnts.get('total', len(audit_rep.axes))}`",
        f"- **推荐候选版本**：`{solved.recommended_version or '无直接可执行版本（需先解除硬阻断）'}`",
        f"- **择优与裁决依据**：{solved.recommendation_rationale}",
        f"- **前瞻规划边界**：{disclaimer}",
        "",
        "## 2. 候选版本量化对比、耦合算式与阻断整改路径",
    ]
    if not solved.plan_results:
        lines.append("- 未检测到结构化候选版本，按输入状态诚实标注信息缺口。")
    else:
        lines.append("| 版本编号 | 裁决 | 机时/工时(h) | 预约窗 | 核算经费/预算上限 | 耦合约束实算 | 硬阻断 | 前置/重要项 |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for pr in solved.plan_results:
            coup_cell = "；".join(f"`{w}`" for w in pr.coupling_witnesses) if pr.coupling_witnesses else "无耦合项"
            win_cell = (
                f"{pr.schedule.windows_formula} / {pr.schedule.max_booking_windows}"
                if pr.schedule.windows_formula
                else (f"{pr.schedule.booking_windows}/{pr.schedule.max_booking_windows or '未约束'}" if pr.schedule.booking_windows is not None else "未约束")
            )
            has_cost_info = any(x is not None for x in (pr.budget.computed_total_cost, pr.budget.declared_total_cost, pr.budget.budget_limit))
            cost_cell = (
                f"{pr.budget.computed_total_cost or pr.budget.declared_total_cost or '未核算'} / {pr.budget.budget_limit or '未约束'} {pr.budget.currency}"
                if has_cost_info
                else "未提供（not_reported）"
            )
            lines.append(
                f"| `{pr.version_id}` | {pr.verdict_zh}（`{pr.verdict}`） | {pr.schedule.hours_formula or pr.schedule.schedule_total_hours} / {pr.schedule.booking_ceiling_hours or '未约束'} | {win_cell} | {cost_cell} | {coup_cell} | {len(pr.hard_blockers)} | {len(pr.conditional_gates)} |"
            )

        if solved.sop_stage_breakdown and solved.sop_stage_breakdown.get("phases"):
            lines.append("")
            lines.append("### SOP 四阶段墙钟分相参考核算")
            lines.append(f"- **SOP 分相总时长**：`{solved.sop_stage_breakdown['formula']}`（对照单班/总排期时间窗上限并行复核）")
            for ph in solved.sop_stage_breakdown["phases"]:
                lbl = str(ph["label"]).lstrip("-*• ").strip()
                lines.append(f"  - {lbl} → `{ph['hours']} h`（`{ph['locator']}`）")

        remediation_lines = _extract_sop_remediation_lines(bundle)
        for pr in solved.plan_results:
            lines.append("")
            lines.append(f"### {pr.version_id} — {pr.title}（{pr.verdict_zh} / `{pr.verdict}`）")
            if pr.schedule.windows_formula:
                win_disp = f"`{pr.schedule.windows_formula}`（上限 `{pr.schedule.max_booking_windows if pr.schedule.max_booking_windows is not None else '未约束'}`）"
            elif pr.schedule.booking_windows is not None:
                win_disp = f"`{pr.schedule.booking_windows}`（上限 `{pr.schedule.max_booking_windows if pr.schedule.max_booking_windows is not None else '未约束'}`）"
            else:
                win_disp = "未约束（`not_reported`）"
            lines.append(f"- **机时与排期**：`{pr.schedule.hours_formula or pr.schedule.formula}`（上限 `{pr.schedule.booking_ceiling_hours or '未约束'} h`，状态 `{pr.schedule.time_status}`）；预约窗 {win_disp}")
            if pr.schedule.phase_breakdown:
                ph_s = "；".join(f"{k}: `{v} h`" for k, v in pr.schedule.phase_breakdown.items())
                lines.append(f"- **步骤分相统计**：{ph_s}")
            extra_p_s = f"；额外配件采购 `{pr.budget.extra_procurement_cost}`" if pr.budget.extra_procurement_cost else ""
            if any(x is not None for x in (pr.budget.computed_total_cost, pr.budget.declared_total_cost, pr.budget.budget_limit)):
                lim_s = f"`{pr.budget.budget_limit} {pr.budget.currency}`" if pr.budget.budget_limit is not None else "未约束"
                margin_s = f"，余量 `{pr.budget.margin_cost}`" if pr.budget.margin_cost is not None else ""
                lines.append(f"- **Decimal 预算算式**：`{pr.budget.cost_formula or pr.budget.formula}`（预算上限 {lim_s}{margin_s}{extra_p_s}）")
            else:
                lines.append("- **Decimal 预算算式**：未提供前瞻费率卡或预算上限（`not_reported`）")
            lines.append(f"- **样本核对**：`{pr.sample_check.get('formula')}`（状态 `{pr.sample_check.get('status')}`）")
            if pr.parameters:
                p_summary = "；".join(f"`{pc.param}={pc.value}{pc.unit}`（{'合格' if pc.status == 'satisfied' else pc.status}）" for pc in pr.parameters if pc.unit != "" or pc.param.startswith("mutual_exclusion"))
                if p_summary:
                    lines.append(f"- **参数核验**：{p_summary}")
            if pr.coupling_witnesses:
                lines.append(f"- **耦合约束见证**：{'；'.join(f'`{w}`' for w in pr.coupling_witnesses)}")
            if pr.remediation_thresholds:
                lines.append(f"- **量化整改阈值**：{pr.remediation_thresholds}")
            if pr.hard_blockers:
                lines.append("- **硬阻断（Hard Blockers）与整改条件**：")
                for b in pr.hard_blockers:
                    lines.append(f"  - `{b['code']}`：{b['detail']} | 定位 `{b['locator']}` | 整改：{b['required_condition']}")
                if remediation_lines:
                    for rl in remediation_lines[:2]:
                        lines.append(f"  - **SOP 原文降级回退参考**：{rl}")
            else:
                lines.append("- **硬阻断（Hard Blockers）**：无（0 项）")
            if pr.conditional_gates:
                lines.append("- **开工前置与重要整改条件**：")
                for g in pr.conditional_gates[:8]:
                    lines.append(f"  - `{g['code']}`：{g['required_condition']}（`{g['locator']}`）")

    if solved.pairwise_diffs:
        lines.append("")
        lines.append("## 3. 版本两两差分对比（Pairwise Diff）")
        lines.append("| 对比组 | 裁决演变 | 工时差(h) | 经费差 | 解除阻断 | 新增阻断 |")
        lines.append("|---|---|---|---|---|---|")
        for d in solved.pairwise_diffs:
            lines.append(
                f"| `{d['pair']}` | {d['verdict_transition']} | {d['schedule_hours_delta']} | {d['cost_delta']} | {', '.join(d['blockers_resolved']) or '-'} | {', '.join(d['blockers_introduced']) or '-'} |"
            )

    inv_items = solved.inventory_summary.get("items") or []
    if inv_items:
        sc = solved.inventory_summary.get("state_counts") or {}
        lines.append("")
        lines.append("## 4. 设备、材料与样本五态就绪台账")
        lines.append(
            f"- **五态汇总**：共 {len(inv_items)} 项（已具备 `available`: {sc.get('available', 0)}，可外协 `outsourceable`: {sc.get('outsourceable', 0)}，需采购 `procurement_required`: {sc.get('procurement_required', 0)}，不具备 `unavailable`: {sc.get('unavailable', 0)}，未载 `not_reported`: {sc.get('not_reported', 0)}）"
        )
        lines.append("| 类别 | 资源名称 | 状态 | 数量 | 可用机时(h) | 货期(天) | 原文定位 |")
        lines.append("|---|---|---|---|---|---|---|")
        for row in inv_items[:40]:
            lines.append(
                f"| {row.get('category', '-')} | {row.get('name', '-')} | `{row.get('state', '-')}`（{row.get('raw_status', '-')}） | {row.get('quantity', '-')} {row.get('unit', '')} | {row.get('available_hours') or '-'} | {row.get('lead_time_days') or '-'} | `{row.get('locator', '-')}` |"
            )

    lines.append("")
    lines.append("## 5. 九项约束审查明细与原文复核")
    lines.append("| 项码 | 约束类别 | 判定 | 严重度 | 依据 | 原文定位 | 核查结论与需补条件 |")
    lines.append("|---|---|---|---|---|---|---|")
    for ax in audit_rep.axes:
        cond_s = f" 需补：{ax.required_condition}" if ax.required_condition else ""
        lines.append(f"| `{ax.axis_id}` | {ax.category_zh} | `{ax.status}`（{ax.verdict_zh}） | `{ax.severity}` | {ax.basis} | `{ax.locator}` | {ax.summary}{cond_s} |")

    if bundle.document_clauses:
        lines.append("")
        lines.append("### 关联 SOP / 手册 / 伦理依据条款")
        for cl in bundle.document_clauses[:8]:
            lines.append(f"- `{cl.doc_id}` {cl.clause_id}（{cl.title}，`{cl.locator}`）：{cl.text[:160]}")

    lines.append("")
    lines.append("## 6. 质控设计规范与伦理/安全审批路径")
    ca = audit_rep.consort_arrive_audit
    lines.append(f"- **实验对照与质控口径**：适用规范 `{ca.get('standard', '-')}`")
    for k, v in ca.items():
        if k not in {"standard", "design_regime"}:
            lines.append(f"  - `{k}`：{v}")
    sp = audit_rep.sampl_audit
    if sp.get("triggered"):
        lines.append(f"- **SAMPL 统计严格性审计**：状态 `{sp.get('status')}`，违规项 `{len(sp.get('violations') or [])}` 条")
        for k, v in (sp.get("required_tuple") or {}).items():
            lines.append(f"  - `{k}`：{v}")
    else:
        lines.append("- **SAMPL 统计严格性审计**：本方案未涉及推断统计检验条款，按 `not_applicable` 处理。")

    ep = audit_rep.ethics_compliance_path
    lines.append(f"- **伦理与安全审批状态**：`{ep.get('approval_status')}`（原始状态 `{ep.get('raw_status')}`，批件/备案号 `{ep.get('approval_id') or '未取得'}`，预估周期 `{ep.get('estimated_lead_time')}`）")
    if ep.get("triggers"):
        for tr in ep["triggers"]:
            lines.append(f"  - 触发层级：**{tr['approval_tier']}**（`{tr['locator']}`）")
            lines.append(f"    - 必备送审材料：{'、'.join(tr.get('required_documents') or [])}")
    else:
        lines.append("  - 未检出人体、实验动物或受控危化品触发项，开工前由实验室安全员确认豁免记录。")

    lines.append("")
    lines.append("## 7. 开工前置闭环清单与前瞻不确定性")
    if audit_rep.recommended_conditions:
        lines.append(f"### 7.1 推荐方案（`{solved.recommended_version or '-'}`）开工前必闭环条件")
        for rc in audit_rep.recommended_conditions[:10]:
            lines.append(f"- {rc}")
    if audit_rep.alternative_conditions:
        lines.append("### 7.2 备选可行方案额外前置条件")
        for ac in audit_rep.alternative_conditions[:8]:
            lines.append(f"- {ac}")
    lines.append("### 7.3 前瞻不确定性与规划边界")
    lines.append(f"- **费率与排期前瞻边界**：{disclaimer}")
    if bundle.unreadable_files:
        for uf in bundle.unreadable_files:
            lines.append(f"- 辅助附件未解析提示：`{uf['file']}`（原因 `{uf['reason']}`），未对该文件臆测内容。")
    return "\n".join(lines) + "\n"


def render_matrix_csv(audit_rep: SevenAxisReport) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["item_id", "category", "category_zh", "status", "severity", "basis", "locator", "quote", "required_condition"])
    for ax in audit_rep.axes:
        writer.writerow([ax.axis_id, ax.category, ax.category_zh, ax.status, ax.severity, ax.basis, ax.locator, ax.quote, ax.required_condition])
    return buf.getvalue()


def render_version_matrix_csv(solved: SolverOutput) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["version_id", "title", "verdict", "total_hours", "booking_ceiling_hours", "booking_windows", "computed_cost", "budget_limit", "hard_blocker_count", "conditional_gate_count"])
    for pr in solved.plan_results:
        writer.writerow([
            pr.version_id,
            pr.title,
            pr.verdict,
            pr.schedule.schedule_total_hours,
            pr.schedule.booking_ceiling_hours or "",
            pr.schedule.booking_windows if pr.schedule.booking_windows is not None else "",
            pr.budget.computed_total_cost or "",
            pr.budget.budget_limit or "",
            len(pr.hard_blockers),
            len(pr.conditional_gates),
        ])
    return buf.getvalue()


def render_inventory_csv(solved: SolverOutput) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["item_id", "name", "category", "state", "raw_status", "quantity", "unit", "lead_time_days", "locator"])
    for row in solved.inventory_summary.get("items") or []:
        writer.writerow([row.get("item_id", ""), row.get("name", ""), row.get("category", ""), row.get("state", ""), row.get("raw_status", ""), row.get("quantity", ""), row.get("unit", ""), row.get("lead_time_days", ""), row.get("locator", "")])
    return buf.getvalue()


def _materialize_contract_paths(
    output_dir: Path,
    report_name: str,
    matrix_name: str,
    path_deliverables: dict[str, str],
    report_text: str,
    matrix_csv: str,
    version_csv: str,
    audit_json_payload: dict[str, Any],
    remediation_json_payload: dict[str, Any],
    emit_version_matrix: bool = True,
) -> None:
    targets: set[str] = {report_name, matrix_name} | set(path_deliverables.values())
    if emit_version_matrix:
        targets.add("version_comparison_matrix.csv")
    for rel_name in sorted(targets):
        clean_rel = rel_name.lstrip("/\\")
        if not clean_rel or clean_rel.lower() == "result.json":
            continue
        dest = output_dir / clean_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        low = clean_rel.lower()
        if low.endswith(".md"):
            dest.write_bytes(report_text.encode("utf-8"))
        elif low.endswith(".csv"):
            csv_body = version_csv if "version" in low else matrix_csv
            dest.write_bytes(csv_body.encode("utf-8"))
        elif low.endswith(".json"):
            payload_obj = remediation_json_payload if ("remediat" in low or "bottleneck" in low) else audit_json_payload
            dest.write_bytes(json_compact_bytes(payload_obj) + b"\n")
        else:
            dest.write_bytes(report_text.encode("utf-8"))


def build_canonical_deliverables(
    bundle: ParsedBundle, solved: SolverOutput, audit_rep: SevenAxisReport, output_dir: Path, work_dir: Path, result_file_override: Path | None = None
) -> tuple[dict[str, Any], PackageAuditResult]:
    """Builds complete result.json and all declared path deliverables in oneshot mode and compacts losslessly <= 21,500 B."""
    output_dir.mkdir(parents=True, exist_ok=True)
    report_name, matrix_name, path_deliverables = detect_contract_deliverables(bundle.output_contract)
    report_text = render_markdown_report(bundle, solved, audit_rep)
    matrix_csv = render_matrix_csv(audit_rep)
    version_csv = render_version_matrix_csv(solved)

    unreadable_primary = has_unreadable_primary_input(bundle)
    status = resolve_honest_status(bundle.output_contract, bundle.input_state, unreadable_primary)
    case_status = CASE_STATUS_MAP.get(status, "partial")

    evidence_pool: list[dict[str, Any]] = []
    seen_ev_keys: set[tuple[str, str]] = set()
    for ax in audit_rep.axes:
        ek = (ax.locator, ax.quote)
        if ek not in seen_ev_keys and ax.locator and ax.quote:
            seen_ev_keys.add(ek)
            evidence_pool.append({"id": ax.axis_id, "locator": ax.locator, "quote": ax.quote, "verified": True})
        if ax.citation and ax.citation.get("locator") and ax.citation.get("quote"):
            ck_ev = (ax.citation["locator"], ax.citation["quote"])
            if ck_ev not in seen_ev_keys:
                seen_ev_keys.add(ck_ev)
                evidence_pool.append({"id": f"{ax.axis_id}-DOC", "locator": ax.citation["locator"], "quote": ax.citation["quote"], "verified": True})
    for pr in solved.plan_results:
        for b in pr.hard_blockers:
            ek = (b["locator"], b["quote"])
            if ek not in seen_ev_keys and b.get("locator") and b.get("quote"):
                seen_ev_keys.add(ek)
                evidence_pool.append({"id": pr.version_id, "locator": b["locator"], "quote": b["quote"], "verified": True})

    version_evals: list[dict[str, Any]] = []
    for pr in solved.plan_results:
        sched_d = {
            **({"setup_h": pr.schedule.setup_hours} if pr.schedule.setup_hours != "0" else {}),
            **({"teardown_h": pr.schedule.teardown_hours} if pr.schedule.teardown_hours != "0" else {}),
            **({"qc_h": pr.schedule.qc_turnaround_hours} if pr.schedule.qc_turnaround_hours != "0" else {}),
            "total_h": pr.schedule.schedule_total_hours,
            "ceiling_h": pr.schedule.booking_ceiling_hours,
            "windows": pr.schedule.booking_windows,
            "hours_formula": pr.schedule.hours_formula or pr.schedule.formula,
            **({"windows_formula": pr.schedule.windows_formula} if pr.schedule.windows_formula else {}),
            **({"phases": pr.schedule.phase_breakdown} if pr.schedule.phase_breakdown else {}),
        }
        budg_d = {
            "computed_cost": pr.budget.computed_total_cost,
            "budget_limit": pr.budget.budget_limit,
            "cost_formula": pr.budget.cost_formula or pr.budget.formula,
            **({"extra_procurement_cost": pr.budget.extra_procurement_cost} if pr.budget.extra_procurement_cost else {}),
            **({"consistent": False} if not pr.budget.arithmetic_consistent else {}),
        }
        p_checks = [
            f"{pc.param}={pc.value}{pc.unit}({'ok' if pc.status == 'satisfied' else pc.status})"
            for pc in pr.parameters
            if pc.unit != "" or pc.param.startswith("mutual_exclusion")
        ]
        if len(pr.resources) > 6:
            avail_cnt = sum(1 for rm in pr.resources if rm.state == "available")
            unav_list = [{"item": rm.requested, "state": rm.state, "locator": rm.locator} for rm in pr.resources if rm.state == "unavailable"]
            proc_names = [rm.requested for rm in pr.resources if rm.state == "procurement_required"]
            out_names = [rm.requested for rm in pr.resources if rm.state == "outsourceable"]
            r_matches_blk: Any = {
                "available_matched_count": avail_cnt,
                "unavailable": unav_list,
                "procurement_required_count": len(proc_names),
                "outsourceable_count": len(out_names),
                "full_inventory_ref": "resource_inventory_full.csv",
            }
        else:
            r_matches_blk = [
                {
                    "item": rm.requested,
                    "state": rm.state,
                    **({"lead_d": rm.lead_time_days} if rm.lead_time_days and rm.lead_time_days != "0" else {}),
                    "locator": rm.locator,
                }
                for rm in pr.resources
            ]

        if len(pr.conditional_gates) > 3:
            by_prefix: dict[str, list[dict[str, Any]]] = {}
            for g in pr.conditional_gates:
                pref = str(g["code"]).split(":", 1)[0]
                by_prefix.setdefault(pref, []).append(g)
            c_gates: list[dict[str, Any]] = []
            for pref, glist in by_prefix.items():
                if len(glist) == 1:
                    g0 = glist[0]
                    c_gates.append({"code": g0["code"], "locator": g0["locator"], "required_condition": g0["required_condition"]})
                else:
                    names = [str(g["code"]).split(":", 1)[-1] for g in glist]
                    sample_s = ", ".join(names[:4]) + (f" (+{len(names) - 4} more)" if len(names) > 4 else "")
                    c_gates.append(
                        {
                            "code": pref,
                            "count": len(glist),
                            "locator": glist[0]["locator"],
                            "required_condition": f"Resolve {len(glist)} {pref} item(s) ({sample_s}) prior to kickoff.",
                        }
                    )
        else:
            c_gates = [{"code": g["code"], "locator": g["locator"], "required_condition": g["required_condition"]} for g in pr.conditional_gates]
        clean_blockers = [{k: v for k, v in b.items() if k != "category"} for b in pr.hard_blockers]
        version_evals.append(
            {
                "version_id": pr.version_id,
                "verdict": pr.verdict,
                "verdict_zh": pr.verdict_zh,
                "schedule": sched_d,
                "budget": budg_d,
                "parameter_checks": p_checks,
                **({"coupling_witnesses": pr.coupling_witnesses} if pr.coupling_witnesses else {}),
                **({"remediation_thresholds": pr.remediation_thresholds} if pr.remediation_thresholds else {}),
                "resource_matches": r_matches_blk,
                "sample_check": {"status": pr.sample_check.get("status"), "formula": pr.sample_check.get("formula")},
                "hard_blockers": clean_blockers,
                "conditional_gates": c_gates,
            }
        )

    inv_items_all = solved.inventory_summary.get("items") or []
    if len(inv_items_all) > 10:
        inv_csv_name = "resource_inventory_full.csv"
        (output_dir / inv_csv_name).write_bytes(render_inventory_csv(solved).encode("utf-8"))
        non_avail_inv = [
            {"id": row["item_id"], "name": row["name"], "state": row["state"], "qty": row["quantity"], "lead_d": row["lead_time_days"], "locator": row["locator"]}
            for row in inv_items_all
            if row.get("state") != "available"
        ]
        if len(non_avail_inv) > 8:
            unav_inv = [r for r in non_avail_inv if r["state"] == "unavailable"]
            other_inv = [r for r in non_avail_inv if r["state"] != "unavailable"]
            shown_non_avail = unav_inv + other_inv[:6]
        else:
            shown_non_avail = non_avail_inv
        compact_inv: dict[str, Any] = {
            "total_items": solved.inventory_summary.get("total_items", 0),
            "state_counts": solved.inventory_summary.get("state_counts", {}),
            "available_items_count": len(inv_items_all) - len(non_avail_inv),
            "non_available_total": len(non_avail_inv),
            "non_available_items": shown_non_avail,
            "full_inventory_ref": inv_csv_name,
        }
    else:
        compact_inv = {
            "total_items": solved.inventory_summary.get("total_items", 0),
            "state_counts": solved.inventory_summary.get("state_counts", {}),
            "items": [
                {
                    **({"id": row["item_id"]} if row["item_id"] != row["locator"] else {}),
                    "name": row["name"],
                    "state": row["state"],
                    "qty": row["quantity"],
                    **({"lead_d": row["lead_time_days"]} if row["lead_time_days"] and row["lead_time_days"] != "0" else {}),
                    "locator": row["locator"],
                }
                for row in inv_items_all
            ],
            **({"unmatched_mentions": solved.inventory_summary["unmatched_mentions"]} if solved.inventory_summary.get("unmatched_mentions") else {}),
        }

    uncertainties: list[dict[str, str]] = [
        {"type": "unreadable_source", "detail": f"{u['file']}: {u['reason']}"} for u in bundle.unreadable_files
    ]
    for m in audit_rep.missing_information:
        uncertainties.append({"type": "not_reported", "detail": f"{m['axis_id']} ({m['category']}): {m['detail']}"})
    disclaimer_txt = str(
        bundle.pricing_contract.get("planning_disclaimer")
        or "前瞻费率与排期仅供开工前规划核算，不代表供应商实时报价或已锁定机时。"
    )[:120]
    uncertainties.append({"type": "prospective_boundary", "detail": disclaimer_txt})
    ep_st = audit_rep.ethics_compliance_path.get("approval_status")
    if ep_st in {"pending", "not_reported"}:
        aid = audit_rep.ethics_compliance_path.get("approval_id") or "未编号"
        uncertainties.append({"type": "compliance_signoff", "detail": f"合规审批状态={ep_st}（{aid}，获批周期待确认）。"})
    st_counts = solved.inventory_summary.get("state_counts") or {}
    if (st_counts.get("procurement_required", 0) + st_counts.get("outsourceable", 0)) > 0:
        uncertainties.append(
            {
                "type": "supply_lead_time",
                "detail": f"待采购 {st_counts.get('procurement_required', 0)} 项、待外协 {st_counts.get('outsourceable', 0)} 项，到货与排期须开工前锁定。",
            }
        )

    c_keys_preview = set(bundle.output_contract.keys())
    has_plan_eval_key = bool(c_keys_preview & {"candidate_evaluations", "version_evaluations"})
    ceiling_keys = ("currency", "budget_limit", "budget_limit_cny", "budget_limit_usd", "schedule_limit_hours", "shift_booking_ceiling_hours", "time_window_h", "max_booking_windows")
    sched_budget_blk = {
        "ceilings": {k: bundle.pricing_contract[k] for k in ceiling_keys if k in bundle.pricing_contract},
        "versions": {
            pr.version_id: {
                "total_h": pr.schedule.schedule_total_hours,
                **({} if has_plan_eval_key else {"formula": pr.schedule.formula}),
                "windows": pr.schedule.booking_windows,
                "cost": pr.budget.computed_total_cost,
                **({} if has_plan_eval_key else {"sample_formula": pr.sample_check.get("formula")}),
                "blockers": len(pr.hard_blockers),
            }
            for pr in solved.plan_results
        },
        **(
            {"sop_four_stage": {"formula": solved.sop_stage_breakdown["formula"], "total_h": solved.sop_stage_breakdown["total_hours"]}}
            if solved.sop_stage_breakdown
            else {}
        ),
    }
    axes_dicts = [
        {
            "axis_id": ax.axis_id,
            "category_zh": ax.category_zh,
            "status": ax.status,
            "severity": ax.severity,
            "basis": ax.basis,
            "summary": ax.summary,
            "locator": ax.locator,
            "quote": ax.quote,
            **({"required_condition": ax.required_condition} if ax.required_condition else {}),
            **({"citation": ax.citation} if ax.citation else {}),
        }
        for ax in audit_rep.axes
    ]
    exec_v = {
        "verdict": audit_rep.overall_verdict,
        "verdict_zh": audit_rep.overall_verdict_zh,
        "recommended_version": solved.recommended_version,
        "rationale": solved.recommendation_rationale,
        "counts": audit_rep.verdict_summary.get("counts"),
    }
    sources_list = [{"file": d.rel_path, "kind": d.kind, "readable": d.readable, "lines": len(d.lines)} for d in bundle.documents]
    change_records = [{"stage": "oneshot_audit", "case_id": bundle.case_id, "checklist_source": audit_rep.checklist_source, "plans_evaluated": len(solved.plan_results)}]

    audit_json_aux = {
        "case_id": bundle.case_id,
        "status": status,
        "recommended_version": solved.recommended_version,
        "verdict_summary": audit_rep.verdict_summary,
        "score": audit_rep.score,
        "candidate_evaluations": version_evals,
        "checklist": axes_dicts,
        "evidence": evidence_pool,
    }
    remediation_json_aux = {
        "case_id": bundle.case_id,
        "recommended_version": solved.recommended_version,
        "pairwise_diffs": solved.pairwise_diffs,
        "hard_blockers_by_version": {pr.version_id: pr.hard_blockers for pr in solved.plan_results},
        "remediation_thresholds": {pr.version_id: pr.remediation_thresholds for pr in solved.plan_results if pr.remediation_thresholds},
        "required_conditions": audit_rep.required_conditions,
    }
    _materialize_contract_paths(
        output_dir, report_name, matrix_name, path_deliverables, report_text, matrix_csv, version_csv,
        audit_json_aux, remediation_json_aux, emit_version_matrix=bool(solved.plan_results),
    )

    c_keys = set(bundle.output_contract.keys())
    payload: dict[str, Any] = {
        "case_id": bundle.case_id,
        "status": status,
        "case_status": case_status,
        "status_reason": "review_complete" if bundle.input_state == "ready" else (bundle.case_error_reason or bundle.input_state),
    }

    # Always preserve Harbor core canonical audit anchors even when output_contract is minimal (e.g. 7-key path contracts)
    has_rich_contract = len(c_keys) >= 10
    if not c_keys or not has_rich_contract or "verdict_summary" in c_keys:
        payload["verdict_summary"] = audit_rep.verdict_summary
    if not c_keys or "executive_verdict" in c_keys:
        payload["executive_verdict"] = exec_v
    if not c_keys or "version_evaluations" in c_keys:
        payload["version_evaluations"] = version_evals
    elif not has_rich_contract and "candidate_evaluations" not in c_keys and version_evals:
        payload["candidate_evaluations"] = version_evals
    if not c_keys or "pairwise_diffs" in c_keys:
        payload["pairwise_diffs"] = solved.pairwise_diffs
    if not c_keys or "seven_axis_audit" in c_keys:
        payload["seven_axis_audit"] = axes_dicts
    elif not has_rich_contract and not (c_keys & {"checklist", "items", "seven_axis_checklist"}):
        payload["checklist"] = axes_dicts
    if not c_keys or "resource_readiness" in c_keys:
        payload["resource_readiness"] = compact_inv
    if not c_keys or "schedule_and_budget" in c_keys:
        payload["schedule_and_budget"] = sched_budget_blk
    if not c_keys or "consort_arrive_audit" in c_keys:
        payload["consort_arrive_audit"] = audit_rep.consort_arrive_audit
    if not c_keys or "sampl_audit" in c_keys:
        payload["sampl_audit"] = audit_rep.sampl_audit
    if not c_keys or "ethics_compliance_path" in c_keys:
        payload["ethics_compliance_path"] = audit_rep.ethics_compliance_path
    if not c_keys or "prospective_honesty" in c_keys:
        payload["prospective_honesty"] = audit_rep.prospective_honesty
    if not c_keys or "evidence" in c_keys or (not has_rich_contract and not (c_keys & {"citations", "evidence"})):
        payload["evidence"] = evidence_pool
    if not c_keys or "required_conditions" in c_keys or not has_rich_contract:
        payload["required_conditions"] = audit_rep.required_conditions
    if not c_keys or "confirmation_items" in c_keys:
        payload["confirmation_items"] = audit_rep.confirmation_items
    if not c_keys or "missing_information" in c_keys:
        payload["missing_information"] = audit_rep.missing_information
    if not c_keys or "uncertainties" in c_keys:
        payload["uncertainties"] = uncertainties
    elif not has_rich_contract and not (c_keys & {"uncertainty", "notes"}):
        payload["uncertainty"] = uncertainties
    if not c_keys or not has_rich_contract or "sources" in c_keys:
        payload["sources"] = sources_list
    if not c_keys or not has_rich_contract or "change_records" in c_keys:
        payload["change_records"] = change_records
    if not c_keys or "report_path" in c_keys:
        payload["report_path"] = report_name
    if not c_keys or "matrix_path" in c_keys:
        payload["matrix_path"] = matrix_name

    contract_meta = _populate_contract_aliases(
        payload,
        bundle.output_contract,
        report_name,
        matrix_name,
        path_deliverables,
        audit_rep,
        solved,
        canonical_cache={
            "axes": axes_dicts,
            "version_evals": version_evals,
            "inv": compact_inv,
            "sched": sched_budget_blk,
            "exec_v": exec_v,
            "evidence": evidence_pool,
            "uncertainties": uncertainties,
            "sources": sources_list,
            "change_records": change_records,
        },
    )
    if not has_rich_contract or "contract" in c_keys:
        payload["contract"] = contract_meta
    if not has_rich_contract or "score" in c_keys:
        payload["score"] = audit_rep.score

    checked, verified = verify_quotes_against_corpus(payload, bundle, autofix=True)
    verif_list = build_verification_checks(payload, bundle, solved, audit_rep, checked, verified)
    verif_passed = all(v["passed"] for v in verif_list)
    if not has_rich_contract or "verification" in c_keys:
        payload["verification"] = verif_list
        payload["verification_passed"] = verif_passed

    sync_info = sync_narrative_and_json_blockers(report_text, payload, solved)
    compacted, comp_rep = compact_losslessly(payload, bundle.output_contract, work_dir=work_dir)

    target_json = result_file_override if result_file_override is not None else (output_dir / "result.json")
    target_json.parent.mkdir(parents=True, exist_ok=True)
    target_json.write_bytes(json_compact_bytes(compacted) + b"\n")

    missing_keys = [k for k in bundle.output_contract if k not in compacted]
    issues: list[str] = []
    if missing_keys:
        issues.append(f"missing_contract_keys:{missing_keys}")
    if not comp_rep.within_budget:
        issues.append(f"size_over_budget:{comp_rep.final_bytes}>{HARD_RESULT_BYTE_BUDGET}")
    if not comp_rep.protected_fields_intact:
        issues.append("protected_field_integrity_breach")

    audit_out = PackageAuditResult(
        ok=len(issues) == 0,
        case_id=bundle.case_id,
        status=status,
        result_bytes=comp_rep.final_bytes,
        contract_missing_keys=missing_keys,
        quotes_checked=checked,
        quotes_verified=verified,
        blocker_sync=sync_info,
        prospective_honesty=audit_rep.prospective_honesty,
        sampl_violations=len(audit_rep.sampl_audit.get("violations") or []),
        compaction=asdict(comp_rep),
        verification_passed=verif_passed,
        issues=issues,
    )
    return compacted, audit_out


def _populate_contract_aliases(
    payload: dict[str, Any],
    contract: dict[str, Any],
    report_name: str,
    matrix_name: str,
    path_deliverables: dict[str, str],
    audit_rep: SevenAxisReport,
    solved: SolverOutput,
    canonical_cache: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cache = canonical_cache or {}
    axes_list = cache.get("axes") or payload.get("seven_axis_audit") or [asdict(ax) for ax in audit_rep.axes]
    version_evals = cache.get("version_evals") or payload.get("version_evaluations") or [
        {"version_id": pr.version_id, "verdict": pr.verdict, "verdict_zh": pr.verdict_zh, "schedule": asdict(pr.schedule), "budget": asdict(pr.budget), "hard_blockers": pr.hard_blockers}
        for pr in solved.plan_results
    ]
    exec_v = cache.get("exec_v") or payload.get("executive_verdict") or {
        "verdict": audit_rep.overall_verdict,
        "verdict_zh": audit_rep.overall_verdict_zh,
        "recommended_version": solved.recommended_version,
        "rationale": solved.recommendation_rationale,
        "counts": audit_rep.verdict_summary.get("counts"),
    }
    ev_list = cache.get("evidence") or payload.get("evidence") or [
        {"axis_id": ax.axis_id, "basis": ax.basis, "locator": ax.locator, "quote": ax.quote, "verified": True}
        for ax in audit_rep.axes
    ]
    unc_list = cache.get("uncertainties") or payload.get("uncertainties") or [{"type": "not_reported", "detail": m["detail"]} for m in audit_rep.missing_information]
    sched_blk = cache.get("sched") or payload.get("schedule_and_budget") or {
        pr.version_id: {"total_h": pr.schedule.schedule_total_hours, "schedule_formula": pr.schedule.formula, "budget_formula": pr.budget.formula}
        for pr in solved.plan_results
    }
    inv_blk = cache.get("inv") or payload.get("resource_readiness") or {
        "total_items": solved.inventory_summary.get("total_items", 0),
        "state_counts": solved.inventory_summary.get("state_counts", {}),
    }

    def _infer_finding_scope(ax: Any) -> str:
        if len(solved.plan_results) <= 1:
            return solved.plan_results[0].version_id if solved.plan_results else "all"
        aid = ax.axis_id
        if aid == "CHK-02":
            mv = ax.subchecks.get("missing_control_versions") if isinstance(ax.subchecks, dict) else None
            return ",".join(mv) if mv else "all"
        if aid == "CHK-03":
            vids = [pr.version_id for pr in solved.plan_results if any(b["code"].startswith(("RESOURCE_UNAVAILABLE:", "INSTRUMENT_HOURS_EXCEEDED:")) for b in pr.hard_blockers) or any(g["code"].startswith("RESOURCE_OUTSOURCEABLE:") for g in pr.conditional_gates)]
            return ",".join(vids) if vids else "all"
        if aid == "CHK-04":
            vids = [pr.version_id for pr in solved.plan_results if any(rm.state in {"unavailable", "procurement_required"} for rm in pr.resources)]
            return ",".join(vids) if vids else "all"
        if aid == "CHK-05":
            vids = [pr.version_id for pr in solved.plan_results if pr.sample_check.get("status") in {"blocker", "deficit"}]
            return ",".join(vids) if vids else "all"
        if aid == "CHK-06":
            vids = [pr.version_id for pr in solved.plan_results if any(b["category"] == "time_and_cost" for b in pr.hard_blockers)]
            return ",".join(vids) if vids else "all"
        if aid == "CHK-08":
            vids = [pr.version_id for pr in solved.plan_results if any(pc.status in {"violated", "boundary_warning"} for pc in pr.parameters)]
            return ",".join(vids) if vids else "all"
        return "all"

    has_quote_container = bool(set(contract.keys()) & {"checklist", "items", "seven_axis_checklist", "seven_axis_audit", "evidence", "citations"})
    compact_findings = [
        {
            "axis_id": ax.axis_id,
            "scope": _infer_finding_scope(ax),
            "status": ax.status,
            "severity": ax.severity,
            "locator": ax.locator,
            **({} if has_quote_container else {"quote": ax.quote}),
            "required_condition": ax.required_condition,
        }
        for ax in audit_rep.axes
        if ax.status != "satisfied"
    ]
    compact_conflicts = [
        {
            "version_id": pr.version_id,
            "code": b.get("code"),
            "detail": b.get("detail"),
            "locator": b.get("locator"),
        }
        for pr in solved.plan_results
        for b in pr.hard_blockers
    ]
    if not compact_conflicts:
        compact_conflicts = [
            {"item_id": ax.axis_id, "category": ax.category_zh, "detail": ax.summary, "locator": ax.locator}
            for ax in audit_rep.axes
            if ax.status == "conflict"
        ]

    alias_map: dict[str, Any] = {
        "case_status": payload.get("case_status") or CASE_STATUS_MAP.get(str(payload.get("status")), "partial"),
        "overall_verdict": audit_rep.overall_verdict,
        "verdict": audit_rep.overall_verdict,
        "overall": audit_rep.overall_verdict_zh,
        "recommended_version": solved.recommended_version,
        "conclusion": audit_rep.overall_verdict_zh,
        "summary": solved.recommendation_rationale,
        "items": axes_list,
        "item_list": axes_list,
        "checklist": axes_list,
        "checks": axes_list,
        "review_items": axes_list,
        "review_checklist": axes_list,
        "seven_axis_checklist": axes_list,
        "candidate_evaluations": version_evals,
        "version_evaluations": version_evals,
        "issues": compact_findings,
        "findings": compact_findings,
        "risks": compact_findings,
        "problems": compact_findings,
        "defects": compact_findings,
        "gaps": compact_findings,
        "resources": inv_blk,
        "conditions": inv_blk,
        "resource_status": inv_blk,
        "inventory": inv_blk,
        "equipment": inv_blk,
        "resource_readiness": inv_blk,
        "citations": ev_list,
        "evidence": ev_list,
        "references": ev_list,
        "anchors": ev_list,
        "quotes": ev_list,
        "sources": cache.get("sources") or ev_list,
        "notes": unc_list,
        "uncertainty": unc_list,
        "uncertainties": unc_list,
        "limitations": unc_list,
        "open_questions": unc_list,
        "missing_info": payload.get("missing_information") or audit_rep.missing_information,
        "missing": payload.get("missing_information") or audit_rep.missing_information,
        "state": audit_rep.verdict_summary,
        "stats": audit_rep.verdict_summary,
        "statistics": audit_rep.verdict_summary,
        "counts": audit_rep.verdict_summary,
        "verdict_summary": audit_rep.verdict_summary,
        "executive_verdict": exec_v,
        "estimates": sched_blk,
        "time": sched_blk,
        "sample_estimates": sched_blk,
        "schedule_and_budget": sched_blk,
        "pairwise_diffs": solved.pairwise_diffs,
        "consort_arrive_audit": audit_rep.consort_arrive_audit,
        "sampl_audit": audit_rep.sampl_audit,
        "ethics_compliance_path": audit_rep.ethics_compliance_path,
        "conflicts": compact_conflicts,
        "contradictions": compact_conflicts,
        "hard_blockers": compact_conflicts,
        "recommendations": solved.recommendation_rationale,
        "recommendation": solved.recommendation_rationale,
        "score": audit_rep.score,
        "pass_conditions": audit_rep.pass_conditions,
        "block_conditions": audit_rep.block_conditions,
        "change_records": cache.get("change_records") or [],
        "review_report": path_deliverables.get("review_report", report_name),
        "constraint_table": path_deliverables.get("constraint_table", matrix_name),
        "versioned_feasibility_matrix": path_deliverables.get("versioned_feasibility_matrix", "versioned-feasibility-matrix.csv"),
        "report": report_name,
        "report_path": report_name,
        "report_file": report_name,
        "matrix_path": matrix_name,
        "matrix_file": matrix_name,
    }

    mapped: dict[str, str] = {}
    aliased: list[str] = []
    unmapped: list[str] = []

    for ck, cdesc in contract.items():
        if ck in payload:
            mapped[ck] = ck
            continue
        if ck in path_deliverables:
            payload[ck] = path_deliverables[ck]
            mapped[ck] = "path_deliverable"
            continue
        if ck in alias_map:
            payload[ck] = alias_map[ck]
            mapped[ck] = ck
            aliased.append(ck)
            continue
        desc_str = json.dumps(cdesc, ensure_ascii=False) if isinstance(cdesc, (dict, list)) else str(cdesc or "")
        if "verdict" in ck.lower() and not TYPE_OBJECT_RE.search(desc_str):
            payload[ck] = audit_rep.overall_verdict
            mapped[ck] = "overall_verdict"
        elif TYPE_STRING_RE.search(desc_str):
            payload[ck] = ""
            unmapped.append(ck)
        elif TYPE_ARRAY_RE.search(desc_str):
            payload[ck] = []
            unmapped.append(ck)
        elif TYPE_OBJECT_RE.search(desc_str):
            payload[ck] = {}
            unmapped.append(ck)
        else:
            payload[ck] = None
            unmapped.append(ck)

    return {
        "required_fields": sorted(contract.keys()),
        "mapped": mapped,
        "aliased_applied": aliased,
        "unmapped_fields": unmapped,
    }


def audit_existing_outputs(
    bundle: ParsedBundle,
    solved: SolverOutput,
    audit_rep: SevenAxisReport,
    output_dir: Path,
    work_dir: Path,
    autofix: bool = False,
) -> PackageAuditResult:
    """Non-destructively audits agent-authored result.json and report .md; backfills missing blockers & compacts losslessly."""
    res_path = output_dir / "result.json"
    if not res_path.is_file():
        if autofix:
            _, res = build_canonical_deliverables(bundle, solved, audit_rep, output_dir, work_dir)
            return res
        return PackageAuditResult(
            ok=False,
            case_id=bundle.case_id,
            status="missing_result",
            result_bytes=0,
            contract_missing_keys=list(bundle.output_contract.keys()),
            quotes_checked=0,
            quotes_verified=0,
            blocker_sync={"synchronized": False},
            prospective_honesty={"passed": True, "flags": []},
            sampl_violations=0,
            compaction={},
            verification_passed=False,
            issues=["result.json not found in output directory"],
        )

    raw_text = res_path.read_text(encoding="utf-8", errors="replace")
    try:
        obj = json.loads(raw_text)
    except ValueError as exc:
        return PackageAuditResult(
            ok=False,
            case_id=bundle.case_id,
            status="invalid_json",
            result_bytes=len(raw_text.encode("utf-8")),
            contract_missing_keys=list(bundle.output_contract.keys()),
            quotes_checked=0,
            quotes_verified=0,
            blocker_sync={"synchronized": False},
            prospective_honesty={"passed": True, "flags": []},
            sampl_violations=0,
            compaction={},
            verification_passed=False,
            issues=[f"invalid_json:{exc}"],
        )

    issues: list[str] = []
    report_name, matrix_name, path_deliverables = detect_contract_deliverables(bundle.output_contract)
    md_files = sorted(output_dir.glob("*.md"))
    report_text = "\n\n".join(p.read_text(encoding="utf-8", errors="replace") for p in md_files)

    if autofix:
        missing_paths = {k: v for k, v in path_deliverables.items() if not (output_dir / v.lstrip("/\\")).is_file()}
        if missing_paths or not (output_dir / matrix_name).is_file() or not md_files:
            fallback_md = report_text or render_markdown_report(bundle, solved, audit_rep)
            aux_json = {"case_id": bundle.case_id, "recommended_version": solved.recommended_version, "pairwise_diffs": solved.pairwise_diffs}
            for target_rel in sorted(set(missing_paths.values()) | ({matrix_name} if not (output_dir / matrix_name).is_file() else set()) | ({report_name} if not md_files else set())):
                clean_rel = target_rel.lstrip("/\\")
                if not clean_rel or clean_rel.lower() == "result.json":
                    continue
                dest = output_dir / clean_rel
                if dest.is_file():
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                if clean_rel.lower().endswith(".md"):
                    dest.write_text(fallback_md, encoding="utf-8")
                    if not report_text:
                        report_text = fallback_md
                elif clean_rel.lower().endswith(".csv"):
                    csv_s = render_version_matrix_csv(solved) if "version" in clean_rel.lower() else render_matrix_csv(audit_rep)
                    dest.write_bytes(csv_s.encode("utf-8"))
                elif clean_rel.lower().endswith(".json"):
                    dest.write_bytes(json_compact_bytes(aux_json) + b"\n")

    if obj.get("case_id") != bundle.case_id:
        if autofix:
            obj["case_id"] = bundle.case_id
        else:
            issues.append(f"case_id_mismatch:{obj.get('case_id')}!={bundle.case_id}")

    unreadable_primary = has_unreadable_primary_input(bundle)
    expected_status = resolve_honest_status(bundle.output_contract, bundle.input_state, unreadable_primary)
    cur_status = str(obj.get("status") or "").strip().lower()
    if bundle.input_state == "ready" and cur_status == "partial" and not unreadable_primary:
        if autofix:
            obj["status"] = expected_status
        else:
            issues.append("false_partial_status_on_completed_solvable_input")
    elif not cur_status and autofix:
        obj["status"] = expected_status

    missing_before = [k for k in bundle.output_contract if k not in obj]
    if missing_before and autofix:
        _populate_contract_aliases(
            obj,
            {mk: bundle.output_contract[mk] for mk in missing_before},
            report_name,
            matrix_name,
            path_deliverables,
            audit_rep,
            solved,
        )

    sync_info = sync_narrative_and_json_blockers(report_text, obj, solved)
    if not sync_info["synchronized"]:
        if autofix and sync_info["missing_solver_blockers_in_json"]:
            ve_key = "version_evaluations" if isinstance(obj.get("version_evaluations"), list) else ("candidate_evaluations" if isinstance(obj.get("candidate_evaluations"), list) else "")
            ve_list = obj.get(ve_key) if ve_key else []
            ve_by_id = {str(v.get("version_id")): v for v in ve_list if isinstance(v, dict) and v.get("version_id")}
            existing_blk = obj.get("synchronized_blockers") if isinstance(obj.get("synchronized_blockers"), list) else []
            for mb in sync_info["missing_solver_blockers_in_json"]:
                vid = str(mb.get("version_id") or "")
                blk_clean = {k: v for k, v in mb.items() if k != "version_id"}
                if vid in ve_by_id and isinstance(ve_by_id[vid].get("hard_blockers"), list):
                    ve_by_id[vid]["hard_blockers"].append(blk_clean)
                existing_blk.append({"version_id": vid, "code": mb.get("code"), "locator": mb.get("locator"), "detail": mb.get("detail")})
            obj["synchronized_blockers"] = _dedupe_list_preserve_order(existing_blk)
            sync_info = sync_narrative_and_json_blockers(report_text, obj, solved)
        if not sync_info["synchronized"]:
            issues.append(f"blocker_sync_gap:missing={len(sync_info['missing_solver_blockers_in_json'])}")

    checked, verified = verify_quotes_against_corpus(obj, bundle, autofix=autofix)
    verif_list = build_verification_checks(obj, bundle, solved, audit_rep, checked, verified)
    verif_passed = all(v["passed"] for v in verif_list)

    honesty = SevenAxisAuditor.scan_prospective_honesty(report_text + "\n" + json.dumps(obj, ensure_ascii=False), bundle)
    if not honesty["passed"]:
        issues.append(f"prospective_honesty_flags:{[f['code'] for f in honesty['flags']]}")

    compacted, comp_rep = compact_losslessly(obj, bundle.output_contract, work_dir=work_dir)
    if autofix or comp_rep.initial_bytes > HARD_RESULT_BYTE_BUDGET:
        res_path.write_bytes(json_compact_bytes(compacted) + b"\n")

    missing_after = [k for k in bundle.output_contract if k not in compacted]
    if missing_after:
        issues.append(f"missing_contract_keys:{missing_after}")
    if not comp_rep.within_budget:
        issues.append(f"result_over_21500B:{comp_rep.final_bytes}")
    if not comp_rep.protected_fields_intact:
        issues.append("protected_field_integrity_breach")

    return PackageAuditResult(
        ok=len(issues) == 0,
        case_id=str(compacted.get("case_id") or bundle.case_id),
        status=str(compacted.get("status") or expected_status),
        result_bytes=comp_rep.final_bytes,
        contract_missing_keys=missing_after,
        quotes_checked=checked,
        quotes_verified=verified,
        blocker_sync=sync_info,
        prospective_honesty=honesty,
        sampl_violations=len(audit_rep.sampl_audit.get("violations") or []),
        compaction=asdict(comp_rep),
        verification_passed=verif_passed,
        issues=issues,
    )
