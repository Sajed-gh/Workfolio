import json

import pytest

from workfolio.application_state import (hold_interrupted, mark_manually, record_result,
                                         release_claim, reset_failures, retry_reviewed)
from workfolio.database import close_connection, init_db


@pytest.fixture
def states(tmp_path):
    path = tmp_path / 'states.db'
    conn = init_db(path)
    conn.execute("INSERT INTO jobs(url,title,apply_status,apply_attempts) VALUES ('job','Engineer','needs_review',2)")
    conn.commit()
    yield conn
    close_connection(path)


def row(conn):
    return dict(conn.execute("SELECT * FROM jobs WHERE url='job'").fetchone())


@pytest.mark.parametrize('status', ['failed', 'dry_run', 'screening_review', 'needs_review', 'expired'])
def test_late_worker_results_cannot_downgrade_a_submitted_application(states, status):
    mark_manually(states, 'job', 'applied')
    before = row(states)
    assert record_result(states, 'job', status, 'Late result') == 'applied'
    assert row(states) == before
    with pytest.raises(ValueError, match='submitted'):
        mark_manually(states, 'job', 'failed')
    assert reset_failures(states) == 0


def test_verified_result_keeps_verified_evidence_when_manually_marked_again(states, tmp_path):
    (tmp_path / 'screen.png').write_bytes(b'test screenshot')
    from workfolio.apply.verification import save_receipt
    states.execute("UPDATE jobs SET company='Example',application_url='https://example.org/jobs/123',apply_run_id='attempt-1'")
    states.commit()
    receipt = save_receipt(row(states), tmp_path, [{
        'url': 'https://example.org/confirmation', 'text': 'Your application has been received.\nExample\nEngineer',
        'new_state': True, 'screenshot': 'screen.png',
    }])
    states.execute("UPDATE jobs SET application_evidence_path=? WHERE url='job'", (str(receipt),))
    states.commit()
    assert record_result(states, 'job', 'applied') == 'applied'
    before = row(states)
    assert before['verification_confidence'] == 'verified'
    mark_manually(states, 'job', 'applied')
    assert row(states) == before


def test_worker_claims_are_not_overridden_by_manual_actions(states):
    states.execute("UPDATE jobs SET apply_status='in_progress'")
    states.commit()
    for status in ('applied', 'failed'):
        with pytest.raises(ValueError, match='progress'):
            mark_manually(states, 'job', status)
    with pytest.raises(ValueError):
        retry_reviewed(states, 'job')
    assert reset_failures(states) == 0
    assert hold_interrupted(states, 'job') == 1
    assert row(states)['apply_attempts'] == 2
    retry_reviewed(states, 'job')
    assert row(states)['apply_status'] is None


def test_manual_checked_failure_has_consistent_retry_behavior(states):
    mark_manually(states, 'job', 'failed', 'Checked the employer portal; no submission')
    result = row(states)
    assert result['apply_status'] == 'failed' and result['apply_attempts'] == 0
    assert result['applied_at'] is None
    assert reset_failures(states) == 1


def test_bulk_reset_preserves_uncertain_and_inconsistent_submitted_records(states):
    states.execute("INSERT INTO jobs(url,apply_status,applied_at,apply_attempts) VALUES ('submitted','failed','2026-11-01',2)")
    states.execute("INSERT INTO jobs(url,apply_status,apply_attempts) VALUES ('failed','failed',3)")
    states.commit()
    assert reset_failures(states) == 1
    assert row(states)['apply_status'] == 'needs_review'
    assert states.execute("SELECT apply_status FROM jobs WHERE url='submitted'").fetchone()[0] == 'failed'


def test_state_service_does_not_commit_its_callers_transaction(states):
    before = row(states)
    states.execute('BEGIN IMMEDIATE')
    states.execute("UPDATE jobs SET title='Uncommitted edit' WHERE url='job'")
    mark_manually(states, 'job', 'failed')
    assert states.in_transaction
    states.rollback()
    assert row(states) == before


def test_unknown_jobs_and_result_states_are_rejected(states):
    with pytest.raises(ValueError, match='No job'):
        mark_manually(states, 'missing', 'applied')
    with pytest.raises(ValueError, match='Unknown'):
        record_result(states, 'job', 'invented-status')
    assert row(states)['apply_status'] == 'needs_review'


def test_releasing_a_claim_never_reopens_a_submitted_job(states):
    states.execute("UPDATE jobs SET apply_status='in_progress',applied_at='2026-11-01'")
    states.commit()
    release_claim(states, 'job')
    assert row(states)['apply_status'] == 'in_progress'
    assert hold_interrupted(states, 'job') == 0


def test_manual_confirmation_repairs_inconsistent_status_without_losing_verified_history(states):
    states.execute("UPDATE jobs SET apply_status='failed',applied_at='2026-11-01',verification_confidence='verified'")
    states.commit()
    mark_manually(states, 'job', 'applied')
    result = row(states)
    assert result['apply_status'] == 'applied'
    assert result['applied_at'] == '2026-11-01'
    assert result['verification_confidence'] == 'verified'
