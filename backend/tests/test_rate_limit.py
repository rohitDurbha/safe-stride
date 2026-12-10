"""Tests for the shared rate limits in rate_limit.py.

mongomock deletes TTL documents against the real clock, so the fake clock
starts on a date that stays in the future (see the Gemini budget tests).
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import mongomock
import pytest

from rate_limit import (HOUR, RateLimiter, Window, client_ip, email_windows, report_windows,
                        wait_words)

START = datetime(datetime.now(timezone.utc).year + 1, 12, 2, 10, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, at=START):
        self.at = at

    def __call__(self):
        return self.at

    def advance(self, **kwargs):
        self.at += timedelta(**kwargs)


@pytest.fixture
def limiter():
    clock = Clock()
    lim = RateLimiter(mongomock.MongoClient().db.api_usage, now=clock)
    lim.clock = clock
    return lim


def test_take_allows_up_to_the_limit_then_says_when_to_retry(limiter):
    windows = (Window(HOUR, 3),)
    assert [limiter.take("k", windows) for _ in range(3)] == [None, None, None]
    limiter.clock.advance(minutes=20)
    assert limiter.take("k", windows) == 40 * 60


def test_a_new_window_starts_fresh(limiter):
    windows = (Window(HOUR, 1),)
    assert limiter.take("k", windows) is None
    assert limiter.take("k", windows)
    limiter.clock.advance(hours=1)
    assert limiter.take("k", windows) is None


def test_keys_are_counted_apart(limiter):
    windows = (Window(HOUR, 1),)
    assert limiter.take("a", windows) is None
    assert limiter.take("b", windows) is None
    assert limiter.take("a", windows)


def test_a_refused_use_is_not_counted_in_any_window(limiter):
    hour_then_day = (Window(HOUR, 5), Window(24 * HOUR, 2))
    assert limiter.take("k", hour_then_day) is None
    assert limiter.take("k", hour_then_day) is None
    # The day is full, so the hour slot taken first is handed back.
    assert limiter.take("k", hour_then_day)
    hour_doc = limiter.collection.find_one({"_id": {"$regex": ":3600:"}})
    assert hour_doc["count"] == 2


def test_the_daily_cap_holds_across_hours(limiter):
    windows = (Window(HOUR, 2), Window(24 * HOUR, 3))
    taken = 0
    for _ in range(5):
        for _ in range(2):
            taken += limiter.take("k", windows) is None
        limiter.clock.advance(hours=1)
    assert taken == 3


def test_a_zero_limit_blocks_everything(limiter):
    assert limiter.take("k", (Window(HOUR, 0),))
    assert limiter.blocked("k", (Window(HOUR, 0),))


def test_blocked_reads_without_counting_and_add_counts_without_a_cap(limiter):
    windows = (Window(HOUR, 2),)
    assert limiter.blocked("k", windows) is None
    limiter.add("k", windows)
    assert limiter.blocked("k", windows) is None
    limiter.add("k", windows)
    limiter.add("k", windows)
    assert limiter.blocked("k", windows) == HOUR
    assert limiter.collection.find_one({"_id": {"$regex": "^limit:k:"}})["count"] == 3


def test_buckets_expire_after_their_window(limiter):
    limiter.take("k", (Window(HOUR, 1),))
    doc = limiter.collection.find_one({})
    assert doc["expires_at"].replace(tzinfo=timezone.utc) == START + timedelta(hours=1, minutes=5)
    assert any(ix.get("expireAfterSeconds") == 0
               for ix in limiter.collection.index_information().values())


def test_settings_change_the_defaults(monkeypatch):
    assert [w.limit for w in report_windows()] == [5, 20]
    monkeypatch.setenv("REPORTS_PER_HOUR", "2")
    monkeypatch.setenv("EMAILS_PER_ADDRESS_PER_DAY", "not a number")
    assert [w.limit for w in report_windows()] == [2, 20]
    assert [w.limit for w in email_windows()] == [3, 10]


def test_client_ip_prefers_the_headers_vercel_sets():
    def req(headers, remote="10.0.0.9"):
        return SimpleNamespace(headers=headers, remote_addr=remote)

    assert client_ip(req({"X-Real-IP": "1.2.3.4", "X-Forwarded-For": "5.6.7.8"})) == "1.2.3.4"
    assert client_ip(req({"X-Forwarded-For": "5.6.7.8, 9.9.9.9"})) == "5.6.7.8"
    assert client_ip(req({})) == "10.0.0.9"


@pytest.mark.parametrize("seconds,words", [
    (30, "a minute"), (600, "10 minutes"), (3600, "60 minutes"), (5400, "2 hours"), (86000, "24 hours"),
])
def test_wait_words(seconds, words):
    assert wait_words(seconds) == words
