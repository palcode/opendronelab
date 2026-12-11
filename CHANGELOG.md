# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

The verified path is software-in-the-loop. OpenDroneLab is **not
flight-certified**.

## [Unreleased]

### Fixed

- **Vision-bridge fails closed when no `vehicle_local_position` has been received.** `_local_position_is_fresh()` treated `_lp_rx_ns is None` as fresh, so alignment and (with inject fallbacks) publish could proceed without a PX4 receive time to extrapolate stamps from. Never-received now fails closed for freshness, the ODL-130 LP drop, and `px4_now_us` (no unextrapolated / absent PX4 timestamp is published), including when `max_local_position_age_s <= 0` (that value only disables the age check after an LP has been received). Inconsistent inject (`_px4_ts_us` set, `_lp_rx_ns` None) is also refused. Defaults, gates/thresholds, OpenVINS config, and GPS default (`EKF2_EV_CTRL=0`) unchanged.
- **Vision-bridge jump allowance capped at `max_input_gap_s`.** The in-air reset used `align_reset_jump_m + max_speed_mps * input_gap_s` with no cap on `input_gap_s`, so after a long OpenVINS outage a real VIO teleport (tens of metres) stayed within the widened limit and kept the stale alignment. The allowance gap is now `min(input_gap_s, max_input_gap_s)` so a jump larger than that capped allowance still clears `_yaw_off` / `_translation` and bumps `reset_counter`. A long gap alone does not clear the alignment. `max_input_gap_s <= 0` disables the cap (full `input_gap_s` used for the allowance). The publish gate pauses publishing during a long gap and resumes afterwards with the kept alignment; it does not clear alignment. Defaults, gates/thresholds, OpenVINS config, and GPS default (`EKF2_EV_CTRL=0`) unchanged.
- **Vision-bridge latent bugs from Hacker's nightly reports (2026-12-08 / 2026-12-09, MAS-18).** Default GPS path (`EKF2_EV_CTRL=0`) unchanged; no gate/threshold or OpenVINS config changes.
  - `_try_align` rejects a stale `vehicle_local_position` using the same `max_local_position_age_s` as the publish / ODL-130 drop, so a stalled LP cannot become the stored first in-air alignment.
  - A NaN/unknown heading resets the yaw-rate history and stillness timer; a PX4 timestamp going backwards restarts the stillness timeline (SITL restart with the bridge up).
  - OpenVINS samples older than new `max_ov_age_s` (default 0.5 s; `<= 0` disables) are dropped instead of being stamped as fresh; only negative ages or samples before `/clock` is flowing clamp to age 0.
  - Jump/reset check allows `align_reset_jump_m + max_speed_mps * dt` with `dt` capped at `max_input_gap_s` so a short transport dropout while moving is not treated as a VIO reset; a long gap alone does not clear alignment, but true tens-of-metres teleports after an outage still clear via the capped allowance. Design: use the existing gate `max_speed_mps` allowance rather than OV-reported speed.
  - `timestamp` / `timestamp_sample` use PX4 time extrapolated as `_px4_ts_us + (now - _lp_rx_ns)` so stamps stay monotonic between LP samples.
  - `align_max_yaw_rate_deg_s` and `align_min_still_s` accept int CLI overrides (`dynamic_typing`); six mypy Optional-narrowing errors in `_try_align` fixed.
- **`build-workspace.sh` pin stamp survives a plain rerun (ODL-124 follow-up).** A checkout/move writes `install/.px4_msgs_needs_rebuild`; VERIFY_ONLY and normal runs stay fail-closed until a successful rebuild clears the marker, so a second run cannot record the pin stamp for an install built from the old commit.

- **EV origin bootstrap yaw follows a settled PX4 heading (ODL-146 follow-up).** The opt-in `ev_origin_bootstrap` path (default still `false`) no longer sets `yaw_off = 0` and return before the yaw-settle gate. When bootstrapping, `yaw_off` is taken from the PX4 heading whenever it is finite and has settled under the same stillness/rate rules as a normal first take, even if `xy_valid` is false, so a non-zero OpenVINS start yaw is rotated into the PX4 heading. If the heading is missing, non-finite, or not settled, the node does not align yet. Translation still puts the current OpenVINS sample at the origin (PX4 position is not used while xy is invalid). Re-align after an OV jump still needs a valid PX4 position. The GPS-default path is unchanged.

- **SITL GPS-default EKF params forced every `launch-sitl.sh` boot.** `parameters.bson` can hold leftover `EKF2_EV_CTRL=7` / `EKF2_GPS_CTRL=0` from an EV-only session. `launch-sitl.sh` now always forwards `PX4_PARAM_EKF2_EV_CTRL=0` and `PX4_PARAM_EKF2_GPS_CTRL=7` (overridable for EV tests), the same `PX4_PARAM_*` overlay used for `CAL_MAG0_*OFF`. `PX4_PARAM_EKF2_HGT_REF` and `PX4_PARAM_EKF2_EV_DELAY` stay optional. The bson file is not deleted; the overlay makes those two leftover keys moot on the next launch.

