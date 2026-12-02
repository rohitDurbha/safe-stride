"""A shared request and token budget for the Gemini free tier.

Vercel can run several copies of the backend at once, so a counter kept in
memory would let each copy spend the whole allowance. The counters live in
one MongoDB collection instead, and every Gemini call first reserves a slot
with a single atomic update. When a slot cannot be reserved the report is
classified with the offline keyword rules, so a busy day never fails a
request or runs into Google's 429 errors.

Requests per day reset at midnight Pacific time, matching how Google resets
the free tier quota, and each minute gets its own counter that MongoDB
deletes on its own once it is a few minutes old.
"""
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

PACIFIC = ZoneInfo("America/Los_Angeles")

# Conservative defaults. Google shows the real free tier numbers for each
# model only in the AI Studio dashboard, so these stay well under the limits
# Flash-Lite models have had on the free tier until they are confirmed there.
DEFAULT_DAILY_REQUESTS = 200
DEFAULT_MINUTE_REQUESTS = 10
DEFAULT_DAILY_TOKENS = 300_000

MINUTE_DOC_LIFETIME = timedelta(minutes=5)


def _setting(name, default):
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        print(f"{name} is not a whole number, so the default of {default} is used.")
        return default
    return max(value, 0)


def usage_counts(usage):
    """Read the token counts from a google-genai usage_metadata object."""
    def count(name):
        value = getattr(usage, name, None) if usage is not None else None
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    prompt = count("prompt_token_count")
    output = count("candidates_token_count")
    thinking = count("thoughts_token_count")
    total = count("total_token_count") or prompt + output + thinking
    return {"prompt": prompt, "output": output, "thinking": thinking, "total": total}


class GeminiBudget:
    def __init__(self, collection, daily_requests=None, minute_requests=None,
                 daily_tokens=None, now=None):
        self.collection = collection
        self.daily_requests = (_setting("GEMINI_DAILY_REQUESTS", DEFAULT_DAILY_REQUESTS)
                               if daily_requests is None else daily_requests)
        self.minute_requests = (_setting("GEMINI_MINUTE_REQUESTS", DEFAULT_MINUTE_REQUESTS)
                                if minute_requests is None else minute_requests)
        self.daily_tokens = (_setting("GEMINI_DAILY_TOKENS", DEFAULT_DAILY_TOKENS)
                             if daily_tokens is None else daily_tokens)
        self.now = now or (lambda: datetime.now(timezone.utc))
        self._index_ready = False

    def _keys(self):
        local = self.now().astimezone(PACIFIC)
        return f"gemini:day:{local:%Y-%m-%d}", f"gemini:minute:{local:%Y-%m-%dT%H:%M}"

    def _ensure_expiry_index(self):
        if self._index_ready:
            return
        try:
            self.collection.create_index("expires_at", expireAfterSeconds=0)
        except Exception as exc:  # the budget still works without cleanup
            print("Could not create the expiry index for Gemini usage:", exc)
        self._index_ready = True

    def _claim(self, key, query, extra_on_insert):
        try:
            self.collection.find_one_and_update(
                {"_id": key, **query},
                {"$inc": {"requests": 1}, "$setOnInsert": extra_on_insert},
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            # The document exists but is already at its limit.
            return False
        return True

    def reserve(self):
        """Take one request slot for today and this minute, or return False."""
        if self.daily_requests <= 0 or self.minute_requests <= 0 or self.daily_tokens <= 0:
            return False
        self._ensure_expiry_index()
        day_key, minute_key = self._keys()

        if not self._claim(
            day_key,
            {"requests": {"$lt": self.daily_requests}, "tokens": {"$lt": self.daily_tokens}},
            {"tokens": 0},
        ):
            print(f"Gemini daily budget of {self.daily_requests} requests or "
                  f"{self.daily_tokens} tokens is used up.")
            return False

        if not self._claim(
            minute_key,
            {"requests": {"$lt": self.minute_requests}},
            {"expires_at": self.now() + MINUTE_DOC_LIFETIME},
        ):
            # Give the day slot back, since no request is made after all.
            self.collection.update_one({"_id": day_key}, {"$inc": {"requests": -1}})
            print(f"Gemini budget of {self.minute_requests} requests a minute is used up.")
            return False
        return True

    def record(self, usage):
        """Add one call's tokens to today's total and log them."""
        counts = usage_counts(usage)
        day_key, _ = self._keys()
        doc = self.collection.find_one_and_update(
            {"_id": day_key},
            {"$inc": {"tokens": counts["total"]}},
            return_document=ReturnDocument.AFTER,
        )
        day_requests = (doc or {}).get("requests", 0)
        day_tokens = (doc or {}).get("tokens", counts["total"])
        print(
            f"Gemini tokens prompt={counts['prompt']} output={counts['output']} "
            f"thinking={counts['thinking']} total={counts['total']} "
            f"today={day_tokens}/{self.daily_tokens} tokens "
            f"{day_requests}/{self.daily_requests} requests"
        )
        return counts
