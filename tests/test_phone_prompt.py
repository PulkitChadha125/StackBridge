"""The app's skippable "Get help on WhatsApp" pop-up and the Contact us details, against the real panel."""

from superadmin_panel import repositories as repo
from stakbridge.licensing.contact import contact_out, display_phone, phone_message, whatsapp_digits, whatsapp_link

from test_licensing import panel, start_app  # noqa: F401  (pytest fixtures)


def test_contact_helpers():
    assert whatsapp_digits("https://wa.me/918273366104") == "918273366104"
    assert whatsapp_digits("https://api.whatsapp.com/send?phone=+14155550123") == "14155550123"
    assert whatsapp_digits("https://example.com") is None and whatsapp_digits(None) is None
    assert display_phone("918273366104") == "+91 82733 66104"
    assert display_phone("14155550123") == "+14155550123"
    assert contact_out({"email": "hello@thinkstak.com", "whatsapp_url": "https://wa.me/918273366104"}) == {
        "email": "hello@thinkstak.com", "whatsappUrl": "https://wa.me/918273366104", "phone": "+91 82733 66104"}
    link = whatsapp_link("918273366104", phone_message("joe_1"))
    assert link.startswith("https://wa.me/918273366104?text=") and "joe_1" in link and " " not in link


def test_trial_is_asked_until_sent_and_later_waits_for_the_next_start(panel, start_app):
    admin = panel.create_admin("joe_trial", signup_source="trial_signup")
    app = start_app()
    session = app.get("/session").json()
    assert session["contact"]["phone"] == "+91 82733 66104"  # Contact us works before signing in
    assert app.login("joe_trial").status_code == 200

    licence = app.get("/license").json()
    assert licence["askPhone"] is True and licence["isTrial"] is True and licence["phoneBonusDays"] == 3
    prompt = app.get("/license/phone").json()
    assert prompt["link"].startswith("https://wa.me/918273366104?text=") and "joe_trial" in prompt["link"]
    assert prompt["qrSvg"].startswith("<svg") and prompt["to"] == "+91 82733 66104" and prompt["bonusDays"] == 3

    # Later: not asked again on this run; the copier and licence are untouched.
    assert app.post("/license/phone/later").status_code == 200
    licence = app.get("/license").json()
    assert licence["askPhone"] is False and licence["valid"] is True

    # Signing in again (or opening StakBridge again) asks again.
    assert app.login("joe_trial").status_code == 200
    assert app.get("/license").json()["askPhone"] is True

    res = app.post("/license/phone/sent")
    assert res.status_code == 200 and res.json()["phoneSent"] is True and res.json()["askPhone"] is False
    assert panel.run(repo.get_admin, admin["id"])["phone_sent_at"]

    app.client.__exit__(None, None, None)
    again = start_app()  # StakBridge opened again: the sign-in is kept and nothing is asked
    assert again.licensing.signed_in and again.licensing.status()["askPhone"] is False


def test_verified_number_is_never_asked_and_closing_without_sending_asks_again(panel, start_app):
    admin = panel.create_admin("paid_ann")
    app = start_app()
    app.login("paid_ann")
    assert app.get("/license").json()["askPhone"] is True
    assert app.get("/license/phone").json()["bonusDays"] == 0  # not a trial: no reward promised
    app.post("/license/phone/later")
    app.client.__exit__(None, None, None)

    again = start_app()
    assert again.licensing.status()["askPhone"] is True  # Later lasts only until StakBridge is opened again
    panel.run(repo.update_admin, admin["id"], phone="+919876543210", phone_verified_at=repo.now_iso())
    again.licensing.check()
    assert again.licensing.status()["askPhone"] is False and again.licensing.status()["phoneVerified"] is True


def test_never_asked_offline_or_by_an_older_server(panel, start_app):
    panel.create_admin("off_line")
    app = start_app()
    app.login("off_line")
    panel.online = False
    app.licensing.check()  # offline grace: still valid, but don't nag
    status = app.licensing.status()
    assert status["valid"] is True and status["askPhone"] is False
    res = app.post("/license/phone/sent")
    assert res.status_code == 503  # the pop-up shows the error; nothing else changes
    panel.online = True

    # An older licence server sends none of the phone fields: never asked.
    for key in ("phone_verified", "phone_sent", "is_trial", "phone_bonus_days"):
        app.licensing._state.pop(key, None)
    app.licensing.last_check = {"valid": True, "reason": "live", "message": None}
    assert app.licensing.status()["askPhone"] is False


def test_phone_endpoints_need_a_sign_in_and_the_ui_header(panel, start_app):
    panel.create_admin("hdr_test")
    app = start_app()
    assert app.get("/license/phone").status_code == 401
    app.login("hdr_test")
    assert app.client.post("/v1/license/phone/later").status_code == 403  # no X-StakBridge-UI header
    assert app.client.post("/v1/license/phone/sent").status_code == 403


def test_qr_code_scales_with_the_page():
    """Without a viewBox the page cut the code off at its CSS size, and no phone could read it."""
    from stakbridge.licensing.contact import qr_svg

    tag = qr_svg("https://wa.me/918273366104?text=Hi").split(">")[0]
    assert "viewBox=" in tag and "width=" not in tag and "height=" not in tag