- **Vacuous overall PASS when only non-gating flights ran (ODL-127).** `overall_verdicts` used `all([])` for `overall` / `overall_pass_at_1` when every judged flight was `non_gating`, so a run of only failing `fw_mission` or `low_texture` still reported overall PASS. If `n_flights > 0` and no gating judges are present, those two verdicts now follow the flown results (same as `overall_all_scenarios`). Default mixed regression is unchanged: a known-limitation fail is still ignored when a gating flight was also judged. `n_flights == 0` still follows pytest.

- **Stale `vehicle_local_position` no longer freezes EV timestamps when the publish gate is off (ODL-130).** The default 0.5 s `max_local_position_age_s` timeout (the ODL-130 design choice, same limit the ODL-147 publish gate already used) now also drops the sample when `ev_gate_enable` is false, so `VehicleOdometry.timestamp` cannot stick on the last PX4 clock sample. A value `<= 0` still disables the check. GPS-only default and `ev_origin_bootstrap` are unchanged.

- **EV-only first alignment (`ev_origin_bootstrap`, default off).** With GPS off, `_try_align` requires `xy_valid`/`z_valid`, which stay false until EKF2 has a horizontal reference, so the first alignment never happens (circular). A unit test with `xy_valid=False` and `publish_on_ground=True` records that default behaviour. A session-only GPS-off SITL flight (`EKF2_EV_CTRL=7`, `EKF2_GPS_CTRL=0`, `EKF2_HGT_REF=0`) confirmed it: `xy_valid` stayed false, 0 EV published, never armed. The new opt-in `ev_origin_bootstrap` takes the first align from the current OpenVINS pose as the local origin; re-align after an OV jump still needs a valid PX4 position. GPS-only default and regression gates are unchanged. In this SITL stack OpenVINS typically starts during the climb, so a GPS-off OFFBOARD square may still fail to arm unless `odomimu` is already publishing. `launch-sitl.sh` can forward session-only `PX4_PARAM_EKF2_GPS_CTRL` (unset keeps GPS on).


- **World magnetic field edit dropped (ODL-146).** A `<magnetic_field>` matching PX4's geo_lookup was considered and then dropped: Gazebo's magnetometer ignores the world element, so the change would have churned every scenario fingerprint for no effect on EKF2. World files and fingerprints match `main`. The ~14 deg on-ground EKF heading offset is documented in `docs/localization.md` (apparent declination from the simulated magnetometer axis mapping plus persisted `CAL_MAG0_*` offsets).

- **Vision-bridge yaw freeze at takeoff (ODL-146).** A new yaw alignment (first take, or after an OV jump) is allowed only when `|d(heading)/dt|` from `vehicle_local_position` is at or below `align_max_yaw_rate_deg_s` (default 5 deg/s, ROS param). Missing or non-finite yaw rate fails closed; a negative threshold disables the freeze. Once yaw is set it is still kept, and translation continues to refresh while landed. This avoids locking in a heading sample during the takeoff turn (~1–1.5° residual on the EV flights).

- **First alignment at any height (ODL-146).** The first vision-bridge alignment is exempt from `align_max_abs_z` (1.5 m) so it can be taken at hover once the yaw rate has settled for `align_min_still_s` (6 s, new). EKF2 heading converges for ~15 s after takeoff at a low rate, so the rate threshold alone locked in a heading 35-40 deg off (EV flight xy RMS 5.1 m); the yaw rate is also only trusted between local-position samples at most 0.25 s apart (a stream gap no longer counts as still). EV-only check flight now: alignment ~13 s after liftoff, EV frame -1.2 deg from GT, EKF2 xy RMS 0.26 m. With the yaw freeze alone, the baseline square never aligned before waypoint 0 and nothing was published in the air. Re-alignment after an OV jump still needs `|z| <= align_max_abs_z`.

- **Land/arming state age limit above PX4's 1 Hz heartbeat (found by the nightly validation, 2026-12-02).** `max_land_state_age_s` defaults to 2.0 s instead of 0.5 s. PX4 1.17 publishes `vehicle_land_detected` on change or at 1 Hz and `vehicle_status` at 2 Hz, so the receive-time age passed 0.5 s about every second, reset the resume window, and `vision_px4_bridge` published 0 EV messages in the air (also with `publish_on_ground`). Tests now send land_detected at 1 Hz and status at 2 Hz.

### Added

