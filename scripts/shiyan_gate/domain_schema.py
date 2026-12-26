"""Domain enums, slotted dataclasses, and exact Decimal unit conversion primitives."""
from __future__ import annotations

import math
import re
import sys
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import Enum
from typing import Any

sys.dont_write_bytecode = True


class ReadinessTier(str, Enum):
    READY = "已具备"
    OUTSOURCE = "可外协"
    PROCURE = "需采购"
    ABSENT = "不具备"
    UNKNOWN = "未知"


class ItemVerdict(str, Enum):
    CONFLICT = "conflict"
    MISSING = "missing"
    PARTIAL = "partial"
    UNCERTAIN = "uncertain"
    SATISFIED = "satisfied"

    @property
    def zh_text(self) -> str:
        match self:
            case ItemVerdict.CONFLICT:
                return "冲突"
            case ItemVerdict.MISSING:
                return "缺失"
            case ItemVerdict.PARTIAL:
                return "部分满足"
            case ItemVerdict.UNCERTAIN:
                return "不确定"
            case ItemVerdict.SATISFIED:
                return "满足"

    @property
    def severity_order(self) -> int:
        order_table = {
            ItemVerdict.CONFLICT: 0,
            ItemVerdict.MISSING: 1,
            ItemVerdict.PARTIAL: 2,
            ItemVerdict.UNCERTAIN: 3,
            ItemVerdict.SATISFIED: 4,
        }
        return order_table[self]


class RiskLevel(str, Enum):
    BLOCKER = "blocker"
    MAJOR = "major"
    MINOR = "minor"
    INFO = "info"

    @property
    def zh_text(self) -> str:
        match self:
            case RiskLevel.BLOCKER:
                return "阻断"
            case RiskLevel.MAJOR:
                return "重要"
            case RiskLevel.MINOR:
                return "次要"
            case RiskLevel.INFO:
                return "提示"


class PlanRuling(str, Enum):
    FEASIBLE = "feasible"
    CONDITIONAL = "conditionally_feasible"
    INFEASIBLE = "infeasible"

    @property
    def zh_text(self) -> str:
        match self:
            case PlanRuling.FEASIBLE:
                return "可行"
            case PlanRuling.CONDITIONAL:
                return "有条件可行"
            case PlanRuling.INFEASIBLE:
                return "不可行"


READINESS_ORDER: tuple[str, ...] = tuple(t.value for t in ReadinessTier)

_NUM_PATTERN = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)")
_SPACE_PATTERN = re.compile(r"\s+")

_UNIT_MAP: dict[str, str] = {
    "℃": "c",
    "°c": "c",
    "degc": "c",
    "celsius": "c",
    "c": "c",
    "k": "k",
    "kelvin": "k",
    "°f": "f",
    "f": "f",
    "s": "s",
    "sec": "s",
    "秒": "s",
    "min": "min",
    "mins": "min",
    "分钟": "min",
    "h": "h",
    "hr": "h",
    "hrs": "h",
    "小时": "h",
    "d": "d",
    "day": "d",
    "days": "d",
    "天": "d",
    "nl": "nl",
    "µl": "ul",
    "μl": "ul",
    "ul": "ul",
    "ml": "ml",
    "l": "l",
    "ml/min": "ml/min",
    "ml·min-1": "ml/min",
    "mlmin-1": "ml/min",
    "ul/min": "ul/min",
    "µl/min": "ul/min",
    "μl/min": "ul/min",
    "ng": "ng",
    "µg": "ug",
    "μg": "ug",
    "ug": "ug",
    "mg": "mg",
    "g": "g",
    "kg": "kg",
    "pa": "pa",
    "mbar": "mbar",
    "kpa": "kpa",
    "bar": "bar",
    "mpa": "mpa",
    "psi": "psi",
    "nm": "nm",
    "µm": "um",
    "μm": "um",
    "um": "um",
    "mm": "mm",
    "cm": "cm",
    "µw": "uw",
    "μw": "uw",
    "uw": "uw",
    "mw": "mw",
    "w": "w",
    "µj": "uj",
    "μj": "uj",
    "uj": "uj",
    "mj": "mj",
    "j": "j",
    "ma/cm2": "ma/cm2",
    "ma·cm-2": "ma/cm2",
    "a/cm2": "a/cm2",
    "%": "%",
    "%rh": "%",
    "rh": "%",
    "rpm": "rpm",
}

