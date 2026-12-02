import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from workfolio.analysis import analyze_documents, add_ai_review, write_report


@pytest.fixture
def documents():
    profile = {
        "personal": {"full_name": "Jane Smith", "email": "jane@company.org", "phone": "(313) 222-9876",
                     "city": "Detroit", "country": "USA", "password": 'private"password'},
        "work_authorization": {"legally_authorized_to_work": True, "require_sponsorship": False},
        "experience": {"years_of_experience_total": "3", "current_title": "Engineer", "target_role": "Backend Engineer"},
        "skills_boundary": {"languages": ["Python", "SQL", "C++"]},
        "resume_facts": {"preserved_companies": ["Real Company"], "preserved_projects": [],
                         "preserved_school": "State College", "real_metrics": ["30%"]},
    }
    resume = ("Jane Smith\njane@company.org | 313-222-9876\nSUMMARY\n3 years of experience\n"
              "EXPERIENCE\nEngineer, Real Company, 2020-2023\n- Built Python and SQL services, reducing latency 30%.\n"
              "SKILLS\nPython, SQL, C++\nEDUCATION\nState College\n")
    return resume, profile


def test_complete_profile_accepts_false_authorization_and_formatted_phone(documents):
    resume, profile = documents
    report = analyze_documents(resume, profile)
    assert not any(f["priority"] == "high" for f in report["findings"])
    assert not any("phone" in f["title"] for f in report["findings"])
    assert not any("skills listed only" in f["title"].lower() for f in report["findings"])
    assert report["target_role"] == "Backend Engineer"
    assert analyze_documents(resume, profile, "Data Engineer")["target_role"] == "Data Engineer"


def test_placeholder_profile_is_flagged():
    example = Path(__file__).parents[1] / "profile.example.json"
    report = analyze_documents("", json.loads(example.read_text()))
    titles = [f["title"] for f in report["findings"]]
    assert "Complete full name" in titles and "Complete email" in titles
    assert "Resume is empty" in titles
    assert report["findings"][0]["priority"] == "high"


def test_inconsistencies_are_grounded_and_do_not_sum_overlapping_dates(documents):
    resume, profile = documents
    resume = resume.replace("3 years", "5 years").replace("State College", "Other College")
    resume += "Other job 2023-2020\n"
    report = analyze_documents(resume, profile)
    titles = [f["title"] for f in report["findings"]]
    assert "Review experience totals" in titles
    assert "Reconcile preserved school" in titles
    assert "Review a date range" in titles
    profile["experience"]["years_of_experience_total"] = "5"
    assert "Review experience totals" not in [f["title"] for f in analyze_documents(resume, profile)["findings"]]


def test_vague_and_repeated_bullets_ask_for_real_evidence(documents):
    resume, profile = documents
    resume += "- Worked on backend APIs\n- Worked on backend APIs\n"
    report = analyze_documents(resume, profile)
    findings = [f for f in report["findings"] if f["title"] == "Explain your contribution and result"]
    assert len(findings) == 2
    assert "number only if" in findings[0]["suggestion"]
    assert findings[0]["question"]
    assert any("repeated bullet" in f["title"] for f in report["findings"])


def test_missing_or_malformed_sections_produce_actionable_findings():
    report = analyze_documents("Name", {"personal": [], "experience": {"years_of_experience_total": 0}})
    assert any(f["title"] == "Invalid personal section" for f in report["findings"])
    assert not any(f["title"] == "Complete years of experience total" for f in report["findings"])
    with pytest.raises(ValueError, match="JSON object"):
        analyze_documents("Name", [])


class FakeClient:
    def __init__(self, output):
        self.output = output
        self.messages = None

    def chat(self, messages, **kwargs):
        self.messages = messages
        if isinstance(self.output, Exception):
            raise self.output
        return self.output


def finding(evidence="Built Python and SQL services, reducing latency 30%."):
    return {"priority": "medium", "category": "quality", "title": "Clarify scope", "evidence": evidence,
            "suggestion": "Describe the service's purpose using facts you can support.",
            "question": "Who used this service?"}


