import json
import os
import socket
import sqlite3
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier

import pytest

from workfolio import config
from workfolio.controls import (LimitReached, approve_answers, approve_eligibility, capture_questions, eligibility,
                                policy, reserve, save_answer, save_policy, screening_state, settle, spending_summary)
from workfolio.database import close_connection, get_connection, init_db
from workfolio.importer import import_job
from workfolio.operations import analytics, backup, export_applications, recover, recoverable, restore


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    mapping = {"APP_DIR": tmp_path, "DB_PATH": tmp_path / "workfolio.db", "PROFILE_PATH": tmp_path / "profile.json",
               "RESUME_PATH": tmp_path / "resume.txt", "RESUME_PDF_PATH": tmp_path / "resume.pdf",
               "SEARCH_CONFIG_PATH": tmp_path / "searches.yaml", "ENV_PATH": tmp_path / ".env",
               "TAILORED_DIR": tmp_path / "tailored_resumes", "COVER_LETTER_DIR": tmp_path / "cover_letters",
               "LOG_DIR": tmp_path / "logs", "CHROME_WORKER_DIR": tmp_path / "chrome", "APPLY_WORKER_DIR": tmp_path / "workers"}
    for key, value in mapping.items():
        monkeypatch.setattr(config, key, value)
    profile = {"personal": {"full_name": "Jane", "country": "USA", "password": "private-password"},
               "work_authorization": {"legally_authorized_to_work": True, "require_sponsorship": False},
               "compensation": {"salary_expectation": "85000", "salary_currency": "USD"},
               "experience": {"years_of_experience_total": "3"}}
    config.PROFILE_PATH.write_text(json.dumps(profile))
    config.RESUME_PATH.write_text("Master resume")
    config.ENV_PATH.write_text("API_KEY=private-key")
    conn = init_db(config.DB_PATH)
    conn.execute("INSERT INTO jobs(url,title,site) VALUES ('job','Engineer','Board')")
    conn.commit()
    yield conn, profile
    close_connection(config.DB_PATH)


def stored_job(conn):
    return dict(conn.execute("SELECT * FROM jobs WHERE url='job'").fetchone())


def test_screening_approval_tracks_answers_and_profile_changes(workspace):
    conn, profile = workspace
    state = screening_state(conn, profile)
    assert not state["approved"] and not state["missing"]
    approve_answers(conn, state["version"], profile)
    assert screening_state(conn, profile)["approved"]
    profile["work_authorization"]["require_sponsorship"] = True
    assert not screening_state(conn, profile)["approved"]
    with pytest.raises(ValueError, match="changed"):
        approve_answers(conn, state["version"], profile)
    save_answer(conn, "Are you willing to relocate?", "No")
    assert not screening_state(conn, profile)["approved"]


def test_unanswered_questions_are_saved_and_resolved_without_guessing(workspace):
    conn, _ = workspace
    capture_questions(conn, "job", 'SCREENING_QUESTION:{"question":"Do you have a clearance?"}\nRESULT:SCREENING_REVIEW')
    capture_questions(conn, "job", 'SCREENING_QUESTION:{"question":"Do you have a clearance?"}')
    assert len(screening_state(conn)["pending"]) == 1
    save_answer(conn, "Do you have a clearance?", "No")
    assert screening_state(conn)["pending"] == []
    with pytest.raises(ValueError):
        save_answer(conn, "Question", " ")


def test_missing_salary_does_not_treat_currency_as_answer(workspace):
    conn, profile = workspace
    profile["compensation"]["salary_expectation"] = ""
    state = screening_state(conn, profile)
    assert state["missing"]
    with pytest.raises(ValueError):
        approve_answers(conn, state["version"], profile)
    salary = next(row["question"] for row in state["answers"] if "salary" in row["question"])
    save_answer(conn, salary, "Negotiable; discuss with recruiter")
    assert not screening_state(conn, profile)["missing"]


@pytest.mark.parametrize("change,expected", [
    ({"eligibility": {"allowed_locations": ["Detroit"]}}, "needs_review"),
    ({"eligibility": {"authorized_countries": ["USA"]}}, "needs_review"),
    ({"eligibility": {"remote_only": True}}, "needs_review"),
    ({"eligibility": {"employment_types": ["full time"]}}, "needs_review"),
    ({"eligibility": {"minimum_salary": 80000}}, "needs_review"),
])
def test_missing_job_information_requires_review_when_rule_is_enabled(workspace, change, expected):
    conn, _ = workspace
    save_policy(conn, change)
    assert eligibility(conn, stored_job(conn))["status"] == expected


