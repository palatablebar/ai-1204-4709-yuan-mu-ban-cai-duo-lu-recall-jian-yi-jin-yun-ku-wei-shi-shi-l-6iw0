"""Domain parser for timber Latin/colloquial species names and physical dimension units."""

from __future__ import annotations

import re
from typing import Iterable

from timber_lot_recall.lumber_parser.contracts import UnitNormalizationTrace

SPECIES_LEXICON: dict[str, dict[str, object]] = {
    "Pinus radiata": {
        "aliases": ("辐射松", "新西兰辐射松", "智利辐射松", "纽松", "radiata", "pinus radiata"),
        "default_density": 490.0,
        "tokens": ("pinus", "radiata", "辐射松"),
    },
    "Picea abies": {
        "aliases": ("欧洲云杉", "云杉", "北欧白松", "芬兰白松", "德国云杉", "spruce", "picea abies"),
        "default_density": 465.0,
        "tokens": ("picea", "abies", "云杉", "白松"),
    },
    "Pinus sylvestris": {
        "aliases": ("樟子松", "欧洲赤松", "俄罗斯樟子松", "scots pine", "pinus sylvestris"),
        "default_density": 515.0,
        "tokens": ("pinus", "sylvestris", "樟子松"),
    },
    "Larix sibirica": {
        "aliases": ("落叶松", "西伯利亚落叶松", "俄罗斯落叶松", "larch", "larix sibirica"),
        "default_density": 610.0,
        "tokens": ("larix", "sibirica", "落叶松"),
    },
    "Quercus alba": {
        "aliases": ("北美白橡", "美国白橡", "白橡", "美橡", "white oak", "quercus alba"),
        "default_density": 755.0,
        "tokens": ("quercus", "alba", "白橡", "橡木"),
    },
    "Quercus robur": {
        "aliases": ("欧洲白橡", "法国白橡", "欧橡", "法橡", "quercus robur"),
        "default_density": 740.0,
        "tokens": ("quercus", "robur", "欧橡", "白橡"),
    },
    "Fraxinus americana": {
        "aliases": ("美国白蜡木", "白蜡木", "北美白蜡", "ash", "fraxinus americana"),
        "default_density": 675.0,
        "tokens": ("fraxinus", "americana", "白蜡木"),
    },
    "Picea glauca": {
        "aliases": ("加拿大spf", "spf", "白铁杉", "picea glauca"),
        "default_density": 445.0,
        "tokens": ("picea", "glauca", "spf", "云杉"),
    },
    "Entandrophragma cylindricum": {
        "aliases": ("沙比利", "喀麦隆沙比利", "sapele", "entandrophragma cylindricum"),
        "default_density": 680.0,
        "tokens": ("entandrophragma", "cylindricum", "沙比利"),
    },
}

GRADE_ORDINALS: dict[str, float] = {
    "FAS": 5.0,
    "A-K": 4.6,
    "A-1": 4.3,
    "1COM": 3.8,
    "B-1": 3.2,
    "NO2": 2.6,
    "IND": 1.8,
}

CUT_FORM_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("ROUND_LOG", ("原木", "带皮", "去皮原木", "round log", "round_log", "圆木")),
    ("SAWN_BOARD", ("板材", "锯材", "规格材", "烘干板", "齐边板", "sawn", "board")),
    ("TIMBER_BEAM", ("方料", "方木", "木方", "梁柱", "beam", "cant")),
)

FULLWIDTH_MAP = str.maketrans(
    {
        "　": " ",
        "：": ":",
        "％": "%",
        "，": ",",
        "；": ";",
        "（": "(",
        "）": ")",
        "≤": "<=",
        "≥": ">=",
        "＜": "<",
        "＞": ">",
    }
)

