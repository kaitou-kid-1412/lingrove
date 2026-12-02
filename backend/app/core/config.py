from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# config.py lives at backend/app/core/config.py -> backend/ is three levels up.
BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
REPO_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    """Runtime configuration, loaded from environment variables and `backend/.env`."""

    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "Lingrove"
    env: str = "local"
    debug: bool = True
    host: str = "0.0.0.0"
    port: int = 8000

    # Database
    db_url: str = "sqlite+aiosqlite:///./data/dev.db"

    # LLM
    llm_provider: str = "mock"  # mock | openai
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_temperature: float = 0.1
    llm_max_concurrency: int = 5
    llm_timeout_seconds: int = 120

    # Secrets
    secret_key: str = "CHANGE_ME"

    # Storage
    data_dir: Path = Path("../data")

    # Agent guardrails
    agent_max_steps: int = 40
    agent_max_tokens: int = 400_000
    agent_max_cost_usd: float = 5.0
    context_max_tokens: int = 60_000
    context_recent_rounds: int = 4
    artifact_inline_token_limit: int = 2000

    @property
    def resolved_data_dir(self) -> Path:
        path = Path(self.data_dir)
        if not path.is_absolute():
            path = (BACKEND_DIR / path).resolve()
        return path

    @property
    def workspace_root(self) -> Path:
        return self.resolved_data_dir / "workspaces"

    @property
    def artifact_root(self) -> Path:
        return self.resolved_data_dir / "artifacts"

    @property
    def skills_dir(self) -> Path:
        return BACKEND_DIR / "skills"

    @property
    def fixtures_dir(self) -> Path:
        return REPO_DIR / "fixtures"

    @property
    def is_mock_llm(self) -> bool:
        return self.llm_provider.lower() == "mock"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