def test_hard_filters_do_not_convert_salary_or_override_explicit_conflicts(workspace):
    conn, _ = workspace
    save_policy(conn, {"eligibility": {"minimum_salary": 85000, "salary_currency": "USD", "authorized_countries": ["USA"]}})
    job = stored_job(conn) | {"country": "USA", "salary_max": 70000, "salary_interval": "YEAR", "salary_currency": "USD"}
    result = eligibility(conn, job)
    assert result["status"] == "excluded"
    with pytest.raises(ValueError, match="hard filter"):
        approve_eligibility(conn, job, "ignore", result["fingerprint"])
    assert eligibility(conn, job | {"salary_currency": "CAD"})["status"] == "needs_review"


def test_eligibility_review_invalidates_when_data_or_policy_changes(workspace):
    conn, _ = workspace
    save_policy(conn, {"eligibility": {"remote_only": True}})
    job = stored_job(conn)
    result = eligibility(conn, job)
    approve_eligibility(conn, job, "Employer confirmed fully remote", result["fingerprint"])
    assert eligibility(conn, job)["status"] == "eligible"
    assert eligibility(conn, job | {"remote_type": "onsite"})["status"] == "excluded"
    save_policy(conn, {"eligibility": {"authorized_countries": ["USA"]}})
    assert eligibility(conn, job)["status"] == "needs_review"


def test_sponsorship_filter_uses_explicit_posting_evidence(workspace):
    conn, profile = workspace
    profile["work_authorization"]["require_sponsorship"] = True
    job = stored_job(conn) | {"full_description": "We cannot sponsor visas for this role."}
    assert eligibility(conn, job, profile)["status"] == "excluded"
    assert eligibility(conn, job | {"full_description": "Sponsorship may be available"}, profile)["status"] == "eligible"


def test_daily_attempt_limit_is_atomic_between_workers(workspace):
    conn, _ = workspace
    save_policy(conn, {"daily_application_limit": 1})
    path = config.DB_PATH
    barrier = Barrier(2)

    def allocate(_):
        connection = get_connection(path)
        barrier.wait(timeout=3)
        try:
            return reserve(connection, "application", "job")
        except LimitReached:
            return None
        finally:
            close_connection(path)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(allocate, [0, 1]))
    assert sum(result is not None for result in results) == 1
    assert spending_summary(conn)["attempts"] == 1


def test_spend_reservations_settlement_and_previews(workspace):
    conn, _ = workspace
    save_policy(conn, {"daily_spend_limit_usd": 1, "application_reserve_usd": .75, "llm_reserve_usd": .1})
    first = reserve(conn, "preview", "job")
    assert spending_summary(conn)["attempts"] == 0
    with pytest.raises(LimitReached):
        reserve(conn, "application", "job")
    settle(conn, first, .1)
    reserve(conn, "application", "job")
    assert spending_summary(conn)["attempts"] == 1
    assert spending_summary(conn)["spend_usd"] == .85


@pytest.mark.parametrize("invalid", [{"daily_application_limit": True}, {"daily_spend_limit_usd": float('nan')},
                                      {"eligibility": {"minimum_salary": -1}}, {"eligibility": {"remote_only": "yes"}}])
def test_invalid_policy_never_partially_writes(workspace, invalid):
    conn, _ = workspace
    before = policy(conn)
    with pytest.raises(ValueError):
        save_policy(conn, invalid)
    assert policy(conn) == before


def test_recovery_does_not_steal_active_workers_or_retry_dead_ones(workspace, monkeypatch):
    conn, _ = workspace
    conn.execute("UPDATE jobs SET apply_status='in_progress',apply_pid=?,apply_host=? WHERE url='job'", (os.getpid(), socket.gethostname()))
    conn.commit()
    assert recoverable(conn) == []
    real_kill = os.kill

    def dead(pid, sig):
        if pid == 999999:
            raise ProcessLookupError
        return real_kill(pid, sig)

    monkeypatch.setattr(os, "kill", dead)
    conn.execute("UPDATE jobs SET apply_pid=999999")
    conn.commit()
    assert len(recover(conn)) == 1
    assert stored_job(conn)["apply_status"] == "needs_review" and stored_job(conn)["applied_at"] is None
    assert recover(conn) == []


