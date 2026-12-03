#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Pallab Sarkar

"""Judge one scenario summary.json against config/regression_thresholds.yaml."""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


def _load_thresholds(path: Path) -> dict:
    text = path.read_text()
    if yaml is not None:
        return yaml.safe_load(text)
    # Minimal fallback: not expected when PyYAML is installed (host and image).
    raise SystemExit(f'PyYAML required to read {path}')


def _finite(x) -> bool:
    # bool and str are not numbers here: float(True) == 1.0 and
    # float('0.5') would otherwise pass a gate (ODL-127).
    if x is None or isinstance(x, (bool, str)):
        return False
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _metric(x) -> bool:
    """A usable metric value: a finite, non-negative number."""
    return _finite(x) and float(x) >= 0.0


def _bad_detail(x) -> str:
    if not _finite(x):
        return f"{x!r} (not finite)"
    return f"{x!r} (negative)"


def _count(x) -> bool:
    """A usable count: a finite, non-negative whole number (0.9 is not 0)."""
    return _metric(x) and float(x).is_integer()


def scenario_thresholds(thresholds: dict, scenario: str) -> dict:
    """defaults + per-scenario overrides, as applied by judge().

    A scenario ``proposed:`` mapping is metadata for report-only checks and
    is not merged into the official thresholds (see proposed_thresholds()).
    """
    defaults = dict(thresholds.get('defaults') or {})
    sc = dict(defaults)
    sc.update((thresholds.get('scenarios') or {}).get(scenario) or {})
    sc.pop('proposed', None)
    return sc


def proposed_thresholds(thresholds: dict, scenario: str):
    """Official merged thresholds with a scenario ``proposed:`` overlay, or None.

    Report-only (MAS-11). Official ``pass`` / ``pass_at_1`` / overall* still
    use scenario_thresholds() and ignore this overlay, so writing proposed
    numbers does not change verdicts until they are copied onto the official
    keys (Pallab's decision).
    """
    raw = (thresholds.get('scenarios') or {}).get(scenario) or {}
    proposed = raw.get('proposed')
    if not isinstance(proposed, dict) or not proposed:
        return None
    sc = scenario_thresholds(thresholds, scenario)
    sc.update(proposed)
    sc.pop('proposed', None)
    return sc


def vio_init_attempts_for(thresholds: dict, scenario: str, default: int = 3) -> int:
    """Max flight attempts for land-and-retry: vio_init_retries_max + 1.

    When the scenario has no vio_init_retries_max (e.g. faster_motion_aggressive,
    which does not hold for VIO), keep the historical default of 3. The runner
    still only retries when HOLD_FOR_TOPIC and VIO_INIT_WINDOW are set.
    """
    sc = scenario_thresholds(thresholds, scenario)
    if sc.get('vio_init_retries_max') is None:
        return default
    return max(1, int(sc['vio_init_retries_max']) + 1)


def retries_used(summary: dict):
    """Retries actually performed (0 = first attempt scored).

    Prefer summary['vio_init_retries'] (written since 49ef570). Fall back to
    vio_init_attempts - 1 so we do not invent a second counter. None if neither
    field is usable (legacy summaries are treated as 0 retries by the judge).
    """
    val = summary.get('vio_init_retries')
    if _count(val):
        return int(val)
    attempts = summary.get('vio_init_attempts')
    if _count(attempts):
        return max(0, int(attempts) - 1)
    return None


def invalid_retry_fields(summary: dict) -> list:
    """Retry fields that are present but not whole non-negative numbers."""
    return [k for k in ('vio_init_retries', 'vio_init_attempts')
            if summary.get(k) is not None and not _count(summary.get(k))]


VIO_THRESHOLD_KEYS = (
    'vio_umeyama_xy_rmse_max',
    'vio_umeyama_3d_rmse_max',
    'vio_origin_samples_min',
    'vio_init_retries_max',
)


def thresholds_scoring_version(thresholds: dict):
    """scoring_version the gates in this file were set under, or None."""
    val = thresholds.get('scoring_version')
    if val is None or isinstance(val, bool) or isinstance(val, str):
        return None
    try:
        v = int(val)
    except (TypeError, ValueError):
        return None
    return v if v >= 1 else None


def summary_scoring_version_value(summary: dict):
    """scoring_version that produced this summary; missing means v1."""
    val = summary.get('scoring_version')
    if val is None:
        return 1
    if isinstance(val, bool) or isinstance(val, str):
        return None
    try:
        v = int(val)
    except (TypeError, ValueError):
        return None
    return v if v >= 1 else None


def scoring_version_mismatch(summary: dict, thresholds: dict):
    """Warning text when the summary was scored under a different version."""
    expected = thresholds_scoring_version(thresholds)
    got = summary_scoring_version_value(summary)
    if expected is None or got is None or expected == got:
        return None
    return (f'warning: summary scoring_version={got} != '
            f'thresholds scoring_version={expected}')


