"""Settings from the environment (and .env in development)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Settings:
    # A Feedly developer access token (feedly.com/v3/auth/dev). It expires; a rejected token
    # shows in /healthz and in every tool's error.
    feedly_token: str = field(default_factory=lambda: _env("FEEDLY_ACCESS_TOKEN"))
    feedly_api_url: str = field(default_factory=lambda: _env("FEEDLY_API_URL", "https://cloud.feedly.com/v3"))
    # Fetching an original article page (get_entry, when Feedly holds only a summary).
    fetch_timeout: float = field(default_factory=lambda: float(_env("FETCH_TIMEOUT", "15")))
    fetch_max_bytes: int = field(default_factory=lambda: int(_env("FETCH_MAX_BYTES", str(5 * 1024 * 1024))))
    # Hosts the MCP endpoint answers to (DNS rebinding protection). Empty turns the check off.
    mcp_allowed_hosts: list[str] = field(
        default_factory=lambda: [h for h in _env("MCP_ALLOWED_HOSTS").split(",") if h]
    )


def get_settings() -> Settings:
    return Settings()
