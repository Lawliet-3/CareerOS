from typing import Literal
from urllib.parse import urlparse

from careeros.ingestion.ashby import AshbyCollector
from careeros.ingestion.base import JobCollector
from careeros.ingestion.greenhouse import GreenhouseCollector
from careeros.ingestion.lever import LeverCollector
from careeros.ingestion.smartrecruiters import SmartRecruitersCollector
from careeros.ingestion.workable import WorkableCollector


def build_collector(
    source_type: str,
    source_key: str,
    *,
    company_name: str | None = None,
    base_url: str | None = None,
    region: Literal["us", "eu"] | None = None,
    etag: str | None = None,
    last_modified: str | None = None,
    timeout_seconds: float = 20.0,
) -> JobCollector:
    normalized_type = source_type.strip().casefold()
    if normalized_type == "greenhouse":
        return GreenhouseCollector(
            source_key,
            company_name=company_name,
            etag=etag,
            last_modified=last_modified,
            timeout_seconds=timeout_seconds,
        )
    if normalized_type == "lever":
        resolved_region: Literal["us", "eu"] = region or (
            "eu" if base_url and "eu.lever.co" in base_url.casefold() else "us"
        )
        return LeverCollector(
            source_key,
            company_name=company_name,
            region=resolved_region,
            etag=etag,
            last_modified=last_modified,
            timeout_seconds=timeout_seconds,
        )
    if normalized_type == "ashby":
        board_name = _resolve_ashby_board_name(source_key, base_url)
        return AshbyCollector(
            board_name,
            company_name=company_name,
            etag=etag,
            last_modified=last_modified,
            timeout_seconds=timeout_seconds,
        )
    if normalized_type == "smartrecruiters":
        company_id = _resolve_path_slug(source_key, base_url)
        return SmartRecruitersCollector(
            company_id,
            company_name=company_name,
            etag=etag,
            last_modified=last_modified,
            timeout_seconds=timeout_seconds,
        )
    if normalized_type == "workable":
        account_slug = _resolve_path_slug(source_key, base_url)
        return WorkableCollector(
            account_slug,
            company_name=company_name,
            etag=etag,
            last_modified=last_modified,
            timeout_seconds=timeout_seconds,
        )
    raise ValueError(f"unsupported source_type: {source_type}")


def _resolve_ashby_board_name(source_key: str, base_url: str | None) -> str:
    return _resolve_path_slug(source_key, base_url)


def _resolve_path_slug(source_key: str, base_url: str | None) -> str:
    if base_url:
        last_segment = urlparse(base_url).path.rstrip("/").rsplit("/", 1)[-1]
        if last_segment and last_segment.casefold() == source_key.strip().casefold():
            return last_segment
    return source_key
