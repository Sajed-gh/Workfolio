"""Reviewed screening answers, eligibility policies, and atomic daily limits."""
from __future__ import annotations

import hashlib
import json
import math
import re

from workfolio import config
from workfolio.budget import LimitReached, reserve, settle, spending_summary
from workfolio.policy import DEFAULTS, policy, profile_data, put_setting, save_policy, setting, utcnow


def _text(value):
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value).strip() if value is not None else ""


def screening_state(conn, profile=None, job_url=None):
    profile = profile if profile is not None else profile_data()
    auth, comp, exp = (profile.get(key, {}) for key in ("work_authorization", "compensation", "experience"))
    defaults = {
        "Are you legally authorized to work in the target country?": _text(auth.get("legally_authorized_to_work")),
        "Do you require sponsorship now or in the future?": _text(auth.get("require_sponsorship")),
        "What is your expected annual salary and currency?": " ".join(filter(None, (_text(comp.get("salary_expectation")), _text(comp.get("salary_currency"))))),
        "How many years of professional experience do you have?": _text(exp.get("years_of_experience_total")),
        "Are you willing to relocate?": _text(profile.get("preferences", {}).get("relocation")),
    }
    global_rows = [dict(row) for row in conn.execute("SELECT * FROM screening_answers")]
    custom = {row["question"]: row["answer"] for row in global_rows}
    global_dates = {row["question"]: row["updated_at"] for row in global_rows}
    answers = {**defaults, **custom}
    job_answers = [dict(row) for row in conn.execute("SELECT * FROM screening_job_answers ORDER BY job_url,question")]
    sources = {key: profile.get(key, {}) for key in ("work_authorization", "compensation", "experience", "preferences", "skills_boundary", "availability")}
    sources["target_country"] = profile.get("personal", {}).get("country")
    sources["resume_hash"] = hashlib.sha256(config.RESUME_PATH.read_bytes()).hexdigest() if config.RESUME_PATH.is_file() else None
    version = hashlib.sha256(json.dumps({"answers": answers, "sources": sources, "job_answers": job_answers}, sort_keys=True).encode()).hexdigest()
    required = list(defaults)[:4]
    missing = [question for question in required if not answers[question]]
    # Salary requires an actual amount, not just a currency inherited from an incomplete profile.
    salary = required[2]
    if salary not in custom and (not re.search(r"\d", answers[salary]) or not re.fullmatch(r"[A-Za-z]{3}", str(comp.get("salary_currency") or ""))) and salary not in missing:
        missing.append(salary)
    scoped = {(row["job_url"], row["question"]): row["answer"] for row in job_answers}
    scoped_dates = {(row["job_url"], row["question"]): row["updated_at"] for row in job_answers}
    pending = [dict(row) for row in conn.execute("SELECT * FROM screening_questions ORDER BY id DESC")
               if max(global_dates.get(row["question"], ""), scoped_dates.get((row["job_url"], row["question"]), "")) <= row["created_at"]]
    if job_url:
        answers = {**answers, **{row["question"]: row["answer"] for row in job_answers if row["job_url"] == job_url}}
    return {"job_answers": job_answers, "answers": [{"question": question, "answer": answer, "source": "job-specific answer" if (job_url, question) in scoped else "saved answer" if question in custom else "profile",
                         "required": question in required} for question, answer in answers.items()],
            "version": version, "missing": missing,
            "approved": not missing and not pending and setting(conn, "screening_approval") == version,
            "pending": pending}


def save_answer(conn, question, answer, job_url=None):
    if not isinstance(question, str) or not question.strip() or not isinstance(answer, str) or not answer.strip():
        raise ValueError("Question and answer are required.")
    if len(question) > 2000 or len(answer) > 8000:
        raise ValueError("Question or answer is too long.")
    if job_url and not conn.execute("SELECT 1 FROM jobs WHERE url=?", (job_url,)).fetchone():
        raise ValueError("Choose a stored job for a job-specific answer.")
    with conn:
        if job_url:
            conn.execute("INSERT INTO screening_job_answers VALUES (?,?,?,?) ON CONFLICT(job_url,question) DO UPDATE SET answer=excluded.answer,updated_at=excluded.updated_at",
                         (job_url, question.strip(), answer.strip(), utcnow()))
        else:
            conn.execute("INSERT INTO screening_answers VALUES (?,?,?) ON CONFLICT(question) DO UPDATE SET answer=excluded.answer,updated_at=excluded.updated_at",
                         (question.strip(), answer.strip(), utcnow()))
        conn.execute("DELETE FROM app_settings WHERE key='screening_approval'")