def test_import_is_targeted_and_repeated_tracking_url_reuses_job(workspace):
    conn, _ = workspace
    details = {"title": "Backend Engineer", "company": "Acme", "full_description": "Actual job description", "country": "USA"}
    result = import_job(conn, "https://example.org/jobs/123", fetch=lambda url: details)
    assert result["job"]["title"] == "Backend Engineer"
    again = import_job(conn, "https://example.org/jobs/123?utm_source=test", fetch=lambda url: details)
    assert again["job"]["url"] == result["job"]["url"]
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
    with pytest.raises(ValueError):
        import_job(conn, "file:///etc/passwd", fetch=lambda url: details)


def test_analytics_keeps_interview_history_after_rejection(workspace):
    from workfolio.tracker import update_application
    conn, _ = workspace
    conn.execute("UPDATE jobs SET applied_at='2026-11-01',apply_status='applied',verification_confidence='verified'")
    conn.commit()
    update_application(conn, "job", stage="interview")
    update_application(conn, "job", stage="rejected")
    token = reserve(conn, "application", "job")
    settle(conn, token, .25)
    data = analytics(conn)
    assert data["sources"][0]["interviews"] == 1
    assert data["sources"][0]["interview_rate"] == 1
    assert data["sources"][0]["cost_per_verified"] == .25


def test_export_escapes_spreadsheet_formulas(workspace, tmp_path):
    conn, _ = workspace
    conn.execute("UPDATE jobs SET apply_status='failed',title='=HYPERLINK(\"evil\")'")
    conn.commit()
    path = export_applications(conn, tmp_path / "applications.csv")
    assert "'=HYPERLINK" in path.read_text()
    data = json.loads(export_applications(conn, tmp_path / "applications.json", "json").read_text())
    assert data[0]["title"].startswith('=')


def test_backup_restores_new_workspace_and_excludes_credentials(workspace, tmp_path):
    conn, _ = workspace
    from workfolio.local_settings import save_settings
    save_settings(config.APP_DIR, {"GEMINI_API_KEY": "never-in-default-backup"})
    config.TAILORED_DIR.mkdir()
    text = config.TAILORED_DIR / "job.txt"
    text.write_text("Tailored")
    conn.execute("UPDATE jobs SET tailored_resume_path=?,resume_approval_hash='old'", (str(text),))
    conn.commit()
    archive = backup(conn, tmp_path / "snapshot.zip")
    with zipfile.ZipFile(archive) as z:
        assert '.env' not in z.namelist()
        assert 'settings.enc' not in z.namelist()
        assert '.settings.key' not in z.namelist()
        assert "password" not in json.loads(z.read("profile.json"))["personal"]
    destination = tmp_path / "restored"
    restore(archive, destination)
    restored = sqlite3.connect(destination / "workfolio.db")
    row = restored.execute("SELECT tailored_resume_path,resume_approval_hash FROM jobs").fetchone()
    assert row == (str(destination / "tailored_resumes" / "job.txt"), None)
    restored.close()
    assert (destination / "tailored_resumes" / "job.txt").read_text() == "Tailored"
    with pytest.raises(ValueError, match="new directory"):
        restore(archive, destination)


def test_restore_rejects_tampering_and_traversal(workspace, tmp_path):
    conn, _ = workspace
    archive = backup(conn, tmp_path / "snapshot.zip")
    invalid = tmp_path / "invalid.zip"
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(invalid, "w") as target:
        for name in source.namelist():
            target.writestr(name, b"tampered" if name == "resume.txt" else source.read(name))
    with pytest.raises(ValueError, match="checksum"):
        restore(invalid, tmp_path / "invalid-restore")
    assert not (tmp_path / "invalid-restore").exists()
    with zipfile.ZipFile(invalid, "w") as z:
        z.writestr('../outside', 'bad')
        z.writestr('manifest.json', json.dumps({"version": 1, "files": {"../outside": "digest", "workfolio.db": "digest"}}))
        z.writestr('workfolio.db', 'bad')
    with pytest.raises(ValueError, match="Unsafe"):
        restore(invalid, tmp_path / "invalid-restore")


def test_new_question_revokes_previously_reviewed_bank(workspace):
    conn, _ = workspace
    state = screening_state(conn)
    approve_answers(conn, state['version'])
    capture_questions(conn, 'job', 'SCREENING_QUESTION:{"question":"Do you hold a specific license?"}')
    assert not screening_state(conn)['approved']
    with pytest.raises(ValueError):
        approve_answers(conn, screening_state(conn)['version'])


