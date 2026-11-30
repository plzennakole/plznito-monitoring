# Copyright 2026 Plzeň na kole Inc. All rights reserved.
"""
outliers.py — Days with corrupted counter data, excluded from charts and statistics.

The raw rows are re-downloaded on every ingest, so outliers are never marked in the database.
They are detected at read time and can be overridden per location in :mod:`bikecounters_web.config`.

A corrupted day typically shows up in a single data stream (e.g. scooters in one direction jump
from ~50 to ~1000 a day after water got into the detector wires), whereas genuinely busy days
(sunny weekend, events) raise all streams together and stay well within the rule below.
"""

import statistics
from datetime import date, timedelta
from typing import Any

FACTOR = 3.0
MIN_EXCESS = 150
WINDOW_WEEKS = 4
MIN_REFERENCES = 3


def components_from_rows(rows: list[dict[str, Any]]) -> dict[str, dict[date, int]]:
    """
    Split per-source daily rows into data streams (bikes / scooters of each source).

    Days on which the whole location counted nothing are dropped as outages, like in
    :func:`bikecounters_web.yoy.daily_totals`, so they do not pull the reference down.

    :param rows: Rows with ``'source_id'``, ``'ts'`` (``YYYY-MM-DD...``), ``'bikes'`` and ``'scooters'``.
    :return: ``{'<source_id>:bikes' | '<source_id>:scooters': {date: count}}``.
    """
    totals: dict[date, int] = {}
    for row in rows:
        day = date.fromisoformat(row['ts'][:10])
        totals[day] = totals.get(day, 0) + row['bikes'] + row['scooters']

    components: dict[str, dict[date, int]] = {}
    for row in rows:
        day = date.fromisoformat(row['ts'][:10])
        if totals[day] == 0:
            continue
        for kind in ('bikes', 'scooters'):
            components.setdefault(f"{row['source_id']}:{kind}", {})[day] = row[kind]
    return components


def reference(series: dict[date, int], day: date, window_weeks: int = WINDOW_WEEKS) -> float | None:
    """
    Typical value of a day: median of the same weekday in the surrounding weeks.

    Using the same weekday follows the weekly pattern, the median ignores a few corrupted
    neighbours, and the symmetric window follows the season.

    :param series: Counts per day.
    :param day: Day to get the reference for (its own value is not used).
    :param window_weeks: Number of weeks to look before and after ``day``.
    :return: The median, or ``None`` if fewer than :data:`MIN_REFERENCES` neighbours have data.
    """
    neighbours = [day + timedelta(weeks=sign * week) for week in range(1, window_weeks + 1) for sign in (-1, 1)]
    values = [series[n] for n in neighbours if n in series]
    if len(values) < MIN_REFERENCES:
        return None
    return statistics.median(values)


def detect_outliers(
    components: dict[str, dict[date, int]],
    factor: float = FACTOR,
    min_excess: int = MIN_EXCESS,
) -> set[date]:
    """
    Days on which any data stream is far above its reference.

    A stream is an outlier on a day if its count exceeds ``factor`` times the reference and
    also exceeds it by at least ``min_excess`` (so tiny winter counts do not trigger it).
    Only spikes are detected; zero days are already treated as missing.

    :param components: Data streams, as returned by :func:`components_from_rows`.
    :param factor: Minimal ratio of the count to its reference.
    :param min_excess: Minimal absolute difference between the count and its reference.
    :return: Days flagged as outliers.
    """
    flagged: set[date] = set()
    for series in components.values():
        for day, count in series.items():
            ref = reference(series, day)
            if ref is not None and count > factor * ref and count - ref >= min_excess:
                flagged.add(day)
    return flagged


def parse_days(specs: list[str]) -> set[date]:
    """
    Expand day specifications from the config.

    :param specs: Items ``'YYYY-MM-DD'`` or inclusive ranges ``'YYYY-MM-DD..YYYY-MM-DD'``.
    :raises ValueError: If an item is not a valid date or a range ends before it starts.
    :return: All days covered.
    """
    days: set[date] = set()
    for spec in specs:
        first, separator, last = spec.partition('..')
        start = date.fromisoformat(first)
        end = date.fromisoformat(last) if separator else start
        if end < start:
            raise ValueError(f"Day range {spec!r} ends before it starts.")
        days.update(start + timedelta(days=i) for i in range((end - start).days + 1))
    return days


def excluded_days(
    components: dict[str, dict[date, int]],
    exclude: list[str],
    include: list[str],
) -> set[date]:
    """
    Days to leave out of charts and statistics of a location.

    :param components: Data streams, as returned by :func:`components_from_rows`.
    :param exclude: Day specifications always excluded (known incidents), see :func:`parse_days`.
    :param include: Day specifications never excluded (false positives of the detector).
    :return: Detected outliers minus ``include``, plus ``exclude``.
    """
    return (detect_outliers(components) - parse_days(include)) | parse_days(exclude)
