"""Loopback-only web app using the standard library and existing Workfolio services."""

from __future__ import annotations

import base64
import json
import math
import mimetypes
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from workfolio import config
from workfolio.database import get_stats, init_db, get_connection
from workfolio.workflow import NextSteps
from workfolio.application_state import mark_manually, retry_reviewed, reset_failures
from workfolio.duplicates import DuplicateIndex, mark_separate, restore_check
from workfolio.review import approve_resume, generate_review, is_approved
from workfolio.tracker import history, list_applications, summary, update_application
from workfolio.controls import (policy, screening_state, save_answer, approve_answers, save_policy,
                                 spending_summary, eligibility, approve_eligibility)
from workfolio.operations import analytics, recoverable, recover

ASSETS = Path(__file__).parent
MASK = "[saved — unchanged]"
ENV_KEYS = ("GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_URL", "LLM_API_KEY", "LLM_MODEL", "CAPSOLVER_API_KEY", "CHROME_PATH")
SECRET_KEYS = {"GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_API_KEY", "CAPSOLVER_API_KEY"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    try:
        with open(temporary, "xb") as stream:
            os.chmod(temporary, 0o600)
            stream.write(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def mask_profile(value):
    if isinstance(value, dict):
        return {key: MASK if any(part in key.lower() for part in ("password", "secret", "token", "api_key")) and item
                else mask_profile(item) for key, item in value.items()}
    if isinstance(value, list):
        return [mask_profile(item) for item in value]
    return value


def restore_secrets(value, previous):
    if value == MASK:
        return previous
    if isinstance(value, dict):
        previous = previous if isinstance(previous, dict) else {}
        return {key: restore_secrets(item, previous.get(key, "")) for key, item in value.items()}
    if isinstance(value, list):
        previous = previous if isinstance(previous, list) else []
        return [restore_secrets(item, previous[index] if index < len(previous) else "")
                for index, item in enumerate(value)]
    return value


class Tasks:
    """One cancellable CLI process at a time, with bounded live log output."""

    def __init__(self):
        self.lock = threading.RLock()
        self.items = {}
        self.process = None

    def busy(self):
        with self.lock:
            return any(task["status"] in ("running", "stopping") for task in self.items.values())

    def snapshot(self):
        with self.lock:
            return [{key: list(value) if key == "lines" else value for key, value in item.items()}
                    for item in reversed(list(self.items.values()))]

    def start(self, action: str, args: list[str], output: Path | None = None):
        with self.lock:
            if self.busy():
                raise ValueError("A task is already running. Wait for it to finish or stop it first.")
            task_id = secrets.token_hex(12)
            task = {"id": task_id, "action": action, "status": "running", "started_at": now(),
                    "finished_at": None, "exit_code": None, "lines": deque(maxlen=400),
                    "output": str(output) if output else None}
            env = os.environ.copy()
            env["WORKFOLIO_DIR"] = str(config.APP_DIR.resolve())
            env["PYTHONUNBUFFERED"] = "1"
            env["NO_COLOR"] = "1"
            env["TERM"] = "dumb"
            source_root = str(Path(__file__).resolve().parents[2])
            env["PYTHONPATH"] = source_root + os.pathsep + env.get("PYTHONPATH", "")
            process = subprocess.Popen([sys.executable, "-m", "workfolio", *args],
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                       text=True, encoding="utf-8", errors="replace", env=env,
                                       start_new_session=True)
            self.process = process
            self.items[task_id] = task
            # Retain a small recent task history. Full agent logs remain in the data directory.
            while len(self.items) > 20:
                self.items.pop(next(iter(self.items)))
            threading.Thread(target=self._watch, args=(task, process), daemon=True).start()
            return task_id

    def close(self):
        self.stop()
        with self.lock:
            process = self.process
        if process is not None:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()

    def _watch(self, task, process):
        try:
            for line in process.stdout:
                with self.lock:
                    task["lines"].append(line.rstrip()[:4000])
            code = process.wait()
            with self.lock:
                task["status"] = "cancelled" if task["status"] == "stopping" else "completed" if code == 0 else "failed"
                task["exit_code"] = code
        finally:
            with self.lock:
                task["finished_at"] = now()
                if self.process is process:
                    self.process = None

    def stop(self):
        with self.lock:
            process = self.process
            if process is None or process.poll() is not None:
                return
            task = next(item for item in self.items.values() if item["status"] in ("running", "stopping"))
            if task["status"] == "stopping":
                return
            task["status"] = "stopping"

        def interrupt():
            try:
                if os.name == "posix":
                    # The apply launcher interprets a second interrupt as a full stop.
                    os.kill(process.pid, signal.SIGINT)
                    time.sleep(0.4)
                    if process.poll() is None:
                        os.kill(process.pid, signal.SIGINT)
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGTERM)
                else:
                    process.terminate()
            except ProcessLookupError:
                pass
        threading.Thread(target=interrupt, daemon=True).start()


def integer(value, low, high):
    if isinstance(value, bool):
        raise ValueError("Enter a valid number.")
    try:
        result = int(str(value))
    except (ValueError, TypeError):
        raise ValueError("Enter a valid number.") from None
    if not low <= result <= high:
        raise ValueError(f"Number must be between {low} and {high}.")
    return result


class Service:
    def __init__(self):
        self.token = secrets.token_urlsafe(32)
        self.files = {}
        self.lock = threading.RLock()
        self.tasks = Tasks()
        config.ensure_dirs()
        init_db(config.DB_PATH)

    def conn(self):
        return get_connection(config.DB_PATH)

    def artifact(self, path: Path):
        path = path.resolve()
        directories = (config.TAILORED_DIR, config.COVER_LETTER_DIR, config.LOG_DIR,
                       config.APP_DIR / "reviews", config.APP_DIR / "analysis", config.APP_DIR / "backups", config.APP_DIR / "exports")
        if (not path.is_file() or not path.is_relative_to(config.APP_DIR.resolve())
                or not any(path.is_relative_to(directory.resolve()) for directory in directories)):
            raise ValueError("Artifact is unavailable in the Workfolio output directories.")
        allowed = {path.name: path}
        if path.suffix == ".html":
            for name in ("resume.pdf", "analysis.json"):
                sibling = path.parent / name
                if sibling.is_file():
                    if sibling.resolve().is_relative_to(config.APP_DIR.resolve()):
                        allowed[name] = sibling.resolve()
        if path.name == "receipt.json":
            receipt = json.loads(path.read_text())
            for page in receipt.get("pages", []):
                name = page.get("screenshot", "")
                sibling = path.parent / name
                if name and Path(name).name == name and sibling.is_file() and sibling.resolve().is_relative_to(path.parent):
                    allowed[name] = sibling.resolve()
        # Reuse capabilities to keep polling from growing the registry.
        with self.lock:
            for key, group in self.files.items():
                if group == allowed:
                    return f"/files/{key}/{path.name}"
            key = secrets.token_urlsafe(24)
            self.files[key] = allowed
        return f"/files/{key}/{path.name}"

    def job(self, url):
        row = self.conn().execute("SELECT * FROM jobs WHERE url=?", (url,)).fetchone()
        if row is None:
            raise ValueError("No job found for that exact URL.")
        return dict(row)

    def get(self, path, query):
        conn = self.conn()
        if path == "/api/controls":
            return {"policy": policy(conn), "screening": screening_state(conn), "usage": spending_summary(conn)}
        if path == "/api/analytics":
            return analytics(conn)
        if path == "/api/data":
            files = []
            for directory in (config.APP_DIR / "backups", config.APP_DIR / "exports"):
                for file in sorted(directory.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)[:30]:
                    if file.is_file() and file.suffix in (".zip", ".csv", ".json"):
                        files.append({"name": file.name, "size": file.stat().st_size, "url": self.artifact(file), "backup": file.suffix == ".zip"})
            return {"files": files, "recoverable": recoverable(conn)}
        if path == "/api/overview":
            return {"usage": spending_summary(conn), "stats": get_stats(conn), "tracker": summary(conn),
                    "sites": [dict(row) for row in conn.execute("SELECT site,COUNT(*) AS count FROM jobs GROUP BY site ORDER BY count DESC")],
                    "recent": list_applications(conn)[:8]}
        if path == "/api/jobs":
            search = query.get("q", [""])[0]
            score = integer(query.get("score", [0])[0], 0, 10)
            page = integer(query.get("page", [1])[0], 1, 100000)
            where = "WHERE (COALESCE(title,'') LIKE ? OR COALESCE(site,'') LIKE ? OR COALESCE(location,'') LIKE ?) AND COALESCE(fit_score,0)>=?"
            params = [f"%{search}%"] * 3 + [score]
            total = conn.execute("SELECT COUNT(*) FROM jobs " + where, params).fetchone()[0]
            rows = conn.execute("SELECT * FROM jobs " + where + " ORDER BY fit_score DESC NULLS LAST, discovered_at DESC LIMIT 40 OFFSET ?",
                                params + [(page - 1) * 40]).fetchall()
            duplicate_index = DuplicateIndex(conn)
            next_steps = NextSteps(conn, duplicate_index)
            return {"jobs": [{**dict(row), "resume_approved": is_approved(dict(row)),
                              "next_action": next_steps.for_job(dict(row)),
                              "eligibility": eligibility(conn, dict(row)),
                              "duplicate_count": len(duplicate_index.matches(dict(row))),
                              "duplicate_blocked": duplicate_index.blocked(dict(row))} for row in rows],
                    "total": total, "page": page}
        if path == "/api/job":
            job = self.job(query.get("url", [""])[0])
            job["resume_approved"] = is_approved(job)
            job["next_action"] = NextSteps(conn).for_job(job)
            job["history"] = history(conn, job["url"])
            job["duplicates"] = DuplicateIndex(conn).matches(job)
            job["eligibility"] = eligibility(conn, job)
            job["artifacts"] = []
            for key, label in (("tailored_resume_path", "Tailored resume"), ("cover_letter_path", "Cover letter"),
                               ("application_evidence_path", "Submission receipt")):
                if job.get(key):
                    original = Path(job[key])
                    candidates = [original] if key == "application_evidence_path" else [original.with_suffix(".pdf"), original.with_suffix(".txt")]
                    for candidate in candidates:
                        try:
                            job["artifacts"].append({"label": label + " " + candidate.suffix, "url": self.artifact(candidate)})
                        except (ValueError, OSError):
                            pass
            receipt_path = job.get("application_evidence_path")
            if receipt_path:
                try:
                    receipt = json.loads(Path(receipt_path).read_text())
                    for page in receipt.get("pages", []):
                        name = page.get("screenshot", "")
                        if name and Path(name).name == name:
                            job["artifacts"].append({"label": "Confirmation screenshot", "url": self.artifact(Path(receipt_path).parent / name)})
                except (OSError, ValueError, TypeError):
                    pass
            return job
        if path == "/api/duplicates":
            return {"listings": DuplicateIndex(conn).listings(query.get("url", [None])[0])}
        if path == "/api/applications":
            return {"applications": list_applications(conn, stage=query.get("stage", [None])[0] or None,
                                                      due=query.get("due", [""])[0] == "true")}
        if path == "/api/reports":
            reports = []
            for report in sorted((config.APP_DIR / "analysis").glob("*/index.html"), key=lambda p: p.stat().st_mtime, reverse=True)[:30]:
                try:
                    data = json.loads((report.parent / "analysis.json").read_text())
                    reports.append({"created_at": data.get("created_at"), "target_role": data.get("target_role"),
                                    "findings": len(data.get("findings", [])), "report_url": self.artifact(report)})
                except (OSError, ValueError, TypeError):
                    continue
            return {"reports": reports}
        if path == "/api/tasks":
            tasks = self.tasks.snapshot()
            for task in tasks:
                if task["output"]:
                    destination = Path(task["output"])
                    output = destination / "index.html"
                    if output.is_file():
                        task["report_url"] = self.artifact(output)
                    elif destination.is_file():
                        task["download_url"] = self.artifact(destination)
                    elif task["action"] == "restore" and task["status"] == "completed":
                        task["restored_directory"] = str(destination)
                if task["action"] == "prompt" and task["status"] == "completed":
                    task["artifacts"] = [{"label": "Agent prompt", "url": self.artifact(path)}
                                         for path in config.LOG_DIR.glob("prompt_*.txt")
                                         if path.stat().st_mtime >= datetime.fromisoformat(task["started_at"]).timestamp()]
            return {"tasks": tasks}
        if path == "/api/settings":
            profile = config.load_profile() if config.PROFILE_PATH.exists() else {}
            env = self._env()
            try:
                search_config = config.load_search_config()
            except Exception:
                search_config = {}
            return {"search_config": search_config, "profile": mask_profile(profile),
                    "resume": config.RESUME_PATH.read_text() if config.RESUME_PATH.exists() else "",
                    "has_pdf": config.RESUME_PDF_PATH.exists(),
                    "searches": config.SEARCH_CONFIG_PATH.read_text() if config.SEARCH_CONFIG_PATH.exists()
                    else (config.CONFIG_DIR / "searches.example.yaml").read_text(),
                    "env": {key: {"configured": bool(env.get(key) or os.environ.get(key)),
                                  "value": "" if key in SECRET_KEYS else env.get(key, os.environ.get(key, ""))} for key in ENV_KEYS},
                    "runtime": {"python": sys.version.split()[0], "claude": bool(shutil.which("claude")),
                                "node": bool(shutil.which("npx")), "data_dir": str(config.APP_DIR)}}
        raise ValueError("Unknown API endpoint.")

    def _env(self):
        result = {}
        if config.ENV_PATH.exists():
            for line in config.ENV_PATH.read_text().splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    key, value = line.split("=", 1)
                    value = value.strip()
                    if value.startswith('"'):
                        try:
                            value = json.loads(value)
                        except ValueError:
                            value = value.strip('"')
                    else:
                        value = value.strip("'")
                    result[key.strip()] = value
        return result

    def post(self, path, body):
        if not isinstance(body, dict):
            raise ValueError("Expected a JSON object.")
        if path == "/api/stop":
            self.tasks.stop()
            return {"message": "Stop requested. Review interrupted application attempts before retrying."}
        if path == "/api/controls":
            with self.tasks.lock:
                if self.tasks.busy():
                    raise ValueError("Stop the active task before changing controls.")
                action = body.get("action")
                conn = self.conn()
                if action == "answer":
                    save_answer(conn, body.get("question"), body.get("answer"), body.get("job_url"))
                elif action == "approve_answers":
                    approve_answers(conn, body.get("version"))
                elif action == "policy":
                    save_policy(conn, body.get("policy"))
                elif action == "recover":
                    return {"message": f"Held {len(recover(conn))} interrupted attempt(s) for review. Nothing was resubmitted."}
                else:
                    raise ValueError("Unknown control action.")
                return {"message": "Controls updated."}
        if path == "/api/job-metadata":
            with self.tasks.lock:
                if self.tasks.busy():
                    raise ValueError("Finish the active task before editing job facts.")
                job = self.job(body.get("url", ""))
                if job["apply_status"] == "in_progress":
                    raise ValueError("This job still has an active application worker.")
                values = body.get("values")
                allowed = {"title", "company", "requisition_id", "country", "employment_type", "remote_type", "location",
                           "salary_min", "salary_max", "salary_currency", "salary_interval"}
                if not isinstance(values, dict) or not values or set(values) - allowed:
                    raise ValueError("Choose supported job facts.")
                changed = {}
                for key, value in values.items():
                    if key in ("salary_min", "salary_max"):
                        if value in (None, ""):
                            value = None
                        elif isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                            raise ValueError("Salary amounts must be non-negative finite numbers.")
                    elif not isinstance(value, str) or len(value) > 1000:
                        raise ValueError("Job facts must be text, up to 1000 characters per field.")
                    if key == "remote_type" and value not in ("", "remote", "hybrid", "onsite"):
                        raise ValueError("Choose a valid work arrangement.")
                    changed[key] = value
                combined = {**job, **changed}
                if combined.get("salary_min") is not None and combined.get("salary_max") is not None and combined["salary_min"] > combined["salary_max"]:
                    raise ValueError("The salary minimum cannot exceed its maximum.")
                conn = self.conn()
                with conn:
                    for key, value in changed.items():
                        conn.execute(f"UPDATE jobs SET {key}=? WHERE url=?", (value, job["url"]))
                    if not job["applied_at"]:
                        conn.execute("UPDATE jobs SET resume_approval_hash=NULL,resume_approved_at=NULL WHERE url=?", (job["url"],))
                return {"message": "Job facts saved. Review resume and eligibility approvals again before submitting."}
        if path == "/api/eligibility":
            with self.tasks.lock:
                if self.tasks.busy():
                    raise ValueError("Finish the active task before reviewing eligibility.")
                approve_eligibility(self.conn(), self.job(body.get("url", "")), body.get("reason"), body.get("version"))
                return {"message": "Missing eligibility information reviewed for this job version."}
        if path == "/api/restore-upload":
            with self.tasks.lock:
                if self.tasks.busy():
                    raise ValueError("Finish the active task before restoring a backup.")
                try:
                    data = base64.b64decode(body.get("archive", ""), validate=True)
                except (ValueError, TypeError):
                    raise ValueError("Invalid backup upload.") from None
                if not data.startswith(b"PK"):
                    raise ValueError("Upload a Workfolio ZIP backup.")
                path = config.APP_DIR / "backups" / f"uploaded-{secrets.token_hex(8)}.zip"
                atomic_write(path, data)
                return self._start_task({"action": "restore", "archive_url": self.artifact(path)})
        if path == "/api/settings":
            with self.tasks.lock:
                if self.tasks.busy():
                    raise ValueError("Stop the active task before editing setup.")
                return self._save_settings(body)
        if path == "/api/reset-failed":
            with self.tasks.lock:
                if self.tasks.busy():
                    raise ValueError("Finish the active task before resetting failures.")
                count = reset_failures(self.conn())
                return {"message": f"Reset {count} failed attempts. Uncertain submissions remain held for review."}
        if path == "/api/task":
            return self._start_task(body)
        if path == "/api/review":
            with self.tasks.lock:
                if self.tasks.busy():
                    raise ValueError("Finish the running task before reviewing or approving resume files.")
                job = self.job(body.get("url", ""))
                if body.get("approve"):
                    approve_resume(self.conn(), job, str(body.get("version", "")))
                    return {"message": "This resume version is approved."}
                report, version = generate_review(job)
                return {"report_url": self.artifact(report), "version": version, "url": job["url"]}
        if path == "/api/duplicates":
            with self.tasks.lock:
                if self.tasks.busy():
                    raise ValueError("Finish the running task before changing duplicate decisions.")
                if body.get("restore") is True:
                    restore_check(self.conn(), str(body.get("url", "")), str(body.get("other_url", "")))
                    return {"message": "Duplicate checks restored for these listings."}
                mark_separate(self.conn(), str(body.get("url", "")), str(body.get("other_url", "")), body.get("reason", ""))
                return {"message": "These likely matches are recorded as separate openings."}
        if path == "/api/tracker":
            update_application(self.conn(), str(body.get("url", "")), stage=body.get("stage") or None,
                               note=body.get("note") or None, follow_up=body.get("follow_up") or None,
                               clear_follow_up=body.get("clear_follow_up") is True)
            return {"message": "Application tracker updated."}
        if path == "/api/application":
            with self.tasks.lock:
                if self.tasks.busy():
                    raise ValueError("Finish the running task before changing submission records.")
                url = str(body.get("url", ""))
                conn = self.conn()
                action = body.get("action")
                if action == "retry":
                    retry_reviewed(conn, url)
                elif action == "mark_applied":
                    mark_manually(conn, url, "applied")
                elif action == "mark_failed":
                    mark_manually(conn, url, "failed", body.get("reason"))
                else:
                    raise ValueError("Unknown application action.")
                return {"message": "Application record updated."}
        raise ValueError("Unknown API endpoint.")

    def _save_settings(self, body):
        kind = body.get("kind")
        if kind == "profile":
            value = body.get("profile")
            if not isinstance(value, dict):
                raise ValueError("Profile must be a JSON object.")
            for key in ("personal", "work_authorization", "experience", "skills_boundary", "resume_facts", "compensation", "availability", "eeo_voluntary"):
                if key in value and not isinstance(value[key], dict):
                    raise ValueError(f"{key} must be an object.")
            previous = config.load_profile() if config.PROFILE_PATH.exists() else {}
            value = restore_secrets(value, previous)
            atomic_write(config.PROFILE_PATH, json.dumps(value, indent=2, ensure_ascii=False).encode())
        elif kind == "resume":
            text = body.get("text", "")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Add your resume text first.")
            pdf = None
            if body.get("pdf"):
                try:
                    pdf = base64.b64decode(body["pdf"], validate=True)
                except (ValueError, TypeError):
                    raise ValueError("Invalid PDF upload.") from None
                if not pdf.startswith(b"%PDF-"):
                    raise ValueError("Upload a PDF file.")
            atomic_write(config.RESUME_PATH, text.encode())
            if pdf is not None:
                atomic_write(config.RESUME_PDF_PATH, pdf)
        elif kind in ("searches", "searches_simple"):
            import yaml
            if kind == "searches_simple":
                queries = body.get("queries")
                locations = body.get("locations")
                if (not isinstance(queries, list) or not isinstance(locations, list) or not queries or not locations
                        or any(not isinstance(value, str) or not value.strip() for value in queries + locations)):
                    raise ValueError("Add at least one target role and one location.")
                value = config.load_search_config() or {}
                previous_queries = {item["query"]: item for item in value.get("queries", []) if isinstance(item, dict) and "query" in item}
                previous_locations = {item["location"]: item for item in value.get("locations", []) if isinstance(item, dict) and "location" in item}
                value["queries"] = [previous_queries.get(query, {"query": query, "tier": 1}) for query in queries]
                value["locations"] = [previous_locations.get(location, {"location": location, "remote": location.casefold() == "remote"}) for location in locations]
                text = yaml.safe_dump(value, sort_keys=False, allow_unicode=True)
            else:
                text = body.get("text", "")
            try:
                value = yaml.safe_load(text)
            except yaml.YAMLError:
                raise ValueError("Search configuration contains invalid YAML.") from None
            if not isinstance(value, dict) or not isinstance(value.get("queries"), list) or not isinstance(value.get("locations"), list):
                raise ValueError("Search configuration needs queries and locations lists.")
            if any(not isinstance(item, dict) or not isinstance(item.get("query"), str) for item in value["queries"]):
                raise ValueError("Each search query needs a query string.")
            atomic_write(config.SEARCH_CONFIG_PATH, text.encode())
        elif kind == "env":
            values = body.get("values")
            if not isinstance(values, dict) or any(key not in ENV_KEYS for key in values):
                raise ValueError("Unsupported runtime setting.")
            existing = self._env()
            changed = {}
            for key, value in values.items():
                if not isinstance(value, str) or any(char in value for char in ("\n", "\r", "\x00")):
                    raise ValueError("Runtime settings must be single-line text.")
                if key in SECRET_KEYS and not value:
                    continue
                changed[key] = value
            existing.update(changed)
            atomic_write(config.ENV_PATH, ("\n".join(f"{key}={json.dumps(value)}" for key, value in existing.items()) + "\n").encode())
            os.environ.update(changed)
        else:
            raise ValueError("Unknown settings section.")
        return {"message": "Settings saved."}

    def _start_task(self, body):
        action = body.get("action")
        output = None
        if action == "pipeline":
            stages = body.get("stages", ["all"])
            if not isinstance(stages, list) or not stages or any(stage not in ("all", "discover", "enrich", "score", "tailor", "cover", "pdf") for stage in stages):
                raise ValueError("Choose valid pipeline stages.")
            validation = body.get("validation", "normal")
            if validation not in ("strict", "normal", "lenient"):
                raise ValueError("Choose a valid validation mode.")
            args = ["run", *stages, "--workers", str(integer(body.get("workers", 1), 1, 8)),
                    "--min-score", str(integer(body.get("min_score", 7), 1, 10)), "--validation", validation]
            if body.get("stream") is True:
                args.append("--stream")
            if body.get("dry_run") is True:
                args.append("--dry-run")
        elif action in ("apply", "prompt"):
            dry_run = body.get("dry_run", True) is not False
            if action == "apply" and not dry_run and body.get("confirm_submission") is not True:
                raise ValueError("Enable real submissions explicitly before starting.")
            model = body.get("model", "haiku")
            if model not in ("haiku", "sonnet", "opus"):
                raise ValueError("Choose a supported Claude model.")
            args = ["apply", "--workers", str(integer(body.get("workers", 1), 1, 4)),
                    "--min-score", str(integer(body.get("min_score", 7), 1, 10)), "--model", model]
            if body.get("url"):
                self.job(str(body["url"]))
                args += ["--url", str(body["url"])]
            if action == "prompt":
                if not body.get("url"):
                    raise ValueError("Select a job to generate its application prompt.")
                args.append("--gen")
            else:
                args += ["--limit", str(integer(body.get("limit", 1), 1, 100))]
                if dry_run:
                    args.append("--dry-run")
                if body.get("headless") is True:
                    args.append("--headless")
                if body.get("continuous") is True:
                    args.append("--continuous")
        elif action == "analyze":
            output = config.APP_DIR / "analysis" / secrets.token_hex(12)
            args = ["analyze", "--no-open", "--output", str(output)]
            if body.get("target_role"):
                args += ["--target-role", str(body["target_role"])]
            if body.get("ai") is True:
                args.append("--ai")
        elif action == "import_job":
            url = body.get("url", "")
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("Enter a public HTTP(S) job URL.")
            args = ["import-job", url, "--min-score", str(integer(body.get("min_score", 7), 1, 10))]
            if body.get("prepare") is True:
                args.append("--prepare")
            for key in ("title", "company"):
                if body.get(key):
                    args += ["--" + key, str(body[key])]
        elif action == "backup":
            output = config.APP_DIR / "backups" / f"backup-{secrets.token_hex(8)}.zip"
            args = ["backup", str(output)]
            if body.get("include_secrets") is True:
                args.append("--include-secrets")
        elif action == "export":
            format = body.get("format", "csv")
            if format not in ("csv", "json"):
                raise ValueError("Choose csv or json.")
            output = config.APP_DIR / "exports" / f"applications-{secrets.token_hex(8)}.{format}"
            args = ["export", str(output), "--format", format]
        elif action == "restore":
            parts = str(body.get("archive_url", "")).split("/")
            path = self.files.get(parts[2], {}).get(parts[3]) if len(parts) == 4 and parts[1] == "files" else None
            if not path or path.suffix != ".zip" or not path.is_relative_to((config.APP_DIR / "backups").resolve()):
                raise ValueError("Select a registered backup archive.")
            output = config.APP_DIR / "restored" / secrets.token_hex(8)
            args = ["restore", str(path), "--destination", str(output)]
        elif action == "doctor":
            args = ["doctor"]
        else:
            raise ValueError("Unknown task action.")
        return {"id": self.tasks.start(action, args, output), "message": "Task started. Open Activity for live output."}


class Handler(BaseHTTPRequestHandler):
    server_version = "Workfolio"

    @property
    def service(self):
        return self.server.service

    def log_message(self, *args):
        # Avoid logging personal job URLs or artifact capabilities.
        pass

    def send(self, status, data, content_type="application/json", sandbox=False):
        if content_type == "application/json":
            data = json.dumps(data, ensure_ascii=False).encode()
        elif isinstance(data, str):
            data = data.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type + ("; charset=utf-8" if content_type.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "sandbox allow-same-origin allow-popups allow-downloads; default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:" if sandbox else "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-src 'self'; object-src 'self'; base-uri 'none'; frame-ancestors 'self'")
        self.end_headers()
        self.wfile.write(data)

    def allowed_host(self):
        port = self.server.server_address[1]
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def do_GET(self):
        if not self.allowed_host():
            return self.send(403, {"error": "Invalid host."})
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/":
                html = (ASSETS / "index.html").read_text().replace("__TOKEN__", self.service.token)
                return self.send(200, html, "text/html")
            assets = {"/style.css": ASSETS / "style.css"}
            assets.update({"/" + file.relative_to(ASSETS).as_posix(): file for file in ASSETS.glob("*.js")})
            assets.update({"/" + file.relative_to(ASSETS).as_posix(): file for file in (ASSETS / "screens").glob("*.js")})
            if parsed.path in assets:
                return self.send(200, assets[parsed.path].read_bytes(),
                                 "text/javascript" if parsed.path.endswith(".js") else "text/css")
            if parsed.path.startswith("/files/"):
                parts = parsed.path.split("/")
                if len(parts) != 4:
                    raise ValueError("Artifact unavailable.")
                path = self.service.files.get(parts[2], {}).get(parts[3])
                if not path or not path.is_file():
                    raise ValueError("Artifact unavailable.")
                return self.send(200, path.read_bytes(), mimetypes.guess_type(path.name)[0] or "application/octet-stream", sandbox=path.suffix == ".html")
            if parsed.path.startswith("/api/"):
                if not secrets.compare_digest(self.headers.get("X-Workfolio-Token", ""), self.service.token):
                    return self.send(403, {"error": "Reload the interface to reconnect."})
                return self.send(200, self.service.get(parsed.path, parse_qs(parsed.query)))
            return self.send(404, {"error": "Not found."})
        except (ValueError, OSError, TypeError) as exc:
            self.send(400, {"error": str(exc) if isinstance(exc, ValueError) else "Unable to read local data. Check setup and file permissions."})

    def do_POST(self):
        if not self.allowed_host() or not secrets.compare_digest(self.headers.get("X-Workfolio-Token", ""), self.service.token):
            return self.send(403, {"error": "Invalid request. Reload the interface."})
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://{self.headers['Host']}",):
            return self.send(403, {"error": "Invalid request origin."})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 1 or size > 12_000_000:
                return self.send(413, {"error": "Request too large or empty."})
            if self.headers.get_content_type() != "application/json":
                raise ValueError("Use a JSON request.")
            body = json.loads(self.rfile.read(size))
            self.send(200, self.service.post(urlparse(self.path).path, body))
        except (ValueError, OSError, TypeError, ImportError) as exc:
            self.send(400, {"error": str(exc) if isinstance(exc, ValueError) else "Unable to complete the action. Check installed dependencies and setup."})


def serve(port=8765, open_browser=True):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.service = Service()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"Workfolio web interface: {url}", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.service.tasks.close()
        server.server_close()