MOISTURE_RE = re.compile(
    r"(?:含水率|水分|mc|moisture)\s*(?:[:=]|<=|<)?\s*(\d+(?:\.\d+)?)\s*(%|％)?",
    re.IGNORECASE,
)
DIAMETER_RE = re.compile(
    r"(?:径级|直径|小头径|径|dia|diameter)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(mm|cm|m|in|inch|毫米|厘米|公分|米)?",
    re.IGNORECASE,
)
LENGTH_RE = re.compile(
    r"(?:(?:长度|材长|长)\s*[:=]?\s*)?(\d+(?:\.\d+)?)\s*(米|m|ft|英尺)\b",
    re.IGNORECASE,
)
DENSITY_RE = re.compile(
    r"(?:密度|气干密度|density)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(kg/m3|g/cm3)?",
    re.IGNORECASE,
)
VOLUME_RE = re.compile(
    r"(?:需求|材积|批量|采购|量)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(方|立方米|m3|cbm)?",
    re.IGNORECASE,
)
GRADE_RE = re.compile(r"\b(FAS|1COM|A-K|A-1|B-1|NO2|IND)\b", re.IGNORECASE)
TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-_]*|[\u4e00-\u9fff]{2,}")


def clean_query_text(raw_query: str) -> str:
    translated = raw_query.translate(FULLWIDTH_MAP)
    return re.sub(r"\s+", " ", translated).strip()


def resolve_species_candidates(cleaned_query: str) -> list[str]:
    lowered = cleaned_query.lower()
    matched: list[str] = []
    for latin, meta in SPECIES_LEXICON.items():
        aliases = meta["aliases"]
        if any(str(alias).lower() in lowered for alias in aliases):  # type: ignore[union-attr]
            matched.append(latin)
    return matched


def resolve_grade_ordinal(grade: str | None) -> float:
    if not grade:
        return 3.0
    return GRADE_ORDINALS.get(grade.strip().upper(), 3.0)


def detect_cut_form(cleaned_query: str) -> str | None:
    lowered = cleaned_query.lower()
    for cut_form, keywords in CUT_FORM_KEYWORDS:
        if any(keyword in lowered for keyword in keywords):
            return cut_form
    return None


def detect_grade(cleaned_query: str) -> str | None:
    match = GRADE_RE.search(cleaned_query)
    if match:
        return match.group(1).upper()
    if "a级" in cleaned_query.lower():
        return "A-K"
    if "一级" in cleaned_query:
        return "A-1"
    if "二级" in cleaned_query:
        return "NO2"
    return None


