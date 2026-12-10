"""The first fork: is this a Big or a Small dataset?

The answer changes how every later step runs, not just how fast it is:

| | Small | Big |
|---|---|---|
| database | in memory, rebuilt each run | a DuckDB file in the workdir, kept between runs |
| ingest | one pass | chunked, schema widened per chunk, bad rows set aside |
| profile | exact counts, distincts and quantiles over every row | exact counts, everything else from a reservoir sample |
| matching | every pair within the column | only pairs inside a block (same state, same first token...) |
| resume | not needed | finished steps are skipped unless their settings changed |
| exports | one TSV, one Parquet | gzipped TSV, Parquet partitioned by a column |

Big is suggested when the data cannot comfortably be held in memory with
room for the work done on it (about a quarter of RAM), when it passes
2 million rows, or when its size cannot be known up front (a paged API with
no total, a streamed dataset).
"""
from __future__ import annotations

import os

from .connectors import Probe

BIG_ROWS = 2_000_000
BIG_FRACTION_OF_RAM = 0.25


def total_ram() -> int | None:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        return None


def human(n: float | None) -> str:
    if n is None:
        return "unknown"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def suggest(probe: Probe, ram: int | None = None) -> tuple[str, str]:
    """(mode, reason) for a probed source."""
    ram = ram or total_ram() or 8 << 30
    # In-memory columns run roughly 2-3x the on-disk CSV size once typed and indexed.
    working = (probe.bytes or 0) * 3
    if probe.rows is None and probe.bytes is None:
        return "big", "size is unknown until it is all read, so plan for it to be large"
    if probe.rows is not None and probe.rows >= BIG_ROWS:
        return "big", f"{probe.rows:,} rows is over the {BIG_ROWS:,}-row line for in-memory work"
    if working > ram * BIG_FRACTION_OF_RAM:
        return "big", (f"{human(probe.bytes)} on disk needs about {human(working)} to work on, "
                       f"over a quarter of this machine's {human(ram)} RAM")
    rows = f"{probe.rows:,} rows" if probe.rows is not None else "row count unknown"
    return "small", f"{rows}, {human(probe.bytes)}: fits in memory with room to spare"


DESCRIBE = {
    "small": "in memory, exact statistics, every pair compared, rebuilt each run",
    "big": "on-disk DuckDB, chunked and resumable, sampled profile, blocked matching",
}
