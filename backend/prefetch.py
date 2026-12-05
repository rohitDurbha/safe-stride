"""Start a slow read in the background and collect it later.

On a cold start the first MongoDB query waits for a new TLS connection to
Atlas, which is mostly time spent waiting on the network. app.py starts its
read of saved reports with this as soon as Flask and pymongo are imported, so
the wait overlaps the remaining imports and reading the street graph instead
of following them.
"""
from __future__ import annotations

import threading


class Prefetch:
    def __init__(self, work, name="prefetch"):
        self._done = threading.Event()
        self._value = None
        self._error = None
        thread = threading.Thread(target=self._run, args=(work,), name=name, daemon=True)
        thread.start()

    def _run(self, work):
        try:
            self._value = work()
        except BaseException as exc:  # handed to whoever collects the result
            self._error = exc
        finally:
            self._done.set()

    def done(self):
        return self._done.is_set()

    def result(self, timeout=None):
        """Wait for the work and return its value, or raise what it raised."""
        if not self._done.wait(timeout):
            raise TimeoutError("The background read did not finish in time")
        if self._error is not None:
            raise self._error
        return self._value
