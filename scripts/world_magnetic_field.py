#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Pallab Sarkar
"""PX4 geo_lookup magnetic field for Gazebo worlds (ODL-146).

Gazebo/SDFormat <magnetic_field> is in tesla, ENU (x east, y north, z up).
PX4 EKF2 (EKF2_DECL_TYPE bit 0) converts magnetometer heading to true
heading with get_mag_declination_degrees() from
src/lib/world_magnetic_model (IGRF grid generated 22 Jan 2018). If the
world field's declination does not match that lookup at the world's
spherical_coordinates, EKF2 heading is a stable ~14° off GT yaw and the
vision bridge, which aligns to that heading, inherits the offset.

This module bilinearly interpolates declination, inclination and total
strength from the four PX4 table corners of the 5° cell that contains a
lat/lon, then converts (D, I, F) to an ENU vector.

The table values are copied from PX4-Autopilot
src/lib/world_magnetic_model/test_geo_lookup.cpp (the public expected
values of that 2018 grid). They are enough for the Zurich SITL origin
used by every first-party world (45–50 N, 5–10 E). A world outside
that cell is rejected so we do not silently invent a field.

CLI (repo root):
  python3 scripts/world_magnetic_field.py
  python3 scripts/world_magnetic_field.py --worlds-dir worlds
Exits 0 if every *.sdf with spherical_coordinates has a field matching
the lookup; 1 otherwise.
"""
from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

# PX4 test_geo_lookup.cpp: get_mag_declination_degrees / inclination /
# strength_tesla at the 5° cell covering Zurich (47.4 N, 8.55 E).
# Strength is stored in nT (the test multiplies tesla by 1e9).
PX4_GEO_CELL_2018: Dict[Tuple[int, int], Tuple[float, float, float]] = {
    (45, 5): (2.6, 60.9, 47342.0),
    (45, 10): (3.7, 61.3, 47694.0),
    (50, 5): (2.6, 65.5, 48868.0),
    (50, 10): (3.9, 65.9, 49154.0),
}
CELL_LATS = (45, 50)
CELL_LONS = (5, 10)

# Rounded ENU tesla vector written into the Zurich-origin worlds. The
# unrounded lookup at 47.397742 N, 8.545594 E is
# 1.301205e-06  2.159589e-05  -4.318457e-05 T (D=3.448°, I=63.390°, F=48301 nT).
ZURICH_VIO_LAT = 47.397742
ZURICH_VIO_LON = 8.545594
ZURICH_ENU_TESLA = (1.301e-06, 2.160e-05, -4.318e-05)

# Compare written fields by D/I/F, not raw components (we deliberately
# write a rounded vector).
MAX_DECL_ERR_DEG = 0.05
MAX_INC_ERR_DEG = 0.05
MAX_F_ERR_NT = 50.0


def bilerp(v00: float, v10: float, v01: float, v11: float,
           fx: float, fy: float) -> float:
    """v00=(lat0,lon0), v10=(lat1,lon0), v01=(lat0,lon1), v11=(lat1,lon1)."""
    return ((1.0 - fx) * (1.0 - fy) * v00
            + fx * (1.0 - fy) * v10
            + (1.0 - fx) * fy * v01
            + fx * fy * v11)


def px4_geo_lookup(lat_deg: float, lon_deg: float) -> Tuple[float, float, float]:
    """Return (declination_deg, inclination_deg, strength_nT) from the PX4 cell."""
    lat0, lat1 = CELL_LATS
    lon0, lon1 = CELL_LONS
    if not (lat0 <= lat_deg <= lat1 and lon0 <= lon_deg <= lon1):
        raise ValueError(
            f'lat/lon {lat_deg}, {lon_deg} is outside the vendored PX4 '
            f'geo cell {lat0}–{lat1} N, {lon0}–{lon1} E'
        )
    fx = (lat_deg - lat0) / (lat1 - lat0)
    fy = (lon_deg - lon0) / (lon1 - lon0)
    corners = [
        PX4_GEO_CELL_2018[(lat0, lon0)],
        PX4_GEO_CELL_2018[(lat1, lon0)],
        PX4_GEO_CELL_2018[(lat0, lon1)],
        PX4_GEO_CELL_2018[(lat1, lon1)],
    ]
    d, i, f = (
        bilerp(*(c[k] for c in corners), fx, fy) for k in range(3)
    )
    return d, i, f


def enu_tesla_from_dif(decl_deg: float, inc_deg: float,
                       strength_nT: float) -> Tuple[float, float, float]:
    """WMM/IGRF (D east, I down, F) -> SDFormat ENU tesla (east, north, up)."""
    f = strength_nT * 1e-9
    inc = math.radians(inc_deg)
    dec = math.radians(decl_deg)
    h = f * math.cos(inc)
    z_down = f * math.sin(inc)
    east = h * math.sin(dec)
    north = h * math.cos(dec)
    return east, north, -z_down


