"""Offline multi-format corpus reader, multi-case scanner, and verbatim SpanRegistry.

Uses generator pipelines (`yield` / `yield from`) and guarded optional imports
(`try ... except ImportError`) backed by pure Python stdlib decoders (Gate-C safe).
"""
from __future__ import annotations

import csv
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import warnings
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Sequence

from . import QUOTE_SIMILARITY_FLOOR
from .domain_schema import EvidencePin, LoadedWorkspace, MaterialSheet, clip_verbatim, squish_text

sys.dont_write_bytecode = True

_PROSE_EXTS = frozenset({".md", ".txt", ".rst", ".tex", ".bib", ".yaml", ".yml", ".ini", ".cfg"})
_DELIM_EXTS = frozenset({".csv", ".tsv"})
_IGNORED_DIRS = frozenset({"__pycache__", ".git", ".venv", "venv", "node_modules", "site-packages"})
_IGNORED_JSONS = frozenset({"result.json", "stage1_ledger.json", "candidate-feasibility-audit.json", "validation_report.json"})
_CONTAINER_ROOTS = ("/input", "/app/work", "/app", "/app/output", "/skills/weekly-skill")

_NS_XLSX = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_NS_REL_DOC = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_NS_REL_PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_NS_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@dataclass(slots=True, frozen=True)
class FormatDecoder:
    """Namespace of guarded multi-format text and table extractors."""

    @staticmethod
    def sha256_of(target: Path) -> str | None:
        try:
            h = hashlib.sha256()
            with target.open("rb") as fh:
                for blk in iter(lambda: fh.read(65536), b""):
                    h.update(blk)
            return h.hexdigest()
        except OSError:
            return None

    @staticmethod
    def read_utf_text(target: Path) -> tuple[str | None, str | None]:
        err_msg: str | None = None
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
            try:
                return target.read_text(encoding=enc), None
            except (OSError, UnicodeDecodeError) as exc:
                err_msg = str(exc)
        return None, err_msg

    @classmethod
    def read_json_payload(cls, target: Path) -> tuple[Any, str | None]:
        txt, err = cls.read_utf_text(target)
        if txt is None:
            return None, err or "unreadable_json"
        if not txt.strip():
            return {}, "empty_json_file"
        try:
            return json.loads(txt), None
        except ValueError as exc:
            return None, f"malformed_json:{exc}"

    @classmethod
    def read_delimited_grid(cls, target: Path) -> tuple[list[list[str]], list[str]]:
        txt, _ = cls.read_utf_text(target)
        if not txt:
            return [], []
        lines = [ln for ln in txt.splitlines() if ln.strip()]
        if not lines:
            return [], []
        sample = "\n".join(lines[:10])
        delim = "\t" if (target.suffix.lower() == ".tsv" or sample.count("\t") > sample.count(",")) else ","
        if delim == "," and ";" in sample and "," not in sample:
            delim = ";"
        try:
            return list(csv.reader(lines, delimiter=delim)), lines
        except csv.Error:
            return [ln.split(delim) for ln in lines], lines

    @staticmethod
    def _col_offset(ref: str) -> int | None:
        hit = re.match(r"^([A-Za-z]+)\d+$", ref or "")
        if hit is None:
            return None
        val = 0
        for ch in hit.group(1).upper():
            val = val * 26 + (ord(ch) - 64)
        return val - 1

    @classmethod
    def _iter_stdlib_xlsx_sheets(cls, target: Path) -> Iterator[tuple[str, list[list[str]]]]:
        with zipfile.ZipFile(target, "r") as zf:
            entries = set(zf.namelist())
            sst: list[str] = []
            if "xl/sharedStrings.xml" in entries:
                sst_xml = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                sst = ["".join(t.text or "" for t in si.iter(f"{_NS_XLSX}t")) for si in sst_xml.findall(f"{_NS_XLSX}si")]

            sheet_specs: list[tuple[str, str]] = []
            if {"xl/workbook.xml", "xl/_rels/workbook.xml.rels"} <= entries:
                wb_el = ET.fromstring(zf.read("xl/workbook.xml"))
                rel_el = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                rmap = {
                    (r.get("Id") or ""): (
                        t if (t := (r.get("Target") or "").lstrip("/")).startswith("xl/") else f"xl/{t}"
                    )
                    for r in rel_el.findall(f"{_NS_REL_PKG}Relationship")
                }
                sheet_specs = [
                    (sh.get("name") or "Sheet", rmap[rid])
                    for sh in wb_el.iter(f"{_NS_XLSX}sheet")
                    if (rid := sh.get(f"{_NS_REL_DOC}id") or "") in rmap
                ]
            if not sheet_specs:
                sheet_specs = [(Path(e).stem, e) for e in sorted(entries) if re.match(r"^xl/worksheets/sheet\d+\.xml$", e)]

            for title, xml_path in sheet_specs:
                if xml_path not in entries:
                    continue
                root = ET.fromstring(zf.read(xml_path))
                sparse: dict[int, dict[int, str]] = {}
                width = 0
                for r_el in root.iter(f"{_NS_XLSX}row"):
                    r_id = int(r_el.get("r") or (len(sparse) + 1))
                    row_map: dict[int, str] = {}
                    for c_el in r_el.findall(f"{_NS_XLSX}c"):
                        c_idx = cls._col_offset(c_el.get("r") or "")
                        c_idx = len(row_map) if c_idx is None else c_idx
                        kind = c_el.get("t") or "n"
                        if kind == "inlineStr":
                            in_el = c_el.find(f"{_NS_XLSX}is")
                            txt = "".join(t.text or "" for t in in_el.iter(f"{_NS_XLSX}t")) if in_el is not None else ""
                        else:
                            v_el = c_el.find(f"{_NS_XLSX}v")
                            raw = v_el.text if (v_el is not None and v_el.text is not None) else ""
                            txt = sst[int(raw)] if (kind == "s" and raw.isdigit() and 0 <= int(raw) < len(sst)) else raw
                        row_map[c_idx] = txt.strip()
                        width = max(width, c_idx + 1)
                    if any(row_map.values()):
                        sparse[r_id] = row_map
                if sparse:
                    yield title, [[sparse[r].get(c, "") for c in range(width)] for r in sorted(sparse)]

    @classmethod
    def read_xlsx(cls, target: Path) -> dict[str, list[list[str]]]:
        try:
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(str(target), read_only=True, data_only=True)
            try:
                parsed = {
                    name: rows
                    for name in wb.sheetnames
                    if (rows := [
                        ["" if v is None else str(v).strip() for v in r]
                        for r in wb[name].iter_rows(values_only=True)
                        if any(v is not None and str(v).strip() for v in r)
                    ])
                }
                if parsed:
                    return parsed
            finally:
                wb.close()
        except ImportError:
            pass
        except Exception:
            pass
        try:
            return dict(cls._iter_stdlib_xlsx_sheets(target))
        except Exception:
            return {}

    @staticmethod
    def _iter_docx_fallback(target: Path) -> Iterator[str]:
        with zipfile.ZipFile(target, "r") as zf:
            xml_root = ET.fromstring(zf.read("word/document.xml"))
        for p_node in xml_root.iter(f"{_NS_WORD}p"):
            if line := "".join(t.text or "" for t in p_node.iter(f"{_NS_WORD}t")).strip():
                yield line

    @classmethod
    def read_docx(cls, target: Path) -> list[str]:
        try:
            import docx  # type: ignore

            doc = docx.Document(str(target))
            para_lines = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
            tbl_lines = [
                " | ".join(vals)
                for tbl in doc.tables
                for r in tbl.rows
                if any(vals := [squish_text(c.text) for c in r.cells])
            ]
            if para_lines or tbl_lines:
                return para_lines + tbl_lines
        except ImportError:
            pass
        except Exception:
            pass
        try:
            return list(cls._iter_docx_fallback(target))
        except Exception:
            return []

    @staticmethod
    def _iter_pdf_zlib_tokens(raw_bytes: bytes) -> Iterator[str]:
        buf: list[str] = []
        for s_hit in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw_bytes, re.S):
            blob = s_hit.group(1)
            try:
                blob = zlib.decompress(blob)
            except zlib.error:
                pass
            for t_hit in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", blob):
                tok = t_hit.group(1).decode("latin-1", errors="ignore").replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\").strip()
                if not tok:
                    continue
                buf.append(tok)
                merged = " ".join(buf)
                if len(merged) >= 88 or tok.endswith((".", "。", ";", "；", ":", "：")):
                    yield merged
                    buf = []
        if buf:
            yield " ".join(buf)

    @classmethod
    def read_pdf(cls, target: Path) -> list[str]:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                import fitz  # type: ignore

                try:
                    fitz.TOOLS.mupdf_display_errors(False)
                except Exception:
                    pass
                doc = fitz.open(str(target))
                try:
                    out = [
                        ln
                        for idx, pg in enumerate(doc, start=1)
                        if (txt := (pg.get_text("text") or "").strip())
                        for ln in ([f"[Page {idx}]"] + [x.strip() for x in txt.splitlines() if x.strip()])
                    ]
                    if out:
                        return out
                finally:
                    doc.close()
            except ImportError:
                pass
            except Exception:
                pass

            try:
                from pypdf import PdfReader  # type: ignore

                rdr = PdfReader(str(target))
                out = [
                    ln
                    for idx, pg in enumerate(rdr.pages, start=1)
                    if (txt := (pg.extract_text() or "").strip())
                    for ln in ([f"[Page {idx}]"] + [x.strip() for x in txt.splitlines() if x.strip()])
                ]
                if out:
                    return out
            except ImportError:
                pass
            except Exception:
                pass

        if cli := shutil.which("pdftotext"):
            try:
                proc = subprocess.run([cli, "-layout", str(target), "-"], capture_output=True, text=True, timeout=20)
                if proc.returncode == 0 and proc.stdout.strip():
                    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
            except Exception:
                pass

        try:
            return list(cls._iter_pdf_zlib_tokens(target.read_bytes()))
        except OSError:
            return []


