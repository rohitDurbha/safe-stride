import threading

import pytest

from prefetch import Prefetch


def test_returns_what_the_work_returned():
    assert Prefetch(lambda: [1, 2, 3]).result(timeout=5) == [1, 2, 3]


def test_raises_what_the_work_raised():
    def broken():
        raise ConnectionError("Atlas unreachable")

    with pytest.raises(ConnectionError, match="Atlas unreachable"):
        Prefetch(broken).result(timeout=5)


def test_runs_while_the_caller_keeps_working():
    release = threading.Event()
    started = threading.Event()

    def slow():
        started.set()
        release.wait(5)
        return "reports"

    read = Prefetch(slow)
    assert started.wait(5)
    # The caller is free to do other startup work while the read waits.
    assert not read.done()
    release.set()
    assert read.result(timeout=5) == "reports"
    assert read.done()


def test_a_read_that_never_finishes_times_out():
    hold = threading.Event()
    read = Prefetch(lambda: hold.wait(5))
    with pytest.raises(TimeoutError):
        read.result(timeout=0.05)
    hold.set()
