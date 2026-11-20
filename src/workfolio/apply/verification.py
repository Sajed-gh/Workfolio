"""Capture browser evidence independently of the application agent's claims."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from workfolio.duplicates import canonical_url, employer, normalize, posting_ids, role

# Match whole visible lines, not a generic 'thank you' or a FAQ mentioning submission.
_CONFIRMATION = re.compile(
    r"(?:your application (?:has been |was )?(?:successfully )?(?:submitted|received)|"
    r"application (?:successfully )?(?:submitted|received)|"
    r"we(?:'ve| have) (?:successfully )?received your application)\s*[.!]?",
    re.IGNORECASE,
)


def confirmation_line(text: str) -> str | None:
    for line in text.splitlines():
        line = " ".join(line.split())
        if _CONFIRMATION.fullmatch(line):
            return line
    return None


def fingerprint(url: str, text: str) -> str:
    return hashlib.sha256((url + "\n" + text).encode()).hexdigest()


def capture_baseline(port: int) -> set[str] | None:
    """Remember existing pages so stale confirmation tabs cannot prove success."""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=10000)
            states = set()
            for context in browser.contexts:
                for page in context.pages:
                    text = page.locator("body").inner_text(timeout=5000)
                    states.add(fingerprint(page.url, text))
                    confirmation = confirmation_line(text)
                    if confirmation:
                        states.add(fingerprint(page.url, confirmation))
            return states
    except Exception:
        # Without a baseline this attempt can be reviewed, but cannot be auto-verified.
        return None


def job_context(job: dict, page_url: str, text: str) -> str | None:
    """Require evidence specific to this opening, not just a generic thank-you page."""
    final = canonical_url(page_url)
    if not final:
        return None
    if posting_ids(job) & posting_ids({"url": page_url}):
        return "Matching platform posting identifier"
    text_normalized = normalize(text)
    full_evidence = normalize(text + " " + urlparse(page_url).path + " " + urlparse(page_url).query)
    company, title = employer(job), role(job)
    has_company = bool(company and re.search(r"(?<!\w)" + re.escape(company) + r"(?!\w)", text_normalized))
    has_title = bool(title and re.search(r"(?<!\w)" + re.escape(title) + r"(?!\w)", text_normalized))
    origins = {urlparse(canonical_url(value)).netloc for value in (job.get("url"), job.get("application_url")) if canonical_url(value)}
    known_origin = urlparse(final).netloc in origins
    requisition = normalize(job.get("requisition_id"))
    if requisition:
        matched = re.search(r"(?<!\w)" + re.escape(requisition) + r"(?!\w)", full_evidence)
        if matched and has_company and (known_origin or has_title):
            return "Matching employer requisition identifier"
        return None
    if known_origin and has_company and has_title:
        return "Employer and role on the application origin"
    return None


def save_receipt(job: dict, directory: Path, pages: list[dict], *, baseline_available=True, error=None) -> Path:
    """Bind evidence to its attempt and hash the screenshots used for verification."""
    directory.mkdir(parents=True, exist_ok=True)
    snapshot = {key: job.get(key) for key in ("url", "title", "company", "requisition_id", "application_url", "site", "strategy", "apply_run_id")}
    receipt = {"version": 2, "job_url": job["url"], "job": snapshot, "attempt_id": job.get("apply_run_id"),
               "captured_at": datetime.now(timezone.utc).isoformat(), "confirmed": False,
               "reason": "Specific job confirmation could not be established; review required", "pages": pages}
    if error:
        receipt["error"] = error
    for entry in pages:
        entry["context"] = job_context(job, entry.get("url", ""), entry.get("text", ""))
        filename = entry.get("screenshot", "")
        if not filename or Path(filename).name != filename:
            continue
        image = directory / filename
        if not image.is_file() or not image.stat().st_size:
            continue
        entry["screenshot_sha256"] = hashlib.sha256(image.read_bytes()).hexdigest()
        if (baseline_available and job.get("apply_run_id") and entry.get("new_state") is True
                and confirmation_line(entry.get("text", "")) and entry["context"]):
            receipt["confirmed"] = True
            receipt["reason"] = "New confirmation tied to this job and application attempt"
    path = directory / "receipt.json"
    path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return path


def capture_evidence(port: int, job: dict, directory: Path, baseline: set[str] | None) -> Path:
    """Save the final browser state and a receipt, failing closed on capture errors."""
    directory.mkdir(parents=True, exist_ok=True)
    pages = []
    error = None
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=10000)
            for context in browser.contexts:
                for page in context.pages:
                    entry = {"url": page.url}
                    pages.append(entry)
                    try:
                        text = page.locator("body").inner_text(timeout=5000)
                        entry["text"] = text
                        entry["confirmation"] = confirmation_line(text)
                        entry["new_state"] = (
                            baseline is not None and fingerprint(page.url, text) not in baseline
                            and fingerprint(page.url, entry["confirmation"] or "") not in baseline
                        )
                        screenshot = directory / f"page-{len(pages)}.png"
                        page.screenshot(path=str(screenshot), full_page=True, timeout=10000)
                        entry["screenshot"] = screenshot.name
                        if page.url != entry["url"] or page.locator("body").inner_text(timeout=5000) != text:
                            entry["new_state"] = False
                            entry["error"] = "Page changed while evidence was being captured"
                    except Exception as exc:
                        entry["error"] = str(exc)[:500]
    except Exception as exc:
        error = str(exc)[:500]
    return save_receipt(job, directory, pages, baseline_available=baseline is not None, error=error)


def verified_receipt(path: str | Path | None, job: dict | str) -> bool:
    """Validate attempt, job identity, and unchanged screenshot bytes before success."""
    if not path:
        return False
    try:
        path = Path(path)
        receipt = json.loads(path.read_text(encoding="utf-8"))
        expected_url = job["url"] if isinstance(job, dict) else job
        if receipt.get("version") != 2 or receipt.get("job_url") != expected_url or receipt.get("confirmed") is not True:
            return False
        expected = job if isinstance(job, dict) else receipt.get("job", {})
        if not expected.get("apply_run_id") or receipt.get("attempt_id") != expected["apply_run_id"]:
            return False
        for page in receipt.get("pages", []):
            screenshot = page.get("screenshot", "")
            if (not screenshot or Path(screenshot).name != screenshot or page.get("new_state") is not True
                    or not confirmation_line(page.get("text", ""))
                    or not job_context(expected, page.get("url", ""), page.get("text", ""))):
                continue
            image = path.parent / screenshot
            if (image.is_file() and image.stat().st_size > 0
                    and hashlib.sha256(image.read_bytes()).hexdigest() == page.get("screenshot_sha256")):
                return True
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        pass
    return False


def result_code(output: str) -> str | None:
    """Only accept a result on its own line; the final code wins."""
    matches = re.findall(
        r"^\s*RESULT:(APPLIED|DRY_RUN|SCREENING_REVIEW|NEEDS_REVIEW|EXPIRED|CAPTCHA|LOGIN_ISSUE|FAILED:[^\r\n]+?)"
        r"(?:\s+--[^\r\n]*)?\s*$", output, re.MULTILINE,
    )
    return matches[-1] if matches else None