def test_country_and_employment_aliases_use_explicit_metadata(workspace):
    conn, _ = workspace
    save_policy(conn, {'eligibility': {'authorized_countries': ['USA'], 'employment_types': ['Full time']}})
    job = stored_job(conn) | {'country': 'US', 'employment_type': 'FULL_TIME'}
    assert eligibility(conn, job)['status'] == 'eligible'


def test_llm_reserves_before_network_and_stops_when_threshold_is_reached(workspace, monkeypatch):
    import httpx
    from workfolio.llm import LLMClient
    conn, _ = workspace
    save_policy(conn, {'daily_spend_limit_usd': .05, 'llm_reserve_usd': .05})
    client = LLMClient('https://model.example/v1', 'test', 'private')
    calls = []

    def response(*args, **kwargs):
        calls.append(args)
        return httpx.Response(200, json={'choices': [{'message': {'content': 'answer'}}], 'usage': {'prompt_tokens': 10, 'completion_tokens': 10}},
                              request=httpx.Request('POST', 'https://model.example/v1/chat/completions'))

    monkeypatch.setattr(client._client, 'post', response)
    assert client.ask('question') == 'answer'
    with pytest.raises(LimitReached):
        client.ask('another question')
    assert len(calls) == 1 and spending_summary(conn)['spend_usd'] == .05
    client.close()


def test_pending_tailoring_filters_ineligible_jobs_before_limiting(workspace):
    from workfolio.database import get_jobs_by_stage
    conn, _ = workspace
    save_policy(conn, {'eligibility': {'allowed_locations': ['Detroit']}})
    conn.execute("UPDATE jobs SET fit_score=10,full_description='Full description',location='Seattle'")
    conn.execute("INSERT INTO jobs(url,title,fit_score,full_description,location) VALUES ('eligible','Engineer',9,'Full description','Detroit')")
    conn.commit()
    jobs = get_jobs_by_stage(conn, 'pending_tailor', limit=1)
    assert [job['url'] for job in jobs] == ['eligible']


def test_specific_job_preparation_passes_target_to_every_stage(workspace, monkeypatch):
    from workfolio import database
    from workfolio.importer import prepare_job
    from workfolio.scoring import scorer, tailor, cover_letter
    conn, _ = workspace
    monkeypatch.setattr(database, 'get_connection', lambda: conn)
    calls = []
    for name, module, function in [('score', scorer, 'run_scoring'), ('tailor', tailor, 'run_tailoring'), ('cover', cover_letter, 'run_cover_letters')]:
        monkeypatch.setattr(module, function, lambda name=name, **kwargs: calls.append((name, kwargs)) or {})
    prepare_job('job')
    assert [name for name, _ in calls] == ['score', 'tailor', 'cover']
    assert all(values['url'] == 'job' for _, values in calls)
    assert calls[0][1]['rescore']


def test_import_changed_description_invalidates_prepared_materials(workspace):
    conn, _ = workspace
    url = 'https://example.org/jobs/123'
    import_job(conn, url, fetch=lambda _: {'title': 'Engineer', 'full_description': 'Original'})
    conn.execute("UPDATE jobs SET fit_score=9,tailored_resume_path='old.pdf',resume_approval_hash='old' WHERE url=?", (url,))
    conn.commit()
    result = import_job(conn, url, fetch=lambda _: {'title': 'Engineer', 'full_description': 'Changed requirements'})
    assert result['job']['fit_score'] is None and result['job']['tailored_resume_path'] is None
    assert result['job']['resume_approval_hash'] is None


def test_bank_review_invalidates_on_master_resume_change(workspace):
    conn, _ = workspace
    approve_answers(conn, screening_state(conn)['version'])
    config.RESUME_PATH.write_text('Updated experience')
    assert not screening_state(conn)['approved']


def test_job_specific_screening_answer_does_not_leak_to_another_employer(workspace):
    conn, _ = workspace
    conn.execute("INSERT INTO jobs(url,title) VALUES ('other','Engineer')")
    conn.commit()
    question = 'Have you previously worked for this company?'
    capture_questions(conn, 'job', 'SCREENING_QUESTION:' + json.dumps({'question': question}))
    save_answer(conn, question, 'Yes, from 2020 to 2022', job_url='job')
    state = screening_state(conn)
    assert not state['pending']
    approve_answers(conn, state['version'])
    assert screening_state(conn, job_url='job')['approved']
    first = {row['question']: row['answer'] for row in screening_state(conn, job_url='job')['answers']}
    second = {row['question']: row['answer'] for row in screening_state(conn, job_url='other')['answers']}
    assert first[question] == 'Yes, from 2020 to 2022'
    assert question not in second


