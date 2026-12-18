from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, HttpUrl, field_validator

from careeros.db.models import IngestionRunStatus, JobStatus
from careeros.models.skill import RequirementLevel, SkillCategory


class HealthResponse(BaseModel):
    status: Literal["ok"]


class JobSkillResponse(BaseModel):
    slug: str
    name: str
    requirement: RequirementLevel
    evidence_text: str | None
    confidence: float | None


class JobListItem(BaseModel):
    id: UUID
    title: str
    company_name: str
    location_text: str | None
    application_url: HttpUrl
    status: JobStatus
    published_at: datetime | None
    skills: list[JobSkillResponse]


class JobDetail(JobListItem):
    description_text: str
    first_seen_at: datetime
    last_seen_at: datetime


class SkillFrequencyResponse(BaseModel):
    slug: str
    name: str
    category: SkillCategory
    job_count: int
    active_job_count: int
    frequency: float
    required_count: int = 0
    preferred_count: int = 0
    mentioned_count: int = 0


class SkillCatalogItem(BaseModel):
    slug: str
    name: str
    category: SkillCategory
    aliases: list[str]


class SourceSummaryResponse(BaseModel):
    id: UUID
    source_type: str
    source_key: str
    display_name: str
    base_url: str | None
    is_enabled: bool
    active_job_count: int
    last_run_status: IngestionRunStatus | None
    last_run_finished_at: datetime | None


class ReadinessRequest(BaseModel):
    skills: list[str] = Field(default_factory=list, max_length=100)
    query: str | None = Field(default=None, min_length=2, max_length=100)
    top_skills_limit: int = Field(default=15, ge=1, le=50)
    sample_jobs_limit: int = Field(default=10, ge=1, le=25)

    @field_validator("query", mode="before")
    @classmethod
    def normalize_blank_query(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value


class CanonicalSkillRef(BaseModel):
    slug: str
    name: str
    category: SkillCategory


class SkillEvidenceExample(BaseModel):
    job_id: UUID
    job_title: str
    company_name: str
    application_url: HttpUrl
    requirement: RequirementLevel
    evidence_text: str | None


class SkillGapItem(BaseModel):
    slug: str
    name: str
    category: SkillCategory
    job_count: int
    required_count: int
    preferred_count: int
    mentioned_count: int
    frequency: float
    sample_evidence: list[SkillEvidenceExample]


class JobReadinessItem(BaseModel):
    id: UUID
    title: str
    company_name: str
    location_text: str | None
    application_url: HttpUrl
    published_at: datetime | None
    match_ratio: float
    matched_skills: list[JobSkillResponse]
    missing_skills: list[JobSkillResponse]


class ReadinessResponse(BaseModel):
    query: str | None
    matching_job_count: int
    extracted_job_count: int
    readiness_score: float
    required_skill_coverage: float
    matched_user_skills: list[CanonicalSkillRef]
    unrecognized_skills: list[str]
    covered_skills: list[SkillGapItem]
    missing_skills: list[SkillGapItem]
    sample_jobs: list[JobReadinessItem]