def _prepare_score_vio(sc: dict) -> bool:
    """Drop inherited VIO keys on EKF2-only scenarios; return score_vio."""
    score_vio = bool(sc.get('score_vio', True))
    if not score_vio:
        for k in VIO_THRESHOLD_KEYS:
            sc.pop(k, None)
        sc['ov_published'] = False
    elif sc.get('vio_origin_samples_min') is None \
            and sc.get('ov_published', True) and not sc.get('non_gating', False):
        # Every gated VIO scenario needs a min scored-sample count, so a run
        # with ov_published=true but an empty airborne mask still fails.
        # vio_origin_samples_min normally comes from defaults; if a
        # scenario/defaults ever drop it, fall back to >= 1.
        sc['vio_origin_samples_min'] = 1
    return score_vio


def collect_checks(summary: dict, sc: dict) -> list:
    """Metric / mission / retry checks against already-merged ``sc``."""
    checks = []

    def add(name, ok, detail):
        checks.append({'name': name, 'pass': bool(ok), 'detail': detail})

    mission = summary.get('mission')
    add('mission', mission == sc.get('mission', 'success'),
        f"mission={mission!r} want={sc.get('mission')!r}")

    ov = summary.get('ov_published')
    add('ov_published', ov is True if sc.get('ov_published', True) else True,
        f"ov_published={ov}")

    def max_check(key, thr_key):
        val = summary.get(key)
        thr = sc.get(thr_key)
        if thr is None:
            return
        ok = _metric(val) and float(val) <= float(thr)
        add(key, ok, f"{val} <= {thr}" if _metric(val) else _bad_detail(val))

    def min_check(key, thr_key):
        val = summary.get(key)
        thr = sc.get(thr_key)
        if thr is None:
            return
        ok = _metric(val) and float(val) >= float(thr)
        add(key, ok, f"{val} >= {thr}" if _metric(val) else _bad_detail(val))

    max_check('ekf2_umeyama_xy_rmse', 'ekf2_umeyama_xy_rmse_max')
    max_check('ekf2_umeyama_3d_rmse', 'ekf2_umeyama_3d_rmse_max')
    max_check('ekf2_origin_h_rmse', 'ekf2_origin_h_rmse_max')
    max_check('ekf2_origin_v_rmse', 'ekf2_origin_v_rmse_max')
    min_check('ekf2_origin_samples', 'ekf2_origin_samples_min')
    max_check('vio_umeyama_xy_rmse', 'vio_umeyama_xy_rmse_max')
    max_check('vio_umeyama_3d_rmse', 'vio_umeyama_3d_rmse_max')
    min_check('vio_origin_samples', 'vio_origin_samples_min')

    retries = retries_used(summary)
    retries_max = sc.get('vio_init_retries_max')
    # Post-7a12881 summaries include scenario_fingerprint. Missing retry
    # fields on those are a failed check, not a silent 0. Older summaries
    # without the fingerprint keep the pre-49ef570 tolerant behaviour.
    fingerprinted = summary.get('scenario_fingerprint') is not None
    bad_retries = invalid_retry_fields(summary)
    missing_retries = retries is None
    if retries_max is not None:
        if bad_retries:
            add('vio_init_retries', False,
                'not a whole non-negative number: ' + ', '.join(
                    f'{k}={summary.get(k)!r}' for k in bad_retries))
        elif missing_retries and fingerprinted:
            add('vio_init_retries', False,
                'missing vio_init_retries/vio_init_attempts on a fingerprinted summary')
        else:
            used = 0 if retries is None else retries
            ok = _finite(used) and int(used) <= int(retries_max)
            add('vio_init_retries', ok,
                f"{used} <= {retries_max}" if _finite(used) else f"{used} (not finite)")
    return checks


