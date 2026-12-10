"""Route tests for sign up, log in, profile and incident reports.

These run the real blueprints against small in-memory collections, so no
MongoDB, SMTP server or street graph is needed.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
from bson.objectid import ObjectId
from flask import Flask

from accounts import TokenSigner, create_accounts_blueprint
from reports import create_reports_blueprint

SECRET = "test-secret-that-is-long-enough-for-hs256"


class FakeCollection:
    def __init__(self):
        self.docs = []

    @staticmethod
    def _matches(doc, query):
        return all(doc.get(k) == v for k, v in query.items())

    def find_one(self, query):
        return next((dict(d) for d in self.docs if self._matches(d, query)), None)

    def insert_one(self, doc):
        doc = dict(doc)
        doc.setdefault("_id", ObjectId())
        self.docs.append(doc)
        return SimpleNamespace(inserted_id=doc["_id"])

    def update_one(self, query, update):
        for doc in self.docs:
            if self._matches(doc, query):
                doc.update(update["$set"])
                return


def make_env(alerts_on=True, delivers=True, limiter=None):
    db = SimpleNamespace(users=FakeCollection(), incident_reports=FakeCollection())
    mail, rescored = [], []
    signer = TokenSigner(SECRET, 3600)

    def send_email(to, subject, body):
        mail.append((to, subject, body))
        return bool(to) and delivers

    app = Flask(__name__)
    app.register_blueprint(create_accounts_blueprint(db.users, signer, send_email, limiter=limiter))
    app.register_blueprint(create_reports_blueprint(
        db, signer,
        classify=lambda text: "ASSAULT",
        rescore=lambda lon, lat, kind: rescored.append((lon, lat, kind)),
        send_email=send_email,
        run_later=lambda task: task(),
        alerts_enabled=lambda: alerts_on,
        limiter=limiter,
    ))
    return SimpleNamespace(client=app.test_client(), db=db, mail=mail, rescored=rescored, signer=signer)


@pytest.fixture
def env():
    return make_env()


def sign_up(client, email="ana@example.com", password="pw-123456", contact_email="kim@example.com"):
    return client.post("/signup", json={
        "email": email, "password": password, "name": "Ana",
        "emergency_contact": {"name": "Kim", "email": contact_email},
    })


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_signup_then_login_and_me(env):
    res = sign_up(env.client)
    assert res.status_code == 200
    assert env.mail[0][0] == "kim@example.com"

    res = env.client.post("/login", json={"email": "ana@example.com", "password": "pw-123456"})
    assert res.status_code == 200
    token = res.get_json()["token"]

    res = env.client.get("/me", headers=auth(token))
    assert res.status_code == 200
    assert res.get_json()["email"] == "ana@example.com"
    assert res.get_json()["name"] == "Ana"
    assert res.get_json()["emergency_contact"] == {"name": "Kim", "email": "kim@example.com"}
    assert "password_hash" not in res.get_json()


def test_login_with_unknown_email_is_401_not_a_crash(env):
    res = env.client.post("/login", json={"email": "nobody@example.com", "password": "x"})
    assert res.status_code == 401
    assert res.get_json() == {"error": "Invalid credentials"}


def test_login_with_wrong_password_is_401(env):
    sign_up(env.client)
    res = env.client.post("/login", json={"email": "ana@example.com", "password": "nope"})
    assert res.status_code == 401


@pytest.mark.parametrize("body", [{}, {"email": "a@b.c"}, {"password": "x"}, None, "text"])
def test_login_with_missing_fields_is_400(env, body):
    if body is None:
        res = env.client.post("/login", data="not json", content_type="application/json")
    else:
        res = env.client.post("/login", json=body)
    assert res.status_code == 400


@pytest.mark.parametrize("body", [
    {},
    {"email": "a@b.c", "password": "x"},
    {"email": "a@b.c", "password": "x", "emergency_contact": {"name": "Kim"}},
    {"email": "a@b.c", "emergency_contact": {"name": "Kim", "email": "k@b.c"}},
])
def test_signup_rejects_missing_fields(env, body):
    assert env.client.post("/signup", json=body).status_code == 400
    assert env.db.users.docs == []


def test_signup_twice_is_409(env):
    sign_up(env.client)
    assert sign_up(env.client).status_code == 409


@pytest.mark.parametrize("headers", [
    {},
    {"Authorization": "Token abc"},
    {"Authorization": "Bearer not-a-real-token"},
    {"Authorization": "Bearer " + jwt.encode({"user_id": "x"}, "another-secret-long-enough-for-hs256", algorithm="HS256")},
])
def test_me_rejects_bad_tokens_with_401(env, headers):
    assert env.client.get("/me", headers=headers).status_code == 401


def test_me_rejects_expired_and_unknown_user_tokens(env):
    expired = env.signer.issue(ObjectId(), now=datetime.now(timezone.utc) - timedelta(days=2))
    assert env.client.get("/me", headers=auth(expired)).status_code == 401
    ghost = env.signer.issue(ObjectId())
    assert env.client.get("/me", headers=auth(ghost)).status_code == 401
    not_an_id = env.signer.issue("not-an-object-id")
    assert env.client.get("/me", headers=auth(not_an_id)).status_code == 401


def test_add_user_route_is_gone(env):
    assert env.client.post("/add_user", json={"email": "x"}).status_code == 404


def test_update_profile_needs_a_token_and_blocks_taken_emails(env):
    token = sign_up(env.client).get_json()["token"]
    sign_up(env.client, email="other@example.com")
    contact = {"name": "Lee", "email": "lee@example.com"}

    assert env.client.put("/update_profile", json={"email": "x@y.z", "emergency_contact": contact}).status_code == 401
    res = env.client.put("/update_profile", headers=auth(token),
                         json={"email": "other@example.com", "emergency_contact": contact})
    assert res.status_code == 409

    res = env.client.put("/update_profile", headers=auth(token),
                         json={"email": "ana2@example.com", "emergency_contact": contact})
    assert res.status_code == 200
    stored = env.db.users.find_one({"email": "ana2@example.com"})
    assert stored["emergency_contact"] == contact


def test_report_needs_a_token(env):
    res = env.client.post("/report_audio", json={"transcript": "help", "lat": 37.8, "lon": -122.27})
    assert res.status_code == 401
    assert env.db.incident_reports.docs == []
    assert env.mail == []


def test_report_alerts_the_reporters_own_contact(env):
    token = sign_up(env.client).get_json()["token"]
    sign_up(env.client, email="bo@example.com", contact_email="bo-contact@example.com")
    env.mail.clear()

    res = env.client.post("/report_audio", headers=auth(token),
                          json={"transcript": "someone grabbed my bag", "lat": 37.8, "lon": -122.27,
                                "emergency_contact": "attacker@example.com"})
    assert res.status_code == 200
    body = res.get_json()
    assert body["incident_type"] == "ASSAULT"
    assert body["contact_notified"] is True
    assert body["contact_status"] == "notified"

    assert [m[0] for m in env.mail] == ["kim@example.com"]
    assert env.rescored == [(-122.27, 37.8, "ASSAULT")]
    report = env.db.incident_reports.docs[0]
    assert report["location"] == {"lat": 37.8, "lon": -122.27}
    assert report["user_id"] == env.db.users.find_one({"email": "ana@example.com"})["_id"]


@pytest.mark.parametrize("body", [
    {},
    {"transcript": "   ", "lat": 37.8, "lon": -122.27},
    {"transcript": "help", "lat": "north", "lon": -122.27},
    {"transcript": "help", "lat": 137.8, "lon": -122.27},
    {"transcript": "help", "lat": 37.8},
    {"transcript": "help", "lat": True, "lon": -122.27},
])
def test_report_rejects_bad_input(env, body):
    token = sign_up(env.client).get_json()["token"]
    res = env.client.post("/report_audio", headers=auth(token), json=body)
    assert res.status_code == 400
    assert env.db.incident_reports.docs == []


def test_report_trims_long_transcripts(env):
    token = sign_up(env.client).get_json()["token"]
    env.client.post("/report_audio", headers=auth(token),
                    json={"transcript": "a" * 5000, "lat": 37.8, "lon": -122.27})
    assert len(env.db.incident_reports.docs[0]["transcript"]) == 2000


def report(env, token):
    return env.client.post("/report_audio", headers=auth(token),
                           json={"transcript": "a man followed me", "lat": 37.8, "lon": -122.27}).get_json()


def test_alerts_route_says_whether_the_server_can_send_email():
    assert make_env(alerts_on=True).client.get("/alerts").get_json() == {"email": True}
    assert make_env(alerts_on=False).client.get("/alerts").get_json() == {"email": False}


def test_report_says_alerts_are_off_instead_of_pretending_the_contact_was_told():
    env = make_env(alerts_on=False)
    token = sign_up(env.client).get_json()["token"]
    env.mail.clear()
    body = report(env, token)
    assert body["contact_notified"] is False
    assert body["contact_status"] == "alerts_off"
    assert env.mail == []
    # The report itself is still saved and scored.
    assert len(env.db.incident_reports.docs) == 1
    assert env.rescored


def test_report_without_a_contact_says_so():
    env = make_env()
    token = sign_up(env.client).get_json()["token"]
    env.db.users.docs[0]["emergency_contact"] = {}
    env.mail.clear()
    body = report(env, token)
    assert body["contact_status"] == "no_contact"
    assert env.mail == []


def test_report_says_when_the_mail_server_refused():
    env = make_env(delivers=False)
    token = sign_up(env.client).get_json()["token"]
    body = report(env, token)
    assert body["contact_notified"] is False
    assert body["contact_status"] == "failed"


# Limits on reports, alert emails, sign ups and failed logins. These use the
# real RateLimiter on an in-memory MongoDB with a clock that stays in the
# future, because mongomock expires TTL documents against the real clock.

def limited_env(**kwargs):
    import mongomock
    from rate_limit import RateLimiter

    clock = {"at": datetime(datetime.now(timezone.utc).year + 1, 12, 2, 10, 0, tzinfo=timezone.utc)}
    limiter = RateLimiter(mongomock.MongoClient().db.api_usage, now=lambda: clock["at"])
    env = make_env(limiter=limiter, **kwargs)
    env.clock = clock
    return env


def file_report(env, token, text="Someone followed me"):
    return env.client.post("/report_audio", headers=auth(token),
                           json={"transcript": text, "lat": 37.8, "lon": -122.27})


def test_an_account_can_file_five_reports_an_hour_then_gets_a_429():
    env = limited_env()
    token = sign_up(env.client).get_json()["token"]
    assert [file_report(env, token).status_code for _ in range(5)] == [200] * 5

    res = file_report(env, token)
    assert res.status_code == 429
    assert res.headers["Retry-After"] == "3600"
    assert "call 911" in res.get_json()["error"]
    # The refused report was not saved, classified or used to rescore streets.
    assert len(env.db.incident_reports.docs) == 5
    assert len(env.rescored) == 5

    env.clock["at"] += timedelta(hours=1)
    assert file_report(env, token).status_code == 200


def test_report_limits_are_per_account():
    env = limited_env()
    ana = sign_up(env.client).get_json()["token"]
    ben = sign_up(env.client, email="ben@example.com", contact_email="lee@example.com").get_json()["token"]
    for _ in range(5):
        file_report(env, ana)
    assert file_report(env, ana).status_code == 429
    assert file_report(env, ben).status_code == 200


def test_one_address_gets_at_most_three_alerts_an_hour_from_any_number_of_accounts():
    env = limited_env()
    tokens = [sign_up(env.client, email=f"u{i}@example.com", contact_email="Target@Example.com").get_json()["token"]
              for i in range(3)]
    # Sign up notices count too, so the three accounts already used the hour.
    assert [to for to, _, _ in env.mail] == ["Target@Example.com"] * 3

    body = file_report(env, tokens[0]).get_json()
    assert body["contact_status"] == "limited"
    assert body["contact_notified"] is False
    assert len(env.mail) == 3
    # The report itself still counts toward routes.
    assert len(env.db.incident_reports.docs) == 1

    env.clock["at"] += timedelta(hours=1)
    assert file_report(env, tokens[1]).get_json()["contact_status"] == "notified"
    assert len(env.mail) == 4


def test_sign_up_notices_stop_once_an_address_is_full_but_the_account_is_still_made():
    env = limited_env()
    for i in range(5):
        assert sign_up(env.client, email=f"u{i}@example.com", contact_email="kim@example.com").status_code == 200
    assert len(env.mail) == 3
    assert len(env.db.users.docs) == 5


def test_one_network_can_create_five_accounts_an_hour():
    env = limited_env()
    codes = [env.client.post("/signup", environ_base={"REMOTE_ADDR": "1.2.3.4"}, json={
        "email": f"u{i}@example.com", "password": "pw-123456",
        "emergency_contact": {"name": "Kim", "email": f"c{i}@example.com"},
    }).status_code for i in range(6)]
    assert codes == [200] * 5 + [429]
    other = env.client.post("/signup", environ_base={"REMOTE_ADDR": "5.6.7.8"}, json={
        "email": "x@example.com", "password": "pw-123456",
        "emergency_contact": {"name": "Kim", "email": "cx@example.com"},
    })
    assert other.status_code == 200


def test_ten_failed_logins_lock_that_email_for_the_window():
    env = limited_env()
    sign_up(env.client)
    wrong = {"email": "ana@example.com", "password": "nope"}
    assert [env.client.post("/login", json=wrong).status_code for _ in range(10)] == [401] * 10

    # Even the right password waits, in any letter case, so guessing cannot continue.
    right = {"email": "ana@example.com", "password": "pw-123456"}
    res = env.client.post("/login", json={**right, "email": "ANA@example.com"})
    assert res.status_code == 429
    assert "Try again in" in res.get_json()["error"]

    env.clock["at"] += timedelta(minutes=15)
    assert env.client.post("/login", json=right).status_code == 200


def test_a_shared_network_is_locked_only_after_thirty_failures_across_accounts():
    env = limited_env()
    for i in range(4):
        sign_up(env.client, email=f"u{i}@example.com", contact_email=f"c{i}@example.com")
    codes = [env.client.post("/login", json={"email": f"u{i % 4}@example.com", "password": "nope"}).status_code
             for i in range(30)]
    # Each account saw under ten failures, so only the network limit applies.
    assert codes == [401] * 30
    res = env.client.post("/login", json={"email": "u0@example.com", "password": "pw-123456"})
    assert res.status_code == 429
    other_network = env.client.post("/login", environ_base={"REMOTE_ADDR": "9.9.9.9"},
                                    json={"email": "u0@example.com", "password": "pw-123456"})
    assert other_network.status_code == 200


def test_successful_logins_are_never_counted():
    env = limited_env()
    sign_up(env.client)
    right = {"email": "ana@example.com", "password": "pw-123456"}
    assert all(env.client.post("/login", json=right).status_code == 200 for _ in range(15))