_UNIT_RATIO_GROUPS: tuple[dict[str, Decimal], ...] = (
    {"s": Decimal("1"), "min": Decimal("60"), "h": Decimal("3600"), "d": Decimal("86400")},
    {"nl": Decimal("0.000001"), "ul": Decimal("0.001"), "ml": Decimal("1"), "l": Decimal("1000")},
    {"ul/min": Decimal("0.001"), "ml/min": Decimal("1")},
    {"ng": Decimal("0.000001"), "ug": Decimal("0.001"), "mg": Decimal("1"), "g": Decimal("1000"), "kg": Decimal("1000000")},
    {"pa": Decimal("1"), "mbar": Decimal("100"), "kpa": Decimal("1000"), "bar": Decimal("100000"), "mpa": Decimal("1000000"), "psi": Decimal("6894.757")},
    {"nm": Decimal("0.001"), "um": Decimal("1"), "mm": Decimal("1000"), "cm": Decimal("10000")},
    {"uw": Decimal("0.001"), "mw": Decimal("1"), "w": Decimal("1000")},
    {"uj": Decimal("0.001"), "mj": Decimal("1"), "j": Decimal("1000")},
    {"ma/cm2": Decimal("1"), "a/cm2": Decimal("1000")},
)

_PARAM_ALIASES: dict[str, str] = {
    "阴极表观电流密度": "current_density_ma_cm2",
    "电流密度": "current_density_ma_cm2",
    "阴极液循环流速": "electrolyte_flow_ml_min",
    "电解液流速": "electrolyte_flow_ml_min",
    "流速": "flow_rate",
    "流量": "flow_rate",
    "原位电解池控温": "cell_temp_c",
    "电解池温度": "cell_temp_c",
    "样品台温度": "chamber_temp_c",
    "腔体温度": "chamber_temp_c",
    "柱温": "column_temp",
    "色谱柱温度": "column_temp",
    "进样量": "injection_volume",
    "进样体积": "injection_volume",
    "激发激光功率": "laser_power_mw",
    "激光功率": "laser_power_mw",
    "环境腔相对湿度": "relative_humidity_pct",
    "相对湿度": "relative_humidity_pct",
}


def squish_text(raw: Any) -> str:
    return _SPACE_PATTERN.sub(" ", "" if raw is None else str(raw)).strip()


def clip_verbatim(raw: str, max_chars: int = 135) -> str:
    cleaned = (raw or "").strip()
    return cleaned if len(cleaned) <= max_chars else cleaned[:max_chars].rstrip()


def as_decimal(raw: Any) -> Decimal | None:
    match raw:
        case None | bool():
            return None
        case Decimal() as dec_val:
            return dec_val
        case int() as int_val:
            return Decimal(int_val)
        case float() as flt_val:
            return None if (math.isnan(flt_val) or math.isinf(flt_val)) else Decimal(str(flt_val))
        case _:
            text = str(raw).replace(",", "").strip()
            if (hit := _NUM_PATTERN.search(text)) is None:
                return None
            try:
                return Decimal(hit.group(0))
            except InvalidOperation:
                return None


def format_decimal(val: Decimal | None) -> str:
    if val is None:
        return "未知"
    snapped = val.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP).normalize()
    rendered = format(snapped, "f")
    return "0" if rendered in {"-0", "-0.0"} else rendered


def as_json_number(val: Decimal | None) -> int | float | None:
    if val is None:
        return None
    flt = float(val)
    return int(flt) if flt.is_integer() else round(flt, 4)


def normalize_param_token(label: str) -> str:
    stripped = (label or "").strip()
    if stripped in _PARAM_ALIASES:
        return _PARAM_ALIASES[stripped]
    slug = re.sub(r"[\s\-/（）()·]+", "_", stripped.lower()).strip("_")
    return _PARAM_ALIASES.get(slug, slug)


def canonical_unit(unit_text: str) -> str:
    compact = squish_text(unit_text).lower().replace(" ", "")
    return _UNIT_MAP.get(compact, compact)


def convert_quantity(value: Decimal, src_unit: str, dst_unit: str) -> tuple[Decimal | None, str | None]:
    su, du = canonical_unit(src_unit), canonical_unit(dst_unit)
    if not su or not du or su == du:
        return value, None
    for family in _UNIT_RATIO_GROUPS:
        if su in family and du in family:
            return (value * family[su]) / family[du], f"{su}->{du}"
    if su in {"c", "k", "f"} and du in {"c", "k", "f"}:
        match su:
            case "k":
                celsius = value - Decimal("273.15")
            case "f":
                celsius = (value - Decimal("32")) * Decimal("5") / Decimal("9")
            case _:
                celsius = value
        match du:
            case "k":
                converted = celsius + Decimal("273.15")
            case "f":
                converted = celsius * Decimal("9") / Decimal("5") + Decimal("32")
            case _:
                converted = celsius
        return converted, f"{su}->{du}"
    return None, f"unit_inconsistent:{su}!={du}"


