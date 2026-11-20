"""Atomic reservations and explicit reported, estimated, and uncertain costs."""
from __future__ import annotations

import math
import uuid
from datetime import datetime, timezone

from workfolio.policy import policy, utcnow
from workfolio.transactions import transaction


class LimitReached(RuntimeError):
    pass


def cost_kind(row):
    # Read historical settled entries without rewriting accounting history.
    if row["state"] == "settled":
        return "estimated" if row["estimated"] else "reported"
    return row["state"]


def summarize_costs(rows):
    totals = {name: 0.0 for name in ("reserved", "estimated", "reported", "uncertain", "released")}
    counts = {name: 0 for name in totals}
    for row in rows:
        kind = cost_kind(row)
        kind = kind if kind in totals else "uncertain"
        totals[kind] += row["cost"]
        counts[kind] += 1
    return {"spend_usd": round(sum(totals.values()), 6),
            **{kind + "_usd": round(value, 6) for kind, value in totals.items()},
            "has_estimates": any(counts[kind] for kind in ("reserved", "estimated", "uncertain")),
            "state_counts": counts}


def spending_summary(conn, day=None):
    day = day or datetime.now(timezone.utc).date().isoformat()
    rows = conn.execute("SELECT * FROM spending WHERE day=?", (day,)).fetchall()
    return {"day": day, "attempts": sum(row["scope"] == "application" for row in rows),
            **summarize_costs(rows), "policy": policy(conn)}


def reserve(conn, scope, job_url=None, within_transaction=False):
    if scope not in ("application", "preview", "llm"):
        raise ValueError("Unknown spending scope.")
    if within_transaction and not conn.in_transaction:
        raise ValueError("The caller must hold a write transaction before reserving within it.")
    with transaction(conn):
        current = spending_summary(conn)
        settings = current["policy"]
        amount = settings["application_reserve_usd"] if scope in ("application", "preview") else settings["llm_reserve_usd"]
        if scope == "application" and settings["daily_application_limit"] and current["attempts"] >= settings["daily_application_limit"]:
            raise LimitReached("Daily application-attempt limit reached (UTC).")
        if settings["daily_spend_limit_usd"] and current["spend_usd"] + amount > settings["daily_spend_limit_usd"] + 1e-9:
            raise LimitReached("Daily spending threshold reached; new work is paused (UTC).")
        identifier = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO spending(id,day,scope,job_url,reserved,cost,state,estimated,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (identifier, current["day"], scope, job_url, amount, amount, "reserved", 1, utcnow()),
        )
    return identifier


def settle(conn, identifier, cost, estimated=False):
    if not identifier:
        return
    if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost) or cost < 0:
        raise ValueError("Cost must be a finite non-negative number.")
    with transaction(conn):
        row = conn.execute("SELECT * FROM spending WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ValueError("Unknown spending reservation.")
        # A fallback estimate must never replace a provider-reported amount.
        if estimated and cost_kind(row) == "reported":
            return
        conn.execute("UPDATE spending SET cost=?,state=?,estimated=?,settled_at=?,note=NULL WHERE id=?",
                     (cost, "estimated" if estimated else "reported", int(estimated), utcnow(), identifier))


def release(conn, identifier, reason="No provider work started"):
    if not identifier:
        return
    with transaction(conn):
        conn.execute("UPDATE spending SET cost=0,state='released',estimated=0,settled_at=?,note=? "
                     "WHERE id=? AND state='reserved'", (utcnow(), reason, identifier))


def uncertain(conn, identifier, reason="Provider completion or final cost is unknown"):
    if not identifier:
        return
    with transaction(conn):
        conn.execute("UPDATE spending SET state='uncertain',estimated=1,note=? WHERE id=? AND state='reserved'",
                     (reason, identifier))


def estimate_reservation(conn, identifier):
    if not identifier:
        return
    with transaction(conn):
        conn.execute("UPDATE spending SET cost=reserved,state='estimated',estimated=1,settled_at=?,note=? "
                     "WHERE id=? AND state='reserved'", (utcnow(), "Completed request; final pricing unavailable", identifier))
