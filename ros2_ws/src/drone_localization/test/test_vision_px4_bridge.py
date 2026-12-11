# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Pallab Sarkar

"""Unit tests for vision_px4_bridge frame alignment helpers."""
import math

import random

import pytest

from drone_localization.vision_px4_bridge import (
    apply_ned_alignment,
    compute_ned_alignment,
    enu_to_ned_position,
    enu_yaw_to_ned_yaw,
    ov_body_velocity_to_px4_ned,
    quat_rotate,
    rotate_yaw_xy,
    wrap_pi,
    yaw_rate_allows_align,
)


def test_enu_to_ned_position_swap():
    assert enu_to_ned_position(1.0, 2.0, 3.0) == (2.0, 1.0, -3.0)


def test_enu_yaw_to_ned_yaw():
    # ENU yaw 0 (east) -> NED yaw pi/2 (east is +Y NED? wait: NED yaw 0 = north)
    # bridge: yaw_ned = pi/2 - yaw_enu; ENU 0 (x/east) -> pi/2 (which is east in NED? 
    # NED yaw 0 = north (+x), yaw pi/2 = east (+y). ENU yaw 0 = east (+x). OK.
    assert abs(enu_yaw_to_ned_yaw(0.0) - math.pi / 2.0) < 1e-9
    assert abs(enu_yaw_to_ned_yaw(math.pi / 2.0) - 0.0) < 1e-9


def test_compute_alignment_identity():
    yaw_off, t = compute_ned_alignment(
        ov_ned_pos=(1.0, 2.0, -3.0),
        ov_ned_yaw=0.1,
        px4_ned_pos=(1.0, 2.0, -3.0),
        px4_heading=0.1,
    )
    assert abs(yaw_off) < 1e-9
    assert abs(t[0]) < 1e-9 and abs(t[1]) < 1e-9 and abs(t[2]) < 1e-9
    out = apply_ned_alignment((1.0, 2.0, -3.0), yaw_off, t)
    assert abs(out[0] - 1.0) < 1e-9
    assert abs(out[1] - 2.0) < 1e-9
    assert abs(out[2] + 3.0) < 1e-9


def test_compute_alignment_180_yaw():
    # OV reports north as -north (180 deg offset), same origin.
    yaw_off, t = compute_ned_alignment(
        ov_ned_pos=(1.0, 0.0, -1.0),
        ov_ned_yaw=math.pi,
        px4_ned_pos=(-1.0, 0.0, -1.0),
        px4_heading=0.0,
    )
    assert abs(wrap_pi(yaw_off - (-math.pi))) < 1e-9 or abs(wrap_pi(yaw_off - math.pi)) < 1e-9
    out = apply_ned_alignment((1.0, 0.0, -1.0), yaw_off, t)
    assert abs(out[0] + 1.0) < 1e-6
    assert abs(out[1] - 0.0) < 1e-6
    assert abs(out[2] + 1.0) < 1e-6


def test_rotate_yaw_xy_90():
    x, y = rotate_yaw_xy(1.0, 0.0, math.pi / 2.0)
    assert abs(x - 0.0) < 1e-9
    assert abs(y - 1.0) < 1e-9


# --- Velocity frame (finding: body-frame twist was published as NED) -------

def _q_axis(ax, ay, az, angle):
    n = math.sqrt(ax * ax + ay * ay + az * az)
    s_ = math.sin(angle / 2.0) / n
    return (ax * s_, ay * s_, az * s_, math.cos(angle / 2.0))


def _q_yaw(yaw):
    return _q_axis(0.0, 0.0, 1.0, yaw)


def _close(a, b, tol=1e-9):
    return all(abs(x - y) < tol for x, y in zip(a, b))