def approve_answers(conn, version, profile=None):
    state = screening_state(conn, profile)
    if state["missing"] or state["pending"]:
        raise ValueError("Complete required screening answers before approval.")
    if version != state["version"]:
        raise ValueError("Answers or profile changed. Review the current version again.")
    with conn:
        put_setting(conn, "screening_approval", version)


def capture_questions(conn, job_url, output):
    with conn:
        for line in output.splitlines():
            if not line.startswith("SCREENING_QUESTION:"):
                continue
            try:
                value = json.loads(line.split(":", 1)[1])
                question = value.get("question")
                if isinstance(question, str) and question.strip() and len(question) <= 2000:
                    conn.execute("INSERT INTO screening_questions(job_url,question,created_at) VALUES (?,?,?) "
                                 "ON CONFLICT(job_url,question) DO UPDATE SET created_at=excluded.created_at",
                                 (job_url, question.strip(), utcnow()))
                    conn.execute("DELETE FROM app_settings WHERE key='screening_approval'")
            except (ValueError, TypeError, AttributeError):
                continue


def country_code(value):
    value = str(value or "").strip().casefold()
    return {"usa": "us", "united states": "us", "united states of america": "us", "can": "ca", "canada": "ca",
            "uk": "gb", "gbr": "gb", "united kingdom": "gb"}.get(value, value)


def employment_code(value):
    return re.sub(r"[\s_-]", "", str(value or "").casefold())


