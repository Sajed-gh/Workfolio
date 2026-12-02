import json
import sqlite3
from pathlib import Path

import pytest

from workfolio import config
from workfolio.database import close_connection, init_db
from workfolio.review import approve_resume, generate_review, is_approved, resume_version


@pytest.fixture
def application_profile():
    """Fictional, complete answers for application workflow tests."""
    profile = json.loads((Path(__file__).parents[1] / "profile.example.json").read_text())
    profile["personal"].update(full_name="Jane Smith", preferred_name="Jane", country="United States")
    profile["work_authorization"]["legally_authorized_to_work"] = True
    profile["compensation"]["salary_expectation"] = "90000"
    profile["experience"]["years_of_experience_total"] = "3"
    return profile


@pytest.fixture
def review_job(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    monkeypatch.setattr(config, "RESUME_PATH", tmp_path / "original.txt")
    monkeypatch.setattr(config, "APPLY_WORKER_DIR", tmp_path / "workers")
    config.RESUME_PATH.write_text("Jane Smith\nEngineer at Example, 2020\nPython\n")
    path = tmp_path / "tailored.txt"
    path.write_text("Jane Smith\nSenior Engineer at Example, 2021\nPython and Rust\nImproved speed 30%\n<script>alert(1)</script>")
    path.with_suffix(".pdf").write_bytes(b"%PDF-1.4 test version")
    db = tmp_path / "jobs.db"
    monkeypatch.setattr(config, "DB_PATH", db)
    conn = init_db(db)
    conn.execute("INSERT INTO jobs (url,title,tailored_resume_path,fit_score) VALUES (?,?,?,?)",
                 ("https://example.com/job", "Engineer <test>", str(path), 9))
    conn.commit()
    yield conn, dict(conn.execute("SELECT * FROM jobs").fetchone())
    close_connection(db)


def approved_job(conn, job):
    _, version = generate_review(job)
    approve_resume(conn, job, version)
    return dict(conn.execute("SELECT * FROM jobs WHERE url=?", (job["url"],)).fetchone())


def test_existing_database_gets_approval_columns(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE jobs (url TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO jobs VALUES ('existing')")
    conn.commit()
    conn.close()
    migrated = init_db(path)
    assert dict(migrated.execute("SELECT * FROM jobs").fetchone())["resume_approval_hash"] is None
    close_connection(path)


def test_review_shows_diff_claims_and_escaped_content(review_job):
    _, job = review_job
    report, version = generate_review(job)
    html = report.read_text()
    assert "Original resume" in html and "Tailored resume" in html
    assert "2021" in html and "30%" in html and "Rust" in html
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert version in html and "--approve" in html
    assert (report.parent / "resume.pdf").read_bytes() == Path(job["tailored_resume_path"]).with_suffix(".pdf").read_bytes()


def test_approval_requires_generated_report(review_job):
    conn, job = review_job
    assert not is_approved(job)
    with pytest.raises(ValueError, match="Generate and inspect"):
        approve_resume(conn, job, resume_version(job)[0])
    assert is_approved(approved_job(conn, job))


@pytest.mark.parametrize("changed", ["original", "text", "pdf"])
def test_any_document_change_invalidates_approval(review_job, changed):
    conn, job = review_job
    job = approved_job(conn, job)
    old_version = job["resume_approval_hash"]
    path = {"original": config.RESUME_PATH, "text": Path(job["tailored_resume_path"]),
            "pdf": Path(job["tailored_resume_path"]).with_suffix(".pdf")}[changed]
    path.write_bytes(path.read_bytes() + b" changed")
    assert not is_approved(job)
    with pytest.raises(ValueError, match="changed since review"):
        approve_resume(conn, job, old_version)


@pytest.mark.parametrize("suffix", [".txt", ".pdf"])
def test_missing_files_fail_closed(review_job, suffix):
    conn, job = review_job
    job = approved_job(conn, job)
    Path(job["tailored_resume_path"]).with_suffix(suffix).unlink()
    assert not is_approved(job)


def test_approval_does_not_transfer_to_another_job(review_job):
    conn, job = review_job
    job = approved_job(conn, job)
    job["url"] = "https://example.com/other"
    assert not is_approved(job)


def test_prompt_uses_isolated_approved_snapshot(review_job, monkeypatch, application_profile):
    from workfolio.apply.prompt import build_prompt
    conn, job = review_job
    conn.execute("UPDATE jobs SET site = 'Example'")
    conn.commit()
    job["site"] = "Example"
    profile = application_profile
    from workfolio.controls import screening_state, approve_answers
    approve_answers(conn, screening_state(conn, profile)["version"], profile)
    monkeypatch.setattr(config, "load_env", lambda: None)
    monkeypatch.setattr(config, "load_profile", lambda: profile)
    monkeypatch.setattr(config, "load_search_config", lambda: {})
    monkeypatch.setattr(config, "load_blocked_sso", lambda: [])
    with pytest.raises(ValueError, match="review required"):
        build_prompt(job, "unreviewed text")
    job = approved_job(conn, job)
    result = build_prompt(job, "unreviewed text")
    assert "unreviewed text" not in result
    assert "Python and Rust" in result
    copies = list(config.APPLY_WORKER_DIR.glob("approved-*/*_Resume.pdf"))
    assert len(copies) == 1
    expected = copies[0].read_bytes()
    build_prompt(job, "")
    assert len(list(config.APPLY_WORKER_DIR.glob("approved-*/*_Resume.pdf"))) == 2
    Path(job["tailored_resume_path"]).with_suffix(".pdf").write_bytes(b"new pdf")
    assert copies[0].read_bytes() == expected
    with pytest.raises(ValueError, match="review required"):
        build_prompt(job, "")


def test_queue_skips_unapproved_and_blocks_target(review_job, monkeypatch):
    from workfolio.apply import launcher
    conn, job = review_job
    monkeypatch.setattr(launcher, "get_connection", lambda: conn)
    monkeypatch.setattr(launcher, "_load_blocked", lambda: (set(), []))
    monkeypatch.setattr(config, "is_manual_ats", lambda url: False)
    assert launcher.acquire_job(target_url=job["url"]) is None
    conn.execute("INSERT INTO jobs (url,title,tailored_resume_path,fit_score) VALUES (?,?,?,?)",
                 ("https://example.com/unapproved", "Higher score", job["tailored_resume_path"], 10))
    conn.commit()
    approved_job(conn, job)
    assert launcher.acquire_job()["url"] == job["url"]
    assert launcher.acquire_job() is None


@pytest.fixture
def apply_runtime(review_job, monkeypatch, application_profile):
    """Exercise real queue, prompt, result parsing, and persistence without a browser/LLM."""
    from workfolio.apply import launcher
    conn, job = review_job
    conn.execute("UPDATE jobs SET site = 'Example', company='Example'")
    conn.commit()
    job["site"] = "Example"
    job["company"] = "Example"
    profile = application_profile
    from workfolio.controls import screening_state, approve_answers
    approve_answers(conn, screening_state(conn, profile)["version"], profile)
    monkeypatch.setattr(config, "load_env", lambda: None)
    monkeypatch.setattr(config, "load_profile", lambda: profile)
    monkeypatch.setattr(config, "load_search_config", lambda: {})
    monkeypatch.setattr(config, "load_blocked_sso", lambda: [])
    monkeypatch.setattr(config, "is_manual_ats", lambda url: False)
    monkeypatch.setattr(config, "LOG_DIR", config.APP_DIR / "logs")
    config.LOG_DIR.mkdir()
    monkeypatch.setattr(launcher, "get_connection", lambda: conn)
    monkeypatch.setattr(launcher, "_load_blocked", lambda: (set(), []))
    monkeypatch.setattr(launcher, "reset_worker_dir", lambda worker_id: config.APP_DIR)
    monkeypatch.setattr(launcher, "launch_chrome", lambda *args, **kwargs: object())
    monkeypatch.setattr(launcher, "cleanup_worker", lambda *args: None)
    calls = []
    output = {"result": "RESULT:DRY_RUN", "confirmed": True}
    monkeypatch.setattr(launcher, "capture_baseline", lambda port: set())

    def evidence(port, job, directory, baseline):
        directory.mkdir(parents=True)
        (directory / "confirmation.png").write_bytes(b"test screenshot")
        from workfolio.apply.verification import save_receipt
        return save_receipt(job, directory, [{
            "url": "https://example.com/confirmation", "new_state": output["confirmed"],
            "text": f"Your application has been received.\n{job['title']}\nExample",
            "screenshot": "confirmation.png",
        }])

    monkeypatch.setattr(launcher, "capture_evidence", evidence)

    class AgentProcess:
        returncode = 0

        def __init__(self, cmd, **kwargs):
            import io
            self.returncode = output.get("returncode", 0)
            self.stdin = io.StringIO()
            self.stdout = [json.dumps({"type": "result", "result": output["result"]})]
            calls.append(cmd)

        def wait(self, timeout):
            return self.returncode

    monkeypatch.setattr(launcher.subprocess, "Popen", AgentProcess)
    launcher._stop_event.clear()
    launcher.init_worker(0)
    yield launcher, conn, job, calls, output
    launcher._stop_event.clear()


@pytest.mark.parametrize("suffix", [".txt", ".pdf"])
def test_review_to_queue_blocks_modified_documents(apply_runtime, suffix):
    launcher, conn, job, calls, _ = apply_runtime
    assert launcher.worker_loop(target_url=job["url"]) == (0, 0)
    assert not calls
    approved_job(conn, job)
    path = Path(job["tailored_resume_path"]).with_suffix(suffix)
    path.write_bytes(path.read_bytes() + b" modified")
    assert launcher.worker_loop(target_url=job["url"]) == (0, 0)
    assert not calls
    approved_job(conn, job)
    assert launcher.worker_loop(target_url=job["url"], dry_run=True) == (0, 0)
    assert len(calls) == 1


@pytest.mark.parametrize("result", ["RESULT:DRY_RUN", "RESULT:APPLIED", "RESULT:FAILED:captcha"])
def test_dry_run_preserves_submission_and_retry_state(apply_runtime, result):
    launcher, conn, job, calls, output = apply_runtime
    approved_job(conn, job)
    conn.execute("UPDATE jobs SET apply_attempts=1 WHERE url=?", (job["url"],))
    conn.commit()
    output["result"] = result
    assert launcher.worker_loop(limit=3, dry_run=True) == (0, 0)
    row = dict(conn.execute("SELECT * FROM jobs").fetchone())
    assert row["apply_status"] == "dry_run"
    assert row["applied_at"] is None
    assert row["apply_attempts"] == 1
    assert row["agent_id"] is None
    assert len(calls) == 1  # no repeated previews when limit exceeds queue length
    assert "mcp__gmail__send_email" in calls[0][calls[0].index("--disallowedTools") + 1]
    assert launcher.get_state(0).jobs_applied == 0
    # Preview leaves the job eligible for an actual submission in a later run.
    output["result"] = "RESULT:APPLIED"
    assert launcher.worker_loop(limit=1) == (1, 0)
    row = dict(conn.execute("SELECT * FROM jobs").fetchone())
    assert row["apply_status"] == "applied"
    assert row["applied_at"] is not None
    assert row["apply_attempts"] == 1
    assert len(calls) == 2


def test_preview_code_cannot_count_as_real_submission(apply_runtime):
    launcher, conn, job, _, _ = apply_runtime
    approved_job(conn, job)
    assert launcher.worker_loop() == (0, 1)
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["applied_at"] is None
    assert row["apply_status"] == "failed"


def test_dry_run_prompt_has_no_submission_or_email_instructions(apply_runtime):
    launcher, conn, job, _, _ = apply_runtime
    job = approved_job(conn, job)
    preview = launcher.prompt_mod.build_prompt(job, "", dry_run=True)
    assert "RESULT:DRY_RUN" in preview
    assert "RESULT:APPLIED" not in preview
    assert "send_email with subject" not in preview
    assert "Do NOT send email" in preview
    assert "11. Do NOT submit." in preview
    assert "Act decisively. Submit the application." not in preview


def test_changed_resume_after_queue_acquisition_never_starts_agent(apply_runtime):
    launcher, conn, job, calls, _ = apply_runtime
    approved_job(conn, job)
    acquired = launcher.acquire_job()
    assert acquired is not None
    path = Path(job["tailored_resume_path"])
    path.write_text(path.read_text() + "\nNew unsupported claim")
    assert launcher.run_job(acquired, port=9222) == ("failed:resume_review_required", 0)
    assert not calls


@pytest.mark.parametrize("code", ["RESULT:APPLIED", "RESULT:NEEDS_REVIEW", "No result returned"])
def test_uncertain_submission_is_held_for_review(apply_runtime, code):
    launcher, conn, job, calls, output = apply_runtime
    approved_job(conn, job)
    output.update(result=code, confirmed=False)
    assert launcher.worker_loop(limit=3) == (0, 0)
    row = dict(conn.execute("SELECT * FROM jobs").fetchone())
    assert row["apply_status"] == "needs_review"
    assert row["applied_at"] is None
    assert row["verification_confidence"] == "unverified"
    assert Path(row["application_evidence_path"]).is_file()
    assert len(calls) == 1
    assert launcher.acquire_job(target_url=job["url"]) is None
    assert launcher.reset_failed() == 0
    assert launcher.get_state(0).jobs_applied == 0


def test_verified_submission_is_not_applied_twice(apply_runtime):
    launcher, conn, job, calls, output = apply_runtime
    approved_job(conn, job)
    output["result"] = "RESULT:APPLIED"
    assert launcher.worker_loop() == (1, 0)
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["verification_confidence"] == "verified"
    assert launcher.acquire_job() is None
    assert launcher.acquire_job(target_url=job["url"]) is None
    assert len(calls) == 1


def test_persistence_rejects_applied_without_evidence(apply_runtime):
    launcher, conn, job, _, _ = apply_runtime
    launcher.mark_result(job["url"], "applied")
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["apply_status"] == "needs_review"
    assert row["applied_at"] is None


def test_retryable_failure_releases_claim_and_counts_attempts(apply_runtime):
    launcher, conn, job, _, output = apply_runtime
    approved_job(conn, job)
    output["result"] = "RESULT:FAILED:page_error"
    assert launcher.worker_loop(limit=1) == (0, 1)
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["apply_attempts"] == 1 and row["agent_id"] is None
    assert launcher.acquire_job()["url"] == job["url"]
    assert launcher.acquire_job() is None


def test_atomic_claim_between_workers(apply_runtime, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from workfolio.database import get_connection
    launcher, conn, job, _, _ = apply_runtime
    approved_job(conn, job)
    db_path = config.APP_DIR / "jobs.db"
    monkeypatch.setattr(launcher, "get_connection", lambda: get_connection(db_path))
    barrier = Barrier(2)

    def acquire(worker):
        barrier.wait(timeout=5)
        try:
            return launcher.acquire_job(worker_id=worker)
        finally:
            close_connection(db_path)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(acquire, [0, 1]))
    assert sum(result is not None for result in results) == 1
    assert next(result for result in results if result)["url"] == job["url"]


def test_interrupted_agent_never_counts_or_retries_submission(apply_runtime):
    launcher, conn, job, calls, output = apply_runtime
    approved_job(conn, job)
    output.update(result="RESULT:APPLIED", returncode=-9)
    assert launcher.worker_loop(limit=3) == (0, 0)
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["apply_status"] == "needs_review"
    assert row["applied_at"] is None
    assert len(calls) == 1
    assert launcher.acquire_job(target_url=job["url"]) is None


def test_keyboard_interrupt_holds_job_instead_of_releasing_it(apply_runtime, monkeypatch):
    launcher, conn, job, _, _ = apply_runtime
    approved_job(conn, job)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(launcher, "run_job", interrupted)
    launcher.worker_loop(limit=1)
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["apply_status"] == "needs_review"
    assert row["applied_at"] is None
    assert launcher.acquire_job() is None


def test_cli_lists_evidence_and_requires_explicit_target_to_retry(apply_runtime, monkeypatch):
    from typer.testing import CliRunner
    from workfolio import cli
    from workfolio import database
    launcher, conn, job, _, output = apply_runtime
    approved_job(conn, job)
    output.update(result="RESULT:APPLIED", confirmed=False)
    launcher.worker_loop()
    monkeypatch.setattr(cli, "_bootstrap", lambda: None)
    monkeypatch.setattr(database, "get_connection", lambda: conn)
    runner = CliRunner()
    result = runner.invoke(cli.app, ["applications", job["url"]])
    assert result.exit_code == 0
    assert "needs_review" in result.stdout
    assert runner.invoke(cli.app, ["applications", "--retry"]).exit_code == 1
    result = runner.invoke(cli.app, ["applications", job["url"], "--retry"])
    assert result.exit_code == 0, result.output
    assert launcher.acquire_job(target_url=job["url"]) is not None


def test_deleted_evidence_before_persistence_does_not_increment_applied(apply_runtime, monkeypatch):
    launcher, conn, job, _, output = apply_runtime
    approved_job(conn, job)
    output["result"] = "RESULT:APPLIED"
    run_job = launcher.run_job

    def delete_evidence(*args, **kwargs):
        result = run_job(*args, **kwargs)
        for image in config.LOG_DIR.glob("applications/*/*.png"):
            image.unlink()
        return result

    monkeypatch.setattr(launcher, "run_job", delete_evidence)
    assert launcher.worker_loop() == (0, 0)
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["apply_status"] == "needs_review" and row["applied_at"] is None
    assert launcher.get_state(0).jobs_applied == 0


def test_required_unanswered_screening_question_holds_without_counting_submission_or_failed_retry(apply_runtime):
    from workfolio.controls import screening_state, save_answer, approve_answers
    launcher, conn, job, calls, output = apply_runtime
    approved_job(conn, job)
    output['result'] = 'SCREENING_QUESTION:{"question":"Have you worked for this employer before?"}\nRESULT:SCREENING_REVIEW'
    assert launcher.worker_loop() == (0, 0)
    row = conn.execute('SELECT * FROM jobs').fetchone()
    assert row['apply_status'] == 'screening_review' and row['applied_at'] is None
    assert row['apply_attempts'] == 0
    state = screening_state(conn)
    assert not state['approved'] and len(state['pending']) == 1
    # No new real browser work starts while required answers remain unresolved.
    assert launcher.worker_loop() == (0, 0) and len(calls) == 1
    save_answer(conn, state['pending'][0]['question'], 'No', job_url=job['url'])
    approve_answers(conn, screening_state(conn)['version'])
    output['result'] = 'RESULT:APPLIED'
    assert launcher.worker_loop() == (1, 0)


def test_real_submission_limit_is_checked_before_starting_another_browser(apply_runtime):
    from workfolio.controls import save_policy, reserve
    launcher, conn, job, calls, output = apply_runtime
    approved_job(conn, job)
    save_policy(conn, {'daily_application_limit': 1})
    reserve(conn, 'application', 'previous-attempt')
    output['result'] = 'RESULT:APPLIED'
    assert launcher.worker_loop() == (0, 0)
    assert not calls
    assert conn.execute('SELECT applied_at FROM jobs').fetchone()[0] is None


def test_setup_failure_releases_spending_without_claiming_a_submission(apply_runtime, monkeypatch):
    from workfolio.controls import spending_summary
    launcher, conn, job, calls, _ = apply_runtime
    approved_job(conn, job)

    def broken_directory(worker_id):
        raise OSError('Setup unavailable')

    monkeypatch.setattr(launcher, 'reset_worker_dir', broken_directory)
    assert launcher.worker_loop() == (0, 1)
    assert not calls
    usage = spending_summary(conn)
    assert usage['spend_usd'] == 0 and usage['state_counts']['released'] == 1
    row = conn.execute('SELECT * FROM jobs').fetchone()
    assert row['apply_status'] == 'failed' and row['applied_at'] is None
