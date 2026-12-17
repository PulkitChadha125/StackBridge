""""Update all clients": builds, emails, private links, reminders and the dashboard status."""

import json
import re
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from superadmin_panel import client_updates as cu, config, db, email_notifications, exe_builder
from superadmin_panel import repositories as repo, security

URL = "https://license.example.com"
REAL_ENSURE_WORKER = cu.ensure_worker


@pytest.fixture
def world(conn, monkeypatch):
    """Fake builds and emails; the worker runs when the test says so (cu._work())."""
    sent, builds, broken = [], [], set()

    def build(admin, server_url):
        builds.append(admin["id"])
        job = exe_builder.BuildJob(id="j", admin_id=admin["id"], admin_name=admin["name"])
        if admin["id"] in broken:
            job.status, job.message = "failed", "no disk space"
            return job
        path = exe_builder.built_exe_path(admin["id"], exe_builder.safe_exe_stem(admin["name"]))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"EXE " + admin["id"].encode())
        (path.parent / exe_builder.BUILD_INFO_FILENAME).write_text(
            json.dumps({"server_url": server_url, "built_at": repo.now_iso()}))
        job.status = "success"
        return job

    monkeypatch.setattr(exe_builder, "start_build", build)
    monkeypatch.setattr(exe_builder, "preflight", lambda: [])
    monkeypatch.setattr(email_notifications, "send_email", lambda **kw: sent.append(kw))
    monkeypatch.setattr(config, "smtp_is_configured", lambda: True)
    monkeypatch.setattr(cu, "current_version", lambda: "1.0.2")
    monkeypatch.setattr(cu, "EMAIL_PAUSE_SECONDS", 0)
    monkeypatch.setattr(cu, "ensure_worker", lambda: None)
    return SimpleNamespace(conn=conn, sent=sent, builds=builds, broken=broken)


def _admin(conn, name, *, email="x", trial=False, days=30, status="active"):
    return repo.create_admin(conn, name=name, username=name, password_hash="h", status=status,
                             expiry_date=(date.today() + timedelta(days=days)).isoformat(),
                             email=f"{name}@example.com" if email == "x" else email,
                             signup_source="trial_signup" if trial else None)


def _reports(conn, admin, version, pc="pc1"):
    repo.register_or_touch_device(conn, admin["id"], pc)
    device = repo.get_device_by_fingerprint(conn, admin["id"], pc)
    repo.upsert_telemetry(conn, admin_id=admin["id"], device_id=device["id"], app_version=version,
                          copier_status="ok", copier_running=True, client_count=0, enabled_client_count=0,
                          recent_trades=[])


def _state(conn, admin):
    return cu.overview(conn)["by_admin"][admin["id"]]["key"]


def _to(world):
    return sorted(mail["to_addrs"][0] for mail in world.sent)


def test_everyone_who_needs_it_is_built_and_emailed_once(world):
    conn = world.conn
    ann, bob = _admin(conn, "ann"), _admin(conn, "bob")
    _t1, t2 = _admin(conn, "t1", trial=True), _admin(conn, "t2", trial=True)
    new, mute = _admin(conn, "new"), _admin(conn, "mute", email=None)
    _admin(conn, "gone", status="revoked")
    _admin(conn, "late", days=-2)
    _reports(conn, ann, "1.0.1")
    _reports(conn, new, "1.0.2")

    assert cu.overview(conn)["to_send"] == 4
    assert cu.start(conn, server_url=URL, notes="Faster closes") == 4
    with pytest.raises(cu.UpdateError, match="already running"):
        cu.start(conn, server_url=URL, notes="")
    cu._work()

    assert _to(world) == ["ann@example.com", "bob@example.com", "t1@example.com", "t2@example.com"]
    assert sorted(world.builds) == sorted([ann["id"], bob["id"], exe_builder.TRIAL_BUILD_ID])  # trials share one
    assert all("Faster closes" in mail["body"] and f"{URL}/update/" in mail["body"] for mail in world.sent)
    assert [_state(conn, a) for a in (ann, t2, new, mute)] == ["emailed", "emailed", "updated", "no_email"]

    with pytest.raises(cu.UpdateError, match="nobody left"):
        cu.start(conn, server_url=URL, notes="")
    repo.update_admin(conn, mute["id"], email="mute@example.com")
    assert cu.overview(conn)["to_send"] == 1
    assert cu.start(conn, server_url=URL, notes="") == 1
    cu._work()
    assert len(world.sent) == 5 and world.sent[-1]["to_addrs"] == ["mute@example.com"]


