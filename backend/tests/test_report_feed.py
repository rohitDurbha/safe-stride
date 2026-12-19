"""Every running copy of the function must count every saved report once."""
from datetime import datetime, timedelta, timezone

import mongomock
import numpy as np
import pytest
from bson import ObjectId

from report_feed import DELETED_CHECK_SECONDS, FAILURE_BACKOFF_SECONDS, REFRESH_SECONDS, ReportFeed

NOW = datetime(2026, 11, 15, 18, 0, tzinfo=timezone.utc)


def make_id(when, serial=0):
    """An ObjectId made at this second, like the one pymongo adds to a report."""
    return ObjectId(int(when.timestamp()).to_bytes(4, "big") + serial.to_bytes(8, "big"))


class Copy:
    """One running copy of the function, with the reports it has counted."""

    def __init__(self, reports, primed=()):
        self.clock = 1000.0
        self.counted = []
        self.removed = []
        self.feed = ReportFeed(
            reports, lambda docs: self.counted.extend(d["_id"] for d in docs),
            remove=self.removed.extend,
            clock=lambda: self.clock, log=lambda _msg: None)
        if primed is not None:
            self.feed.prime(primed)


@pytest.fixture
def reports():
    return mongomock.MongoClient().db.incident_reports


def save(reports, when, serial=0):
    doc = {"_id": make_id(when, serial), "incident_type": "ROBBERY",
           "location": {"lat": 37.8, "lon": -122.27}, "timestamp": when, "transcript": "private words"}
    reports.insert_one(doc)
    return doc["_id"]


def test_two_copies_both_count_a_report_exactly_once(reports):
    first, second = Copy(reports), Copy(reports)
    saved = save(reports, NOW)
    for copy in (first, second):
        for _ in range(3):
            copy.clock += REFRESH_SECONDS
            copy.feed.refresh()
        assert copy.counted == [saved]


def test_reports_counted_at_startup_are_not_counted_again(reports):
    old = save(reports, NOW - timedelta(days=3))
    copy = Copy(reports, primed=[{"_id": old}])
    copy.clock += REFRESH_SECONDS
    new = save(reports, NOW)
    copy.feed.refresh()
    assert copy.counted == [old, new]
    assert copy.feed.counted == 2


def test_it_reads_at_most_once_per_interval_unless_a_report_was_just_saved(reports):
    copy = Copy(reports)
    copy.clock += REFRESH_SECONDS
    copy.feed.refresh()
    saved = save(reports, NOW)
    copy.feed.refresh()
    assert copy.counted == []
    copy.feed.expire()
    copy.feed.refresh()
    assert copy.counted == [saved]


def test_a_report_whose_id_is_slightly_older_still_counts(reports):
    """Two machines disagree on the time, so a later insert can carry an older id."""
    copy = Copy(reports)
    newest = save(reports, NOW, 1)
    copy.feed.expire()
    copy.feed.refresh()
    late = save(reports, NOW - timedelta(seconds=90), 2)
    copy.feed.expire()
    copy.feed.refresh()
    assert copy.counted == [newest, late]


def test_old_ids_are_forgotten_without_counting_their_reports_twice(reports):
    copy = Copy(reports)
    ids = []
    for hour in range(5):
        ids.append(save(reports, NOW + timedelta(hours=hour), hour))
        copy.feed.expire()
        copy.feed.refresh()
    copy.feed.expire()
    copy.feed.refresh()
    assert copy.counted == ids
    assert len(copy.feed._seen) == 1


def test_reports_without_a_known_place_are_never_scored(reports):
    reports.insert_one({"_id": make_id(NOW, 1), "on_map": False})
    reports.insert_one({"_id": make_id(NOW, 2), "on_map": True})
    reports.insert_one({"_id": make_id(NOW, 3)})  # saved before the field existed
    first, primed = Copy(reports, primed=None), Copy(reports)
    for copy in (first, primed):
        copy.feed.expire()
        copy.feed.refresh()
        assert copy.counted == [make_id(NOW, 2), make_id(NOW, 3)]


def test_only_the_fields_scoring_needs_are_read(reports):
    save(reports, NOW)
    seen = []
    feed = ReportFeed(reports, seen.extend, log=lambda _msg: None)
    feed.refresh()
    assert set(seen[0]) == {"_id", "incident_type", "location", "timestamp"}


