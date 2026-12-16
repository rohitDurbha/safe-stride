"""Place San Jose's block addresses on the map.

San Jose publishes police calls with the address rounded to a block, such as
``[300]-[400] E SANTA CLARA ST``, or as a corner, such as
``MONTEREY RD & SENTER RD``, and no coordinates. The city also publishes the
house number range and shape of every street segment and the position of
every corner, which is enough to place both without a geocoding service.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict

# Both datasets shorten street types, each in its own way.
WORDS = {
    "AVE": "AV", "AVENUE": "AV", "BLVD": "BL", "BOULEVARD": "BL", "EXPY": "EX", "EXPWY": "EX",
    "EXPRESSWAY": "EX", "WAY": "WY", "CIR": "CL", "CI": "CL", "CIRCLE": "CL", "STREET": "ST", "ROAD": "RD",
    "DRIVE": "DR", "COURT": "CT", "LANE": "LN", "PLACE": "PL", "PKWY": "PY", "PKY": "PY", "PW": "PY",
    "PARKWAY": "PY", "TER": "TR", "TERRACE": "TR", "SQUARE": "SQ", "HWY": "HY", "HIGHWAY": "HY",
    "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W", "SAINT": "ST", "LP": "LOOP",
}
BLOCK = re.compile(r"^\[(\d+)\]\s*-\s*\[(\d+)\]\s*(.+)$")
CORNER = re.compile(r"\s+(?:&|/)\s+")
# Two streets whose shapes come this close are taken to meet there.
MEETING_M = 40.0


def street_key(name):
    words = re.sub(r"[^A-Z0-9 ]+", " ", (name or "").upper().replace("'", "")).split()
    return " ".join(WORDS.get(word, word) for word in words)


def _metres(a, b):
    dx = (a[0] - b[0]) * 111_320 * math.cos(math.radians((a[1] + b[1]) / 2))
    return math.hypot(dx, (a[1] - b[1]) * 110_950)


def _along(line, share):
    """The point this share of the way along a line of (lon, lat) points."""
    steps = [_metres(a, b) for a, b in zip(line, line[1:])]
    left = sum(steps) * min(max(share, 0.0), 1.0)
    for a, b, step in zip(line, line[1:], steps):
        if step and left <= step:
            t = left / step
            return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
        left -= step
    return line[-1]


class AddressBook:
    """segments: dicts with name, ranges [(from, to), ...], line and in_city.
    corners: (name, lon, lat) rows."""

    def __init__(self, segments, corners):
        self.streets = defaultdict(list)
        for segment in segments:
            if len(segment["line"]) >= 2:
                self.streets[street_key(segment["name"])].append(segment)
        self.corners = {}
        for name, lon, lat in corners:
            keys = [street_key(part) for part in CORNER.split(name or "")]
            for i, a in enumerate(keys):
                for b in keys[i + 1:]:
                    self.corners.setdefault(frozenset((a, b)), (lon, lat))

    def locate(self, address):
        """(lon, lat) for an address as the police calls write it, or None."""
        text = (address or "").strip()
        block = BLOCK.match(text)
        if block:
            return self._block(int(block[1]), int(block[2]), street_key(block[3]))
        parts = [street_key(part) for part in CORNER.split(text)]
        return self._corner(parts[0], parts[1]) if len(parts) == 2 else None

    def _block(self, first, last, street):
        middle = (first + max(last, first + 100)) / 2
        best = None
        for segment in self.streets.get(street, ()):
            for start, end in segment["ranges"]:
                low, high = min(start, end), max(start, end)
                # Nothing on this segment has a number in the block.
                if high < first or low >= max(last, first + 100):
                    continue
                miss = max(low - middle, middle - high, 0)
                # The same street name can exist in a neighbouring city.
                rank = (not segment["in_city"], miss)
                if best is None or rank < best[0]:
                    share = (middle - start) / (end - start) if end != start else 0.5
                    best = (rank, segment["line"], share)
        return _along(best[1], best[2]) if best else None

    def _corner(self, a, b):
        key = frozenset((a, b))
        if key not in self.corners:
            self.corners[key] = self._where_they_meet(a, b)
        return self.corners[key]

    def _where_they_meet(self, a, b):
        if a == b:
            return None
        others = [p for segment in self.streets.get(b, ()) for p in segment["line"]]
        best = None
        for segment in self.streets.get(a, ()):
            # Segments end at corners, so only their ends need checking.
            for p in (segment["line"][0], segment["line"][-1]):
                for q in others:
                    gap = _metres(p, q)
                    if gap <= MEETING_M and (best is None or gap < best[0]):
                        best = (gap, p)
        return tuple(best[1]) if best else None
