"""New StakBridge version for every customer: build their EXE, email them the link, follow who updated.

The SuperAdmin presses "Update all clients" once on the dashboard. A background worker then takes
the customers one by one: builds their EXE (trials share one), emails a private download link, and
records the result. Who really updated is read from the version their app reports.

One row per customer and version in client_updates:
    waiting -> building -> sending -> emailed
                                   -> failed     (build or email problem; pressing the button again retries)
    no_email   nothing to send to;   stopped   the SuperAdmin pressed Stop
Pressing the button again for the same version never emails anyone twice.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from flask import Blueprint, render_template, send_file
from itsdangerous import BadSignature, URLSafeTimedSerializer

from . import config, db, email_notifications, exe_builder, repositories as repo

logger = logging.getLogger(__name__)

client_updates_bp = Blueprint("client_updates", __name__, url_prefix="/update")

SETTING_VERSION = "client_update_version"
SETTING_NOTES = "client_update_notes"
SETTING_SERVER_URL = "client_update_server_url"
SETTING_STARTED_AT = "client_update_started_at"

MAX_NOTES_LENGTH = 3000
BUILD_TIMEOUT_SECONDS = 1800
POLL_SECONDS = 1.0
DB_RETRY_SECONDS = 3.0
EMAIL_PAUSE_SECONDS = 2.0  # between customers, so the mail provider doesn't see a burst
REMINDER_CHECK_SECONDS = 3600
DEVICE_RECENT_DAYS = 30  # a PC not seen for longer doesn't hold back "Updated"

_worker_lock = threading.Lock()
_worker: threading.Thread | None = None
_background: threading.Thread | None = None


class UpdateError(Exception):
    """Can't start; the message is shown to the SuperAdmin."""


# ---- versions ----

def current_version() -> str | None:
    """The version of the app source this server builds EXEs from."""
    try:
        text = (config.exe_build_source_root() / "stakbridge" / "__init__.py").read_text(encoding="utf-8")
    except OSError:
        return None
    found = re.search(r"""^__version__\s*=\s*["']([^"']+)["']""", text, re.M)
    return found.group(1) if found else None


def _version_key(version: str | None) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version or ""))


def is_at_least(version: str | None, target: str) -> bool:
    return bool(version) and _version_key(version) >= _version_key(target)


def _versions_by_admin(conn) -> dict[str, list[str | None]]:
    """The app version of every PC each customer used lately."""
    since = (datetime.now(timezone.utc) - timedelta(days=DEVICE_RECENT_DAYS)).isoformat()
    found: dict[str, list[str | None]] = {}
    for row in conn.execute(
        "SELECT admin_id, app_version FROM devices WHERE status = 'active' AND last_seen_at >= ?", (since,)
    ):
        found.setdefault(row["admin_id"], []).append(row["app_version"] or None)
    return found


def _is_updated(versions: list[str | None], target: str) -> bool:
    return bool(versions) and all(is_at_least(v, target) for v in versions)


def _can_use_app(admin: dict) -> bool:
    return admin["status"] == "active" and not repo.is_admin_expired(admin)


# ---- rows ----

def _rows(conn, version: str) -> dict[str, dict[str, Any]]:
    rows = conn.execute("SELECT * FROM client_updates WHERE version = ?", (version,)).fetchall()
    return {row["admin_id"]: dict(row) for row in rows}


def _put_row(conn, admin_id: str, version: str, state: str) -> None:
    conn.execute(
        """INSERT INTO client_updates (admin_id, version, state, changed_at) VALUES (?, ?, ?, ?)
           ON CONFLICT(admin_id, version) DO UPDATE SET
               state = excluded.state, message = NULL, changed_at = excluded.changed_at""",
        (admin_id, version, state, repo.now_iso()),
    )


def _move(conn, row: dict, from_state: str, to_state: str, message: str | None = None) -> bool:
    """Changes the state only if nobody (e.g. the Stop button) changed it meanwhile. A database problem is
    tried again: losing "emailed" here would leave the customer stuck on "Sending email"."""
    for tries_left in (4, 3, 2, 1, 0):
        try:
            return _move_once(conn, row, from_state, to_state, message)
        except sqlite3.OperationalError:
            conn.rollback()
            if not tries_left:
                raise
            logger.warning("Saving the update state of %s failed; trying again", row["admin_id"])
            time.sleep(DB_RETRY_SECONDS)
    return False


