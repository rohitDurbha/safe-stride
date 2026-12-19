"""Count every saved report in every running copy of the function.

Vercel runs several copies of the backend side by side, each with its own
street scores in memory. A report used to rescore only the copy that happened
to receive it, from a thread started after the reply, which Vercel may freeze
before it finishes. Every other copy kept sending people past the incident
until it restarted.

Now MongoDB is the only way a report reaches the scores. Each copy remembers
which reports it has counted, and before it answers a route it reads the ones
saved since, at most once every few seconds. A report is marked by its id, so
it is never counted twice in one copy.

Deleting an account deletes its reports, and those have to leave every
copy's scores too. Each copy also asks, at most every half minute, which of
the reports it counts still exist, and takes the ones that are gone back off
the streets. The copy that did the deleting asks before its very next route.

If MongoDB cannot be reached, routes keep using the scores already in memory
and the read is tried again later.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

import pymongo
from bson import ObjectId

# The fields scoring needs. What the person wrote is never read here.
REPORT_FIELDS = {"_id": 1, "incident_type": 1, "location": 1, "timestamp": 1}

# Reports without a known place in a covered city are saved but never drawn or scored.
# Ones saved before the on_map field existed still count.
ON_MAP = {"on_map": {"$ne": False}}

REFRESH_SECONDS = 5.0
# How often a copy checks that the reports it counts were not deleted.
DELETED_CHECK_SECONDS = 30.0
# Ids sent to MongoDB in one check, to keep each query small.
CHECK_BATCH = 500
# After a failed read, so an outage does not slow down every route.
FAILURE_BACKOFF_SECONDS = 30.0
READ_TIMEOUT_SECONDS = 2.0

# Ids start with the second they were made on the machine that saved the
# report. Each read goes back this far past the newest one, so a report still
# counts when its machine's clock ran behind or its save finished late.
OVERLAP = timedelta(minutes=5)


class ReportFeed:
    """apply(docs) adds new reports to the scores, remove(ids) takes deleted ones off."""

    def __init__(self, collection, apply, remove=None, clock=time.monotonic, log=print):
        self.collection = collection
        self.apply = apply
        self.remove = remove
        self.clock = clock
        self.log = log
        self.loaded = False
        self._counted = set()
        self._seen = set()
        self._newest = None
        self._next_read = float("-inf")
        self._next_check = float("-inf")
        self._lock = threading.Lock()

    @property
    def counted(self):
        """How many saved reports the scores hold right now."""
        return len(self._counted)

    def prime(self, docs):
        """Score the reports read at startup and remember them."""
        with self._lock:
            self._remember([doc["_id"] for doc in docs])
            self.loaded = True
            self._next_read = self.clock() + REFRESH_SECONDS
            self._next_check = self.clock() + DELETED_CHECK_SECONDS
            self._apply(docs)

    def expire(self):
        """Read again on the next refresh, because a report was just saved or deleted here."""
        self._next_read = float("-inf")
        self._next_check = float("-inf")

    def refresh(self):
        """Add reports saved since the last read. Never raises."""
        if self.clock() < self._next_read:
            return
        with self._lock:
            # Another request may have done the read while this one waited.
            if self.clock() < self._next_read:
                return
            # Set before reading, so a report saved during the read is not missed.
            self._next_read = self.clock() + REFRESH_SECONDS
            try:
                with pymongo.timeout(READ_TIMEOUT_SECONDS):
                    docs = list(self.collection.find(self._query(), REPORT_FIELDS))
            except Exception as exc:
                self._next_read = self.clock() + FAILURE_BACKOFF_SECONDS
                self.log(f"Could not read new reports, routes keep the last scores: {type(exc).__name__}")
                return
            fresh = [doc for doc in docs if doc["_id"] not in self._seen]
            # Remembered first, so a report that cannot be scored is not retried forever.
            self._remember([doc["_id"] for doc in fresh])
            self.loaded = True
            if fresh:
                self._apply(fresh)
            if self.clock() >= self._next_check:
                self._drop_deleted()

    def _apply(self, docs):
        if not docs:
            return
        try:
            self.apply(docs)
        except Exception as exc:
            self.log(f"Could not score {len(docs)} new reports: {exc}")

    def _drop_deleted(self):
        """Take reports that were deleted since they were counted back off the streets."""
        if self.remove is None or not self._counted:
            return
        self._next_check = self.clock() + DELETED_CHECK_SECONDS
        ids = list(self._counted)
        present = set()
        try:
            with pymongo.timeout(READ_TIMEOUT_SECONDS):
                for start in range(0, len(ids), CHECK_BATCH):
                    batch = ids[start:start + CHECK_BATCH]
                    present.update(doc["_id"] for doc in self.collection.find({"_id": {"$in": batch}}, {"_id": 1}))
        except Exception as exc:
            self._next_check = self.clock() + FAILURE_BACKOFF_SECONDS
            self.log(f"Could not check for deleted reports, routes keep the last scores: {type(exc).__name__}")
            return
        gone = [i for i in ids if i not in present]
        if not gone:
            return
        self._counted.difference_update(gone)
        try:
            self.remove(gone)
        except Exception as exc:
            self.log(f"Could not take {len(gone)} deleted reports off the streets: {exc}")

    def status(self):
        return {"loaded": self.loaded, "counted": self.counted}

    def _query(self):
        since = self._since()
        return dict(ON_MAP) if since is None else {**ON_MAP, "_id": {"$gte": since}}

    def _since(self):
        if not self.loaded or self._newest is None:
            return None
        return ObjectId.from_datetime(self._newest - OVERLAP)

    def _remember(self, ids):
        self._counted.update(ids)
        self._seen.update(ids)
        # A clock running ahead must not hide the reports saved after it.
        ceiling = datetime.now(timezone.utc)
        times = [min(i.generation_time, ceiling) for i in ids]
        if times:
            self._newest = max(times + ([self._newest] if self._newest else []))
            since = ObjectId.from_datetime(self._newest - OVERLAP)
            # Older ids can no longer come back from a read.
            self._seen = {i for i in self._seen if i >= since}
