from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field


ProviderName = Literal["ollama", "openai", "xai", "lemonade", "custom"]


def default_data_dir() -> Path:
    override = os.environ.get("BUTLER_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".butler").resolve()


class LLMConfig(BaseModel):
    provider: ProviderName = "lemonade"
    base_url: str = "http://127.0.0.1:13305/api/v1"
    api_key: str = "lemonade"
    model: str = "Meta-Llama-3.1-8B-Instruct-NPU"
    timeout_s: float = 180.0
    max_tool_rounds: int = 8


class ProactiveConfig(BaseModel):
    enabled: bool = True
    interval_seconds: int = 60
    desktop_notifications: bool = True
    lead_minutes: int = 0
    timezone: str = ""
    quiet_hours_start: str = "22:00"
    quiet_hours_end: str = "07:00"
    brief_hour: int = 8
    brief_minute: int = 0
    overdue_repeat_hours: float = 4.0


class MemoryConfig(BaseModel):
    enabled: bool = True
    user_id: str = "default"
    # Relative to data_dir unless absolute
    vault_dir: str = "memory"


class ResearchConfig(BaseModel):
    enabled: bool = True
    max_results: int = 5


class BillingConfig(BaseModel):
    """UI credit display. Live xAI prepaid needs management key + team id."""

    enabled: bool = True
    # Seed shown until live fetch or manual POST /api/billing
    seed_balance_usd: float | None = 9.60
    management_key: str = ""
    team_id: str = ""


class ButlerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8787
    data_dir: Path = Field(default_factory=default_data_dir)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    proactive: ProactiveConfig = Field(default_factory=ProactiveConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    research: ResearchConfig = Field(default_factory=ResearchConfig)
    billing: BillingConfig = Field(default_factory=BillingConfig)
    session_id: str = "default"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "tasks_lancedb"

    @property
    def tasks_uri(self) -> Path:
        return self.data_dir / "tasks_lancedb"

    @property
    def config_path(self) -> Path:
        return self.data_dir / "config.toml"

    @property
    def transcript_path(self) -> Path:
        return self.data_dir / "session.json"

    @property
    def memory_vault_path(self) -> Path:
        vault = Path(self.memory.vault_dir)
        if vault.is_absolute():
            return vault
        return self.data_dir / vault

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _load_dotenv_files() -> None:
    """Load KEY=VALUE pairs from nearby .env files without overriding real env."""
    # Project root is parents[2] for src/butler/config.py
    project_root = Path(__file__).resolve().parents[2]
    candidates = [
        Path.cwd() / ".env",
        project_root / ".env",
        project_root.parent / "grok-master" / ".env",  # optional sibling fallback
        default_data_dir().parent / ".env",
    ]
    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved in seen or not resolved.is_file():
            continue
        seen.add(resolved)
        try:
            for raw_line in resolved.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip().strip("'").strip('"')
                if key and key not in os.environ:
                    os.environ[key] = value
        except OSError:
            continue


def _env_overlays() -> dict[str, Any]:
    _load_dotenv_files()
    overlay: dict[str, Any] = {}
    if os.environ.get("BUTLER_HOST"):
        overlay["host"] = os.environ["BUTLER_HOST"].strip()
    if os.environ.get("BUTLER_PORT"):
        overlay["port"] = int(os.environ["BUTLER_PORT"])
    if os.environ.get("BUTLER_HOME"):
        overlay["data_dir"] = os.environ["BUTLER_HOME"].strip()

    llm: dict[str, Any] = {}
    if os.environ.get("BUTLER_LLM_PROVIDER"):
        llm["provider"] = os.environ["BUTLER_LLM_PROVIDER"].strip()
    if os.environ.get("BUTLER_LLM_BASE_URL"):
        llm["base_url"] = os.environ["BUTLER_LLM_BASE_URL"].strip()
    if os.environ.get("BUTLER_LLM_API_KEY"):
        llm["api_key"] = os.environ["BUTLER_LLM_API_KEY"].strip()
    elif os.environ.get("OPENAI_API_KEY"):
        llm["api_key"] = os.environ["OPENAI_API_KEY"].strip()
    elif os.environ.get("GROK_API_KEY") or os.environ.get("XAI_API_KEY"):
        llm["api_key"] = (
            os.environ.get("GROK_API_KEY") or os.environ.get("XAI_API_KEY") or ""
        ).strip()
        llm.setdefault("provider", "xai")
        llm.setdefault("base_url", "https://api.x.ai/v1")
    if os.environ.get("BUTLER_LLM_MODEL"):
        llm["model"] = os.environ["BUTLER_LLM_MODEL"].strip()
    if llm:
        overlay["llm"] = llm

    billing: dict[str, Any] = {}
    if os.environ.get("XAI_MANAGEMENT_KEY"):
        billing["management_key"] = os.environ["XAI_MANAGEMENT_KEY"].strip()
    if os.environ.get("XAI_TEAM_ID"):
        billing["team_id"] = os.environ["XAI_TEAM_ID"].strip()
    if billing:
        overlay["billing"] = billing
    return overlay


def provider_defaults(provider: ProviderName) -> dict[str, Any]:
    if provider == "lemonade":
        return {
            "base_url": "http://127.0.0.1:13305/api/v1",
            "api_key": "lemonade",
            "model": "Meta-Llama-3.1-8B-Instruct-NPU",
            "timeout_s": 180.0,
        }
    if provider == "ollama":
        return {
            "base_url": "http://127.0.0.1:11434/v1",
            "api_key": "ollama",
            "model": "qwen2.5:14b",
        }
    if provider == "xai":
        return {
            "base_url": "https://api.x.ai/v1",
            "api_key": "",
            "model": "grok-4-1-fast",
        }
    if provider == "openai":
        return {
            "base_url": "https://api.openai.com/v1",
            "api_key": "",
            "model": "gpt-4o-mini",
        }
    return {}


def load_config(explicit_path: Path | None = None) -> ButlerConfig:
    data_dir = default_data_dir()
    path = explicit_path or Path(
        os.environ.get("BUTLER_CONFIG", str(data_dir / "config.toml"))
    ).expanduser()

    raw: dict[str, Any] = {}
    if path.is_file():
        with path.open("rb") as f:
            raw = tomllib.load(f) or {}

    if "data_dir" not in raw:
        raw["data_dir"] = str(data_dir)

    raw = _deep_merge(raw, _env_overlays())

    provider = (raw.get("llm") or {}).get("provider", "ollama")
    defaults = provider_defaults(provider)  # type: ignore[arg-type]
    llm_section = _deep_merge({"provider": provider, **defaults}, raw.get("llm") or {})
    raw["llm"] = llm_section

    cfg = ButlerConfig.model_validate(raw)
    cfg.ensure_dirs()
    return cfg


DEFAULT_CONFIG_TOML = """# Butler configuration
# Copy to ~/.butler/config.toml (created on first run if missing)

host = "127.0.0.1"
port = 8787
# data_dir = "~/.butler"
session_id = "default"

[llm]
# provider: lemonade | ollama | openai | xai | custom
provider = "lemonade"
base_url = "http://127.0.0.1:13305/api/v1"
api_key = "lemonade"
model = "Meta-Llama-3.1-8B-Instruct-NPU"
timeout_s = 180
max_tool_rounds = 8

[proactive]
enabled = true
interval_seconds = 60
desktop_notifications = true
lead_minutes = 0
timezone = ""
quiet_hours_start = "22:00"
quiet_hours_end = "07:00"
brief_hour = 8
brief_minute = 0
overdue_repeat_hours = 4

[memory]
enabled = true
user_id = "default"
vault_dir = "memory"

[research]
enabled = true
max_results = 5
"""


def ensure_default_config_file(cfg: ButlerConfig) -> None:
    cfg.ensure_dirs()
    if not cfg.config_path.exists():
        cfg.config_path.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
