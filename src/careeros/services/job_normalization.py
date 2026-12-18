from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from careeros.db.models import Job
from careeros.models.job import RoleFamily, SeniorityLevel, WorkMode
from careeros.services.compensation import extract_compensation
from careeros.services.deduplication import compute_canonical_fingerprint

_HYBRID_RE = re.compile(r"\bhybrid\b", re.IGNORECASE)
_HEADER_REMOTE_RE = re.compile(
    r"\b(?:remote|work from home|wfh|telecommute|distributed)\b", re.IGNORECASE
)
_DESC_REMOTE_RE = re.compile(
    r"\b(?:fully remote|100% remote|remote[- ]first|work remotely)\b", re.IGNORECASE
)
_ONSITE_RE = re.compile(r"\b(?:on[- ]?site|in[- ]?office|in[- ]?person)\b", re.IGNORECASE)

_INTERN_RE = re.compile(r"\b(?:intern|internship|co-op)\b", re.IGNORECASE)
_EXEC_MANAGER_RE = re.compile(
    r"\b(?:vp|vice president|director|head of|engineering manager|manager)\b",
    re.IGNORECASE,
)
_STAFF_PLUS_RE = re.compile(
    r"\b(?:staff|principal|distinguished|fellow|architect)\b", re.IGNORECASE
)
_LEAD_RE = re.compile(r"\b(?:tech lead|team lead|lead)\b", re.IGNORECASE)
_SENIOR_RE = re.compile(r"\b(?:senior|sr)\b", re.IGNORECASE)
_JUNIOR_RE = re.compile(
    r"\b(?:junior|jr|entry[- ]level|associate|new grad|graduate)\b", re.IGNORECASE
)
_MID_RE = re.compile(r"\b(?:mid[- ]level|mid level|intermediate|ii)\b", re.IGNORECASE)

_ROLE_PATTERNS: tuple[tuple[re.Pattern[str], RoleFamily], ...] = (
    (
        re.compile(r"\b(?:security|appsec|infosec|cybersecurity)\b", re.IGNORECASE),
        RoleFamily.SECURITY,
    ),
    (
        re.compile(
            r"\b(?:ai|ml|machine learning|llm|nlp|computer vision|deep learning|"
            r"research scientist|applied scientist)\b",
            re.IGNORECASE,
        ),
        RoleFamily.AI_ML,
    ),
    (
        re.compile(
            r"\b(?:data engineer\w*|data scientist\w*|analytics engineer\w*|"
            r"business intelligence|bi engineer\w*|data analyst\w*)\b",
            re.IGNORECASE,
        ),
        RoleFamily.DATA,
    ),
    (
        re.compile(
            r"\b(?:devops|sre|site reliability|infrastructure|platform engineer\w*|"
            r"cloud engineer\w*|release engineer\w*)\b",
            re.IGNORECASE,
        ),
        RoleFamily.DEVOPS_INFRA,
    ),
    (
        re.compile(r"\b(?:ios|android|mobile|flutter|react native)\b", re.IGNORECASE),
        RoleFamily.MOBILE,
    ),
    (re.compile(r"\bfull[- ]?stack\b", re.IGNORECASE), RoleFamily.FULLSTACK),
    (
        re.compile(
            r"\b(?:front[- ]?end|ui engineer\w*|web engineer\w*)\b", re.IGNORECASE
        ),
        RoleFamily.FRONTEND,
    ),
    (
        re.compile(
            r"\b(?:back[- ]?end|systems engineer\w*|distributed systems|api engineer\w*)\b",
            re.IGNORECASE,
        ),
        RoleFamily.BACKEND,
    ),
    (
        re.compile(
            r"\b(?:software engineer\w*|software developer\w*|product engineer\w*|"
            r"developer|engineer)\b",
            re.IGNORECASE,
        ),
        RoleFamily.SOFTWARE,
    ),
)


@dataclass(frozen=True)
class JobClassification:
    work_mode: WorkMode
    seniority: SeniorityLevel
    role_family: RoleFamily


@dataclass(frozen=True)
class JobNormalizationResult:
    jobs_scanned: int
    jobs_updated: int

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def classify_work_mode(
    title: str,
    location_text: str | None,
    description_text: str,
    raw_payload: dict[str, Any] | None = None,
) -> WorkMode:
    if raw_payload:
        workplace_type = raw_payload.get("workplaceType")
        if isinstance(workplace_type, str):
            folded = workplace_type.strip().casefold().replace("-", "").replace("_", "")
            if folded == "hybrid":
                return WorkMode.HYBRID
            if folded == "remote":
                return WorkMode.REMOTE
            if folded == "onsite":
                return WorkMode.ONSITE
        if raw_payload.get("isRemote") is True:
            return WorkMode.REMOTE

    header = f"{title} {location_text or ''}"
    if _HYBRID_RE.search(header):
        return WorkMode.HYBRID
    if _HEADER_REMOTE_RE.search(header):
        return WorkMode.REMOTE
    if _ONSITE_RE.search(header):
        return WorkMode.ONSITE

    if _HYBRID_RE.search(description_text):
        return WorkMode.HYBRID
    if _DESC_REMOTE_RE.search(description_text):
        return WorkMode.REMOTE
    if _ONSITE_RE.search(description_text):
        return WorkMode.ONSITE

    return WorkMode.UNKNOWN


