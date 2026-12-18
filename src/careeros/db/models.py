from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from careeros.db.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin, utc_now
from careeros.models.job import RoleFamily, SalaryInterval, SeniorityLevel, WorkMode
from careeros.models.skill import RequirementLevel, SkillCategory


class JobStatus(StrEnum):
    ACTIVE = "active"
    CLOSED = "closed"
    UNKNOWN = "unknown"


class IngestionRunStatus(StrEnum):
    STARTED = "started"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"


enum_options = {"native_enum": False, "values_callable": lambda enum: [item.value for item in enum]}
json_type = JSON().with_variant(JSONB(), "postgresql")


class Company(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "companies"

    name: Mapped[str] = mapped_column(String(255))
    normalized_name: Mapped[str] = mapped_column(String(255), unique=True)
    website_url: Mapped[str | None] = mapped_column(String(2048))
    jobs: Mapped[list[Job]] = relationship(back_populates="company")


class JobSource(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "job_sources"
    __table_args__ = (UniqueConstraint("source_type", "source_key", name="uq_job_source_type_key"),)

    source_type: Mapped[str] = mapped_column(String(50))
    source_key: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(255))
    base_url: Mapped[str | None] = mapped_column(String(2048))
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_etag: Mapped[str | None] = mapped_column(String(255), default=None)
    last_modified_header: Mapped[str | None] = mapped_column(String(255), default=None)
    jobs: Mapped[list[Job]] = relationship(back_populates="source")
    ingestion_runs: Mapped[list[IngestionRun]] = relationship(back_populates="source")


class Job(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("source_id", "external_id", name="uq_job_source_external_id"),
        Index("ix_jobs_status_published_at", "status", "published_at"),
        Index("ix_jobs_salary_currency_interval", "salary_currency", "salary_interval"),
    )

    source_id: Mapped[UUID] = mapped_column(ForeignKey("job_sources.id"), index=True)
    company_id: Mapped[UUID] = mapped_column(ForeignKey("companies.id"), index=True)
    external_id: Mapped[str] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(500))
    location_text: Mapped[str | None] = mapped_column(String(500))
    description_html: Mapped[str | None] = mapped_column(Text)
    description_text: Mapped[str] = mapped_column(Text)
    application_url: Mapped[str] = mapped_column(String(2048))
    status: Mapped[JobStatus] = mapped_column(Enum(JobStatus, name="job_status", **enum_options))
    work_mode: Mapped[WorkMode] = mapped_column(
        Enum(WorkMode, name="work_mode", **enum_options),
        default=WorkMode.UNKNOWN,
        index=True,
    )
    seniority: Mapped[SeniorityLevel] = mapped_column(
        Enum(SeniorityLevel, name="seniority_level", **enum_options),
        default=SeniorityLevel.UNKNOWN,
        index=True,
    )
    role_family: Mapped[RoleFamily] = mapped_column(
        Enum(RoleFamily, name="role_family", **enum_options),
        default=RoleFamily.OTHER,
        index=True,
    )
    salary_min: Mapped[int | None] = mapped_column(Integer)
    salary_max: Mapped[int | None] = mapped_column(Integer)
    salary_currency: Mapped[str | None] = mapped_column(String(10))
    salary_interval: Mapped[SalaryInterval] = mapped_column(
        Enum(SalaryInterval, name="salary_interval", **enum_options),
        default=SalaryInterval.UNKNOWN,
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    content_hash: Mapped[str] = mapped_column(String(64))
    canonical_fingerprint: Mapped[str | None] = mapped_column(String(64), index=True, default=None)
    skills_extracted_from_hash: Mapped[str | None] = mapped_column(String(64))
    skills_extractor_version: Mapped[str | None] = mapped_column(String(100))

    source: Mapped[JobSource] = relationship(back_populates="jobs")
    company: Mapped[Company] = relationship(back_populates="jobs")
    raw_payloads: Mapped[list[RawJobPayload]] = relationship(back_populates="job")
    skill_links: Mapped[list[JobSkill]] = relationship(back_populates="job")


class Skill(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "skills"

    slug: Mapped[str] = mapped_column(String(100), unique=True)
    name: Mapped[str] = mapped_column(String(150), unique=True)
    category: Mapped[SkillCategory] = mapped_column(
        Enum(SkillCategory, name="skill_category", **enum_options)
    )
    description: Mapped[str | None] = mapped_column(Text)
    ontology_version: Mapped[str] = mapped_column(String(32))
    aliases: Mapped[list[SkillAlias]] = relationship(back_populates="skill")
    job_links: Mapped[list[JobSkill]] = relationship(back_populates="skill")


class SkillAlias(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "skill_aliases"

    skill_id: Mapped[UUID] = mapped_column(ForeignKey("skills.id", ondelete="CASCADE"), index=True)
    alias: Mapped[str] = mapped_column(String(150))
    normalized_alias: Mapped[str] = mapped_column(String(150), unique=True)
    skill: Mapped[Skill] = relationship(back_populates="aliases")


class IngestionRun(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "ingestion_runs"

    source_id: Mapped[UUID] = mapped_column(ForeignKey("job_sources.id"))
    status: Mapped[IngestionRunStatus] = mapped_column(
        Enum(IngestionRunStatus, name="ingestion_run_status", **enum_options)
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    jobs_seen: Mapped[int] = mapped_column(Integer, default=0)
    jobs_created: Mapped[int] = mapped_column(Integer, default=0)
    jobs_updated: Mapped[int] = mapped_column(Integer, default=0)
    jobs_unchanged: Mapped[int] = mapped_column(Integer, default=0)
    jobs_closed: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)
    source: Mapped[JobSource] = relationship(back_populates="ingestion_runs")
    raw_payloads: Mapped[list[RawJobPayload]] = relationship(back_populates="ingestion_run")


class RawJobPayload(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "raw_job_payloads"
    __table_args__ = (UniqueConstraint("job_id", "payload_hash", name="uq_raw_payload_job_hash"),)

    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    ingestion_run_id: Mapped[UUID] = mapped_column(ForeignKey("ingestion_runs.id"))
    payload: Mapped[dict[str, Any]] = mapped_column(json_type)
    payload_hash: Mapped[str] = mapped_column(String(64))
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    job: Mapped[Job] = relationship(back_populates="raw_payloads")
    ingestion_run: Mapped[IngestionRun] = relationship(back_populates="raw_payloads")


class JobSkill(Base):
    __tablename__ = "job_skills"
    __table_args__ = (
        CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name="job_skill_confidence",
        ),
    )

    job_id: Mapped[UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True
    )
    skill_id: Mapped[UUID] = mapped_column(
        ForeignKey("skills.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    requirement: Mapped[RequirementLevel] = mapped_column(
        Enum(RequirementLevel, name="requirement_level", **enum_options)
    )
    evidence_text: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    extraction_method: Mapped[str] = mapped_column(String(50))
    extractor_version: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    job: Mapped[Job] = relationship(back_populates="skill_links")
    skill: Mapped[Skill] = relationship(back_populates="job_links")
