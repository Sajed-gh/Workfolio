#!/usr/bin/env python3
"""Test the application's Gemini configuration without reading job/profile data."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

import httpx
from dotenv import dotenv_values

from workfolio import config
from workfolio.llm import LLMClient
from workfolio.providers import ProviderSettings, read_environment, resolve_provider


def check_connection(settings: ProviderSettings, client_factory=LLMClient) -> tuple[int, str]:
    if settings.provider != "gemini":
        return 1, "NOT TESTED: The application selects a different provider. Check LLM_URL and API key precedence."
    client = client_factory(settings.base_url, settings.model, settings.api_key,
                            record_usage=False, timeout=25, max_retries=1)
    try:
        answer = client.ask("Reply with exactly GEMINI_CONNECTION_OK and nothing else.", temperature=0, max_tokens=256)
        if answer.strip() != "GEMINI_CONNECTION_OK":
            return 1, "CONNECTED: Gemini responded, but not with the expected test text."
        return 0, "PASSED: Gemini authenticated and returned GEMINI_CONNECTION_OK."
    except httpx.RequestError:
        return 2, "NOT VERIFIED: Cannot connect to Google. Check network/DNS access from your normal terminal."
    except httpx.HTTPStatusError as exc:
        return 1, f"FAILED: Google rejected the configured model/request (HTTP {exc.response.status_code})."
    except Exception:
        return 1, "NOT VERIFIED: The configured request failed. Check model access, quota, and provider settings."
    finally:
        client.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", type=Path, help="Explicit .env override; otherwise use the application's normal precedence.")
    parser.add_argument("--model", help="Explicit test override; no different model is selected automatically.")
    args = parser.parse_args()
    values = read_environment(config.ENV_PATH, Path.cwd() / ".env")
    if args.env:
        if not args.env.is_file():
            print("NOT TESTED: The selected .env file does not exist.")
            return 1
        values = {**{key: value for key, value in dotenv_values(args.env, interpolate=False).items() if value is not None}, **os.environ}
    if args.model:
        values["LLM_MODEL"] = args.model
    try:
        settings = resolve_provider(values)
    except RuntimeError:
        print("NOT TESTED: No provider is configured. Save your key in the web app settings; do not paste it into chat.")
        return 1
    code, message = check_connection(settings)
    print(message)
    print("No job workflows, profile reads, or application database writes occurred.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
