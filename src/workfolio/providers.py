"""One provider/model configuration path for the app and connection checks."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from dotenv import dotenv_values

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"
DEFAULT_GEMINI_MODEL = "gemini-2.0-flash"


@dataclass(frozen=True)
class ProviderSettings:
    provider: str
    base_url: str
    model: str
    api_key: str = field(repr=False)


def read_environment(user_env: Path, project_env: Path, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Process settings override user .env, which overrides the project .env.

    Read only these explicit files. Do not search parent directories or interpolate
    credentials into other values.
    """
    values = {}
    for path in (project_env, user_env):
        if path.is_file():
            values.update({key: value for key, value in dotenv_values(path, interpolate=False).items() if value is not None})
    values.update(os.environ if environ is None else environ)
    return values


def resolve_provider(environ: Mapping[str, str] | None = None) -> ProviderSettings:
    values = os.environ if environ is None else environ
    model = values.get("LLM_MODEL", "").removeprefix("models/")
    local = values.get("LLM_URL", "")
    if local:
        return ProviderSettings("local", local.rstrip("/"), model or "local-model", values.get("LLM_API_KEY", ""))
    if values.get("GEMINI_API_KEY"):
        return ProviderSettings("gemini", GEMINI_BASE, model or DEFAULT_GEMINI_MODEL, values["GEMINI_API_KEY"])
    if values.get("OPENAI_API_KEY"):
        return ProviderSettings("openai", "https://api.openai.com/v1", model or "gpt-4o-mini", values["OPENAI_API_KEY"])
    raise RuntimeError("No LLM provider configured. Set GEMINI_API_KEY, OPENAI_API_KEY, or LLM_URL.")