def _move_once(conn, row: dict, from_state: str, to_state: str, message: str | None) -> bool:
    now = repo.now_iso()
    changed = conn.execute(
        """UPDATE client_updates SET state = ?, message = ?, changed_at = ?,
                  emailed_at = CASE WHEN ? = 'emailed' THEN ? ELSE emailed_at END
           WHERE admin_id = ? AND version = ? AND state = ?""",
        (to_state, message, now, to_state, now, row["admin_id"], row["version"], from_state),
    ).rowcount
    conn.commit()
    return changed == 1


# ---- the dashboard's status ----

LABELS = {
    "updated": "Updated", "waiting": "In queue", "building": "Building EXE", "sending": "Sending email",
    "emailed": "Emailed", "failed": "Failed", "no_email": "No email address", "stopped": "Stopped",
    "outdated": "Not updated", "inactive": "Inactive",
}


def overview(conn) -> dict[str, Any]:
    version = current_version()
    admins = repo.list_admins(conn)
    versions = _versions_by_admin(conn)
    rows = _rows(conn, version) if version else {}
    by_admin: dict[str, dict[str, Any]] = {}
    counts = {key: 0 for key in LABELS}
    busy_with = None
    to_send = 0
    for admin in admins:
        row = rows.get(admin["id"]) or {}
        state = row.get("state", "outdated")
        pcs = versions.get(admin["id"], [])
        seen = [v for v in pcs if v]
        if state in ("waiting", "building", "sending"):
            key = state
        elif not _can_use_app(admin):
            key = "inactive"
        elif version and _is_updated(pcs, version):
            key = "updated"
        elif state == "emailed":
            key = state
        elif not admin.get("email"):
            key = "no_email"
        else:
            key = "outdated" if state == "no_email" else state  # an address was added since
            to_send += 1
        if key in ("building", "sending"):
            busy_with = admin["name"]
        counts[key] += 1
        by_admin[admin["id"]] = {
            "key": key, "label": LABELS[key], "app_version": min(seen, key=_version_key) if seen else None,
            "message": row.get("message") if key == "failed" else None,
            "emailed_at": row.get("emailed_at"), "reminded_at": row.get("reminded_at"),
        }
    return {
        "version": version, "by_admin": by_admin, "counts": counts, "active": len(admins) - counts["inactive"],
        "to_send": to_send, "busy_with": busy_with,
        "running": bool(counts["waiting"] or counts["building"] or counts["sending"]),
        "started": version is not None and repo.get_setting(conn, SETTING_VERSION) == version,
        "notes": repo.get_setting(conn, SETTING_NOTES) or "",
    }


# ---- start / stop ----

def _check_ready(server_url: str) -> str:
    version = current_version()
    if version is None:
        raise UpdateError("The StakBridge version could not be read from this server's program files.")
    if not config.smtp_is_configured():
        raise UpdateError("Email is not set up on this server, so nobody can be told. Set it up first.")
    if (urlparse(server_url).hostname or "") in ("localhost", "127.0.0.1", "::1", ""):
        raise UpdateError(f"The server address is {server_url}, which customers can't reach. "
                          "Set the public address in Settings first.")
    return version


def start(conn, *, server_url: str, notes: str) -> int:
    """Queues every customer who can use the app, isn't on the new version and wasn't emailed about
    it yet. Returns how many will be emailed."""
    version = _check_ready(server_url)
    problems = exe_builder.preflight()
    if problems:
        raise UpdateError(f"This server can't build EXEs: {problems[0]}")
    if conn.execute("SELECT 1 FROM client_updates WHERE state IN ('waiting', 'building', 'sending')").fetchone():
        raise UpdateError("The update is already running.")
    rows = _rows(conn, version)
    versions = _versions_by_admin(conn)
    # Saved before anyone is queued: the worker reads them.
    for key, value in ((SETTING_NOTES, notes.strip()[:MAX_NOTES_LENGTH]),
                       (SETTING_SERVER_URL, server_url.rstrip("/")),
                       (SETTING_STARTED_AT, repo.now_iso()), (SETTING_VERSION, version)):
        repo.set_setting(conn, key, value)
    queued = 0
    for admin in repo.list_admins(conn):
        row = rows.get(admin["id"])
        if (not _can_use_app(admin) or _is_updated(versions.get(admin["id"], []), version)
                or (row and row["state"] == "emailed")):
            continue
        _put_row(conn, admin["id"], version, "waiting" if admin.get("email") else "no_email")
        queued += bool(admin.get("email"))
    conn.commit()
    if not queued:
        raise UpdateError("There is nobody left to email about this version.")
    ensure_worker()
    return queued


