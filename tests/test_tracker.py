from datetime import date
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from workfolio.database import close_connection, init_db
from workfolio.tracker import current_stage, history, list_applications, summary, update_application


@pytest.fixture
def tracked(tmp_path):
    path = tmp_path / "tracker.db"
    conn = init_db(path)
    conn.execute(
        "INSERT INTO jobs (url,title,applied_at,apply_status,verification_confidence,application_evidence_path) "
        "VALUES (?,?,?,?,?,?)",
        ("https://example.com/job", "Engineer <test>", "2026-11-01T10:00:00+00:00", "applied", "verified", "/receipt.json"),
    )
    conn.execute("INSERT INTO jobs (url,title,apply_status) VALUES ('pending','Pending','needs_review')")
    conn.commit()
    yield conn, "https://example.com/job"
    close_connection(path)


def test_existing_submissions_appear_without_changing_evidence(tracked):
    conn, url = tracked
    job = list_applications(conn, url=url)[0]
    assert job["outcome_stage"] == "submitted"
    assert current_stage(list_applications(conn, url="pending")[0]) == "not_submitted"
    original = dict(conn.execute("SELECT * FROM jobs WHERE url=?", (url,)).fetchone())
    update_application(conn, url, stage="interview", note="Recruiter called", follow_up="2026-11-20")
    updated = list_applications(conn, url=url)[0]
    for field in ("apply_status", "applied_at", "verification_confidence", "application_evidence_path", "apply_attempts"):
        assert updated[field] == original[field]
    assert updated["outcome_stage"] == "interview"
    assert [event["kind"] for event in history(conn, url)] == ["stage", "follow_up", "note"]


@pytest.mark.parametrize("stage", ["submitted", "interview", "offer", "rejected", "withdrawn"])
def test_supported_stages_and_corrections(tracked, stage):
    conn, url = tracked
    update_application(conn, url, stage="interview")
    update_application(conn, url, stage=stage)
    assert list_applications(conn, url=url)[0]["outcome_stage"] == stage


def test_due_dates_include_today_and_overdue(tracked):
    conn, url = tracked
    update_application(conn, url, follow_up="2026-11-18")
    assert list_applications(conn, due=True, today=date(2026, 11, 17)) == []
    assert len(list_applications(conn, due=True, today=date(2026, 11, 18))) == 1
    assert summary(conn, today=date(2026, 11, 19))["follow_ups_due"] == 1
    update_application(conn, url, clear_follow_up=True, note="Followed up")
    assert list_applications(conn, due=True, today=date(2026, 11, 19)) == []
    assert history(conn, url)[-2]["content"] == "cleared"


@pytest.mark.parametrize("stage", ["rejected", "withdrawn"])
def test_closed_stages_clear_reminders_and_can_reopen(tracked, stage):
    conn, url = tracked
    update_application(conn, url, follow_up="2026-11-01")
    update_application(conn, url, stage=stage)
    assert list_applications(conn, url=url)[0]["follow_up_date"] is None
    with pytest.raises(ValueError, match="Reopen"):
        update_application(conn, url, follow_up="2026-11-20")
    update_application(conn, url, stage="interview", follow_up="2026-11-20")
    assert list_applications(conn, stage="interview")[0]["url"] == url


@pytest.mark.parametrize("kwargs", [
    {"stage": "invalid"}, {"note": " "}, {"follow_up": "2026-02-30"},
    {"follow_up": "20261118"}, {"follow_up": "2026-11-18", "clear_follow_up": True},
    {"stage": "rejected", "follow_up": "2026-11-20"},
])
def test_invalid_updates_are_atomic(tracked, kwargs):
    conn, url = tracked
    with pytest.raises(ValueError):
        update_application(conn, url, **kwargs)
    assert history(conn, url) == []
    assert list_applications(conn, url=url)[0]["outcome_stage"] == "submitted"


def test_stage_does_not_turn_uncertain_submission_into_applied(tracked):
    conn, _ = tracked
    with pytest.raises(ValueError, match="confirmed submission"):
        update_application(conn, "pending", stage="interview", note="should not save")
    assert history(conn, "pending") == []
    row = conn.execute("SELECT * FROM jobs WHERE url='pending'").fetchone()
    assert row["apply_status"] == "needs_review" and row["applied_at"] is None


def test_append_only_notes_and_no_op_updates(tracked):
    conn, url = tracked
    update_application(conn, url, note="First note")
    update_application(conn, url, note="Second note")
    update_application(conn, url, stage="submitted")
    assert [event["content"] for event in history(conn, url)] == ["First note", "Second note"]
    with pytest.raises(ValueError, match="exact URL"):
        update_application(conn, "missing", note="Not saved")


def test_migration_preserves_legacy_submission(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE jobs (url TEXT PRIMARY KEY, applied_at TEXT)")
    conn.execute("INSERT INTO jobs VALUES ('legacy', '2026-11-01')")
    conn.commit()
    conn.close()
    migrated = init_db(path)
    assert list_applications(migrated)[0]["outcome_stage"] == "submitted"
    update_application(migrated, "legacy", note="Imported")
    assert history(migrated, "legacy")[0]["content"] == "Imported"
    init_db(path)
    assert len(history(migrated, "legacy")) == 1
    close_connection(path)


def test_cli_update_filter_history_and_validation(tracked, monkeypatch):
    from workfolio import cli, database
    conn, url = tracked
    monkeypatch.setattr(cli, "_bootstrap", lambda: None)
    monkeypatch.setattr(database, "get_connection", lambda: conn)
    runner = CliRunner()
    result = runner.invoke(cli.app, ["applications", url, "--set-stage", "interview",
                                     "--note", "Recruiter called", "--follow-up", "2020-01-01"])
    assert result.exit_code == 0, result.output
    assert "Recruiter called" in result.output and "interview" in result.output
    result = runner.invoke(cli.app, ["applications", "--due", "--stage", "interview"])
    assert result.exit_code == 0 and "interview" in result.output and "due" in result.output
    for args in (["--note", "Missing URL"], [url, "--follow-up", "tomorrow"],
                 [url, "--retry", "--note", "mixed"], ["--stage", "bogus"]):
        assert runner.invoke(cli.app, ["applications", *args]).exit_code == 1
    assert runner.invoke(cli.app, ["applications", url, "--clear-follow-up"]).exit_code == 0
    assert runner.invoke(cli.app, ["applications", "--due"]).exit_code == 0


def test_dashboard_shows_tracker_and_escapes_notes(tracked, monkeypatch, tmp_path):
    from workfolio import view
    conn, url = tracked
    update_application(conn, url, stage="offer", note="<script>alert(1)</script>", follow_up="2020-01-01")
    monkeypatch.setattr(view, "get_connection", lambda: conn)
    path = view.generate_dashboard(str(tmp_path / "dashboard.html"))
    html = Path(path).read_text()
    assert "Application tracker" in html and "1 offer" in html and "1 follow-ups due" in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<script>alert(1)</script>" not in html
    assert "Engineer &lt;test&gt;" in html
