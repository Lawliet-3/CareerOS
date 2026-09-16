from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="CAREEROS_", extra="ignore", case_sensitive=False
    )

    app_name: str = "CareerOS"
    environment: str = "development"
    database_url: str = "postgresql+asyncpg://careeros:careeros@localhost:5432/careeros"
    log_level: str = "INFO"
    http_timeout_seconds: float = Field(default=20.0, gt=0, le=120)


@lru_cache
def get_settings() -> Settings:
    return Settings()
