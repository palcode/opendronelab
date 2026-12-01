#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Pallab Sarkar
# run-vio-baseline.sh: N consecutive VIO+EKF2 square flights with matching metrics.
# Assumes odl-sim is up (WORLD=vio_test MODEL=gz_x500_mono_cam). If no
# QGroundControl is running it starts the AppImage (headless PX4 will not arm
# without a GCS) and stops that instance on exit, like run-regression.sh.
# ODL_TEST_SUPPRESS_VIO=1 (tests only): do not start OpenVINS.
# Restarts vio.launch between runs so a post-land OV diverge does not poison the next flight.
# Usage: ./scripts/run-vio-baseline.sh [N] [bag_duration]
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
CONTAINER_NAME="odl-sim"
NUM_RUNS="${1:-3}"
BAG_DURATION="${2:-100}"
STAMP="$(date +%Y%m%d_%H%M%S)"
SUMMARY_DIR="/data/results/vio_baseline_${STAMP}"
FLIGHT_CMD="${FLIGHT_CMD:-ros2 run drone_flight_cpp square_flight_cpp}"

# Container ROS env (overlays, PYTHONPATH, ROS_DOMAIN_ID, discovery): scripts/container-env.sh
SOURCE_CMD='source /workspace/scripts/container-env.sh || exit 1'

if ! docker ps --format '{{.Names}}' | grep -q "^${CONTAINER_NAME}$"; then
    echo "[ERROR] ${CONTAINER_NAME} not running" >&2
    exit 1
fi
# container-env.sh is read from the repo mounted at /workspace.
if ! docker exec "${CONTAINER_NAME}" test -r /workspace/scripts/container-env.sh; then
    echo "[ERROR] /workspace/scripts/container-env.sh not readable in ${CONTAINER_NAME}: the repo is not mounted at /workspace (start it with scripts/launch-sitl.sh)" >&2
    exit 1
fi

# Headless PX4 needs a GCS to pass preflight: start QGC unless one is open.
# shellcheck source=qgc-lib.sh
source "${REPO_DIR}/scripts/qgc-lib.sh"
qgc_state_reset
trap 'stop_our_qgc' EXIT
trap 'exit 130' INT TERM
start_our_qgc

# Recorded in summary.json (not part of the scenario fingerprint).
GIT_SHA="$(git -C "${REPO_DIR}" rev-parse HEAD 2>/dev/null || true)"
GIT_DIRTY=""
if [ -n "${GIT_SHA}" ]; then
    if GIT_STATUS="$(git -C "${REPO_DIR}" status --porcelain --untracked-files=no 2>/dev/null)" \
        && GIT_UNTRACKED="$(git -C "${REPO_DIR}" status --porcelain --untracked-files=all -- ros2_ws/src scripts 2>/dev/null)"; then
        if [ -n "${GIT_STATUS}" ] || [ -n "${GIT_UNTRACKED}" ]; then GIT_DIRTY=1; else GIT_DIRTY=0; fi
    fi
fi

OV_LAUNCH_ARGS=""
if [ "${ODL_TEST_SUPPRESS_VIO:-0}" = "1" ]; then
    echo "[WARN] ODL_TEST_SUPPRESS_VIO=1: OpenVINS is NOT started (test of the VIO-failure path)"
    OV_LAUNCH_ARGS=" start_openvins:=false"
fi

docker exec -u "$(id -u):$(id -g)" -e HOME=/tmp "${CONTAINER_NAME}" mkdir -p "${SUMMARY_DIR}"
echo "summary_dir=${SUMMARY_DIR}" | tee "${REPO_DIR}/logs/vio-baseline-${STAMP}.log"

