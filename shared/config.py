"""
Application configuration.

Shareable defaults live here (safe to commit to Git).
Secrets and private values (such as GROQ_API_KEY, GOOGLE_EMAIL, GOOGLE_PASSWORD)
are loaded from the local `.env` file and must NEVER be hardcoded here.
"""

from dataclasses import dataclass, field
import os
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(env_path: Path) -> None:
    """Load key=value pairs from `.env` into `os.environ` without overwriting existing vars."""
    if not env_path.is_file():
        return
    try:
        from dotenv import load_dotenv
        load_dotenv(dotenv_path=env_path, override=False)
        return
    except ImportError:
        pass

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


_load_dotenv(_PROJECT_ROOT / ".env")


@dataclass
class BotConfig:
    """Browser bot settings (defaults are safe to share; credentials come from .env)."""

    name: str = os.getenv("BOT_NAME", "Meeting Bot")
    google_email: str = os.getenv("GOOGLE_EMAIL", "")
    google_password: str = os.getenv("GOOGLE_PASSWORD", "")
    headless: bool = os.getenv("HEADLESS", "false").lower() in ("1", "true", "yes")
    chrome_profile_dir: str = os.getenv("CHROME_PROFILE_DIR", ".browser_profile")
    browser: str = os.getenv("BROWSER", "auto")
    alone_timeout_seconds: float = float(os.getenv("ALONE_TIMEOUT_SECONDS", "20.0"))


@dataclass
class GroqConfig:
    """Groq API settings (API key is read from .env)."""

    api_key: str = os.getenv("GROQ_API_KEY", "").strip()
    whisper_model: str = os.getenv("GROQ_WHISPER_MODEL", "whisper-large-v3-turbo")
    summary_model: str = os.getenv("GROQ_SUMMARY_MODEL", "qwen/qwen3.8-27b")
    language: str = os.getenv("GROQ_LANGUAGE", "").strip()


@dataclass
class OutputConfig:
    """Output & recording settings."""

    dir: str = os.getenv("OUTPUT_DIR", "output")
    max_chunk_mb: float = float(os.getenv("MAX_AUDIO_CHUNK_MB", "20.0"))


@dataclass
class DatabaseConfig:
    """PostgreSQL + pgvector settings (credentials come from .env)."""

    url: str = os.getenv("DATABASE_URL", "").strip()
    pool_size: int = int(os.getenv("DB_POOL_SIZE", "5"))
    max_overflow: int = int(os.getenv("DB_MAX_OVERFLOW", "10"))
    echo: bool = os.getenv("DB_ECHO", "false").lower() in ("1", "true", "yes")


@dataclass
class EmbeddingConfig:
    """Vector embedding settings (dimension is used by pgvector migrations)."""

    dimension: int = int(os.getenv("EMBEDDING_DIMENSION", "1536"))


@dataclass
class Config:
    """Top-level settings object."""

    groq_api_key: str = os.getenv("GROQ_API_KEY", "").strip()
    bot: BotConfig = field(default_factory=BotConfig)
    groq: GroqConfig = field(default_factory=GroqConfig)
    output: OutputConfig = field(default_factory=OutputConfig)
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)


config = Config()
