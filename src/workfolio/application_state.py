"""Shared application transitions for workers, CLI commands, and the web app.

Callers own user-interface concerns; this module owns state invariants and writes.
Nested calls reuse an existing transaction without committing their caller's work.
"""
from __future__ import annotations

from datetime import datetime, timezone

from workfolio.apply.verification import verified_receipt
from workfolio.transactions import transaction

RESULT_STATES = frozenset({"applied", "failed", "needs_review", "dry_run", "screening_review", "expired", "captcha", "login_issue"})
RETRYABLE_FAILURES = ("failed", "expired", "captcha", "login_issue")


def _job(conn, url):
    row = conn.execute("SELECT * FROM jobs WHERE url=?", (url,)).fetchone()
    if row is None:
        raise ValueError("No job found for that exact URL.")
    return dict(row)


def _submitted(job):
    return bool(job["applied_at"] or job["apply_status"] == "applied")


def _manual_guard(job):
    if job["apply_status"] == "in_progress":
        raise ValueError("This application is still in progress. Stop or recover its worker before changing it.")


def record_result(conn, url, status, error=None, *, permanent=False, duration_ms=None, task_id=None):
    """Persist a worker outcome, requiring evidence and preserving prior submissions."""
    if status not in RESULT_STATES:
        raise ValueError("Unknown application result state.")
    with transaction(conn):
        job = _job(conn, url)
        if _submitted(job):
            return "applied"
        if status == "applied" and not verified_receipt(job["application_evidence_path"], job):
            status, error = "needs_review", "Submission evidence missing or incomplete"
        if status == "applied":
            conn.execute(
                "UPDATE jobs SET apply_status='applied',applied_at=?,apply_error=NULL,agent_id=NULL,"
                "apply_duration_ms=?,apply_task_id=?,verification_confidence='verified' WHERE url=?",
                (datetime.now(timezone.utc).isoformat(), duration_ms, task_id, url),
            )
        else:
            attempts = job["apply_attempts"] or 0
            if status not in ("dry_run", "screening_review"):
                attempts = 99 if permanent else attempts + 1
            conn.execute(
                "UPDATE jobs SET apply_status=?,apply_error=?,agent_id=NULL,apply_attempts=?,"
                "apply_duration_ms=?,apply_task_id=?,verification_confidence=? WHERE url=?",
                (status, error if status in ("dry_run", "screening_review") else error or "unknown", attempts,
                 duration_ms, task_id, "unverified" if status == "needs_review" else job["verification_confidence"], url),
            )
    return status


def mark_manually(conn, url, status, reason=None):
    """Record the user's checked result; a checked failure is eligible for normal retry."""
    if status not in ("applied", "failed"):
        raise ValueError("Manual status must be applied or failed.")
    with transaction(conn):
        job = _job(conn, url)
        _manual_guard(job)
        if _submitted(job):
            if status == "failed":
                raise ValueError("A submitted application cannot be made retryable here.")
            if job["apply_status"] != "applied" or not job["applied_at"]:
                conn.execute(
                    "UPDATE jobs SET apply_status='applied',applied_at=COALESCE(applied_at,?),apply_error=NULL,agent_id=NULL,"
                    "verification_confidence=? WHERE url=?",
                    (datetime.now(timezone.utc).isoformat(),
                     "verified" if job["verification_confidence"] == "verified" else "manual", url),
                )
            return "applied"
        if status == "applied":
            conn.execute(
                "UPDATE jobs SET apply_status='applied',applied_at=?,apply_error=NULL,agent_id=NULL,"
                "verification_confidence='manual' WHERE url=?",
                (datetime.now(timezone.utc).isoformat(), url),
            )
        else:
            conn.execute(
                "UPDATE jobs SET apply_status='failed',apply_error=?,apply_attempts=0,agent_id=NULL WHERE url=?",
                (reason or "Manually checked; not submitted", url),
            )
    return status


def retry_reviewed(conn, url):
    """Release only an uncertain, unsubmitted attempt explicitly checked by the user."""
    with transaction(conn):
        job = _job(conn, url)
        if job["apply_status"] != "needs_review" or _submitted(job):
            raise ValueError("Only an unsubmitted job held for review can be released.")
        conn.execute("UPDATE jobs SET apply_status=NULL,apply_error=NULL,agent_id=NULL,apply_attempts=0 WHERE url=?", (url,))


def reset_failures(conn):
    """Reset failed attempts without releasing active, uncertain, or submitted jobs."""
    with transaction(conn):
        placeholders = ",".join("?" for _ in RETRYABLE_FAILURES)
        return conn.execute(
            f"UPDATE jobs SET apply_status=NULL,apply_error=NULL,apply_attempts=0,agent_id=NULL "
            f"WHERE applied_at IS NULL AND apply_status IN ({placeholders})", RETRYABLE_FAILURES,
        ).rowcount


def release_claim(conn, url):
    with transaction(conn):
        conn.execute("UPDATE jobs SET apply_status=NULL,agent_id=NULL WHERE url=? AND apply_status='in_progress' AND applied_at IS NULL", (url,))


def hold_interrupted(conn, url):
    """Recover only an active claim, keeping evidence and retry counters intact."""
    with transaction(conn):
        return conn.execute(
            "UPDATE jobs SET apply_status='needs_review',verification_confidence='unverified',"
            "apply_error='Recovered interrupted run; verify submission before retrying',agent_id=NULL "
            "WHERE url=? AND apply_status='in_progress' AND applied_at IS NULL", (url,),
        ).rowcount