def test_ai_review_redacts_credentials_before_json_encoding_and_requires_evidence(documents):
    resume, profile = documents
    resume += '\nprivate"password\n'
    report = analyze_documents(resume, profile)
    client = FakeClient(json.dumps({"findings": [finding(), finding("Invented experience"), finding("")]}))
    add_ai_review(report, resume, profile, client)
    ai = [f for f in report["findings"] if f["source"].startswith("AI")]
    assert len(ai) == 1
    payload = json.loads(client.messages[1]["content"])
    assert profile["personal"]["password"] not in payload["resume"]
    assert "personal" not in payload["profile"]
    assert "313-222-9876" not in payload["resume"]
    assert "jane@company.org" not in payload["resume"]
    assert "[redacted]" in payload["resume"]


@pytest.mark.parametrize("output", ["not json", "[]", '{"findings":"bad"}', RuntimeError("secret-token")])
def test_ai_failure_keeps_local_findings_without_persisting_provider_errors(documents, output):
    resume, profile = documents
    report = analyze_documents(resume, profile)
    count = len(report["findings"])
    add_ai_review(report, resume, profile, FakeClient(output))
    assert len(report["findings"]) == count
    assert "local checks completed" in report["ai_status"]
    assert "secret-token" not in json.dumps(report)


def test_html_escapes_findings_and_excludes_stored_password(documents, tmp_path):
    resume, profile = documents
    resume += '- Worked on <script>alert(1)</script> private"password\n'
    report = analyze_documents(resume, profile)
    path = write_report(report, tmp_path)
    html = path.read_text()
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
    assert profile["personal"]["password"] not in html
    assert profile["personal"]["password"] not in (tmp_path / "analysis.json").read_text()


def test_cli_writes_report_without_changing_inputs_or_opening_browser(documents, tmp_path, monkeypatch):
    from workfolio import cli, config
    import webbrowser
    resume, profile = documents
    resume_path = tmp_path / "resume.txt"
    profile_path = tmp_path / "profile.json"
    resume_path.write_text(resume)
    profile_path.write_text(json.dumps(profile))
    before = (resume_path.read_bytes(), profile_path.read_bytes())
    monkeypatch.setattr(config, "RESUME_PATH", resume_path)
    monkeypatch.setattr(config, "PROFILE_PATH", profile_path)
    monkeypatch.setattr(webbrowser, "open", lambda path: pytest.fail("Browser should not open"))
    runner = CliRunner()
    report_dir = tmp_path / "report"
    result = runner.invoke(cli.app, ["analyze", "--no-open", "--target-role", "Data Engineer",
                                     "--output", str(report_dir)])
    assert result.exit_code == 0, result.output
    assert (report_dir / "index.html").is_file()
    report = json.loads((report_dir / "analysis.json").read_text())
    assert report["target_role"] == "Data Engineer" and report["ai_status"] == "not requested"
    assert (resume_path.read_bytes(), profile_path.read_bytes()) == before
    resume_path.unlink()
    result = runner.invoke(cli.app, ["analyze", "--no-open"])
    assert result.exit_code == 1 and "workfolio init" in result.output


def test_generic_summary_and_missing_dates_have_concrete_suggestions(documents):
    resume, profile = documents
    resume = resume.replace("3 years of experience", "Highly motivated team player")
    resume = resume.replace("2020-2023", "")
    report = analyze_documents(resume, profile)
    titles = [f["title"] for f in report["findings"]]
    assert "Make the summary more specific" in titles
    assert "Check employment dates" in titles


def test_cli_ai_unavailable_still_writes_local_report(documents, tmp_path, monkeypatch):
    from workfolio import cli, config
    resume, profile = documents
    path = tmp_path / "resume.txt"
    path.write_text(resume)
    monkeypatch.setattr(config, "RESUME_PATH", path)
    monkeypatch.setattr(config, "load_profile", lambda: profile)

    def unavailable():
        raise RuntimeError("private-provider-credential")

    monkeypatch.setattr(config, "load_env", unavailable)
    result = CliRunner().invoke(cli.app, ["analyze", "--ai", "--no-open", "--output", str(tmp_path / "report")])
    assert result.exit_code == 0, result.output
    report = json.loads((tmp_path / "report" / "analysis.json").read_text())
    assert report["findings"] and "unavailable" in report["ai_status"]
    assert "private-provider-credential" not in result.output
    assert "private-provider-credential" not in json.dumps(report)
