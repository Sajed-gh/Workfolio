"""Application outcomes, append-only notes, and local follow-up reminders."""

from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, timezone

STAGES = ("submitted", "interview", "offer", "rejected", "withdrawn")
CLOSED_STAGES = ("rejected", "withdrawn")


def current_stage(job: dict) -> str:
    return job.get("tracker_stage") or ("submitted" if job.get("applied_at") else "not_submitted")


def validate_stage(stage: str) -> None:
    if stage not in STAGES:
        raise ValueError(f"Unknown stage '{stage}'. Choose from: {', '.join(STAGES)}.")


def update_application(conn: sqlite3.Connection, url: str, *, stage: str | None = None,
                       note: str | None = None, follow_up: str | None = None,
                       clear_follow_up: bool = False) -> None:
    """Update progress and record its history in one transaction."""
    if stage is not None:
        validate_stage(stage)
    if note is not None and not note.strip():
        raise ValueError("Notes cannot be empty.")
    if clear_follow_up and follow_up is not None:
        raise ValueError("Choose --follow-up or --clear-follow-up, not both.")
    if follow_up is not None:
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", follow_up):
                raise ValueError
            date.fromisoformat(follow_up)
        except ValueError:
            raise ValueError("Follow-up date must be a valid YYYY-MM-DD date.") from None
    now = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM jobs WHERE url=?", (url,)).fetchone()
        if row is None:
            raise ValueError("No job found for that exact URL.")
        job = dict(row)
        if stage is not None and not job.get("applied_at"):
            raise ValueError("Record a confirmed submission before setting an outcome stage. "
                             "For a manual application, use workfolio apply --mark-applied URL first.")
        next_stage = stage or current_stage(job)
        if next_stage in CLOSED_STAGES and follow_up is not None:
            raise ValueError("Reopen the application before scheduling a follow-up for a closed stage.")
        events = []
        if stage is not None and stage != current_stage(job):
            conn.execute("UPDATE jobs SET tracker_stage=? WHERE url=?", (stage, url))
            events.append(("stage", f"{current_stage(job)} -> {stage}"))
        new_date = job.get("follow_up_date")
        if clear_follow_up or next_stage in CLOSED_STAGES:
            new_date = None
        elif follow_up is not None:
            new_date = follow_up
        if new_date != job.get("follow_up_date"):
            conn.execute("UPDATE jobs SET follow_up_date=? WHERE url=?", (new_date, url))
            events.append(("follow_up", new_date or "cleared"))
        if note is not None:
            events.append(("note", note.strip()))
        if events:
            conn.execute("UPDATE jobs SET tracker_updated_at=? WHERE url=?", (now, url))
            conn.executemany(
                "INSERT INTO tracker_events (job_url,kind,content,created_at) VALUES (?,?,?,?)",
                [(url, kind, content, now) for kind, content in events],
            )


def history(conn: sqlite3.Connection, url: str) -> list[dict]:
    return [dict(row) for row in conn.execute(
        "SELECT kind,content,created_at FROM tracker_events WHERE job_url=? ORDER BY id", (url,),
    )]


def list_applications(conn: sqlite3.Connection, *, url: str | None = None,
                      stage: str | None = None, due: bool = False,
                      today: date | None = None) -> list[dict]:
    if stage is not None:
        validate_stage(stage)
    today = today or date.today()
    # Include older submissions even if their legacy apply_status is absent.
    rows = conn.execute(
        "SELECT * FROM jobs WHERE url=?" if url else
        "SELECT * FROM jobs WHERE apply_status IS NOT NULL OR applied_at IS NOT NULL "
        "OR tracker_updated_at IS NOT NULL ORDER BY COALESCE(tracker_updated_at, applied_at, last_attempted_at) DESC",
        (url,) if url else (),
    ).fetchall()
    jobs = []
    for row in rows:
        job = dict(row)
        job["outcome_stage"] = current_stage(job)
        reminder = job.get("follow_up_date")
        job["follow_up_due"] = bool(reminder and reminder <= today.isoformat()
                                    and job["outcome_stage"] not in CLOSED_STAGES)
        if stage is not None and job["outcome_stage"] != stage:
            continue
        if due and not job["follow_up_due"]:
            continue
        jobs.append(job)
    jobs.sort(key=lambda job: (not job["follow_up_due"], job.get("follow_up_date") or "9999-12-31"))
    return jobs


def summary(conn: sqlite3.Connection, today: date | None = None) -> dict:
    jobs = list_applications(conn, today=today)
    return {"by_stage": {stage: sum(job["outcome_stage"] == stage for job in jobs) for stage in STAGES},
            "follow_ups_due": sum(job["follow_up_due"] for job in jobs)}
