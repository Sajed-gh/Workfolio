"""One actionable next step for a job, using the same checks as the worker."""
from __future__ import annotations

from datetime import date

from workfolio import config
from workfolio.budget import spending_summary
from workfolio.controls import eligibility, screening_state
from workfolio.duplicates import DuplicateIndex
from workfolio.policy import profile_data
from workfolio.review import is_approved, resume_version


def step(code, label, reason, page="job"):
    return {"code": code, "label": label, "reason": reason, "page": page}


class NextSteps:
    def __init__(self, conn, duplicate_index=None):
        self.conn = conn
        self.profile = profile_data()
        self.duplicates = duplicate_index or DuplicateIndex(conn)
        self.answers = screening_state(conn, self.profile)
        self.usage = spending_summary(conn)

    def for_job(self, job):
        if job.get("applied_at") or job.get("apply_status") == "applied":
            due = job.get("follow_up_date")
            if due and due <= date.today().isoformat() and job.get("tracker_stage") not in ("rejected", "withdrawn"):
                return step("follow_up", "Follow up", "A local follow-up reminder is due. Review your notes before contacting the employer.")
            return step("track", "Track progress", "Record interviews, offers, notes, and your next follow-up.")
        if job.get("apply_status") == "in_progress":
            return step("activity", "View activity", "This job has an active claim; inspect its worker or recovery status.", "activity")
        if job.get("apply_status") == "needs_review":
            return step("submission_review", "Review evidence", "The previous submission is uncertain. Check the receipt before any retry.")
        if job.get("apply_status") == "manual":
            return step("manual", "Apply manually", "This site requires manual application; inspect your documents and open the posting.")
        if (job.get("apply_attempts") or 0) >= config.DEFAULTS["max_apply_attempts"]:
            return step("retry_review", "Review failed attempts", "The attempt limit is exhausted. Inspect the failure before explicitly resetting it.")
        personal = self.profile.get("personal", {})
        if (not all(personal.get(key) for key in ("full_name", "email", "phone"))
                or not config.RESUME_PATH.is_file()):
            return step("setup", "Complete profile", "Add your contact details and master resume first.", "setup")
        if self.duplicates.blocked(job):
            return step("duplicates", "Review duplicate", "A matching job is submitted, active, or held for review.")
        result = eligibility(self.conn, job, self.profile)
        if result["status"] == "excluded":
            return step("excluded", "Review filters", "This posting conflicts with a hard eligibility rule.", "controls")
        if result["status"] != "eligible":
            return step("eligibility", "Review eligibility", "Verify the posting's missing eligibility facts.")
        if not job.get("full_description"):
            return step("enrich", "Fetch description", "Run enrichment to retrieve the complete job description.", "pipeline")
        if job.get("fit_score") is None:
            return step("score", "Score this role", "Score the posting against your real experience.", "pipeline")
        if job["fit_score"] < config.DEFAULTS["min_score"]:
            return step("fit", "Review job fit", "The fit score is below the default preparation threshold; inspect the reasoning.")
        if not job.get("tailored_resume_path"):
            return step("prepare", "Prepare materials", "Generate this job's resume and cover letter before applying.", "pipeline")
        try:
            resume_version(job)
        except (OSError, ValueError):
            return step("documents", "Prepare documents", "The resume text or PDF is missing; rebuild the application documents.", "pipeline")
        if not is_approved(job):
            return step("resume_review", "Review resume", "Compare the tailored resume and PDF, then approve this exact version.")
        if not self.answers["approved"]:
            return step("answers", "Review answers", "Review missing or changed screening answers before a real submission.", "controls")
        limits = self.usage["policy"]
        if ((limits["daily_application_limit"] and self.usage["attempts"] >= limits["daily_application_limit"])
                or (limits["daily_spend_limit_usd"] and self.usage["spend_usd"] + limits["application_reserve_usd"] > limits["daily_spend_limit_usd"] + 1e-9)):
            return step("limits", "Review daily limits", "New work is paused by your UTC-day attempt or spending threshold.", "controls")
        return step("preview", "Preview application", "Materials and answers are reviewed. Preview first; real submissions remain an explicit choice.", "preview")
