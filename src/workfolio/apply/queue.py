"""Atomic job selection and claims; no browser or subprocess management."""
import logging
import os
import socket
import uuid
from datetime import datetime, timezone

from workfolio import config
from workfolio.budget import LimitReached, reserve
from workfolio.controls import eligibility, screening_state
from workfolio.duplicates import DuplicateIndex, canonical_url

logger = logging.getLogger(__name__)

def claim_job(conn, target_url: str | None = None, min_score: int = 7,
                worker_id: int = 0, exclude_urls: set[str] | None = None, real_submission: bool = False, load_blocked=config.load_blocked_sites) -> dict | None:
    """Atomically acquire the next job to apply to.

    Args:
        target_url: Apply to a specific URL instead of picking from queue.
        min_score: Minimum fit_score threshold.
        worker_id: Worker claiming this job (for tracking).

    Returns:
        Job dict or None if the queue is empty.
    """
    try:
        conn.execute("BEGIN IMMEDIATE")

        excluded = sorted(exclude_urls or ())
        exclude_clause = ""
        if excluded:
            exclude_clause = "AND url NOT IN (" + ",".join("?" for _ in excluded) + ")"

        duplicate_index = DuplicateIndex(conn)
        if target_url:
            if target_url in duplicate_index.jobs:
                matches = [target_url]
            else:
                target = canonical_url(target_url)
                matches = [url for url, job in duplicate_index.jobs.items()
                           if target and target in (canonical_url(job["url"]), canonical_url(job["application_url"]))]
            if not matches:
                conn.rollback()
                return None
            placeholders = ",".join("?" for _ in matches)
            candidates = conn.execute(f"""
                SELECT * FROM jobs WHERE url IN ({placeholders})
                  AND tailored_resume_path IS NOT NULL
                  AND (apply_status IS NULL OR apply_status IN ('failed', 'dry_run', 'screening_review'))
                  AND (apply_attempts IS NULL OR apply_attempts < ?)
                  AND applied_at IS NULL
                  {exclude_clause}
                ORDER BY fit_score DESC, url
            """, (*matches, config.DEFAULTS["max_apply_attempts"], *excluded)).fetchall()
        else:
            blocked_sites, blocked_patterns = load_blocked()
            # Build parameterized filters to avoid SQL injection
            params: list = [min_score]
            site_clause = ""
            if blocked_sites:
                placeholders = ",".join("?" * len(blocked_sites))
                site_clause = f"AND site NOT IN ({placeholders})"
                params.extend(blocked_sites)
            url_clauses = ""
            if blocked_patterns:
                url_clauses = " ".join("AND url NOT LIKE ?" for _ in blocked_patterns)
                params.extend(blocked_patterns)
            candidates = conn.execute(f"""
                SELECT *
                FROM jobs
                WHERE tailored_resume_path IS NOT NULL
                  AND applied_at IS NULL
                  AND (apply_status IS NULL OR apply_status IN ('failed', 'dry_run', 'screening_review'))
                  AND (apply_attempts IS NULL OR apply_attempts < ?)
                  AND fit_score >= ?
                  {site_clause}
                  {url_clauses}
                  {exclude_clause}
                ORDER BY fit_score DESC, url
            """, [config.DEFAULTS["max_apply_attempts"]] + params + excluded).fetchall()
        from workfolio.review import is_approved
        row = None
        for candidate in candidates:
            job = dict(candidate)
            if not is_approved(job) or duplicate_index.blocked(job) or eligibility(conn, job)["status"] != "eligible":
                continue
            if config.is_manual_ats(job["application_url"] or job["url"]):
                conn.execute("UPDATE jobs SET apply_status='manual',apply_error='manual ATS' WHERE url=?", (job["url"],))
                logger.info("Skipping manual ATS: %s", job["url"][:80])
                continue
            row = candidate
            break
        if row is None:
            conn.commit()
            return None

        if real_submission and not screening_state(conn)["approved"]:
            conn.rollback()
            return None
        reservation = None
        if real_submission:
            try:
                reservation = reserve(conn, "application", row["url"], within_transaction=True)
            except LimitReached as exc:
                conn.rollback()
                logger.info("%s", exc)
                return None
        now = datetime.now(timezone.utc).isoformat()
        run_id = uuid.uuid4().hex
        conn.execute("""
            UPDATE jobs SET apply_pid=?,apply_host=?,apply_run_id=?,heartbeat_at=?,budget_reservation_id=?,
                           apply_status = 'in_progress',
                           agent_id = ?,
                           last_attempted_at = ?,
                           application_evidence_path = NULL, verification_confidence = NULL
            WHERE url = ?
        """, (os.getpid(), socket.gethostname(), run_id, now, reservation, f"worker-{worker_id}", now, row["url"]))
        conn.commit()

        return {**dict(row), "apply_run_id": run_id, "budget_reservation_id": reservation}
    except Exception:
        conn.rollback()
        raise