def test_updated_needs_every_pc_of_the_customer(world):
    ann = _admin(world.conn, "ann")
    _reports(world.conn, ann, "1.0.1", "pc1")
    _reports(world.conn, ann, "1.0.10", "pc2")
    info = cu.overview(world.conn)["by_admin"][ann["id"]]
    assert info["key"] == "outdated" and info["app_version"] == "1.0.1"
    _reports(world.conn, ann, "1.0.2", "pc1")
    assert _state(world.conn, ann) == "updated"


def test_a_failed_build_or_email_is_shown_and_can_be_retried(world, monkeypatch):
    conn = world.conn
    ann, bob = _admin(conn, "ann"), _admin(conn, "bob")
    world.broken.add(ann["id"])
    good = email_notifications.send_email

    def mail_down(**_kw):
        raise OSError("mail down")

    monkeypatch.setattr(email_notifications, "send_email", mail_down)
    cu.start(conn, server_url=URL, notes="")
    cu._work()
    info = cu.overview(conn)["by_admin"]
    assert info[ann["id"]]["key"] == info[bob["id"]]["key"] == "failed"
    assert "no disk space" in info[ann["id"]]["message"] and "mail down" in info[bob["id"]]["message"]

    world.broken.clear()
    monkeypatch.setattr(email_notifications, "send_email", good)
    assert cu.start(conn, server_url=URL, notes="") == 2
    cu._work()
    assert _to(world) == ["ann@example.com", "bob@example.com"]


def test_stop_during_a_build_sends_nothing(world, monkeypatch):
    conn = world.conn
    _admin(conn, "ann"), _admin(conn, "bob")
    build = exe_builder.start_build

    def build_and_stop(admin, url):
        cu.stop(conn)
        return build(admin, url)

    monkeypatch.setattr(exe_builder, "start_build", build_and_stop)
    cu.start(conn, server_url=URL, notes="")
    cu._work()
    assert world.sent == [] and len(world.builds) == 1
    assert cu.overview(conn)["counts"]["stopped"] == 2


def test_restart_carries_on_without_emailing_twice(world):
    conn = world.conn
    ann, bob, cat = _admin(conn, "ann"), _admin(conn, "bob"), _admin(conn, "cat")
    cu.start(conn, server_url=URL, notes="")
    conn.execute("UPDATE client_updates SET state = 'building' WHERE admin_id = ?", (ann["id"],))
    conn.execute("UPDATE client_updates SET state = 'sending' WHERE admin_id = ?", (bob["id"],))
    conn.commit()
    cu.resume_after_restart(conn)
    cu._work()
    assert _to(world) == ["ann@example.com", "cat@example.com"]
    assert _state(conn, bob) == "failed" and _state(conn, cat) == "emailed"


def test_restart_with_a_newer_version_drops_the_old_queue(world, monkeypatch):
    _admin(world.conn, "ann")
    cu.start(world.conn, server_url=URL, notes="")
    monkeypatch.setattr(cu, "current_version", lambda: "1.0.3")
    cu.resume_after_restart(world.conn)
    cu._work()
    assert world.sent == [] and cu.overview(world.conn)["to_send"] == 1


def test_one_reminder_to_who_did_not_update(world):
    conn = world.conn
    ann, bob = _admin(conn, "ann"), _admin(conn, "bob")
    cu.start(conn, server_url=URL, notes="")
    cu._work()
    world.sent.clear()
    assert cu.send_due_reminders(conn) == 0
    old = (datetime.now(timezone.utc) - timedelta(days=4)).isoformat()
    conn.execute("UPDATE client_updates SET emailed_at = ?", (old,))
    conn.commit()
    _reports(conn, bob, "1.0.2")
    assert cu.send_due_reminders(conn) == 1 and cu.send_due_reminders(conn) == 0
    assert _to(world) == ["ann@example.com"] and "Reminder" in world.sent[0]["subject"]
    assert _state(conn, ann) == "emailed"


def test_refuses_an_address_customers_cannot_reach_and_missing_email(world, monkeypatch):
    _admin(world.conn, "ann")
    with pytest.raises(cu.UpdateError, match="can't reach"):
        cu.start(world.conn, server_url="http://127.0.0.1:5070", notes="")
    monkeypatch.setattr(config, "smtp_is_configured", lambda: False)
    with pytest.raises(cu.UpdateError, match="Email is not set up"):
        cu.start(world.conn, server_url=URL, notes="")


