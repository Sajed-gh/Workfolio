"""Validated policy storage shared by screening, eligibility, and budget controls."""
from __future__ import annotations

import copy
import json
import math
import re
from datetime import datetime, timezone

from workfolio import config

DEFAULTS = {"daily_application_limit": 20, "daily_spend_limit_usd": 0,
            "application_reserve_usd": 1.0, "llm_reserve_usd": .05,
            "input_per_million_usd": 0, "output_per_million_usd": 0,
            "eligibility": {"allowed_locations": [], "blocked_locations": [], "authorized_countries": [],
                            "employment_types": [], "minimum_salary": 0, "salary_currency": "USD", "remote_only": False}}


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def profile_data():
    try:
        return config.load_profile()
    except (OSError, ValueError):
        return {}


def setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def put_setting(conn, key, value):
    conn.execute("INSERT INTO app_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, json.dumps(value, sort_keys=True)))


def policy(conn):
    saved = setting(conn, "policy", {})
    defaults = copy.deepcopy(DEFAULTS)
    return {**defaults, **saved, "eligibility": {**defaults["eligibility"], **saved.get("eligibility", {})}}


def save_policy(conn, data):
    if not isinstance(data, dict) or set(data) - set(DEFAULTS):
        raise ValueError("Unknown policy setting.")
    current = policy(conn)
    result = {**current, **data}
    if "eligibility" in data and isinstance(data["eligibility"], dict):
        result["eligibility"] = {**current["eligibility"], **data["eligibility"]}
    for key in ("daily_spend_limit_usd", "application_reserve_usd", "llm_reserve_usd", "input_per_million_usd", "output_per_million_usd"):
        value = result[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{key} must be a finite non-negative number.")
    limit = result["daily_application_limit"]
    if isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= 10000:
        raise ValueError("Daily application limit must be an integer from 0 to 10000; 0 means unlimited.")
    if result["daily_spend_limit_usd"] and (not result["application_reserve_usd"] or not result["llm_reserve_usd"]):
        raise ValueError("A spending limit requires positive application and LLM reservations.")
    rules = result["eligibility"]
    if not isinstance(rules, dict) or set(rules) - set(DEFAULTS["eligibility"]):
        raise ValueError("Unknown eligibility rule.")
    rules = {**DEFAULTS["eligibility"], **rules}
    for key in ("allowed_locations", "blocked_locations", "authorized_countries", "employment_types"):
        if not isinstance(rules[key], list) or any(not isinstance(v, str) or not v.strip() for v in rules[key]):
            raise ValueError(f"{key} must be a list of nonempty text values.")
    minimum = rules["minimum_salary"]
    if isinstance(minimum, bool) or not isinstance(minimum, (int, float)) or not math.isfinite(minimum) or minimum < 0:
        raise ValueError("Minimum salary must be a non-negative finite number.")
    if not isinstance(rules["salary_currency"], str) or not re.fullmatch(r"[A-Za-z]{3}", rules["salary_currency"]):
        raise ValueError("Salary currency must be a three-letter currency code.")
    if not isinstance(rules["remote_only"], bool):
        raise ValueError("Remote-only must be true or false.")
    result["eligibility"] = rules
    with conn:
        put_setting(conn, "policy", result)
    return result

