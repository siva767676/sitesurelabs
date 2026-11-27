from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select, text

from app.config import Settings
from app.db import Enquiry, make_session_factory
from app.main import create_app

VALID = {
    "kind": "demo",
    "name": "Asha Rao",
    "email": "asha@acme-builders.com",
    "company": "Acme Builders",
    "interest": "anviksha",
    "message": "We want to see Anviksha on our tower inspections next quarter.",
    "phone": "+91 98765 43210",
    "consent": True,
    "website": "",
    "form_elapsed_ms": 12_000,
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    # Codes are "e-mailed" into client.mailbox instead of over SMTP. The limits for asking for codes are lifted here;
    # test_email_verification.py covers them.
    mailbox: list[tuple[str, str]] = []
    monkeypatch.setattr("app.routes.verification.send_verification_email", lambda to, code, s: mailbox.append((to, code)))
    settings = Settings(
        app_env="test", database_url=f"sqlite:///{tmp_path / 'test.db'}", admin_token="secret-token", rate_limit_max=3,
        cors_origins="http://localhost:5173", smtp_host="smtp.test", otp_resend_seconds=0, otp_max_per_hour=1000,
        otp_requests_per_ip=1000, otp_verifies_per_ip=1000, _env_file=None,
    )
    with TestClient(create_app(settings)) as c:
        c.mailbox = mailbox
        yield c


def attach_mailbox(c, monkeypatch):
    """For tests that build their own app: route the e-mailed codes into c.mailbox."""
    c.mailbox = []
    monkeypatch.setattr("app.routes.verification.send_verification_email", lambda to, code, s: c.mailbox.append((to, code)))
    return c


def verified_token(client, email=VALID["email"]):
    """Ask for a code, read it from the fake mailbox, type it back: the visitor's whole verification, in one call."""
    asked = client.post("/api/email-verification/request", json={"email": email})
    if asked.status_code != 200:
        return "x" * 24  # an address the server will not verify (bad or free): the enquiry is rejected for its own reasons
    code = client.mailbox[-1][1]
    done = client.post("/api/email-verification/verify", json={"challenge_id": asked.json()["challenge_id"], "code": code})
    assert done.status_code == 200
    return done.json()["verification_token"]


def post(client, **over):
    if "email_token" not in over:
        over["email_token"] = verified_token(client, over.get("email", VALID["email"]))
    return client.post("/api/enquiries", json={**VALID, **over})


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["database"] is True


def test_valid_enquiry_is_stored_and_listed(client):
    r = post(client)
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "received" and body["id"].startswith("SSL-")

    listed = client.get("/api/admin/enquiries", headers={"Authorization": "Bearer secret-token"})
    assert listed.status_code == 200
    rows = listed.json()
    assert len(rows) == 1 and rows[0]["email"] == "asha@acme-builders.com" and rows[0]["id"] == body["id"]
    assert "ip_hash" not in rows[0]


@pytest.mark.parametrize("interest", ["anviksha", "sitevision", "digi-reco", "parichay", "custom-ai", "other"])
def test_every_product_can_be_the_interest(client, interest):
    r = post(client, interest=interest, message=f"We would like to talk about {interest} for our sites.")
    assert r.status_code == 201
    rows = client.get("/api/admin/enquiries", headers={"Authorization": "Bearer secret-token"}).json()
    assert rows[0]["interest"] == interest


def test_duplicate_submission_is_idempotent(client):
    a, b = post(client), post(client)
    assert a.status_code == b.status_code == 201 and a.json()["id"] == b.json()["id"]
    rows = client.get("/api/admin/enquiries", headers={"Authorization": "Bearer secret-token"}).json()
    assert len(rows) == 1


def test_validation_errors_are_per_field(client):
    r = post(client, name="A", message="too short", email="not-an-email")
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_error"
    assert {"name", "message", "email"} <= set(err["fields"])


def test_consent_required(client):
    assert post(client, consent=False).status_code == 422


def test_free_email_rejected(client):
    r = post(client, email="someone@gmail.com")
    assert r.status_code == 422 and r.json()["error"]["fields"]["email"]


def test_honeypot_rejected_and_not_stored(client):
    r = post(client, website="http://spam.example")
    assert r.status_code == 400 and r.json()["error"]["code"] == "spam_detected"
    assert client.get("/api/admin/enquiries", headers={"Authorization": "Bearer secret-token"}).json() == []


def test_too_fast_rejected(client):
    r = post(client, form_elapsed_ms=300)
    assert r.status_code == 400 and r.json()["error"]["code"] == "spam_detected"


def test_too_many_links_rejected(client):
    r = post(client, message="see http://a.com http://b.com http://c.com http://d.com for details please")
    assert r.status_code == 422 and "message" in r.json()["error"]["fields"]


def test_rate_limit(client):
    for i in range(3):
        assert post(client, message=f"Distinct enquiry number {i} about site inspections.").status_code == 201
    r = post(client, message="One more distinct enquiry about a different topic.")
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rate_limited" and int(r.headers["Retry-After"]) > 0


def test_unknown_fields_rejected(client):
    assert post(client, is_admin=True).status_code == 422


def test_admin_requires_token(client):
    assert client.get("/api/admin/enquiries").status_code == 401
    assert client.get("/api/admin/enquiries", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_admin_disabled_without_token(tmp_path):
    s = Settings(app_env="test", database_url=f"sqlite:///{tmp_path / 'x.db'}", _env_file=None)
    with TestClient(create_app(s)) as c:
        assert c.get("/api/admin/enquiries", headers={"Authorization": "Bearer anything"}).status_code == 404


def test_not_found_uses_error_shape(client):
    r = client.get("/api/nope")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_cors_preflight(client):
    r = client.options("/api/enquiries", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "http://localhost:5173"
    bad = client.options("/api/enquiries", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in bad.headers


# ---------------------------------------------------------------- SQLite


def test_timestamps_come_back_in_utc(client):
    post(client)
    created = client.get("/api/admin/enquiries", headers={"Authorization": "Bearer secret-token"}).json()[0]["created_at"]
    assert datetime.fromisoformat(created).utcoffset() == timedelta(0)


def test_duplicates_only_count_within_24_hours(client):
    first = post(client).json()["id"]
    with client.app.state.session_factory() as db:  # age the stored enquiry past the window
        db.get(Enquiry, first).created_at = datetime.now(timezone.utc) - timedelta(hours=25)
        db.commit()
    assert post(client).json()["id"] != first


def test_database_file_and_folder_are_created_in_wal_mode(tmp_path):
    path = tmp_path / "new" / "folder" / "enquiries.db"
    settings = Settings(app_env="test", database_url=f"sqlite:///{path}", _env_file=None)
    with TestClient(create_app(settings)) as c:
        assert c.get("/api/health").json()["database"] is True
        with c.app.state.session_factory() as db:
            assert db.execute(text("PRAGMA journal_mode")).scalar() == "wal"
    assert path.is_file()


def test_concurrent_writers_do_not_lock_each_other_out(tmp_path):
    factory = make_session_factory(f"sqlite:///{tmp_path / 'busy.db'}")

    def write(i: int) -> None:
        with factory() as db:
            db.add(Enquiry(id=f"SSL-{i:08X}", kind="demo", name="N", email="n@acme.example", company="Acme", interest="other", message="m", content_hash=str(i), ip_hash="h"))
            db.commit()

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(48)))
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(Enquiry)) == 48


def test_notification_outcome_is_saved_on_the_enquiry(tmp_path, monkeypatch):
    # httpx refuses an ftp:// webhook at once, so delivery fails; the background task records that on the stored row
    settings = Settings(app_env="test", database_url=f"sqlite:///{tmp_path / 'n.db'}", webhook_url="ftp://127.0.0.1/hook", smtp_host="smtp.test", otp_resend_seconds=0, _env_file=None)
    with TestClient(create_app(settings)) as c:
        attach_mailbox(c, monkeypatch)
        ref = post(c).json()["id"]
        with c.app.state.session_factory() as db:
            row = db.get(Enquiry, ref)
            assert row is not None and row.notified is False and (row.notify_error or "").startswith("webhook:")


def test_in_memory_database(monkeypatch):
    settings = Settings(app_env="test", database_url="sqlite://", admin_token="t", smtp_host="smtp.test", otp_resend_seconds=0, _env_file=None)
    with TestClient(create_app(settings)) as c:
        attach_mailbox(c, monkeypatch)
        assert post(c).status_code == 201
        assert len(c.get("/api/admin/enquiries", headers={"Authorization": "Bearer t"}).json()) == 1


@pytest.mark.parametrize("url", ["postgresql+psycopg://user:pass@localhost:5432/sitesurelabs", "mysql://user:pass@localhost/sitesurelabs"])
def test_only_sqlite_is_accepted(url):
    with pytest.raises(ValidationError, match="SQLite"):
        Settings(database_url=url, _env_file=None)


@pytest.mark.parametrize("junk", ["# server secret, only if you use Turnstile", "   # note", "", "   "])
def test_comment_text_or_blank_does_not_switch_on_turnstile_or_admin(junk, tmp_path):
    # `KEY=      # note` in a .env reaches the API as "# note"; that must not enable the bot check or the admin API.
    s = Settings(app_env="test", database_url=f"sqlite:///{tmp_path / 't.db'}", turnstile_secret_key=junk, admin_token=junk)
    assert s.turnstile_secret_key is None
    assert s.admin_token is None


def test_real_turnstile_and_admin_values_are_kept(tmp_path):
    s = Settings(app_env="test", database_url=f"sqlite:///{tmp_path / 't.db'}", turnstile_secret_key="0x4AAAAAAAreal", admin_token="a-long-random-token")
    assert s.turnstile_secret_key == "0x4AAAAAAAreal"
    assert s.admin_token == "a-long-random-token"


# --- the contact form's fields: phone in, budget / timeline / other enquiry types out, 500 characters ---------------

@pytest.mark.parametrize("phone", ["+91 98765 43210", "098765 43210", "(040) 2345 6789", "+1 (415) 555-0132", "98765-43210", "  +91   98765 43210  "])
def test_valid_phone_numbers_are_accepted_and_stored(client, phone):
    r = post(client, phone=phone)
    assert r.status_code == 201
    row = client.get("/api/admin/enquiries", headers={"Authorization": "Bearer secret-token"}).json()[0]
    assert row["phone"] == " ".join(phone.split())  # stored tidy: single spaces, no padding


@pytest.mark.parametrize("phone", ["", "   ", "12345", "abc", "phone: 98765 43210", "98765 43210 ext 5", "9" * 16, "++91 98765 43210", "98765 43210; DROP TABLE enquiries"])
def test_bad_phone_numbers_are_rejected(client, phone):
    r = post(client, phone=phone)
    assert r.status_code == 422 and "phone" in r.json()["error"]["fields"]


def test_phone_is_required(client):
    body = {**VALID}
    body.pop("phone")
    body["email_token"] = verified_token(client)
    r = client.post("/api/enquiries", json=body)
    assert r.status_code == 422 and r.json()["error"]["fields"]["phone"]


def test_message_limit_is_500_characters(client):
    ok = post(client, message="a" * 500)
    assert ok.status_code == 201
    too_long = post(client, message="b" * 501)
    assert too_long.status_code == 422 and "message" in too_long.json()["error"]["fields"]
    assert post(client, message="short").status_code == 422  # the 20-character minimum is unchanged


@pytest.mark.parametrize("extra", [{"budget": "small"}, {"timeline": "asap"}, {"budget": "", "timeline": ""}])
def test_budget_and_timeline_are_no_longer_accepted(client, extra):
    r = post(client, **extra)
    assert r.status_code == 422


@pytest.mark.parametrize("kind", ["project", "general", "other", ""])
def test_only_demo_requests_are_accepted(client, kind):
    assert post(client, kind=kind).status_code == 422


def test_database_made_before_the_phone_field_is_upgraded_in_place(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE enquiries (
            id VARCHAR(24) NOT NULL PRIMARY KEY, created_at DATETIME NOT NULL, kind VARCHAR(16) NOT NULL, name VARCHAR(120) NOT NULL,
            email VARCHAR(254) NOT NULL, company VARCHAR(160) NOT NULL, interest VARCHAR(32) NOT NULL, message TEXT NOT NULL,
            budget VARCHAR(16) NOT NULL, timeline VARCHAR(16) NOT NULL, content_hash VARCHAR(64) NOT NULL, ip_hash VARCHAR(64) NOT NULL,
            user_agent VARCHAR(300) NOT NULL, notified BOOLEAN NOT NULL, notify_error TEXT
        );
        INSERT INTO enquiries VALUES ('SSL-OLD00001', '2026-11-01 09:00:00', 'general', 'Old Customer', 'old@legacy-co.com', 'Legacy Co',
            'other', 'An enquiry stored before the phone field existed.', 'small', 'asap', 'h', 'i', 'ua', 1, NULL);
        """
    )
    con.commit()
    con.close()

    settings = Settings(app_env="test", database_url=f"sqlite:///{path}", admin_token="secret-token", _env_file=None)
    with TestClient(create_app(settings)) as c:
        rows = c.get("/api/admin/enquiries", headers={"Authorization": "Bearer secret-token"}).json()
        assert len(rows) == 1 and rows[0]["id"] == "SSL-OLD00001" and rows[0]["phone"] == ""  # kept, with an empty phone
    with TestClient(create_app(settings)):  # starting again must not try to add the column twice
        pass
    con = sqlite3.connect(path)
    assert [r[1] for r in con.execute("PRAGMA table_info(enquiries)")].count("phone") == 1
    con.close()


@pytest.mark.parametrize("interest", ["progress-tracker", "robotic-dog"])
def test_products_in_development_are_not_offered_as_an_interest(client, interest):
    r = post(client, interest=interest)
    assert r.status_code == 422 and "interest" in r.json()["error"]["fields"]


@pytest.mark.parametrize("name", ["1234", "--", "A", "!!", "12"])
def test_a_name_needs_letters(client, name):
    r = post(client, name=name)
    assert r.status_code == 422 and "name" in r.json()["error"]["fields"]


@pytest.mark.parametrize("name", ["Li", "Asha Rao", "Siva Sathivada", "José Álvarez", "Ananya K."])
def test_ordinary_names_are_accepted(client, name):
    assert post(client, name=name).status_code == 201


@pytest.mark.parametrize("company", ["--", "!!", " . "])
def test_a_company_needs_letters_or_digits(client, company):
    r = post(client, company=company)
    assert r.status_code == 422 and "company" in r.json()["error"]["fields"]


@pytest.mark.parametrize("company", ["3M", "Acme Builders", "L&T"])
def test_ordinary_company_names_are_accepted(client, company):
    assert post(client, company=company).status_code == 201


@pytest.mark.parametrize("missing", ["name", "email", "company", "phone", "interest", "message", "consent"])
def test_every_field_is_required(client, missing):
    body = {**VALID, "email_token": verified_token(client)}
    body.pop(missing)
    r = client.post("/api/enquiries", json=body)
    assert r.status_code == 422 and missing in r.json()["error"]["fields"]
