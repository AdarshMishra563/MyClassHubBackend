"""Settings, read from the environment or the git-ignored .env file."""

from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
MIN_PASSWORD = 10


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore", hide_input_in_errors=True)

    database_url: str
    database_url_direct: str = ""
    app_env: str = "development"

    clerk_issuer: str
    clerk_authorized_parties: str = ""

    admin_username: str = "admin"
    admin_password: str = ""
    admin_must_change: bool = True
    admin_login_file: Path = ROOT / "ADMIN_LOGIN.txt"

    cors_origins: str = ""
    # Header that a trusted proxy overwrites with the real client IP (e.g. CF-Connecting-IP). Empty = socket address.
    client_ip_header: str = ""
    max_body_bytes: int = 64 * 1024

    @property
    def production(self) -> bool:
        return self.app_env.strip().lower() == "production"

    @property
    def direct_url(self) -> str:
        return self.database_url_direct or self.database_url

    @model_validator(mode="after")
    def check(self):
        self.clerk_issuer = self.clerk_issuer.strip().rstrip("/")
        if not self.clerk_issuer.startswith("https://"):
            raise ValueError("CLERK_ISSUER must be an https URL")
        if self.production and self.admin_password and len(self.admin_password) < MIN_PASSWORD:
            raise ValueError(f"ADMIN_PASSWORD must have at least {MIN_PASSWORD} characters when APP_ENV=production")
        return self


def split(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
