"""Shared limits on reports, outgoing email, sign ups and failed logins.

Any signed in account could file reports without end, and every report
emails whatever address that account saved as its emergency contact. Once
the SMTP secrets are set, that would let anyone send a stream of messages
with their own text to a stranger through the app's mail account, and a
flood of reports would also push real ones off the heatmap and skew routes.

Vercel runs several copies of the backend at once, so the counters live in
one MongoDB collection (the same `api_usage` collection the Gemini budget
uses) instead of in memory. Each window is a fixed bucket, for example
"this hour" or "today in UTC", counted with one atomic upsert, and MongoDB
deletes a bucket on its own once the window is over.
"""
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

HOUR = 3600
DAY = 24 * HOUR

# How long a bucket document outlives its window before MongoDB drops it.
BUCKET_GRACE = timedelta(minutes=5)


@dataclass(frozen=True)
class Window:
    seconds: int
    limit: int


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


# Defaults are generous for a person who is actually in trouble and tight
# for anyone sending in bulk. Each can be changed with the variable named.
def report_windows():
    return (Window(HOUR, _setting("REPORTS_PER_HOUR", 5)),
            Window(DAY, _setting("REPORTS_PER_DAY", 20)))


def email_windows():
    return (Window(HOUR, _setting("EMAILS_PER_ADDRESS_PER_HOUR", 3)),
            Window(DAY, _setting("EMAILS_PER_ADDRESS_PER_DAY", 10)))


def signup_windows():
    return (Window(HOUR, _setting("SIGNUPS_PER_IP_PER_HOUR", 5)),
            Window(DAY, _setting("SIGNUPS_PER_IP_PER_DAY", 20)))


def login_failure_windows():
    """Failed logins for one email address."""
    return (Window(15 * 60, _setting("LOGIN_FAILURES_PER_15_MIN", 10)),
            Window(DAY, _setting("LOGIN_FAILURES_PER_DAY", 50)))


def ip_login_failure_windows():
    """Failed logins from one network address, which many people can share."""
    return (Window(15 * 60, _setting("LOGIN_FAILURES_PER_IP_PER_15_MIN", 30)),
            Window(DAY, _setting("LOGIN_FAILURES_PER_IP_PER_DAY", 200)))


def client_ip(request):
    """The caller's address as Vercel reports it.

    Vercel sets X-Real-IP and X-Forwarded-For itself and replaces whatever
    the caller sent, so they can be trusted there. Locally they are absent
    and the socket address is used.
    """
    real = request.headers.get("X-Real-IP", "").strip()
    if real:
        return real
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return forwarded or request.remote_addr or "unknown"


class RateLimiter:
    def __init__(self, collection, now=None):
        self.collection = collection
        self.now = now or (lambda: datetime.now(timezone.utc))
        self._index_ready = False

    def _ensure_expiry_index(self):
        if self._index_ready:
            return
        try:
            self.collection.create_index("expires_at", expireAfterSeconds=0)
        except Exception as exc:  # limits still work without cleanup
            print("Could not create the expiry index for rate limits:", exc)
        self._index_ready = True

    def _bucket(self, key, window):
        stamp = int(self.now().timestamp())
        start = stamp - stamp % window.seconds
        end = datetime.fromtimestamp(start + window.seconds, timezone.utc)
        return f"limit:{key}:{window.seconds}:{start}", end

    def _retry_after(self, end):
        return max(1, int((end - self.now()).total_seconds() + 0.999))

    def take(self, key, windows):
        """Count one use of key in every window.

        Returns None when it fits, or the number of seconds until the full
        window ends. A use that does not fit is not counted anywhere.
        """
        self._ensure_expiry_index()
        taken = []
        for window in windows:
            bucket, end = self._bucket(key, window)
            if window.limit <= 0 or not self._claim(bucket, window.limit, end):
                for done in taken:
                    self.collection.update_one({"_id": done}, {"$inc": {"count": -1}})
                return self._retry_after(end)
            taken.append(bucket)
        return None

    def _claim(self, bucket, limit, end):
        try:
            self.collection.find_one_and_update(
                {"_id": bucket, "count": {"$lt": limit}},
                {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": end + BUCKET_GRACE}},
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            # The bucket exists and is already full.
            return False
        return True

    def blocked(self, key, windows):
        """Seconds until key may try again, or None. Counts nothing."""
        for window in windows:
            bucket, end = self._bucket(key, window)
            doc = self.collection.find_one({"_id": bucket})
            if window.limit <= 0 or (doc and doc.get("count", 0) >= window.limit):
                return self._retry_after(end)
        return None

    def add(self, key, windows):
        """Count one use of key with no cap, for things like failed logins."""
        self._ensure_expiry_index()
        for window in windows:
            bucket, end = self._bucket(key, window)
            self.collection.update_one(
                {"_id": bucket},
                {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": end + BUCKET_GRACE}},
                upsert=True,
            )


class NoLimits:
    """Stands in for RateLimiter where limits do not matter, such as tests."""

    def take(self, key, windows):
        return None

    def blocked(self, key, windows):
        return None

    def add(self, key, windows):
        return None


def too_many(message, retry_after):
    """A 429 reply that says when to try again."""
    from flask import jsonify

    response = jsonify({"error": message, "retry_after": retry_after})
    response.status_code = 429
    response.headers["Retry-After"] = str(retry_after)
    return response


def wait_words(seconds):
    """Say a wait in words people read at a glance."""
    if seconds < 90:
        return "a minute"
    minutes = round(seconds / 60)
    if minutes < 90:
        return f"{minutes} minutes"
    hours = round(seconds / 3600)
    return "an hour" if hours <= 1 else f"{hours} hours"


def address_key(email):
    return "email:" + email.strip().lower()
