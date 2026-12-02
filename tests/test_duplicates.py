import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest

from workfolio import config
from workfolio.database import close_connection, get_connection, init_db, store_jobs
from workfolio.duplicates import DuplicateIndex, canonical_url, mark_separate, match_jobs, restore_check
from workfolio.review import approve_resume, generate_review


def job(url="https://board.example/jobs/1", **kwargs):
    return {"url": url, "company": "Acme Inc.", "title": "Senior Software Engineer", "location": "Detroit, MI", **kwargs}


@pytest.mark.parametrize("left,right", [
    ("https://www.example.com/jobs/123?utm_source=board&job=123", "http://example.com/jobs/123?job=123"),
    ("https://indeed.com/viewjob?jk=abc", "https://www.indeed.com/rc/clk?jk=abc&utm_campaign=x"),
    ("https://linkedin.com/jobs/view/senior-engineer-123456", "https://linkedin.com/jobs/view/123456"),
    ("https://boards.greenhouse.io/acme/jobs/123", "https://job-boards.greenhouse.io/acme/jobs/123"),
    ("https://acme.wd5.myworkdayjobs.com/en-US/Jobs/job/Detroit/Engineer_JR123", "https://acme.wd3.myworkdayjobs.com/Jobs/job/Engineer_JR123/apply"),
])
def test_posting_identity_matches_across_url_variants(left, right):
    assert match_jobs(job(left, company=None), job(right, company=None))[0] == "confirmed"


def test_preserves_meaningful_query_ids_and_fragments():
    assert canonical_url("https://example.com/careers?job=1&utm_source=x") != canonical_url("https://example.com/careers?job=2&utm_source=x")
    assert canonical_url("https://example.com/#/jobs/1") != canonical_url("https://example.com/#/jobs/2")
    assert canonical_url("not a URL") == ""
    assert canonical_url("https://example.com:bad/job") == ""
    assert canonical_url("https://example.com:80/jobs/1") != canonical_url("https://example.com/jobs/1")


def test_same_employer_role_location_is_likely_not_confirmed():
    match = match_jobs(job(), job("https://other.example/role/9", company="ACME LLC", title="Sr. Software Engineer"))
    assert match[0] == "likely" and "employer, role, and location" in match[1]


@pytest.mark.parametrize("changes", [
    {"company": "Other company"}, {"company": "Confidential"}, {"company": None},
    {"title": "Junior Software Engineer"}, {"location": "Seattle, WA"},
])
def test_does_not_collapse_distinct_employers_roles_or_locations(changes):
    assert match_jobs(job(), job("https://other.example/jobs/9", **changes)) is None


def test_board_name_is_not_assumed_to_be_the_employer():
    assert match_jobs(job(company=None, site="LinkedIn"), job("https://other.example/jobs/9", company=None, site="LinkedIn")) is None


def test_distinct_requisitions_and_platform_ids_remain_separate():
    assert match_jobs(job(requisition_id="REQ1"), job("https://other.example/jobs/9", requisition_id="REQ2")) is None
    assert match_jobs(job("https://indeed.com/viewjob?jk=1"), job("https://indeed.com/viewjob?jk=2")) is None
    assert match_jobs(job(requisition_id="REQ-1"), job("https://other.example/jobs/9", requisition_id="REQ1", title="Different wording"))[0] == "confirmed"
    assert match_jobs(job("https://indeed.com/viewjob?jk=1"), job("https://linkedin.com/jobs/view/999"))[0] == "likely"


def test_generic_career_page_cannot_confirm_two_distinct_jobs():
    a = job(application_url="https://employer.example/careers?locale=en", company=None)
    b = job("https://other.example/jobs/9", application_url="https://employer.example/careers?locale=en", company=None)
    assert match_jobs(a, b) is None


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    monkeypatch.setattr(config, "RESUME_PATH", tmp_path / "resume.txt")
    config.RESUME_PATH.write_text("Original resume")
    path = tmp_path / "jobs.db"
    conn = init_db(path)
    yield conn, path
    close_connection(path)


def insert(conn, url, approved=False, **values):
    data = job(url, **values)
    conn.execute("INSERT INTO jobs (url,title,company,location,application_url,requisition_id,fit_score,apply_status,applied_at,site,strategy) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (url, data["title"], data.get("company"), data.get("location"), data.get("application_url"),
                  data.get("requisition_id"), data.get("fit_score", 9), data.get("apply_status"), data.get("applied_at"),
                  data.get("site", "Board"), data.get("strategy")))
    if approved:
        text = config.APP_DIR / ("tailored-" + str(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]) + ".txt")
        text.write_text("Tailored resume")
        text.with_suffix(".pdf").write_bytes(b"%PDF-1.4 test")
        conn.execute("UPDATE jobs SET tailored_resume_path=? WHERE url=?", (str(text), url))
    conn.commit()
    row = dict(conn.execute("SELECT * FROM jobs WHERE url=?", (url,)).fetchone())
    if approved:
        _, version = generate_review(row)
        approve_resume(conn, row, version)
    return dict(conn.execute("SELECT * FROM jobs WHERE url=?", (url,)).fetchone())