def test_quat_rotate_identity_and_yaw():
    assert _close(quat_rotate(0.0, 0.0, 0.0, 1.0, 1.0, 2.0, 3.0), (1.0, 2.0, 3.0))
    # 90 deg about +Z: x -> y
    assert _close(quat_rotate(*_q_yaw(math.pi / 2.0), 1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
    # 90 deg about +Y (pitch): x -> -z
    assert _close(quat_rotate(*_q_axis(0.0, 1.0, 0.0, math.pi / 2.0), 1.0, 0.0, 0.0),
                  (0.0, 0.0, -1.0))


def test_quat_rotate_normalises():
    q = tuple(2.0 * c for c in _q_yaw(math.pi / 2.0))
    assert _close(quat_rotate(*q, 1.0, 0.0, 0.0), (0.0, 1.0, 0.0))


@pytest.mark.parametrize('q', [
    (0.0, 0.0, 0.0, 0.0),
    (float('nan'), 0.0, 0.0, 1.0),
    (0.0, 0.0, float('inf'), 1.0),
])
def test_quat_rotate_rejects_bad_quaternion(q):
    assert quat_rotate(*q, 1.0, 0.0, 0.0) is None


def test_quat_rotate_rejects_non_finite_vector():
    assert quat_rotate(0.0, 0.0, 0.0, 1.0, float('nan'), 0.0, 0.0) is None


def test_north_flight_at_enu_yaw_90_is_north_in_ned():
    """Report repro: facing north (ENU yaw 90 deg), 2 m/s forward (body +x).

    The old code published (0, 2, 0) NED, i.e. east. Correct is north.
    """
    v = ov_body_velocity_to_px4_ned((2.0, 0.0, 0.0), _q_yaw(math.pi / 2.0), 0.0)
    assert _close(v, (2.0, 0.0, 0.0))


def test_forward_flight_at_enu_yaw_180_is_west():
    v = ov_body_velocity_to_px4_ned((2.0, 0.0, 0.0), _q_yaw(math.pi), 0.0)
    # ENU yaw 180 faces west (-x ENU) -> NED (0, -2, 0)
    assert _close(v, (0.0, -2.0, 0.0))


def test_body_climb_is_ned_negative_z():
    v = ov_body_velocity_to_px4_ned((0.0, 0.0, 1.0), _q_yaw(0.7), 0.3)
    assert _close(v, (0.0, 0.0, -1.0))


def test_velocity_bad_orientation_not_published():
    assert ov_body_velocity_to_px4_ned((1.0, 0.0, 0.0), (0.0, 0.0, 0.0, 0.0), 0.0) is None
    assert ov_body_velocity_to_px4_ned(
        (1.0, 0.0, 0.0), (float('nan'), 0.0, 0.0, 1.0), 0.0) is None
    assert ov_body_velocity_to_px4_ned(
        (1.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0), float('nan')) is None


def test_velocity_matches_aligned_position_derivative():
    """Published velocity == d/dt of the published (aligned) position.

    Random attitudes, yaw offsets and translations: rotate a world-frame
    displacement into the body frame with the inverse attitude, feed it
    through the bridge, and compare with the aligned position difference.
    """
    rng = random.Random(1234)
    for _ in range(200):
        axis = (rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-1, 1))
        if math.sqrt(sum(a * a for a in axis)) < 1e-3:
            continue
        q = _q_axis(*axis, rng.uniform(-math.pi, math.pi))
        q_inv = (-q[0], -q[1], -q[2], q[3])
        yaw_off = rng.uniform(-math.pi, math.pi)
        trans = (rng.uniform(-5, 5), rng.uniform(-5, 5), rng.uniform(-1, 1))
        dt = 0.05
        p1 = (rng.uniform(-10, 10), rng.uniform(-10, 10), rng.uniform(0, 5))
        v_world = (rng.uniform(-6, 6), rng.uniform(-6, 6), rng.uniform(-2, 2))
        p2 = tuple(a + b * dt for a, b in zip(p1, v_world))
        v_body = quat_rotate(*q_inv, *v_world)
        got = ov_body_velocity_to_px4_ned(v_body, q, yaw_off)
        a1 = apply_ned_alignment(enu_to_ned_position(*p1), yaw_off, trans)
        a2 = apply_ned_alignment(enu_to_ned_position(*p2), yaw_off, trans)
        want = tuple((b - a) / dt for a, b in zip(a1, a2))
        assert _close(got, want, tol=1e-6), (got, want)


def test_bridge_uses_body_to_ned_conversion():
    """The node publishes the converted velocity, not the raw twist."""
    import inspect

    from drone_localization import vision_px4_bridge as b
    src = inspect.getsource(b.VisionPx4Bridge._on_odom)
    assert 'ov_body_velocity_to_px4_ned(' in src
    assert 'enu_to_ned_velocity(' not in src


def _stamp_odom(msg, node, age_s=0.0, seq_ns=0):
    """Set header.stamp to node clock now minus age_s (plus seq_ns for uniqueness)."""
    ns = node.get_clock().now().nanoseconds - int(age_s * 1e9) + int(seq_ns)
    if ns < 0:
        ns = 0
    msg.header.stamp.sec = ns // 1_000_000_000
    msg.header.stamp.nanosec = ns % 1_000_000_000


def _run_bridge_once(q, v_body):
    """Feed one odomimu message through the real node; return what it publishes."""
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from px4_msgs.msg import VehicleOdometry

    from drone_localization.vision_px4_bridge import (
        VisionPx4Bridge,
        enu_yaw_to_ned_yaw,
        yaw_from_quat,
    )

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False  # publish gate: test_ev_publish_gate.py
        # PX4 at the origin with the same heading as OV -> yaw_off = 0.
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_pos = (0.0, 0.0, 0.0)
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = enu_yaw_to_ned_yaw(yaw_from_quat(*q))
        node._px4_yaw_rate = 0.0  # still; freeze would fail closed otherwise
        node._yaw_still_s = 10.0
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        t = msg.twist.twist.linear
        t.x, t.y, t.z = v_body
        _stamp_odom(msg, node)
        node._on_odom(msg)
        assert len(sent) == 1
        return sent[0], VehicleOdometry
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_publishes_ned_velocity_for_body_twist():
    q = _q_yaw(math.pi / 2.0)  # facing north
    out, VehicleOdometry = _run_bridge_once(q, (2.0, 0.0, 0.0))
    assert out.velocity_frame == VehicleOdometry.VELOCITY_FRAME_NED
    assert _close([float(c) for c in out.velocity], (2.0, 0.0, 0.0), tol=1e-5)


def test_node_bad_quaternion_publishes_no_velocity():
    # Zero quaternion: yaw is defined (atan2(0, 1) = 0) but the attitude is not,
    # so the velocity frame cannot be guaranteed.
    out, VehicleOdometry = _run_bridge_once((0.0, 0.0, 0.0, 0.0), (2.0, 0.0, 0.0))
    assert out.velocity_frame == VehicleOdometry.VELOCITY_FRAME_UNKNOWN
    assert all(math.isnan(float(c)) for c in out.velocity)


def test_yaw_rate_allows_align_default_threshold():
    max_rate = math.radians(5.0)
    assert yaw_rate_allows_align(0.0, max_rate)
    assert yaw_rate_allows_align(math.radians(4.9), max_rate)
    assert yaw_rate_allows_align(-math.radians(4.9), max_rate)
    assert yaw_rate_allows_align(math.radians(5.0), max_rate)
    assert not yaw_rate_allows_align(math.radians(5.1), max_rate)
    assert not yaw_rate_allows_align(-math.radians(90.0), max_rate)


def test_yaw_rate_allows_align_fails_closed_without_rate():
    max_rate = math.radians(5.0)
    assert not yaw_rate_allows_align(None, max_rate)
    assert not yaw_rate_allows_align(float('nan'), max_rate)
    assert not yaw_rate_allows_align(float('inf'), max_rate)


def test_yaw_rate_allows_align_negative_threshold_disables_freeze():
    assert yaw_rate_allows_align(None, -1.0)
    assert yaw_rate_allows_align(float('nan'), -0.1)
    assert yaw_rate_allows_align(math.radians(180.0), -1.0)


def test_node_holds_yaw_alignment_when_yawing():
    """First yaw take is refused while |yaw rate| is above the default 5 deg/s."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_pos = (0.0, 0.0, 0.0)
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = 0.0
        node._px4_yaw_rate = math.radians(20.0)
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        _stamp_odom(msg, node, seq_ns=0)
        node._on_odom(msg)
        assert sent == []
        assert node._yaw_off is None
        # Same pose, newer stamp, now still: alignment is taken and published.
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        _stamp_odom(msg, node, seq_ns=1_000_000)
        node._on_odom(msg)
        assert len(sent) == 1
        assert node._yaw_off is not None
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_drops_sample_when_local_position_is_stale_even_if_gate_off():
    """ODL-130: a stale vehicle_local_position must not freeze EV timestamps."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 1_000_000
        node._px4_pos = (0.0, 0.0, 0.0)
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = 0.0
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        now_ns = node.get_clock().now().nanoseconds
        # Older than the default 0.5 s timeout.
        node._lp_rx_ns = now_ns - 1_000_000_000
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        _stamp_odom(msg, node, seq_ns=0)
        node._on_odom(msg)
        assert sent == []
        # Fresh local_position: the next (newer-stamp) sample is published.
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        _stamp_odom(msg, node, seq_ns=1_000_000)
        node._on_odom(msg)
        assert len(sent) == 1
        # timestamp is PX4 now extrapolated from LP receive time (~1_000_000).
        assert sent[0].timestamp >= 1_000_000
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_fails_closed_with_no_local_position_received():
    """No vehicle_local_position yet: no align and no publish (gate off)."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        assert node._lp_rx_ns is None
        assert node._px4_ts_us is None
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        _stamp_odom(msg, node, seq_ns=0)
        node._on_odom(msg)
        assert sent == []
        assert node._yaw_off is None
        assert node._translation is None
        assert node._ever_aligned is False
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_fails_closed_with_no_lp_when_age_check_disabled():
    """max_local_position_age_s <= 0 still refuses never-received LP."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._gate.max_local_position_age_s = 0.0
        assert node._lp_rx_ns is None
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        _stamp_odom(msg, node, seq_ns=0)
        node._on_odom(msg)
        assert sent == []
        assert node._yaw_off is None
        assert node._translation is None
        assert not node._local_position_is_fresh()
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_fails_closed_when_px4_ts_set_without_lp_receive_time():
    """Inconsistent inject (_px4_ts_us set, _lp_rx_ns None): drop, no publish."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        # Pre-aligned with a PX4 stamp but no receive time (cannot extrapolate).
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = None
        node._px4_pos = (0.0, 0.0, 0.0)
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = 0.0
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        node._yaw_off = 0.0
        node._translation = (0.0, 0.0, 0.0)
        node._ever_aligned = True
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        _stamp_odom(msg, node, seq_ns=0)
        node._on_odom(msg)
        assert sent == []
        # Alignment left untouched; publish path refused the sample.
        assert node._yaw_off == 0.0
        assert node._translation == (0.0, 0.0, 0.0)
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_first_alignment_waits_for_hover_above_align_max_abs_z():
    """Takeoff yaw outlasts the first 1.5 m; the first take happens at hover (ODL-146)."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = 0.0
        k = [0]

        def feed(z_up, x_ov=0.0):
            m = Odometry()
            k[0] += 1
            _stamp_odom(m, node, seq_ns=k[0] * 1_000_000)
            o = m.pose.pose.orientation
            o.x, o.y, o.z, o.w = q
            m.pose.pose.position.x = x_ov
            m.pose.pose.position.z = z_up
            node._on_odom(m)

        # Climb with takeoff yaw: held by the yaw freeze at 0.8 m ...
        node._px4_pos = (0.0, 0.0, -0.8)
        node._px4_yaw_rate = math.radians(110.0)
        feed(0.8)
        assert sent == [] and node._yaw_off is None
        # ... still yawing at 3 m ...
        node._px4_pos = (0.0, 0.0, -3.0)
        node._px4_yaw_rate = math.radians(60.0)
        feed(3.0)
        assert sent == [] and node._yaw_off is None
        # ... slow but only 2 s settled (EKF2 heading still converging): held ...
        node._px4_pos = (0.0, 0.0, -4.8)
        node._px4_yaw_rate = math.radians(1.0)
        node._yaw_still_s = 2.0
        feed(4.8)
        assert sent == [] and node._yaw_off is None
        # ... settled for 6 s at hover (4.8 m): first alignment above 1.5 m.
        node._yaw_still_s = 6.0
        feed(4.8)
        assert node._yaw_off is not None
        assert len(sent) == 1
        assert abs(float(sent[0].position[2]) + 4.8) < 1e-6
        # An OV jump in the air clears the alignment; re-align is still
        # refused above align_max_abs_z (only the first take is exempt).
        feed(4.8, x_ov=50.0)
        assert node._yaw_off is None
        assert len(sent) == 1
        feed(4.8, x_ov=50.1)
        assert node._yaw_off is None and len(sent) == 1
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_tracks_yaw_still_time_from_local_position():
    """_on_local_position measures how long the heading rate stayed below the threshold."""
    rclpy = pytest.importorskip('rclpy')
    from px4_msgs.msg import VehicleLocalPosition
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        assert node.get_parameter('align_min_still_s').value == 6.0

        def lp(ts_s, heading_deg):
            m = VehicleLocalPosition()
            m.timestamp = int(ts_s * 1e6)
            m.heading = math.radians(heading_deg)
            m.xy_valid = m.z_valid = True
            node._on_local_position(m)

        for i in range(0, 31):
            lp(i * 0.1, 0.0)
        assert node._yaw_still_s == pytest.approx(3.0)
        lp(3.1, 5.0)  # 50 deg/s: resets
        assert node._yaw_still_s == 0.0
        lp(3.2, 5.0)
        lp(3.3, 5.0)
        assert node._yaw_still_s == pytest.approx(0.2)
        # A 5 s gap in the stream (heading differs by only 3 deg over it, which
        # would look like 0.6 deg/s) must not count as stillness.
        lp(8.3, 8.0)
        assert node._yaw_still_s == 0.0
        assert node._px4_yaw_rate is None
        lp(8.4, 8.0)
        lp(8.5, 8.0)
        assert node._yaw_still_s == pytest.approx(0.2)
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()



def test_node_does_not_align_when_xy_invalid_even_with_publish_on_ground():
    """GPS off: xy_valid is false, so the first alignment is not taken (R1).

    publish_on_ground would let the gate publish if an alignment existed, but
    _try_align requires xy_valid and z_valid. Re-aligning on the ground from
    that same invalid PX4 position is circular: no EV means no valid XY, and
    no valid XY means no first EV.
    """
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from rclpy.parameter import Parameter
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        node.set_parameters([Parameter('publish_on_ground', Parameter.Type.BOOL, True)])
        node._gate.publish_on_ground = True
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_pos = (0.0, 0.0, 0.0)
        node._px4_heading = 0.0
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        node._px4_xy_valid = False
        node._px4_z_valid = True
        node._landed = True
        node._maybe_landed = True
        node._armed = False
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        _stamp_odom(msg, node)
        node._on_odom(msg)
        assert sent == []
        assert node._yaw_off is None
        assert node._ever_aligned is False
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()



def test_node_ev_origin_bootstrap_first_align_when_xy_invalid():
    """Opt-in ev_origin_bootstrap takes the first align from OV as the origin."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import (
        VisionPx4Bridge,
        enu_yaw_to_ned_yaw,
        wrap_pi,
    )

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        assert node.get_parameter('ev_origin_bootstrap').value is False
        node._ev_origin_bootstrap = True
        node._gate.publish_on_ground = True
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_pos = (0.0, 0.0, 0.0)
        node._px4_heading = 0.0
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        node._px4_xy_valid = False
        node._px4_z_valid = True
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        # ENU (1, 0, 0) -> NED (0, 1, 0). ENU yaw 0 is NED yaw +90 deg,
        # PX4 heading is 0, so yaw_off is -90 deg (no longer forced to 0)
        # and translation puts the yaw-rotated sample at the origin.
        msg.pose.pose.position.x = 1.0
        _stamp_odom(msg, node, seq_ns=0)
        node._on_odom(msg)
        assert node._ever_aligned is True
        expected_yaw_off = wrap_pi(0.0 - enu_yaw_to_ned_yaw(0.0))
        assert node._yaw_off == pytest.approx(expected_yaw_off)
        assert node._translation[0] == pytest.approx(-1.0)
        assert node._translation[1] == pytest.approx(0.0)
        assert node._translation[2] == pytest.approx(0.0)
        assert len(sent) == 1
        assert abs(float(sent[0].position[0])) < 1e-6
        assert abs(float(sent[0].position[1])) < 1e-6
        assert abs(float(sent[0].position[2])) < 1e-6
        # A later OV jump still cannot re-align without a valid PX4 position.
        _stamp_odom(msg, node, seq_ns=2_000_000)
        msg.pose.pose.position.x = 50.0
        node._on_odom(msg)
        assert node._yaw_off is None
        _stamp_odom(msg, node, seq_ns=3_000_000)
        msg.pose.pose.position.x = 50.1
        node._on_odom(msg)
        assert node._yaw_off is None
        assert len(sent) == 1
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_ev_origin_bootstrap_yaw_from_settled_px4_heading():
    """Bootstrap yaw_off comes from a settled PX4 heading even if xy is invalid."""
    ov_enu_yaw = math.radians(37.0)
    px4_heading = math.radians(10.0)
    q = _q_yaw(ov_enu_yaw)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import (
        VisionPx4Bridge,
        apply_ned_alignment,
        enu_yaw_to_ned_yaw,
        wrap_pi,
    )

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        assert node.get_parameter('ev_origin_bootstrap').value is False
        node._ev_origin_bootstrap = True
        node._gate.publish_on_ground = True
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_pos = (0.0, 0.0, 0.0)
        node._px4_heading = px4_heading
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        node._px4_xy_valid = False
        node._px4_z_valid = True
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        msg.pose.pose.position.x = 1.0
        _stamp_odom(msg, node)
        node._on_odom(msg)
        ov_ned_yaw = enu_yaw_to_ned_yaw(ov_enu_yaw)
        expected_yaw_off = wrap_pi(px4_heading - ov_ned_yaw)
        assert node._ever_aligned is True
        assert node._yaw_off == pytest.approx(expected_yaw_off)
        assert wrap_pi(ov_ned_yaw + node._yaw_off) == pytest.approx(px4_heading)
        x_a, y_a, z_a = apply_ned_alignment(
            (0.0, 1.0, 0.0), node._yaw_off, node._translation
        )
        assert x_a == pytest.approx(0.0)
        assert y_a == pytest.approx(0.0)
        assert z_a == pytest.approx(0.0)
        assert len(sent) == 1
        assert abs(float(sent[0].position[0])) < 1e-6
        assert abs(float(sent[0].position[1])) < 1e-6
        assert abs(float(sent[0].position[2])) < 1e-6
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_ev_origin_bootstrap_waits_until_heading_settled():
    """Bootstrap does not take a first align while PX4 heading is yawing or non-finite."""
    q = _q_yaw(math.radians(37.0))
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        node._ev_origin_bootstrap = True
        node._gate.publish_on_ground = True
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_pos = (0.0, 0.0, 0.0)
        node._px4_heading = math.radians(10.0)
        node._px4_yaw_rate = math.radians(20.0)
        node._yaw_still_s = 0.0
        node._px4_xy_valid = False
        node._px4_z_valid = True
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        _stamp_odom(msg, node, seq_ns=0)
        node._on_odom(msg)
        assert sent == []
        assert node._yaw_off is None
        assert node._ever_aligned is False
        # Finite heading, still too short.
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 1.0  # default align_min_still_s is 6 s
        _stamp_odom(msg, node, seq_ns=1_000_000)
        node._on_odom(msg)
        assert sent == []
        assert node._yaw_off is None
        # Non-finite heading, even after a long still window.
        node._px4_heading = float('nan')
        node._yaw_still_s = 10.0
        _stamp_odom(msg, node, seq_ns=2_000_000)
        node._on_odom(msg)
        assert sent == []
        assert node._yaw_off is None
        assert node._ever_aligned is False
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


# --- MAS-18 latent bugs (nightly 2026-12-08 / 2026-12-09) -----------------


def test_node_first_align_rejects_stale_local_position():
    """Stale vehicle_local_position must not become the stored first alignment."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 1_000_000
        # LP was valid but stalled > max_local_position_age_s (0.5 s).
        node._lp_rx_ns = node.get_clock().now().nanoseconds - 2_000_000_000
        node._px4_pos = (0.0, 0.0, -5.0)
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = 0.0
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        msg.pose.pose.position.z = 5.0
        _stamp_odom(msg, node)
        node._on_odom(msg)
        assert sent == []
        assert node._yaw_off is None
        assert node._ever_aligned is False
        # Fresh LP: first alignment is taken.
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        _stamp_odom(msg, node, seq_ns=1_000_000)
        node._on_odom(msg)
        assert node._yaw_off is not None
        assert len(sent) == 1
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_nan_heading_resets_yaw_stillness():
    """A NaN heading interval must clear the stillness timer and yaw rate."""
    rclpy = pytest.importorskip('rclpy')
    from px4_msgs.msg import VehicleLocalPosition
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        def lp(ts_s, heading_deg):
            m = VehicleLocalPosition()
            m.timestamp = int(ts_s * 1e6)
            m.heading = math.radians(heading_deg)
            m.xy_valid = m.z_valid = True
            node._on_local_position(m)

        for i in range(0, 11):
            lp(i * 0.1, 0.0)
        assert node._yaw_still_s == pytest.approx(1.0)
        # 1 s of NaN headings: stillness and rate must reset.
        for i in range(11, 21):
            m = VehicleLocalPosition()
            m.timestamp = int(i * 0.1 * 1e6)
            m.heading = float('nan')
            m.xy_valid = m.z_valid = True
            node._on_local_position(m)
        assert node._yaw_still_s == 0.0
        assert node._px4_yaw_rate is None
        # Two finite samples after NaN: still clock starts fresh, not 11 s.
        lp(2.1, 0.0)
        lp(2.2, 0.0)
        assert node._yaw_still_s == pytest.approx(0.1)
        assert node._yaw_still_s < 1.0
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_px4_timestamp_reset_restarts_yaw_stillness():
    """A PX4 timestamp going backwards must restart the stillness timeline."""
    rclpy = pytest.importorskip('rclpy')
    from px4_msgs.msg import VehicleLocalPosition
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        def lp(ts_s, heading_deg):
            m = VehicleLocalPosition()
            m.timestamp = int(ts_s * 1e6)
            m.heading = math.radians(heading_deg)
            m.xy_valid = m.z_valid = True
            node._on_local_position(m)

        for i in range(0, 61):
            lp(100.0 + i * 0.1, 0.0)
        assert node._yaw_still_s == pytest.approx(6.0)
        # SITL restart: timestamp jumps backwards.
        lp(0.5, 0.0)
        assert node._yaw_still_s == 0.0
        assert node._px4_yaw_rate is None
        lp(0.6, 0.0)
        lp(0.7, 0.0)
        assert node._yaw_still_s == pytest.approx(0.2)
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_drops_ov_older_than_max_ov_age_s():
    """OV samples older than max_ov_age_s are dropped, not stamped fresh."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        assert node.get_parameter('max_ov_age_s').value == 0.5
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_pos = (0.0, 0.0, 0.0)
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = 0.0
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        _stamp_odom(msg, node, age_s=2.1)
        node._on_odom(msg)
        assert sent == []
        assert node._dropped_ov_age == 1
        assert node._yaw_off is None
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_ov_age_under_max_is_backdated():
    """OV latency under max_ov_age_s is reflected in timestamp_sample."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 5_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_pos = (0.0, 0.0, 0.0)
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = 0.0
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        age_s = 0.3
        _stamp_odom(msg, node, age_s=age_s)
        node._on_odom(msg)
        assert len(sent) == 1
        delta_us = int(sent[0].timestamp) - int(sent[0].timestamp_sample)
        assert delta_us == pytest.approx(age_s * 1e6, rel=0.05, abs=50_000)
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_transport_dropout_keeps_alignment():
    """A multi-second OV gap while moving must not clear alignment as a reset.

    3 s dropout with a 6 m step: capped allowance at defaults is
    align_reset_jump_m + max_speed_mps * max_input_gap_s = 5 + 15*0.5 = 12.5 m,
    so 6 m (> absolute jump_m) still keeps the alignment. A long gap alone
    does not clear.
    """
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_pos = (0.0, 0.0, -5.0)
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = 0.0
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        msg.pose.pose.position.z = 5.0
        _stamp_odom(msg, node, seq_ns=0)
        node._on_odom(msg)
        assert node._yaw_off is not None
        aligned_yaw = node._yaw_off
        # 3 s dropout at 2 m/s -> 6 m step (> align_reset_jump_m 5) but
        # within capped jump_m + max_speed*max_input_gap (5 + 15*0.5 = 12.5).
        gap_ns = 3_000_000_000
        next_ns = node._last_stamp_ns + gap_ns
        msg.pose.pose.position.x = 6.0
        msg.header.stamp.sec = next_ns // 1_000_000_000
        msg.header.stamp.nanosec = next_ns % 1_000_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._on_odom(msg)
        assert node._yaw_off == aligned_yaw
        assert node._translation is not None
        assert len(sent) == 2
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_long_gap_with_teleport_clears_alignment():
    """A long OV outage plus a 30 m jump must clear the stale alignment."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_pos = (0.0, 0.0, -5.0)
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = 0.0
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        msg.pose.pose.position.z = 5.0
        _stamp_odom(msg, node, seq_ns=0)
        node._on_odom(msg)
        assert node._yaw_off is not None
        reset_before = node._reset_counter
        # 3 s >> max_input_gap_s (0.5); without the cap, jump_limit would be
        # 5 + 15*3 = 50 and a 30 m teleport would keep the stale alignment.
        # With the cap, limit = 5 + 15*0.5 = 12.5, so 30 m clears.
        gap_ns = 3_000_000_000
        next_ns = node._last_stamp_ns + gap_ns
        msg.pose.pose.position.x = 30.0
        msg.header.stamp.sec = next_ns // 1_000_000_000
        msg.header.stamp.nanosec = next_ns % 1_000_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._on_odom(msg)
        assert node._yaw_off is None
        assert node._translation is None
        assert node._reset_counter == (reset_before + 1) % 256
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_long_gap_small_step_keeps_alignment():
    """A long OV gap with a small pose step (< align_reset_jump_m) keeps alignment."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_pos = (0.0, 0.0, -5.0)
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = 0.0
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        msg.pose.pose.position.z = 5.0
        _stamp_odom(msg, node, seq_ns=0)
        node._on_odom(msg)
        assert node._yaw_off is not None
        aligned_yaw = node._yaw_off
        # 3 s gap with a 3 m step (< jump_m 5); long gap alone must not clear.
        gap_ns = 3_000_000_000
        next_ns = node._last_stamp_ns + gap_ns
        msg.pose.pose.position.x = 3.0
        msg.header.stamp.sec = next_ns // 1_000_000_000
        msg.header.stamp.nanosec = next_ns % 1_000_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._on_odom(msg)
        assert node._yaw_off == aligned_yaw
        assert node._translation is not None
        assert len(sent) == 2
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_gap_exactly_at_max_input_gap_keeps_alignment():
    """Cap applies the same at gap == max_input_gap_s as for a longer gap.

    Default jump_limit = 5 + 15*0.5 = 12.5 m. A 12 m step at gap ==
    max_input_gap_s keeps alignment; 13 m after a longer gap clears.
    """
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_pos = (0.0, 0.0, -5.0)
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = 0.0
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        msg.pose.pose.position.z = 5.0
        _stamp_odom(msg, node, seq_ns=0)
        node._on_odom(msg)
        assert node._yaw_off is not None
        aligned_yaw = node._yaw_off
        # Exactly max_input_gap_s: 12 m < capped limit 12.5 keeps alignment.
        gap_ns = int(node._gate.max_input_gap_s * 1e9)
        next_ns = node._last_stamp_ns + gap_ns
        msg.pose.pose.position.x = 12.0
        msg.header.stamp.sec = next_ns // 1_000_000_000
        msg.header.stamp.nanosec = next_ns % 1_000_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._on_odom(msg)
        assert node._yaw_off == aligned_yaw
        assert node._translation is not None
        assert len(sent) == 2
        reset_before = node._reset_counter
        # Longer gap, same capped limit: 13 m > 12.5 clears.
        gap_ns = 3_000_000_000
        next_ns = node._last_stamp_ns + gap_ns
        msg.pose.pose.position.x = 12.0 + 13.0
        msg.header.stamp.sec = next_ns // 1_000_000_000
        msg.header.stamp.nanosec = next_ns % 1_000_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._on_odom(msg)
        assert node._yaw_off is None
        assert node._translation is None
        assert node._reset_counter == (reset_before + 1) % 256
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_true_ov_teleport_still_clears_alignment():
    """A tens-of-metres OV jump still clears alignment (true VIO reset)."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 1_000_000
        node._lp_rx_ns = node.get_clock().now().nanoseconds
        node._px4_pos = (0.0, 0.0, -5.0)
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = 0.0
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        msg.pose.pose.position.z = 5.0
        _stamp_odom(msg, node, seq_ns=0)
        node._on_odom(msg)
        assert node._yaw_off is not None
        msg.pose.pose.position.x = 50.0
        _stamp_odom(msg, node, seq_ns=10_000_000)
        node._on_odom(msg)
        assert node._yaw_off is None
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_timestamp_sample_tracks_local_position_age():
    """timestamp_sample uses PX4 time extrapolated by LP receive age."""
    q = _q_yaw(0.0)
    rclpy = pytest.importorskip('rclpy')
    from nav_msgs.msg import Odometry
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge()
    try:
        sent = []
        node._pub = type('P', (), {'publish': lambda self, m: sent.append(m)})()
        node._gate_on = False
        node._px4_ts_us = 10_000_000
        # LP arrived 400 ms ago (under the 0.5 s drop limit).
        node._lp_rx_ns = node.get_clock().now().nanoseconds - 400_000_000
        node._px4_pos = (0.0, 0.0, 0.0)
        node._px4_xy_valid = node._px4_z_valid = True
        node._px4_heading = 0.0
        node._px4_yaw_rate = 0.0
        node._yaw_still_s = 10.0
        msg = Odometry()
        o = msg.pose.pose.orientation
        o.x, o.y, o.z, o.w = q
        _stamp_odom(msg, node, age_s=0.0)
        node._on_odom(msg)
        assert len(sent) == 1
        # Extrapolated PX4 now ≈ 10_000_000 + 400_000 µs.
        assert sent[0].timestamp == pytest.approx(10_400_000, abs=50_000)
        assert sent[0].timestamp_sample == pytest.approx(
            sent[0].timestamp, abs=50_000)
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()


def test_node_accepts_int_overrides_for_align_float_params():
    """align_max_yaw_rate_deg_s:=5 and align_min_still_s:=6 must not raise."""
    rclpy = pytest.importorskip('rclpy')
    from rclpy.parameter import Parameter
    from drone_localization.vision_px4_bridge import VisionPx4Bridge

    ctx_owner = not rclpy.ok()
    if ctx_owner:
        rclpy.init()
    node = VisionPx4Bridge(parameter_overrides=[
        Parameter('align_max_yaw_rate_deg_s', value=5),
        Parameter('align_min_still_s', value=6),
    ])
    try:
        assert node._align_min_still_s == 6.0
        assert node._align_max_yaw_rate == pytest.approx(math.radians(5.0))
    finally:
        node.destroy_node()
        if ctx_owner:
            rclpy.shutdown()
