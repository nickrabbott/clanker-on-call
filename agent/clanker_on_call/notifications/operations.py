"""Operational notices come from observed state, independent of model output."""

import logging
import tomllib
from pathlib import Path

from clanker_on_call.notifications import DeliveryError, Notification
from clanker_on_call.notifications.messages import _measurement


def release_version():
    project = Path(__file__).resolve().parents[2] / "pyproject.toml"
    return "v" + tomllib.loads(project.read_text())["project"]["version"]


def round_summary(statuses: dict[str, str] | None) -> list[str]:
    """Summarize the first complete round. Check names only, never details."""
    if statuses is None:
        return ["All configured checks healthy."]
    healthy = sum(status == "ok" for status in statuses.values())
    if healthy == len(statuses):
        return [f"All {len(statuses)} checks healthy."]
    lines = [f"{healthy} of {len(statuses)} checks healthy"]
    for label, status in (("Failing", "failing"), ("Unknown", "unknown")):
        names = sorted(name for name, found in statuses.items() if found == status)
        if names:
            lines.append(f"{label} · {', '.join(names)}")
    return lines


async def announce_deployment(history, provider, origin, environment, version, *, auto, refresh, redeploy,
                              vm_start=False, statuses=None):
    """Reserve one attempt per version transition, including a downgrade."""
    with history.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT version FROM deployments WHERE environment=?", (environment,)).fetchone()
        if row and row["version"] == version:
            return
        db.execute("INSERT OR REPLACE INTO deployments(environment,version) VALUES(?,?)", (environment, version))

    lines = [f"{environment} · {version}", *round_summary(statuses)]
    if row:
        lines.append(f"Previous version · {row['version']}")
    for label, enabled in (("Automatic investigations", auto), ("Guide refresh", auto and refresh),
                           ("Jellyfin redeployment", auto and redeploy), ("VM startup", auto and vm_start)):
        lines.append(f"{label} · {'Enabled' if enabled else 'Disabled'}")
    try:
        await provider.send(Notification(
            "🚀 Clanker on Call deployed", "\n".join(lines), origin or None, "Open dashboard",
            release_url=f"https://github.com/nickrabbott/clanker-on-call/releases/tag/{version}",
        ))
    except DeliveryError:
        logging.warning("Deployment %s notification unconfirmed", version)


async def deliver_remediations(history, provider, names, origin):
    with history.connect() as db:
        rows = db.execute("""
            SELECT q.*, c.name, v.action, v.outcome, v.started, v.baseline
            FROM remediation_notices q JOIN verification v ON v.incident=q.incident
            JOIN check_incidents c ON c.id=q.incident WHERE q.attempts < 3
        """).fetchall()
    for row in rows:
        if row["name"] not in names:
            continue
        key = (row["incident"], row["state"])
        with history.connect() as db:
            if not db.execute("""UPDATE remediation_notices SET attempts=attempts+1
                    WHERE incident=? AND state=? AND attempts=?""", (*key, row["attempts"])).rowcount:
                continue
        recovered = row["state"] == "recovered"
        guide = row["action"] == "refresh_jellyfin_guide"
        action = "Jellyfin guide refresh" if guide else "Jellyfin redeploy"
        reason = "Guide coverage below target" if guide else "Jellyfin availability check failed"
        if row["action"] == "start_truenas_vm":
            action = "TrueNAS VM start"
            reason = "Expected VM stopped"
        if measurement := _measurement(row["baseline"]):
            reason += f" · {measurement}"
        elapsed = max(0, round(row["observed"] - row["started"]))
        result = "Recovery verified" if recovered else "Recovery unverified"
        lines = [reason, f"Request · {row['outcome']}", f"{result} after {elapsed}s",
                 f"Incident {row['incident'][:8]}"]
        try:
            await provider.send(Notification(
                f"{'🟢' if recovered else '🟠'} {action} · {result}", "\n".join(lines),
                f"{origin}/incidents/{row['incident']}" if origin else None,
            ))
        except DeliveryError:
            logging.warning("Remediation %s notification unconfirmed", row["incident"])
        else:
            with history.connect() as db:
                db.execute("DELETE FROM remediation_notices WHERE incident=? AND state=?", key)