_restart_vio() {
    echo "[INFO] (Re)starting vio.launch.py..."
    docker exec "${CONTAINER_NAME}" bash -lc 'pkill -f "[r]os2 launch drone_bringup vio" >/dev/null 2>&1 || true; pkill -f "[r]un_subscribe_msckf" >/dev/null 2>&1 || true; pkill -f "[g]round_truth_publisher" >/dev/null 2>&1 || true; pkill -f "[i]mage_bridge" >/dev/null 2>&1 || true; pkill -f "[p]arameter_bridge" >/dev/null 2>&1 || true; true'
    sleep 3
    docker exec -d -u "$(id -u):$(id -g)" -e HOME=/tmp -e ROS_DOMAIN_ID=42 \
        -e ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST "${CONTAINER_NAME}" \
        bash -lc "${SOURCE_CMD}; ros2 launch drone_bringup vio.launch.py gz_world:=vio_test gz_model:=x500_mono_cam_0${OV_LAUNCH_ARGS} > /tmp/vio-launch.log 2>&1"
    # Wait for odom topic (may appear only after OV init; wait for camera+imu first)
    for i in $(seq 1 30); do
        HAS_CAM=$(docker exec -u "$(id -u):$(id -g)" -e HOME=/tmp "${CONTAINER_NAME}" \
            bash -c "${SOURCE_CMD}; ros2 topic list" | grep -c '/camera/image_raw' || true)
        HAS_IMU=$(docker exec -u "$(id -u):$(id -g)" -e HOME=/tmp "${CONTAINER_NAME}" \
            bash -c "${SOURCE_CMD}; ros2 topic list" | grep -c '/sim/imu' || true)
        HAS_GT=$(docker exec -u "$(id -u):$(id -g)" -e HOME=/tmp "${CONTAINER_NAME}" \
            bash -c "${SOURCE_CMD}; ros2 topic list" | grep -c '/ground_truth/odometry' || true)
        if [ "${HAS_CAM}" != "0" ] && [ "${HAS_IMU}" != "0" ] && [ "${HAS_GT}" != "0" ]; then
            echo "[INFO] bridges up (cam/imu/gt) at try ${i}"
            return 0
        fi
        sleep 2
    done
    echo "[ERROR] vio bridges did not come up" >&2
    docker exec "${CONTAINER_NAME}" tail -40 /tmp/vio-launch.log || true
    return 1
}