def decode_text_file(target: Path) -> tuple[str | None, str | None]:
    return FormatDecoder.read_utf_text(target)


def decode_json_file(target: Path) -> tuple[Any, str | None]:
    return FormatDecoder.read_json_payload(target)


def walk_json_pointers(node: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    yield (prefix or "/", node)
    if isinstance(node, dict):
        for k, val in node.items():
            esc = str(k).replace("~", "~0").replace("/", "~1")
            yield from walk_json_pointers(val, f"{prefix}/{esc}")
    elif isinstance(node, list):
        for idx, val in enumerate(node):
            yield from walk_json_pointers(val, f"{prefix}/{idx}")


def deref_json_pointer(root_obj: Any, ptr: str) -> Any:
    if not ptr or ptr == "/":
        return root_obj
    cur = root_obj
    for seg in ptr.lstrip("/").split("/"):
        key = seg.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        elif isinstance(cur, list) and key.isdigit() and 0 <= int(key) < len(cur):
            cur = cur[int(key)]
        else:
            return None
    return cur


class SpanRegistry:
    """Verbatim evidence registry supporting exact back-read and >= 0.88 punctuation snapping."""

    def __init__(self, sheets: Sequence[MaterialSheet]) -> None:
        self._by_rel: dict[str, MaterialSheet] = {s.rel_path: s for s in sheets}
        self.pins: list[EvidencePin] = []
        self._dedup: dict[tuple[str, str], EvidencePin] = {}
        self._spans: dict[str, tuple[str, ...]] = {
            s.rel_path: tuple(
                ln.strip()
                for ln in (s.lines or re.split(r"(?<=[。！？.!?;；])\s+|\n+", s.full_text))
                if len(ln.strip()) >= 8
            )
            for s in sheets
        }

    def register(self, locator: str, raw_quote: str, *, source: str = "", tag: str = "line", note: str = "") -> EvidencePin:
        loc = str(locator or "").strip()
        src = source or (loc.split("#", 1)[0] if "#" in loc else loc)
        clipped = clip_verbatim(raw_quote or "")
        if (loc, clipped) in self._dedup:
            return self._dedup[(loc, clipped)]
        ok, snapped, _ = self.verify_or_snap(loc, clipped, allow_snap=True)
        pin = EvidencePin(
            pin_id=f"EV-{len(self.pins) + 1:03d}",
            locator=loc,
            source=src,
            quote=snapped or clipped,
            tag=tag,
            verified=ok,
            note=note,
        )
        self.pins.append(pin)
        self._dedup[(loc, clipped)] = pin
        return pin

    def _match_sheet(self, locator: str) -> MaterialSheet | None:
        rel = (locator or "").split("#", 1)[0].replace("\\", "/").lstrip("./")
        if rel in self._by_rel:
            return self._by_rel[rel]
        base = os.path.basename(rel)
        return next((sh for k, sh in self._by_rel.items() if os.path.basename(k) == base), None)

    @staticmethod
    def _extract_fragment_window(sheet: MaterialSheet, frag: str) -> str:
        if not frag:
            return sheet.full_text
        if (m_l := re.match(r"^L(\d+)(?:-L?(\d+))?$", frag)) and sheet.lines:
            a, b = max(1, int(m_l.group(1))), int(m_l.group(2) or m_l.group(1))
            return "\n".join(sheet.lines[max(0, a - 2) : min(len(sheet.lines), b + 1)])
        if (m_r := re.match(r"^row=(\d+)$", frag)) and sheet.lines:
            r = max(1, int(m_r.group(1)))
            return "\n".join(sheet.lines[max(0, r - 2) : min(len(sheet.lines), r + 1)])
        if (m_p := re.match(r"^page=(\d+)$", frag, re.I)) and sheet.lines:
            tag = f"[Page {int(m_p.group(1))}]"
            if tag in sheet.lines:
                i0 = sheet.lines.index(tag)
                return "\n".join(sheet.lines[i0 : min(len(sheet.lines), i0 + 80)])
        if frag.startswith("/") and sheet.parsed_json is not None:
            val = deref_json_pointer(sheet.parsed_json, frag)
            if val is not None:
                return (
                    f"{json.dumps(val, ensure_ascii=False)}\n{json.dumps(val, ensure_ascii=False, indent=2)}"
                    if isinstance(val, (dict, list))
                    else str(val)
                )
        return sheet.full_text

    def verify_or_snap(self, locator: str, quote: str, *, allow_snap: bool = False) -> tuple[bool, str, float]:
        q = (quote or "").strip()
        if not q:
            return False, q, 0.0
        sh = self._match_sheet(locator)
        frag = locator.split("#", 1)[1] if "#" in (locator or "") else ""
        windows = (
            (self._extract_fragment_window(sh, frag), sh.full_text)
            if sh is not None
            else tuple(s.full_text for s in self._by_rel.values())
        )
        q_norm = squish_text(q)
        q_dense = re.sub(r"\s+", "", q)
        for win in windows:
            if not win:
                continue
            if q in win or (q_norm and q_norm in squish_text(win)):
                return True, q, 1.0
            if sh is not None and sh.parsed_json is not None and q_dense and q_dense in re.sub(r"\s+", "", win):
                return True, q, 1.0

        pool = self._spans.get(sh.rel_path, ()) if sh is not None else tuple(sp for sps in self._spans.values() for sp in sps)
        q_low = q_norm.lower()
        scored = (
            (difflib.SequenceMatcher(None, q_low, c_norm.lower()).ratio(), clip_verbatim(cand))
            for cand in pool
            if (c_norm := squish_text(cand))
        )
        best_sim, best_txt = max(scored, key=lambda pair: pair[0], default=(0.0, ""))
        if best_sim >= QUOTE_SIMILARITY_FLOOR and best_txt:
            return True, (best_txt if allow_snap else q), round(best_sim, 4)
        return False, q, round(best_sim, 4)


def _iter_sibling_cases(primary_case: Path | None, root_dir: Path | None) -> Iterator[str]:
    prim_res = primary_case.resolve() if (primary_case and primary_case.is_file()) else None
    seen_dirs: set[Path] = set()
    emitted: set[str] = set()

    seed_dirs = [
        *(
            d
            for p in (primary_case.parent if primary_case else None, root_dir)
            if p and p.is_dir()
            for d in ([p.resolve()] + ([p.parent.resolve()] if p.parent.is_dir() and p.parent.name in {"cases", "environment", "input"} else []))
        ),
        *(Path(rt).resolve() for rt in _CONTAINER_ROOTS if Path(rt).is_dir()),
    ]
    for anc in seed_dirs:
        if anc in seen_dirs:
            continue
        seen_dirs.add(anc)
        holders = [*( [anc / "environment" / "cases"] if (anc / "environment" / "cases").is_dir() else [] ), *( [anc] if anc.name == "cases" else [] )]
        for holder in holders:
            for sub in sorted(holder.iterdir()):
                if not sub.is_dir() or sub.name in _IGNORED_DIRS:
                    continue
                hit = next((sub / nm for nm in ("input.json", "case.json") if (sub / nm).is_file()), None)
                if hit is not None:
                    res = hit.resolve()
                    if (prim_res is None or res != prim_res) and str(res) not in emitted:
                        emitted.add(str(res))
                        yield str(res)


def _load_single_sheet(fp: Path, rel: str, case_file: Path | None) -> MaterialSheet | None:
    ext = fp.suffix.lower()
    if ext == ".json":
        txt, _ = FormatDecoder.read_utf_text(fp)
        if txt is None:
            return None
        obj, j_err = FormatDecoder.read_json_payload(fp)
        kind = "case_json" if (case_file and fp.resolve() == case_file.resolve()) else "json"
        return MaterialSheet(rel_path=rel, role_kind=kind, lines=txt.splitlines(), parsed_json=obj if j_err is None else None, full_text=txt)
    if ext in _DELIM_EXTS:
        rows, lines = FormatDecoder.read_delimited_grid(fp)
        return MaterialSheet(rel_path=rel, role_kind="table", lines=lines, table_rows=rows, full_text="\n".join(lines)) if rows else None
    if ext == ".pdf":
        lines = FormatDecoder.read_pdf(fp)
        return MaterialSheet(rel_path=rel, role_kind="protocol", lines=lines, full_text="\n".join(lines)) if lines else None
    if ext == ".docx":
        lines = FormatDecoder.read_docx(fp)
        return MaterialSheet(rel_path=rel, role_kind="protocol", lines=lines, full_text="\n".join(lines)) if lines else None
    if ext == ".xlsx":
        sheets = FormatDecoder.read_xlsx(fp)
        if not sheets:
            return None
        first_grid = next(iter(sheets.values()), [])
        flat = [" | ".join(r) for grid in sheets.values() for r in grid]
        return MaterialSheet(rel_path=rel, role_kind="table", lines=flat, table_rows=first_grid, named_sheets=sheets, full_text="\n".join(flat))
    if ext in _PROSE_EXTS or ext == "":
        txt, _ = FormatDecoder.read_utf_text(fp)
        if txt is None or not txt.strip():
            return None
        role = "task" if fp.name.lower() == "task.md" else "protocol"
        return MaterialSheet(rel_path=rel, role_kind=role, lines=txt.splitlines(), full_text=txt)
    return None


def open_workspace(*, case_hint: str | None, input_hint: str | None) -> LoadedWorkspace:
    """Resolve input arguments and load all readable corpus files with 3-state safety."""
    case_file: Path | None = None
    base_dir: Path | None = None

    if case_hint:
        cp = Path(case_hint)
        if cp.is_dir():
            base_dir = cp
            case_file = next((cp / nm for nm in ("case.json", "input.json") if (cp / nm).is_file()), None)
        elif cp.is_file():
            case_file, base_dir = cp, cp.parent
        else:
            return LoadedWorkspace("", str(cp), str(cp.parent), "missing", f"missing_case_path:{case_hint}", {}, None)

    if input_hint:
        ip = Path(input_hint)
        if not ip.exists() and case_file is None:
            return LoadedWorkspace("", None, str(ip), "missing", f"missing_input_dir:{input_hint}", {}, None)
        if ip.is_file():
            case_file, base_dir = case_file or ip, ip.parent
        elif ip.is_dir():
            base_dir = base_dir or ip
            case_file = case_file or next((ip / nm for nm in ("case.json", "input.json") if (ip / nm).is_file()), None)

    if base_dir is None:
        return LoadedWorkspace("", None, "", "missing", "no_input_specified", {}, None)

    case_obj: dict[str, Any] = {}
    err_note: str | None = None
    digest = FormatDecoder.sha256_of(case_file) if (case_file and case_file.is_file()) else None
    if case_file and case_file.is_file():
        parsed, j_err = FormatDecoder.read_json_payload(case_file)
        if isinstance(parsed, dict):
            case_obj = parsed
            err_note = j_err if j_err == "empty_json_file" else None
        else:
            err_note = j_err or "case_root_not_object"

    sheets: list[MaterialSheet] = []
    unreadable: list[str] = []
    discovered: list[str] = []

    if base_dir.is_dir():
        candidate_files = sorted(
            (
                fp
                for fp in base_dir.rglob("*")
                if fp.is_file()
                and not any(part in _IGNORED_DIRS or part.startswith(".") for part in fp.relative_to(base_dir).parts)
                and fp.name.lower() not in {"desktop.ini", "thumbs.db"}
                and fp.name not in _IGNORED_JSONS
            ),
            key=lambda p: p.relative_to(base_dir).as_posix(),
        )
        for fp in candidate_files:
            rel = fp.relative_to(base_dir).as_posix()
            discovered.append(rel)
            loaded = _load_single_sheet(fp, rel, case_file)
            if loaded is not None:
                sheets.append(loaded)
            elif fp.suffix.lower() not in _PROSE_EXTS:
                unreadable.append(rel)

    has_docs = any(s.role_kind in {"protocol", "table", "task"} and s.lines for s in sheets)
    has_inline = any(bool(case_obj.get(k)) for k in ("candidate_plans", "candidate_protocols", "versions", "plans", "protocol", "documents", "steps"))
    health = "malformed" if (err_note and err_note.startswith("malformed_json")) else ("normal" if (has_docs or has_inline) else "empty")
    raw_cid = case_obj.get("case_id") or case_obj.get("id")
    cid = raw_cid.strip() if isinstance(raw_cid, str) and raw_cid.strip() else (base_dir.name if (case_file and case_obj) else "")

    return LoadedWorkspace(
        case_id=cid,
        case_file=str(case_file) if case_file else None,
        root_dir=str(base_dir),
        health_state=health,
        error_note=err_note,
        case_payload=case_obj,
        case_digest=digest,
        sheets=sheets,
        unreadable_paths=unreadable,
        discovered_files=discovered,
        sibling_case_files=list(_iter_sibling_cases(case_file, base_dir))[:12],
    )
