"""Measure how long each named phase of a piece of work takes.

app.py times its own startup with this, and /health reports the result, so
a slow first request on the live site can be traced to one phase.
startup_profile.py uses the same class to time the startup in CI.
"""
from __future__ import annotations

import time
from contextlib import contextmanager


class Timer:
    def __init__(self, clock=time.perf_counter):
        self.clock = clock
        self.phases: list[tuple[str, float]] = []

    @contextmanager
    def phase(self, name):
        start = self.clock()
        try:
            yield
        finally:
            self.phases.append((name, self.clock() - start))

    def add(self, name, seconds):
        self.phases.append((name, seconds))

    def total(self, upto=None):
        names = [n for n, _ in self.phases]
        stop = names.index(upto) + 1 if upto in names else len(names)
        return sum(s for _, s in self.phases[:stop])

    def as_dict(self):
        """Phase name to seconds, rounded for a JSON reply."""
        return {name: round(seconds, 2) for name, seconds in self.phases}

    def report(self, cold_until=None):
        width = max((len(n) for n, _ in self.phases), default=0)
        lines = [f"{name.ljust(width)}  {seconds:6.2f}s" for name, seconds in self.phases]
        if cold_until:
            lines.append(f"{'cold start through ' + cold_until:<{width}}  {self.total(cold_until):6.2f}s")
        return "\n".join(lines)
