"""Multi-format case and scientific corpus intake with stdlib fallbacks."""
from __future__ import annotations

import csv
import io
import json
import re
import warnings
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

try:
    import fitz  # type: ignore
except ImportError:
    fitz = None

try:
    import pypdf  # type: ignore
except ImportError:
    pypdf = None

try:
    import openpyxl  # type: ignore
except ImportError:
    openpyxl = None

try:
    import docx  # type: ignore
except ImportError:
    docx = None

try:
    import yaml  # type: ignore
except ImportError:
    yaml = None


TEXT_EXTENSIONS = frozenset({".md", ".markdown", ".txt", ".rst", ".csv", ".tsv", ".json", ".yaml", ".yml"})
RICH_EXTENSIONS = frozenset({".pdf", ".docx", ".xlsx"})
SKIP_DIRS = frozenset({"__pycache__", ".git", ".venv", "node_modules"})

SOP_CEILING_PATTERN = re.compile(
    r"(?P<param>[A-Za-z][A-Za-z0-9_\-\s]{1,28}|[\u4e00-\u9fff]{2,10})"
    r"(?:\s*[:：]?\s*)(?:不得超过|不超过|上限(?:为)?|最高(?:为)?|must\s+not\s+exceed|max(?:imum)?\s*(?:limit|ceiling)?\s*(?:is|of|=|:)?)\s*"
    r"(?P<val>-?\d+(?:\.\d+)?)\s*(?P<unit>°C|℃|K|°F|MPa|kPa|bar|mbar|Pa|psi|mL/min|uL|µL|mL|L|m/s|h|hr|hours|小时|min|分钟|%|g/L|mg/mL)?",
    re.IGNORECASE,
)
SOP_RANGE_PATTERN = re.compile(
    r"(?P<param>[A-Za-z][A-Za-z0-9_\-\s]{1,28}|[\u4e00-\u9fff]{2,10})"
    r"(?:\s*(?:范围|允许范围|区间|range|window)?\s*[:：=]?\s*[\[\(]?)"
    r"(?P<lo>-?\d+(?:\.\d+)?)\s*(?:[-–—~至]|to)\s*(?P<hi>-?\d+(?:\.\d+)?)"
    r"\s*[\]\)]?\s*(?P<unit>°C|℃|K|°F|MPa|kPa|bar|mbar|Pa|psi|mL/min|uL|µL|mL|L|m/s|h|hr|hours|小时|min|分钟|%|g/L|mg/mL)?",
    re.IGNORECASE,
)
MUTUAL_EXCL_PATTERN = re.compile(
    r"(?:不得同时使用|严禁联用|互斥|cannot\s+coexist\s+with|mutually\s+exclusive\s+with)",
    re.IGNORECASE,
)
PLAN_HEADING_PATTERN = re.compile(
    r"^#{1,4}\s*(?:方案|版本|Plan|Version|Candidate|Option)?\s*([vV]\d[A-Za-z0-9_\-]*|[A-C]\b|方案\s*[1-3一二三])[:：\s\-]*(.*)$"
)
STAGE_HOUR_PATTERN = re.compile(
    r"(?P<label>[^,，;；。\n]{2,42}?)\s*[:：=]?\s*(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>小时|h|hr|hrs|hours|分钟|min|mins|天|d|days)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SourceLine:
    file_rel: str
    line_no: int
    locator: str
    text: str


@dataclass
class SourceDocument:
    rel_path: str
    kind: str
    readable: bool
    lines: list[SourceLine] = field(default_factory=list)
    note: str = ""


@dataclass
class InventoryEntry:
    item_id: str
    name: str
    category: str
    raw_status: str
    quantity: str
    unit: str
    unit_cost: str
    hourly_rate: str
    available_hours: str
    lead_time_days: str
    spec: str
    locator: str
    quote: str


@dataclass
class CandidatePlan:
    version_id: str
    title: str
    parameters: dict[str, Any] = field(default_factory=dict)
    stage_hours: dict[str, Any] = field(default_factory=dict)
    declared_total_hours: Any = None
    sample_count: Any = None
    group_count: Any = None
    replicates: Any = None
    cost_items: dict[str, Any] = field(default_factory=dict)
    declared_total_cost: Any = None
    required_resources: list[str] = field(default_factory=list)
    equipment_status: dict[str, str] = field(default_factory=dict)
    controls: dict[str, Any] = field(default_factory=dict)
    statistics_plan: dict[str, Any] = field(default_factory=dict)
    ethics_safety: dict[str, Any] = field(default_factory=dict)
    risks_fallbacks: list[dict[str, Any]] = field(default_factory=list)
    raw_text: str = ""
    locator: str = ""
    quote: str = ""


@dataclass
class ParsedBundle:
    input_state: str
    input_root: str
    case_id: str
    task_text: str
    case_payload: dict[str, Any]
    output_contract: dict[str, Any]
    pricing_contract: dict[str, Any]
    parameter_domains: dict[str, Any]
    sop_fallback_domains: list[dict[str, Any]]
    mutual_exclusions: list[dict[str, Any]]
    candidate_plans: list[CandidatePlan]
    inventory: list[InventoryEntry]
    documents: list[SourceDocument]
    unreadable_files: list[dict[str, str]]
    sibling_cases: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class MultiFormatReader:
    """Dispatches file extraction across text, CSV, JSON, YAML, PDF, DOCX, and XLSX."""

    def __init__(self) -> None:
        self._handlers: dict[str, Callable[[Path, str], SourceDocument]] = {
            ".md": self._read_plain,
            ".markdown": self._read_plain,
            ".txt": self._read_plain,
            ".rst": self._read_plain,
            ".json": self._read_plain,
            ".yaml": self._read_plain,
            ".yml": self._read_plain,
            ".csv": self._read_delimited,
            ".tsv": self._read_delimited,
            ".pdf": self._read_pdf,
            ".docx": self._read_docx,
            ".xlsx": self._read_xlsx,
        }

    def read_file(self, path: Path, rel_path: str) -> SourceDocument:
        ext = path.suffix.lower()
        handler = self._handlers.get(ext)
        if handler is None:
            return SourceDocument(rel_path=rel_path, kind=ext.lstrip(".") or "unknown", readable=False, note="unsupported_extension")
        try:
            return handler(path, rel_path)
        except Exception as exc:  # noqa: BLE001
            return SourceDocument(rel_path=rel_path, kind=ext.lstrip("."), readable=False, note=f"read_error:{type(exc).__name__}")

    @staticmethod
    def _decode_bytes(raw: bytes) -> str:
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")

    def _read_plain(self, path: Path, rel_path: str) -> SourceDocument:
        text = self._decode_bytes(path.read_bytes())
        lines = [
            SourceLine(file_rel=rel_path, line_no=idx, locator=f"{rel_path}#L{idx}", text=ln)
            for idx, ln in enumerate(text.splitlines(), start=1)
        ]
        return SourceDocument(rel_path=rel_path, kind=path.suffix.lstrip(".").lower(), readable=True, lines=lines)

    def _read_delimited(self, path: Path, rel_path: str) -> SourceDocument:
        text = self._decode_bytes(path.read_bytes())
        lines = [
            SourceLine(file_rel=rel_path, line_no=idx, locator=f"{rel_path}#row={idx}", text=ln)
            for idx, ln in enumerate(text.splitlines(), start=1)
        ]
        return SourceDocument(rel_path=rel_path, kind=path.suffix.lstrip(".").lower(), readable=True, lines=lines)

    def _read_docx(self, path: Path, rel_path: str) -> SourceDocument:
        extracted: list[str] = []
        if docx is not None:
            doc_obj = docx.Document(str(path))
            extracted.extend(p.text for p in doc_obj.paragraphs if p.text.strip())
            for tbl in doc_obj.tables:
                for row in tbl.rows:
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                    if any(cells):
                        extracted.append(" | ".join(cells))
        else:
            with zipfile.ZipFile(path, "r") as zf:
                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            for para in root.iter():
                if para.tag.endswith("}p"):
                    chunks = [n.text for n in para.iter() if n.tag.endswith("}t") and n.text]
                    joined = "".join(chunks).strip()
                    if joined:
                        extracted.append(joined)
        lines = [
            SourceLine(file_rel=rel_path, line_no=idx, locator=f"{rel_path}#P{idx}", text=txt)
            for idx, txt in enumerate(extracted, start=1)
        ]
        return SourceDocument(rel_path=rel_path, kind="docx", readable=bool(lines), lines=lines, note="" if lines else "empty_docx")

    def _read_xlsx(self, path: Path, rel_path: str) -> SourceDocument:
        lines: list[SourceLine] = []
        if openpyxl is not None:
            wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
            row_idx = 0
            for sname in wb.sheetnames:
                ws = wb[sname]
                for rno, row in enumerate(ws.iter_rows(values_only=True), start=1):
                    vals = ["" if v is None else str(v).strip() for v in row]
                    if any(vals):
                        row_idx += 1
                        lines.append(
                            SourceLine(
                                file_rel=rel_path,
                                line_no=row_idx,
                                locator=f"{rel_path}#{sname}!row={rno}",
                                text=",".join(vals),
                            )
                        )
            wb.close()
        else:
            pd_mod = None
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                try:
                    import pandas as pd_mod  # type: ignore
                except ImportError:
                    pd_mod = None
            if pd_mod is not None:
                sheets = pd_mod.read_excel(str(path), sheet_name=None)
                row_idx = 0
                for sname, df in sheets.items():
                    for rno, row in enumerate(df.fillna("").astype(str).values.tolist(), start=2):
                        row_idx += 1
                        lines.append(SourceLine(file_rel=rel_path, line_no=row_idx, locator=f"{rel_path}#{sname}!row={rno}", text=",".join(row)))
            else:
                lines.extend(self._read_xlsx_stdlib(path, rel_path))
        return SourceDocument(rel_path=rel_path, kind="xlsx", readable=bool(lines), lines=lines, note="" if lines else "empty_xlsx")

    @staticmethod
    def _read_xlsx_stdlib(path: Path, rel_path: str) -> list[SourceLine]:
        shared: list[str] = []
        out: list[SourceLine] = []
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            if "xl/sharedStrings.xml" in names:
                sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in sroot.iter():
                    if si.tag.endswith("}si"):
                        shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")))
            sheet_files = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            seq = 0
            for sf in sheet_files:
                sname = Path(sf).stem
                root = ET.fromstring(zf.read(sf))
                for rno, row_el in enumerate((el for el in root.iter() if el.tag.endswith("}row")), start=1):
                    vals: list[str] = []
                    for c_el in row_el:
                        if not c_el.tag.endswith("}c"):
                            continue
                        ctype = c_el.attrib.get("t", "")
                        v_el = next((ch for ch in c_el if ch.tag.endswith("}v")), None)
                        raw_v = (v_el.text or "").strip() if v_el is not None else ""
                        if ctype == "s" and raw_v.isdigit() and int(raw_v) < len(shared):
                            vals.append(shared[int(raw_v)])
                        else:
                            vals.append(raw_v)
                    if any(vals):
                        seq += 1
                        out.append(SourceLine(file_rel=rel_path, line_no=seq, locator=f"{rel_path}#{sname}!row={rno}", text=",".join(vals)))
        return out

    def _read_pdf(self, path: Path, rel_path: str) -> SourceDocument:
        lines: list[SourceLine] = []
        if fitz is not None:
            doc = fitz.open(str(path))
            seq = 0
            for pno, page in enumerate(doc, start=1):
                for ln in (page.get_text("text") or "").splitlines():
                    if ln.strip():
                        seq += 1
                        lines.append(SourceLine(file_rel=rel_path, line_no=seq, locator=f"{rel_path}#page={pno}:L{seq}", text=ln.strip()))
            doc.close()
        elif pypdf is not None:
            reader = pypdf.PdfReader(str(path))
            seq = 0
            for pno, page in enumerate(reader.pages, start=1):
                for ln in (page.extract_text() or "").splitlines():
                    if ln.strip():
                        seq += 1
                        lines.append(SourceLine(file_rel=rel_path, line_no=seq, locator=f"{rel_path}#page={pno}:L{seq}", text=ln.strip()))
        else:
            raw_bytes = path.read_bytes()
            literal_spans = re.findall(rb"\(([^()\\]{4,240})\)\s*Tj", raw_bytes)
            seq = 0
            for span in literal_spans:
                txt = span.decode("utf-8", errors="ignore").strip()
                if txt and sum(ch.isprintable() for ch in txt) >= len(txt) * 0.8:
                    seq += 1
                    lines.append(SourceLine(file_rel=rel_path, line_no=seq, locator=f"{rel_path}#stream={seq}", text=txt))
        return SourceDocument(
            rel_path=rel_path,
            kind="pdf",
            readable=bool(lines),
            lines=lines,
            note="" if lines else "pdf_no_extractable_text_layer",
        )


def load_yaml_safe(text: str) -> dict[str, Any]:
    """Parse YAML using PyYAML when installed, or a minimal stdlib key-value fallback."""
    if yaml is not None:
        loaded = yaml.safe_load(text)
        return loaded if isinstance(loaded, dict) else {}
    parsed: dict[str, Any] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        k, v = stripped.split(":", 1)
        parsed[k.strip()] = v.strip().strip("'\"")
    return parsed


class CaseIntakeEngine:
    """Ingests case.json, task.md, inventory tables, and scientific SOP documents."""

    def __init__(self) -> None:
        self.reader = MultiFormatReader()

    def ingest(self, input_target: Path) -> ParsedBundle:
        if not input_target.exists():
            return self._degraded_bundle("missing_input", str(input_target))

        case_file, root_dir = self._locate_case_and_root(input_target)
        case_payload: dict[str, Any] = {}
        case_corrupt = False
        if case_file and case_file.is_file():
            raw_case = MultiFormatReader._decode_bytes(case_file.read_bytes()).strip()
            if raw_case:
                try:
                    loaded = json.loads(raw_case)
                    case_payload = loaded if isinstance(loaded, dict) else {"raw_case": loaded}
                except ValueError:
                    case_corrupt = True
            else:
                case_payload = {}

        documents: list[SourceDocument] = []
        unreadable: list[dict[str, str]] = []
        if case_corrupt and case_file is not None:
            unreadable.append({"file": case_file.name, "reason": "invalid_json"})

        discovered = self._discover_files(root_dir)
        for fp in discovered:
            rel = fp.relative_to(root_dir).as_posix()
            doc = self.reader.read_file(fp, rel)
            documents.append(doc)
            if not doc.readable:
                unreadable.append({"file": rel, "reason": doc.note or "unreadable"})

        sibling_cases = self._discover_sibling_cases(root_dir, case_file)
        task_text = self._extract_task_text(root_dir, case_payload, documents)
        output_contract = self._normalize_output_contract(case_payload.get("output_contract"))
        case_id = str(case_payload.get("case_id") or case_payload.get("id") or root_dir.name or "unspecified-case")

        inventory = self._extract_inventory(root_dir, case_payload, documents)
        pricing_contract = self._extract_pricing_contract(case_payload, documents)
        param_domains = self._extract_parameter_domains(case_payload)
        sop_bounds, mutual_excls = self._extract_sop_fallback_constraints(documents, case_payload)
        plans = self._extract_candidate_plans(case_payload, documents)

        readable_non_case = [
            d for d in documents if d.readable and d.lines and Path(d.rel_path).name not in {"case.json", "input.json"}
        ]
        has_case_substance = bool(
            plans
            or inventory
            or param_domains
            or case_payload.get("protocol")
            or case_payload.get("documents")
            or case_payload.get("task")
            or case_payload.get("task_instruction")
            or task_text.strip()
            or readable_non_case
        )

        if case_corrupt and not has_case_substance:
            state = "missing_input"
        elif not has_case_substance:
            state = "empty_input"
        else:
            state = "ready"

        return ParsedBundle(
            input_state=state,
            input_root=str(root_dir),
            case_id=case_id,
            task_text=task_text,
            case_payload=case_payload,
            output_contract=output_contract,
            pricing_contract=pricing_contract,
            parameter_domains=param_domains,
            sop_fallback_domains=sop_bounds,
            mutual_exclusions=mutual_excls,
            candidate_plans=plans,
            inventory=inventory,
            documents=documents,
            unreadable_files=unreadable,
            sibling_cases=sibling_cases,
        )

    @staticmethod
    def _degraded_bundle(state: str, root_str: str) -> ParsedBundle:
        return ParsedBundle(
            input_state=state,
            input_root=root_str,
            case_id="missing-case",
            task_text="",
            case_payload={},
            output_contract={},
            pricing_contract={},
            parameter_domains={},
            sop_fallback_domains=[],
            mutual_exclusions=[],
            candidate_plans=[],
            inventory=[],
            documents=[],
            unreadable_files=[{"file": root_str, "reason": state}],
            sibling_cases=[],
        )

    @staticmethod
    def _locate_case_and_root(target: Path) -> tuple[Path | None, Path]:
        if target.is_file():
            return target, target.parent
        for name in ("case.json", "input.json"):
            cand = target / name
            if cand.is_file():
                return cand, target
        nested = sorted(target.glob("**/case.json")) + sorted(target.glob("**/input.json"))
        return (nested[0], target) if nested else (None, target)

    @staticmethod
    def _discover_files(root_dir: Path) -> list[Path]:
        found: list[Path] = []
        if not root_dir.is_dir():
            return found
        for p in sorted(root_dir.rglob("*")):
            if not p.is_file():
                continue
            if any(part in SKIP_DIRS for part in p.parts):
                continue
            if p.suffix.lower() in (TEXT_EXTENSIONS | RICH_EXTENSIONS):
                found.append(p)
        return found[:80]

    @staticmethod
    def _discover_sibling_cases(root_dir: Path, primary: Path | None) -> list[str]:
        siblings: list[str] = []
        env_cases = root_dir / "environment" / "cases"
        if env_cases.is_dir():
            for cp in sorted(env_cases.glob("*/input.json")) + sorted(env_cases.glob("*/case.json")):
                if primary is None or cp.resolve() != primary.resolve():
                    siblings.append(cp.relative_to(root_dir).as_posix())
        return siblings

    @staticmethod
    def _extract_task_text(root_dir: Path, payload: dict[str, Any], docs: list[SourceDocument]) -> str:
        chunks: list[str] = []
        for k in ("task", "task_instruction", "prompt", "objective", "research_goal"):
            val = payload.get(k)
            if isinstance(val, str) and val.strip():
                chunks.append(val.strip())
        for d in docs:
            if Path(d.rel_path).name.lower() == "task.md" and d.readable:
                chunks.append("\n".join(ln.text for ln in d.lines))
        return "\n\n".join(chunks)

    @staticmethod
    def _normalize_output_contract(raw: Any) -> dict[str, Any]:
        if isinstance(raw, dict):
            return dict(raw)
        if isinstance(raw, list):
            return {str(k): "required" for k in raw if isinstance(k, str) and k.strip()}
        return {}

    def _extract_inventory(
        self, root_dir: Path, payload: dict[str, Any], docs: list[SourceDocument]
    ) -> list[InventoryEntry]:
        entries: list[InventoryEntry] = []
        # 1. Structured JSON resources/inventory arrays
        for key in ("resources", "inventory", "equipment_inventory", "materials_inventory", "facility_inventory"):
            block = payload.get(key)
            if isinstance(block, list):
                for idx, row in enumerate(block):
                    if isinstance(row, dict):
                        entries.append(self._row_to_inventory(row, f"case.json#/{key}/{idx}", json.dumps(row, ensure_ascii=False)[:180]))
            elif isinstance(block, dict):
                for sub_k, sub_v in block.items():
                    if isinstance(sub_v, list):
                        for idx, row in enumerate(sub_v):
                            if isinstance(row, dict):
                                entries.append(
                                    self._row_to_inventory(
                                        row,
                                        f"case.json#/{key}/{sub_k}/{idx}",
                                        json.dumps(row, ensure_ascii=False)[:180],
                                        default_cat=str(sub_k),
                                    )
                                )
        # 2. CSV / TSV files
        for d in docs:
            if d.kind not in {"csv", "tsv"} or not d.readable or len(d.lines) < 2:
                continue
            delim = "\t" if d.kind == "tsv" else ","
            raw_text = "\n".join(ln.text for ln in d.lines)
            reader = csv.DictReader(io.StringIO(raw_text), delimiter=delim)
            if not reader.fieldnames:
                continue
            headers_low = {h.strip().lower() for h in reader.fieldnames if h}
            if not (headers_low & {"name", "item", "resource", "equipment", "material", "status", "名称", "设备", "材料", "状态", "item_id"}):
                continue
            for rno, row in enumerate(reader, start=2):
                norm_row = {str(k).strip().lower(): (str(v).strip() if v is not None else "") for k, v in row.items() if k}
                raw_line = d.lines[rno - 1].text if rno - 1 < len(d.lines) else ",".join(norm_row.values())
                if len(raw_line) > 130:
                    cut = raw_line[:130].rfind(delim)
                    concise_q = raw_line[:cut] if cut >= 40 else raw_line[:124]
                else:
                    concise_q = raw_line
                entries.append(self._row_to_inventory(norm_row, f"{d.rel_path}#row={rno}", concise_q))
        return entries

    @staticmethod
    def _pick(row: dict[str, Any], keys: tuple[str, ...], default: str = "") -> str:
        low_map = {str(k).lower(): v for k, v in row.items()}
        for k in keys:
            if k in low_map and low_map[k] not in (None, ""):
                return str(low_map[k]).strip()
        return default

    def _row_to_inventory(self, row: dict[str, Any], locator: str, quote: str, default_cat: str = "resource") -> InventoryEntry:
        return InventoryEntry(
            item_id=self._pick(row, ("item_id", "id", "code", "编号", "sku"), default=locator),
            name=self._pick(row, ("name", "item", "resource", "equipment", "material", "名称", "设备名称", "耗材名称"), default="unnamed"),
            category=self._pick(row, ("category", "type", "类别", "分类"), default=default_cat),
            raw_status=self._pick(row, ("status", "availability", "readiness", "状态", "可用状态"), default="unknown"),
            quantity=self._pick(row, ("quantity", "stock", "available", "qty", "库存", "数量"), default=""),
            unit=self._pick(row, ("unit", "单位"), default=""),
            unit_cost=self._pick(row, ("unit_cost", "unit_price", "price", "单价", "费用"), default=""),
            hourly_rate=self._pick(row, ("hourly_rate", "rate_per_hour", "机时单价"), default=""),
            available_hours=self._pick(row, ("available_hours", "capacity_hours", "available_h", "max_hours", "可用机时", "可用工时", "机时上限"), default=""),
            lead_time_days=self._pick(row, ("lead_time_days", "lead_time", "货期", "周期天"), default=""),
            spec=self._pick(row, ("spec", "specification", "model", "precision", "规格", "型号"), default=""),
            locator=locator,
            quote=quote,
        )

    @staticmethod
    def _extract_pricing_contract(payload: dict[str, Any], docs: list[SourceDocument]) -> dict[str, Any]:
        contract: dict[str, Any] = {}
        contract_key = ""
        for blk_key in (
            "prospective_resource_contract",
            "prospective_contract",
            "resource_contract",
            "pricing_contract",
            "booking_contract",
            "budget_contract",
            "rate_card",
            "schedule_pricing",
            "cost_contract",
            "pricing",
            "schedule_contract",
            "constraints",
        ):
            blk = payload.get(blk_key)
            if isinstance(blk, dict):
                if not contract_key:
                    contract_key = blk_key
                contract.update(blk)
        scalar_keys = (
            "budget_limit", "budget_limit_cny", "budget_limit_usd", "max_budget",
            "time_window_h", "schedule_limit_hours", "shift_booking_ceiling_hours", "max_booking_hours",
            "available_hours", "max_booking_windows", "samples_per_window", "instrument_rate_per_hour",
            "reagent_cost_per_sample", "consumable_cost_per_sample", "setup_fee",
            "fixed_setup_hours", "hours_per_sample", "currency",
        )
        for sk in scalar_keys:
            if sk in payload and sk not in contract:
                contract[sk] = payload[sk]
        for lk in ("budget_limit", "budget_limit_cny", "budget_limit_usd", "max_budget"):
            if lk in contract and contract[lk] is not None:
                contract["_budget_locator"] = f"case.json#/{contract_key}" if contract_key else f"case.json#/{lk}"
                if contract_key and isinstance(payload.get(contract_key), dict):
                    raw_blk = json.dumps(payload[contract_key], ensure_ascii=False).strip("{}")
                    if len(raw_blk) > 130:
                        c_idx = raw_blk[:130].rfind(",")
                        raw_blk = raw_blk[:c_idx] if c_idx >= 40 else raw_blk[:124]
                    contract["_budget_quote"] = raw_blk
                else:
                    contract["_budget_quote"] = f'"{lk}": {contract[lk]}'
                break
        # Extract SOP ceiling fallback if no booking ceiling exists in JSON
        if not any(k in contract for k in ("shift_booking_ceiling_hours", "schedule_limit_hours", "time_window_h", "max_booking_hours")):
            ceil_re = re.compile(
                r"(?:单班|预约|排期|时间窗|总工时|shift|booking|schedule)\s*(?:上限|窗口|限额|ceiling|limit|cap)?\s*[:：<=≤]?\s*(\d+(?:\.\d+)?)\s*(?:h|hr|hours|小时)",
                re.IGNORECASE,
            )
            for doc in docs:
                for sl in doc.lines:
                    m = ceil_re.search(sl.text)
                    if m:
                        contract["shift_booking_ceiling_hours"] = m.group(1)
                        contract["_ceiling_locator"] = sl.locator
                        contract["_ceiling_quote"] = sl.text.strip()[:96]
                        break
                if "shift_booking_ceiling_hours" in contract:
                    break
        return contract

    @staticmethod
    def _substantive_domain_quote(pname: str, spec: dict[str, Any]) -> str:
        basis = str(spec.get("constraint_basis") or spec.get("basis") or "").strip()
        if basis:
            return basis[:140]
        for k in ("safety_ceiling", "hardware_ceiling", "material_ceiling", "max_val", "max"):
            if spec.get(k) is not None:
                return f'"{k}": {spec[k]}'
        return f'"{pname}"'

    @classmethod
    def _extract_parameter_domains(cls, payload: dict[str, Any]) -> dict[str, Any]:
        domains: dict[str, Any] = {}
        for k in ("parameter_domains", "finite_parameter_domains", "finite_domains", "parameter_bounds"):
            raw = payload.get(k)
            if isinstance(raw, dict):
                for pname, spec in raw.items():
                    if isinstance(spec, dict):
                        domains[str(pname)] = {
                            **spec,
                            "_locator": f"case.json#/{k}/{pname}",
                            "_quote": cls._substantive_domain_quote(str(pname), spec),
                        }
            elif isinstance(raw, list):
                for idx, item in enumerate(raw):
                    if isinstance(item, dict) and (item.get("name") or item.get("param")):
                        pname = str(item.get("name") or item.get("param"))
                        domains[pname] = {
                            **item,
                            "_locator": f"case.json#/{k}/{idx}",
                            "_quote": cls._substantive_domain_quote(pname, item),
                        }
        return domains

    @staticmethod
    def _extract_sop_fallback_constraints(
        docs: list[SourceDocument], payload: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        sop_bounds: list[dict[str, Any]] = []
        mutual_excls: list[dict[str, Any]] = []
        raw_me = payload.get("mutual_exclusions") or payload.get("incompatible_pairs") or []
        if isinstance(raw_me, list):
            for idx, rule in enumerate(raw_me):
                if isinstance(rule, dict):
                    copied = dict(rule)
                    copied.setdefault("locator", f"case.json#/mutual_exclusions/{idx}")
                    mutual_excls.append(copied)

        seen_keys: set[tuple[str, str]] = set()
        for doc in docs:
            if doc.kind not in {"md", "markdown", "txt", "pdf", "docx"} or not doc.readable:
                continue
            for sl in doc.lines:
                txt = sl.text.strip()
                if not txt:
                    continue
                for m in SOP_RANGE_PATTERN.finditer(txt):
                    pname = m.group("param").strip()
                    key = (pname.lower(), sl.locator)
                    if key not in seen_keys:
                        seen_keys.add(key)
                        sop_bounds.append(
                            {
                                "param": pname,
                                "min": m.group("lo"),
                                "max": m.group("hi"),
                                "unit": (m.group("unit") or "").strip(),
                                "locator": sl.locator,
                                "quote": txt[:200],
                                "source_kind": "sop_range_fallback",
                            }
                        )
                for m in SOP_CEILING_PATTERN.finditer(txt):
                    pname = m.group("param").strip()
                    key = (pname.lower(), sl.locator)
                    if key not in seen_keys:
                        seen_keys.add(key)
                        sop_bounds.append(
                            {
                                "param": pname,
                                "max": m.group("val"),
                                "unit": (m.group("unit") or "").strip(),
                                "locator": sl.locator,
                                "quote": txt[:200],
                                "source_kind": "sop_ceiling_fallback",
                            }
                        )
                if MUTUAL_EXCL_PATTERN.search(txt):
                    mutual_excls.append({"rule_text": txt[:220], "locator": sl.locator, "quote": txt[:200]})
        return sop_bounds, mutual_excls

    def _extract_candidate_plans(self, payload: dict[str, Any], docs: list[SourceDocument]) -> list[CandidatePlan]:
        plans: list[CandidatePlan] = []
        for key in ("candidate_plans", "versioned_plans", "plans", "versions", "proposals"):
            raw = payload.get(key)
            if isinstance(raw, list):
                for idx, item in enumerate(raw):
                    if isinstance(item, dict):
                        plans.append(self._dict_to_plan(item, f"case.json#/{key}/{idx}", idx + 1))
            elif isinstance(raw, dict):
                for idx, (vid, item) in enumerate(raw.items(), start=1):
                    if isinstance(item, dict):
                        merged = {"version_id": vid, **item}
                        plans.append(self._dict_to_plan(merged, f"case.json#/{key}/{vid}", idx))
        if plans:
            return plans

        # Fallback: extract plans from markdown headings or build a single protocol plan from docs
        md_plans = self._parse_markdown_plans(docs)
        if md_plans:
            return md_plans

        # Single-protocol fallback when input has protocol docs without explicit v1/v2/v3 structure
        proto_lines = [
            sl for d in docs if d.readable and d.kind in {"md", "markdown", "txt", "pdf", "docx"} and Path(d.rel_path).name.lower() != "task.md"
            for sl in d.lines if sl.text.strip()
        ]
        if proto_lines:
            joined = "\n".join(sl.text for sl in proto_lines)
            plans.append(
                CandidatePlan(
                    version_id="v1_primary",
                    title="Primary Protocol Plan",
                    stage_hours=self._infer_stage_hours_from_text(joined),
                    raw_text=joined[:4000],
                    locator=proto_lines[0].locator,
                    quote=proto_lines[0].text.strip()[:200],
                )
            )
        return plans

    def _dict_to_plan(self, item: dict[str, Any], locator: str, idx: int) -> CandidatePlan:
        vid = str(item.get("version_id") or item.get("id") or item.get("version") or f"v{idx}")
        title = str(item.get("title") or item.get("label") or item.get("name") or vid)
        stage_hours = dict(item.get("stage_hours") or item.get("sop_stages") or item.get("schedule_stages") or {})
        stage_aliases = {
            "setup": ("setup_hours", "prep_hours", "warmup_hours", "preparation_hours"),
            "active": ("active_hours", "run_hours", "dwell_hours", "run_dwell_hours", "operation_hours"),
            "teardown": ("teardown_hours", "cooldown_hours", "cleanup_hours", "cooldown_cleanup_hours", "cip_hours"),
            "qc_turnaround": ("qc_hours", "turnaround_hours", "qc_turnaround_hours", "verification_hours"),
        }
        for canonical, aliases in stage_aliases.items():
            if canonical not in stage_hours:
                for al in aliases:
                    if al in item and item[al] is not None:
                        stage_hours[canonical] = item[al]
                        break
        cost_items = dict(item.get("cost_items") or item.get("line_items") or item.get("cost_breakdown") or {})
        for ck in ("instrument_cost", "reagent_cost", "consumable_cost", "setup_fee", "outsourcing_cost", "disposal_cost", "qc_cost"):
            if ck in item and ck not in cost_items:
                cost_items[ck] = item[ck]
        eq_status_raw = item.get("equipment_status")
        eq_status: dict[str, str] = (
            {str(k).strip(): str(v).strip() for k, v in eq_status_raw.items() if str(k).strip()}
            if isinstance(eq_status_raw, dict)
            else {}
        )
        raw_res = item.get("required_resources") or item.get("equipment") or item.get("materials") or []
        req_list = [str(r.get("name") or r.get("item_id") or r) if isinstance(r, dict) else str(r) for r in raw_res] if isinstance(raw_res, list) else []
        for eq_name in eq_status:
            if eq_name not in req_list:
                req_list.append(eq_name)
        controls_blk = dict(item.get("controls") or {})
        if isinstance(item.get("controls_specified"), list) and item["controls_specified"]:
            controls_blk["controls_specified"] = [str(c) for c in item["controls_specified"]]
        eth_blk = dict(item.get("ethics_safety") or item.get("ethics") or {})
        if isinstance(item.get("safety_prerequisites"), list) and item["safety_prerequisites"]:
            eth_blk["safety_prerequisites"] = [str(s) for s in item["safety_prerequisites"]]
            if "status" not in eth_blk:
                joined_sp = " ".join(eth_blk["safety_prerequisites"]).lower()
                if any(tok in joined_sp for tok in ("审批中", "pending", "待批", "待备案")):
                    eth_blk["status"] = "pending"
        raw_risks = item.get("risks_fallbacks") or item.get("risks") or []
        risks_list = [r if isinstance(r, dict) else {"risk": str(r)} for r in raw_risks] if isinstance(raw_risks, list) else []

        return CandidatePlan(
            version_id=vid,
            title=title,
            parameters=dict(item.get("parameters") or item.get("params") or {}),
            stage_hours=stage_hours,
            declared_total_hours=item.get("declared_total_hours") or item.get("total_hours") or item.get("estimated_hours"),
            sample_count=item.get("sample_count") or item.get("samples") or item.get("n_samples"),
            group_count=item.get("group_count") or item.get("groups"),
            replicates=item.get("replicates") or item.get("technical_replicates"),
            cost_items=cost_items,
            declared_total_cost=item.get("declared_total_cost") or item.get("total_cost") or item.get("estimated_cost"),
            required_resources=req_list,
            equipment_status=eq_status,
            controls=controls_blk,
            statistics_plan=dict(item.get("statistics_plan") or item.get("statistics") or {}),
            ethics_safety=eth_blk,
            risks_fallbacks=risks_list,
            raw_text=str(item.get("description") or item.get("notes") or ""),
            locator=locator,
            quote=f'"version_id": "{vid}"',
        )

    def _parse_markdown_plans(self, docs: list[SourceDocument]) -> list[CandidatePlan]:
        plans: list[CandidatePlan] = []
        for doc in docs:
            if doc.kind not in {"md", "markdown", "txt"} or not doc.readable:
                continue
            current_id: str | None = None
            current_title = ""
            current_loc = ""
            current_quote = ""
            buf: list[str] = []
            for sl in doc.lines:
                m = PLAN_HEADING_PATTERN.match(sl.text.strip())
                if m:
                    if current_id is not None:
                        text_blk = "\n".join(buf)
                        plans.append(
                            CandidatePlan(
                                version_id=current_id,
                                title=current_title or current_id,
                                stage_hours=self._infer_stage_hours_from_text(text_blk),
                                raw_text=text_blk[:3000],
                                locator=current_loc,
                                quote=current_quote,
                            )
                        )
                    current_id = m.group(1).strip().replace(" ", "_")
                    current_title = m.group(2).strip() or current_id
                    current_loc = sl.locator
                    current_quote = sl.text.strip()[:200]
                    buf = [sl.text]
                elif current_id is not None:
                    buf.append(sl.text)
            if current_id is not None:
                text_blk = "\n".join(buf)
                plans.append(
                    CandidatePlan(
                        version_id=current_id,
                        title=current_title or current_id,
                        stage_hours=self._infer_stage_hours_from_text(text_blk),
                        raw_text=text_blk[:3000],
                        locator=current_loc,
                        quote=current_quote,
                    )
                )
        return plans

    @staticmethod
    def _infer_stage_hours_from_text(text: str) -> dict[str, float]:
        stage_totals: dict[str, float] = {}
        stage_keywords = (
            ("setup", ("准备", "预热", "开机", "校准", "平衡", "装样", "配液", "setup", "warmup", "prime", "calibrat")),
            ("teardown", ("冷却", "降温", "清洗", "冲洗", "拆机", "复位", "cip", "灭菌", "cooldown", "cleanup", "teardown", "wash")),
            ("qc_turnaround", ("质控", "复核", "周转", "交接", "空白校验", "qc", "turnaround", "handover", "verify")),
            ("active", ("运行", "过滤", "反应", "保温", "孵育", "采集", "扫描", "测量", "dwell", "run", "incubat", "acquisit")),
        )
        skip_words = ("上限", "时间窗", "总时长", "总工时", "ceiling", "limit", "budget", "window", "max")
        for line in text.splitlines():
            low = line.lower()
            if any(sw in low for sw in skip_words):
                continue
            for m in STAGE_HOUR_PATTERN.finditer(line):
                lbl = m.group("label").lower()
                num = float(m.group("num"))
                unit = m.group("unit").lower()
                hrs = num / 60.0 if unit in {"min", "mins", "分钟"} else (num * 24.0 if unit in {"d", "days", "天"} else num)
                matched_stage = "active"
                for stage_name, kws in stage_keywords:
                    if any(kw in lbl for kw in kws):
                        matched_stage = stage_name
                        break
                stage_totals[matched_stage] = round(stage_totals.get(matched_stage, 0.0) + hrs, 4)
        return stage_totals


def write_numbered_source_dump(bundle: ParsedBundle, work_dir: Path) -> Path:
    work_dir.mkdir(parents=True, exist_ok=True)
    out_path = work_dir / "source_lines.txt"
    buf: list[str] = []
    for doc in bundle.documents:
        buf.append(f"=== FILE: {doc.rel_path} (kind={doc.kind}, readable={doc.readable}) ===")
        if not doc.readable:
            buf.append(f"[UNREADABLE: {doc.note}]")
            continue
        for sl in doc.lines[:1200]:
            buf.append(f"{sl.locator} | {sl.text}")
    out_path.write_text("\n".join(buf) + "\n", encoding="utf-8")
    return out_path
