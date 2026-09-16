from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, HttpUrl

from careeros.db.models import JobStatus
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
