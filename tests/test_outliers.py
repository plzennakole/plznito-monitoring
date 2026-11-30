# Copyright 2026 Plzeň na kole Inc. All rights reserved.
from datetime import date, timedelta
from unittest.mock import patch

import pytest
from flask.testing import FlaskClient

from app import bikecounters
from bikecounters_web import outliers

START = date(2026, 3, 2)  # a Monday


def _days(n: int) -> list[date]:
    return [START + timedelta(days=i) for i in range(n)]


def _flat(n: int, value: int) -> dict[date, int]:
    return dict.fromkeys(_days(n), value)


# ── components_from_rows ─────────────────────────────────────────────────────


def test_components_from_rows_splits_sources_and_kinds() -> None:
    rows = [
        {'source_id': 'a', 'ts': '2026-03-02', 'bikes': 10, 'scooters': 1},
        {'source_id': 'b', 'ts': '2026-03-02', 'bikes': 20, 'scooters': 2},
    ]
    assert outliers.components_from_rows(rows) == {
        'a:bikes': {date(2026, 3, 2): 10},
        'a:scooters': {date(2026, 3, 2): 1},
        'b:bikes': {date(2026, 3, 2): 20},
        'b:scooters': {date(2026, 3, 2): 2},
    }


def test_components_from_rows_drops_outage_days_of_the_whole_location() -> None:
    rows = [
        {'source_id': 'a', 'ts': '2026-03-02', 'bikes': 0, 'scooters': 0},
        {'source_id': 'b', 'ts': '2026-03-02', 'bikes': 0, 'scooters': 0},
        {'source_id': 'a', 'ts': '2026-03-03', 'bikes': 0, 'scooters': 0},
        {'source_id': 'b', 'ts': '2026-03-03', 'bikes': 5, 'scooters': 0},
    ]
    components = outliers.components_from_rows(rows)
    assert components['a:bikes'] == {date(2026, 3, 3): 0}
    assert components['b:bikes'] == {date(2026, 3, 3): 5}


# ── reference ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    'series, day, expected',
    [
        # Same weekday ±4 weeks, own value ignored.
        ({**_flat(63, 100), START + timedelta(weeks=4): 9999}, START + timedelta(weeks=4), 100),
        # Median ignores a corrupted neighbour.
        ({**_flat(63, 100), START + timedelta(weeks=3): 9999}, START + timedelta(weeks=4), 100),
        # Other weekdays do not count.
        (
            {
                START: 10,
                START + timedelta(days=1): 1000,
                START + timedelta(weeks=1): 20,
                START + timedelta(weeks=2): 30,
            },
            START + timedelta(weeks=3),
            20,
        ),
        # Fewer than MIN_REFERENCES neighbours.
        ({START: 10, START + timedelta(weeks=1): 20}, START + timedelta(weeks=2), None),
        ({}, START, None),
    ],
)
def test_reference(series: dict[date, int], day: date, expected: float | None) -> None:
    assert outliers.reference(series, day) == expected


# ── detect_outliers ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    'series, expected',
    [
        # Flat series: nothing.
        (_flat(63, 500), set()),
        # 3× the reference is not enough, more is.
        ({**_flat(63, 100), START + timedelta(weeks=4): 300}, set()),
        ({**_flat(63, 100), START + timedelta(weeks=4): 301}, {START + timedelta(weeks=4)}),
        # Big ratio on tiny counts is ignored (excess below MIN_EXCESS).
        ({**_flat(63, 10), START + timedelta(weeks=4): 159}, set()),
        ({**_flat(63, 10), START + timedelta(weeks=4): 160}, {START + timedelta(weeks=4)}),
        # Spike at the edges of the series is still found (one-sided window).
        ({**_flat(63, 100), START: 1000}, {START}),
        ({**_flat(63, 100), START + timedelta(days=62): 1000}, {START + timedelta(days=62)}),
        # Too short to have a reference: nothing.
        ({START: 100, START + timedelta(weeks=1): 1000}, set()),
        # Drops are not outliers (zeros are handled as missing days elsewhere).
        ({**_flat(63, 1000), START + timedelta(weeks=4): 1}, set()),
    ],
)
def test_detect_outliers_single_stream(series: dict[date, int], expected: set[date]) -> None:
    assert outliers.detect_outliers({'s': series}) == expected


def test_detect_outliers_follows_season() -> None:
    # Traffic doubling over two months is not an outlier.
    ramp = {day: 100 + 2 * i for i, day in enumerate(_days(63))}
    assert outliers.detect_outliers({'s': ramp}) == set()


