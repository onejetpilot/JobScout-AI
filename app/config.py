from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings
from sqlalchemy import URL, create_engine


class Settings(BaseSettings):
    postgres_password: SecretStr = SecretStr("")
    database_url: str = ""
    private_dir: Path = Path("private")
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = ""
    local_timezone: str = "Europe/Moscow"
    run_scheduler: bool = True
    hh_browser_allowed: bool = False
    hh_browser_channel: str = "chromium"


settings = Settings()
engine = create_engine(
    settings.database_url or URL.create(
        "postgresql+psycopg", "jobscout", settings.postgres_password.get_secret_value(),
        "db", database="jobscout",
    ),
    pool_pre_ping=True, hide_parameters=True,
    connect_args={"options": "-c timezone=UTC", "connect_timeout": 5},
)