def test_application_prompt_does_not_invent_sensitive_standard_answers(workspace):
    from workfolio.apply.prompt import _build_profile_summary
    conn, profile = workspace
    profile['personal'].update(email='jane@example.org', phone='555-222-3333')
    text = _build_profile_summary(profile)
    for invented in ('Age 18+: Yes', 'Background Check: Yes', 'Felony: No', 'Previously Worked Here: No', 'Available: Immediately'):
        assert invented not in text


def test_question_reencountered_after_an_inadequate_answer_requires_fresh_review(workspace):
    conn, _ = workspace
    line = 'SCREENING_QUESTION:{"question":"Do you hold a clearance?"}'
    capture_questions(conn, 'job', line)
    save_answer(conn, 'Do you hold a clearance?', 'Need to verify', job_url='job')
    approve_answers(conn, screening_state(conn)['version'])
    assert screening_state(conn)['approved']
    capture_questions(conn, 'job', line)
    assert not screening_state(conn)['approved']
    assert screening_state(conn)['pending']


@pytest.mark.parametrize('minimum,maximum,expected', [
    (70000, None, 'needs_review'),
    (85000, None, 'eligible'),
    (90000, None, 'eligible'),
    (None, 70000, 'excluded'),
    (None, 90000, 'eligible'),
    (70000, 90000, 'eligible'),
    (90000, 70000, 'needs_review'),
    (float('nan'), None, 'needs_review'),
    ('Negotiable', None, 'needs_review'),
    (None, None, 'needs_review'),
])
def test_salary_floor_is_not_mistaken_for_a_salary_ceiling(workspace, minimum, maximum, expected):
    conn, _ = workspace
    save_policy(conn, {'eligibility': {'minimum_salary': 85000, 'salary_currency': 'USD'}})
    job = stored_job(conn) | {'salary_min': minimum, 'salary_max': maximum,
                              'salary_currency': 'USD', 'salary_interval': 'YEAR'}
    assert eligibility(conn, job)['status'] == expected


def test_restore_relative_destination_writes_portable_absolute_paths(workspace, tmp_path, monkeypatch):
    conn, _ = workspace
    config.TAILORED_DIR.mkdir()
    document = config.TAILORED_DIR / 'resume.txt'
    document.write_text('Tailored resume')
    conn.execute('UPDATE jobs SET tailored_resume_path=?', (str(document),))
    conn.commit()
    backup(conn, tmp_path / 'snapshot.zip')
    monkeypatch.chdir(tmp_path)
    destination = restore(Path('snapshot.zip'), Path('relative-restored'))
    assert destination.is_absolute()
    db = sqlite3.connect(destination / 'workfolio.db')
    value = db.execute('SELECT tailored_resume_path FROM jobs').fetchone()[0]
    db.close()
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert Path(value).is_absolute()
    assert Path(value).read_text() == 'Tailored resume'


def test_budget_summary_distinguishes_reserved_estimated_reported_and_uncertain(workspace):
    from workfolio.budget import uncertain, release
    conn, _ = workspace
    reserved = reserve(conn, 'llm')
    estimated = reserve(conn, 'llm')
    settle(conn, estimated, .02, estimated=True)
    reported = reserve(conn, 'llm')
    settle(conn, reported, .01)
    unknown = reserve(conn, 'llm')
    uncertain(conn, unknown)
    released = reserve(conn, 'llm')
    release(conn, released)
    summary = spending_summary(conn)
    assert summary['reserved_usd'] == .05
    assert summary['estimated_usd'] == .02
    assert summary['reported_usd'] == .01
    assert summary['uncertain_usd'] == .05
    assert summary['spend_usd'] == .13
    assert summary['state_counts']['released'] == 1
    # Estimates and cleanup cannot overwrite an amount actually reported by the provider.
    settle(conn, reported, 10, estimated=True)
    release(conn, reported)
    uncertain(conn, reported)
    assert spending_summary(conn)['reported_usd'] == .01