def test_detect_outliers_corrupted_stream_vs_busy_day() -> None:
    """Karlovarská, May 2026: one stream explodes; a sunny Sunday raises all streams ~2.5× and is kept."""
    days = _days(63)
    bikes = dict.fromkeys(days, 300)
    scooters = dict.fromkeys(days, 50)
    sunny = START + timedelta(weeks=2, days=6)
    bikes[sunny], scooters[sunny] = 750, 125
    corrupted = _days(63)[30:37]
    for day in corrupted:
        scooters[day] = 1000
    assert outliers.detect_outliers({'in:bikes': bikes, 'in:scooters': scooters}) == set(corrupted)


# ── parse_days / excluded_days ───────────────────────────────────────────────


@pytest.mark.parametrize(
    'specs, expected',
    [
        ([], set()),
        (['2026-05-04'], {date(2026, 5, 4)}),
        (['2026-05-04..2026-05-06'], {date(2026, 5, 4), date(2026, 5, 5), date(2026, 5, 6)}),
        (['2026-05-04..2026-05-04'], {date(2026, 5, 4)}),
        (['2026-12-31..2027-01-01', '2026-06-01'], {date(2026, 12, 31), date(2027, 1, 1), date(2026, 6, 1)}),
    ],
)
def test_parse_days(specs: list[str], expected: set[date]) -> None:
    assert outliers.parse_days(specs) == expected


@pytest.mark.parametrize('specs', [['2026-05-06..2026-05-04'], ['2026-13-01'], ['2026-05-04..'], ['yesterday']])
def test_parse_days_rejects_invalid(specs: list[str]) -> None:
    with pytest.raises(ValueError):
        outliers.parse_days(specs)


def test_excluded_days_applies_overrides() -> None:
    spike = START + timedelta(weeks=4)
    other_spike = START + timedelta(weeks=5)
    series = {**_flat(63, 100), spike: 1000, other_spike: 1000}
    result = outliers.excluded_days({'s': series}, exclude=['2026-03-03'], include=[other_spike.isoformat()])
    assert result == {spike, date(2026, 3, 3)}


def test_every_configured_override_is_valid() -> None:
    from bikecounters_web import config

    for loc in config.LOCATIONS:
        outliers.parse_days(loc.get('exclude_days', []))
        outliers.parse_days(loc.get('include_days', []))


# ── Routes ───────────────────────────────────────────────────────────────────


def _source_rows(series: dict[date, int], source_id: str = 'eco_300048587_in') -> list[dict]:
    return [{'source_id': source_id, 'ts': day.isoformat(), 'bikes': n, 'scooters': 0} for day, n in series.items()]


def _fake_query(series: dict[date, int]):
    def fake(sql: str, params: list) -> list[dict]:
        if 'GROUP BY source_id, substr' in sql:
            return _source_rows(series)
        if 'GROUP BY substr(ts, 1, 10)' in sql:
            return [{'ts': day.isoformat(), 'bikes': n, 'scooters': 0} for day, n in series.items()]
        return []

    return fake


def test_api_outliers_lists_auto_and_manual_days(client: FlaskClient) -> None:
    spike = START + timedelta(weeks=4)
    series = {**_flat(63, 100), spike: 1000}
    with patch.object(bikecounters, 'query', side_effect=_fake_query(series)):
        body = client.get('/bikecounters/api/outliers/eco_karlovarska').get_json()
    days = {d['date']: d for d in body['days']}
    assert days[spike.isoformat()] == {'date': spike.isoformat(), 'total': 1000, 'origin': 'auto'}
    assert days['2026-05-04'] == {'date': '2026-05-04', 'total': 0, 'origin': 'manual'}
    assert len(days) == 1 + 9


def test_api_outliers_unknown_location(client: FlaskClient) -> None:
    assert client.get('/bikecounters/api/outliers/nope').status_code == 404


def test_api_counts_reports_excluded_days(client: FlaskClient) -> None:
    spike = START + timedelta(weeks=4)
    with patch.object(bikecounters, 'query', side_effect=_fake_query({**_flat(63, 100), spike: 1000})):
        body = client.get('/bikecounters/api/counts/eco_prazdroj').get_json()
    assert body['excluded'] == [spike.isoformat()]


def test_api_yoy_treats_outlier_days_as_missing(client: FlaskClient) -> None:
    series = {**_flat(63, 100), **{day.replace(year=2025): 100 for day in _days(63)}}
    spike = START + timedelta(weeks=4)
    series[spike] = 1000
    with (
        patch.object(bikecounters, 'query', side_effect=_fake_query(series)),
        patch.object(bikecounters, '_yoy_ref_date', return_value=START + timedelta(days=62)),
    ):
        body = client.get('/bikecounters/api/yoy/eco_prazdroj').get_json()
    assert body['ytd'] == {'current': 6200, 'previous': 6200, 'days': 62, 'pct': 0.0}
