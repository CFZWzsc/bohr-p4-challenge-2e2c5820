"""Multi-format workspace discovery, indexing, and verbatim citation verifier."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".rst"}
TABLE_SUFFIXES = {".csv", ".tsv"}
YAML_SUFFIXES = {".yaml", ".yml"}
SKIP_DIR_NAMES = {".git", "__pycache__", ".venv", "venv", "node_modules"}
PRIMARY_JSON_NAMES = ("case.json", "input.json")


@dataclass
class IndexedSource:
    rel_path: str
    kind: str
    lines: list[str] = field(default_factory=list)
    rows: list[dict[str, str]] = field(default_factory=list)
    raw_rows: list[list[str]] = field(default_factory=list)
    data: Any = None


@dataclass
class CaseCorpus:
    input_root: Path
    case_path: Path | None
    case_data: dict[str, Any]
    sources: dict[str, IndexedSource] = field(default_factory=dict)
    inventory_rows: list[dict[str, Any]] = field(default_factory=list)
    inventory_source: str = ""
    unreadable: list[dict[str, str]] = field(default_factory=list)
    load_errors: list[str] = field(default_factory=list)
    read_status: str = "ok"

    def all_text_lines(self) -> list[tuple[str, int, str]]:
        items: list[tuple[str, int, str]] = []
        for rel, src in self.sources.items():
            if src.kind == "text":
                for idx, line in enumerate(src.lines, start=1):
                    items.append((rel, idx, line))
        return items

    def json_pointer_get(self, pointer: str) -> Any:
        if "#" not in pointer:
            return None
        file_part, frag = pointer.split("#", 1)
        target = self.sources.get(file_part)
        cur = target.data if target is not None else self.case_data
        if not frag.startswith("/"):
            return None
        for token in frag.lstrip("/").split("/"):
            key = token.replace("~1", "/").replace("~0", "~")
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            elif isinstance(cur, list):
                if not key.isdigit():
                    return None
                pos = int(key)
                if pos < 0 or pos >= len(cur):
                    return None
                cur = cur[pos]
            else:
                return None
        return cur

    def verify_citation(self, locator: str, quote: str) -> bool:
        if not locator or not quote:
            return False
        q = quote.strip()
        if not q:
            return False
        if "#" not in locator:
            return False
        file_part, frag = locator.split("#", 1)
        src = self.sources.get(file_part)
        if frag.startswith("/"):
            val = self.json_pointer_get(locator)
            if val is None:
                return False
            serial = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False, separators=(",", ":"))
            return q in serial or serial in q
        if src is None:
            return False
        row_match = re.fullmatch(r"row=(\d+)", frag)
        if row_match:
            row_idx = int(row_match.group(1))
            if 1 <= row_idx <= len(src.lines):
                return q in src.lines[row_idx - 1]
            return False
        line_match = re.fullmatch(r"L(\d+)(?:-L?(\d+))?", frag)
        if line_match:
            start = int(line_match.group(1))
            end = int(line_match.group(2)) if line_match.group(2) else start
            if start < 1 or end > len(src.lines) or start > end:
                return False
            span = "\n".join(src.lines[start - 1 : end])
            return q in span
        return False


def _read_text_utf8(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _extract_pdf_lines(path: Path) -> tuple[list[str], str | None]:
    try:
        import pypdf  # type: ignore
        reader = pypdf.PdfReader(str(path))
        lines: list[str] = []
        for page in reader.pages:
            lines.extend((page.extract_text() or "").splitlines())
        return lines, None
    except ImportError:
        pass
    except Exception as exc:
        return [], f"pypdf read failed: {type(exc).__name__}: {exc}"
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(path))
        lines = []
        for page in doc:
            lines.extend((page.get_text() or "").splitlines())
        return lines, None
    except ImportError:
        return [], "no optional pdf library installed (pypdf/PyMuPDF)"
    except Exception as exc:
        return [], f"PyMuPDF read failed: {type(exc).__name__}: {exc}"


def _extract_docx_lines(path: Path) -> tuple[list[str], str | None]:
    try:
        import docx  # type: ignore
        document = docx.Document(str(path))
        lines = [p.text for p in document.paragraphs if p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                lines.append(" | ".join(cell.text.strip() for cell in row.cells))
        return lines, None
    except ImportError:
        return [], "no optional python-docx library installed"
    except Exception as exc:
        return [], f"docx read failed: {type(exc).__name__}: {exc}"


def _extract_xlsx_lines(path: Path) -> tuple[list[str], str | None]:
    try:
        import openpyxl  # type: ignore
        wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
        lines: list[str] = []
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            lines.append(f"[sheet:{sheet_name}]")
            for row in ws.iter_rows(values_only=True):
                vals = ["" if v is None else str(v) for v in row]
                if any(v.strip() for v in vals):
                    lines.append(",".join(vals))
        return lines, None
    except ImportError:
        return [], "no optional openpyxl library installed"
    except Exception as exc:
        return [], f"xlsx read failed: {type(exc).__name__}: {exc}"


def _parse_yaml_fallback(raw: str) -> dict[str, Any]:
    try:
        import yaml  # type: ignore
        loaded = yaml.safe_load(raw)
        if isinstance(loaded, dict):
            return loaded
        return {"items": loaded}
    except ImportError:
        result: dict[str, Any] = {}
        for line in raw.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or ":" not in stripped:
                continue
            k, v = stripped.split(":", 1)
            result[k.strip()] = v.strip().strip("'\"")
        return result


def _locate_case_file(root: Path, explicit_case: Path | None) -> Path | None:
    if explicit_case is not None and explicit_case.is_file():
        return explicit_case
    base = explicit_case if (explicit_case is not None and explicit_case.is_dir()) else root
    for name in PRIMARY_JSON_NAMES:
        cand = base / name
        if cand.is_file():
            return cand
    for child in sorted(base.iterdir()) if base.is_dir() else []:
        if child.is_file() and child.name.lower().endswith(".json") and "result" not in child.name.lower():
            return child
    return None


def _normalize_inventory_row(row: dict[str, Any], source_loc: str) -> dict[str, Any]:
    def pick(*keys: str, default: Any = "") -> Any:
        for k in keys:
            if k in row and row[k] not in (None, ""):
                return row[k]
        return default

    return {
        "item_id": str(pick("item_id", "id", "code", "resource_id", "sku", "name")).strip(),
        "name": str(pick("name", "item_name", "description", "item_id", "id")).strip(),
        "category": str(pick("category", "type", "resource_type", default="general")).strip().lower(),
        "status": str(pick("status", "availability", "state", default="unknown")).strip(),
        "quantity": str(pick("quantity", "qty", "stock", "available_qty", default="0")).strip(),
        "unit": str(pick("unit", "uom", default="")).strip(),
        "unit_cost": str(pick("unit_cost", "price", "cost", default="0")).strip(),
        "hourly_rate": str(pick("hourly_rate", "rate_per_hour", default="0")).strip(),
        "available_hours": str(pick("available_hours", "capacity_hours", default="0")).strip(),
        "lead_time_days": str(pick("lead_time_days", "lead_time", default="0")).strip(),
        "spec": str(pick("spec", "notes", "specification", "detail", default="")).strip(),
        "locator": source_loc,
    }


def load_corpus(input_path: Path, explicit_case: Path | None = None) -> CaseCorpus:
    root = input_path if input_path.is_dir() else input_path.parent
    if explicit_case is None and input_path.is_file():
        explicit_case = input_path
    if not root.exists():
        return CaseCorpus(
            input_root=root,
            case_path=None,
            case_data={},
            read_status="missing_input",
            load_errors=[f"input path does not exist: {root}"],
        )

    case_file = _locate_case_file(root, explicit_case)
    case_data: dict[str, Any] = {}
    read_status = "ok"
    load_errors: list[str] = []

    if case_file is not None:
        try:
            loaded = json.loads(_read_text_utf8(case_file))
            if isinstance(loaded, dict):
                case_data = loaded
                if not case_data:
                    read_status = "empty_input"
            else:
                case_data = {"items": loaded}
        except Exception as exc:
            load_errors.append(f"failed to parse {case_file.name}: {type(exc).__name__}: {exc}")
            read_status = "empty_input"
    else:
        read_status = "missing_input"

    corpus = CaseCorpus(
        input_root=root,
        case_path=case_file,
        case_data=case_data,
        read_status=read_status,
        load_errors=load_errors,
    )

    files: list[Path] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if any(part in SKIP_DIR_NAMES for part in p.parts):
            continue
        files.append(p)

    for p in files:
        rel = p.relative_to(root).as_posix()
        suffix = p.suffix.lower()
        if suffix == ".json":
            try:
                raw = _read_text_utf8(p)
                parsed = json.loads(raw)
                corpus.sources[rel] = IndexedSource(rel_path=rel, kind="json", lines=raw.splitlines(), data=parsed)
            except Exception as exc:
                corpus.unreadable.append({"file": rel, "reason": f"json error: {type(exc).__name__}: {exc}"})
        elif suffix in TABLE_SUFFIXES:
            raw = _read_text_utf8(p)
            lines = raw.splitlines()
            delim = "\t" if suffix == ".tsv" else ","
            reader = list(csv.reader(lines, delimiter=delim))
            rows: list[dict[str, str]] = []
            if reader:
                headers = [h.strip() for h in reader[0]]
                for r_vals in reader[1:]:
                    if not any(cell.strip() for cell in r_vals):
                        continue
                    row_map = {
                        headers[i]: (r_vals[i].strip() if i < len(r_vals) else "")
                        for i in range(len(headers))
                        if headers[i]
                    }
                    rows.append(row_map)
            corpus.sources[rel] = IndexedSource(
                rel_path=rel, kind="table", lines=lines, rows=rows, raw_rows=reader
            )
            low_name = p.name.lower()
            is_inv = (
                "inventory" in low_name
                or "resource" in low_name
                or "equipment" in low_name
                or rel == str(case_data.get("inventory_file", "")).replace("\\", "/")
            )
            if is_inv and rows:
                corpus.inventory_source = rel
                for idx, row in enumerate(rows, start=2):
                    corpus.inventory_rows.append(_normalize_inventory_row(row, f"{rel}#row={idx}"))
        elif suffix in TEXT_SUFFIXES:
            raw = _read_text_utf8(p)
            corpus.sources[rel] = IndexedSource(rel_path=rel, kind="text", lines=raw.splitlines())
        elif suffix in YAML_SUFFIXES:
            raw = _read_text_utf8(p)
            corpus.sources[rel] = IndexedSource(
                rel_path=rel, kind="yaml", lines=raw.splitlines(), data=_parse_yaml_fallback(raw)
            )
        elif suffix == ".pdf":
            lines, err = _extract_pdf_lines(p)
            if err:
                corpus.unreadable.append({"file": rel, "reason": err})
            else:
                corpus.sources[rel] = IndexedSource(rel_path=rel, kind="text", lines=lines)
        elif suffix == ".docx":
            lines, err = _extract_docx_lines(p)
            if err:
                corpus.unreadable.append({"file": rel, "reason": err})
            else:
                corpus.sources[rel] = IndexedSource(rel_path=rel, kind="text", lines=lines)
        elif suffix == ".xlsx":
            lines, err = _extract_xlsx_lines(p)
            if err:
                corpus.unreadable.append({"file": rel, "reason": err})
            else:
                corpus.sources[rel] = IndexedSource(rel_path=rel, kind="text", lines=lines)

    if not corpus.inventory_rows:
        for field_name in ("resources", "inventory", "equipment_inventory", "materials"):
            raw_list = case_data.get(field_name)
            if isinstance(raw_list, list) and raw_list:
                corpus.inventory_source = f"{case_file.name if case_file else 'case.json'}#/{field_name}"
                for idx, entry in enumerate(raw_list):
                    if isinstance(entry, dict):
                        corpus.inventory_rows.append(
                            _normalize_inventory_row(entry, f"{corpus.inventory_source}/{idx}")
                        )
                break

    if read_status == "missing_input" and any(s.lines for s in corpus.sources.values()):
        corpus.read_status = "text_only"

    return corpus
