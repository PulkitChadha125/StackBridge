"""WhatsApp number of an Admin: the app's "I've sent it", and the SuperAdmin entering the number."""

import sqlite3
from datetime import date, timedelta

import pytest

from superadmin_panel import config, db, repositories as repo, security


def _login(client):
    config.save_superadmin_credentials("owner", security.hash_password("S3cret!123"))
    client.post("/login", data={"username": "owner", "password": "S3cret!123"})


def _admin(sa_app, username="trial_joe", trial=True, days=7):
    with sa_app.app_context():
        conn = db.get_db()
        admin = repo.create_admin(conn, name=username, username=username,
                                  password_hash=security.hash_password("Pass-word-1"),
                                  expiry_date=(date.today() + timedelta(days=days)).isoformat(),
                                  signup_source="trial_signup" if trial else None, must_change_password=False)
        return admin


def _get(sa_app, admin_id):
    with sa_app.app_context():
        return repo.get_admin(db.get_db(), admin_id)


@pytest.mark.parametrize("raw, expected", [
    ("+91 82733 66104", "+918273366104"),
    ("918273366104", "+918273366104"),
    ("+91-8273-366104", "+918273366104"),
    ("0091 8273366104", "+918273366104"),
    ("+1 (415) 555-0123", "+14155550123"),
    ("08273366104", None),  # no country code
    ("12345", None),
    ("+91 82733 abc", None),
    ("", None),
    ("1234567890123456", None),
])
def test_normalize_phone(raw, expected):
    assert repo.normalize_phone(raw) == expected


def test_old_database_gets_the_phone_columns(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("""CREATE TABLE admins (id TEXT PRIMARY KEY, name TEXT NOT NULL, username TEXT NOT NULL UNIQUE,
                   password_hash TEXT NOT NULL, must_change_password INTEGER NOT NULL DEFAULT 1,
                   expiry_date TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active',
                   allowed_installations INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, notes TEXT)""")
    old.execute("INSERT INTO admins (id, name, username, password_hash, expiry_date, created_at) "
                "VALUES ('a1', 'A', 'a', 'h', '2030-01-01', '2026-01-01')")
    old.commit()
    old.close()
    db.init_db(path)
    conn = db.get_connection(path)
    row = dict(conn.execute("SELECT * FROM admins").fetchone())
    conn.close()
    assert row["phone"] is None and row["phone_verified_at"] is None and row["phone_sent_at"] is None
    assert row["phone_bonus_at"] is None and row["name"] == "A"


def test_login_answers_carry_the_phone_fields_and_phone_sent_records_it(client, sa_app):
    admin = _admin(sa_app)
    res = client.post("/api/auth/login", json={"username": "trial_joe", "password": "Pass-word-1",
                                               "device_fingerprint": "fp-1"})
    body = res.get_json()
    assert res.status_code == 200
    assert body["phone_verified"] is False and body["phone_sent"] is False
    assert body["is_trial"] is True and body["phone_bonus_days"] == config.PHONE_TRIAL_BONUS_DAYS

    assert client.post("/api/auth/phone-sent", json={"token": "nope"}).status_code == 401
    res = client.post("/api/auth/phone-sent", json={"token": body["token"]})
    assert res.status_code == 200 and res.get_json()["phone_sent"] is True
    first = _get(sa_app, admin["id"])["phone_sent_at"]
    client.post("/api/auth/phone-sent", json={"token": body["token"]})
    assert _get(sa_app, admin["id"])["phone_sent_at"] == first  # the first time is kept

    refreshed = client.post("/api/auth/refresh", json={"token": body["token"]}).get_json()
    assert refreshed["phone_sent"] is True and refreshed["license_valid"] is True


def test_paid_admin_gets_no_bonus_offer(client, sa_app):
    _admin(sa_app, "paid_ann", trial=False)
    body = client.post("/api/auth/login", json={"username": "paid_ann", "password": "Pass-word-1",
                                                "device_fingerprint": "fp-2"}).get_json()
    assert body["is_trial"] is False and body["phone_bonus_days"] == 0


def test_panel_saves_the_number_and_gives_the_trial_bonus_once(client, sa_app):
    _login(client)
    admin = _admin(sa_app, days=2)
    url = f"/admins/{admin['id']}/phone"

    res = client.post(url, data={"action": "save", "phone": "8273366104"}, follow_redirects=True)
    assert b"country code" in res.data and _get(sa_app, admin["id"])["phone"] is None

    res = client.post(url, data={"action": "save", "phone": "+91 98765 43210", "give_bonus": "1"},
                      follow_redirects=True)
    after = _get(sa_app, admin["id"])
    assert after["phone"] == "+919876543210" and after["phone_verified_at"] and after["phone_bonus_at"]
    assert after["expiry_date"] == (date.today() + timedelta(days=2 + config.PHONE_TRIAL_BONUS_DAYS)).isoformat()
    assert b"Trial extended" in res.data

    # Correcting the number, or removing and adding it again, never gives the bonus twice.
    client.post(url, data={"action": "save", "phone": "+91 98765 43211", "give_bonus": "1"})
    client.post(url, data={"action": "remove"})
    removed = _get(sa_app, admin["id"])
    assert removed["phone"] is None and removed["phone_verified_at"] is None and removed["phone_sent_at"] is None
    client.post(url, data={"action": "save", "phone": "+91 98765 43211", "give_bonus": "1"})
    assert _get(sa_app, admin["id"])["expiry_date"] == after["expiry_date"]

    page = client.get(f"/admins/{admin['id']}")
    assert b"+919876543211" in page.data and b"already given" in page.data
    assert b"+919876543211" in client.get("/").data


def test_an_expired_trial_is_extended_from_today(client, sa_app):
    _login(client)
    admin = _admin(sa_app, days=-5)
    client.post(f"/admins/{admin['id']}/phone", data={"action": "save", "phone": "+447700900123", "give_bonus": "1"})
    expected = (date.today() + timedelta(days=config.PHONE_TRIAL_BONUS_DAYS)).isoformat()
    assert _get(sa_app, admin["id"])["expiry_date"] == expected


def test_one_number_belongs_to_one_admin(client, sa_app):
    _login(client)
    first = _admin(sa_app, "first_one")
    second = _admin(sa_app, "second_one")
    client.post(f"/admins/{first['id']}/phone", data={"action": "save", "phone": "+91 98765 43210"})
    res = client.post(f"/admins/{second['id']}/phone", data={"action": "save", "phone": "919876543210"},
                      follow_redirects=True)
    assert b"already belongs" in res.data and _get(sa_app, second["id"])["phone"] is None


def test_panel_phone_route_needs_the_superadmin(client, sa_app):
    admin = _admin(sa_app)
    res = client.post(f"/admins/{admin['id']}/phone", data={"action": "save", "phone": "+919876543210"})
    assert res.status_code == 302 and "/login" in res.headers["Location"]
    assert _get(sa_app, admin["id"])["phone"] is None


def test_trial_pages_show_the_contact_details(client, sa_app):
    page = client.get("/trial").data
    assert b"hello@thinkstak.com" in page and b"+91 82733 66104" in page and b"https://wa.me/918273366104" in page

    with sa_app.app_context():
        conn = db.get_db()
        repo.set_setting(conn, repo.SETTING_SUPPORT_EMAIL, "help@example.com")
        repo.set_setting(conn, repo.SETTING_SUPPORT_WHATSAPP_URL, "https://wa.me/14155550123")
    page = client.get("/trial").data
    assert b"help@example.com" in page and b"+14155550123" in page
