from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from careeros.models.job import SalaryInterval

_CURRENCY_SYMBOLS = {
    "$": "USD",
    "US$": "USD",
    "€": "EUR",
    "£": "GBP",
}

_RANGE_RE = re.compile(
    r"(?P<curr1>US\$|[$€£]|USD|EUR|GBP|CAD|AUD|SGD|CHF)\s*"
    r"(?P<min>\d[\d,]*(?:\.\d+)?)\s*(?P<k1>[kK])?(?![mMbB]\b|\s*(?:million|billion)\b)"
    r"\s*(?:-|–|—|\bto\b)\s*"
    r"(?P<curr2>US\$|[$€£]|USD|EUR|GBP|CAD|AUD|SGD|CHF)?\s*"
    r"(?P<max>\d[\d,]*(?:\.\d+)?)\s*(?P<k2>[kK])?(?![mMbB]\b|\s*(?:million|billion)\b)"
    r"(?P<tail>[^\n.;]{0,40})",
    re.IGNORECASE,
)
_HOURLY_TAIL_RE = re.compile(r"(?:/\s*h(?:ou)?r|\bper\s+hour\b|\bhourly\b)", re.IGNORECASE)
_MONTHLY_TAIL_RE = re.compile(r"(?:/\s*mo(?:nth)?|\bper\s+month\b|\bmonthly\b)", re.IGNORECASE)
_YEARLY_TAIL_RE = re.compile(
    r"(?:/\s*y(?:ea)?r|\bper\s+(?:year|annum)\b|\bannually\b|\byearly\b)", re.IGNORECASE
)
_FUNDING_CONTEXT_RE = re.compile(
    r"\b(?:series\s+[a-f]|valuation|funding|raised|arr|revenue|market\s+cap)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class CompensationInfo:
    salary_min: int | None = None
    salary_max: int | None = None
    salary_currency: str | None = None
    salary_interval: SalaryInterval = SalaryInterval.UNKNOWN


def extract_compensation(
    description_text: str,
    raw_payload: dict[str, Any] | None = None,
) -> CompensationInfo:
    if raw_payload:
        lever_comp = _from_lever_payload(raw_payload)
        if lever_comp is not None:
            return lever_comp
        ashby_comp = _from_ashby_payload(raw_payload)
        if ashby_comp is not None:
            return ashby_comp
        salary_desc = raw_payload.get("salaryDescription")
        if isinstance(salary_desc, str) and salary_desc.strip():
            parsed_desc = _from_text(salary_desc)
            if parsed_desc is not None:
                return parsed_desc

    parsed_text = _from_text(description_text)
    return parsed_text if parsed_text is not None else CompensationInfo()


def _from_lever_payload(raw_payload: dict[str, Any]) -> CompensationInfo | None:
    salary_range = raw_payload.get("salaryRange")
    if not isinstance(salary_range, dict):
        return None
    sal_min = _to_int(salary_range.get("min"))
    sal_max = _to_int(salary_range.get("max"))
    if sal_min is None and sal_max is None:
        return None
    low, high = _ordered_bounds(sal_min, sal_max)
    currency = _normalize_currency(salary_range.get("currency")) or "USD"
    interval = _normalize_interval(salary_range.get("interval"), low, high)
    return CompensationInfo(
        salary_min=low,
        salary_max=high,
        salary_currency=currency,
        salary_interval=interval,
    )


def _from_ashby_payload(raw_payload: dict[str, Any]) -> CompensationInfo | None:
    comp = raw_payload.get("compensation")
    if not isinstance(comp, dict):
        return None

    components: list[dict[str, Any]] = []
    summary_components = comp.get("summaryComponents")
    if isinstance(summary_components, list):
        components.extend(item for item in summary_components if isinstance(item, dict))
    tiers = comp.get("compensationTiers")
    if isinstance(tiers, list):
        for tier in tiers:
            if isinstance(tier, dict) and isinstance(tier.get("components"), list):
                components.extend(
                    item for item in tier["components"] if isinstance(item, dict)
                )

    for component in components:
        comp_type = str(component.get("compensationType") or "").casefold()
        if comp_type and comp_type != "salary":
            continue
        sal_min = _to_int(component.get("minValue"))
        sal_max = _to_int(component.get("maxValue"))
        if sal_min is None and sal_max is None:
            continue
        low, high = _ordered_bounds(sal_min, sal_max)
        currency = _normalize_currency(component.get("currencyCode")) or "USD"
        interval = _normalize_interval(component.get("interval"), low, high)
        return CompensationInfo(
            salary_min=low,
            salary_max=high,
            salary_currency=currency,
            salary_interval=interval,
        )

    tier_summary = comp.get("compensationTierSummary")
    if isinstance(tier_summary, str) and tier_summary.strip():
        return _from_text(tier_summary)
    return None


def _from_text(text: str) -> CompensationInfo | None:
    for match in _RANGE_RE.finditer(text):
        context_window = text[max(0, match.start() - 40) : min(len(text), match.end() + 40)]
        if _FUNDING_CONTEXT_RE.search(context_window):
            continue

        raw_min = float(match.group("min").replace(",", ""))
        raw_max = float(match.group("max").replace(",", ""))
        has_k1 = bool(match.group("k1"))
        has_k2 = bool(match.group("k2"))
        if has_k1:
            raw_min *= 1000
        elif has_k2 and raw_min < 1000:
            raw_min *= 1000
        if has_k2:
            raw_max *= 1000

        low, high = _ordered_bounds(round(raw_min), round(raw_max))
        if low is None or low <= 0:
            continue

        currency = _normalize_currency(match.group("curr1") or match.group("curr2")) or "USD"
        tail = match.group("tail") or ""
        if _HOURLY_TAIL_RE.search(tail):
            interval = SalaryInterval.HOURLY
        elif _MONTHLY_TAIL_RE.search(tail):
            interval = SalaryInterval.MONTHLY
        elif _YEARLY_TAIL_RE.search(tail) or (low >= 20_000 and low <= 2_000_000):
            interval = SalaryInterval.YEARLY
        else:
            interval = SalaryInterval.UNKNOWN

        if interval == SalaryInterval.UNKNOWN and low < 15:
            continue

        return CompensationInfo(
            salary_min=low,
            salary_max=high,
            salary_currency=currency,
            salary_interval=interval,
        )
    return None


def _to_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        parsed = round(value)
        return parsed if parsed > 0 else None
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        if not cleaned:
            return None
        try:
            parsed = round(float(cleaned))
        except ValueError:
            return None
        return parsed if parsed > 0 else None
    return None


def _ordered_bounds(low: int | None, high: int | None) -> tuple[int | None, int | None]:
    if low is None:
        return high, high
    if high is None:
        return low, low
    return (low, high) if low <= high else (high, low)


def _normalize_currency(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    mapped = _CURRENCY_SYMBOLS.get(cleaned.upper(), cleaned.upper())
    return mapped[:10]


def _normalize_interval(
    value: object,
    low: int | None,
    high: int | None,
) -> SalaryInterval:
    if isinstance(value, str):
        folded = value.strip().casefold()
        if any(token in folded for token in ("hour", "hr")):
            return SalaryInterval.HOURLY
        if any(token in folded for token in ("month", "mo")):
            return SalaryInterval.MONTHLY
        if any(token in folded for token in ("year", "annual", "annum", "yr")):
            return SalaryInterval.YEARLY
    ref = low if low is not None else high
    if ref is not None and ref >= 20_000:
        return SalaryInterval.YEARLY
    return SalaryInterval.UNKNOWN
