"""Import one external job and optionally prepare only that job's materials."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from workfolio.controls import eligibility, persist_job_metadata, utcnow
from workfolio.duplicates import canonical_url


def fetch_details(url):
    from playwright.sync_api import sync_playwright

    from workfolio.enrichment.detail import scrape_detail_page
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            result = scrape_detail_page(page, url)
            result["title"] = result.get("title") or page.title()
            return result
        finally:
            browser.close()


def import_job(conn, url, title=None, company=None, fetch=None):
    parsed = urlsplit(url)
    if not canonical_url(url) or parsed.username or parsed.password or parsed.hostname in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Enter a public HTTP(S) job URL without embedded credentials.")
    existing = next((row[0] for row in conn.execute("SELECT url FROM jobs") if canonical_url(row[0]) == canonical_url(url)), None)
    stored_url = existing or url
    prior = conn.execute("SELECT * FROM jobs WHERE url=?", (stored_url,)).fetchone()
    with conn:
        conn.execute("INSERT OR IGNORE INTO jobs(url,title,company,site,strategy,discovered_at) VALUES (?,?,?,?,?,?)",
                     (stored_url, title or parsed.hostname, company, parsed.hostname, "manual_import", utcnow()))
    details = (fetch or fetch_details)(url)
    fields = ("full_description", "application_url", "location", "requisition_id")
    with conn:
        if prior and details.get("full_description") and details["full_description"] != prior["full_description"] and not prior["applied_at"]:
            if prior["apply_status"] == "in_progress":
                raise ValueError("Do not re-import a job while its application is running.")
            conn.execute("UPDATE jobs SET fit_score=NULL,score_reasoning=NULL,scored_at=NULL,tailored_resume_path=NULL,tailored_at=NULL,cover_letter_path=NULL,cover_letter_at=NULL,resume_approval_hash=NULL,resume_approved_at=NULL WHERE url=?", (stored_url,))
        for key in fields:
            if details.get(key) is not None:
                conn.execute(f"UPDATE jobs SET {key}=? WHERE url=?", (details[key], stored_url))
        persist_job_metadata(conn, stored_url, details)
        conn.execute("UPDATE jobs SET title=COALESCE(?,title),company=COALESCE(?,company),detail_scraped_at=?,detail_error=? WHERE url=?",
                     (title or details.get("title"), company or details.get("company"), utcnow(),
                      None if details.get("full_description") else "Description unavailable; retry enrichment", stored_url))
    job = dict(conn.execute("SELECT * FROM jobs WHERE url=?", (stored_url,)).fetchone())
    return {"job": job, "eligibility": eligibility(conn, job)}


def prepare_job(url, min_score=7):
    from workfolio.database import get_connection
    from workfolio.scoring.cover_letter import run_cover_letters
    from workfolio.scoring.pdf import convert_to_pdf
    from workfolio.scoring.scorer import run_scoring
    from workfolio.scoring.tailor import run_tailoring
    conn = get_connection()
    job = dict(conn.execute("SELECT * FROM jobs WHERE url=?", (url,)).fetchone())
    from workfolio.duplicates import DuplicateIndex
    if job["applied_at"] or job["apply_status"] in ("in_progress", "needs_review") or DuplicateIndex(conn).blocked(job):
        raise ValueError("This job or a matching application is already submitted, active, or held for review.")
    if eligibility(conn, job)["status"] != "eligible":
        raise ValueError("Resolve this job's eligibility before preparing materials.")
    result = {"score": run_scoring(url=url, rescore=True), "tailor": run_tailoring(min_score=min_score, url=url),
              "cover": run_cover_letters(min_score=min_score, url=url)}
    row = conn.execute("SELECT tailored_resume_path,cover_letter_path FROM jobs WHERE url=?", (url,)).fetchone()
    for value in row:
        if value:
            text = Path(value).with_suffix(".txt")
            if text.is_file() and not text.with_suffix(".pdf").is_file():
                convert_to_pdf(text)
    return result