def stop(conn) -> int:
    """Nobody else is emailed. A build already running finishes, but its email isn't sent."""
    changed = conn.execute("UPDATE client_updates SET state = 'stopped', changed_at = ? "
                           "WHERE state IN ('waiting', 'building')", (repo.now_iso(),)).rowcount
    conn.commit()
    return changed


# ---- the worker ----

def ensure_worker() -> None:
    global _worker
    with _worker_lock:
        if _worker is None:
            _worker = threading.Thread(target=_work, name="client-updates", daemon=True)
            _worker.start()


def _next(conn) -> dict | None:
    row = conn.execute("SELECT * FROM client_updates WHERE state = 'waiting' "
                       "ORDER BY changed_at, admin_id LIMIT 1").fetchone()
    return dict(row) if row else None


def _work() -> None:
    global _worker
    conn = db.get_connection()
    failed_builds: dict[str, str] = {}
    try:
        while True:
            with _worker_lock:  # start() queues first and then asks for a worker, so nothing is missed
                row = _next(conn)
                if row is None:
                    _worker = None
                    return
            if _move(conn, row, "waiting", "building"):
                _update_one(conn, row, failed_builds)
    except Exception:
        logger.exception("The client update worker stopped")
        with _worker_lock:
            _worker = None
    finally:
        conn.close()


def _update_one(conn, row: dict, failed_builds: dict[str, str]) -> None:
    try:
        admin = repo.get_admin(conn, row["admin_id"])
        if admin is None:
            return
        _build_for(conn, admin, failed_builds)
        admin = repo.get_admin(conn, row["admin_id"])  # minutes later: they may be gone, revoked or changed
        if admin is None:
            return
        if not _can_use_app(admin) or not admin.get("email"):
            _move(conn, row, "building", "stopped")
            return
    except Exception as exc:
        logger.exception("Building the update for %s failed", row["admin_id"])
        _move(conn, row, "building", "failed", f"EXE build failed: {exc}"[:500])
        return
    if not _move(conn, row, "building", "sending"):
        return  # stopped meanwhile
    try:
        _send(conn, admin, row["version"], reminder=False)
    except Exception as exc:
        logger.exception("Sending the update email to %s failed", row["admin_id"])
        _move(conn, row, "sending", "failed", f"Email not sent: {exc}"[:500])
        return
    _move(conn, row, "sending", "emailed")
    time.sleep(EMAIL_PAUSE_SECONDS)


def _build_id(admin: dict) -> str:
    """Trials download the shared EXE, unless one was built for them (e.g. they became a paying customer)."""
    if admin.get("signup_source") == "trial_signup" and exe_builder.find_existing_exe(admin["id"]) is None:
        return exe_builder.TRIAL_BUILD_ID
    return admin["id"]


def _build_for(conn, admin: dict, failed_builds: dict[str, str]) -> None:
    server_url = repo.get_setting(conn, SETTING_SERVER_URL) or ""
    build_id = _build_id(admin)
    if build_id in failed_builds:
        raise RuntimeError(failed_builds[build_id])
    info = exe_builder.read_build_info(build_id)
    # Only an EXE made since the button was pressed is sure to hold this server's current program files.
    if (exe_builder.find_existing_exe(build_id) is not None and info.get("server_url") == server_url
            and (info.get("built_at") or "") >= (repo.get_setting(conn, SETTING_STARTED_AT) or "")):
        return
    if build_id == exe_builder.TRIAL_BUILD_ID:
        who = {"id": build_id, "name": exe_builder.TRIAL_EXE_STEM, "username": ""}
    else:
        who = admin
    job = exe_builder.start_build(who, server_url)
    deadline = time.monotonic() + BUILD_TIMEOUT_SECONDS
    while job.status not in ("success", "failed"):
        if time.monotonic() > deadline:
            failed_builds[build_id] = "it took too long"
            raise RuntimeError(failed_builds[build_id])
        time.sleep(POLL_SECONDS)
    if job.status == "failed":
        failed_builds[build_id] = job.message or "unknown error"
        raise RuntimeError(failed_builds[build_id])


# ---- emails and the private link ----

def _signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.get_flask_secret_key(), salt="client-update-download")


def download_link(server_url: str, admin_id: str) -> str:
    return f"{server_url.rstrip('/')}/update/{_signer().dumps(admin_id)}"


def _send(conn, admin: dict, version: str, *, reminder: bool) -> None:
    server_url = repo.get_setting(conn, SETTING_SERVER_URL) or ""
    email_notifications.send_update_email(
        to=admin["email"], name=admin["name"], username=admin["username"], version=version,
        notes=repo.get_setting(conn, SETTING_NOTES) or "", link=download_link(server_url, admin["id"]),
        reminder=reminder,
    )


