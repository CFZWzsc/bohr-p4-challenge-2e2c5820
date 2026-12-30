"""Multi-format case and scientific corpus intake with stdlib fallbacks and schema-alias normalization."""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import subprocess
import warnings
import xml.etree.ElementTree as ET
import zipfile
import zlib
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
SKIP_DIRS = frozenset({"__pycache__", ".git", ".venv", "node_modules", "venv", "site-packages"})
SKIP_OUTPUT_FILES = frozenset({"result.json", "run-review.md", "feasibility_report.md", "constraint_check.csv", "seven_axis_matrix.csv", "entry-error.log"})

SOP_CEILING_PATTERN = re.compile(
    r"(?P<param>[A-Za-z][A-Za-z0-9_\-\s]{1,28}|[\u4e00-\u9fff]{2,10})"
    r"(?:\s*[:：]?\s*)(?:不得超过|不超过|上限(?:为)?|最高(?:为)?|must\s+not\s+exceed|max(?:imum)?\s*(?:limit|ceiling)?\s*(?:is|of|=|:)?)\s*"
    r"(?P<val>-?\d+(?:\.\d+)?)\s*(?P<unit>°C|℃|K|°F|MPa|kPa|bar|mbar|Pa|psi|mL/min|uL|µL|μL|mL|L|m/s|h|hr|hours|小时|min|分钟|%|g/L|mg/mL|mJ|J|mW|W|mA/cm2)?",
    re.IGNORECASE,
)
SOP_RANGE_PATTERN = re.compile(
    r"(?P<param>[A-Za-z][A-Za-z0-9_\-\s]{1,28}|[\u4e00-\u9fff]{2,10})"
    r"(?:\s*(?:范围|允许范围|区间|range|window)?\s*[:：=]?\s*[\[\(]?)"
    r"(?P<lo>-?\d+(?:\.\d+)?)\s*(?:[-–—~至]|to)\s*(?P<hi>-?\d+(?:\.\d+)?)"
    r"\s*[\]\)]?\s*(?P<unit>°C|℃|K|°F|MPa|kPa|bar|mbar|Pa|psi|mL/min|uL|µL|μL|mL|L|m/s|h|hr|hours|小时|min|分钟|%|g/L|mg/mL|mJ|J|mW|W|mA/cm2)?",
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
    r"(?P<label>[^,，;；。\n]{2,42}?)\s*[:：=]?\s*(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>小时|h|hr|hrs|hours|分钟|min|mins|minute|minutes|天|d|day|days)\b",
    re.IGNORECASE,
)
PROTO_PARAM_LINE_RE = re.compile(
    r"^\s*[-*•]?\s*([A-Za-z\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff_()（）/\-· ]{1,30}?)\s*[:：=]\s*"
    r"(-?\d+(?:\.\d+)?)\s*([A-Za-z°℃µμ/%·\-0-9]{0,16})"
)
SAMPLE_COUNT_RE = re.compile(
    r"(?:(?:入组|纳入|采集|计划|共|每组|n\s*=)\s*)?"
    r"(\d+)\s*(?:例|名|份|个|只|片|samples?|subjects?|patients?|aliquots?)\s*"
    r"(?:受试者|患者|样本|动物|小鼠|大鼠|志愿者|电极)?",
    re.IGNORECASE,
)
REPLICATE_COUNT_RE = re.compile(r"(\d+)\s*(?:次重复|次独立平行|次平行|重复|replicates?|reps?)", re.IGNORECASE)
GROUP_COUNT_RE = re.compile(r"(\d+)\s*(?:组|个组|组别|梯度条件组|groups?|arms?)", re.IGNORECASE)
SINGLE_GROUP_RE = re.compile(r"(?:单组|single[- ]arm|one\s+group)", re.IGNORECASE)
UNMATCHED_MODEL_RE = re.compile(r"(?:型号|model)\s*[:：]\s*([A-Za-z0-9][A-Za-z0-9\-_./ ]{1,38})", re.IGNORECASE)
DECLARED_TOTAL_H_RE = re.compile(
    r"(?:总时长|总周期|总耗时|合计耗时|总工时|total\s+(?:time|duration))\s*[:：=]?\s*(\d+(?:\.\d+)?)\s*(h|hr|hrs|hours|小时|min|mins|分钟|d|days|天)",
    re.IGNORECASE,
)
WINDOW_H_RE = re.compile(
    r"(?:项目时间窗|总排期时间窗|单班预约上限|时间窗|预约上限|排期上限|shift\s+booking\s+ceiling|time\s+window|schedule\s+limit)\s*(?:上限为|为|<=|≤|:|：)?\s*(\d+(?:\.\d+)?)\s*(h|hr|hrs|hours|小时|d|days|天)",
    re.IGNORECASE,
)

