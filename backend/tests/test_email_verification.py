"""E-mail verification: nobody can submit an enquiry for an address they cannot read."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import Settings
from app.db import EmailVerification, Enquiry
from app.main import create_app

EMAIL = "asha@acme-builders.com"
ENQUIRY = {
    "kind": "demo", "name": "Asha Rao", "email": EMAIL, "company": "Acme Builders", "interest": "anviksha",
    "message": "We want to see Anviksha on our tower inspections next quarter.", "phone": "+91 98765 43210",
    "consent": True, "website": "", "form_elapsed_ms": 12_000,
}


def make_client(tmp_path, monkeypatch, **over):
    mailbox: list[tuple[str, str]] = []
    monkeypatch.setattr("app.routes.verification.send_verification_email", lambda to, code, s: mailbox.append((to, code)))
    settings = Settings(
        app_env="test", database_url=f"sqlite:///{tmp_path / 'v.db'}", smtp_host="smtp.test", cors_origins="http://localhost:5173",
        _env_file=None, **{"otp_resend_seconds": 0, **over},
    )
    c = TestClient(create_app(settings))
    c.mailbox = mailbox
    c.settings = settings
    return c


@pytest.fixture
def client(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as c:
        yield c


def ask(client, email=EMAIL):
    return client.post("/api/email-verification/request", json={"email": email})


def check(client, challenge_id, code):
    return client.post("/api/email-verification/verify", json={"challenge_id": challenge_id, "code": code})


def verify_fully(client, email=EMAIL):
    asked = ask(client, email).json()
    return check(client, asked["challenge_id"], client.mailbox[-1][1]).json()["verification_token"]


def send_enquiry(client, token, **over):
    return client.post("/api/enquiries", json={**ENQUIRY, "email_token": token, **over})


def stored(client):
    with client.app.state.session_factory() as db:
        return db.scalars(select(Enquiry)).all()


# --- the happy path ---------------------------------------------------------------------------------------------

def test_a_code_is_emailed_and_unlocks_exactly_one_enquiry(client):
    asked = ask(client)
    assert asked.status_code == 200
    body = asked.json()
    assert len(body["challenge_id"]) == 32 and body["expires_in"] == 600 and body["resend_after"] == 0
    to, code = client.mailbox[-1]
    assert to == EMAIL and len(code) == 6 and code.isdigit()
    assert "code" not in body and code not in asked.text  # the code goes to the inbox, never back to the page

    ok = check(client, body["challenge_id"], code)
    assert ok.status_code == 200 and ok.json()["email"] == EMAIL
    token = ok.json()["verification_token"]

    first = send_enquiry(client, token)
    assert first.status_code == 201
    second = send_enquiry(client, token, message="A second, different message that tries to reuse the same proof.")
    assert second.status_code == 400 and second.json()["error"]["code"] == "email_not_verified"  # single use
    assert len(stored(client)) == 1


def test_address_is_case_insensitive(client):
    token = verify_fully(client, "Asha@Acme-Builders.COM")
    assert send_enquiry(client, token).status_code == 201


# --- it cannot be skipped ------------------------------------------------------------------------------------------

def test_enquiry_without_a_token_is_rejected(client):
    r = client.post("/api/enquiries", json=ENQUIRY)
    assert r.status_code == 422 and "email_token" in r.json()["error"]["fields"]
    assert stored(client) == []


@pytest.mark.parametrize("token", ["x" * 24, "a-valid-looking-but-unknown-token-0123456789"])
def test_enquiry_with_a_made_up_token_is_rejected(client, token):
    r = send_enquiry(client, token)
    assert r.status_code == 400 and r.json()["error"]["code"] == "email_not_verified"
    assert stored(client) == []


def test_token_for_another_address_is_rejected(client):
    token = verify_fully(client, "someone.else@other-company.com")
    r = send_enquiry(client, token)  # an enquiry for asha@... using someone else's proof
    assert r.status_code == 400 and r.json()["error"]["code"] == "email_not_verified"
    assert r.json()["error"]["fields"]["email"]
    assert stored(client) == []


def test_requesting_a_code_is_not_enough(client):
    asked = ask(client).json()  # code asked for but never typed back: there is no token to send
    assert asked["challenge_id"]
    r = send_enquiry(client, "y" * 30)
    assert r.status_code == 400 and r.json()["error"]["code"] == "email_not_verified"


def test_the_challenge_id_is_not_a_token(client):
    asked = ask(client).json()
    check(client, asked["challenge_id"], client.mailbox[-1][1])
    r = send_enquiry(client, asked["challenge_id"])  # the id the page holds is not the proof
    assert r.status_code == 400 and r.json()["error"]["code"] == "email_not_verified"


def test_verification_expires(client):
    token = verify_fully(client)
    with client.app.state.session_factory() as db:
        row = db.scalar(select(EmailVerification))
        row.verified_at = datetime.now(timezone.utc) - timedelta(seconds=client.settings.verified_token_ttl_seconds + 5)
        db.commit()
    r = send_enquiry(client, token)
    assert r.status_code == 400 and r.json()["error"]["code"] == "email_verification_expired"
    assert stored(client) == []


def test_a_failed_enquiry_does_not_use_up_the_verification(client):
    token = verify_fully(client)
    bad = send_enquiry(client, token, message="too short")
    assert bad.status_code == 422
    assert send_enquiry(client, token).status_code == 201  # still usable once the form is fixed


# --- guessing the code ---------------------------------------------------------------------------------------------

def test_wrong_codes_are_counted_then_the_code_is_burned(client):
    asked = ask(client).json()
    real = client.mailbox[-1][1]
    wrong = "000000" if real != "000000" else "111111"
    messages = []
    for _ in range(client.settings.otp_max_attempts):
        r = check(client, asked["challenge_id"], wrong)
        assert r.status_code == 400
        messages.append(r.json()["error"]["code"])
    assert messages[:-1] == ["invalid_code"] * (len(messages) - 1) and messages[-1] == "too_many_attempts"
    again = check(client, asked["challenge_id"], real)  # the right code no longer works either
    assert again.status_code == 400 and again.json()["error"]["code"] == "too_many_attempts"


def test_wrong_code_tells_how_many_attempts_are_left(client):
    asked = ask(client).json()
    wrong = "000000" if client.mailbox[-1][1] != "000000" else "111111"
    r = check(client, asked["challenge_id"], wrong)
    assert r.json()["error"]["message"] == "That code is not correct. 4 attempts left."


def test_a_code_works_once(client):
    asked = ask(client).json()
    code = client.mailbox[-1][1]
    assert check(client, asked["challenge_id"], code).status_code == 200
    assert check(client, asked["challenge_id"], code).status_code == 400


def test_an_expired_code_is_refused(client):
    asked = ask(client).json()
    with client.app.state.session_factory() as db:
        row = db.scalar(select(EmailVerification))
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    r = check(client, asked["challenge_id"], client.mailbox[-1][1])
    assert r.status_code == 400 and r.json()["error"]["code"] == "code_expired"


def test_a_new_code_replaces_the_old_one(client):
    first = ask(client).json()
    first_code = client.mailbox[-1][1]
    second = ask(client).json()
    assert check(client, first["challenge_id"], first_code).status_code == 400
    assert check(client, second["challenge_id"], client.mailbox[-1][1]).status_code == 200


@pytest.mark.parametrize("code", ["12345", "1234567", "abcdef", "12 456", ""])
def test_codes_that_are_not_six_digits_are_rejected_early(client, code):
    asked = ask(client).json()
    assert check(client, asked["challenge_id"], code).status_code == 422


def test_unknown_challenge_gives_the_same_answer_as_an_old_one(client):
    r = check(client, "0" * 32, "123456")
    assert r.status_code == 400 and r.json()["error"]["code"] == "code_expired"


def test_codes_are_stored_hashed(client):
    asked = ask(client).json()
    code = client.mailbox[-1][1]
    token = check(client, asked["challenge_id"], code).json()["verification_token"]
    with client.app.state.session_factory() as db:
        row = db.scalar(select(EmailVerification))
        assert code not in (row.code_hash, row.token_hash) and token != row.token_hash
        assert len(row.code_hash) == 64 and len(row.token_hash) == 64


# --- limits on asking for codes ------------------------------------------------------------------------------------

def test_resend_cooldown(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, otp_resend_seconds=60) as c:
        assert ask(c).status_code == 200
        r = ask(c)
        assert r.status_code == 429 and r.json()["error"]["code"] == "too_soon" and int(r.headers["Retry-After"]) > 0
        assert ask(c, "someone.else@other-company.com").status_code == 200  # another address is not held up


def test_codes_per_address_per_hour(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, otp_max_per_hour=3) as c:
        assert [ask(c).status_code for _ in range(3)] == [200, 200, 200]
        r = ask(c)
        assert r.status_code == 429 and r.headers["Retry-After"] == "3600"


def test_code_requests_per_ip(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, otp_requests_per_ip=3) as c:
        codes = [ask(c, f"person{i}@company{i}.com").status_code for i in range(4)]
        assert codes == [200, 200, 200, 429]


def test_code_checks_per_ip(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, otp_verifies_per_ip=3, otp_max_attempts=100) as c:
        asked = ask(c).json()
        results = [check(c, asked["challenge_id"], "000000").status_code for _ in range(4)]
        assert results[-1] == 429


def test_free_mail_addresses_are_refused_up_front(client):
    r = ask(client, "someone@gmail.com")
    assert r.status_code == 422 and r.json()["error"]["fields"]["email"]
    assert client.mailbox == []


def test_a_bad_address_is_a_validation_error(client):
    assert ask(client, "not-an-email").status_code == 422
    assert client.mailbox == []


# --- the e-mail itself and failure modes ---------------------------------------------------------------------------

def test_smtp_failure_leaves_nothing_behind_and_can_be_retried(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as c:
        def boom(to, code, s):
            raise OSError("smtp down")

        monkeypatch.setattr("app.routes.verification.send_verification_email", boom)
        r = ask(c)
        assert r.status_code == 503 and r.json()["error"]["code"] == "verification_unavailable"
        with c.app.state.session_factory() as db:
            assert db.scalars(select(EmailVerification)).all() == []  # the unsent code is not left to be guessed
        monkeypatch.setattr("app.routes.verification.send_verification_email", lambda to, code, s: c.mailbox.append((to, code)))
        assert ask(c).status_code == 200


def test_production_without_smtp_refuses_rather_than_skipping_the_check(tmp_path, monkeypatch):
    settings = Settings(
        app_env="production", ip_hash_salt="x" * 32, database_url=f"sqlite:///{tmp_path / 'p.db'}", smtp_host=None,
        cors_origins="http://localhost:5173", _env_file=None,
    )
    with TestClient(create_app(settings)) as c:
        r = c.post("/api/email-verification/request", json={"email": EMAIL})
        assert r.status_code == 503
        # and the enquiry endpoint still insists on a token, so there is no way around it
        assert c.post("/api/enquiries", json=ENQUIRY).status_code == 422


def test_development_without_smtp_logs_the_code(tmp_path, capsys):
    settings = Settings(app_env="development", database_url=f"sqlite:///{tmp_path / 'd.db'}", smtp_host=None, otp_resend_seconds=0, _env_file=None)
    with TestClient(create_app(settings)) as c:
        assert c.post("/api/email-verification/request", json={"email": EMAIL}).status_code == 200
    out = capsys.readouterr().out
    assert "DEV ONLY" in out and EMAIL in out


def test_the_email_text(monkeypatch):
    from app.notify import send_verification_email

    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout): sent.append(("connect", host, port))
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def ehlo(self): sent.append(("ehlo",))
        def starttls(self, context=None): sent.append(("starttls",))
        def login(self, u, p): sent.append(("login", u))
        def send_message(self, msg): sent.append(("message", msg))

    monkeypatch.setattr("app.notify.smtplib.SMTP", FakeSMTP)
    s = Settings(smtp_host="mail.test", smtp_username="user", smtp_password="pw", notify_from="SiteSureLabs <noreply@sitesurelabs.com>", _env_file=None)
    send_verification_email("a@acme.com", "482913", s)
    msg = next(x[1] for x in sent if x[0] == "message")
    assert msg["To"] == "a@acme.com" and msg["From"].endswith("<noreply@sitesurelabs.com>") and msg["Message-ID"]
    assert "482913" in msg["Subject"] and "482913" in msg.get_body(("plain",)).get_content() and "10 minutes" in msg.get_body(("plain",)).get_content()
    html = msg.get_body(("html",)).get_content()
    assert "482913" in html and "sitesurelabs.com" in html  # the same message, readable in any mail app
    assert msg["Auto-Submitted"] == "auto-generated" and msg["Date"]
    assert ("starttls",) in sent and ("login", "user") in sent
