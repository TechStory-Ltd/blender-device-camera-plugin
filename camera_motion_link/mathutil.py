# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""Rotation and position math for the LiveTracker stream. Pure Python, no bpy or mathutils.

Quaternions are (w, x, y, z) tuples, the order Blender's `mathutils.Quaternion` takes.

The wire frame (the app's Default axis preset) is right-handed with +X right, +Y forward and +Z up,
which is Blender's world frame. The camera angles are composed as yaw about world up, then pitch, then roll about the
camera's own axes:

    pan   positive = turn right (clockwise seen from above)
    tilt  positive = look up
    roll  positive = roll right (clockwise seen from behind)

A Blender camera looks down its local -Z with +Y up, while the wire camera looks along +Y with +Z up, so the result
is multiplied by a fixed +90 degree turn about X (BRIDGE).

The tilt and roll signs were checked on a phone with the Default mapping; `camera_quaternion` still takes an invert
flag for each angle, so another mapping is a setting, not a code change.
"""
from __future__ import annotations

import math
from typing import Sequence

Quat = tuple[float, float, float, float]
Vec3 = tuple[float, float, float]

IDENTITY: Quat = (1.0, 0.0, 0.0, 0.0)


def quat_from_axis_angle(axis: Vec3, degrees: float) -> Quat:
    half = math.radians(degrees) / 2.0
    n = math.sqrt(axis[0] ** 2 + axis[1] ** 2 + axis[2] ** 2)
    s = math.sin(half) / n
    return (math.cos(half), axis[0] * s, axis[1] * s, axis[2] * s)


def quat_mul(a: Quat, b: Quat) -> Quat:
    """Hamilton product a * b: applies b first, then a, when rotating a vector."""
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    )


def quat_normalize(q: Quat) -> Quat:
    n = math.sqrt(q[0] ** 2 + q[1] ** 2 + q[2] ** 2 + q[3] ** 2)
    if n == 0.0:
        return IDENTITY
    return (q[0] / n, q[1] / n, q[2] / n, q[3] / n)


def quat_rotate(q: Quat, v: Vec3) -> Vec3:
    """Rotate vector `v` by the unit quaternion `q`."""
    w, x, y, z = q
    # t = 2 * cross(q.xyz, v); v' = v + w*t + cross(q.xyz, t)
    tx = 2.0 * (y * v[2] - z * v[1])
    ty = 2.0 * (z * v[0] - x * v[2])
    tz = 2.0 * (x * v[1] - y * v[0])
    return (
        v[0] + w * tx + (y * tz - z * ty),
        v[1] + w * ty + (z * tx - x * tz),
        v[2] + w * tz + (x * ty - y * tx),
    )


def quat_slerp(a: Quat, b: Quat, t: float) -> Quat:
    """Spherical interpolation along the shorter arc; falls back to a normalised lerp when nearly parallel."""
    dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3]
    if dot < 0.0:  # q and -q are the same rotation: take the short way round
        b = (-b[0], -b[1], -b[2], -b[3])
        dot = -dot
    if dot > 0.9995:
        return quat_normalize(tuple(a[i] + (b[i] - a[i]) * t for i in range(4)))  # type: ignore[arg-type]
    theta = math.acos(dot)
    sin_theta = math.sin(theta)
    wa = math.sin((1.0 - t) * theta) / sin_theta
    wb = math.sin(t * theta) / sin_theta
    return quat_normalize(tuple(a[i] * wa + b[i] * wb for i in range(4)))  # type: ignore[arg-type]


def quat_conjugate(q: Quat) -> Quat:
    """The inverse of a unit quaternion."""
    return (q[0], -q[1], -q[2], -q[3])


# A rigid transform is (position, rotation); `transform_mul(a, b)` applies b first, then a, like matrix a @ b.
Transform = tuple[Vec3, Quat]


def transform_mul(a: Transform, b: Transform) -> Transform:
    rotated = quat_rotate(a[1], b[0])
    return (
        (a[0][0] + rotated[0], a[0][1] + rotated[1], a[0][2] + rotated[2]),
        quat_normalize(quat_mul(a[1], b[1])),
    )


def transform_inverse(t: Transform) -> Transform:
    inv = quat_conjugate(t[1])
    p = quat_rotate(inv, t[0])
    return ((-p[0], -p[1], -p[2]), inv)


def rezero(base: Transform, at_zero: Transform, now: Transform) -> Transform:
    """Where the camera goes after "Zero": it starts at `base` (where it was when Zero was pressed) and then follows
    the phone's motion since `at_zero`, expressed in the camera's own frame at that moment."""
    return transform_mul(base, transform_mul(transform_inverse(at_zero), now))


def lerp3(a: Sequence[float], b: Sequence[float], t: float) -> Vec3:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


# Wire camera -> Blender camera: local -Z (Blender forward) must land on wire +Y, local +Y (Blender up) on wire +Z.
BRIDGE: Quat = quat_from_axis_angle((1.0, 0.0, 0.0), 90.0)

_X: Vec3 = (1.0, 0.0, 0.0)
_Y: Vec3 = (0.0, 1.0, 0.0)
_Z: Vec3 = (0.0, 0.0, 1.0)


def wire_quaternion(pan: float, tilt: float, roll: float) -> Quat:
    """The wire camera's own orientation for pan / tilt / roll (degrees): the rotation of its axes (X right, Y forward, Z up) into
    the stream frame, before the Blender camera bridge."""
    yaw_q = quat_from_axis_angle(_Z, -pan)  # clockwise from above is negative about +Z
    pitch_q = quat_from_axis_angle(_X, tilt)  # about the camera's right axis: positive looks up
    roll_q = quat_from_axis_angle(_Y, roll)  # about the camera's forward axis: positive rolls right
    return quat_normalize(quat_mul(quat_mul(yaw_q, pitch_q), roll_q))


def camera_quaternion(
    pan: float, tilt: float, roll: float,
    invert_pan: bool = False, invert_tilt: bool = False, invert_roll: bool = False,
) -> Quat:
    """World orientation of a Blender camera for the wire's pan / tilt / roll (degrees)."""
    if invert_pan:
        pan = -pan
    if invert_tilt:
        tilt = -tilt
    if invert_roll:
        roll = -roll
    return quat_normalize(quat_mul(wire_quaternion(pan, tilt, roll), BRIDGE))


def map_position(
    x: float, y: float, z: float, scale: float = 1.0,
    flip_x: bool = False, flip_y: bool = False, flip_z: bool = False,
) -> Vec3:
    """Wire position (the stream's unit, metres, with the app's Space scale gain already in it) to Blender units. `scale` is Blender units
    per wire unit: see `blender_units_per_wire_unit`."""
    return (
        (-x if flip_x else x) * scale,
        (-y if flip_y else y) * scale,
        (-z if flip_z else z) * scale,
    )


def metres_per_blender_unit(unit_system: str, scale_length: float) -> float:
    """Metres in one Blender unit: the scene's Unit Scale `scale_length`, or 1 when it is not positive or the scene's Unit System is "NONE"
    (Blender ignores the Unit Scale then, so a Blender unit is a plain unit and a metre is the natural reading)."""
    if unit_system == "NONE" or not scale_length or scale_length <= 0:
        return 1.0
    return scale_length


def blender_units_per_wire_unit(metres_per_wire_unit: float, scale_length: float, extra: float = 1.0) -> float:
    """Blender units in one unit of the stream's positions: the metres in that unit over the metres in one Blender unit (the scene's Unit
    Scale `scale_length`; 1 when it is not positive), times `extra`, the add-on's Position scale. A metre stream into a metre scene is 1,
    into a scene at Unit Scale 0.01 (a Blender unit is a centimetre) 100."""
    metres_per_blender_unit = scale_length if scale_length and scale_length > 0 else 1.0
    return metres_per_wire_unit / metres_per_blender_unit * extra