def dif_from_enu_tesla(east: float, north: float, up: float) -> Tuple[float, float, float]:
    """Inverse of enu_tesla_from_dif: (D deg, I deg, F nT)."""
    down = -up
    horiz = math.hypot(east, north)
    decl = math.degrees(math.atan2(east, north))
    inc = math.degrees(math.atan2(down, horiz))
    f_nT = math.sqrt(east * east + north * north + up * up) * 1e9
    return decl, inc, f_nT


def expected_enu_tesla(lat_deg: float, lon_deg: float) -> Tuple[float, float, float]:
    d, i, f = px4_geo_lookup(lat_deg, lon_deg)
    return enu_tesla_from_dif(d, i, f)


def parse_world_sdf(text: str) -> dict:
    def _first(pattern: str) -> Optional[str]:
        m = re.search(pattern, text)
        return m.group(1).strip() if m else None

    name = _first(r'<world\b[^>]*\bname="([^"]+)"')
    lat = _first(r'<latitude_deg>\s*([^<]+?)\s*</latitude_deg>')
    lon = _first(r'<longitude_deg>\s*([^<]+?)\s*</longitude_deg>')
    field = _first(r'<magnetic_field>\s*([^<]+?)\s*</magnetic_field>')
    vec = None
    if field:
        parts = field.split()
        if len(parts) != 3:
            raise ValueError(f'bad magnetic_field {field!r}')
        vec = (float(parts[0]), float(parts[1]), float(parts[2]))
    return {
        'name': name,
        'lat': float(lat) if lat is not None else None,
        'lon': float(lon) if lon is not None else None,
        'field_enu_tesla': vec,
    }


def field_matches_lookup(lat: float, lon: float,
                         field: Tuple[float, float, float],
                         max_decl: float = MAX_DECL_ERR_DEG,
                         max_inc: float = MAX_INC_ERR_DEG,
                         max_f: float = MAX_F_ERR_NT) -> Tuple[bool, dict]:
    d_exp, i_exp, f_exp = px4_geo_lookup(lat, lon)
    d_got, i_got, f_got = dif_from_enu_tesla(*field)
    info = {
        'expected_dif': (d_exp, i_exp, f_exp),
        'got_dif': (d_got, i_got, f_got),
        'decl_err_deg': d_got - d_exp,
        'inc_err_deg': i_got - i_exp,
        'f_err_nT': f_got - f_exp,
    }
    ok = (
        abs(info['decl_err_deg']) <= max_decl
        and abs(info['inc_err_deg']) <= max_inc
        and abs(info['f_err_nT']) <= max_f
    )
    return ok, info


def iter_world_sdfs(worlds_dir: Path) -> Iterable[Path]:
    return sorted(worlds_dir.glob('*.sdf'))


def check_worlds(worlds_dir: Path) -> List[str]:
    errors: List[str] = []
    found = list(iter_world_sdfs(worlds_dir))
    if not found:
        return [f'no .sdf files in {worlds_dir}']
    for path in found:
        parsed = parse_world_sdf(path.read_text(encoding='utf-8'))
        label = f'{path.name} (world={parsed["name"]})'
        if parsed['lat'] is None or parsed['lon'] is None:
            errors.append(f'{label}: missing spherical_coordinates lat/lon')
            continue
        if parsed['field_enu_tesla'] is None:
            errors.append(f'{label}: missing <magnetic_field>')
            continue
        try:
            ok, info = field_matches_lookup(
                parsed['lat'], parsed['lon'], parsed['field_enu_tesla']
            )
        except ValueError as exc:
            errors.append(f'{label}: {exc}')
            continue
        if not ok:
            errors.append(
                f'{label} at {parsed["lat"]}, {parsed["lon"]}: field '
                f'{parsed["field_enu_tesla"]} has D/I/F '
                f'{info["got_dif"]} vs PX4 lookup {info["expected_dif"]} '
                f'(dD={info["decl_err_deg"]:.4f} dI={info["inc_err_deg"]:.4f} '
                f'dF={info["f_err_nT"]:.1f} nT)'
            )
    return errors


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        '--worlds-dir',
        type=Path,
        default=Path(__file__).resolve().parents[1] / 'worlds',
        help='Directory of world SDF files (default: <repo>/worlds)',
    )
    args = parser.parse_args(argv)
    errors = check_worlds(args.worlds_dir)
    if errors:
        print('world magnetic field check FAILED:', file=sys.stderr)
        for e in errors:
            print(f'  - {e}', file=sys.stderr)
        return 1
    print(f'world magnetic field check OK ({args.worlds_dir})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
