"""Explainable duplicate checks shared by the queue, CLI, and local interface."""

from __future__ import annotations

import math
import re
import sqlite3
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING = {"gclid", "fbclid", "msclkid", "gh_src", "lever-source", "lever-origin", "trk", "trackingid", "refid", "source"}
PROTECTED = {"applied", "in_progress", "needs_review"}
COLUMNS = "url,title,company,requisition_id,application_url,site,strategy,location,apply_status,applied_at"


def normalize(value) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return " ".join(re.sub(r"[^\w+#]+", " ", text).split())


def employer(job: dict) -> str:
    value = job.get("company")
    if not value and job.get("strategy") == "workday_api":
        value = job.get("site")
    value = normalize(str(value or "").replace("&", " and "))
    value = re.sub(r"(?:\s+(?:incorporated|inc|llc|ltd|limited|corporation|corp|plc))+$", "", value)
    return "" if value in {"", "unknown", "nan", "none", "confidential", "corporate", "company"} else value


def role(job: dict) -> str:
    text = normalize(job.get("title"))
    return re.sub(r"\b(?:sr|jr)\b", lambda match: {"sr": "senior", "jr": "junior"}[match[0]], text)


def canonical_url(value) -> str:
    try:
        url = urlsplit(str(value or "").strip())
        if url.scheme.lower() not in ("http", "https") or not url.hostname:
            return ""
        host = url.hostname.lower().removeprefix("www.")
        port = url.port
        if port and (url.scheme.lower(), port) not in (("http", 80), ("https", 443)):
            host += f":{port}"
        params = sorted((key, value) for key, value in parse_qsl(url.query, keep_blank_values=True)
                        if not key.lower().startswith("utm_") and key.lower() not in TRACKING)
        # Keep meaningful query IDs and SPA fragments; strip only known tracking parameters.
        return urlunsplit(("https", host, url.path.rstrip("/"), urlencode(params), url.fragment))
    except (ValueError, TypeError):
        return ""


def posting_ids(job: dict) -> set[tuple[str, str]]:
    identities = set()
    for value in (job.get("url"), job.get("application_url")):
        canonical = canonical_url(value)
        if not canonical:
            continue
        url = urlsplit(canonical)
        host, path = url.hostname, url.path
        query = dict(parse_qsl(url.query))
        if host == "indeed.com" or host.endswith(".indeed.com"):
            identity = query.get("jk") or query.get("vjk")
            if identity:
                identities.add(("indeed", identity))
        if host == "linkedin.com" or host.endswith(".linkedin.com"):
            match = re.search(r"/jobs/view/(?:[^/]*-)?(\d+)(?:/|$)", path)
            if match:
                identities.add(("linkedin", match[1]))
        if host.endswith(".myworkdayjobs.com"):
            match = re.search(r"[_/]((?:JR|REQ|R)[-_]?\d[\w-]*)(?:/apply)?$", path, re.I)
            if match:
                identities.add(("workday:" + host.split('.')[0], normalize(match[1]).replace(" ", "")))
        if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
            match = re.search(r"^/([^/]+)/jobs/(\d+)", path)
            if match:
                identities.add(("greenhouse:" + match[1].casefold(), match[2]))
        if host in ("jobs.lever.co", "jobs.eu.lever.co"):
            match = re.search(r"^/([^/]+)/([a-f0-9-]{30,})(?:/|$)", path, re.I)
            if match:
                identities.add(("lever:" + host + ":" + match[1].casefold(), match[2].casefold()))
    return identities


def urls(job: dict) -> set[str]:
    result = set()
    for value in (job.get("url"), job.get("application_url")):
        canonical = canonical_url(value)
        if canonical:
            url = urlsplit(canonical)
            # Shared career home pages and generic form links are not posting identities.
            identifiers = {"jobid", "job_id", "id", "jid", "jk", "vjk", "gh_jid", "requisitionid", "reqid", "requisition_id", "job"}
            has_job_id = any(key.casefold() in identifiers and value for key, value in parse_qsl(url.query))
            if (has_job_id or url.fragment
                    or url.path.casefold() not in ("", "/jobs", "/careers", "/apply", "/job", "/search", "/application")):
                result.add(canonical)
    return result


def match_jobs(left: dict, right: dict) -> tuple[str, str] | None:
    if urls(left) & urls(right):
        return "confirmed", "Same job URL after removing tracking parameters"
    left_ids, right_ids = posting_ids(left), posting_ids(right)
    if left_ids & right_ids:
        return "confirmed", "Same posting identifier on the same job platform"
    company = employer(left)
    if not company or company != employer(right):
        return None
    left_req = normalize(left.get("requisition_id")).replace(" ", "")
    right_req = normalize(right.get("requisition_id")).replace(" ", "")
    if left_req and right_req:
        if left_req == right_req:
            return "confirmed", "Same employer and requisition identifier"
        return None
    # Distinct IDs on the same platform represent different openings, even with matching titles.
    for namespace, identity in left_ids:
        other_ids = {other for ns, other in right_ids if ns == namespace}
        if other_ids and identity not in other_ids:
            return None
    if not role(left) or role(left) != role(right):
        return None
    a, b = normalize(left.get("location")), normalize(right.get("location"))
    if a and b and a != b:
        return None
    return "likely", ("Same employer, role, and location" if a and b
                      else "Same employer and role; location is missing on one listing")


def pair(left: str, right: str) -> tuple[str, str]:
    return tuple(sorted((left, right)))


