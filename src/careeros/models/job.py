from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator


class WorkMode(StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"


class SeniorityLevel(StrEnum):
    INTERN = "intern"
    JUNIOR = "junior"
    MID = "mid"
    SENIOR = "senior"
    STAFF_PLUS = "staff_plus"
    LEAD_MANAGER = "lead_manager"
    UNKNOWN = "unknown"


class RoleFamily(StrEnum):
    AI_ML = "ai_ml"
    DATA = "data"
    BACKEND = "backend"
    FRONTEND = "frontend"
    FULLSTACK = "fullstack"
    DEVOPS_INFRA = "devops_infra"
    SECURITY = "security"
    MOBILE = "mobile"
    SOFTWARE = "software"
    OTHER = "other"


class SalaryInterval(StrEnum):
    YEARLY = "yearly"
    MONTHLY = "monthly"
    HOURLY = "hourly"
    UNKNOWN = "unknown"


class CollectedJob(BaseModel):
    """Source-neutral job record emitted by every collector."""

    model_config = ConfigDict(frozen=True)

    source_type: str = Field(min_length=1, max_length=50)
    source_key: str = Field(min_length=1, max_length=255)
    external_id: str = Field(min_length=1, max_length=255)
    company_name: str = Field(min_length=1, max_length=255)
    title: str = Field(min_length=1, max_length=500)
    location_text: str | None = Field(default=None, max_length=500)
    description_html: str | None = None
    description_text: str = Field(min_length=1)
    application_url: HttpUrl
    published_at: datetime | None = None
    raw_payload: dict[str, Any]

    @field_validator("published_at")
    @classmethod
    def require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("published_at must include a timezone")
        return value
