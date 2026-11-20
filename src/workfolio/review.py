"""Local resume comparison and content-bound human approval."""

from __future__ import annotations

import difflib
import hashlib
import re
import sqlite3
import shlex
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from workfolio import config


def resume_version(job: dict) -> tuple[str, str, str, bytes]:
    """Read a complete review version; missing/empty files fail closed."""
    path = job.get("tailored_resume_path")
    if not path:
        raise ValueError("This job has no tailored resume. Run workfolio run tailor pdf first.")
    base = Path(path)
    original = config.RESUME_PATH.read_bytes()
    tailored = base.with_suffix(".txt").read_bytes()
    pdf = base.with_suffix(".pdf").read_bytes()
    if not original.strip() or not tailored.strip() or not pdf.strip():
        raise ValueError("Original resume, tailored text, and PDF must all be nonempty.")
    # Length framing prevents ambiguous concatenations of document contents.
    digest = hashlib.sha256()
    for value in (job["url"].encode(), str(base.resolve()).encode(), original, tailored, pdf):
        digest.update(len(value).to_bytes(8, "big"))
        digest.update(value)
    return digest.hexdigest(), original.decode("utf-8"), tailored.decode("utf-8"), pdf


def is_approved(job: dict) -> bool:
    if not job.get("resume_approval_hash") or not job.get("resume_approved_at"):
        return False
    try:
        return resume_version(job)[0] == job["resume_approval_hash"]
    except (OSError, ValueError):
        return False


def generate_review(job: dict) -> tuple[Path, str]:
    version, original, tailored, pdf = resume_version(job)
    out_dir = config.APP_DIR / "reviews" / version
    out_dir.mkdir(parents=True, exist_ok=True)
    # The PDF link points to the same bytes whose version is shown in this report.
    (out_dir / "resume.pdf").write_bytes(pdf)
    diff = difflib.HtmlDiff(wrapcolumn=80).make_table(
        original.splitlines(), tailored.splitlines(), "Original resume", "Tailored resume"
    )
    added = []
    matcher = difflib.SequenceMatcher(None, original.splitlines(), tailored.splitlines())
    for tag, _, _, start, end in matcher.get_opcodes():
        if tag in ("insert", "replace"):
            added.extend(line for line in tailored.splitlines()[start:end] if line.strip())
    numbers = sorted(set(re.findall(r"\b\d[\w.,%/+\-]*", tailored))
                     - set(re.findall(r"\b\d[\w.,%/+\-]*", original)))
    claims = "".join(f"<li>{escape(line)}</li>" for line in added)
    command = "workfolio review " + shlex.quote(job["url"]) + " --approve " + version
    title = escape(job.get("title") or "Resume review")
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title} — Resume review</title>
<style>
body {{font:16px system-ui,sans-serif; margin:32px; color:#172033; background:#f6f8fc}}
main {{max-width:1500px;margin:auto}} h1 {{margin-bottom:8px}}
section {{background:white;padding:20px;border:1px solid #d6deeb;border-radius:10px;margin:20px 0}}
.compare {{overflow:auto}} table.diff {{width:100%;font:13px monospace;border-collapse:collapse}}
.diff td,.diff th {{padding:4px;vertical-align:top}} .diff_header {{background:#e9eef6}}
.diff_add {{background:#c7f3d2}} .diff_sub {{background:#ffd4d4}} .diff_chg {{background:#ffecac}}
li {{margin:8px 0;white-space:pre-wrap}} code {{overflow-wrap:anywhere}} a {{color:#185ac0}}
</style></head><body><main><h1>{title}</h1><p>Review the changes and the actual PDF before approving.</p>
<section><h2>Claims to check</h2>
<p>Check changed skills, employers, dates, qualifications, and achievements against your experience.
These are text differences, not an automated truth check.</p>
<p>New numbers or dates: {escape(', '.join(numbers) or 'None detected')}</p>
<ul>{claims or '<li>No text changes.</li>'}</ul></section>
<section><h2>Original and tailored resume</h2><p>Green: added. Red: removed. Yellow: changed.</p>
<div class="compare">{diff}</div></section>
<section><h2>Approve this version</h2><p><a href="resume.pdf" target="_blank" rel="noopener">Open reviewed PDF</a></p>
<p>After checking the text and PDF, run this command in your terminal:</p><code>{escape(command)}</code>
<p>Changing the original resume, tailored text, or PDF invalidates approval.</p></section>
</main></body></html>"""
    report = out_dir / "index.html"
    report.write_text(html, encoding="utf-8")
    return report, version


def approve_resume(conn: sqlite3.Connection, job: dict, version: str) -> None:
    """Approve only a generated review that still matches the current files."""
    current = resume_version(job)[0]
    if version != current:
        raise ValueError("Resume changed since review. Run workfolio review again.")
    report = config.APP_DIR / "reviews" / current / "index.html"
    if not report.is_file():
        raise ValueError("Generate and inspect a review before approving this version.")
    conn.execute(
        "UPDATE jobs SET resume_approval_hash=?, resume_approved_at=? WHERE url=?",
        (current, datetime.now(timezone.utc).isoformat(), job["url"]),
    )
    conn.commit()