def eligibility(conn, job, profile=None):
    rules = policy(conn)["eligibility"]
    profile = profile if profile is not None else profile_data()
    excluded, unknown = [], []
    location = str(job.get("location") or "").casefold()
    description = str(job.get("full_description") or job.get("description") or "").casefold()
    def contains(patterns, text):
        return any(re.search(r"(?<!\w)" + re.escape(p.casefold()) + r"(?!\w)", text) for p in patterns)

    if rules["blocked_locations"] and contains(rules["blocked_locations"], location):
        excluded.append("Location matches your blocked locations")
    if rules["allowed_locations"]:
        if not location:
            unknown.append("Job location is missing")
        elif not contains(rules["allowed_locations"], location):
            excluded.append("Location is outside your allowed locations")
    if rules["remote_only"]:
        remote = str(job.get("remote_type") or "").casefold()
        if remote in ("onsite", "hybrid"):
            excluded.append("Role is not fully remote")
        elif remote != "remote":
            unknown.append("Remote eligibility has not been confirmed")
    if rules["authorized_countries"]:
        country = country_code(job.get("country"))
        if not country:
            unknown.append("Work country is not specified; remote does not imply worldwide authorization")
        elif country not in [country_code(value) for value in rules["authorized_countries"]]:
            excluded.append("Work country is outside your authorized countries")
    if not rules["authorized_countries"]:
        target = country_code(profile.get("personal", {}).get("country"))
        posted = country_code(job.get("country"))
        if target and posted and target != posted:
            unknown.append("Authorization outside your profile's target country has not been confirmed")
    if rules["employment_types"]:
        employment = employment_code(job.get("employment_type"))
        if not employment:
            unknown.append("Employment type is missing")
        elif employment not in [employment_code(value) for value in rules["employment_types"]]:
            excluded.append("Employment type is outside your preferences")
    if rules["minimum_salary"]:
        def amount(field):
            value = job.get(field)
            if value is None:
                return None
            if isinstance(value, bool):
                raise ValueError
            result = float(value)
            if not math.isfinite(result) or result < 0:
                raise ValueError
            return result

        comparable = (str(job.get("salary_currency") or "").upper() == rules["salary_currency"].upper()
                      and str(job.get("salary_interval") or "").casefold() in ("year", "yearly", "annual"))
        try:
            minimum, maximum = amount("salary_min"), amount("salary_max")
            valid_range = minimum is None or maximum is None or minimum <= maximum
        except (ValueError, TypeError, OverflowError):
            minimum, maximum, valid_range = None, None, False
        if not comparable or not valid_range or (minimum is None and maximum is None):
            unknown.append("Comparable annual salary and currency are missing or invalid; no conversion was assumed")
        elif maximum is not None:
            if maximum < rules["minimum_salary"]:
                excluded.append("Posted salary ceiling is below your minimum")
        elif minimum < rules["minimum_salary"]:
            unknown.append("Only a salary starting point is provided; the ceiling must be checked")
    auth = profile.get("work_authorization", {})
    if _text(auth.get("require_sponsorship")).casefold() == "yes" and re.search(
            r"no (?:visa )?sponsorship|unable to (?:provide )?sponsor|cannot sponsor|must not require sponsorship", description):
        excluded.append("Posting explicitly rules out required sponsorship")
    country = country_code(job.get("country"))
    if (country and country == country_code(profile.get("personal", {}).get("country"))
            and _text(auth.get("legally_authorized_to_work")).casefold() == "no"):
        excluded.append("Profile says you are not authorized to work in the posting's country")
    fingerprint = hashlib.sha256(json.dumps({"job": {key: job.get(key) for key in ("url", "location", "country", "employment_type", "remote_type", "salary_min", "salary_max", "salary_currency", "salary_interval", "full_description", "description")},
                                            "rules": rules, "authorization": auth, "target_country": profile.get("personal", {}).get("country")}, sort_keys=True).encode()).hexdigest()
    override = conn.execute("SELECT * FROM eligibility_overrides WHERE job_url=?", (job["url"],)).fetchone()
    reviewed = bool(override and override["fingerprint"] == fingerprint and not excluded)
    return {"status": "excluded" if excluded else "eligible" if not unknown or reviewed else "needs_review",
            "reasons": excluded + unknown, "reviewed": reviewed,
            "review_reason": override["reason"] if reviewed else None, "fingerprint": fingerprint}


def approve_eligibility(conn, job, reason, version):
    result = eligibility(conn, job)
    if result["status"] == "excluded":
        raise ValueError("This job conflicts with a hard filter. Correct the rule or job data first.")
    if not isinstance(reason, str) or not reason.strip() or version != result["fingerprint"]:
        raise ValueError("Review current eligibility details and provide a reason.")
    with conn:
        conn.execute("INSERT INTO eligibility_overrides VALUES (?,?,?,?) ON CONFLICT(job_url) DO UPDATE SET fingerprint=excluded.fingerprint,reason=excluded.reason,created_at=excluded.created_at",
                     (job["url"], version, reason.strip(), utcnow()))


def persist_job_metadata(conn, url, data):
    for field in ("country", "employment_type", "remote_type", "salary_min", "salary_max", "salary_currency", "salary_interval"):
        value = data.get(field)
        if value is None:
            continue
        if field in ("salary_min", "salary_max"):
            try:
                value = float(value)
                if not math.isfinite(value) or value < 0:
                    continue
            except (TypeError, ValueError):
                continue
        elif not isinstance(value, str) or value.strip().casefold() in ("", "none", "nan", "null"):
            continue
        conn.execute(f"UPDATE jobs SET {field}=? WHERE url=?", (value, url))

# Backward-compatible imports; new code can use policy/budget modules directly.
__all__ = ["DEFAULTS", "utcnow", "profile_data", "setting", "put_setting", "policy", "save_policy",
           "LimitReached", "spending_summary", "reserve", "settle", "screening_state", "save_answer",
           "approve_answers", "capture_questions", "country_code", "employment_code", "eligibility",
           "approve_eligibility", "persist_job_metadata"]