class DuplicateIndex:
    def __init__(self, conn: sqlite3.Connection):
        self.jobs = {row["url"]: dict(row) for row in conn.execute("SELECT " + COLUMNS + " FROM jobs")}
        self.decisions = {pair(row["job_url"], row["other_url"]): dict(row)
                          for row in conn.execute("SELECT * FROM duplicate_decisions")}
        self.ignored = set(self.decisions)
        self.groups = defaultdict(set)
        for job in self.jobs.values():
            for key in self.keys(job):
                self.groups[key].add(job["url"])

    @staticmethod
    def keys(job):
        keys = {("url", value) for value in urls(job)} | {("id", ns, value) for ns, value in posting_ids(job)}
        company = employer(job)
        if company and role(job):
            keys.add(("role", company, role(job)))
        if company and job.get("requisition_id"):
            keys.add(("req", company, normalize(job["requisition_id"]).replace(" ", "")))
        return keys

    def matches(self, job: dict) -> list[dict]:
        candidates = set()
        for key in self.keys(job):
            candidates.update(self.groups.get(key, ()))
        matches = []
        for url in sorted(candidates - {job["url"]}):
            other = self.jobs[url]
            match = match_jobs(job, other)
            if not match:
                continue
            confidence, reason = match
            dismissed = confidence == "likely" and pair(job["url"], url) in self.ignored
            decision = self.decisions.get(pair(job["url"], url), {})
            matches.append({"decision_reason": decision.get("reason"), "decision_at": decision.get("created_at"), "url": url, "title": other["title"], "company": other["company"],
                            "location": other["location"], "status": other["apply_status"],
                            "confidence": confidence, "reason": reason, "dismissed": dismissed,
                            "blocking": not dismissed and bool(other["applied_at"] or other["apply_status"] in PROTECTED)})
        return matches

    def blocked(self, job: dict) -> bool:
        return any(match["blocking"] for match in self.matches(job))

    def listings(self, url: str | None = None):
        if url is not None and url not in self.jobs:
            raise ValueError("No job found for that exact URL.")
        jobs = [self.jobs[url]] if url else self.jobs.values()
        return [{"url": job["url"], "title": job["title"], "company": job["company"], "matches": matches}
                for job in jobs if (matches := self.matches(job))]


def mark_separate(conn: sqlite3.Connection, left: str, right: str, reason: str) -> None:
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("Explain why these are separate openings.")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        index = DuplicateIndex(conn)
        if left == right or left not in index.jobs or right not in index.jobs:
            raise ValueError("Choose two different stored jobs.")
        match = match_jobs(index.jobs[left], index.jobs[right])
        if not match or match[0] != "likely":
            raise ValueError("Only a likely match can be marked separate. Shared posting identifiers remain protected.")
        a, b = pair(left, right)
        conn.execute(
            "INSERT INTO duplicate_decisions (job_url,other_url,reason,created_at) VALUES (?,?,?,?) "
            "ON CONFLICT(job_url,other_url) DO UPDATE SET reason=excluded.reason,created_at=excluded.created_at",
            (a, b, reason.strip(), datetime.now(timezone.utc).isoformat()),
        )


def restore_check(conn: sqlite3.Connection, left: str, right: str) -> None:
    a, b = pair(left, right)
    with conn:
        changed = conn.execute("DELETE FROM duplicate_decisions WHERE job_url=? AND other_url=?", (a, b)).rowcount
        if not changed:
            raise ValueError("No separate-opening decision exists for these listings.")


def structured_identity(posting: dict) -> dict:
    """Use employer data without mistaking a board's identifier for an employer requisition."""
    organization = posting.get("hiringOrganization")
    company = organization.get("name") if isinstance(organization, dict) else organization
    company = company.strip() if isinstance(company, str) else None
    identifier = posting.get("identifier")
    requisition = None
    if isinstance(identifier, dict):
        issuer = normalize(identifier.get("name"))
        label = normalize(identifier.get("propertyID"))
        value = identifier.get("value")
        if (issuer and issuer == normalize(company)) or "requisition" in issuer + label or label in ("jobreqid", "reqid"):
            if isinstance(value, (str, int)) and not isinstance(value, bool):
                requisition = str(value).strip() or None
    location = posting.get("jobLocation")
    if isinstance(location, list):
        location = location[0] if location else {}
    address = location.get("address", {}) if isinstance(location, dict) else {}
    country = address.get("addressCountry") if isinstance(address, dict) else None
    if isinstance(country, dict):
        country = country.get("name")
    salary = posting.get("baseSalary")
    salary = salary if isinstance(salary, dict) else {}
    value = salary.get("value")
    value = value if isinstance(value, dict) else {}
    def number(item):
        return item if isinstance(item, (int, float)) and not isinstance(item, bool) and math.isfinite(item) and item >= 0 else None

    result = {"company": company or None, "requisition_id": requisition}
    for key, field_value in {
        "title": posting.get("title"), "country": country,
        "location": ", ".join(str(address[key]) for key in ("addressLocality", "addressRegion") if address.get(key)) if isinstance(address, dict) else None,
        "employment_type": posting.get("employmentType") if isinstance(posting.get("employmentType"), str) else None,
        "remote_type": "remote" if posting.get("jobLocationType") == "TELECOMMUTE" else None,
        "salary_currency": salary.get("currency"), "salary_interval": value.get("unitText"),
        "salary_min": number(value.get("minValue", value.get("value"))), "salary_max": number(value.get("maxValue", value.get("value"))),
    }.items():
        if field_value is not None and field_value != "":
            result[key] = field_value
    return result