@pytest.mark.parametrize("status", ["applied", "in_progress", "needs_review"])
def test_queue_blocks_protected_duplicates_without_spending_attempts(database, monkeypatch, status):
    from workfolio.apply import launcher
    conn, _ = database
    a = insert(conn, "https://board.example/jobs/1", apply_status=status)
    b = insert(conn, "https://other.example/jobs/9", approved=True)
    monkeypatch.setattr(launcher, "get_connection", lambda: conn)
    monkeypatch.setattr(launcher, "_load_blocked", lambda: (set(), []))
    assert DuplicateIndex(conn).blocked(b)
    assert launcher.acquire_job() is None
    assert launcher.acquire_job(target_url=b["url"]) is None
    assert conn.execute("SELECT apply_attempts FROM jobs WHERE url=?", (b["url"],)).fetchone()[0] == 0
    assert DuplicateIndex(conn).matches(b)[0]["url"] == a["url"]


def test_soft_false_positive_decision_is_reversible_and_records_reason(database):
    conn, _ = database
    a = insert(conn, "https://board.example/jobs/1", apply_status="applied")
    b = insert(conn, "https://other.example/jobs/9")
    with pytest.raises(ValueError, match="Explain"):
        mark_separate(conn, a["url"], b["url"], " ")
    mark_separate(conn, b["url"], a["url"], "Hiring manager confirmed separate teams")
    match = DuplicateIndex(conn).matches(b)[0]
    assert match["dismissed"] and not match["blocking"]
    assert match["decision_reason"] == "Hiring manager confirmed separate teams"
    restore_check(conn, a["url"], b["url"])
    assert DuplicateIndex(conn).blocked(b)


def test_shared_posting_cannot_be_dismissed(database):
    conn, _ = database
    a = insert(conn, "https://board.example/jobs/1", application_url="https://employer.example/jobs/REQ1", apply_status="applied")
    b = insert(conn, "https://other.example/jobs/9", application_url="https://employer.example/jobs/REQ1")
    with pytest.raises(ValueError, match="Only a likely"):
        mark_separate(conn, a["url"], b["url"], "Ignore")
    assert DuplicateIndex(conn).blocked(b)


def test_queue_skips_blocked_top_job_but_selects_unrelated_one(database, monkeypatch):
    from workfolio.apply import launcher
    conn, _ = database
    insert(conn, "https://board.example/jobs/1", apply_status="applied")
    insert(conn, "https://other.example/jobs/9", approved=True, fit_score=10)
    c = insert(conn, "https://third.example/jobs/8", approved=True, title="Product Designer", fit_score=8)
    monkeypatch.setattr(launcher, "get_connection", lambda: conn)
    monkeypatch.setattr(launcher, "_load_blocked", lambda: (set(), []))
    monkeypatch.setattr(config, "is_manual_ats", lambda url: False)
    assert launcher.acquire_job()["url"] == c["url"]


def test_two_workers_cannot_claim_duplicate_listings(database, monkeypatch):
    from workfolio.apply import launcher
    conn, path = database
    insert(conn, "https://board.example/jobs/1", approved=True)
    insert(conn, "https://other.example/jobs/9", approved=True)
    monkeypatch.setattr(launcher, "get_connection", lambda: get_connection(path))
    monkeypatch.setattr(launcher, "_load_blocked", lambda: (set(), []))
    monkeypatch.setattr(config, "is_manual_ats", lambda url: False)
    barrier = Barrier(2)

    def claim(worker):
        barrier.wait(timeout=3)
        try:
            return launcher.acquire_job(worker_id=worker)
        finally:
            close_connection(path)

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(claim, [0, 1]))
    assert sum(claim is not None for claim in claims) == 1


def test_dry_runs_and_checked_failures_do_not_permanently_block_siblings(database):
    conn, _ = database
    insert(conn, "https://board.example/jobs/1", apply_status="dry_run")
    b = insert(conn, "https://other.example/jobs/9", apply_status="failed")
    assert not DuplicateIndex(conn).blocked(b)


def test_store_preserves_employer_and_requisition(database):
    conn, _ = database
    store_jobs(conn, [job(requisition_id="REQ1")], "Board", "json_ld")
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["company"] == "Acme Inc." and row["requisition_id"] == "REQ1"


def test_jobspy_company_is_not_discarded(database, monkeypatch):
    import importlib
    monkeypatch.setitem(sys.modules, "jobspy", SimpleNamespace(scrape_jobs=lambda: None))
    module = importlib.import_module("workfolio.discovery.jobspy")
    conn, _ = database
    frame = SimpleNamespace(iterrows=lambda: iter([(0, {"job_url": "https://indeed.com/viewjob?jk=123", "company": "Acme", "title": "Engineer", "site": "indeed"})]))
    assert module.store_jobspy_results(conn, frame, "search") == (1, 0)
    assert conn.execute("SELECT company FROM jobs").fetchone()[0] == "Acme"