_score_bag() {
    local bag="$1"
    local out="$2"
    docker exec -i -u "$(id -u):$(id -g)" \
      -e HOME=/tmp \
      -e ODL_BAG="${bag}" \
      -e ODL_OUT="${out}" \
      -e ODL_GIT_SHA="${GIT_SHA}" \
      -e ODL_GIT_DIRTY="${GIT_DIRTY}" \
      -e ODL_TEST_SUPPRESS_VIO="${ODL_TEST_SUPPRESS_VIO:-0}" \
      "${CONTAINER_NAME}" bash <<'OUTER_SH'
set -euo pipefail
source /workspace/scripts/container-env.sh

mkdir -p "${ODL_OUT}/tum_ekf2" "${ODL_OUT}/tum_vio"
ros2 run drone_localization localization_metrics "${ODL_BAG}" \
  --output-dir "${ODL_OUT}" --metrics-name metrics_ekf2.json --tum-dir "${ODL_OUT}/tum_ekf2" || true
ros2 run drone_localization localization_metrics "${ODL_BAG}" \
  --estimate-topic /ov_msckf/odomimu --estimate-frame enu \
  --output-dir "${ODL_OUT}" --metrics-name metrics_vio.json --tum-dir "${ODL_OUT}/tum_vio" || true
# set -e above is fail-closed for setup only: a metrics/evo step that fails
# (e.g. VIO never published, or no samples after the airborne mask) must not
# abort before summary.json is written. The parser below records None.
# Matching evo Umeyama for BOTH estimators
evo_ape tum "${ODL_OUT}/tum_ekf2/gt_ned.tum" "${ODL_OUT}/tum_ekf2/est_ned.tum" -r trans_part -a --project_to_plane xy > "${ODL_OUT}/evo_ekf2_ape_xy.txt" || true
evo_ape tum "${ODL_OUT}/tum_ekf2/gt_ned.tum" "${ODL_OUT}/tum_ekf2/est_ned.tum" -r trans_part -a > "${ODL_OUT}/evo_ekf2_ape_3d.txt" || true
evo_ape tum "${ODL_OUT}/tum_vio/gt_ned.tum" "${ODL_OUT}/tum_vio/est_ned.tum" -r trans_part -a --project_to_plane xy > "${ODL_OUT}/evo_vio_ape_xy.txt" || true
evo_ape tum "${ODL_OUT}/tum_vio/gt_ned.tum" "${ODL_OUT}/tum_vio/est_ned.tum" -r trans_part -a > "${ODL_OUT}/evo_vio_ape_3d.txt" || true
evo_ape tum "${ODL_OUT}/tum_ekf2/gt_ned.tum" "${ODL_OUT}/tum_ekf2/est_ned.tum" -r trans_part --project_to_plane xy > "${ODL_OUT}/evo_ekf2_ape_xy_noalign.txt" || true
# Parse helpers
python3 - <<'PY'
import json, math, os, re, pathlib, sys
out = pathlib.Path(os.environ['ODL_OUT'])
sys.path.insert(0, '/workspace/scripts')
from git_state import git_fields
from scoring_version import summary_scoring_version
bag = os.environ['ODL_BAG']
def ape_rmse(path):
    # None (JSON null), not NaN: keep summary.json strict JSON. A missing
    # or unparsable evo output (failed evo_ape) is also None.
    if not path.exists():
        return None
    t = path.read_text(errors='replace')
    m = re.search(r'rmse\s+([0-9.]+)', t)
    return float(m.group(1)) if m else None
def json_safe(v):
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v
def load_metrics(path):
    # localization_metrics exits 1 with no file on an empty estimate topic
    # (and with null metrics on an empty airborne mask). Missing or
    # unreadable file -> {} so every field below becomes None.
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}
ekf2 = load_metrics(out/'metrics_ekf2.json')
vio = load_metrics(out/'metrics_vio.json')
summary = {
  'bag': bag,
  'ekf2_origin_h_rmse': ekf2.get('horizontal_rmse'),
  'ekf2_origin_v_rmse': ekf2.get('vertical_rmse'),
  'ekf2_origin_samples': ekf2.get('num_samples'),
  'vio_origin_h_rmse': vio.get('horizontal_rmse'),
  'vio_origin_v_rmse': vio.get('vertical_rmse'),
  'vio_origin_samples': vio.get('num_samples'),
  'ekf2_umeyama_xy_rmse': ape_rmse(out/'evo_ekf2_ape_xy.txt'),
  'ekf2_umeyama_3d_rmse': ape_rmse(out/'evo_ekf2_ape_3d.txt'),
  'vio_umeyama_xy_rmse': ape_rmse(out/'evo_vio_ape_xy.txt'),
  'vio_umeyama_3d_rmse': ape_rmse(out/'evo_vio_ape_3d.txt'),
  'ekf2_noalign_xy_rmse': ape_rmse(out/'evo_ekf2_ape_xy_noalign.txt'),
  'vio_pose_jumps': vio.get('pose_jumps'),
}
summary = {k: json_safe(v) for k, v in summary.items()}
# How the numbers were scored (ODL-118/119); not in the fingerprint.
summary['scoring_version'] = summary_scoring_version(ekf2, vio)
summary.update(git_fields())
if os.environ.get('ODL_TEST_SUPPRESS_VIO') == '1':
    summary['test_suppress_vio'] = True
(out/'summary.json').write_text(json.dumps(summary, indent=2, allow_nan=False))
print(json.dumps(summary, indent=2))
# Health: VIO umeyama xy under 5 m and samples > 500 (missing = unhealthy)
xy = summary['vio_umeyama_xy_rmse']
n = summary['vio_origin_samples']
healthy = xy is not None and n is not None and xy < 5.0 and n > 500
print('VIO_HEALTHY=' + ('1' if healthy else '0'))
PY
OUTER_SH
}

