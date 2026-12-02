import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from workfolio import config
from workfolio.database import close_connection
from workfolio.web.server import Handler, MASK, Service


@pytest.fixture
def service(tmp_path, monkeypatch):
    locations = {"APP_DIR": tmp_path, "DB_PATH": tmp_path / "jobs.db", "PROFILE_PATH": tmp_path / "profile.json",
                 "RESUME_PATH": tmp_path / "resume.txt", "RESUME_PDF_PATH": tmp_path / "resume.pdf",
                 "SEARCH_CONFIG_PATH": tmp_path / "searches.yaml", "ENV_PATH": tmp_path / ".env",
                 "TAILORED_DIR": tmp_path / "tailored", "COVER_LETTER_DIR": tmp_path / "covers",
                 "LOG_DIR": tmp_path / "logs", "CHROME_WORKER_DIR": tmp_path / "chrome",
                 "APPLY_WORKER_DIR": tmp_path / "workers"}
    for key, value in locations.items():
        monkeypatch.setattr(config, key, value)
    app = Service()
    conn = app.conn()
    conn.execute("INSERT INTO jobs (url,title,site,fit_score,applied_at,apply_status) VALUES (?,?,?,?,?,?)",
                 ("https://example.org/job", "Engineer <test>", "Example", 9, "2026-11-01", "applied"))
    conn.execute("INSERT INTO jobs (url,title,apply_status) VALUES ('pending','Pending','needs_review')")
    conn.commit()
    yield app
    close_connection(config.DB_PATH)


def request(service, path, body=None, token=True, host="127.0.0.1:8765", origin=None, method=None):
    """Exercise the real HTTP handler using a socket-shaped in-memory transport."""
    payload = json.dumps(body).encode() if body is not None else b""
    headers = [f"Host: {host}", "Connection: close"]
    if token:
        headers.append("X-Workfolio-Token: " + service.token)
    if origin:
        headers.append("Origin: " + origin)
    if payload:
        headers += ["Content-Type: application/json", f"Content-Length: {len(payload)}"]
    raw = (f"{method or ('POST' if body is not None else 'GET')} {path} HTTP/1.1\r\n" + "\r\n".join(headers) + "\r\n\r\n").encode() + payload

    class Transport:
        def __init__(self):
            self.output = bytearray()

        def makefile(self, *args):
            return io.BytesIO(raw)

        def sendall(self, value):
            self.output.extend(value)

    transport = Transport()
    Handler(transport, ("127.0.0.1", 12345), SimpleNamespace(service=service, server_address=("127.0.0.1", 8765)))
    response = bytes(transport.output)
    head, content = response.split(b"\r\n\r\n", 1)
    return int(head.split()[1]), head.decode(), content


def test_overview_jobs_search_and_tracker_end_to_end(service):
    status, _, body = request(service, "/api/overview")
    assert status == 200 and json.loads(body)["stats"]["total"] == 2
    data = service.get("/api/jobs", {"q": ["Engineer"], "score": [8]})
    assert data["total"] == 1 and data["jobs"][0]["title"] == "Engineer <test>"
    service.post("/api/tracker", {"url": "https://example.org/job", "stage": "interview", "note": "Recruiter called", "follow_up": "2020-01-01"})
    rows = service.get("/api/applications", {"stage": ["interview"], "due": ["true"]})["applications"]
    assert len(rows) == 1 and rows[0]["follow_up_due"]
    detail = service.get("/api/job", {"url": ["https://example.org/job"]})
    assert detail["history"][-1]["content"] == "Recruiter called"


def test_http_csrf_origin_and_host_guards(service):
    assert request(service, "/api/settings", token=False)[0] == 403
    assert request(service, "/api/tracker", {"url": "pending", "note": "bad"}, token=False)[0] == 403
    assert request(service, "/api/tracker", {"url": "pending", "note": "bad"}, origin="https://attacker.example")[0] == 403
    assert request(service, "/", host="attacker.example:8765")[0] == 403
    assert request(service, "/api/tracker", {"url": "pending", "note": "good"}, origin="http://127.0.0.1:8765")[0] == 200