def test_a_copy_that_could_not_read_reports_at_startup_catches_up(reports):
    old = save(reports, NOW - timedelta(days=200))
    copy = Copy(reports, primed=None)
    assert copy.feed.status() == {"loaded": False, "counted": 0}
    copy.feed.refresh()
    assert copy.counted == [old]
    assert copy.feed.status() == {"loaded": True, "counted": 1}


def test_a_database_failure_keeps_routes_working_and_is_retried_later(reports):
    class Flaky:
        fail, calls = True, 0

        def find(self, *args):
            self.calls += 1
            if self.fail:
                raise ConnectionError("Atlas is away")
            return reports.find(*args)

    flaky = Flaky()
    copy = Copy(flaky)
    saved = save(reports, NOW)
    copy.clock += REFRESH_SECONDS
    copy.feed.refresh()  # must not raise
    copy.clock += REFRESH_SECONDS
    copy.feed.refresh()  # inside the backoff, so the database is left alone
    assert flaky.calls == 1
    flaky.fail = False
    copy.clock += FAILURE_BACKOFF_SECONDS
    copy.feed.refresh()
    assert copy.counted == [saved]


def test_a_report_that_cannot_be_scored_does_not_break_routes_or_repeat(reports):
    calls = []

    def broken(docs):
        calls.append(len(docs))
        raise ValueError("bad location")

    feed = ReportFeed(reports, broken, log=lambda _msg: None)
    save(reports, NOW)
    feed.refresh()
    feed.expire()
    feed.refresh()
    assert calls == [1]


def test_a_report_filed_on_one_copy_changes_the_risk_on_another(reports):
    """The real router, scoring a report it did not receive itself."""
    from routing import SafetyRouter, crimes_from_records
    from test_startup_profile import grid_pack

    router = SafetyRouter.from_pack(grid_pack())
    lon, lat = router.pack.node_lonlat[0]
    feed = ReportFeed(reports, lambda docs: router.add_records(*crimes_from_records([], docs)), log=lambda _msg: None)
    feed.prime([])
    reports.insert_one({"_id": make_id(NOW), "incident_type": "ROBBERY", "timestamp": NOW,
                        "location": {"lat": float(lat), "lon": float(lon)}})
    before = np.array(router.hot_night)
    feed.expire()
    feed.refresh()
    after = np.array(router.hot_night)
    assert after.max() > before.max()
    feed.expire()
    feed.refresh()
    assert np.array_equal(after, router.hot_night)


def test_a_report_deleted_anywhere_leaves_every_copy_within_the_check_interval(reports):
    first, second = Copy(reports), Copy(reports)
    kept, deleted = save(reports, NOW, 1), save(reports, NOW, 2)
    for copy in (first, second):
        copy.feed.expire()
        copy.feed.refresh()
    reports.delete_one({"_id": deleted})
    for copy in (first, second):
        copy.clock += REFRESH_SECONDS
        copy.feed.refresh()
        assert copy.removed == []  # checked at most every DELETED_CHECK_SECONDS
        copy.clock += DELETED_CHECK_SECONDS
        copy.feed.refresh()
        assert copy.removed == [deleted]
        assert copy.feed.counted == 1
        copy.clock += DELETED_CHECK_SECONDS
        copy.feed.refresh()
        assert copy.removed == [deleted]  # taken off once
    assert kept not in first.removed


def test_the_copy_that_deleted_a_report_drops_it_before_its_next_route(reports):
    old = save(reports, NOW - timedelta(days=3))
    copy = Copy(reports, primed=[{"_id": old}])
    reports.delete_one({"_id": old})
    copy.feed.expire()
    copy.feed.refresh()
    assert copy.removed == [old]
    assert copy.feed.status() == {"loaded": True, "counted": 0}


def test_a_failed_deleted_check_keeps_the_scores_and_is_retried_later(reports):
    class Flaky:
        fail = False

        def find(self, query, *args):
            if self.fail and "$in" in str(query):
                raise ConnectionError("Atlas is away")
            return reports.find(query, *args)

    flaky = Flaky()
    copy = Copy(flaky)
    saved = save(reports, NOW)
    copy.feed.expire()
    copy.feed.refresh()
    reports.delete_one({"_id": saved})
    flaky.fail = True
    copy.feed.expire()
    copy.feed.refresh()  # must not raise
    assert copy.removed == [] and copy.feed.counted == 1
    flaky.fail = False
    copy.clock += REFRESH_SECONDS
    copy.feed.refresh()
    assert copy.removed == []  # still inside the backoff
    copy.clock += FAILURE_BACKOFF_SECONDS
    copy.feed.refresh()
    assert copy.removed == [saved]