for run in $(seq 1 "${NUM_RUNS}"); do
    echo ""
    echo "================================================================"
    echo "  VIO baseline run ${run}/${NUM_RUNS}"
    echo "================================================================"
    _restart_vio
    # Wait until KLT is producing disparity stats (features), not a fixed sleep.
    # Init itself should happen on takeoff jerk (init_dyn_use=false).
    "${REPO_DIR}/scripts/wait-ov-features.sh" /tmp/vio-launch.log 60
    sleep 2
    RUN_OUT="${SUMMARY_DIR}/run${run}"
    docker exec -u "$(id -u):$(id -g)" -e HOME=/tmp "${CONTAINER_NAME}" mkdir -p "${RUN_OUT}"

    # Per-run bag path so NUM_RUNS>1 does not re-score run 1's bag.
    RUN_BAG_STAMP="${STAMP}_run${run}"
    BAG="/data/bags/${RUN_BAG_STAMP}"
    if docker exec -u "$(id -u):$(id -g)" -e HOME=/tmp -e ODL_BAG="${BAG}" "${CONTAINER_NAME}" \
        bash -c 'test -d "${ODL_BAG}"'; then
        echo "[ERROR] bag path ${BAG} already exists; refusing to record over it" >&2
        exit 1
    fi
    echo "[INFO] Recording ${BAG_DURATION}s -> ${BAG}..."
    BAG_PATH="${BAG}" "${REPO_DIR}/scripts/record-bag.sh" "${BAG_DURATION}" --vio &
    RECORD_PID=$!
    sleep 5

    echo "[INFO] Flight..."
    if docker exec -u "$(id -u):$(id -g)" -e HOME=/tmp "${CONTAINER_NAME}" \
        bash -c "${SOURCE_CMD}; timeout 120 ${FLIGHT_CMD}"; then
        echo "[INFO] Mission OK"
        echo "mission=success" > "${REPO_DIR}/logs/vio-run${run}-mission.txt"
    else
        echo "[WARN] Mission failed/timeout"
        echo "mission=fail" > "${REPO_DIR}/logs/vio-run${run}-mission.txt"
    fi
    wait "${RECORD_PID}" || true

    if ! docker exec -u "$(id -u):$(id -g)" -e HOME=/tmp -e ODL_BAG="${BAG}" "${CONTAINER_NAME}" \
        bash -c 'test -d "${ODL_BAG}"'; then
        echo "[ERROR] expected bag ${BAG} missing" >&2
        exit 1
    fi
    echo "[INFO] Scoring ${BAG} -> ${RUN_OUT}"
    _score_bag "${BAG}" "${RUN_OUT}" | tee "${REPO_DIR}/logs/vio-run${run}-score.txt"
    # Copy bag id
    echo "${BAG}" > "${REPO_DIR}/logs/vio-run${run}-bag.txt"
done

# Aggregate means
docker exec -i -u "$(id -u):$(id -g)" \
  -e HOME=/tmp \
  -e ODL_SUMMARY_DIR="${SUMMARY_DIR}" \
  "${CONTAINER_NAME}" bash <<'OUTER_SH' | tee "${REPO_DIR}/logs/vio-baseline-${STAMP}-aggregate.txt"
set -euo pipefail
source /workspace/scripts/container-env.sh

python3 - <<'PY'
import json, math, os, pathlib
root = pathlib.Path(os.environ['ODL_SUMMARY_DIR'])
runs = sorted(root.glob('run*/summary.json'))
def _clean(v):
    # Older summaries may hold NaN; aggregate.json stays strict JSON.
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_clean(x) for x in v]
    return v
rows = [_clean(json.loads(p.read_text())) for p in runs]
def mean(key):
    # Runs where a metric is missing (None, e.g. VIO produced no data) are
    # left out of the mean but kept in _vals so the gap stays visible.
    vals = [r.get(key) for r in rows]
    nums = [v for v in vals if isinstance(v, (int, float)) and math.isfinite(v)]
    return (sum(nums)/len(nums) if nums else None), vals
out = {'n': len(rows), 'runs': rows}
for k in ['ekf2_origin_h_rmse','ekf2_origin_v_rmse','vio_origin_h_rmse','vio_origin_v_rmse',
          'ekf2_umeyama_xy_rmse','ekf2_umeyama_3d_rmse','vio_umeyama_xy_rmse','vio_umeyama_3d_rmse']:
    m, vals = mean(k)
    out[k+'_mean'] = m
    out[k+'_vals'] = vals
(root/'aggregate.json').write_text(json.dumps(out, indent=2, allow_nan=False))
print(json.dumps(out, indent=2))
def _healthy(r):
    xy, n = r.get('vio_umeyama_xy_rmse'), r.get('vio_origin_samples')
    return xy is not None and n is not None and xy < 5.0 and n > 500
healthy = sum(1 for r in rows if _healthy(r))
print(f'HEALTHY_RUNS={healthy}/{len(rows)}')
PY
OUTER_SH

echo "[INFO] Baseline complete: ${SUMMARY_DIR}"
