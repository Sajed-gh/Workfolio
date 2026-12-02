"""One browser-agent attempt, with bounded process lifetime and evidence capture."""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from workfolio import config
from workfolio.apply import prompt as prompt_mod
from workfolio.apply.agent_protocol import AgentOutput, claude_command, make_mcp_config
from workfolio.apply.dashboard import add_event, get_state, update_state
from workfolio.apply.verification import result_code, verified_receipt
from workfolio.budget import LimitReached, estimate_reservation, release, reserve, settle, uncertain
from workfolio.controls import capture_questions, eligibility, screening_state
from workfolio.duplicates import DuplicateIndex

logger = logging.getLogger(__name__)


@dataclass
class AgentRunner:
    connection: Callable
    reset_directory: Callable
    baseline: Callable
    evidence: Callable
    kill_process: Callable
    processes: dict
    process_lock: object

    def run_job(self, job, port, worker_id=0, model="sonnet", dry_run=False):
        self._started = False
        self.output = AgentOutput()
        try:
            return self._execute(job, port, worker_id, model, dry_run)
        except Exception:
            if self._started:
                raise
            logger.exception("Agent setup failed before process start")
            return "failed:agent_setup", 0
        finally:
            identifier = job.get("budget_reservation_id")
            if identifier:
                try:
                    conn = self.connection()
                    if self.output.reported_cost is not None:
                        settle(conn, identifier, self.output.reported_cost)
                    elif not self._started:
                        release(conn, identifier, "Agent process was never started")
                    elif self.output.has_result:
                        estimate_reservation(conn, identifier)
                    else:
                        uncertain(conn, identifier, "Agent stopped without a final cost report")
                except Exception:
                    logger.exception("Could not finalize budget; the reservation remains held")

    def _execute(self, job: dict, port: int, worker_id: int = 0,
                model: str = "sonnet", dry_run: bool = False) -> tuple[str, int]:
        """Spawn a Claude Code session for one job application.

        Returns:
            Tuple of (status_string, duration_ms). Status is one of:
            'applied', 'expired', 'captcha', 'login_issue',
            'dry_run', 'failed:reason', or 'skipped'.
        """
        from workfolio.review import is_approved
        if not is_approved(job):
            return "failed:resume_review_required", 0
        duplicate_index = DuplicateIndex(self.connection())
        if duplicate_index.blocked(duplicate_index.jobs.get(job["url"], job)):
            add_event(f"[W{worker_id}] Duplicate application blocked; inspect matching listings")
            return "skipped", 0

        conn = self.connection()
        current_row = conn.execute("SELECT * FROM jobs WHERE url=?", (job["url"],)).fetchone()
        if eligibility(conn, dict(current_row) if current_row else job)["status"] != "eligible":
            return "skipped", 0
        if not dry_run and not screening_state(conn)["approved"]:
            return "screening_review", 0
        if not job.get("budget_reservation_id"):
            try:
                job["budget_reservation_id"] = reserve(conn, "preview" if dry_run else "application", job["url"])
            except LimitReached:
                return "budget_limit", 0

        # Read tailored resume text
        resume_path = job.get("tailored_resume_path")
        txt_path = Path(resume_path).with_suffix(".txt") if resume_path else None
        resume_text = ""
        if txt_path and txt_path.exists():
            resume_text = txt_path.read_text(encoding="utf-8")

        # Build the prompt
        agent_prompt = prompt_mod.build_prompt(
            job=job,
            tailored_resume=resume_text,
            dry_run=dry_run,
        )

        # Write per-worker MCP config
        mcp_config_path = config.APP_DIR / f".mcp-apply-{worker_id}.json"
        mcp_config_path.write_text(json.dumps(make_mcp_config(port)), encoding="utf-8")

        cmd = claude_command(model, mcp_config_path, dry_run)

        env = os.environ.copy()
        env.pop("CLAUDECODE", None)
        env.pop("CLAUDE_CODE_ENTRYPOINT", None)

        worker_dir = self.reset_directory(worker_id)

        update_state(worker_id, status="applying", job_title=job["title"],
                     company=job.get("site", ""), score=job.get("fit_score", 0),
                     start_time=time.time(), actions=0, last_action="starting")
        add_event(f"[W{worker_id}] Starting: {job['title'][:40]} @ {job.get('site', '')}")

        worker_log = config.LOG_DIR / f"worker-{worker_id}.log"
        ts_header = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_header = (
            f"\n{'=' * 60}\n"
            f"[{ts_header}] {job['title']} @ {job.get('site', '')}\n"
            f"URL: {job.get('application_url') or job['url']}\n"
            f"Score: {job.get('fit_score', 'N/A')}/10\n"
            f"{'=' * 60}\n"
        )

        start = time.time()
        proc = None
        timeout_timer = None
        lease_stop = threading.Event()
        baseline = None if dry_run else self.baseline(port)

        def record_evidence(allow_applied: bool = False) -> str:
            try:
                receipt = self.evidence(
                    port, job, config.LOG_DIR / "applications" / uuid.uuid4().hex, baseline,
                )
                verified = allow_applied and verified_receipt(receipt, job)
                conn = self.connection()
                conn.execute(
                    "UPDATE jobs SET application_evidence_path=?, verification_confidence=? WHERE url=?",
                    (str(receipt), "verified" if verified else "unverified", job["url"]),
                )
                conn.commit()
                return "applied" if verified else "needs_review"
            except Exception:
                logger.exception("Could not save application evidence for %s", job["url"])
                return "needs_review"

        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                cwd=str(worker_dir),
            )
            self._started = True
            with self.process_lock:
                self.processes[worker_id] = proc

            # Bound the streaming read too: waiting only after stdout closes cannot time it out.
            agent_proc = proc
            timeout_timer = threading.Timer(config.DEFAULTS["apply_timeout"], lambda: self.kill_process(agent_proc.pid))
            timeout_timer.daemon = True
            timeout_timer.start()

            def heartbeat():
                while not lease_stop.wait(20):
                    try:
                        connection = self.connection()
                        connection.execute("UPDATE jobs SET heartbeat_at=? WHERE url=? AND apply_run_id=? AND apply_status='in_progress'",
                                           (datetime.now(timezone.utc).isoformat(), job["url"], job.get("apply_run_id")))
                        connection.commit()
                    except Exception:
                        logger.exception("Could not update application heartbeat")
            threading.Thread(target=heartbeat, daemon=True).start()

            proc.stdin.write(agent_prompt)
            proc.stdin.close()

            with open(worker_log, "a", encoding="utf-8") as log_file:
                log_file.write(log_header)
                for line in proc.stdout:
                    for event in self.output.feed(line):
                        log_file.write(("  >> " if event.kind == "tool" else "") + event.text + "\n")
                        if event.kind == "tool":
                            state = get_state(worker_id)
                            update_state(worker_id, actions=(state.actions if state else 0) + 1,
                                         last_action=event.text[:35])

            proc.wait(timeout=300)
            returncode = proc.returncode
            proc = None

            if returncode and returncode < 0:
                return "dry_run" if dry_run else record_evidence(), int((time.time() - start) * 1000)

            output = self.output.text
            elapsed = int(time.time() - start)
            duration_ms = int((time.time() - start) * 1000)

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            site_slug = re.sub(r"[^A-Za-z0-9_-]", "_", str(job.get("site") or "unknown")[:20])
            job_log = config.LOG_DIR / f"claude_{ts}_w{worker_id}_{site_slug}.txt"
            job_log.write_text(output, encoding="utf-8")

            if self.output.stats:
                cost = self.output.reported_cost or 0
                ws = get_state(worker_id)
                prev_cost = ws.total_cost if ws else 0.0
                update_state(worker_id, total_cost=prev_cost + cost)

            def _clean_reason(s: str) -> str:
                return re.sub(r'[*`"]+$', '', s).strip()

            capture_questions(self.connection(), job["url"], output)
            code = result_code(self.output.terminal_output)
            if code == "SCREENING_REVIEW":
                return "screening_review", duration_ms
            if dry_run and code in ("DRY_RUN", "APPLIED"):
                add_event(f"[W{worker_id}] DRY RUN ({elapsed}s): {job['title'][:30]}")
                update_state(worker_id, status="dry_run", last_action="preview finished; not submitted")
                return "dry_run", duration_ms

            if not dry_run and (code in ("APPLIED", "NEEDS_REVIEW") or code is None):
                status = record_evidence(allow_applied=code == "APPLIED" and returncode == 0 and not self.output.agent_error)
                add_event(f"[W{worker_id}] {status.upper()} ({elapsed}s): {job['title'][:30]}")
                update_state(worker_id, status=status, last_action=status)
                return status, duration_ms

            for result_status in ("EXPIRED", "CAPTCHA", "LOGIN_ISSUE"):
                if code == result_status:
                    add_event(f"[W{worker_id}] {result_status} ({elapsed}s): {job['title'][:30]}")
                    update_state(worker_id, status=result_status.lower(), last_action=result_status)
                    return result_status.lower(), duration_ms

            if code and code.startswith("FAILED:"):
                reason = _clean_reason(code.split(":", 1)[1])
                if reason in {"captcha", "expired", "login_issue"}:
                    add_event(f"[W{worker_id}] {reason.upper()} ({elapsed}s): {job['title'][:30]}")
                    update_state(worker_id, status=reason, last_action=f"{reason.upper()} ({elapsed}s)")
                    return reason, duration_ms
                add_event(f"[W{worker_id}] FAILED ({elapsed}s): {reason[:30]}")
                update_state(worker_id, status="failed", last_action=f"FAILED: {reason[:25]}")
                return f"failed:{reason}", duration_ms

            add_event(f"[W{worker_id}] NO RESULT ({elapsed}s)")
            update_state(worker_id, status="failed", last_action=f"no result ({elapsed}s)")
            return "failed:no_result_line", duration_ms

        except KeyboardInterrupt:
            if proc is not None:
                self.kill_process(proc.pid)
            return "dry_run" if dry_run else record_evidence(), int((time.time() - start) * 1000)
        except subprocess.TimeoutExpired:
            duration_ms = int((time.time() - start) * 1000)
            elapsed = int(time.time() - start)
            add_event(f"[W{worker_id}] TIMEOUT ({elapsed}s)")
            update_state(worker_id, status="failed", last_action=f"TIMEOUT ({elapsed}s)")
            return "failed:timeout" if dry_run else record_evidence(), duration_ms
        except Exception as e:
            duration_ms = int((time.time() - start) * 1000)
            if not self._started:
                logger.exception("Could not start the agent process")
                return "failed:agent_start", duration_ms
            add_event(f"[W{worker_id}] ERROR: {str(e)[:40]}")
            update_state(worker_id, status="failed", last_action=f"ERROR: {str(e)[:25]}")
            return f"failed:{str(e)[:100]}" if dry_run else record_evidence(), duration_ms
        finally:
            lease_stop.set()
            if timeout_timer is not None:
                timeout_timer.cancel()
            with self.process_lock:
                self.processes.pop(worker_id, None)
            if proc is not None and proc.poll() is None:
                self.kill_process(proc.pid)