def judge(summary: dict, thresholds: dict, scenario: str) -> dict:
    sc = scenario_thresholds(thresholds, scenario)
    known = scenario in (thresholds.get('scenarios') or {})
    # EKF2-only scenarios (score_vio: false, e.g. mc_gps on gz_x500): no
    # OpenVINS runs, so drop the inherited VIO defaults and the OV truth
    # check. EKF2 / mission checks still apply.
    score_vio = _prepare_score_vio(sc)

    checks = []

    def add(name, ok, detail):
        checks.append({'name': name, 'pass': bool(ok), 'detail': detail})

    # An unknown or null scenario used to be judged on the defaults alone
    # and could pass (ODL-127). It is a failed check now.
    if not known:
        add('scenario', False,
            f'unknown scenario {scenario!r}: no entry in thresholds scenarios')

    checks.extend(collect_checks(summary, sc))

    # Report-only VIO pose-jump diagnostic (ODL-86). Never included in
    # ``checks`` and never changes pass / pass_at_1 / the 0.70 gate.
    diagnostics = []
    jumps = summary.get('vio_pose_jumps') or summary.get('pose_jumps')
    if isinstance(jumps, dict):
        count = jumps.get('count', 0) or 0
        if count:
            detail = (
                f"count={count}, max={jumps.get('max_jump_m')} m "
                f"at t={jumps.get('max_jump_t_s')} s "
                f"(abs {jumps.get('max_jump_t_abs_s')} s, "
                f"dt={jumps.get('max_jump_dt_s')} s, "
                f"bound={jumps.get('max_jump_bound_m')} m, report-only)"
            )
        else:
            detail = 'count=0 (report-only)'
        diagnostics.append({
            'name': 'vio_pose_jumps',
            'gating': False,
            'count': int(count),
            'max_jump_m': jumps.get('max_jump_m'),
            'max_jump_t_s': jumps.get('max_jump_t_s'),
            'max_jump_t_abs_s': jumps.get('max_jump_t_abs_s'),
            'max_jump_dt_s': jumps.get('max_jump_dt_s'),
            'max_jump_bound_m': jumps.get('max_jump_bound_m'),
            'detail': detail,
        })

    passed = all(c['pass'] for c in checks)
    non_gating = bool(sc.get('non_gating', False))
    # pass@1: all checks passed and VIO started on the first attempt.
    retries = retries_used(summary)
    bad_retries = invalid_retry_fields(summary)
    missing_retries = retries is None
    fingerprinted = summary.get('scenario_fingerprint') is not None
    if bad_retries or (missing_retries and fingerprinted):
        pass_at_1 = False
    else:
        used_for_p1 = 0 if retries is None else retries
        pass_at_1 = bool(passed) and _finite(used_for_p1) and int(used_for_p1) == 0
    result = {
        'scenario': scenario,
        'pass': passed,
        'pass_at_1': pass_at_1,
        'non_gating': non_gating,
        'score_vio': score_vio,
        'checks': checks,
        'diagnostics': diagnostics,
        'summary': summary,
        'thresholds_applied': sc,
    }
    # Report-only proposed gates (MAS-11). Never included in pass / pass_at_1
    # / overall / overall_all_scenarios.
    prop_sc = proposed_thresholds(thresholds, scenario)
    if prop_sc is not None:
        _prepare_score_vio(prop_sc)
        proposed_checks = collect_checks(summary, prop_sc)
        result['proposed_checks'] = proposed_checks
        result['proposed_pass'] = all(c['pass'] for c in proposed_checks)
        result['proposed_thresholds_applied'] = prop_sc
    mismatch = scoring_version_mismatch(summary, thresholds)
    if mismatch:
        result['scoring_version_warning'] = mismatch
    return result



def overall_verdicts(pytest_pass: bool, judges: list, n_flights: int) -> dict:
    """Overall verdicts for a regression report.

    overall / overall_pass_at_1 use only gating scenarios when at least
    one gating flight was judged (non_gating known-limitation fails are
    ignored then). If n_flights > 0 but every judged flight is
    non_gating, overall and overall_pass_at_1 follow those flown results
    instead of the vacuous all([]) PASS (ODL-127). overall_all_scenarios
    always includes every flown scenario, including non_gating.
    When n_flights == 0, all three follow pytest_pass.
    """
    pytest_ok = bool(pytest_pass)
    if n_flights == 0:
        return {
            'overall': pytest_ok,
            'overall_pass_at_1': pytest_ok,
            'overall_all_scenarios': pytest_ok,
        }
    complete = len(judges) == n_flights
    gating = [j for j in judges if not j.get('non_gating')]
    scored = gating if gating else judges
    overall = pytest_ok and complete and all(j.get('pass') for j in scored)
    overall_pass_at_1 = (
        pytest_ok and complete and all(j.get('pass_at_1') for j in scored)
    )
    overall_all_scenarios = (
        pytest_ok and complete and all(j.get('pass') for j in judges)
    )
    return {
        'overall': overall,
        'overall_pass_at_1': overall_pass_at_1,
        'overall_all_scenarios': overall_all_scenarios,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--summary', required=False)
    ap.add_argument('--thresholds', required=True)
    ap.add_argument('--scenario', required=True)
    ap.add_argument('--out', required=False)
    ap.add_argument(
        '--print-vio-init-attempts', action='store_true',
        help='Print max land-and-retry attempts for this scenario and exit.')
    args = ap.parse_args()

    thresholds = _load_thresholds(Path(args.thresholds))
    if args.print_vio_init_attempts:
        print(vio_init_attempts_for(thresholds, args.scenario))
        return 0

    if not args.summary or not args.out:
        ap.error('--summary and --out are required unless --print-vio-init-attempts')

    summary = json.loads(Path(args.summary).read_text())
    result = judge(summary, thresholds, args.scenario)
    if result.get('scoring_version_warning'):
        print(result['scoring_version_warning'], file=sys.stderr)
    Path(args.out).write_text(json.dumps(result, indent=2) + '\n')
    printed = {
        'scenario': args.scenario,
        'pass': result['pass'],
        'pass_at_1': result['pass_at_1'],
        'non_gating': result['non_gating'],
    }
    if 'proposed_pass' in result:
        printed['proposed_pass'] = result['proposed_pass']
    if result.get('diagnostics'):
        printed['diagnostics'] = result['diagnostics']
    print(json.dumps(printed, indent=2))
    # Per-scenario exit still reflects this flight's checks. Overall
    # pass/fail in run-regression.sh ignores non_gating scenarios.
    return 0 if result['pass'] else 1


if __name__ == '__main__':
    sys.exit(main())