def test_budget_reservations_respect_the_callers_transaction(workspace):
    conn, _ = workspace
    with pytest.raises(ValueError, match='transaction'):
        reserve(conn, 'application', within_transaction=True)
    conn.execute('BEGIN IMMEDIATE')
    reserve(conn, 'application', 'job', within_transaction=True)
    assert conn.in_transaction
    conn.rollback()
    assert spending_summary(conn)['attempts'] == 0


def test_missing_token_usage_retains_an_estimate_instead_of_zero_cost(workspace, monkeypatch):
    import httpx
    from workfolio.llm import LLMClient
    conn, _ = workspace
    save_policy(conn, {'input_per_million_usd': 1, 'output_per_million_usd': 1})
    client = LLMClient('https://model.example', 'test', 'private', max_retries=1)
    monkeypatch.setattr(client._client, 'post', lambda *a, **kw: httpx.Response(
        200, json={'choices': [{'message': {'content': 'answer'}}]}, request=httpx.Request('POST', 'https://model.example')))
    try:
        assert client.ask('question') == 'answer'
    finally:
        client.close()
    assert spending_summary(conn)['estimated_usd'] == .05


def test_network_failure_keeps_uncertain_cost_but_provider_rejection_releases_it(workspace, monkeypatch):
    import httpx
    from workfolio.llm import LLMClient
    conn, _ = workspace
    client = LLMClient('https://model.example', 'test', 'private', max_retries=1)

    def disconnected(*args, **kwargs):
        raise httpx.ConnectError('network unavailable')

    monkeypatch.setattr(client._client, 'post', disconnected)
    with pytest.raises(httpx.ConnectError):
        client.ask('question')
    assert spending_summary(conn)['uncertain_usd'] == .05
    monkeypatch.setattr(client._client, 'post', lambda *a, **kw: httpx.Response(
        401, request=httpx.Request('POST', 'https://model.example')))
    with pytest.raises(httpx.HTTPStatusError):
        client.ask('question')
    assert spending_summary(conn)['state_counts']['released'] == 1
    assert spending_summary(conn)['spend_usd'] == .05
    client.close()


def test_historical_settled_costs_remain_readable(workspace):
    conn, _ = workspace
    from workfolio.controls import utcnow
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).date().isoformat()
    conn.executemany('INSERT INTO spending(id,day,scope,reserved,cost,state,estimated,created_at) VALUES (?,?,?,?,?,?,?,?)', [
        ('old-reported', today, 'llm', 1, .25, 'settled', 0, utcnow()),
        ('old-estimate', today, 'llm', 1, .5, 'settled', 1, utcnow()),
    ])
    conn.commit()
    summary = spending_summary(conn)
    assert summary['reported_usd'] == .25 and summary['estimated_usd'] == .5
    assert summary['spend_usd'] == .75


def test_restore_accepts_original_project_database_name(workspace, tmp_path):
    conn, _ = workspace
    archive = backup(conn, tmp_path / 'current.zip')
    legacy = tmp_path / 'legacy.zip'
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(legacy, 'w') as target:
        manifest = json.loads(source.read('manifest.json'))
        manifest['files']['applypilot.db'] = manifest['files'].pop('workfolio.db')
        for name in source.namelist():
            if name == 'manifest.json':
                target.writestr(name, json.dumps(manifest))
            else:
                target.writestr('applypilot.db' if name == 'workfolio.db' else name, source.read(name))
    destination = tmp_path / 'restored-legacy'
    restore(legacy, destination)
    assert (destination / 'workfolio.db').is_file()
    with sqlite3.connect(destination / 'workfolio.db') as restored:
        assert restored.execute('PRAGMA quick_check').fetchone()[0] == 'ok'


def test_explicit_secret_backup_preserves_encrypted_settings(workspace, tmp_path):
    from workfolio.local_settings import KEY_FILE, SETTINGS_FILE, read_settings, save_settings
    conn, _ = workspace
    save_settings(config.APP_DIR, {"GEMINI_API_KEY": "explicit-secret"})
    archive = backup(conn, tmp_path / "with-secrets.zip", include_secrets=True)
    with zipfile.ZipFile(archive) as z:
        assert SETTINGS_FILE in z.namelist() and KEY_FILE in z.namelist()
        assert ".env" not in z.namelist()
        assert b"explicit-secret" not in z.read(SETTINGS_FILE)
    destination = tmp_path / "restored-with-secrets"
    restore(archive, destination)
    assert read_settings(destination)["GEMINI_API_KEY"] == "explicit-secret"