def extract_physical_specs(
    cleaned_query: str,
) -> tuple[dict[str, float | bool | None], list[UnitNormalizationTrace], list[str]]:
    specs: dict[str, float | bool | None] = {
        "max_moisture_pct": None,
        "target_moisture_pct": None,
        "target_diameter_cm": None,
        "target_length_m": None,
        "target_density_kg_m3": None,
        "required_volume_m3": 25.0,
        "require_kiln_dried": False,
    }
    traces: list[UnitNormalizationTrace] = []
    warnings: list[str] = []

    m_moist = MOISTURE_RE.search(cleaned_query)
    if m_moist:
        val = float(m_moist.group(1))
        unit = m_moist.group(2) or ""
        if 0.0 < val <= 1.0 and not unit:
            val *= 100.0
            note = "Converted decimal moisture ratio to percentage"
        else:
            note = "Moisture percentage parsed directly"
        clamped = min(max(val, 4.0), 80.0)
        if clamped != val:
            warnings.append(f"Clamped out-of-range moisture {val:.2f}% to {clamped:.2f}%")
        if "<=" in m_moist.group(0) or "<" in m_moist.group(0):
            specs["max_moisture_pct"] = clamped
            specs["target_moisture_pct"] = max(6.0, clamped - 2.0)
        else:
            specs["target_moisture_pct"] = clamped
        traces.append(
            UnitNormalizationTrace("moisture_pct", m_moist.group(0), clamped, "%", note)
        )

    m_dia = DIAMETER_RE.search(cleaned_query)
    if m_dia:
        raw_val = float(m_dia.group(1))
        unit = (m_dia.group(2) or "").lower()
        if unit in {"mm", "毫米"}:
            cm_val = raw_val / 10.0
            note = "mm -> cm"
        elif unit in {"m", "米"}:
            cm_val = raw_val * 100.0
            note = "m -> cm"
        elif unit in {"in", "inch"}:
            cm_val = raw_val * 2.54
            note = "inch -> cm"
        elif unit in {"cm", "厘米", "公分"}:
            cm_val = raw_val
            note = "cm canonical"
        else:
            if raw_val >= 120.0:
                cm_val = raw_val / 10.0
                note = "Inferred mm -> cm from magnitude"
                warnings.append(f"Diameter unit omitted ({raw_val}); inferred millimeters")
            elif raw_val <= 1.5:
                cm_val = raw_val * 100.0
                note = "Inferred m -> cm from magnitude"
                warnings.append(f"Diameter unit omitted ({raw_val}); inferred meters")
            else:
                cm_val = raw_val
                note = "Inferred cm"
                warnings.append(f"Diameter unit omitted ({raw_val}); inferred centimeters")
        specs["target_diameter_cm"] = round(cm_val, 3)
        traces.append(UnitNormalizationTrace("diameter_cm", m_dia.group(0), cm_val, "cm", note))

    for m_len in LENGTH_RE.finditer(cleaned_query):
        prefix_start = max(0, m_len.start() - 6)
        context = cleaned_query[prefix_start : m_len.start()]
        if any(marker in context for marker in ("径", "直径", "密度")):
            continue
        raw_val = float(m_len.group(1))
        unit = m_len.group(2).lower()
        meters = raw_val * 0.3048 if unit in {"ft", "英尺"} else raw_val
        if 1.0 <= meters <= 20.0:
            specs["target_length_m"] = round(meters, 3)
            note = "ft -> m" if unit in {"ft", "英尺"} else "m canonical"
            traces.append(UnitNormalizationTrace("length_m", m_len.group(0), meters, "m", note))
            break

    m_dens = DENSITY_RE.search(cleaned_query)
    if m_dens:
        raw_val = float(m_dens.group(1))
        unit = (m_dens.group(2) or "").lower()
        if unit == "g/cm3" or raw_val < 3.0:
            kg_val = raw_val * 1000.0
            note = "g/cm3 -> kg/m3"
        else:
            kg_val = raw_val
            note = "kg/m3 canonical"
        specs["target_density_kg_m3"] = round(kg_val, 2)
        traces.append(
            UnitNormalizationTrace("density_kg_m3", m_dens.group(0), kg_val, "kg/m3", note)
        )

    m_vol = VOLUME_RE.search(cleaned_query)
    if m_vol:
        raw_vol = float(m_vol.group(1))
        if raw_vol <= 0.0:
            warnings.append("Non-positive requested volume reset to default 25.0 m3")
            vol = 25.0
        elif raw_vol > 5000.0:
            warnings.append(f"Extreme requested volume {raw_vol:.1f} m3 flagged for capacity guard")
            vol = raw_vol
        else:
            vol = raw_vol
        specs["required_volume_m3"] = vol
        traces.append(
            UnitNormalizationTrace("required_volume_m3", m_vol.group(0), vol, "m3", "volume parsed")
        )

    lowered = cleaned_query.lower()
    if any(tag in lowered for tag in ("烘干", "窑干", "kd", "kiln")):
        specs["require_kiln_dried"] = True

    return specs, traces, warnings


def build_lexical_tokens(cleaned_query: str, species_candidates: Iterable[str]) -> tuple[str, ...]:
    tokens: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        norm = tok.strip().lower()
        if norm and norm not in seen:
            seen.add(norm)
            tokens.append(norm)

    for raw_tok in TOKEN_RE.findall(cleaned_query):
        _add(raw_tok)
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", raw_tok):
            for size in (2, 3):
                for idx in range(0, len(raw_tok) - size + 1):
                    _add(raw_tok[idx : idx + size])

    for latin in species_candidates:
        meta = SPECIES_LEXICON.get(latin, {})
        for tok in meta.get("tokens", ()):  # type: ignore[union-attr]
            _add(str(tok))
    return tuple(tokens)