PARAM_SYNONYM_MAP: dict[str, str] = {
    "柱温": "column_temp",
    "色谱柱温度": "column_temp",
    "column temperature": "column_temp",
    "column temp": "column_temp",
    "温度": "temperature",
    "temperature": "temperature",
    "流速": "flow_rate",
    "流量": "flow_rate",
    "flow rate": "flow_rate",
    "flow": "flow_rate",
    "进样量": "injection_volume",
    "进样体积": "injection_volume",
    "injection volume": "injection_volume",
    "ph": "ph",
    "ph值": "ph",
    "浓度": "concentration",
    "concentration": "concentration",
    "压力": "pressure",
    "跨膜压": "tmp_bar",
    "pressure": "pressure",
    "转速": "rpm",
    "离心转速": "rpm",
    "speed": "rpm",
    "电压": "voltage",
    "voltage": "voltage",
    "功率": "power",
    "power": "power",
    "剂量": "dose",
    "dose": "dose",
    "体积": "volume",
    "volume": "volume",
    "电流密度": "current_density_ma_cm2",
    "脉冲能量": "laser_pulse_energy",
}
PARAM_LINE_HINTS = (
    "柱温", "温度", "流速", "流量", "进样", "ph", "浓度", "压力", "跨膜压", "转速",
    "电压", "功率", "剂量", "体积", "电流", "脉冲", "temperature", "flow", "pressure",
    "concentration", "speed", "voltage", "power", "dose", "volume", "energy", "tmp",
)
EMBEDDED_PROTOCOL_KEYS = (
    "protocol", "experimental_design", "experiment", "design", "method", "methods",
    "procedure", "procedures", "steps", "protocol_text", "manuscript", "material_text",
    "content", "background", "goal", "hypothesis",
)
DOC_CLAUSE_KEYS = ("documents", "sops", "manuals", "guidelines", "standards", "approvals")
CASE_SHAPE_KEYS = (
    "case_id", "caseId", "id", "output_contract", "outputContract", "task",
    "task_instruction", "instruction", "materials", "documents", "resources",
    "candidate_plans", "parameter_domains", "finite_domains", "prospective_resource_contract",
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
class DocumentClause:
    doc_id: str
    title: str
    clause_id: str
    text: str
    locator: str


@dataclass
class ProtocolTimeStep:
    phase: str
    label: str
    hours: float
    locator: str
    quote: str


@dataclass
class UnmatchedModelMention:
    model: str
    locator: str
    quote: str
    reason: str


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
    time_steps: list[ProtocolTimeStep] = field(default_factory=list)
    declared_total_hours: Any = None
    declared_hours_locator: str = ""
    sample_count: Any = None
    group_count: Any = None
    replicates: Any = None
    sample_evidence: dict[str, str] = field(default_factory=dict)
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
    is_single_protocol_fallback: bool = False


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
    document_clauses: list[DocumentClause] = field(default_factory=list)
    custom_checklist: list[dict[str, Any]] = field(default_factory=list)
    checklist_source: str = "assets/review_catalog.json"
    unmatched_models: list[UnmatchedModelMention] = field(default_factory=list)
    case_corrupt: bool = False
    case_error_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_param_token(name: str) -> str:
    cleaned = re.sub(r"[\s_\-]+", " ", name.strip().lower().replace("（", "(").replace("）", ")")).strip()
    if cleaned in PARAM_SYNONYM_MAP:
        return PARAM_SYNONYM_MAP[cleaned]
    compact = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "_", cleaned).strip("_")
    if compact in PARAM_SYNONYM_MAP:
        return PARAM_SYNONYM_MAP[compact]
    for syn, canon in PARAM_SYNONYM_MAP.items():
        if syn in cleaned:
            return canon
    return compact or cleaned


def discover_runtime_case_targets(input_target: Path, skill_root: Path | None = None) -> list[dict[str, Any]]:
    """Discovers primary case plus any runtime sibling cases under environment/cases/*."""
    targets: list[dict[str, Any]] = []
    seen_dirs: set[str] = set()
    skill_resolved = skill_root.resolve() if skill_root else None

    def _is_inside_skill(p: Path) -> bool:
        if skill_resolved is None:
            return False
        try:
            p.resolve().relative_to(skill_resolved)
            return True
        except ValueError:
            return False

    def _register(case_dir: Path, case_file: Path | None, label: str) -> None:
        norm = os.path.normcase(str(case_dir.resolve())) if case_dir.exists() else os.path.normcase(str(case_dir))
        if norm in seen_dirs:
            return
        seen_dirs.add(norm)
        targets.append({"dir": case_dir, "case_file": case_file, "label": label})

    if input_target.is_file():
        _register(input_target.parent, input_target, input_target.parent.name or "case")
    elif input_target.is_dir():
        primary_cf = None
        for nm in ("case.json", "input.json"):
            cand = input_target / nm
            if cand.is_file():
                primary_cf = cand
                break
        if primary_cf is None:
            nested = sorted(input_target.glob("**/case.json")) + sorted(input_target.glob("**/input.json"))
            nested = [p for p in nested if not _is_inside_skill(p)]
            if nested:
                primary_cf = nested[0]
                _register(primary_cf.parent, primary_cf, primary_cf.parent.name or "case")
            else:
                _register(input_target, None, input_target.name or "case")
        else:
            _register(input_target, primary_cf, input_target.name or "case")
    else:
        _register(input_target, None, input_target.name or "missing")
        return targets

    # Scan environment/cases/<CASE>/* (both under input root and standard /input parent)
    probe_roots: list[Path] = [input_target if input_target.is_dir() else input_target.parent]
    parent_env = probe_roots[0].parent / "environment" / "cases"
    direct_env = probe_roots[0] / "environment" / "cases"
    for env_cases_dir in (direct_env, parent_env):
        if not env_cases_dir.is_dir() or _is_inside_skill(env_cases_dir):
            continue
        for child in sorted(env_cases_dir.iterdir()):
            if not child.is_dir() or child.name in SKIP_DIRS:
                continue
            cf = None
            for nm in ("input.json", "case.json"):
                cand = child / nm
                if cand.is_file():
                    cf = cand
                    break
            if cf is None:
                for cand in sorted(child.glob("*.json")):
                    if "interface-example" in cand.name.lower() or "interface_example" in cand.name.lower():
                        cf = cand
                        break
            if cf is not None:
                try:
                    loaded = json.loads(cf.read_text(encoding="utf-8-sig", errors="replace"))
                    if isinstance(loaded, dict) and any(k in loaded for k in CASE_SHAPE_KEYS):
                        _register(child, cf, child.name)
                except ValueError:
                    pass
    return targets


