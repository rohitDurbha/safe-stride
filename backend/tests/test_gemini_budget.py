from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import mongomock

import gemini_budget as gb


class Clock:
    def __init__(self, when):
        self.when = when

    def __call__(self):
        return self.when


def make_budget(clock, **limits):
    limits.setdefault("daily_requests", 3)
    limits.setdefault("minute_requests", 2)
    limits.setdefault("daily_tokens", 10_000)
    collection = mongomock.MongoClient().db.api_usage
    return gb.GeminiBudget(collection, now=clock, **limits), collection


# 10:30 in the morning Pacific time on December 2 of next year. Minute
# counters carry a TTL index, and mongomock expires them against the real
# clock, so a fixed date in the past would delete every counter as soon as it
# is written. December keeps Pacific time at UTC-8 for the midnight test.
YEAR = datetime.now(timezone.utc).year + 1
MORNING = datetime(YEAR, 12, 2, 18, 30, 5, tzinfo=timezone.utc)
DAY_KEY = f"gemini:day:{YEAR}-12-02"


def usage(total, prompt=0, output=0, thinking=0):
    return SimpleNamespace(prompt_token_count=prompt, candidates_token_count=output,
                           thoughts_token_count=thinking, total_token_count=total)


def test_minute_cap_blocks_a_burst_until_the_next_minute():
    clock = Clock(MORNING)
    budget, _ = make_budget(clock)
    assert budget.reserve() and budget.reserve()
    assert not budget.reserve()

    clock.when = MORNING + timedelta(minutes=1)
    assert budget.reserve()


def test_daily_cap_holds_across_minutes_and_resets_at_pacific_midnight():
    clock = Clock(MORNING)
    budget, collection = make_budget(clock, minute_requests=10)
    assert [budget.reserve() for _ in range(4)] == [True, True, True, False]
    assert collection.find_one({"_id": DAY_KEY})["requests"] == 3

    # 23:59 Pacific is still the same quota day, 00:00 Pacific starts a new one.
    clock.when = datetime(YEAR, 12, 3, 7, 59, tzinfo=timezone.utc)
    assert not budget.reserve()
    clock.when = datetime(YEAR, 12, 3, 8, 0, tzinfo=timezone.utc)
    assert budget.reserve()


def test_a_full_minute_gives_the_day_slot_back():
    clock = Clock(MORNING)
    budget, collection = make_budget(clock, daily_requests=5, minute_requests=1)
    assert budget.reserve()
    assert not budget.reserve()
    assert collection.find_one({"_id": DAY_KEY})["requests"] == 1


def test_recorded_tokens_count_against_the_daily_token_cap():
    budget, collection = make_budget(Clock(MORNING), daily_requests=100, minute_requests=100,
                                     daily_tokens=2_000)
    assert budget.reserve()
    counts = budget.record(usage(1_500, prompt=1_200, output=60, thinking=240))
    assert counts == {"prompt": 1_200, "output": 60, "thinking": 240, "total": 1_500}
    assert budget.reserve()
    budget.record(usage(600))
    assert collection.find_one({"_id": DAY_KEY})["tokens"] == 2_100
    assert not budget.reserve()


def test_minute_counters_expire_and_get_a_ttl_index():
    budget, collection = make_budget(Clock(MORNING))
    budget.reserve()
    minute = collection.find_one({"_id": f"gemini:minute:{YEAR}-12-02T10:30"})
    assert minute["requests"] == 1
    assert minute["expires_at"].replace(tzinfo=timezone.utc) == MORNING + gb.MINUTE_DOC_LIFETIME
    ttl = [i for i in collection.index_information().values() if "expireAfterSeconds" in i]
    assert ttl and ttl[0]["key"] == [("expires_at", 1)]


def test_record_logs_tokens_for_the_workflow_logs(capsys):
    budget, _ = make_budget(Clock(MORNING))
    budget.reserve()
    budget.record(usage(900, prompt=850, output=50))
    line = capsys.readouterr().out
    assert "prompt=850 output=50 thinking=0 total=900" in line
    assert "today=900/10000 tokens 1/3 requests" in line


def test_usage_counts_handles_missing_metadata():
    assert gb.usage_counts(None) == {"prompt": 0, "output": 0, "thinking": 0, "total": 0}
    partial = SimpleNamespace(prompt_token_count=10, candidates_token_count=5,
                              thoughts_token_count=None, total_token_count=None)
    assert gb.usage_counts(partial)["total"] == 15


def test_zero_limits_switch_gemini_off():
    budget, _ = make_budget(Clock(MORNING), daily_requests=0)
    assert not budget.reserve()


def test_limits_come_from_settings_with_safe_defaults(monkeypatch):
    monkeypatch.setenv("GEMINI_DAILY_REQUESTS", "50")
    monkeypatch.setenv("GEMINI_MINUTE_REQUESTS", "not a number")
    monkeypatch.delenv("GEMINI_DAILY_TOKENS", raising=False)
    budget = gb.GeminiBudget(mongomock.MongoClient().db.api_usage)
    assert budget.daily_requests == 50
    assert budget.minute_requests == gb.DEFAULT_MINUTE_REQUESTS
    assert budget.daily_tokens == gb.DEFAULT_DAILY_TOKENS