def classify_readiness(raw_state: Any) -> ReadinessTier:
    probe = squish_text(raw_state).lower()
    if not probe:
        return ReadinessTier.UNKNOWN
    rules: tuple[tuple[ReadinessTier, tuple[str, ...]], ...] = (
        (ReadinessTier.ABSENT, ("不具备", "不可用", "无此", "停用", "损坏", "缺货停产", "unavailable", "not_available", "missing", "absent", "broken", "none")),
        (ReadinessTier.PROCURE, ("需采购", "待采购", "申购", "采购", "订购", "待购", "needs_procurement", "procurement", "purchase", "to_buy", "order")),
        (ReadinessTier.OUTSOURCE, ("可外协", "外协", "共享平台", "借用", "委外", "外送", "outsource", "outsourceable", "shared_booking", "core_facility", "external")),
        (ReadinessTier.READY, ("已具备", "在库", "自有", "可用", "就绪", "已有", "available", "in_stock", "owned", "ready", "on_site")),
    )
    for tier, markers in rules:
        if any(m in probe for m in markers):
            return tier
    return ReadinessTier.UNKNOWN


def classify_resource_kind(raw_kind: Any, item_name: str = "") -> str:
    combined = f"{raw_kind or ''} {item_name or ''}".lower()
    if any(tok in combined for tok in ("样本", "电极片", "受试", "切片", "血清", "血浆", "薄膜样本", "晶圆", "sample", "specimen", "aliquot", "coupon", "wafer", "tissue")):
        return "样本"
    if any(tok in combined for tok in ("设备", "仪器", "光谱仪", "色谱仪", "工作站", "注射泵", "阀箱", "离心机", "显微镜", "切片机", "转移台", "气路", "探头", "equipment", "instrument", "scanner", "cryostat", "spectrometer", "pump")):
        return "设备"
    if any(tok in combined for tok in ("材料", "耗材", "试剂", "池体", "棱镜", "密封圈", "气源", "色谱柱", "光学腔", "缓冲液", "material", "reagent", "consumable", "cell", "column", "kit", "buffer")):
        return "材料"
    return "其他"


@dataclass(slots=True)
class MaterialSheet:
    rel_path: str
    role_kind: str  # protocol | task | table | case_json | json
    lines: list[str] = field(default_factory=list)
    table_rows: list[list[str]] = field(default_factory=list)
    named_sheets: dict[str, list[list[str]]] = field(default_factory=dict)
    parsed_json: Any = None
    full_text: str = ""


@dataclass(slots=True)
class EvidencePin:
    pin_id: str
    locator: str
    source: str
    quote: str
    tag: str = "line"
    verified: bool = True
    note: str = ""

    def to_payload(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "id": self.pin_id,
            "locator": self.locator,
            "source": self.source,
            "quote": self.quote,
            "kind": self.tag,
            "verified": self.verified,
        }
        if self.note:
            record["note"] = self.note
        return record


@dataclass(slots=True)
class StockItem:
    name: str
    category: str
    model: str
    status: str
    quantity: Decimal | None
    unit: str
    available_hours: Decimal | None
    hourly_rate: Decimal | None
    unit_price: Decimal | None
    lead_time_days: Decimal | None
    note: str
    locator: str
    quote: str
    pin_id: str

    def to_payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "category": self.category,
            "model": self.model,
            "status": self.status,
            "quantity": as_json_number(self.quantity),
            "unit": self.unit,
            "available_hours": as_json_number(self.available_hours),
            "hourly_rate": as_json_number(self.hourly_rate),
            "unit_price": as_json_number(self.unit_price),
            "lead_time_days": as_json_number(self.lead_time_days),
            "note": self.note,
            "locator": self.locator,
            "quote": self.quote,
            "evidence_id": self.pin_id,
        }


@dataclass(slots=True)
class PricingTerms:
    currency: str = "CNY"
    budget_limit: Decimal | None = None
    schedule_limit_hours: Decimal | None = None
    max_booking_windows: int | None = None
    samples_per_window: int | None = None
    instrument_rate_per_hour: Decimal | None = None
    hours_per_sample: Decimal | None = None
    fixed_setup_hours: Decimal = Decimal("0")
    reagent_cost_per_sample: Decimal = Decimal("0")
    consumable_cost_per_sample: Decimal = Decimal("0")
    setup_fee: Decimal = Decimal("0")
    has_explicit_terms: bool = False
    disclaimer: str = ""


@dataclass(slots=True)
class DiscreteAxis:
    raw_name: str
    canonical: str
    label_zh: str
    unit: str
    min_val: Decimal | None
    max_val: Decimal | None
    step_size: Decimal | None
    hardware_floor: Decimal | None
    hardware_ceiling: Decimal | None
    material_ceiling: Decimal | None
    safety_ceiling: Decimal | None
    allowed_values: list[Decimal | str] | None
    basis: str
    locator: str
    pin_id: str


@dataclass(slots=True)
class LoadedWorkspace:
    case_id: str
    case_file: str | None
    root_dir: str
    health_state: str  # normal | missing | empty | malformed
    error_note: str | None
    case_payload: dict[str, Any]
    case_digest: str | None
    sheets: list[MaterialSheet] = field(default_factory=list)
    unreadable_paths: list[str] = field(default_factory=list)
    discovered_files: list[str] = field(default_factory=list)
    sibling_case_files: list[str] = field(default_factory=list)
