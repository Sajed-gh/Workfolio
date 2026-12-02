"""Workfolio CLI — the main entry point."""

from __future__ import annotations

import logging
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from workfolio import __version__

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    datefmt="%H:%M:%S",
)

app = typer.Typer(
    name="workfolio",
    help="Workfolio — local job search, resume review, and application tracking.",
    no_args_is_help=True,
)
console = Console()
log = logging.getLogger(__name__)

# Valid pipeline stages (in execution order)
VALID_STAGES = ("discover", "enrich", "score", "tailor", "cover", "pdf")
PIPELINE_STAGE_HELP = (
    f"Pipeline stages to run. Valid: {', '.join(VALID_STAGES)}, all. Defaults to all if omitted."
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _bootstrap() -> None:
    """Common setup: load env, create dirs, init DB."""
    from workfolio.config import ensure_dirs, load_env
    from workfolio.database import init_db

    load_env()
    ensure_dirs()
    init_db()


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"[bold]workfolio[/bold] {__version__}")
        raise typer.Exit()


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

@app.callback()
def main(
    version: bool = typer.Option(
        False, "--version", "-V",
        help="Show version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    """Workfolio — AI-powered end-to-end job application pipeline."""


@app.command()
def init() -> None:
    """Run the first-time setup wizard (profile, resume, search config)."""
    from workfolio.wizard.init import run_wizard

    run_wizard()


@app.command()
def run(
    stages: Optional[list[str]] = typer.Argument(
        None,
        help=PIPELINE_STAGE_HELP,
    ),
    min_score: int = typer.Option(7, "--min-score", help="Minimum fit score for tailor/cover stages."),
    workers: int = typer.Option(1, "--workers", "-w", help="Parallel threads for discovery/enrichment stages."),
    stream: bool = typer.Option(False, "--stream", help="Run stages concurrently (streaming mode)."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview stages without executing."),
    validation: str = typer.Option(
        "normal",
        "--validation",
        help=(
            "Validation strictness for tailor/cover stages. "
            "strict: banned words = errors, judge must pass. "
            "normal: banned words = warnings only (default, recommended for Gemini free tier). "
            "lenient: banned words ignored, LLM judge skipped (fastest, fewest API calls)."
        ),
    ),
) -> None:
    """Run pipeline stages: discover, enrich, score, tailor, cover, pdf."""
    _bootstrap()

    from workfolio.pipeline import run_pipeline

    stage_list = stages if stages else ["all"]

    # Validate stage names
    for s in stage_list:
        if s != "all" and s not in VALID_STAGES:
            console.print(
                f"[red]Unknown stage:[/red] '{s}'. "
                f"Valid stages: {', '.join(VALID_STAGES)}, all"
            )
            raise typer.Exit(code=1)

    # Gate AI stages behind Tier 2
    llm_stages = {"score", "tailor", "cover"}
    if any(s in stage_list for s in llm_stages) or "all" in stage_list:
        from workfolio.config import check_tier
        check_tier(2, "AI scoring/tailoring")

    # Validate the --validation flag value
    valid_modes = ("strict", "normal", "lenient")
    if validation not in valid_modes:
        console.print(
            f"[red]Invalid --validation value:[/red] '{validation}'. "
            f"Choose from: {', '.join(valid_modes)}"
        )
        raise typer.Exit(code=1)

    result = run_pipeline(
        stages=stage_list,
        min_score=min_score,
        dry_run=dry_run,
        stream=stream,
        workers=workers,
        validation_mode=validation,
    )

    if result.get("errors"):
        raise typer.Exit(code=1)


@app.command()
def apply(
    limit: Optional[int] = typer.Option(None, "--limit", "-l", help="Max applications to submit."),
    workers: int = typer.Option(1, "--workers", "-w", help="Number of parallel browser workers."),
    min_score: int = typer.Option(7, "--min-score", help="Minimum fit score for job selection."),
    model: str = typer.Option("haiku", "--model", "-m", help="Claude model name."),
    continuous: bool = typer.Option(False, "--continuous", "-c", help="Run forever, polling for new jobs."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview actions without submitting."),
    headless: bool = typer.Option(False, "--headless", help="Run browsers in headless mode."),
    url: Optional[str] = typer.Option(None, "--url", help="Apply to a specific job URL."),
    gen: bool = typer.Option(False, "--gen", help="Generate prompt file for manual debugging instead of running."),
    mark_applied: Optional[str] = typer.Option(None, "--mark-applied", help="Manually mark a job URL as applied."),
    mark_failed: Optional[str] = typer.Option(None, "--mark-failed", help="Manually mark a job URL as failed (provide URL)."),
    fail_reason: Optional[str] = typer.Option(None, "--fail-reason", help="Reason for --mark-failed."),
    reset_failed: bool = typer.Option(False, "--reset-failed", help="Reset all failed jobs for retry."),
) -> None:
    """Launch auto-apply to submit job applications."""
    _bootstrap()

    from workfolio.config import PROFILE_PATH as _profile_path
    from workfolio.config import check_tier
    from workfolio.database import get_connection

    # --- Utility modes (no Chrome/Claude needed) ---

    if mark_applied or mark_failed or reset_failed:
        from workfolio.application_state import mark_manually, reset_failures
        try:
            if mark_applied:
                mark_manually(get_connection(), mark_applied, "applied")
                console.print(f"Marked as applied: {mark_applied}", style="green", markup=False)
            elif mark_failed:
                mark_manually(get_connection(), mark_failed, "failed", fail_reason)
                console.print(f"Marked as checked failure: {mark_failed}", style="yellow", markup=False)
            else:
                count = reset_failures(get_connection())
                console.print(f"Reset {count} failed job(s) for retry.", style="green")
        except ValueError as exc:
            console.print(str(exc), style="red", markup=False)
            raise typer.Exit(1) from None
        return

    # --- Full apply mode ---

    if not dry_run:
        from workfolio.controls import screening_state
        if not screening_state(get_connection())["approved"]:
            console.print("Review screening answers first: workfolio screening", style="yellow")
            raise typer.Exit(1)

    # Check 1: Tier 3 required (Claude Code CLI + Chrome)
    check_tier(3, "auto-apply")

    # Check 2: Profile exists
    if not _profile_path.exists():
        console.print(
            "[red]Profile not found.[/red]\n"
            "Run [bold]workfolio init[/bold] to create your profile first."
        )
        raise typer.Exit(code=1)

    # Check 3: Tailored resumes exist (skip for --gen with --url)
    if not (gen and url):
        conn = get_connection()
        ready = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE tailored_resume_path IS NOT NULL AND applied_at IS NULL"
        ).fetchone()[0]
        if ready == 0:
            console.print(
                "[red]No tailored resumes ready.[/red]\n"
                "Run [bold]workfolio run score tailor[/bold] first to prepare applications."
            )
            raise typer.Exit(code=1)

    if gen:
        from workfolio.apply.launcher import gen_prompt
        target = url or ""
        if not target:
            console.print("[red]--gen requires --url to specify which job.[/red]")
            raise typer.Exit(code=1)
        prompt_file = gen_prompt(target, min_score=min_score, model=model)
        if not prompt_file:
            console.print("No approved job found for that URL. Run workfolio review first.", style="red")
            raise typer.Exit(code=1)
        mcp_path = _profile_path.parent / ".mcp-apply-0.json"
        console.print(f"[green]Wrote prompt to:[/green] {prompt_file}")
        console.print("\n[bold]Run manually:[/bold]")
        console.print(
            f"  claude --model {model} -p "
            f"--mcp-config {mcp_path} "
            f"--permission-mode bypassPermissions < {prompt_file}"
        )
        return

    from workfolio.review import is_approved
    candidates = get_connection().execute(
        "SELECT * FROM jobs WHERE tailored_resume_path IS NOT NULL AND applied_at IS NULL"
    ).fetchall()
    if not any(is_approved(dict(row)) for row in candidates):
        console.print("No approved resume versions ready. Run workfolio review first.", style="yellow")
        raise typer.Exit(1)

    from workfolio.apply.launcher import main as apply_main

    effective_limit = limit if limit is not None else (0 if continuous else 1)

    console.print("\n[bold blue]Launching Auto-Apply[/bold blue]")
    console.print(f"  Limit:    {'unlimited' if continuous else effective_limit}")
    console.print(f"  Workers:  {workers}")
    console.print(f"  Model:    {model}")
    console.print(f"  Headless: {headless}")
    console.print(f"  Dry run:  {dry_run}")
    if url:
        console.print(f"  Target:   {url}")
    console.print()

    apply_main(
        limit=effective_limit,
        target_url=url,
        min_score=min_score,
        headless=headless,
        model=model,
        dry_run=dry_run,
        continuous=continuous,
        workers=workers,
    )


@app.command()
def screening(
    url: Optional[str] = typer.Option(None, "--url", help="Scope an answer to a specific stored job."),
    question: Optional[str] = typer.Option(None, "--question", help="Exact question to save an answer for."),
    answer: Optional[str] = typer.Option(None, "--answer", help="Your factual answer."),
    approve: Optional[str] = typer.Option(None, "--approve", help="Approve the displayed screening version."),
) -> None:
    """Review the answer bank and unanswered screening questions."""
    _bootstrap()
    from rich.text import Text

    from workfolio.controls import approve_answers, save_answer, screening_state
    from workfolio.database import get_connection
    conn = get_connection()
    try:
        if question is not None or answer is not None:
            save_answer(conn, question, answer, url)
        if approve:
            approve_answers(conn, approve)
        state = screening_state(conn, job_url=url)
    except ValueError as exc:
        console.print(str(exc), style="red", markup=False)
        raise typer.Exit(1) from None
    table = Table("Question", "Answer", "Source")
    for row in state["answers"]:
        table.add_row(Text(row["question"]), Text(row["answer"] or "Needs an answer"), Text(row["source"]))
    if not url:
        for row in state["job_answers"]:
            table.add_row(Text(row["question"]), Text(row["answer"]), Text("Job: " + row["job_url"]))
    for row in state["pending"]:
        table.add_row(Text(row["question"]), "Unanswered", Text(row["job_url"] or ""))
    console.print(table)
    console.print("Approved" if state["approved"] else "Review required before real submissions")
    console.print(f"Version: {state['version']}", markup=False)


@app.command()
def policy(file: Optional[str] = typer.Option(None, "--file", help="JSON policy file to save.")) -> None:
    """Configure daily limits and hard eligibility filters."""
    _bootstrap()
    import json
    from pathlib import Path

    from workfolio.controls import policy as read_policy
    from workfolio.controls import save_policy, spending_summary
    from workfolio.database import get_connection
    try:
        conn = get_connection()
        if file:
            save_policy(conn, json.loads(Path(file).read_text()))
        console.print_json(data={"policy": read_policy(conn), "today": spending_summary(conn)})
    except (OSError, ValueError) as exc:
        console.print(str(exc), markup=False, style="red")
        raise typer.Exit(1) from None


@app.command()
def eligibility(
    url: str = typer.Argument(..., help="Exact stored job URL."),
    approve: Optional[str] = typer.Option(None, "--approve", help="Approve unresolved eligibility for this fingerprint."),
    reason: str = typer.Option("", "--reason", help="Evidence supporting eligibility."),
) -> None:
    """Inspect a job's hard filters and resolve missing eligibility information."""
    _bootstrap()
    from workfolio.controls import approve_eligibility
    from workfolio.controls import eligibility as evaluate
    from workfolio.database import get_connection
    conn = get_connection()
    row = conn.execute("SELECT * FROM jobs WHERE url=?", (url,)).fetchone()
    if row is None:
        console.print("No job found for that URL.", style="red")
        raise typer.Exit(1)
    try:
        if approve:
            approve_eligibility(conn, dict(row), reason, approve)
        console.print_json(data=evaluate(conn, dict(row)))
    except ValueError as exc:
        console.print(str(exc), markup=False, style="red")
        raise typer.Exit(1) from None


@app.command("import-job")
def import_job_command(
    url: str = typer.Argument(..., help="Public job posting URL."),
    prepare: bool = typer.Option(False, "--prepare", help="Score and prepare materials for only this job."),
    title: Optional[str] = typer.Option(None, "--title"),
    company: Optional[str] = typer.Option(None, "--company"),
    min_score: int = typer.Option(7, "--min-score", min=1, max=10),
) -> None:
    """Import and enrich a specific opportunity, with optional targeted preparation."""
    _bootstrap()
    from workfolio.database import get_connection
    from workfolio.importer import import_job, prepare_job
    try:
        result = import_job(get_connection(), url, title, company)
        console.print_json(data=result)
        if prepare:
            from workfolio.config import check_tier
            check_tier(2, "job preparation")
            console.print_json(data=prepare_job(result["job"]["url"], min_score))
    except (ValueError, RuntimeError) as exc:
        console.print(str(exc), markup=False, style="red")
        raise typer.Exit(1) from None


@app.command()
def recover(apply: bool = typer.Option(False, "--apply", help="Hold interrupted attempts for manual review.")) -> None:
    """Inspect dead workers and recover their jobs without resubmitting."""
    _bootstrap()
    from workfolio.database import get_connection
    from workfolio.operations import recover as do_recover
    from workfolio.operations import recoverable
    rows = do_recover(get_connection()) if apply else recoverable(get_connection())
    table = Table("Job", "Last heartbeat", "Recovery")
    for row in rows:
        table.add_row(row["url"], row["heartbeat_at"] or row["last_attempted_at"] or "Unknown",
                      "Held for review" if apply else "Dead or stale worker")
    console.print(table)
    console.print("Recovery never automatically retries an uncertain submission.")


@app.command()
def analytics() -> None:
    """Compare application outcomes and recorded costs by source."""
    _bootstrap()
    from workfolio.database import get_connection
    from workfolio.operations import analytics as get_analytics
    data = get_analytics(get_connection())
    table = Table("Source", "Submitted", "Verified", "Interviews", "Offers", "Interview rate", "Cost / verified")
    for row in data["sources"]:
        table.add_row(row["source"], str(row["submitted"]), str(row["verified"]), str(row["interviews"]), str(row["offers"]),
                      f"{row['interview_rate']:.1%}", f"${row['cost_per_verified']:.2f}" if row["cost_per_verified"] is not None else "—")
    console.print(table)
    console.print(f"Recorded spend: ${data['total_spend_usd']:.2f}. Includes estimates: {data['has_estimates']}.")


@app.command("export")
def export_command(output: str, format: str = typer.Option("csv", "--format", help="csv or json")) -> None:
    """Export application history and notes."""
    _bootstrap()
    from pathlib import Path

    from workfolio.database import get_connection
    from workfolio.operations import export_applications
    try:
        console.print(str(export_applications(get_connection(), Path(output), format)), markup=False)
    except (OSError, ValueError) as exc:
        console.print(str(exc), markup=False, style="red")
        raise typer.Exit(1) from None


@app.command()
def backup(output: str, include_secrets: bool = typer.Option(False, "--include-secrets")) -> None:
    """Back up the database and documents; credentials are excluded by default."""
    _bootstrap()
    from pathlib import Path

    from workfolio.database import get_connection
    from workfolio.operations import backup as create_backup
    try:
        console.print(str(create_backup(get_connection(), Path(output), include_secrets)), markup=False)
    except (OSError, ValueError) as exc:
        console.print(str(exc), markup=False, style="red")
        raise typer.Exit(1) from None


@app.command()
def restore(archive: str, destination: str = typer.Option(..., "--destination", help="New data directory to create.")) -> None:
    """Restore a backup into a new directory; existing workspaces are never overwritten."""
    from pathlib import Path

    from workfolio.operations import restore as restore_backup
    try:
        console.print(str(restore_backup(Path(archive), Path(destination))), markup=False)
        console.print("Restored. Select this directory with WORKFOLIO_DIR; review resume versions before applying.")
    except Exception as exc:
        console.print(f"Restore failed: {type(exc).__name__}. Check the archive and destination.", markup=False, style="red")
        raise typer.Exit(1) from None


@app.command()
def web(
    port: int = typer.Option(8765, "--port", min=1024, max=65535, help="Local interface port."),
    no_open: bool = typer.Option(False, "--no-open", help="Start the interface without opening a browser."),
) -> None:
    """Open the local web workspace for all Workfolio workflows."""
    from workfolio.web.server import serve

    try:
        serve(port=port, open_browser=not no_open)
    except OSError as exc:
        console.print(f"Could not start the local interface: {exc}", markup=False, style="red")
        raise typer.Exit(1) from None


@app.command()
def analyze(
    target_role: Optional[str] = typer.Option(None, "--target-role", help="Optional role to focus the assessment."),
    ai: bool = typer.Option(False, "--ai", help="Send redacted resume and relevant profile context to your configured LLM."),
    no_open: bool = typer.Option(False, "--no-open", help="Generate reports without opening a browser."),
    output: Optional[str] = typer.Option(None, "--output", help="Directory for the HTML and JSON reports."),
) -> None:
    """Assess resume and profile quality without changing the original documents."""
    import uuid
    import webbrowser
    from pathlib import Path

    from workfolio import config
    from workfolio.analysis import add_ai_review, analyze_documents, write_report

    try:
        resume = config.RESUME_PATH.read_text(encoding="utf-8")
        profile = config.load_profile()
        report = analyze_documents(resume, profile, target_role)
    except (OSError, ValueError) as exc:
        console.print("Could not read resume.txt and profile.json. Run workfolio init or correct those files.", style="red")
        log.debug("Analysis input error: %s", type(exc).__name__)
        raise typer.Exit(1) from None
    if ai:
        console.print("AI review sends redacted resume text and relevant profile context to your configured LLM provider.")
        try:
            config.load_env()
            from workfolio.llm import get_client
            client = get_client()
        except Exception:
            report["ai_status"] = "AI review unavailable; configure an LLM provider. Local checks completed."
        else:
            add_ai_review(report, resume, profile, client)
    directory = Path(output) if output else config.APP_DIR / "analysis" / uuid.uuid4().hex
    try:
        path = write_report(report, directory)
    except OSError:
        console.print("Could not write analysis reports. Choose a writable --output directory.", style="red")
        raise typer.Exit(1) from None
    counts = {priority: sum(f["priority"] == priority for f in report["findings"])
              for priority in ("high", "medium", "low")}
    console.print(f"Analysis complete: {counts['high']} high, {counts['medium']} medium, {counts['low']} low priority findings.")
    console.print(f"Report: {path.resolve()}", markup=False)
    console.print(f"JSON: {(directory / 'analysis.json').resolve()}", markup=False)
    if ai:
        console.print(report["ai_status"], markup=False)
    if not no_open:
        webbrowser.open(path.resolve().as_uri())


@app.command()
def review(
    url: Optional[str] = typer.Argument(None, help="Exact job URL to review; omit to list resumes."),
    approve: Optional[str] = typer.Option(None, "--approve", help="Approve the version shown in a review report."),
    no_open: bool = typer.Option(False, "--no-open", help="Write the report without opening a browser."),
) -> None:
    """Compare resumes and approve an exact version before auto-apply."""
    _bootstrap()
    import webbrowser

    from workfolio.database import get_connection
    from workfolio.review import approve_resume, generate_review, is_approved

    conn = get_connection()
    if not url:
        if approve:
            console.print("--approve requires an exact job URL.", style="red")
            raise typer.Exit(1)
        jobs = conn.execute(
            "SELECT * FROM jobs WHERE tailored_resume_path IS NOT NULL AND applied_at IS NULL "
            "ORDER BY fit_score DESC, url"
        ).fetchall()
        table = Table("Job", "Resume review", "URL")
        for row in jobs:
            job = dict(row)
            table.add_row(job["title"] or "Untitled", "Approved" if is_approved(job) else "Review required", job["url"])
        console.print(table)
        console.print("Run workfolio review <URL> to compare and approve a resume.")
        return
    row = conn.execute("SELECT * FROM jobs WHERE url=?", (url,)).fetchone()
    if row is None:
        console.print("No job found for that exact URL.", style="red")
        raise typer.Exit(1)
    try:
        if approve:
            approve_resume(conn, dict(row), approve)
            console.print("Resume version approved. It is now eligible for auto-apply.", style="green")
        else:
            path, _ = generate_review(dict(row))
            console.print(f"Review written to {path}", markup=False)
            if not no_open:
                webbrowser.open(path.resolve().as_uri())
    except (OSError, ValueError) as exc:
        console.print(f"Cannot review resume: {exc}", markup=False, style="red")
        raise typer.Exit(1) from None


@app.command()
def duplicates(
    url: Optional[str] = typer.Argument(None, help="Exact job URL; omit to inspect all duplicate listings."),
    separate: Optional[str] = typer.Option(None, "--separate", help="Other job URL to mark as a separate opening."),
    recheck: Optional[str] = typer.Option(None, "--recheck", help="Restore duplicate checks against this other job URL."),
    reason: Optional[str] = typer.Option(None, "--reason", help="Why these likely duplicates are separate openings."),
) -> None:
    """Explain duplicate matches and resolve false positives before applying."""
    _bootstrap()
    from rich.text import Text

    from workfolio.database import get_connection
    from workfolio.duplicates import DuplicateIndex, mark_separate, restore_check

    conn = get_connection()
    try:
        if recheck:
            if not url or separate:
                raise ValueError("--recheck requires a job URL and cannot be combined with --separate.")
            restore_check(conn, url, recheck)
            console.print("Duplicate checks restored for these listings.", style="green")
        if separate:
            if not url:
                raise ValueError("--separate requires an exact job URL.")
            mark_separate(conn, url, separate, reason or "")
            console.print("These likely matches are recorded as separate openings.", style="green")
        listings = DuplicateIndex(conn).listings(url)
    except ValueError as exc:
        console.print(str(exc), style="red", markup=False)
        raise typer.Exit(1) from None
    table = Table("Job", "Matching listing", "Confidence", "Why", "Application guard")
    for job in listings:
        for match in job["matches"]:
            table.add_row(Text(job["url"]), Text(match["url"]), Text(match["confidence"]), Text(match["reason"]),
                          "Separate opening" if match["dismissed"] else "Blocked" if match["blocking"] else "Flagged")
    if listings:
        console.print(table)
    else:
        console.print("No duplicate matches found with the available job metadata.")
    console.print("Applied, active, or uncertain matching attempts block repeat submissions. "
                  "Likely matches can be marked separate with --separate OTHER_URL --reason TEXT.")


@app.command()
def applications(
    url: Optional[str] = typer.Argument(None, help="Exact job URL; omit to list tracked applications."),
    retry: bool = typer.Option(False, "--retry", help="Release a needs-review job after checking it was not submitted."),
    set_stage: Optional[str] = typer.Option(None, "--set-stage", help="submitted, interview, offer, rejected, or withdrawn."),
    note: Optional[str] = typer.Option(None, "--note", help="Append a note to the application's history."),
    follow_up: Optional[str] = typer.Option(None, "--follow-up", help="Set a local follow-up date: YYYY-MM-DD."),
    clear_follow_up: bool = typer.Option(False, "--clear-follow-up", help="Complete or remove the follow-up reminder."),
    stage: Optional[str] = typer.Option(None, "--stage", help="Filter by outcome stage."),
    due: bool = typer.Option(False, "--due", help="Show follow-ups due today or overdue."),
) -> None:
    """Track outcomes, notes, follow-ups, and submission evidence."""
    _bootstrap()
    from rich.text import Text

    from workfolio.database import get_connection
    from workfolio.tracker import history, list_applications, update_application

    conn = get_connection()
    editing = set_stage is not None or note is not None or follow_up is not None or clear_follow_up
    if (retry or editing) and not url:
        console.print("Updates require an exact job URL.", style="red")
        raise typer.Exit(1)
    if retry and (editing or stage is not None or due):
        console.print("Run --retry separately from tracker updates and filters.", style="red")
        raise typer.Exit(1)
    if editing and (stage is not None or due):
        console.print("Run tracker updates separately from list filters.", style="red")
        raise typer.Exit(1)
    if retry:
        from workfolio.application_state import retry_reviewed
        try:
            retry_reviewed(conn, url)
        except ValueError as exc:
            console.print(str(exc), style="red", markup=False)
            raise typer.Exit(1) from None
        console.print("Job released for retry. Resume approval is still required.", style="green")
        return
    try:
        if editing:
            update_application(conn, url, stage=set_stage, note=note, follow_up=follow_up,
                               clear_follow_up=clear_follow_up)
            console.print("Application tracker updated.", style="green")
        rows = list_applications(conn, url=url, stage=stage, due=due)
    except ValueError as exc:
        console.print(str(exc), markup=False, style="red")
        raise typer.Exit(1) from None
    if not rows:
        console.print("No matching applications or follow-ups found.")
        return
    table = Table("Job", "Outcome", "Submission", "Follow-up", "URL")
    for row in rows:
        reminder = row["follow_up_date"] or "—"
        if row["follow_up_due"]:
            reminder += " (due)"
        table.add_row(Text(row["title"] or "Untitled"), Text(row["outcome_stage"]),
                      Text(row["apply_status"] or "Not recorded"), Text(reminder), Text(row["url"]))
    console.print(table)
    if url:
        row = rows[0]
        console.print(f"Evidence receipt: {row['application_evidence_path'] or 'No evidence captured'}", markup=False)
        timeline = Table("When (UTC)", "Event", "Details")
        if row["applied_at"]:
            timeline.add_row(Text(row["applied_at"]), "submitted", "Submission recorded")
        for event in history(conn, url):
            timeline.add_row(Text(event["created_at"]), Text(event["kind"]), Text(event["content"]))
        console.print(timeline)
    console.print("Use --due to check local reminders. Needs-review submissions require evidence review before retrying.")


@app.command()
def status() -> None:
    """Show pipeline statistics from the database."""
    _bootstrap()

    from workfolio.database import get_stats

    stats = get_stats()

    console.print("\n[bold]Workfolio Pipeline Status[/bold]\n")

    # Summary table
    summary = Table(title="Pipeline Overview", show_header=True, header_style="bold cyan")
    summary.add_column("Metric", style="bold")
    summary.add_column("Count", justify="right")

    summary.add_row("Total jobs discovered", str(stats["total"]))
    summary.add_row("With full description", str(stats["with_description"]))
    summary.add_row("Pending enrichment", str(stats["pending_detail"]))
    summary.add_row("Enrichment errors", str(stats["detail_errors"]))
    summary.add_row("Scored by LLM", str(stats["scored"]))
    summary.add_row("Pending scoring", str(stats["unscored"]))
    summary.add_row("Tailored resumes", str(stats["tailored"]))
    summary.add_row("Pending tailoring (7+)", str(stats["untailored_eligible"]))
    summary.add_row("Cover letters", str(stats["with_cover_letter"]))
    summary.add_row("Pending resume review", str(stats["pending_resume_review"]))
    summary.add_row("Ready to apply", str(stats["ready_to_apply"]))
    summary.add_row("Listings blocked by duplicates", str(stats["duplicate_blocked"]))
    summary.add_row("Submission needs review", str(stats["needs_review"]))
    summary.add_row("Applied", str(stats["applied"]))
    summary.add_row("Apply errors", str(stats["apply_errors"]))

    console.print(summary)

    from workfolio.database import get_connection
    from workfolio.tracker import summary as tracker_summary
    outcomes = tracker_summary(get_connection())
    progress = Table("Application outcome", "Count")
    for stage, count in outcomes["by_stage"].items():
        progress.add_row(stage.capitalize(), str(count))
    progress.add_row("Follow-ups due", str(outcomes["follow_ups_due"]))
    console.print(progress)

    # Score distribution
    if stats["score_distribution"]:
        dist_table = Table(title="\nScore Distribution", show_header=True, header_style="bold yellow")
        dist_table.add_column("Score", justify="center")
        dist_table.add_column("Count", justify="right")
        dist_table.add_column("Bar")

        max_count = max(count for _, count in stats["score_distribution"]) or 1
        for score, count in stats["score_distribution"]:
            bar_len = int(count / max_count * 30)
            if score >= 7:
                color = "green"
            elif score >= 5:
                color = "yellow"
            else:
                color = "red"
            bar = f"[{color}]{'=' * bar_len}[/{color}]"
            dist_table.add_row(str(score), str(count), bar)

        console.print(dist_table)

    # By site
    if stats["by_site"]:
        site_table = Table(title="\nJobs by Source", show_header=True, header_style="bold magenta")
        site_table.add_column("Site")
        site_table.add_column("Count", justify="right")

        for site, count in stats["by_site"]:
            site_table.add_row(site or "Unknown", str(count))

        console.print(site_table)

    console.print()


@app.command()
def dashboard() -> None:
    """Generate and open the HTML dashboard in your browser."""
    _bootstrap()

    from workfolio.view import open_dashboard

    open_dashboard()


@app.command()
def doctor() -> None:
    """Check your setup and diagnose missing requirements."""
    import shutil

    from workfolio.config import (
        PROFILE_PATH,
        RESUME_PATH,
        RESUME_PDF_PATH,
        SEARCH_CONFIG_PATH,
        get_chrome_path,
        load_env,
    )

    load_env()

    ok_mark = "[green]OK[/green]"
    fail_mark = "[red]MISSING[/red]"
    warn_mark = "[yellow]WARN[/yellow]"

    results: list[tuple[str, str, str]] = []  # (check, status, note)

    # --- Tier 1 checks ---
    # Profile
    if PROFILE_PATH.exists():
        results.append(("profile.json", ok_mark, str(PROFILE_PATH)))
    else:
        results.append(("profile.json", fail_mark, "Run 'workfolio init' to create"))

    # Resume
    if RESUME_PATH.exists():
        results.append(("resume.txt", ok_mark, str(RESUME_PATH)))
    elif RESUME_PDF_PATH.exists():
        results.append(("resume.txt", warn_mark, "Only PDF found — plain-text needed for AI stages"))
    else:
        results.append(("resume.txt", fail_mark, "Run 'workfolio init' to add your resume"))

    # Search config
    if SEARCH_CONFIG_PATH.exists():
        results.append(("searches.yaml", ok_mark, str(SEARCH_CONFIG_PATH)))
    else:
        results.append(("searches.yaml", warn_mark, "Will use example config — run 'workfolio init'"))

    # jobspy (discovery dep installed separately)
    try:
        import jobspy  # noqa: F401
        results.append(("python-jobspy", ok_mark, "Job board scraping available"))
    except ImportError:
        results.append(("python-jobspy", warn_mark,
                        "pip install --no-deps python-jobspy && pip install pydantic tls-client requests markdownify regex"))

    # --- Tier 2 checks ---
    import os
    has_gemini = bool(os.environ.get("GEMINI_API_KEY"))
    has_openai = bool(os.environ.get("OPENAI_API_KEY"))
    has_local = bool(os.environ.get("LLM_URL"))
    if has_gemini:
        model = os.environ.get("LLM_MODEL", "gemini-2.0-flash")
        results.append(("LLM API key", ok_mark, f"Gemini ({model})"))
    elif has_openai:
        model = os.environ.get("LLM_MODEL", "gpt-4o-mini")
        results.append(("LLM API key", ok_mark, f"OpenAI ({model})"))
    elif has_local:
        results.append(("LLM API key", ok_mark, f"Local: {os.environ.get('LLM_URL')}"))
    else:
        results.append(("LLM API key", fail_mark,
                        "Save your API key in Profile & setup → API keys & runtime"))

    # --- Tier 3 checks ---
    # Claude Code CLI
    claude_bin = shutil.which("claude")
    if claude_bin:
        results.append(("Claude Code CLI", ok_mark, claude_bin))
    else:
        results.append(("Claude Code CLI", fail_mark,
                        "Install from https://claude.ai/code (needed for auto-apply)"))

    # Chrome
    try:
        chrome_path = get_chrome_path()
        results.append(("Chrome/Chromium", ok_mark, chrome_path))
    except FileNotFoundError:
        results.append(("Chrome/Chromium", fail_mark,
                        "Install Chrome or set CHROME_PATH env var (needed for auto-apply)"))

    # Node.js / npx (for Playwright MCP)
    npx_bin = shutil.which("npx")
    if npx_bin:
        results.append(("Node.js (npx)", ok_mark, npx_bin))
    else:
        results.append(("Node.js (npx)", fail_mark,
                        "Install Node.js 18+ from nodejs.org (needed for auto-apply)"))

    # CapSolver (optional)
    capsolver = os.environ.get("CAPSOLVER_API_KEY")
    if capsolver:
        results.append(("CapSolver API key", ok_mark, "CAPTCHA solving enabled"))
    else:
        results.append(("CapSolver API key", "[dim]optional[/dim]",
                        "Save your CapSolver key in Profile & setup → API keys & runtime"))

    # --- Render results ---
    console.print()
    console.print("[bold]Workfolio Doctor[/bold]\n")

    col_w = max(len(r[0]) for r in results) + 2
    for check, status, note in results:
        pad = " " * (col_w - len(check))
        console.print(f"  {check}{pad}{status}  [dim]{note}[/dim]")

    console.print()

    # Tier summary
    from workfolio.config import TIER_LABELS, get_tier
    tier = get_tier()
    console.print(f"[bold]Current tier: Tier {tier} — {TIER_LABELS[tier]}[/bold]")

    if tier == 1:
        console.print("[dim]  → Tier 2 unlocks: scoring, tailoring, cover letters (needs LLM API key)[/dim]")
        console.print("[dim]  → Tier 3 unlocks: auto-apply (needs Claude Code CLI + Chrome + Node.js)[/dim]")
    elif tier == 2:
        console.print("[dim]  → Tier 3 unlocks: auto-apply (needs Claude Code CLI + Chrome + Node.js)[/dim]")

    console.print()


if __name__ == "__main__":
    app()
