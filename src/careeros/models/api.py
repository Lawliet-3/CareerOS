from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, HttpUrl, field_validator

from careeros.db.models import IngestionRunStatus, JobStatus
from careeros.models.job import RoleFamily, SalaryInterval, SeniorityLevel, WorkMode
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
    work_mode: WorkMode = WorkMode.UNKNOWN
    seniority: SeniorityLevel = SeniorityLevel.UNKNOWN
    role_family: RoleFamily = RoleFamily.OTHER
    salary_min: int | None = None
    salary_max: int | None = None
    salary_currency: str | None = None
    salary_interval: SalaryInterval = SalaryInterval.UNKNOWN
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
    last_etag: str | None = None
    last_modified_header: str | None = None


class IngestionRunResponse(BaseModel):
    id: UUID
    source_id: UUID
    source_type: str
    source_key: str
    source_display_name: str
    status: IngestionRunStatus
    started_at: datetime
    finished_at: datetime | None
    jobs_seen: int
    jobs_created: int
    jobs_updated: int
    jobs_unchanged: int
    jobs_closed: int
    error_message: str | None


class ReadinessRequest(BaseModel):
    skills: list[str] = Field(default_factory=list, max_length=100)
    query: str | None = Field(default=None, min_length=2, max_length=100)
    work_mode: WorkMode | None = None
    seniority: SeniorityLevel | None = None
    role_family: RoleFamily | None = None
    top_skills_limit: int = Field(default=15, ge=1, le=50)
    sample_jobs_limit: int = Field(default=10, ge=1, le=25)

    @field_validator("query", mode="before")
    @classmethod
    def normalize_blank_query(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value


class TextReadinessRequest(BaseModel):
    resume_text: str = Field(min_length=10, max_length=50000)
    extra_skills: list[str] = Field(default_factory=list, max_length=100)
    query: str | None = Field(default=None, min_length=2, max_length=100)
    work_mode: WorkMode | None = None
    seniority: SeniorityLevel | None = None
    role_family: RoleFamily | None = None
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
    work_mode: WorkMode = WorkMode.UNKNOWN
    seniority: SeniorityLevel = SeniorityLevel.UNKNOWN
    role_family: RoleFamily = RoleFamily.OTHER
    salary_min: int | None = None
    salary_max: int | None = None
    salary_currency: str | None = None
    salary_interval: SalaryInterval = SalaryInterval.UNKNOWN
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


class TextReadinessResponse(ReadinessResponse):
    extracted_from_text: list[CanonicalSkillRef]


class CooccurringSkillItem(BaseModel):
    slug: str
    name: str
    category: SkillCategory
    cooccurrence_count: int
    conditional_probability: float
    required_together_count: int


class SkillCooccurrenceResponse(BaseModel):
    base_skill: CanonicalSkillRef
    base_job_count: int
    related_skills: list[CooccurringSkillItem]


class TrendBucketSummary(BaseModel):
    bucket_start: date
    total_jobs: int


class SkillTrendPoint(BaseModel):
    bucket_start: date
    job_count: int
    total_jobs: int
    frequency: float


class SkillTrendSeries(BaseModel):
    slug: str
    name: str
    category: SkillCategory
    total_mentions: int
    points: list[SkillTrendPoint]


class SkillTrendsResponse(BaseModel):
    bucket: Literal["week", "month"]
    days: int
    buckets: list[TrendBucketSummary]
    series: list[SkillTrendSeries]


class SkillCompensationItem(BaseModel):
    slug: str
    name: str
    category: SkillCategory
    job_count: int
    currency: str
    interval: SalaryInterval
    median_min: int
    median_max: int
    median_midpoint: int
    p25_midpoint: int
    p75_midpoint: int


class RoleTargetFilter(BaseModel):
    query: str | None = Field(default=None, min_length=2, max_length=100)
    work_mode: WorkMode | None = None
    seniority: SeniorityLevel | None = None
    role_family: RoleFamily | None = None

    @field_validator("query", mode="before")
    @classmethod
    def normalize_blank_query(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value


class TransitionRequest(BaseModel):
    source: RoleTargetFilter
    target: RoleTargetFilter
    limit: int = Field(default=20, ge=1, le=50)


class TransitionSkillItem(BaseModel):
    slug: str
    name: str
    category: SkillCategory
    source_job_count: int
    source_frequency: float
    target_job_count: int
    target_required_count: int
    target_frequency: float
    frequency_delta: float
    sample_evidence: list[SkillEvidenceExample]


class TransitionResponse(BaseModel):
    source_job_count: int
    target_job_count: int
    overlap_score: float
    transferable_skills: list[TransitionSkillItem]
    net_new_skills: list[TransitionSkillItem]
    deemphasized_skills: list[TransitionSkillItem]


class SourceCreateRequest(BaseModel):
    source_type: Literal["greenhouse", "lever", "ashby", "smartrecruiters", "workable"]
    source_key: str = Field(min_length=1, max_length=255)
    company_name: str | None = Field(default=None, max_length=255)
    region: Literal["us", "eu"] = "us"
    is_enabled: bool = True


class SourceUpdateRequest(BaseModel):
    is_enabled: bool | None = None
    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    clear_http_cache: bool = False


class SourceSyncTriggerRequest(BaseModel):
    source_id: UUID | None = None
    use_starter: bool = False
    delay_seconds: float = Field(default=0.25, ge=0.0, le=10.0)
    extract_skills: bool = True
    extract_limit: int = Field(default=500, ge=1, le=2000)


class SourceSyncItemResponse(BaseModel):
    source_type: str
    source_key: str
    status: Literal["succeeded", "failed"]
    jobs_seen: int = 0
    jobs_created: int = 0
    jobs_updated: int = 0
    jobs_unchanged: int = 0
    jobs_closed: int = 0
    error: str | None = None


class SkillExtractionSummaryResponse(BaseModel):
    extractor_version: str
    jobs_processed: int
    mentions_written: int
    llm_escalations: int = 0
    llm_errors: int = 0


class SourceSyncTriggerResponse(BaseModel):
    sources_attempted: int
    sources_succeeded: int
    sources_failed: int
    items: list[SourceSyncItemResponse]
    skill_extraction: SkillExtractionSummaryResponse | None = None


class RoadmapRequest(BaseModel):
    skills: list[str] = Field(default_factory=list, max_length=100)
    query: str | None = Field(default=None, min_length=2, max_length=100)
    work_mode: WorkMode | None = None
    seniority: SeniorityLevel | None = None
    role_family: RoleFamily | None = None
    currency: str = Field(default="USD", min_length=3, max_length=10)
    normalize_currency: bool = True
    limit: int = Field(default=10, ge=1, le=30)

    @field_validator("query", mode="before")
    @classmethod
    def normalize_blank_query(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value


class RoadmapSkillItem(BaseModel):
    slug: str
    name: str
    category: SkillCategory
    priority_score: float
    job_count: int
    required_count: int
    demand_frequency: float
    required_ratio: float
    cooccurrence_affinity: float
    skill_median_salary: int | None
    estimated_salary_lift: int | None
    currency: str
    paired_user_skills: list[str]
    rationale: str
    sample_evidence: list[SkillEvidenceExample]


class RoadmapResponse(BaseModel):
    query: str | None
    matching_job_count: int
    extracted_job_count: int
    readiness_score: float
    required_skill_coverage: float
    currency: str
    baseline_median_salary: int | None
    matched_user_skills: list[CanonicalSkillRef]
    unrecognized_skills: list[str]
    items: list[RoadmapSkillItem]