- **SITL on-ground heading: clear stale `CAL_MAG0_*OFF` (MAS-15).** Persisted hard-iron offsets (0.0296, -0.0013, 0.0227 gauss in `parameters.bson` since 2026-11-24) accounted for ~7.8 deg of the ~14 deg ground heading error. posix `rcS` keeps `CAL_*` across `SYS_AUTOCONFIG`, so `scripts/launch-sitl.sh` now always forwards `PX4_PARAM_CAL_MAG0_{X,Y,Z}OFF=0` (overridable) after bson import. A GPS-default ground check (disarmed, 2026-12-03 Asia/Calcutta) went from 13.68 deg to 6.10 deg after zeroing the offsets. The remaining ~6 deg is PX4 v1.17 `gz_bridge` magnetometer axis mapping for Gazebo Harmonic (not fixable in this repo's config without a PX4 source change and SITL rebuild). The inert world `<magnetic_field>` is unused. GPS default and regression gates are unchanged.

- **Proposed `fw_mission` regression gates (MAS-11, report-only).** From the five recorded v2 flights (2026-11-13, bags `20261113_{213305,213812,214319,214820,215321}`), re-scored under `scoring_version` 2 with no new flights (Umeyama / origin RMSE unchanged). Rule `round_up(max(mean + 3σ, 1.5 × worst))`: EKF2 xy 2.27 m, 3D 2.29 m, origin H 2.54 m, origin V 0.45 m, plus `samples_min` 6000 (`floor(0.8 × min samples, to 100)`). These sit under `scenarios.fw_mission.proposed` and are looser than the inherited official defaults, so they are not copied onto the official keys: `judge-regression.py` records `proposed_pass` / `proposed_checks` and does not use them for `pass`, `pass_at_1`, or overall verdicts. `fw_mission` stays `non_gating` and opt-in. v1 (superseded geometry) is excluded. Details in `docs/simulation-guide.md`.

- **CI test-list guard.** `test_ci_test_lists.py` (run in CI and in `run-regression.sh`) fails if a headless unit test is missing from the explicit list in `.github/workflows/ci.yml`, or if any first-party unit test is missing from the harness list. `test_scoring_alignment.py` is now in the CI list. Ament copyright/flake8/pep257 stubs stay out of both lists.

- **Flight profile in the scenario fingerprint (scheme 3, ODL-92).** `scripts/flight_profile.py` records every input that shapes the trajectory, taken from the flight command that actually ran: for the square, all `square_flight_cpp` parameters (square size, altitude, max altitude, `SQUARE_HOLD`, speed, yaw spin rate and start corner, timeout, waypoint tolerance, wp0 VIO hold, VIO init window) with node defaults read from the source, plus the waypoints and the node's waypoint code; for `fw_mission`, the mission arguments, PX4 params, mission items and `build_mission` code. `summary.json` records it as `flight_profile`, the regression report shows a "Flight profiles" table (and `report.json` → `flight_profiles`), and it is hashed into `scenario_fingerprint` (`scheme: 3`, `flight_profile_sha256`). `git_sha`, `git_dirty`, timestamps and the status-file path are not hashed. **Every documented fingerprint changes once** (old → new): baseline `df30c0c5…` → `4bb3131b…`, low_texture `9c67d000…` → `15495987…`, faster_motion `6c3a592f…` → `a3b5c200…`, faster_motion_aggressive `6c3a592f…` (shared with faster_motion) → `ca32e019…`, wind `05038b7e…` → `0edd3c3d…`, mc_gps `71401996…` → `704df735…`, fw_mission `f0b7ad59…` → `cb0efce8…`; full values in `docs/localization.md`. No flight, gate, world or overlay changed. `run-vio-stress.sh PRINT_FINGERPRINT_ONLY=1` prints a scenario's profile and fingerprint without flying.

- `summary.json` (`run-vio-stress.sh`, `run-vio-baseline.sh`) records `git_sha` and `git_dirty` (tracked files modified, or untracked files under `ros2_ws/src` and `scripts`) of the checkout that ran the flight, and the regression report row shows them. They are informational and not part of `scenario_fingerprint`; with no `git` or no readable checkout they are `null`.
- `ODL_TEST_SUPPRESS_VIO=1` (tests only) starts the VIO bridges and ground truth without OpenVINS (`start_openvins:=false`), so the VIO-failure scoring path can be exercised without killing a process mid-run; `summary.json` then carries `test_suppress_vio: true`.

### Changed

- **PyYAML 6.0.4 and zensical 0.1.3** (the non-image pins from Dependabot #60). `docker/constraints.txt`, `requirements-ci.txt`, and `requirements-docs.txt` only. Frozen `nvidia-*` and `onnxruntime-gpu` wheels in `docker/constraints.txt` are unchanged (no image rebuild). `.github/dependabot.yml` now ignores `nvidia-*` and `onnxruntime-gpu` on the `/docker` pip ecosystem (and the root pip scan), to be bumped only with an image rebuild and smoke-check. Pallab can close #60 after this merges.

- **Far-side texture in `worlds/vio_test.sdf` (ODL-86).** The baseline camera faces north for the whole square, so at the far corner and on the wp2->wp3 leg it saw only a blank pad and sky, and OpenVINS snapped about 1 s after leaving wp2. Added static texture in that view: a 24 x 12 m panelled facade at y=17, 12 crates beyond the far edge and checker tiles continuing east (x 8..16). Plain SDF colours, no downloads. 5 baseline flights: VIO xy 0.074-0.114 m, 5/5 pass, 0 pose jumps (11 default flights on the old world: 7/11 pass, far-corner jump in 11/11). No gate, OpenVINS, EKF2 or flight-profile change. Fingerprints change for every `vio_test` scenario (old → new scheme 3): baseline `4bb3131b…` → `99cbafa4…`, faster_motion `a3b5c200…` → `f4a0c4e7…`, faster_motion_aggressive `ca32e019…` → `6201b05c…`, mc_gps `704df735…` → `ee58852a…`; low_texture, wind and fw_mission unchanged. Full values in `docs/localization.md`.
- `pytest_min_passed` raised from 31 to 250 (ODL-126). 272 tests passed on main when it was set, so the floor catches a lost test file without tripping on small test refactors.
- `run-vio-baseline.sh` works headless: like `run-regression.sh`, it starts the QGroundControl AppImage when no QGC is running (PX4 SITL will not pass preflight without a GCS) and stops that instance on exit. The start/stop helpers moved from `run-regression.sh` into `scripts/qgc-lib.sh`, shared by both. No PX4 parameter changes.
- `run-baseline.sh`, `run-vio-eval.sh` and `record-bag.sh` pass bag, run, results and summary paths into container commands as `-e ODL_*` variables instead of pasting them into `bash -c "..."` (the `run-baseline.sh` metrics table step is now a quoted Python heredoc); the checker test covers these scripts and multi-line `bash -c` bodies.
- `scripts/container-env.sh` says it must be sourced and exits with an error if executed; `run-vio-stress.sh` and `run-vio-baseline.sh` stop early with a clear message if the repo is not mounted at `/workspace` in the sim container.
- `run-vio-stress.sh` and `run-vio-baseline.sh` share one container ROS setup, `scripts/container-env.sh` (sourced from `/workspace` inside the sim container), instead of five inline copies: Jazzy, deps, ws and OpenVINS `setup.bash` with nounset off, the `drone_localization` source `PYTHONPATH` override, `ROS_DOMAIN_ID=42` and `ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST`. `SOURCE_CMD` now exits if the file cannot be sourced. The baseline aggregate step, which had no OpenVINS overlay or `PYTHONPATH` override, now gets the same environment. `test_container_env.py` checks that both scripts source it and that no inline copies remain.

### Fixed

- **`build-workspace.sh` pin stamp after a checkout (ODL-124).** If this run just checked `px4_msgs` out to `PX4_MSGS_COMMIT` and the existing install has no commit stamp, the script now stops with the rebuild message instead of writing "source is at the pin" (the install was built from the previous commit). The same `PX4_MSGS_MOVED` flag already covered a move or link into `src/`. In the linked case, that checkout also changes the shared `/data/ros2_deps/px4_msgs`.

- **`qgc-lib.sh` comm comment.** Kernel comm is at most 15 characters; "QGroundControl" is 14 and fits. The extra "QGroundContr" pattern is unchanged.

- **Docs site deploy (GitHub Pages).** `actions/upload-pages-artifact` now runs in the Build job after the private-docs guard; the deploy job only runs `actions/deploy-pages` (plus the dispatch confirm step). Five main pushes (workflow runs 50, 53, 55, 58, 60) failed in deploy-pages v5.0.1 with "Found 1 artifact(s)" then "No artifacts named github-pages", because the just-uploaded pages artifact in the same job was not visible and the only listed artifact was the generic `docs-site` upload from Build. Permissions and the private-docs guard are unchanged. After merge, the push to main retriggers the *whole* workflow (this change touches the workflow file and `docs/`); do not re-run only the failed deploy job of an old run (actions/deploy-pages#418).

- **EV-only caveat and opt-in on-ground publish (ODL-147).** Documented that with `stop_when_landed:=true` the gate publishes nothing until the vehicle is armed and airborne, so an EV-only (GPS off) setup has no horizontal position before takeoff and cannot arm in position or mission mode. New `publish_on_ground` (default `false`) publishes while disarmed or landed but still runs every health check. Land/arming state older than `max_land_state_age_s` (2.0 s since the ODL-146 follow-up; was 0.5 s) fails closed as "no land/arming state yet". Arming uses `VehicleStatus.ARMING_STATE_ARMED`. The resume wait is logged at info as "waiting to resume".

- **`build-workspace.sh` pin stamp (ODL-124).** If this run just moved or linked the `px4_msgs` source into `src/` and the existing install has no commit stamp, the script now stops with a rebuild message instead of writing the pin stamp before a successful build of that source.

- **Regression thresholds record `scoring_version`.** `config/regression_thresholds.yaml` now has `scoring_version: 2`. `judge-regression.py` warns on a mismatch; it does not fail the verdict or change any gate. The gates were set under v1; a 46-run re-score under v2 moved gated Umeyama by at most 2e-6 m with no verdict or gate change, so they are recorded as valid for v2 without recalibration.

- **`qgc_candidate_pids` matches comm or the exe basename, not the whole cmdline**, so a script whose arguments mention QGroundControl is not treated as a running GCS.

- **EV bridge publish gate (ODL-147).** `vision_px4_bridge` stops publishing `vehicle_visual_odometry` while landed, maybe_landed or disarmed, and when OpenVINS input is stale, its position variance exceeds 1.0 m² or its speed exceeds 15 m/s; it resumes after 1 s of healthy airborne samples with `reset_counter` bumped, and re-aligns translation on the ground. Opt-in EV path only; the GPS-only default (`EKF2_EV_CTRL=0`) does not run the bridge. See `docs/localization.md`.

- **Deep-validation backlog (ODL-120, 127, 129, 130, 132, 134, 136, 137, 139, 142, 143).** Scoring sorts and dedupes GT/estimate stamps before alignment (a no-op for increasing input; all 50 recorded bags checked, so no score moves and `scoring_version` stays 2). `judge-regression.py` fails an unknown scenario, bool/str/negative metrics and fractional or negative retries instead of passing them (397 recorded summaries re-judged: 0 verdict changes). `json_safe` handles numpy arrays and bools. A scalar or reversed `airborne_agl` band is an error in the registry and in `localization_metrics`. A relative `.sdf` world is resolved against the repo, not the CWD (documented fingerprints unchanged). `stop-all.sh` regex-escapes its `pkill` pattern. `vision_px4_bridge` drops non-finite poses and out-of-order samples before the jump check and documents the in-air reset. YOLOX letterbox/decode/NMS are robust to extreme aspect ratios, huge logits and many candidates. `quaternion_to_euler` normalises its input. Docs: `docs/decisions/` exists, the `_v1` topic name, the README test count. New tests cover each fix and the listed mutation-testing survivors.

- `run-regression.sh` skipped pytest whenever `SCENARIOS` was set without the word `pytest` (e.g. `SCENARIOS="mc_gps baseline"` printed `skipping pytest`). pytest now runs unless `SKIP_PYTEST=1`, as the documented `SKIP_PYTEST=1 SCENARIOS=<one>` usage implies; `SCENARIOS=pytest` still means pytest only, and the skip message gives the reason. A pytest run with no "N passed" line no longer aborts the script (pipefail) before `pytest.json` and the report are written.
- `pytest ros2_ws/src` from the repo root no longer fails collection with 6 "import file mismatch" errors: a root `pytest.ini` sets `--import-mode=importlib`, since the ament lint tests share basenames across packages. The lint tests now check their own package from any directory (before, from the root they linted the whole checkout), skip with a reason when the ament linters are not importable, and mark the existing flake8/pep257 findings as strict `xfail`. `test_copyright` checks the SPDX `AGPL-3.0-only` header directly, because `ament_copyright` has no AGPL license and could never pass.

- **VIO/EKF2 scoring alignment (ODL-118, ODL-119), scoring version 2.** `align_trajectories` took the origin offset from the first GT and first estimate samples, which are up to one GT period apart, and cropped GT to the overlap window before interpolating, so edge estimate samples got clamped GT. It now interpolates GT from the full series onto the estimate times (estimate masked to the GT range) and takes the offset from that interpolated GT at the first estimate time. A perfect estimate now scores 0 (v1: 0.058 m at 6 m/s with 60 Hz GT). Metrics JSON and `summary.json` carry `scoring_version: 2` (missing = 1), shown in the regression report and `report.json` → `scoring_versions`. Not in the scenario fingerprint: the fingerprint covers what was flown, not how it was scored. 46 recorded runs re-scored from their bags (baseline old and new world, low_texture, faster_motion, faster_motion_aggressive, wind, mc_gps): EKF2 numbers unchanged, VIO origin H/V up to 1.3 / 21.5 mm (not gated), Umeyama up to 2e-6 m; no verdict changed and no gate crossed. Gates unchanged. Table in `docs/localization.md`.
- **Back-to-back regression runs start their own QGroundControl again (ODL-144).** `start_our_qgc` (`scripts/qgc-lib.sh`) treated a QGC that the previous run had just killed, and that was still exiting, as an open GCS, so it did not start one and PX4 failed preflight ("No connection to the GCS"). It now ignores exiting QGC processes (zombie, `PF_EXITING`, or SIGKILL pending), waits up to `QGC_EXIT_WAIT_S` (default 20 s) for them to go, then starts its own. A running QGC is still used and never stopped, and nothing in this path signals a process.
- `run-regression.sh`: `wait_dds` no longer reports a dead container as "DDS up" (a failed `docker exec` gave empty output, which passed the old check); it needs a positive count and fails at once if the container is not running (ODL-121). A repeated scenario (`SCENARIOS="mc_gps mc_gps"`) keeps every result: repeats write `judge_<scenario>__run<N>.json` and their own summary and log, and the report lists each run, so an earlier failure can no longer be hidden by a later pass (ODL-122). `SCENARIOS` accepts commas and/or spaces. Shell values are passed to Python as arguments instead of pasted into `python3 -c` source, so an apostrophe in the checkout path no longer breaks the pytest gate (ODL-123). Every step of a flight that must succeed has an explicit `|| return 1`, because `if ! run_flight` turns `set -e` off inside it: a failed SITL launch now stops that flight and records a failed result instead of flying against nothing (ODL-125). The report records each run's real bag duration (the registry can override `BAG_DURATION`, e.g. `fw_mission` 240 s) in `bag_duration_by_run` and the header (ODL-138).
- `build-workspace.sh` pins `px4_msgs` to commit `86d8239e962f6939e05c3737784f60c02fa884db` of release/1.17 and checks the pin on every run, so two machines can no longer build different message definitions (ODL-124). An existing clone at another commit is moved to the pin only if it has no local changes; an install built from another commit stops the build with instructions instead of being reused. `PX4_MSGS_VERIFY_ONLY=1` checks without building.
- `run-baseline.sh` retries its ground-truth rate check (3 tries, 3 s apart) instead of failing on the first 4 s window right after the publisher starts.

- **`mission_node` safety checks can no longer be bypassed.** A NaN or infinite position during takeoff or hover now lands (before, `sqrt(NaN) > max_xy_drift` was False and the drift abort never fired). The node now checks the measured altitude in flight and lands above `max_altitude + 0.5 m`, like `drone_flight_cpp`. `target_altitude` must be `0 < target <= max_altitude` (NaN, zero and negative targets were accepted). Mission timeout and hover timing use the ROS clock instead of `time.time()`. Integer launch arguments such as `target_altitude:=3` no longer crash the node with `InvalidParameterTypeException`. The checks moved into `drone_mission_manager/safety.py`; `test_safety_limits.py` now tests that module (it used to test a copy and never imported the node), and the new `test_mission_node.py` drives the real node in the dev image.
- **`vision_px4_bridge` velocity frame.** The OpenVINS `odomimu` twist is in the IMU (body) frame but was published as `VELOCITY_FRAME_NED` after only an axis swap and the alignment yaw. It is now rotated into the OV world frame with the odometry orientation first, so the published NED velocity matches the published position; a sample with an unusable orientation is published without velocity. This only affected setups with EV velocity fusion enabled; GPS stays the default (`EKF2_EV_CTRL=0`) and no EKF2 parameters changed.
- `yolox_detector_node` and `edge_overlay_node` refuse `process_every_n` below 1 at start-up (0 raised `ZeroDivisionError` on every frame).
- `scenario_fingerprint.py`: a given but missing OpenVINS overlay no longer falls back to hashing its parent directory (e.g. all of `config/openvins`), and a world that does not resolve no longer hashes like no world. Both hash an explicit "missing" marker and the fingerprint lists them under `missing`. Fingerprints of existing scenarios are unchanged.
- `airframe_registry.py --model` exits 2 for an airframe that is not in the registry; `--gz-instance` keeps its documented `${MODEL#gz_}_0` fallback but warns on stderr.
- Tests: the perception `conftest.py` only mocks modules that cannot be imported, so in the dev image it no longer replaces the real `rclpy` for other packages' tests in the same pytest run. `run-regression.sh` puts the `drone_mission_manager` and `drone_perception` sources on `PYTHONPATH` (like `drone_localization`) and runs the new tests; CI runs `test_safety_limits.py` and `test_params.py`.
- **VIO scoring no longer aborts before `summary.json` when VIO has no data** (follow-up to #47). The container scoring heredocs run under `set -euo pipefail`, but only the EKF2 metrics/evo steps tolerated failure. `localization_metrics` exits 1 on "No messages on /ov_msckf/odomimu" and "No samples left after airborne mask", which aborted the heredoc, so `run-regression.sh` reported "missing summary.json" and dropped the VIO diagnostics. The VIO `localization_metrics` step (`run-vio-stress.sh`, `run-vio-baseline.sh`) and the baseline's VIO `evo_ape` steps now have `|| true`; both summary writers load missing or unreadable metrics as empty and write `null` fields. `test_vio_scoring_heredoc.py` runs the real heredocs with stub `ros2`/`evo_ape` where the VIO step fails and checks that `summary.json` is still written.
- `run-vio-baseline.sh` writes strict JSON: a missing or unparsable evo result is `null`, not `NaN`, in `summary.json` and `aggregate.json`; the aggregate means skip runs with a missing metric (raw per-run values are still listed). The VIO health check treats a missing value as unhealthy, as before.
- `run-vio-baseline.sh` and `run-vio-stress.sh` pass the remaining bag/summary paths and the attempt number into container `bash -c` commands as `-e ODL_*` variables instead of pasting them into the command string.
- `run-baseline.sh`: the `summary.txt` header written through a heredoc into `docker exec` was empty because `-i` was missing; added `-i`.
- **QGC stop is safe against pid reuse** (follow-up to #48). `run-regression.sh` records the QGC start time (field 22 of `/proc/<pid>/stat`) and session at launch and only signals its own pid if the start time still matches, and other pids only if they are in its (still-owned) process group or session and are the QGroundControl binary. Without its own process group, the script also finds a QGroundControl binary started by its pid or in its session; if a QGroundControl it cannot prove is its own is still running, it prints a warning instead of "stopped QGC". After a SIGKILL, a leftover `/tmp/appimage_extracted_*` directory of the killed binary is reported and removed only if no process still uses it.
- `run-regression.sh` QGC stop (#48): stopping QGC now actually stops the extracted binary. The AppImage runtime may extract to `/tmp/appimage_extracted_*` (with `APPIMAGE_EXTRACT_AND_RUN=1`) instead of FUSE-mounting; that binary ignores SIGTERM and outlives the runtime. The script TERMs its own process group, waits, then KILLs the group and any extracted binary in it, and reports "stopped" only once nothing is left.
- Heredoc-fed `docker exec` calls in the scoring scripts now pass `-i` (#47). Without it the container shell read EOF and exited 0 without running the scoring step. The test for this now covers any `docker exec` fed by a heredoc, here-string or pipe, with continuation lines joined.
- `run-vio-stress.sh` passes the retry bag list to the scoring step as JSON and reads it with `json.loads` instead of `eval` (#47).
- The container scoring heredocs now run under `set -euo pipefail` (#47): setup errors fail closed, while metrics and evo steps keep `|| true` so a failed estimator still yields a `summary.json` with `null` fields.
- **Fixed shell variable interpolation security issue in scoring scripts** (#47). `scripts/run-vio-stress.sh` and `scripts/run-vio-baseline.sh` now pass variables as environment variables (`docker exec -e NAME=value`) and read them in Python with `os.environ`, using quoted heredoc delimiters to prevent shell expansion. This prevents potential code injection if environment variables contain special characters.
- Removed unsupported `semver-major-days` from Dependabot cooldown configuration for `github-actions` and `docker` package ecosystems in `.github/dependabot.yml` (GitHub Dependabot only supports `default-days` for these ecosystems).
- Fixed documentation comment in `docs/architecture.md` that incorrectly stated `setup-host.md` is internal; it is now public and included in the docs site navigation.

### Changed

- Tests: `test_regression_report_shows_missing_scheme_as_1` now runs the real report generator from `run-regression.sh` on fixture judge files (one fingerprint without `scheme`, one with `scheme: 2`) instead of grepping the script. `.gitignore` anchors the ShellCheck download pattern to the repo root (`/shellcheck-v*`).
- **Scenario fingerprints now include an explicit `scheme` version field** (#47, hardening follow-up from PR #46). `scripts/scenario_fingerprint.py` returns `scheme: 2` (current, includes MODEL as of ODL-92) vs `1` (pre-ODL-92, world+overlay only). Regression reports include the scheme in the fingerprint table. When manually comparing fingerprints across runs, treat a missing `scheme` as 1 and do not compare sha256 values across different schemes (they use different hash inputs). **The sha256 values themselves are unchanged**; this is metadata only. Documented fingerprints in tests and `docs/localization.md` stay exactly the same.

- **Scenario fingerprints now include the vehicle `MODEL` (ODL-92, #16).** `scripts/scenario_fingerprint.py` hashes the PX4 SITL airframe ahead of the world, OpenVINS overlay and shared mask, and `run-vio-stress.sh` passes it, so the same world flown by a different airframe (e.g. `mc_gps` on `vio_test`) gets its own hash. **All scenario fingerprints changed once**; results recorded before this change are not comparable by fingerprint (compare by scenario name and `model`). Flight results and gates are unchanged. Old → new hashes are in `docs/localization.md`.
- Bumped pytest to 9.2.0 in `requirements-ci.txt`. All headless unit tests pass with pytest 9.2.0.
- Fixed Dependabot `cooldown` placement in `.github/dependabot.yml`: moved `cooldown` blocks from nested under `schedule` to sibling keys (correct per GitHub's Dependabot configuration reference).
- Added Dependabot ignore rules in the pip ecosystem to hold `numpy` (major), `scipy` (major/minor), and `onnxruntime-gpu` (major/minor) updates: the container pins numpy 1.26.4; SciPy >=1.17/1.18 requires numpy 2; onnxruntime-gpu is pinned in `docker/Dockerfile.dev` to match constraints. These will be upgraded deliberately together with numpy 2.
- Corrected NVIDIA driver version requirements in `docs/setup-host.md`: the development image gets CUDA 13 from onnxruntime-gpu pip wheels (no CUDA toolkit in the image), so with CUDA 13.x minor-version compatibility it needs driver 580 or newer; the `nvidia/cuda:13.2.1-base-ubuntu24.04` verify command needs driver 595.58.03 or newer; tested on driver 595.
- Updated QGroundControl prerequisites documentation in `docs/setup-host.md`: ModemManager removal is now described as recommended (if not otherwise using mobile broadband) rather than required, and added a note with instructions for undoing the masking/removal (`sudo systemctl unmask --now ModemManager.service` or `sudo apt install modemmanager`).
- Corrected Secure Boot documentation in `docs/setup-host.md`: Ubuntu's prebuilt `linux-modules-nvidia-*` packages (installed with `ubuntu-drivers`) are signed by Canonical and work with Secure Boot without MOK enrollment; DKMS-built modules and NVIDIA's `.run` installer require MOK enrollment.
- Added QGroundControl prerequisites to `docs/setup-host.md`: ModemManager removal/masking and AppImage dependencies (`libfuse2t64`, `libxcb-xinerama0`, `libxkbcommon-x11-0`, `libxcb-cursor0` on Ubuntu 24.04+).
- Replaced `docs/setup-host.md` with a generic, public-safe host setup guide. The new version covers supported OS (Ubuntu 24.04/26.04-class Linux), GPU requirements, Docker Engine and NVIDIA Container Toolkit installation with official documentation links, user group configuration, environment variables from `scripts/odl-env.sh`, and generic dual-boot cautions. All machine-specific details have been removed. Added to the docs site navigation.
- Removed pre-launch wording from documentation now that the repository is public, the docs site is live at <https://palcode.github.io/opendronelab>, GitHub Discussions are open with welcome post #32, the v0.1.0 release is published, and the repository About website field is set.
- CLA workflow now requires `github.event.issue.pull_request` on `issue_comment` trigger to only fire on PR comments.
- ShellCheck in CI bumped from v0.10.0 to v0.11.0 with updated sha256 checksum.
- Docs site workflow now auto-deploys on push to main when docs/, mkdocs.yml, requirements-docs.txt, or the workflow file itself changes, in addition to existing workflow_dispatch trigger.
- Dependabot now ignores Ubuntu major/minor version bumps (ROS 2 Jazzy requires Ubuntu 24.04), adds 7-day cooldowns (14 days for major updates) to all ecosystems, and docs-site workflow deploy job uses `concurrency: group: pages, cancel-in-progress: false` to prevent racing deploys.
- Secure Boot bullet in `docs/setup-host.md` now links to GPU Requirements instead of duplicating driver version details.
- Fixed GPU Requirements anchor in `docs/setup-host.md`: added explicit `id="gpu-requirements"` anchor and updated Secure Boot link to point to `#gpu-requirements` instead of `#supported-systems`.

### Removed

- Deleted `docs/LAUNCH_CHECKLIST.md`, `docs/community/` directory, and `scripts/check-preflip.sh` from the repository. These were internal launch-preparation files no longer needed now that the repository is public. The internal page `AGENTS.md` is excluded from the public docs site build but remains in the repository.

## [0.1.0] - 2026-11-17

First public release. The verified path is software-in-the-loop.
OpenDroneLab is **not flight-certified**. The `v0.1.0` tag is created
on this cut. Prepared sample-bag assets live under
`$ODL_DATA/release_assets/v0.1.0/` for the GitHub Release.

### Added

- Simulation-first PX4 SITL stack: PX4 v1.17, ROS 2 Jazzy, Gazebo
  Harmonic, and optional OpenVINS visual-inertial odometry.
- One-command scored regression (`scripts/run-regression.sh`) with
  official Umeyama gates, scenario fingerprints, and pass@1 reporting.
  Default gated scenarios include `baseline`, `faster_motion`, `wind`,
  and `mc_gps`. `low_texture` is recorded as a known, non-gating
  limitation.
- C++ square-flight mission, VIO init hold and retry, a shared
  propeller-blade mask on the x500 forward camera, and an airframe
  registry with `mc_gps` (`gz_x500`, EKF2-only) and a stock
  `gz_rc_cessna` `fw_mission` path.
- Report-only VIO pose-jump diagnostic in the evaluation path, plus
  opt-in recording of raw camera and OpenVINS track/feature topics.
- AGPL-3.0-only license, commercial licensing note, Harmony CLA (in
  force, signatures on the `cla-signatures` branch), contributor and
  security docs, and a launch-kit visual identity.
- Brand-palette architecture diagram: `docs/media/architecture.svg`
  and editable `docs/architecture.excalidraw`. The README embeds the
  SVG and keeps the Mermaid topology in a details block.
- v0.1.0 release notes (`docs/release-notes/v0.1.0.md`) and a
  Foxglove quickstart for the prepared sample bag
  (`docs/QUICKSTART-sample.md`). The trimmed mcap, example report, and
  checksums live outside git under `$ODL_DATA/release_assets/v0.1.0/`.
- `docs/NVIDIA_REDISTRIBUTION.md`, plus `ODL_WITH_NVIDIA=0` on
  `docker/Dockerfile.dev` (default remains `1`) for a CPU/base image
  without NVIDIA pip wheels. Local builds of the default image pull
  NVIDIA pip wheels on the contributor's machine.
- Weekly Dependabot updates for `github-actions` and `pip`
  (`.github/dependabot.yml`).
- A Zensical docs site (merged from #31) aimed at
  <https://palcode.github.io/opendronelab>. Enabling GitHub Pages is a
  remaining maintainer setting.
- Community drafts: a Discussions welcome post
  (`docs/community/welcome-discussion.md`) and suggested About / topics
  / Website text (`docs/community/github-about.md`).

### Changed

- README, ROADMAP, and the docs-site pages: the supported image path
  is a local `docker build` of `docker/Dockerfile.dev`. A hosted GHCR
  image is not planned.
- README: roadmap badge and a good-first-issues badge and link.
- `scripts/check-preflip.sh` now probes the GitHub REST API without
  authentication when the repository is public. Results of the
  post-public re-run are recorded in `docs/LAUNCH_CHECKLIST.md`.
- The CLA action allowlist includes the repository owner (`palcode`).

### Removed

- The dispatch-only GHCR publish workflow (`.github/workflows/ghcr.yml`).
  It was never run. Issue #13 is closed as not planned.

### Security

- CI stays on `pull_request` (not `pull_request_target`). The default
  `GITHUB_TOKEN` permissions in `ci.yml` remain `contents: read`.