def classify_seniority(title: str) -> SeniorityLevel:
    if _INTERN_RE.search(title):
        return SeniorityLevel.INTERN
    if _EXEC_MANAGER_RE.search(title):
        return SeniorityLevel.LEAD_MANAGER
    if _STAFF_PLUS_RE.search(title):
        return SeniorityLevel.STAFF_PLUS
    if _LEAD_RE.search(title):
        return SeniorityLevel.LEAD_MANAGER
    if _SENIOR_RE.search(title):
        return SeniorityLevel.SENIOR
    if _JUNIOR_RE.search(title):
        return SeniorityLevel.JUNIOR
    if _MID_RE.search(title):
        return SeniorityLevel.MID
    return SeniorityLevel.UNKNOWN


def classify_role_family(title: str) -> RoleFamily:
    for pattern, role_family in _ROLE_PATTERNS:
        if pattern.search(title):
            return role_family
    return RoleFamily.OTHER


def classify_job(
    *,
    title: str,
    location_text: str | None,
    description_text: str,
    raw_payload: dict[str, Any] | None = None,
) -> JobClassification:
    return JobClassification(
        work_mode=classify_work_mode(title, location_text, description_text, raw_payload),
        seniority=classify_seniority(title),
        role_family=classify_role_family(title),
    )


class JobNormalizationService:
    """Backfill normalized work_mode, seniority, and role_family on stored jobs."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def normalize_jobs(
        self, *, only_unknown: bool = False, limit: int = 1000
    ) -> JobNormalizationResult:
        if limit < 1:
            raise ValueError("limit must be at least 1")

        scanned = updated = 0
        async with self._session_factory() as session, session.begin():
            statement = (
                select(Job)
                .options(selectinload(Job.raw_payloads), selectinload(Job.company))
                .order_by(Job.last_seen_at.desc())
                .limit(limit)
            )
            if only_unknown:
                statement = statement.where(
                    or_(
                        Job.work_mode == WorkMode.UNKNOWN,
                        Job.seniority == SeniorityLevel.UNKNOWN,
                        Job.role_family == RoleFamily.OTHER,
                        Job.canonical_fingerprint.is_(None),
                    )
                )

            jobs = list(await session.scalars(statement))
            for job in jobs:
                scanned += 1
                latest_payload: dict[str, Any] | None = None
                if job.raw_payloads:
                    newest = max(job.raw_payloads, key=lambda item: item.collected_at)
                    latest_payload = newest.payload

                classification = classify_job(
                    title=job.title,
                    location_text=job.location_text,
                    description_text=job.description_text,
                    raw_payload=latest_payload,
                )
                compensation = extract_compensation(job.description_text, latest_payload)
                fingerprint = compute_canonical_fingerprint(
                    job.company.name if job.company is not None else "",
                    job.title,
                    job.location_text,
                )
                changed = False
                if (
                    not only_unknown or job.work_mode == WorkMode.UNKNOWN
                ) and job.work_mode != classification.work_mode:
                    job.work_mode = classification.work_mode
                    changed = True
                if (
                    not only_unknown or job.seniority == SeniorityLevel.UNKNOWN
                ) and job.seniority != classification.seniority:
                    job.seniority = classification.seniority
                    changed = True
                if (
                    not only_unknown or job.role_family == RoleFamily.OTHER
                ) and job.role_family != classification.role_family:
                    job.role_family = classification.role_family
                    changed = True
                if (
                    (not only_unknown or job.salary_min is None)
                    and compensation.salary_min is not None
                    and (
                        job.salary_min != compensation.salary_min
                        or job.salary_max != compensation.salary_max
                        or job.salary_currency != compensation.salary_currency
                        or job.salary_interval != compensation.salary_interval
                    )
                ):
                    job.salary_min = compensation.salary_min
                    job.salary_max = compensation.salary_max
                    job.salary_currency = compensation.salary_currency
                    job.salary_interval = compensation.salary_interval
                    changed = True
                if (
                    not only_unknown or job.canonical_fingerprint is None
                ) and job.canonical_fingerprint != fingerprint:
                    job.canonical_fingerprint = fingerprint
                    changed = True

                if changed:
                    updated += 1

        return JobNormalizationResult(jobs_scanned=scanned, jobs_updated=updated)