def test_static_app_is_served_with_token_and_local_assets(service):
    status, headers, body = request(service, "/", token=False)
    assert status == 200 and service.token.encode() in body
    assert "no-store" in headers and "Content-Security-Policy" in headers
    for path in ("/style.css", "/app.js"):
        assert request(service, path, token=False)[0] == 200
    assert request(service, "/../../.env", token=False)[0] == 404


def test_profile_secret_masking_and_atomic_edit(service):
    profile = {"personal": {"full_name": "Jane", "password": "example-private-password"}, "experience": {}}
    service.post("/api/settings", {"kind": "profile", "profile": profile})
    masked = service.get("/api/settings", {})["profile"]
    assert masked["personal"]["password"] == MASK
    assert "example-private-password" not in json.dumps(masked)
    masked["personal"]["full_name"] = "Jane Smith"
    service.post("/api/settings", {"kind": "profile", "profile": masked})
    assert config.load_profile()["personal"] == {"full_name": "Jane Smith", "password": "example-private-password"}
    assert config.PROFILE_PATH.stat().st_mode & 0o777 == 0o600
    before = config.PROFILE_PATH.read_bytes()
    assert request(service, "/api/settings", {"kind": "profile", "profile": []})[0] == 400
    assert config.PROFILE_PATH.read_bytes() == before


def test_resume_upload_validates_pdf_before_writing(service):
    service.post("/api/settings", {"kind": "resume", "text": "Original", "pdf": base64.b64encode(b"%PDF-1.4 test").decode()})
    with pytest.raises(ValueError, match="PDF"):
        service.post("/api/settings", {"kind": "resume", "text": "Changed", "pdf": base64.b64encode(b"bad").decode()})
    assert config.RESUME_PATH.read_text() == "Original"
    assert config.RESUME_PDF_PATH.read_bytes().startswith(b"%PDF-")


def test_search_preferences_match_real_configuration(service):
    text = (config.CONFIG_DIR / "searches.example.yaml").read_text()
    service.post("/api/settings", {"kind": "searches", "text": text})
    assert config.SEARCH_CONFIG_PATH.read_text() == text
    with pytest.raises(ValueError):
        service.post("/api/settings", {"kind": "searches", "text": "queries: ["})


