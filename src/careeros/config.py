import json
from functools import lru_cache
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="CAREEROS_", extra="ignore", case_sensitive=False
    )

    app_name: str = "CareerOS"
    environment: str = "development"
    database_url: str = "postgresql+asyncpg://careeros:careeros@localhost:5432/careeros"
    log_level: str = "INFO"
    log_json: bool = False
    http_timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    cors_allow_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    llm_api_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = Field(default=30.0, gt=0, le=180)
    admin_api_key: str | None = None
    rate_limit_requests: int = Field(default=0, ge=0, le=10000)
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    fx_rates_json: str | None = None

    @field_validator("cors_allow_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                parsed: object = json.loads(stripped)
                return parsed
            return [item.strip() for item in stripped.split(",") if item.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
