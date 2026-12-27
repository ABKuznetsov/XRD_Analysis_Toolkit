"""Mask measured indices without joining separate runs or modifying raw data."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Exclusion:
    first: int
    last: int
    channels: tuple[str, ...] = ()
    note: str = ""

    def __post_init__(self):
        if (type(self.first) is not int or type(self.last) is not int or not 0 <= self.first <= self.last
                or not isinstance(self.channels, tuple) or len(set(self.channels)) != len(self.channels)
                or any(not isinstance(c, str) or not c for c in self.channels)
                or not isinstance(self.note, str)):
            raise ValueError("Invalid exclusion.")


def valid_runs(start, stop, masks, channel):
    """Return half-open runs inside [start, stop). Exclusions have inclusive endpoints."""
    if type(start) is not int or type(stop) is not int or not 0 <= start <= stop:
        raise ValueError("Invalid range.")
    cursor = start
    for m in sorted(masks, key=lambda item: item.first):
        if m.first >= stop:
            break
        if m.last < cursor or (m.channels and channel not in m.channels):
            continue
        if cursor < m.first:
            yield cursor, m.first
        cursor = m.last + 1
    if cursor < stop:
        yield cursor, stop


def with_gaps(values, masks, channel, *, start=0):
    out = [None] * len(values)
    for lo, hi in valid_runs(start, start+len(values), masks, channel):
        out[lo-start:hi-start] = values[lo-start:hi-start]
    return out
