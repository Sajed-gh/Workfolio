import json

import pytest

from workfolio import config
from workfolio.controls import approve_answers, screening_state, save_policy
from workfolio.budget import reserve
from workfolio.database import close_connection, init_db
from workfolio.review import approve_resume, generate_review
from workfolio.workflow import NextSteps


@pytest.fixture
def ready_job(tmp_path, monkeypatch):
    for key, value in {'APP_DIR': tmp_path, 'DB_PATH': tmp_path/'jobs.db',
                       'PROFILE_PATH': tmp_path/'profile.json', 'RESUME_PATH': tmp_path/'resume.txt'}.items():
        monkeypatch.setattr(config, key, value)
    profile = {'personal': {'full_name': 'Jane', 'email': 'jane@example.org', 'phone': '1234567890'},
               'work_authorization': {'legally_authorized_to_work': True, 'require_sponsorship': False},
               'compensation': {'salary_expectation': '90000', 'salary_currency': 'USD'},
               'experience': {'years_of_experience_total': 3}}
    config.PROFILE_PATH.write_text(json.dumps(profile))
    config.RESUME_PATH.write_text('Original resume')
    path = tmp_path / 'tailored.txt'
    path.write_text('Tailored resume')
    path.with_suffix('.pdf').write_bytes(b'%PDF-1.4 test')
    conn = init_db(config.DB_PATH)
    conn.execute('INSERT INTO jobs(url,title,company,full_description,fit_score,tailored_resume_path) VALUES (?,?,?,?,?,?)',
                 ('https://example.org/jobs/123', 'Engineer', 'Example', 'Actual description', 9, str(path)))
    conn.commit()
    job = dict(conn.execute('SELECT * FROM jobs').fetchone())
    _, version = generate_review(job)
    approve_resume(conn, job, version)
    approve_answers(conn, screening_state(conn)['version'])
    yield conn, dict(conn.execute('SELECT * FROM jobs').fetchone())
    close_connection(config.DB_PATH)


def test_ready_job_has_a_safe_preview_as_its_next_step(ready_job):
    conn, job = ready_job
    assert NextSteps(conn).for_job(job)['code'] == 'preview'


@pytest.mark.parametrize('changes,expected', [
    ({'applied_at': '2026-01-01'}, 'track'),
    ({'apply_status': 'in_progress'}, 'activity'),
    ({'apply_status': 'needs_review'}, 'submission_review'),
    ({'full_description': None}, 'enrich'),
    ({'fit_score': None}, 'score'),
    ({'fit_score': 3}, 'fit'),
    ({'tailored_resume_path': None}, 'prepare'),
    ({'resume_approval_hash': None}, 'resume_review'),
])
def test_next_step_explains_one_relevant_blocker(ready_job, changes, expected):
    conn, job = ready_job
    assert NextSteps(conn).for_job(job | changes)['code'] == expected


def test_daily_limit_and_answer_review_have_distinct_actions(ready_job):
    conn, job = ready_job
    conn.execute("DELETE FROM app_settings WHERE key='screening_approval'")
    conn.commit()
    assert NextSteps(conn).for_job(job)['code'] == 'answers'
    approve_answers(conn, screening_state(conn)['version'])
    save_policy(conn, {'daily_application_limit': 1})
    reserve(conn, 'application', 'another-job')
    assert NextSteps(conn).for_job(job)['code'] == 'limits'


def test_missing_pdf_suggests_rebuilding_instead_of_an_unusable_review(ready_job):
    from pathlib import Path
    conn, job = ready_job
    Path(job['tailored_resume_path']).with_suffix('.pdf').unlink()
    assert NextSteps(conn).for_job(job)['code'] == 'documents'
