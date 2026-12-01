# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Pallab Sarkar
"""World <magnetic_field> matches PX4 geo_lookup (ODL-146)."""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO / 'scripts'))

from world_magnetic_field import (  # noqa: E402
    MAX_DECL_ERR_DEG,
    MAX_F_ERR_NT,
    MAX_INC_ERR_DEG,
    PX4_GEO_CELL_2018,
    ZURICH_ENU_TESLA,
    ZURICH_VIO_LAT,
    ZURICH_VIO_LON,
    check_worlds,
    dif_from_enu_tesla,
    enu_tesla_from_dif,
    expected_enu_tesla,
    field_matches_lookup,
    parse_world_sdf,
    px4_geo_lookup,
)

WORLDS = REPO / 'worlds'


def test_lookup_returns_table_at_cell_corners():
    for (lat, lon), expected in PX4_GEO_CELL_2018.items():
        got = px4_geo_lookup(float(lat), float(lon))
        assert got == pytest.approx(expected, abs=1e-9)


def test_lookup_rejects_outside_vendored_cell():
    with pytest.raises(ValueError, match='outside'):
        px4_geo_lookup(40.0, 8.5)


def test_dif_round_trip():
    d, i, f = 3.448, 63.390, 48301.0
    east, north, up = enu_tesla_from_dif(d, i, f)
    d2, i2, f2 = dif_from_enu_tesla(east, north, up)
    assert d2 == pytest.approx(d, abs=1e-9)
    assert i2 == pytest.approx(i, abs=1e-9)
    assert f2 == pytest.approx(f, abs=1e-6)


def test_zurich_rounded_vector_matches_lookup():
    ok, info = field_matches_lookup(
        ZURICH_VIO_LAT, ZURICH_VIO_LON, ZURICH_ENU_TESLA
    )
    assert ok, info
    d, i, f = px4_geo_lookup(ZURICH_VIO_LAT, ZURICH_VIO_LON)
    assert d == pytest.approx(3.448, abs=0.002)
    assert i == pytest.approx(63.390, abs=0.002)
    assert f == pytest.approx(48301.0, abs=1.0)
    unrounded = expected_enu_tesla(ZURICH_VIO_LAT, ZURICH_VIO_LON)
    assert unrounded[0] == pytest.approx(1.301205e-06, rel=1e-6)
    assert unrounded[1] == pytest.approx(2.159589e-05, rel=1e-6)
    assert unrounded[2] == pytest.approx(-4.318457e-05, rel=1e-6)


def test_every_first_party_world_matches_px4_lookup():
    errors = check_worlds(WORLDS)
    assert errors == []


def test_each_world_declares_field_and_latlon():
    names = {
        'default.sdf',
        'detection_test.sdf',
        'vio_low_texture.sdf',
        'vio_test.sdf',
        'vio_wind.sdf',
    }
    found = {p.name for p in WORLDS.glob('*.sdf')}
    assert names <= found
    for name in names:
        parsed = parse_world_sdf((WORLDS / name).read_text(encoding='utf-8'))
        assert parsed['lat'] is not None
        assert parsed['lon'] is not None
        assert parsed['field_enu_tesla'] is not None
        d, i, f = dif_from_enu_tesla(*parsed['field_enu_tesla'])
        d_e, i_e, f_e = px4_geo_lookup(parsed['lat'], parsed['lon'])
        assert abs(d - d_e) <= MAX_DECL_ERR_DEG
        assert abs(i - i_e) <= MAX_INC_ERR_DEG
        assert abs(f - f_e) <= MAX_F_ERR_NT
        # After the fix, declination is the Zurich WMM/IGRF value, not 14°.
        assert 3.0 < d < 4.0
        assert math.isfinite(d)
