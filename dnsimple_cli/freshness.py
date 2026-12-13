"""How old the local copy is, and how the last sync attempt went.

Read commands answer from the local database, never the network. These helpers let each of
them say so: where the answer came from, how old it is, whether it is past the stale
threshold, and whether the last attempt to refresh it failed (an expired or revoked token
otherwise goes unnoticed while reads keep answering `ok`).

The last attempt is kept in ``<state>/data/last_sync.json``: when it ran, whether it
succeeded and, if not, the kind of failure and the HTTP status. The error text itself is not
stored.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any

from dnsimple_cli.output import utc_iso, utcnow
from dnsimple_cli.storage import get_state_dir

#: Default age, in hours, past which the local copy is reported as stale.
DEFAULT_STALE_HOURS = 72.0


def stale_hours() -> float:
    """The stale threshold: ``$DNSIMPLE_STALE_HOURS`` if it is a positive number, else 72."""
    raw = os.environ.get("DNSIMPLE_STALE_HOURS", "")
    try:
        value = float(raw)
    except ValueError:
        # fallback: unset or not a number, so use the default threshold
        return DEFAULT_STALE_HOURS
    # fallback: zero or negative makes no sense as a threshold, so use the default
    return value if value > 0 else DEFAULT_STALE_HOURS


def _last_sync_path():
    data_dir = get_state_dir() / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "last_sync.json"


def error_kind(status_code: int | None) -> str:
    """A short class for a failed sync: auth, rate_limit, http or network."""
    if status_code in (401, 403):
        return "auth"
    if status_code == 429:
        return "rate_limit"
    if status_code is None:
        return "network"
    return "http"


def record_sync_attempt(ok: bool, status_code: int | None = None,
                        kind: str | None = None) -> None:
    """Write the outcome of a sync attempt. Called by `sync` on success and on failure."""
    entry: dict[str, Any] = {"at": utc_iso(utcnow()), "ok": ok}
    if not ok:
        entry["kind"] = kind or error_kind(status_code)
        entry["status"] = status_code
    _last_sync_path().write_text(json.dumps(entry) + "\n")


def last_sync_attempt() -> dict[str, Any] | None:
    """The last recorded attempt, or None if there is none (or the file is unreadable)."""
    path = _last_sync_path()
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        # fallback: no attempt recorded yet (pre-0.2.1 state dir) or a damaged file
        return None
    return data if isinstance(data, dict) else None


def last_sync_error() -> dict[str, Any] | None:
    """The last attempt if it failed, else None."""
    attempt = last_sync_attempt()
    if attempt and not attempt.get("ok"):
        return {"at": attempt.get("at"), "kind": attempt.get("kind"),
                "status": attempt.get("status")}
    return None


def describe_error(err: dict[str, Any]) -> str:
    """One line for a human: when the last sync failed and why."""
    status = f" (HTTP {err['status']})" if err.get("status") else ""
    what = {"auth": "authentication failed", "rate_limit": "rate limited",
            "network": "network error", "http": "API error"}.get(err.get("kind") or "", "failed")
    hint = (" Check DNSIMPLE_ACCESS_TOKEN, then run 'dnsimple sync'."
            if err.get("kind") == "auth" else " Run 'dnsimple sync' to retry.")
    return f"The last sync attempt at {err.get('at')} failed: {what}{status}.{hint}"


def local_fields(synced_at: datetime | None, now: datetime | None = None) -> dict[str, Any]:
    """The fields every local read adds to its `--json` result.

    `source` is always "local". `age_hours` is the age of the copy (None if never synced),
    `stale` is True at or past the threshold, and `last_sync_error` describes the last
    attempt when it failed (None otherwise).
    """
    now = now or utcnow()
    age: float | None = None
    if synced_at is not None:
        if synced_at.tzinfo is None:
            synced_at = synced_at.astimezone()  # fallback: pre-0.2.0 stamps were naive local time
        age = (now - synced_at).total_seconds() / 3600
    threshold = stale_hours()
    return {
        "synced_at": utc_iso(synced_at),
        "source": "local",
        "age_hours": None if age is None else round(age, 2),
        "stale": age is None or age >= threshold,
        "stale_after_hours": threshold,
        "last_sync_error": last_sync_error(),
    }


def warnings(fields: dict[str, Any]) -> list[str]:
    """The text warnings for a local read's fields, for stderr."""
    out: list[str] = []
    if fields.get("stale"):
        age = fields.get("age_hours")
        when = f"{age:.0f} hours old" if age is not None else "of unknown age"
        out.append(f"Warning: the local copy is {when} (stale after "
                   f"{fields['stale_after_hours']:g} h). Run 'dnsimple sync' to refresh.")
    if fields.get("last_sync_error"):
        out.append("Warning: " + describe_error(fields["last_sync_error"]))
    return out