def test_env_keeps_keys_hidden_and_preserves_blank_secret(service, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("LLM_MODEL", "")
    service.post("/api/settings", {"kind": "env", "values": {"GEMINI_API_KEY": 'example-"private', "LLM_MODEL": "test-model"}})
    service.post("/api/settings", {"kind": "env", "values": {"GEMINI_API_KEY": ""}})
    assert service._env()["GEMINI_API_KEY"] == 'example-"private'
    settings = service.get("/api/settings", {})
    assert settings["env"]["GEMINI_API_KEY"] == {"configured": True, "value": ""}
    assert "example-" not in json.dumps(settings)
    with pytest.raises(ValueError):
        service.post("/api/settings", {"kind": "env", "values": {"GEMINI_API_KEY": "x\nEVIL=1"}})


def test_resume_review_approval_uses_exact_content_version(service):
    config.RESUME_PATH.write_text("Original resume")
    path = config.TAILORED_DIR / "pending.txt"
    path.write_text("Tailored resume")
    path.with_suffix(".pdf").write_bytes(b"%PDF-1.4 test")
    conn = service.conn()
    conn.execute("UPDATE jobs SET tailored_resume_path=? WHERE url='pending'", (str(path),))
    conn.commit()
    review = service.post("/api/review", {"url": "pending"})
    assert request(service, review["report_url"], token=False)[0] == 200
    pdf_url = review["report_url"].rsplit('/', 1)[0] + "/resume.pdf"
    assert request(service, pdf_url, token=False)[2].startswith(b"%PDF-")
    service.post("/api/review", {"url": "pending", "approve": True, "version": review["version"]})
    assert service.get("/api/job", {"url": ["pending"]})["resume_approved"]
    path.write_text("Changed resume")
    with pytest.raises(ValueError, match="changed"):
        service.post("/api/review", {"url": "pending", "approve": True, "version": review["version"]})


def test_artifacts_cannot_expose_settings_or_arbitrary_paths(service, tmp_path):
    assert request(service, "/files/not-a-capability/.env", token=False)[0] == 400
    outside = tmp_path.parent / (tmp_path.name + "-outside.txt")
    outside.write_text("private")
    try:
        with pytest.raises(ValueError):
            service.artifact(outside)
    finally:
        outside.unlink()
    report = config.APP_DIR / "analysis" / "one" / "index.html"
    report.parent.mkdir(parents=True)
    report.write_text("<h1>Report</h1>")
    url = service.artifact(report)
    status, headers, _ = request(service, url, token=False)
    assert status == 200 and "sandbox allow-same-origin" in headers
    assert request(service, url.rsplit('/', 1)[0] + '/../../.env', token=False)[0] == 400


def test_actions_are_validated_and_real_submission_requires_explicit_selection(service, monkeypatch):
    calls = []
    monkeypatch.setattr(service.tasks, "start", lambda action, args, output=None: calls.append((action, args, output)) or "task-id")
    service.post("/api/task", {"action": "pipeline", "stages": ["discover", "score"], "workers": 2, "min_score": 8})
    assert calls[-1][1][:3] == ["run", "discover", "score"]
    service.post("/api/task", {"action": "apply"})
    assert "--dry-run" in calls[-1][1]
    with pytest.raises(ValueError, match="explicitly"):
        service.post("/api/task", {"action": "apply", "dry_run": False})
    service.post("/api/task", {"action": "apply", "dry_run": False, "confirm_submission": True})
    assert "--dry-run" not in calls[-1][1]
    for body in ({"action": "pipeline", "stages": ["$(bad)"]}, {"action": "apply", "workers": 99},
                 {"action": "apply", "model": "--help"}, {"action": "unknown"}):
        with pytest.raises(ValueError):
            service.post("/api/task", body)
    service.post("/api/task", {"action": "analyze", "ai": True, "target_role": "Backend Engineer"})
    assert "--ai" in calls[-1][1] and "--no-open" in calls[-1][1]
    assert calls[-1][2].is_relative_to(config.APP_DIR)


def test_active_task_blocks_settings_and_resume_approval(service):
    service.tasks.items["active"] = {"status": "running"}
    with pytest.raises(ValueError, match="active task"):
        service.post("/api/settings", {"kind": "resume", "text": "Changed"})
    with pytest.raises(ValueError, match="running task"):
        service.post("/api/review", {"url": "pending"})


def test_manual_application_updates_preserve_submission_guards(service):
    service.post("/api/application", {"url": "pending", "action": "retry"})
    assert service.job("pending")["apply_status"] is None
    with pytest.raises(ValueError):
        service.post("/api/application", {"url": "https://example.org/job", "action": "mark_failed"})
    service.post("/api/application", {"url": "pending", "action": "mark_applied"})
    assert service.job("pending")["verification_confidence"] == "manual"
    assert service.job("pending")["applied_at"]


def test_old_analysis_reports_survive_web_session_restart(service):
    directory = config.APP_DIR / "analysis" / "previous"
    directory.mkdir(parents=True)
    (directory / "index.html").write_text("Report")
    (directory / "analysis.json").write_text(json.dumps({"created_at": "2026-11-18", "target_role": "Engineer", "findings": []}))
    reports = service.get("/api/reports", {})["reports"]
    assert len(reports) == 1 and reports[0]["target_role"] == "Engineer"


def test_background_task_uses_cli_arguments_and_exclusive_execution(service, monkeypatch):
    import threading
    from workfolio.web.server import Tasks
    from workfolio.web import server
    release = threading.Event()
    finished = threading.Event()
    calls = []

    class Process:
        def __init__(self, args, **kwargs):
            calls.append((args, kwargs))
            self.stdout = self.lines()

        def lines(self):
            yield "Starting discovery\n"
            release.wait(timeout=3)
            yield "Finished\n"

        def wait(self, **kwargs):
            finished.set()
            return 0

    monkeypatch.setattr(server.subprocess, "Popen", Process)
    tasks = Tasks()
    task_id = tasks.start("doctor", ["doctor"])
    try:
        assert tasks.busy()
        with pytest.raises(ValueError, match="already running"):
            tasks.start("doctor", ["doctor"])
    finally:
        release.set()
    assert finished.wait(timeout=3)
    # Synchronize with the watcher after it has committed the terminal state.
    for _ in range(100):
        if not tasks.busy():
            break
        threading.Event().wait(.001)
    task = tasks.snapshot()[0]
    assert task["id"] == task_id and task["status"] == "completed"
    assert task["lines"] == ["Starting discovery", "Finished"]
    assert calls[0][0][-3:] == ["-m", "workfolio", "doctor"]
    assert not calls[0][1].get("shell", False)
    assert calls[0][1]["env"]["WORKFOLIO_DIR"] == str(config.APP_DIR)


def test_artifact_registration_never_serves_raw_profile_or_keys(service):
    config.PROFILE_PATH.write_text('{"password":"private"}')
    config.ENV_PATH.write_text('KEY=private')
    for path in (config.PROFILE_PATH, config.ENV_PATH, config.DB_PATH):
        with pytest.raises(ValueError):
            service.artifact(path)


def test_guided_search_editor_preserves_advanced_filters(service):
    original = service.get("/api/settings", {})["search_config"]
    service.post("/api/settings", {"kind": "searches_simple", "queries": ["Backend Engineer"], "locations": ["Remote"]})
    updated = config.load_search_config()
    assert updated["queries"] == [{"query": "Backend Engineer", "tier": 1}]
    assert updated["locations"] == [{"location": "Remote", "remote": True}]
    for key, value in original.items():
        if key not in ("queries", "locations"):
            assert updated[key] == value


def test_bulk_retry_does_not_release_uncertain_or_submitted_jobs(service):
    conn = service.conn()
    conn.execute("INSERT INTO jobs (url,apply_status,apply_attempts) VALUES ('failed','failed',3)")
    conn.commit()
    result = service.post("/api/reset-failed", {})
    assert "1 failed" in result["message"]
    assert service.job("pending")["apply_status"] == "needs_review"
    assert service.job("https://example.org/job")["apply_status"] == "applied"
    assert service.job("failed")["apply_status"] is None


def test_web_cli_starts_the_local_server_with_requested_options(monkeypatch):
    from typer.testing import CliRunner
    from workfolio import cli
    from workfolio.web import server
    calls = []
    monkeypatch.setattr(server, "serve", lambda **kwargs: calls.append(kwargs))
    result = CliRunner().invoke(cli.app, ["web", "--port", "9000", "--no-open"])
    assert result.exit_code == 0, result.output
    assert calls == [{"port": 9000, "open_browser": False}]
    assert CliRunner().invoke(cli.app, ["web", "--port", "80"]).exit_code != 0


def test_web_cli_reports_unavailable_network_without_starting_work(monkeypatch):
    from typer.testing import CliRunner
    from workfolio import cli
    from workfolio.web import server

    def blocked(**kwargs):
        raise OSError("Port unavailable")

    monkeypatch.setattr(server, "serve", blocked)
    result = CliRunner().invoke(cli.app, ["web", "--no-open"])
    assert result.exit_code == 1 and "Port unavailable" in result.output


def test_web_assets_are_included_in_package_configuration():
    import tomllib
    root = Path(__file__).parents[1]
    metadata = tomllib.loads((root / "pyproject.toml").read_text())
    patterns = metadata["tool"]["hatch"]["build"]["artifacts"]
    for name in ("index.html", "style.css", "app.js"):
        file = root / "src" / "workfolio" / "web" / name
        assert file.is_file() and any(file.match(pattern) for pattern in patterns)


def test_stop_interrupts_active_cli_without_signalling_unrelated_processes(service, monkeypatch):
    import threading
    from workfolio.web import server
    done = threading.Event()
    signals = []

    class Process:
        pid = 424242

        def poll(self):
            return 0 if done.is_set() else None

        def wait(self, **kwargs):
            done.set()
            return 0

    service.tasks.process = Process()
    service.tasks.items["active"] = {"status": "running"}
    monkeypatch.setattr(server.time, "sleep", lambda duration: None)
    monkeypatch.setattr(server.os, "kill", lambda pid, sig: signals.append((pid, sig)))
    service.tasks.stop()
    assert done.wait(timeout=2)
    assert signals == [(424242, server.signal.SIGINT), (424242, server.signal.SIGINT)]
    assert service.tasks.items["active"]["status"] == "stopping"
    service.tasks.close()


def test_web_explains_duplicate_blocks_and_can_resolve_likely_match(service):
    conn = service.conn()
    conn.execute("UPDATE jobs SET company='Acme',title='Engineer',location='Detroit'")
    conn.commit()
    detail = service.get("/api/job", {"url": ["pending"]})
    assert detail["duplicates"][0]["blocking"]
    jobs = service.get("/api/jobs", {})["jobs"]
    assert next(job for job in jobs if job["url"] == "pending")["duplicate_blocked"]
    body = {"url": "pending", "other_url": "https://example.org/job", "reason": "Different teams"}
    assert request(service, "/api/duplicates", body)[0] == 200
    assert not service.get("/api/job", {"url": ["pending"]})["duplicates"][0]["blocking"]
    assert request(service, "/api/duplicates", {**body, "restore": True})[0] == 200
    assert service.get("/api/job", {"url": ["pending"]})["duplicates"][0]["blocking"]


def test_controls_review_limits_and_eligibility_routes(service):
    profile = {"work_authorization": {"legally_authorized_to_work": True, "require_sponsorship": False},
               "experience": {"years_of_experience_total": 3}, "compensation": {"salary_expectation": "90000", "salary_currency": "USD"}}
    config.PROFILE_PATH.write_text(json.dumps(profile))
    state = service.get('/api/controls', {})
    assert not state['screening']['approved']
    assert request(service, '/api/controls', {'action': 'approve_answers', 'version': state['screening']['version']})[0] == 200
    assert service.get('/api/controls', {})['screening']['approved']
    assert request(service, '/api/controls', {'action': 'policy', 'policy': {'daily_application_limit': 5, 'eligibility': {'remote_only': True}}})[0] == 200
    job = service.get('/api/job', {'url': ['pending']})
    assert job['eligibility']['status'] == 'needs_review'
    assert request(service, '/api/eligibility', {'url': 'pending', 'reason': 'Employer confirmed fully remote', 'version': job['eligibility']['fingerprint']})[0] == 200
    assert service.get('/api/job', {'url': ['pending']})['eligibility']['status'] == 'eligible'


def test_web_data_and_analytics_and_new_background_commands(service, monkeypatch):
    assert request(service, '/api/analytics')[0] == 200
    assert request(service, '/api/data')[0] == 200
    calls = []
    monkeypatch.setattr(service.tasks, 'start', lambda action, args, output=None: calls.append((action, args, output)) or 'id')
    for body in ({'action': 'import_job', 'url': 'https://example.org/jobs/12', 'prepare': True},
                 {'action': 'backup'}, {'action': 'export', 'format': 'json'}):
        assert request(service, '/api/task', body)[0] == 200
    assert calls[0][1][:2] == ['import-job', 'https://example.org/jobs/12'] and '--prepare' in calls[0][1]
    assert calls[1][2].suffix == '.zip' and '--include-secrets' not in calls[1][1]
    assert calls[2][2].suffix == '.json'
    assert request(service, '/api/task', {'action': 'restore', 'archive_url': '/etc/passwd'})[0] == 400
    assert request(service, '/api/restore-upload', {'archive': base64.b64encode(b'not a zip').decode()})[0] == 400


def test_new_controls_respect_active_task_lock(service):
    service.tasks.items['active'] = {'status': 'running'}
    assert request(service, '/api/controls', {'action': 'policy', 'policy': {'daily_application_limit': 1}})[0] == 400
    assert request(service, '/api/restore-upload', {'archive': 'UEs='})[0] == 400


def test_verified_job_metadata_can_resolve_filter_gaps_without_bypassing_worker_lock(service):
    service.post('/api/controls', {'action': 'policy', 'policy': {'eligibility': {'minimum_salary': 80000}}})
    assert service.get('/api/job', {'url': ['pending']})['eligibility']['status'] == 'needs_review'
    payload = {'url': 'pending', 'values': {'salary_min': 90000, 'salary_max': 100000, 'salary_currency': 'USD', 'salary_interval': 'YEAR'}}
    assert request(service, '/api/job-metadata', payload)[0] == 200
    assert service.get('/api/job', {'url': ['pending']})['eligibility']['status'] == 'eligible'
    assert request(service, '/api/job-metadata', {'url': 'pending', 'values': {'salary_min': -1}})[0] == 400
    conn = service.conn()
    conn.execute("UPDATE jobs SET apply_status='in_progress' WHERE url='pending'")
    conn.commit()
    assert request(service, '/api/job-metadata', payload)[0] == 400


def test_cli_and_web_share_manual_failure_and_retry_rules(service, monkeypatch):
    from typer.testing import CliRunner
    from workfolio import cli, database
    conn = service.conn()
    monkeypatch.setattr(cli, '_bootstrap', lambda: None)
    monkeypatch.setattr(database, 'get_connection', lambda: conn)
    runner = CliRunner()
    result = runner.invoke(cli.app, ['apply', '--mark-failed', 'pending', '--fail-reason', 'Checked'])
    assert result.exit_code == 0, result.output
    cli_row = service.job('pending')
    conn.execute("UPDATE jobs SET apply_status='needs_review',apply_attempts=2 WHERE url='pending'")
    conn.commit()
    assert request(service, '/api/application', {'url': 'pending', 'action': 'mark_failed', 'reason': 'Checked'})[0] == 200
    web_row = service.job('pending')
    for key in ('apply_status', 'apply_attempts', 'apply_error', 'applied_at'):
        assert web_row[key] == cli_row[key]
    # Both interfaces reject attempts to turn an existing submission into a failure.
    assert runner.invoke(cli.app, ['apply', '--mark-failed', 'https://example.org/job']).exit_code == 1
    assert request(service, '/api/application', {'url': 'https://example.org/job', 'action': 'mark_failed'})[0] == 400


def test_all_buildless_screen_modules_are_served_without_exposing_python(service):
    root = Path(__file__).parents[1] / 'src' / 'workfolio' / 'web'
    for file in root.rglob('*.js'):
        status, headers, body = request(service, '/' + file.relative_to(root).as_posix(), token=False)
        assert status == 200 and 'text/javascript' in headers and body
    assert b'type="module"' in request(service, '/', token=False)[2]
    assert request(service, '/server.py', token=False)[0] == 404
    assert request(service, '/screens/../../.env', token=False)[0] == 404


def test_job_explorer_and_detail_share_a_single_next_action(service):
    listing = next(job for job in service.get('/api/jobs', {})['jobs'] if job['url'] == 'pending')
    detail = service.get('/api/job', {'url': ['pending']})
    assert listing['next_action'] == detail['next_action']
    assert listing['next_action']['code'] == 'submission_review'


def test_api_never_returns_saved_key_after_new_service(service, monkeypatch):
    from workfolio import config
    from workfolio.web.server import Service
    monkeypatch.setenv("GEMINI_API_KEY", "")
    secret = "saved-secret-do-not-display"
    service.post("/api/settings", {"kind": "env", "values": {"GEMINI_API_KEY": secret}})
    assert not config.ENV_PATH.exists()
    restarted = Service()
    settings = restarted.get("/api/settings", {})
    assert settings["env"]["GEMINI_API_KEY"] == {"configured": True, "value": ""}
    assert secret not in json.dumps(settings)
    assert restarted._env()["GEMINI_API_KEY"] == secret