def test_workday_stores_identity_and_backfills_legacy_company(database):
    from workfolio.discovery.workday import store_results
    conn, _ = database
    store_results(conn, [{"apply_url": "https://acme.wd5.myworkdayjobs.com/jobs/Engineer_R123", "employer_name": "Acme", "title": "Engineer", "job_req_id": "R123"}], {})
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["company"] == "Acme" and row["requisition_id"] == "R123"


def test_old_database_migrates_without_guessing_board_employers(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE jobs (url TEXT PRIMARY KEY, site TEXT, strategy TEXT)")
    conn.executemany("INSERT INTO jobs VALUES (?,?,?)", [("one", "Acme", "workday_api"), ("two", "indeed", "jobspy")])
    conn.commit()
    conn.close()
    migrated = init_db(path)
    assert migrated.execute("SELECT company FROM jobs WHERE url='one'").fetchone()[0] == "Acme"
    assert migrated.execute("SELECT company FROM jobs WHERE url='two'").fetchone()[0] is None
    assert DuplicateIndex(migrated).listings() == []
    close_connection(path)


def test_structured_identifiers_distinguish_employer_requisitions_from_board_ids():
    from workfolio.duplicates import structured_identity
    posting = {"hiringOrganization": {"name": "Acme"}, "identifier": {"name": "Indeed", "value": "board-hash"}}
    assert structured_identity(posting) == {"company": "Acme", "requisition_id": None}
    posting["identifier"] = {"name": "Acme", "value": "REQ123"}
    assert structured_identity(posting)["requisition_id"] == "REQ123"
    posting["identifier"] = {"propertyID": "requisitionId", "value": {"bad": "data"}}
    assert structured_identity(posting)["requisition_id"] is None


def test_repeated_discovery_backfills_missing_employer(database):
    conn, _ = database
    store_jobs(conn, [job(company=None)], "Board", "json_ld")
    assert store_jobs(conn, [job(requisition_id="REQ123")], "Board", "json_ld") == (0, 1)
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["company"] == "Acme Inc." and row["requisition_id"] == "REQ123"


def test_target_url_does_not_match_a_different_posting_by_prefix(database, monkeypatch):
    from workfolio.apply import launcher
    conn, _ = database
    one = insert(conn, "https://board.example/jobs/123", approved=True)
    monkeypatch.setattr(launcher, "get_connection", lambda: conn)
    monkeypatch.setattr(config, "is_manual_ats", lambda url: False)
    assert launcher.acquire_job(target_url="https://board.example/jobs/12") is None
    assert launcher.acquire_job(target_url=one["url"] + "?utm_source=test")["url"] == one["url"]


def test_duplicate_recheck_before_starting_agent_blocks_stale_claim(database, monkeypatch):
    from workfolio.apply import launcher
    conn, _ = database
    a = insert(conn, "https://board.example/jobs/1", approved=True)
    monkeypatch.setattr(launcher, "get_connection", lambda: conn)
    monkeypatch.setattr(launcher, "_load_blocked", lambda: (set(), []))
    monkeypatch.setattr(config, "is_manual_ats", lambda url: False)
    acquired = launcher.acquire_job(target_url=a["url"])
    assert acquired is not None
    insert(conn, "https://other.example/jobs/9", apply_status="applied")
    assert launcher.run_job(acquired, port=9222) == ("skipped", 0)


def test_cli_can_inspect_and_resolve_likely_duplicate(database, monkeypatch):
    from typer.testing import CliRunner
    from workfolio import cli, database as database_module
    conn, _ = database
    a = insert(conn, "https://board.example/jobs/1", apply_status="applied")
    b = insert(conn, "https://other.example/jobs/9")
    monkeypatch.setattr(cli, "_bootstrap", lambda: None)
    monkeypatch.setattr(database_module, "get_connection", lambda: conn)
    runner = CliRunner()
    result = runner.invoke(cli.app, ["duplicates", b["url"]])
    assert result.exit_code == 0 and "Blocked" in result.output
    result = runner.invoke(cli.app, ["duplicates", b["url"], "--separate", a["url"], "--reason", "Separate teams"])
    assert result.exit_code == 0 and not DuplicateIndex(conn).blocked(b)
    result = runner.invoke(cli.app, ["duplicates", b["url"], "--recheck", a["url"]])
    assert result.exit_code == 0 and DuplicateIndex(conn).blocked(b)


def test_manual_ats_listing_does_not_stop_unrelated_queue_work(database, monkeypatch):
    from workfolio.apply import launcher
    conn, _ = database
    manual = insert(conn, 'https://manual.example/jobs/123', approved=True, fit_score=10)
    eligible = insert(conn, 'https://example.org/jobs/other', approved=True, title='Designer', fit_score=9)
    monkeypatch.setattr(launcher, 'get_connection', lambda: conn)
    monkeypatch.setattr(launcher, '_load_blocked', lambda: (set(), []))
    monkeypatch.setattr(config, 'is_manual_ats', lambda url: url == manual['url'])
    assert launcher.acquire_job()['url'] == eligible['url']
    assert conn.execute('SELECT apply_status FROM jobs WHERE url=?', (manual['url'],)).fetchone()[0] == 'manual'
