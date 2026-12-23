"""A push writes mosaic panels as real sky positions.

The sync has its own copy of ACP's panel geometry, so the two are compared
here as well as the hours and degrees that reach Target Scheduler.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import app as app_module
from nina_ts_sync import convert, from_ts
from .plans import GEAR, PROFILE_ID, plan


def _targets(**kwargs):
    payload = convert.build_payload([plan("a", **kwargs)], GEAR, profile_id=PROFILE_ID)
    return [t for ts in payload.targets_by_project_guid.values() for t in ts]


@pytest.mark.parametrize("ra", [0.05, 359.95])
def test_a_mosaic_across_ra_zero_is_written_inside_0_to_24_hours(ra):
    """Rejects writing RA -0.1 h or 24.1 h for the panel past 0 h."""
    targets = _targets(ra=ra, dec=0.0, rows=1, cols=2)
    assert len(targets) == 2
    assert all(0.0 <= t.ra < 24.0 for t in targets), [t.ra for t in targets]
    assert sorted(t.ra > 12.0 for t in targets) == [False, True]


def test_a_mosaic_on_ra_zero_is_written_as_0_hours_not_24():
    """Rotated 180 degrees, one panel's RA comes out a rounding error below 0,
    and that modulo 360 is exactly 360.0."""
    targets = _targets(ra=0.0, dec=0.0, rot=180.0, rows=2, cols=1)
    assert len(targets) == 2
    assert all(0.0 <= t.ra < 24.0 for t in targets), [t.ra for t in targets]


def test_a_mosaic_imported_on_ra_zero_is_centred_on_0_not_360():
    """The same rounding, on the way back from Target Scheduler."""
    panels = [SimpleNamespace(ra=0.0, dec=0.5), SimpleNamespace(ra=-1e-17, dec=-0.5)]
    assert from_ts._center_of_panels(panels) == (0.0, 0.0)


def test_a_mosaic_over_the_pole_is_written_with_a_real_dec():
    """Rejects Dec above 90, and a clamp that would leave RA unturned."""
    targets = _targets(ra=40.0, dec=89.8, rows=2, cols=1)
    assert all(-90.0 <= t.dec <= 90.0 for t in targets), [t.dec for t in targets]
    assert sorted(round(t.ra * 15.0, 6) for t in targets) == [40.0, 220.0]


@pytest.mark.parametrize("centre", [(0.05, 0.0), (359.9, 67.0), (40.0, 89.8), (40.0, -89.8), (180.0, 20.0)])
def test_the_push_and_the_app_place_panels_the_same(centre):
    args = (*centre, 120.0, 90.0, 25.0, 2, 3, 10.0)
    assert convert._mosaic_panel_centers(*args) == app_module._mosaic_panel_centers(*args)