class MultiFormatReader:
    """Dispatches file extraction across text, CSV/TSV, JSON, YAML, PDF, DOCX, and XLSX."""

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
                        extracted.append("\t".join(cells))
        else:
            with zipfile.ZipFile(path, "r") as zf:
                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            for child in root.iter():
                if child.tag.endswith("}p"):
                    chunks = [n.text for n in child.iter() if n.tag.endswith("}t") and n.text]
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
                    hdr = ",".join(str(c).strip() for c in df.columns)
                    row_idx += 1
                    lines.append(SourceLine(file_rel=rel_path, line_no=row_idx, locator=f"{rel_path}#{sname}!row=1", text=hdr))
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
                        if ctype == "inlineStr":
                            vals.append("".join(t.text or "" for t in c_el.iter() if t.tag.endswith("}t")).strip())
                            continue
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

    @staticmethod
    def _extract_pdf_streams_stdlib(raw_bytes: bytes) -> list[str]:
        chunks: list[bytes] = [raw_bytes]
        for sm in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw_bytes, re.DOTALL):
            blob = sm.group(1)
            try:
                chunks.append(zlib.decompress(blob))
            except zlib.error:
                chunks.append(blob)
        extracted: list[str] = []
        for buf in chunks:
            if b"Tj" not in buf and b"TJ" not in buf:
                continue
            for span in re.findall(rb"\(([^()\\]{3,260})\)\s*Tj", buf):
                txt = span.decode("utf-8", errors="ignore").strip()
                if txt and sum(ch.isprintable() for ch in txt) >= len(txt) * 0.8:
                    extracted.append(txt)
        return extracted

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
            tool = shutil.which("pdftotext")
            if tool:
                try:
                    proc = subprocess.run([tool, "-layout", "-enc", "UTF-8", str(path), "-"], capture_output=True, timeout=25)
                    if proc.returncode == 0:
                        seq = 0
                        for ln in proc.stdout.decode("utf-8", errors="ignore").splitlines():
                            if ln.strip():
                                seq += 1
                                lines.append(SourceLine(file_rel=rel_path, line_no=seq, locator=f"{rel_path}#L{seq}", text=ln.strip()))
                except (OSError, subprocess.SubprocessError):
                    pass
            if not lines:
                raw_spans = self._extract_pdf_streams_stdlib(path.read_bytes())
                for seq, txt in enumerate(raw_spans, start=1):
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
    """Ingests case.json, task.md, inventory tables, SOP documents, and embedded clauses."""

    def __init__(self, pkg_root: Path | None = None) -> None:
        self.reader = MultiFormatReader()
        self.pkg_root = pkg_root or Path(__file__).resolve().parents[2]

    def ingest(self, input_target: Path) -> ParsedBundle:
        if not input_target.exists():
            return self._degraded_bundle("missing_input", str(input_target), "case_path_not_found")

        case_file, root_dir = self._locate_case_and_root(input_target)
        case_payload: dict[str, Any] = {}
        case_corrupt = False
        case_err = ""
        if case_file and case_file.is_file():
            raw_case = MultiFormatReader._decode_bytes(case_file.read_bytes()).strip()
            if raw_case:
                try:
                    loaded = json.loads(raw_case)
                    if isinstance(loaded, dict):
                        case_payload = loaded
                    else:
                        case_corrupt = True
                        case_err = "case_root_not_object"
                except ValueError:
                    case_corrupt = True
                    case_err = "case_json_parse_error"
        elif case_file is None:
            case_err = "case_file_not_found"

        documents: list[SourceDocument] = []
        unreadable: list[dict[str, str]] = []
        if case_corrupt and case_file is not None:
            unreadable.append({"file": case_file.name, "reason": case_err or "invalid_json"})

        discovered = self._discover_files(root_dir)
        for fp in discovered:
            rel = fp.relative_to(root_dir).as_posix()
            doc = self.reader.read_file(fp, rel)
            documents.append(doc)
            if not doc.readable:
                unreadable.append({"file": rel, "reason": doc.note or "unreadable"})

        embedded_doc = self._extract_embedded_protocol_doc(case_payload)
        if embedded_doc is not None:
            documents.append(embedded_doc)

        sibling_cases = self._discover_sibling_cases(root_dir, case_file)
        task_text = self._extract_task_text(case_payload, documents)
        output_contract = self._normalize_output_contract(case_payload.get("output_contract"))
        case_id = str(case_payload.get("case_id") or case_payload.get("caseId") or case_payload.get("id") or root_dir.name or "unspecified-case")

        inventory = self._extract_inventory(case_payload, documents)
        pricing_contract = self._extract_pricing_contract(case_payload, documents)
        param_domains = self._extract_parameter_domains(case_payload)
        sop_bounds, mutual_excls = self._extract_sop_fallback_constraints(documents, case_payload)
        doc_clauses = self._extract_document_clauses(case_payload)
        custom_chk, chk_src = self._extract_custom_checklist(case_payload)
        plans = self._extract_candidate_plans(case_payload, documents, inventory)
        unmatched_models = self._detect_unmatched_models(documents, inventory)

        readable_non_case = [
            d for d in documents if d.readable and d.lines and Path(d.rel_path).name.lower() not in {"case.json", "input.json"}
        ]
        has_case_substance = bool(
            plans
            or inventory
            or param_domains
            or doc_clauses
            or case_payload.get("protocol")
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
            document_clauses=doc_clauses,
            custom_checklist=custom_chk,
            checklist_source=chk_src,
            unmatched_models=unmatched_models,
            case_corrupt=case_corrupt,
            case_error_reason=case_err,
        )

    @staticmethod
    def _degraded_bundle(state: str, root_str: str, err_reason: str = "") -> ParsedBundle:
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
            unreadable_files=[{"file": root_str, "reason": err_reason or state}],
            sibling_cases=[],
            case_error_reason=err_reason or state,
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
        return (nested[0], nested[0].parent) if nested else (None, target)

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
            if p.name.lower() in SKIP_OUTPUT_FILES or p.name.startswith("."):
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
    def _extract_embedded_protocol_doc(payload: dict[str, Any]) -> SourceDocument | None:
        lines: list[SourceLine] = []
        seq = 0

        def _walk_val(val: Any, pointer: str, depth: int = 0) -> None:
            nonlocal seq
            if depth > 6:
                return
            if isinstance(val, str):
                for ln in val.splitlines():
                    txt = ln.strip()
                    if txt:
                        seq += 1
                        lines.append(SourceLine("case.json", seq, f"case.json#{pointer}", txt))
            elif isinstance(val, list):
                for i, item in enumerate(val):
                    _walk_val(item, f"{pointer}/{i}", depth + 1)
            elif isinstance(val, dict):
                for k, v in val.items():
                    _walk_val(v, f"{pointer}/{k}", depth + 1)

        for key in EMBEDDED_PROTOCOL_KEYS:
            if key in payload and payload[key] not in (None, "", [], {}):
                _walk_val(payload[key], f"/{key}")
        if not lines:
            return None
        return SourceDocument(rel_path="case.json#embedded", kind="md", readable=True, lines=lines, note="embedded_protocol")

    @staticmethod
    def _extract_task_text(payload: dict[str, Any], docs: list[SourceDocument]) -> str:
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
            out: dict[str, Any] = {}
            for item in raw:
                if isinstance(item, str) and item.strip():
                    out[item.strip()] = "required"
                elif isinstance(item, dict):
                    k = item.get("name") or item.get("key") or item.get("field")
                    if k:
                        out[str(k)] = item.get("description") or item.get("type") or "required"
            return out
        return {}

    def _extract_document_clauses(self, payload: dict[str, Any]) -> list[DocumentClause]:
        clauses: list[DocumentClause] = []
        for key in DOC_CLAUSE_KEYS:
            raw = payload.get(key)
            if raw is None:
                continue
            if isinstance(raw, str) and raw.strip():
                clauses.append(DocumentClause(key, key, "", raw.strip(), f"case.json#/{key}"))
                continue
            entries = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
            for idx, ent in enumerate(entries):
                if isinstance(ent, str) and ent.strip():
                    clauses.append(DocumentClause(key, key, "", ent.strip(), f"case.json#/{key}/{idx}"))
                    continue
                if not isinstance(ent, dict):
                    continue
                did = str(ent.get("doc_id") or ent.get("id") or ent.get("code") or key)
                title = str(ent.get("title") or ent.get("name") or key)
                sub_clauses = ent.get("clauses") or ent.get("items") or []
                if isinstance(sub_clauses, dict):
                    sub_clauses = [{"clause_id": k, "text": v if isinstance(v, str) else str(v.get("text", v))} for k, v in sub_clauses.items()]
                elif isinstance(sub_clauses, str):
                    sub_clauses = [{"text": sub_clauses}]
                for cidx, cl in enumerate(sub_clauses):
                    if isinstance(cl, str) and cl.strip():
                        clauses.append(DocumentClause(did, title, "", cl.strip(), f"case.json#/{key}/{idx}/clauses/{cidx}"))
                    elif isinstance(cl, dict):
                        txt = str(cl.get("text") or cl.get("rule") or cl.get("content") or "").strip()
                        cid = str(cl.get("clause_id") or cl.get("id") or "")
                        if txt:
                            clauses.append(DocumentClause(did, title, cid, txt, f"case.json#/{key}/{idx}/clauses/{cidx}/text"))
        return clauses

    def _extract_custom_checklist(self, payload: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
        for key in ("checklist", "checklist_items", "review_checklist", "checks"):
            raw = payload.get(key)
            if isinstance(raw, list) and raw:
                out: list[dict[str, Any]] = []
                for idx, item in enumerate(raw):
                    if isinstance(item, str) and item.strip():
                        out.append({"axis_id": f"CHK-{idx + 1:02d}", "category_zh": item.strip(), "prompt_question": item.strip(), "default_severity": "major", "evidence_basis": "案例自定义检查项"})
                    elif isinstance(item, dict):
                        cat = str(item.get("category") or item.get("category_zh") or item.get("type") or item.get("name") or f"检查项{idx + 1}")
                        qst = str(item.get("question") or item.get("prompt_question") or item.get("check") or item.get("description") or cat)
                        out.append(
                            {
                                "axis_id": str(item.get("item_id") or item.get("axis_id") or item.get("id") or f"CHK-{idx + 1:02d}"),
                                "category_zh": cat,
                                "prompt_question": qst,
                                "default_severity": str(item.get("severity") or "major").lower(),
                                "evidence_basis": str(item.get("basis") or item.get("source") or "案例检查项"),
                                "pass_condition": str(item.get("pass_condition") or ""),
                                "block_condition": str(item.get("block_condition") or ""),
                            }
                        )
                if out:
                    return out, f"case.json#/{key}"
        cat_path = self.pkg_root / "assets" / "review_catalog.json"
        if cat_path.is_file():
            try:
                cat_data = json.loads(cat_path.read_text(encoding="utf-8"))
                pts = cat_data.get("checkpoints")
                if isinstance(pts, list) and pts:
                    return pts, "assets/review_catalog.json"
            except (OSError, ValueError):
                pass
        return [], "embedded-default"

    def _extract_inventory(self, payload: dict[str, Any], docs: list[SourceDocument]) -> list[InventoryEntry]:
        entries: list[InventoryEntry] = []
        json_inv_keys = (
            ("resources", "resource"),
            ("inventory", "resource"),
            ("equipment_inventory", "equipment"),
            ("materials_inventory", "material"),
            ("facility_inventory", "resource"),
            ("equipment", "equipment"),
            ("materials", "material"),
            ("consumables", "material"),
            ("reagents", "material"),
            ("catalog", "resource"),
            ("resource_list", "resource"),
            ("stock", "resource"),
        )
        for key, def_cat in json_inv_keys:
            block = payload.get(key)
            if isinstance(block, list):
                for idx, row in enumerate(block):
                    if isinstance(row, dict):
                        entries.append(self._row_to_inventory(row, f"case.json#/{key}/{idx}", json.dumps(row, ensure_ascii=False)[:180], default_cat=def_cat))
                    elif isinstance(row, str) and row.strip():
                        entries.append(self._row_to_inventory({"name": row.strip()}, f"case.json#/{key}/{idx}", row.strip(), default_cat=def_cat))
            elif isinstance(block, dict):
                for sub_k, sub_v in block.items():
                    if isinstance(sub_v, list):
                        for idx, row in enumerate(sub_v):
                            if isinstance(row, dict):
                                entries.append(self._row_to_inventory(row, f"case.json#/{key}/{sub_k}/{idx}", json.dumps(row, ensure_ascii=False)[:180], default_cat=str(sub_k)))
                    elif isinstance(sub_v, dict):
                        merged = {"name": sub_k, **sub_v}
                        entries.append(self._row_to_inventory(merged, f"case.json#/{key}/{sub_k}", json.dumps(merged, ensure_ascii=False)[:180], default_cat=def_cat))
                    elif isinstance(sub_v, str):
                        entries.append(self._row_to_inventory({"name": sub_k, "status": sub_v}, f"case.json#/{key}/{sub_k}", f'"{sub_k}": "{sub_v}"', default_cat=def_cat))

        inv_headers = {"name", "item", "resource", "equipment", "material", "status", "名称", "设备", "材料", "状态", "item_id"}
        for d in docs:
            if d.kind not in {"csv", "tsv", "xlsx"} or not d.readable or len(d.lines) < 2:
                continue
            delim = "\t" if d.kind == "tsv" else ","
            raw_text = "\n".join(ln.text for ln in d.lines)
            reader = csv.DictReader(io.StringIO(raw_text), delimiter=delim)
            if not reader.fieldnames:
                continue
            headers_low = {h.strip().lower() for h in reader.fieldnames if h}
            if not (headers_low & inv_headers):
                continue
            for idx, row in enumerate(reader):
                rno = idx + 2
                norm_row = {str(k).strip().lower(): (str(v).strip() if v is not None else "") for k, v in row.items() if k}
                if not any(norm_row.values()):
                    continue
                src_ln = d.lines[rno - 1] if rno - 1 < len(d.lines) else SourceLine(d.rel_path, rno, f"{d.rel_path}#row={rno}", ",".join(norm_row.values()))
                raw_line = src_ln.text
                if len(raw_line) > 140:
                    cut = raw_line[:140].rfind(delim)
                    concise_q = raw_line[:cut] if cut >= 40 else raw_line[:134]
                else:
                    concise_q = raw_line
                entries.append(self._row_to_inventory(norm_row, src_ln.locator, concise_q))

        deduped: list[InventoryEntry] = []
        seen: set[tuple[str, str, str]] = set()
        for ent in entries:
            sig = (ent.name.lower(), ent.spec.lower(), ent.locator)
            if sig not in seen and ent.name != "unnamed":
                seen.add(sig)
                deduped.append(ent)
        return deduped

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
            category=self._pick(row, ("category", "type", "kind", "类别", "分类", "类型"), default=default_cat),
            raw_status=self._pick(row, ("status", "availability", "availability_status", "readiness", "state", "stock_status", "状态", "可用状态"), default="unknown"),
            quantity=self._pick(row, ("quantity", "stock", "available", "qty", "库存", "数量"), default=""),
            unit=self._pick(row, ("unit", "单位"), default=""),
            unit_cost=self._pick(row, ("unit_cost", "unit_price", "price", "单价", "费用"), default=""),
            hourly_rate=self._pick(row, ("hourly_rate", "rate_per_hour", "机时单价"), default=""),
            available_hours=self._pick(row, ("available_hours", "capacity_hours", "available_h", "max_hours", "可用机时", "可用工时", "机时上限"), default=""),
            lead_time_days=self._pick(row, ("lead_time_days", "lead_time", "delivery_days", "货期", "周期天"), default=""),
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
            "budget_limit", "budget_limit_cny", "budget_limit_usd", "max_budget", "total_budget",
            "time_window_h", "time_budget_h", "max_hours", "deadline_h", "window_hours", "schedule_window_h", "budget_hours",
            "schedule_limit_hours", "shift_booking_ceiling_hours", "max_booking_hours",
            "available_hours", "max_booking_windows", "samples_per_window", "instrument_rate_per_hour",
            "reagent_cost_per_sample", "reagent_gas_per_sample", "gas_cost_per_sample", "reagent_per_sample",
            "consumable_cost_per_sample", "consumable_per_sample", "consumables_per_sample",
            "setup_fee", "fixed_setup_fee", "alignment_fee",
            "fixed_setup_hours", "hours_per_sample", "currency",
        )
        for sk in scalar_keys:
            if sk in payload and sk not in contract:
                contract[sk] = payload[sk]

        for lk in ("budget_limit", "budget_limit_cny", "budget_limit_usd", "max_budget", "total_budget"):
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

        time_ceil_keys = ("shift_booking_ceiling_hours", "schedule_limit_hours", "time_window_h", "time_budget_h", "max_hours", "deadline_h", "window_hours", "schedule_window_h", "max_booking_hours")
        for tk in time_ceil_keys:
            if tk in payload and payload[tk] is not None:
                contract.setdefault("_ceiling_locator", f"case.json#/{tk}")
                contract.setdefault("_ceiling_quote", f'"{tk}": {payload[tk]}')
                break
        if not any(k in contract for k in time_ceil_keys):
            for doc in docs:
                if doc.kind not in {"md", "markdown", "txt", "pdf", "docx"} or not doc.readable:
                    continue
                for sl in doc.lines:
                    m = WINDOW_H_RE.search(sl.text)
                    if m:
                        val = float(m.group(1))
                        u = m.group(2).lower()
                        hrs = val * 24.0 if u in {"d", "day", "days", "天"} else val
                        contract["shift_booking_ceiling_hours"] = hrs
                        contract["_ceiling_locator"] = sl.locator
                        contract["_ceiling_quote"] = sl.text.strip()[:120]
                        break
                if "shift_booking_ceiling_hours" in contract:
                    break
        return contract

    @staticmethod
    def _substantive_domain_quote(pname: str, spec: dict[str, Any]) -> str:
        basis = str(spec.get("constraint_basis") or spec.get("basis") or "").strip()
        if basis:
            return basis[:140]
        for k in ("safety_ceiling", "hardware_ceiling", "material_ceiling", "hardware_floor", "max_val", "max", "min_val", "min"):
            if spec.get(k) is not None:
                return f'"{k}": {spec[k]}'
        return f'"{pname}"'

    @classmethod
    def _extract_parameter_domains(cls, payload: dict[str, Any]) -> dict[str, Any]:
        domains: dict[str, Any] = {}
        domain_keys = ("parameter_domains", "finite_parameter_domains", "finite_domains", "parameter_ranges", "parameter_bounds", "domains", "limits")
        for k in domain_keys:
            raw = payload.get(k)
            if isinstance(raw, dict):
                for pname, spec in raw.items():
                    if isinstance(spec, dict):
                        norm_spec = dict(spec)
                        rng = norm_spec.get("range")
                        if isinstance(rng, list) and len(rng) == 2:
                            norm_spec.setdefault("min", rng[0])
                            norm_spec.setdefault("max", rng[1])
                        domains[str(pname)] = {
                            **norm_spec,
                            "_locator": f"case.json#/{k}/{pname}",
                            "_quote": cls._substantive_domain_quote(str(pname), norm_spec),
                        }
                    elif isinstance(spec, list) and len(spec) == 2:
                        domains[str(pname)] = {
                            "min": spec[0],
                            "max": spec[1],
                            "unit": "",
                            "_locator": f"case.json#/{k}/{pname}",
                            "_quote": f'"{pname}": {json.dumps(spec)}',
                        }
            elif isinstance(raw, list):
                for idx, item in enumerate(raw):
                    if isinstance(item, dict) and (item.get("name") or item.get("param") or item.get("key") or item.get("parameter")):
                        pname = str(item.get("name") or item.get("param") or item.get("key") or item.get("parameter"))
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

    def _extract_candidate_plans(
        self, payload: dict[str, Any], docs: list[SourceDocument], inventory: list[InventoryEntry]
    ) -> list[CandidatePlan]:
        plans: list[CandidatePlan] = []
        for key in ("candidate_plans", "versioned_plans", "plans", "plan_versions", "versions", "proposals"):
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

        md_plans = self._parse_markdown_plans(docs)
        if md_plans:
            return md_plans

        # Single-protocol fallback: extract explicit parameters, samples, time steps, declared totals, and resource mentions
        proto_lines = [
            sl
            for d in docs
            if d.readable and d.kind in {"md", "markdown", "txt", "pdf", "docx"} and Path(d.rel_path).name.lower() != "task.md"
            for sl in d.lines
            if sl.text.strip()
        ]
        if proto_lines:
            joined = "\n".join(sl.text for sl in proto_lines)
            first_body = next((sl for sl in proto_lines if not sl.text.lstrip().startswith(("#", ">"))), proto_lines[0])
            extracted_params = self._parse_protocol_parameters(proto_lines)
            stage_hrs, time_steps, decl_h, decl_loc = self._extract_protocol_time_steps(proto_lines, payload)
            sc, gc, rc, s_ev = self._extract_protocol_samples(proto_lines, payload)
            mentioned_res = self._match_protocol_inventory_mentions(proto_lines, inventory)
            plans.append(
                CandidatePlan(
                    version_id="v1_primary",
                    title="主实验方案（单版本审查）",
                    parameters=extracted_params,
                    stage_hours=stage_hrs,
                    time_steps=time_steps,
                    declared_total_hours=decl_h,
                    declared_hours_locator=decl_loc,
                    sample_count=sc,
                    group_count=gc,
                    replicates=rc,
                    sample_evidence=s_ev,
                    required_resources=mentioned_res,
                    raw_text=joined[:4000],
                    locator=first_body.locator,
                    quote=first_body.text.strip()[:200],
                    is_single_protocol_fallback=True,
                )
            )
        return plans

    @staticmethod
    def _parse_protocol_parameters(proto_lines: list[SourceLine]) -> dict[str, Any]:
        params: dict[str, Any] = {}
        in_param_section = False
        skip_line_re = re.compile(
            r"时间窗|窗口|总时长|总周期|总耗时|截止|deadline|window|判读标准|判据|验收|acceptance|criteria|rsd|漂移|samples?|受试者|入组|计划|重复",
            re.IGNORECASE,
        )
        for sl in proto_lines:
            txt = sl.text.strip()
            if txt.startswith("#"):
                h_low = txt.lower()
                in_param_section = any(tok in h_low for tok in ("参数", "条件", "设置", "parameter", "condition", "setting", "operating"))
                continue
            if skip_line_re.search(txt):
                continue
            if not in_param_section and not any(hint in txt.lower() for hint in PARAM_LINE_HINTS):
                continue
            m = PROTO_PARAM_LINE_RE.match(txt)
            if not m:
                continue
            raw_name = m.group(1).strip()
            if len(raw_name) < 2:
                continue
            val_str = m.group(2).strip()
            unit_str = m.group(3).strip()
            # Skip duration-like step lines (e.g. "样品前处理: 2 h") outside explicit parameter bounds
            if unit_str.lower() in {"h", "hr", "hrs", "hour", "hours", "小时", "min", "mins", "分钟", "d", "day", "days", "天"} and not any(
                k in raw_name.lower() for k in ("时间", "time", "duration", "留存", "停留", "孵育")
            ):
                continue
            canon = normalize_param_token(raw_name)
            if canon not in params:
                params[canon] = {
                    "value": val_str,
                    "unit": unit_str,
                    "raw_name": raw_name,
                    "locator": sl.locator,
                    "quote": txt[:180],
                }
        return params

    @staticmethod
    def _extract_protocol_time_steps(
        proto_lines: list[SourceLine], payload: dict[str, Any]
    ) -> tuple[dict[str, float], list[ProtocolTimeStep], float | None, str]:
        stage_totals: dict[str, float] = {}
        steps: list[ProtocolTimeStep] = []
        declared_h: float | None = None
        declared_loc = ""

        for k in ("total_hours", "planned_hours", "duration_h", "estimated_hours"):
            if k in payload and payload[k] is not None:
                try:
                    declared_h = float(payload[k])
                    declared_loc = f"case.json#/{k}"
                    break
                except (TypeError, ValueError):
                    pass

        stage_keywords = (
            ("setup", ("准备", "前处理", "预热", "开机", "校准", "装样", "配液", "setup", "warmup", "prep", "calibrat")),
            ("teardown", ("冷却", "降温", "清洗", "冲洗", "拆机", "复位", "cip", "灭菌", "cooldown", "cleanup", "teardown", "wash")),
            ("qc_turnaround", ("质控", "复核", "周转", "交接", "空白校验", "qc", "turnaround", "handover", "verify", "review")),
            ("active", ("运行", "过滤", "反应", "保温", "孵育", "采集", "色谱", "扫描", "测量", "等待", "平衡", "dwell", "run", "incubat", "acquisit")),
        )
        skip_step_re = re.compile(
            r"总时长|总周期|总耗时|合计耗时|总工时|时间窗|窗口|上限|截止|deadline|window|ceiling|limit|"
            r"判读标准|判据|验收|漂移|acceptance|criteria|total\s+(?:time|duration)|single[- ]sample|单样机时",
            re.IGNORECASE,
        )
        for sl in proto_lines:
            txt = sl.text.strip()
            if not txt or txt.startswith("#"):
                continue
            if declared_h is None:
                dm = DECLARED_TOTAL_H_RE.search(txt)
                if dm:
                    val = float(dm.group(1))
                    u = dm.group(2).lower()
                    declared_h = round(val / 60.0 if u in {"min", "mins", "分钟"} else (val * 24.0 if u in {"d", "days", "天"} else val), 4)
                    declared_loc = sl.locator
                    continue
            if skip_step_re.search(txt):
                continue
            m = STAGE_HOUR_PATTERN.search(txt)
            if not m:
                continue
            lbl = m.group("label").strip()
            num = float(m.group("num"))
            unit = m.group("unit").lower()
            hrs = round(num / 60.0 if unit in {"min", "mins", "minute", "minutes", "分钟"} else (num * 24.0 if unit in {"d", "day", "days", "天"} else num), 4)
            low_txt = txt.lower()
            if any(w in low_txt for w in ("等待", "孵育", "过夜", "平衡", "培养", "静置", "wait", "incubat", "equilibrat")):
                phase = "等待周期"
            elif any(w in low_txt for w in ("设备", "仪器", "采集", "离心", "色谱", "hplc", "pcr", "测序", "扫描", "运行", "instrument", "run")):
                phase = "设备占用"
            else:
                phase = "人工操作"
            steps.append(ProtocolTimeStep(phase=phase, label=lbl[:40], hours=hrs, locator=sl.locator, quote=txt[:180]))

            matched_stage = "active"
            low_lbl = lbl.lower()
            for stage_name, kws in stage_keywords:
                if any(kw in low_lbl for kw in kws):
                    matched_stage = stage_name
                    break
            stage_totals[matched_stage] = round(stage_totals.get(matched_stage, 0.0) + hrs, 4)

        return stage_totals, steps, declared_h, declared_loc

    @staticmethod
    def _extract_protocol_samples(
        proto_lines: list[SourceLine], payload: dict[str, Any]
    ) -> tuple[int | None, int | None, int | None, dict[str, str]]:
        ev: dict[str, str] = {}
        req_decl = None
        for k in ("required_samples", "sample_size_required", "required_n"):
            if k in payload and payload[k] is not None:
                try:
                    req_decl = int(float(payload[k]))
                    ev["locator"] = f"case.json#/{k}"
                    ev["quote"] = f'"{k}": {payload[k]}'
                    break
                except (TypeError, ValueError):
                    pass
        if req_decl is None and isinstance(payload.get("samples"), dict):
            for k in ("required", "required_n", "needed"):
                if payload["samples"].get(k) is not None:
                    try:
                        req_decl = int(float(payload["samples"][k]))
                        ev["locator"] = f"case.json#/samples/{k}"
                        ev["quote"] = f'"{k}": {payload["samples"][k]}'
                        break
                    except (TypeError, ValueError):
                        pass

        sample_n: int | None = None
        groups: int | None = None
        replicates: int | None = None
        sample_kws = ("样本", "受试", "入组", "纳入", "采集", "电极", "sample", "subject", "patient", "n =", "n=")
        for sl in proto_lines:
            txt = sl.text.strip()
            if not txt or txt.startswith("#"):
                continue
            low = txt.lower()
            if sample_n is None and any(kw in low for kw in sample_kws):
                # Avoid picking "剩余可用样本 24 份" as the required sample count
                if any(ak in low for ak in ("剩余可用", "在库", "库存", "available", "in stock")) and not any(rk in low for rk in ("计划", "入组", "需要", "需求", "required")):
                    pass
                else:
                    m = SAMPLE_COUNT_RE.search(txt)
                    if m:
                        sample_n = int(m.group(1))
                        ev["locator"] = sl.locator
                        ev["quote"] = txt[:180]
            if replicates is None:
                mr = REPLICATE_COUNT_RE.search(txt)
                if mr:
                    replicates = int(mr.group(1))
                    ev["replicates_locator"] = sl.locator
            if groups is None:
                mg = GROUP_COUNT_RE.search(txt)
                if mg:
                    groups = int(mg.group(1))
                    ev["groups_locator"] = sl.locator
                elif SINGLE_GROUP_RE.search(txt):
                    groups = 1
                    ev["groups_locator"] = sl.locator

        if sample_n is None and req_decl is not None:
            return req_decl, 1, 1, ev
        return sample_n, groups, replicates, ev

    @staticmethod
    def _match_protocol_inventory_mentions(proto_lines: list[SourceLine], inventory: list[InventoryEntry]) -> list[str]:
        if not inventory or not proto_lines:
            return []
        blob = "\n".join(sl.text.lower() for sl in proto_lines)
        matched: list[str] = []
        for ent in inventory:
            tokens = [t.strip().lower() for t in (ent.name, ent.item_id, ent.spec) if t and len(t.strip()) >= 2 and not t.startswith(("case.json#", "inventory"))]
            if any(tok in blob for tok in tokens):
                if ent.name not in matched:
                    matched.append(ent.name)
        return matched

    @staticmethod
    def _detect_unmatched_models(docs: list[SourceDocument], inventory: list[InventoryEntry]) -> list[UnmatchedModelMention]:
        known_blob = " ".join(f"{e.name} {e.item_id} {e.spec}".lower() for e in inventory)
        unmatched: list[UnmatchedModelMention] = []
        seen: set[str] = set()
        for doc in docs:
            if doc.kind not in {"md", "markdown", "txt", "pdf", "docx"} or not doc.readable:
                continue
            for sl in doc.lines:
                for m in UNMATCHED_MODEL_RE.finditer(sl.text):
                    model = m.group(1).strip()
                    if model and model.lower() not in known_blob and model.lower() not in seen:
                        seen.add(model.lower())
                        unmatched.append(
                            UnmatchedModelMention(
                                model=model,
                                locator=sl.locator,
                                quote=sl.text.strip()[:180],
                                reason="方案点名型号未在资源台账中匹配，按未知处理（绝不默认已具备）。",
                            )
                        )
        return unmatched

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
            ("setup", ("准备", "前处理", "预热", "开机", "校准", "平衡", "装样", "配液", "setup", "warmup", "prime", "calibrat")),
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
                hrs = num / 60.0 if unit in {"min", "mins", "minute", "minutes", "分钟"} else (num * 24.0 if unit in {"d", "day", "days", "天"} else num)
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
