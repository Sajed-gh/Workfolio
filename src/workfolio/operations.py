"""Recovery, outcome analytics, portable backups, and spreadsheet-safe exports."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import socket
import sqlite3
import stat
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from workfolio import config
from workfolio.controls import utcnow
from workfolio.budget import summarize_costs
from workfolio.application_state import hold_interrupted
from workfolio.tracker import history, list_applications


def recoverable(conn, older_minutes=60):
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=older_minutes)
    records = []
    for row in conn.execute("SELECT * FROM jobs WHERE apply_status='in_progress' AND applied_at IS NULL"):
        job = dict(row)
        if job.get("apply_host") not in (None, "", socket.gethostname()):
            continue
        pid = job.get("apply_pid")
        if pid:
            try:
                os.kill(pid, 0)
                continue
            except PermissionError:
                continue
            except ProcessLookupError:
                pass
        else:
            timestamp = job.get("heartbeat_at") or job.get("last_attempted_at")
            try:
                moment = datetime.fromisoformat(timestamp)
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=timezone.utc)
                if moment > cutoff:
                    continue
            except (TypeError, ValueError):
                continue
        records.append(job)
    return records


def recover(conn):
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = recoverable(conn)
        for job in rows:
            hold_interrupted(conn, job["url"])
    return rows


def analytics(conn):
    groups = {}
    jobs = list_applications(conn)
    for job in jobs:
        source = job.get("site") or "Unknown"
        group = groups.setdefault(source, {"source": source, "submitted": 0, "verified": 0, "interviews": 0, "offers": 0,
                                           "rejected": 0, "needs_review": 0, "application_spend_usd": 0})
        group["needs_review"] += job["apply_status"] == "needs_review"
        if not job["applied_at"]:
            continue
        group["submitted"] += 1
        group["verified"] += job.get("verification_confidence") == "verified"
        events = history(conn, job["url"])
        stages = {job["outcome_stage"]} | {event["content"].split(" -> ")[-1] for event in events if event["kind"] == "stage"}
        group["interviews"] += bool(stages & {"interview", "offer"})
        group["offers"] += "offer" in stages
        group["rejected"] += job["outcome_stage"] == "rejected"
    spend = conn.execute("SELECT s.*,j.site,j.url AS linked_job_url FROM spending s LEFT JOIN jobs j ON j.url=s.job_url").fetchall()
    unattributed = 0
    for row in spend:
        source = row["site"] or "Unknown"
        if row["scope"] in ("application", "preview") and row["linked_job_url"] and source in groups:
            groups[source]["application_spend_usd"] += row["cost"]
        else:
            unattributed += row["cost"]
    for group in groups.values():
        group["interview_rate"] = round(group["interviews"] / group["submitted"], 4) if group["submitted"] else 0
        group["cost_per_verified"] = round(group["application_spend_usd"] / group["verified"], 4) if group["verified"] else None
        group["application_spend_usd"] = round(group["application_spend_usd"], 4)
    costs = summarize_costs(spend)
    return {"sources": sorted(groups.values(), key=lambda value: (-value["submitted"], value["source"])),
            "total_spend_usd": costs["spend_usd"], "costs": costs,
            "unattributed_spend_usd": round(unattributed, 4), "has_estimates": costs["has_estimates"]}


def export_applications(conn, path: Path, format="csv"):
    if format not in ("csv", "json"):
        raise ValueError("Choose csv or json.")
    rows = []
    for job in list_applications(conn):
        rows.append({key: job.get(key) for key in ("url", "title", "company", "site", "location", "outcome_stage", "apply_status", "applied_at", "follow_up_date", "verification_confidence")}
                    | {"notes": "\n".join(event["content"] for event in history(conn, job["url"]) if event["kind"] == "note")})
    path.parent.mkdir(parents=True, exist_ok=True)
    if format == "json":
        data = json.dumps(rows, indent=2, ensure_ascii=False)
    else:
        stream = io.StringIO(newline="")
        fields = list(rows[0]) if rows else ["url", "title", "company", "site", "outcome_stage", "apply_status", "notes"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            safe = {key: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")) else value
                    for key, value in row.items()}
            writer.writerow(safe)
        data = stream.getvalue()
    path.write_text(data, encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def _without_secrets(value):
    if isinstance(value, dict):
        return {key: _without_secrets(item) for key, item in value.items()
                if not any(word in key.casefold() for word in ("password", "secret", "token", "api_key"))}
    if isinstance(value, list):
        return [_without_secrets(item) for item in value]
    return value


def backup(conn, path: Path, include_secrets=False):
    if conn.execute("SELECT 1 FROM jobs WHERE apply_status='in_progress' LIMIT 1").fetchone():
        raise ValueError("Stop active work and recover stale attempts before making a backup.")
    if path.exists():
        raise ValueError("Choose a new backup filename; existing archives are not overwritten.")
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest = {"version": 1, "created_at": utcnow(), "source_root": str(config.APP_DIR.resolve()),
                "includes_secrets": include_secrets, "files": {}}
    with tempfile.TemporaryDirectory() as temporary:
        database = Path(temporary) / "workfolio.db"
        target = sqlite3.connect(database)
        try:
            conn.backup(target)
        finally:
            target.close()
        with open(path, "xb") as handle:
            os.chmod(path, 0o600)
            with zipfile.ZipFile(handle, "w", zipfile.ZIP_DEFLATED) as archive:
                def write(name, data):
                    archive.writestr(name, data)
                    manifest["files"][name] = hashlib.sha256(data).hexdigest()
                write("workfolio.db", database.read_bytes())
                for source, name in ((config.PROFILE_PATH, "profile.json"), (config.RESUME_PATH, "resume.txt"),
                                     (config.RESUME_PDF_PATH, "resume.pdf"), (config.SEARCH_CONFIG_PATH, "searches.yaml")):
                    if source.is_file():
                        data = source.read_bytes()
                        if name == "profile.json" and not include_secrets:
                            data = json.dumps(_without_secrets(json.loads(data)), indent=2).encode()
                        write(name, data)
                if include_secrets:
                    from workfolio.local_settings import KEY_FILE, SETTINGS_FILE, migrate_settings
                    migrate_settings(config.ENV_PATH)
                    for name in (SETTINGS_FILE, KEY_FILE):
                        source = config.APP_DIR / name
                        if source.is_file():
                            write(name, source.read_bytes())
                for directory in (config.TAILORED_DIR, config.COVER_LETTER_DIR, config.APP_DIR / "reviews", config.APP_DIR / "analysis", config.LOG_DIR / "applications"):
                    if not directory.exists():
                        continue
                    for source in directory.rglob("*"):
                        if source.is_file() and not source.is_symlink() and source.resolve().is_relative_to(config.APP_DIR.resolve()):
                            write(source.relative_to(config.APP_DIR).as_posix(), source.read_bytes())
                archive.writestr("manifest.json", json.dumps(manifest, indent=2))
    return path


def restore(archive_path: Path, destination: Path):
    archive_path = archive_path.expanduser().resolve()
    destination = destination.expanduser().resolve()
    if destination.exists():
        raise ValueError("Restore into a new directory; existing data is never overwritten.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path) as archive:
        items = archive.infolist()
        if len(items) > 50000 or sum(item.file_size for item in items) > 1_000_000_000:
            raise ValueError("Backup exceeds restore limits.")
        names = [item.filename for item in items]
        if len(names) != len(set(names)) or "manifest.json" not in names:
            raise ValueError("Invalid backup manifest or duplicate entries.")
        manifest = json.loads(archive.read("manifest.json"))
        if manifest.get("version") != 1 or not isinstance(manifest.get("files"), dict):
            raise ValueError("Unsupported backup format.")
        database_name = "workfolio.db" if "workfolio.db" in manifest["files"] else "applypilot.db"
        if set(names) != set(manifest["files"]) | {"manifest.json"} or database_name not in manifest["files"]:
            raise ValueError("Backup contents do not match the manifest.")
        for item in items:
            parts = Path(item.filename).parts
            if (not parts or Path(item.filename).is_absolute() or ".." in parts or "\\" in item.filename
                    or stat.S_ISLNK(item.external_attr >> 16)):
                raise ValueError("Unsafe archive path.")
        with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
            root = Path(temporary)
            for name, digest in manifest["files"].items():
                data = archive.read(name)
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError("Backup checksum failed.")
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                os.chmod(path, 0o600)
            if database_name != "workfolio.db":
                (root / database_name).rename(root / "workfolio.db")
            db = sqlite3.connect(root / "workfolio.db")
            try:
                if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("Backup database is invalid.")
                old = manifest.get("source_root", "")
                if not isinstance(old, str) or not Path(old).is_absolute():
                    raise ValueError("Invalid backup source directory.")
                for key in ("tailored_resume_path", "cover_letter_path", "application_evidence_path"):
                    for url, value in db.execute(f"SELECT url,{key} FROM jobs WHERE {key} IS NOT NULL").fetchall():
                        original = Path(value)
                        rewritten = str(destination / original.relative_to(old)) if original.is_relative_to(old) else None
                        db.execute(f"UPDATE jobs SET {key}=? WHERE url=?", (rewritten, url))
                db.execute("UPDATE jobs SET resume_approval_hash=NULL,resume_approved_at=NULL,apply_pid=NULL,apply_host=NULL,apply_run_id=NULL")
                db.execute("UPDATE jobs SET apply_status='needs_review',agent_id=NULL,apply_error='Restored interrupted attempt; verify before retrying' WHERE apply_status='in_progress'")
                db.commit()
            finally:
                db.close()
            # Move only after every entry, checksum, and database change has been validated.
            shutil.move(str(root), str(destination))
    return destination
