from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "local"
    app_name: str = "VisaVoice"
    log_level: str = "INFO"
    database_url: str = "postgresql+asyncpg://visavoice:visavoice@127.0.0.1:5432/visavoice"
    redis_url: str = "redis://127.0.0.1:6379/0"
    cors_origins: str = "http://127.0.0.1:3000,http://localhost:3000"
    dependency_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    service_role: str = "combined"
    gcp_project_id: str = "visavoice-gcp-project"
    gcp_location: str = "asia-south1"
    firebase_project_id: str = "visavoice-gcp-project"
    firebase_admin_credentials_json: str = Field(default="", repr=False)
    admin_emails: str = ""
    user_docs_bucket: str = "visavoice-gcp-project-user-docs"
    local_user_docs_dir: str = "output/user-docs"
    session_audio_bucket: str = "visavoice-gcp-project-session-audio"
    local_recording_dir: str = "output/session-audio"
    cloud_tasks_location: str = "asia-south1"
    cloud_tasks_queue: str = "visavoice-worker"
    cloud_tasks_service_account_email: str = ""
    worker_base_url: str = ""
    worker_oidc_audience: str = ""
    case_document_max_bytes: int = Field(default=20 * 1024 * 1024, gt=0)
    case_document_max_pdf_pages: int = Field(default=50, gt=0, le=500)
    case_task_trust_cloud_run_iam: bool = False

    realtime_provider: str = "gemini"
    realtime_hard_limit_seconds: float = Field(default=480.0, gt=0, le=480)
    gemini_live_model: str = "gemini-3.1-flash-live-preview"
    gemini_live_voice: str = "Aoede"
    google_api_key: str = Field(default="", repr=False)
    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = Field(default="", repr=False)
    azure_openai_deployments: str = (
        '{"roles":{"realtime_default":"gpt-realtime-2.1",'
        '"realtime_mini":"gpt-realtime-2.1-mini",'
        '"realtime_alternate":"gpt-realtime-2",'
        '"judge_default":"gpt-5.6-sol"}}'
    )
    azure_realtime_role: str = "realtime_mini"
    azure_realtime_voice: str = "cedar"

    @field_validator("database_url")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        value = value.strip()
        if not value:
            return value
        if value.startswith("postgres://"):
            value = value.replace("postgres://", "postgresql+asyncpg://", 1)
        if value.startswith("postgresql://"):
            value = value.replace("postgresql://", "postgresql+asyncpg://", 1)
        if not value.startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must use PostgreSQL with the asyncpg driver")
        return value

    @field_validator("redis_url")
    @classmethod
    def validate_redis_url(cls, value: str) -> str:
        value = value.strip()
        if value and not value.startswith(("redis://", "rediss://")):
            raise ValueError("REDIS_URL must use the redis or rediss scheme")
        return value

    @field_validator("realtime_provider")
    @classmethod
    def validate_realtime_provider(cls, value: str) -> str:
        provider = value.strip().lower()
        if provider not in {"gemini", "azure"}:
            raise ValueError("REALTIME_PROVIDER must be gemini or azure")
        return provider

    @field_validator("azure_realtime_role")
    @classmethod
    def validate_azure_realtime_role(cls, value: str) -> str:
        role = value.strip().lower()
        if role not in {"realtime_default", "realtime_mini", "realtime_alternate"}:
            raise ValueError(
                "AZURE_REALTIME_ROLE must be realtime_default, realtime_mini, or realtime_alternate"
            )
        return role

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() in {"prod", "production"}

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
