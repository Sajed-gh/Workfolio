import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from workfolio.apply.verification import (
    capture_baseline, capture_evidence, confirmation_line, fingerprint, result_code, verified_receipt,
)


@pytest.mark.parametrize("text", [
    "Your application has been received.", "Application successfully submitted!",
    "We've received your application.",
])
def test_explicit_application_confirmation(text):
    assert confirmation_line("Header\n" + text + "\nFooter") == text


@pytest.mark.parametrize("text", [
    "Thank you", "Thank you for applying to Example", "Click Submit to send your application",
    "FAQ: How do I know my application has been received?", "Your application has not been submitted.",
    "Preview: Your application has been received.", "Application form",
])
def test_generic_or_negative_text_is_not_confirmation(text):
    assert confirmation_line(text) is None


@pytest.mark.parametrize(("output", "expected"), [
    ("I will output RESULT:APPLIED later", None),
    ("RESULT:APPLIED\nRESULT:FAILED:validation", "FAILED:validation"),
    ("RESULT:APPLIED -- submitted successfully", "APPLIED"),
    ("RESULT:DRY_RUN", "DRY_RUN"), ("RESULT:APPLIED_BUT_NOT_REALLY", None),
])
def test_only_standalone_final_result_is_used(output, expected):
    assert result_code(output) == expected


@pytest.fixture
def browser(monkeypatch):
    page = SimpleNamespace(url="https://example.com/confirmation", text="Your application has been received.\nExample\nEngineer")
    page.locator = lambda selector: SimpleNamespace(inner_text=lambda timeout: page.text)
    page.screenshot = lambda path, **kwargs: Path(path).write_bytes(b"screenshot")
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[page])])

    class Playwright:
        def __enter__(self):
            return SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=lambda *args, **kwargs: browser))

        def __exit__(self, *args):
            pass

    monkeypatch.setitem(sys.modules, "playwright", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(sync_playwright=Playwright))
    return page


def test_new_confirmation_saves_url_text_and_screenshot(browser, tmp_path):
    job = {"url": "https://example.com/job", "title": "Engineer", "company": "Example", "apply_run_id": "attempt-1"}
    receipt = capture_evidence(9222, job, tmp_path, set())
    saved = json.loads(receipt.read_text())
    assert verified_receipt(receipt, job["url"])
    assert saved["pages"][0]["url"] == browser.url
    assert saved["pages"][0]["text"] == browser.text
    assert (tmp_path / saved["pages"][0]["screenshot"]).exists()
    assert not verified_receipt(receipt, "https://example.com/other-job")


def test_stale_confirmation_is_not_success(browser, tmp_path):
    baseline = capture_baseline(9222)
    assert fingerprint(browser.url, browser.text) in baseline
    receipt = capture_evidence(9222, {"url": "https://example.com/job", "title": "Engineer", "company": "Example", "apply_run_id": "attempt-1"}, tmp_path, baseline)
    assert not verified_receipt(receipt, "https://example.com/job")


def test_missing_baseline_cannot_verify_success(browser, tmp_path):
    receipt = capture_evidence(9222, {"url": "https://example.com/job", "title": "Engineer", "company": "Example", "apply_run_id": "attempt-1"}, tmp_path, None)
    assert not verified_receipt(receipt, "https://example.com/job")


def test_screenshot_failure_cannot_verify_success(browser, tmp_path):
    def screenshot(**kwargs):
        raise RuntimeError("browser disconnected")
    browser.screenshot = screenshot
    receipt = capture_evidence(9222, {"url": "https://example.com/job", "title": "Engineer", "company": "Example", "apply_run_id": "attempt-1"}, tmp_path, set())
    assert not verified_receipt(receipt, "https://example.com/job")
    assert "browser disconnected" in receipt.read_text()


def test_deleted_screenshot_invalidates_receipt(browser, tmp_path):
    receipt = capture_evidence(9222, {"url": "https://example.com/job", "title": "Engineer", "company": "Example", "apply_run_id": "attempt-1"}, tmp_path, set())
    next(tmp_path.glob("*.png")).unlink()
    assert not verified_receipt(receipt, "https://example.com/job")


def test_stale_confirmation_with_changing_footer_is_not_new(browser, tmp_path):
    baseline = capture_baseline(9222)
    browser.text += "\nUpdated footer timestamp"
    receipt = capture_evidence(9222, {"url": "https://example.com/job", "title": "Engineer", "company": "Example", "apply_run_id": "attempt-1"}, tmp_path, baseline)
    assert not verified_receipt(receipt, "https://example.com/job")


def evidence_job():
    return {'url': 'https://example.com/jobs/123', 'title': 'Engineer', 'company': 'Example', 'apply_run_id': 'attempt-1'}


def test_generic_confirmation_without_job_context_does_not_verify(browser, tmp_path):
    browser.text = 'Your application has been received.'
    receipt = capture_evidence(9222, evidence_job(), tmp_path, set())
    assert not verified_receipt(receipt, evidence_job())


def test_confirmation_from_an_unrelated_site_or_role_does_not_verify(browser, tmp_path):
    browser.url = 'https://unrelated.example/confirmation'
    receipt = capture_evidence(9222, evidence_job(), tmp_path, set())
    assert not verified_receipt(receipt, evidence_job())
    browser.url = 'https://example.com/confirmation'
    browser.text = 'Your application has been received.\nExample\nProduct Designer'
    receipt = capture_evidence(9222, evidence_job(), tmp_path, set())
    assert not verified_receipt(receipt, evidence_job())


def test_evidence_is_bound_to_the_attempt_and_unchanged_screenshot(browser, tmp_path):
    job = evidence_job()
    receipt = capture_evidence(9222, job, tmp_path, set())
    assert verified_receipt(receipt, job)
    assert not verified_receipt(receipt, job | {'apply_run_id': 'another-attempt'})
    next(tmp_path.glob('*.png')).write_bytes(b'changed screenshot')
    assert not verified_receipt(receipt, job)


def test_known_requisition_requires_that_specific_opening(browser, tmp_path):
    job = evidence_job() | {'requisition_id': 'REQ123'}
    receipt = capture_evidence(9222, job, tmp_path, set())
    assert not verified_receipt(receipt, job)
    browser.text += '\nREQ123'
    receipt = capture_evidence(9222, job, tmp_path, set())
    assert verified_receipt(receipt, job)


def test_page_navigation_during_capture_cannot_verify(browser, tmp_path):
    def screenshot(path, **kwargs):
        Path(path).write_bytes(b'screenshot')
        browser.url = 'https://example.com/another-page'
    browser.screenshot = screenshot
    receipt = capture_evidence(9222, evidence_job(), tmp_path, set())
    assert not verified_receipt(receipt, evidence_job())


def test_legacy_receipt_is_not_used_to_verify_a_new_submission(tmp_path):
    image = tmp_path / 'page.png'
    image.write_bytes(b'screenshot')
    receipt = tmp_path / 'receipt.json'
    receipt.write_text(json.dumps({'job_url': evidence_job()['url'], 'confirmed': True, 'pages': [
        {'url': 'https://example.com/confirmation', 'text': 'Your application has been received.',
         'new_state': True, 'screenshot': image.name}]}))
    assert not verified_receipt(receipt, evidence_job())