def test_private_link(world, client, monkeypatch):
    conn = world.conn
    ann, bob = _admin(conn, "ann"), _admin(conn, "bob")
    cu.start(conn, server_url=URL, notes="")
    cu._work()
    mail = next(m for m in world.sent if m["to_addrs"] == ["ann@example.com"])
    path = re.search(re.escape(URL) + r"(/update/\S+)", mail["body"]).group(1)
    page = client.get(path)
    assert page.status_code == 200 and b"ann.exe" in page.data and b"bob" not in page.data
    assert client.get(path + "/download").data == b"EXE " + ann["id"].encode()
    for bad in ("/update/EXAMPLE-LINK", path[:-3] + "zzz", "/update/" + bob["id"]):
        assert client.get(bad).status_code == 404 and client.get(bad + "/download").status_code == 404
    repo.set_admin_status(conn, ann["id"], "revoked")
    assert client.get(path + "/download").status_code == 404
    repo.set_admin_status(conn, ann["id"], "active")
    monkeypatch.setattr(config, "UPDATE_LINK_DAYS", -1)
    assert client.get(path + "/download").status_code == 404


def test_dashboard_buttons_and_status(world, client):
    conn = world.conn
    ann = _admin(conn, "ann")
    assert "/login" in client.post("/updates", data={"action": "start"}).headers["Location"]
    assert client.get("/updates/status").status_code == 302
    config.save_superadmin_credentials("owner", security.hash_password("S3cret!123"))
    client.post("/login", data={"username": "owner", "password": "S3cret!123"})
    repo.set_setting(conn, repo.SETTING_PUBLIC_SERVER_URL, URL)
    repo.set_setting(conn, repo.SETTING_OWNER_NOTIFICATION_EMAIL, "me@example.com")

    assert "Update all clients (1)" in client.get("/").get_data(as_text=True)
    client.post("/updates", data={"action": "test", "notes": "Hello\r\nworld"})
    assert _to(world) == ["me@example.com"] and "Hello\nworld" in world.sent[0]["body"]
    assert _state(conn, ann) == "outdated"

    page = client.post("/updates", data={"action": "start", "notes": "Hi"}, follow_redirects=True).get_data(as_text=True)
    assert "Update started for 1" in page and 'value="stop"' in page
    assert client.get("/updates/status").get_json()["running"] is True
    cu._work()
    assert client.get("/updates/status").get_json()["by_admin"][ann["id"]]["label"] == "Emailed"
    assert "Nobody is waiting" in client.get("/").get_data(as_text=True)


def test_the_worker_thread_itself(world, monkeypatch):
    monkeypatch.setattr(cu, "ensure_worker", REAL_ENSURE_WORKER)
    _admin(world.conn, "ann")
    cu.start(world.conn, server_url=URL, notes="")
    deadline = time.monotonic() + 10
    while cu._worker is not None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert cu._worker is None and _to(world) == ["ann@example.com"]


def test_version_is_read_from_the_program_files():
    import stakbridge

    assert cu.current_version() == stakbridge.__version__


def test_old_database_gets_device_versions(tmp_path):
    path = tmp_path / "old.db"
    db.init_db(path)
    old = sqlite3.connect(path)
    old.execute("ALTER TABLE devices DROP COLUMN app_version")
    old.execute("DROP TABLE client_updates")
    old.commit()
    old.close()
    conn = db.get_connection(path)
    admin = _admin(conn, "ann")
    conn.execute("INSERT INTO devices (id, admin_id, device_fingerprint, first_seen_at, last_seen_at, status) "
                 "VALUES ('d', ?, 'f', 'x', 'x', 'active')", (admin["id"],))
    conn.execute("INSERT INTO telemetry (admin_id, device_id, received_at, app_version) VALUES (?, 'd', 'x', '1.0.1')",
                 (admin["id"],))
    conn.commit()
    conn.close()
    db.init_db(path)
    conn = db.get_connection(path)
    assert conn.execute("SELECT app_version FROM devices").fetchone()[0] == "1.0.1"
    assert conn.execute("SELECT COUNT(*) FROM client_updates").fetchone()[0] == 0
    conn.close()


def test_a_database_hiccup_after_sending_does_not_lose_or_repeat_the_email(world, monkeypatch):
    ann = _admin(world.conn, "ann")
    real, fails = cu._move_once, {"left": 2}

    def flaky(conn, row, from_state, to_state, message):
        if to_state == "emailed" and fails["left"]:
            fails["left"] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real(conn, row, from_state, to_state, message)

    monkeypatch.setattr(cu, "_move_once", flaky)
    monkeypatch.setattr(cu, "DB_RETRY_SECONDS", 0)
    cu.start(world.conn, server_url=URL, notes="")
    cu._work()
    assert _state(world.conn, ann) == "emailed" and len(world.sent) == 1


def test_the_database_allows_reading_while_writing(conn):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