def send_test(conn, *, server_url: str, notes: str, to: str) -> None:
    version = _check_ready(server_url)
    notes = notes.strip()[:MAX_NOTES_LENGTH]
    repo.set_setting(conn, SETTING_NOTES, notes)  # so the text is still there for the real send
    email_notifications.send_update_email(
        to=to, name="Customer", username="their_username", version=version, notes=notes,
        link=f"{server_url.rstrip('/')}/update/EXAMPLE-LINK", reminder=False, test=True,
    )


def send_due_reminders(conn) -> int:
    """One reminder to whoever was emailed some days ago and still runs an older version."""
    version = repo.get_setting(conn, SETTING_VERSION)
    if not version or config.UPDATE_REMINDER_DAYS <= 0:
        return 0
    before = (datetime.now(timezone.utc) - timedelta(days=config.UPDATE_REMINDER_DAYS)).isoformat()
    versions = _versions_by_admin(conn)
    sent = 0
    for row in _rows(conn, version).values():
        if row["state"] != "emailed" or row["reminded_at"] or (row["emailed_at"] or "") > before:
            continue
        admin = repo.get_admin(conn, row["admin_id"])
        if (admin is None or not admin.get("email") or not _can_use_app(admin)
                or _is_updated(versions.get(admin["id"], []), version)):
            continue
        try:
            _send(conn, admin, version, reminder=True)
        except Exception:
            logger.exception("Update reminder to %s failed; trying again later", admin["id"])
            continue
        conn.execute("UPDATE client_updates SET reminded_at = ? WHERE admin_id = ? AND version = ?",
                     (repo.now_iso(), admin["id"], version))
        conn.commit()
        sent += 1
    return sent


def resume_after_restart(conn) -> None:
    """The server was restarted in the middle: carry on. An email that was just being sent may have
    arrived, so that customer is shown as failed instead of being emailed twice on our own."""
    now = repo.now_iso()
    conn.execute("UPDATE client_updates SET state = 'waiting', changed_at = ? WHERE state = 'building'", (now,))
    conn.execute("UPDATE client_updates SET state = 'failed', changed_at = ?, message = ? WHERE state = 'sending'",
                 (now, "The server restarted while sending this email; it may have arrived."))
    # A newer version was installed on the server meanwhile: the old one's queue is void.
    conn.execute("UPDATE client_updates SET state = 'stopped', changed_at = ? WHERE state = 'waiting' AND version != ?",
                 (now, current_version() or ""))
    conn.commit()
    if _next(conn) is not None:
        ensure_worker()


def _background_loop() -> None:
    first = True
    while True:
        try:
            conn = db.get_connection()
            try:
                if first:
                    resume_after_restart(conn)
                    first = False
                send_due_reminders(conn)
            finally:
                conn.close()
        except Exception:
            logger.exception("Client update check failed")
        time.sleep(REMINDER_CHECK_SECONDS)


def start_background_thread() -> None:
    """Started next to the expiry reminders (app.py), never by tests or imports. Safe to call twice."""
    global _background
    with _worker_lock:
        if _background is None:
            _background = threading.Thread(target=_background_loop, name="client-update-reminders", daemon=True)
            _background.start()


# ---- the customer's page (no sign-in: the link itself is the key) ----

@client_updates_bp.context_processor
def _contact_details():
    from .client_usage_api import support_contact_display

    return {"contact": support_contact_display(db.get_db())}


def _admin_and_exe(token: str):
    try:
        admin_id = _signer().loads(token, max_age=config.UPDATE_LINK_DAYS * 86400)
    except BadSignature:  # also covers an expired link
        return None, None
    admin = repo.get_admin(db.get_db(), admin_id)
    if admin is None or admin["status"] != "active":
        return None, None
    return admin, exe_builder.find_existing_exe(_build_id(admin))


@client_updates_bp.route("/<token>")
def page(token: str):
    admin, exe = _admin_and_exe(token)
    if exe is None:
        return render_template("client_update.html", token=None), 404
    body = render_template("client_update.html", token=token, exe_name=exe.name, username=admin["username"])
    return body, 200, {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


@client_updates_bp.route("/<token>/download")
def download(token: str):
    _admin, exe = _admin_and_exe(token)
    if exe is None:
        return render_template("client_update.html", token=None), 404
    return send_file(str(exe), as_attachment=True, download_name=exe.name)
