# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""From Blender objects' geometry to the marker link messages. Pure Python, no bpy, so it is tested on its own.

Three things live here:

* ``measure`` / ``place``: a marker's shape from an object's bounds, and where it stands. A marker is a box, sphere, capsule
  or point whose ``(x, y, z)`` is the middle of its base (a point's is the point) and whose yaw is the heading of its own
  X axis, counter-clockwise from world +X, which is what the phone draws.
* ``Framing``: Blender world to the stream frame the phone's markers live in, the inverse of the way ``runtime`` places the
  camera (``placed = base . (S0^-1 . S)``), so a marker lands where the camera it drives would see it.
* ``MarkerSender``: which messages to write now: the definitions and key list when they change and once a second, the
  positions when something moved or twice a second at least.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Callable, Optional, Sequence

from . import markerlink as ml
from . import mathutil

Vec3 = tuple
TILT_LIMIT_DEG = 5.0  # an object tilted more than this gets world-aligned bounds (an upright box would no longer fit it)
MIN_POINT_SIZE_M = 0.1
SIZE_STEP_M = 0.01  # a live size is resent when a side changes by more than this
POSITION_EPSILON = 1e-4  # wire units; smaller moves are not worth a message

SHAPES = ("BOX", "SPHERE", "CAPSULE", "POINT")
BOUNDS_MODES = ("AUTO", "OBJECT", "WORLD")


# ------------------------------------------------------------------------------------------- shape from bounds

@dataclass(frozen=True)
class Shape3D:
    """A marker's size and where its middle is relative to the object's origin. ``aligned`` says the offset (and the
    box) turn with the object; otherwise both are in the world's axes and the box keeps a heading of zero."""
    width: float
    depth: float
    height: float
    offset: tuple = (0.0, 0.0, 0.0)
    aligned: bool = True


@dataclass(frozen=True)
class Geometry:
    """A marker in Blender world units: the middle of its base, the yaw in degrees, and its size."""
    x: float
    y: float
    z: float
    yaw: float
    width: float
    depth: float
    height: float


def _corners(lo: Sequence[float], hi: Sequence[float]) -> list:
    return [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]


def tilt_degrees(rot) -> float:
    """How far the object's own up axis leans from the world's."""
    up = mathutil.quat_rotate(rot, (0.0, 0.0, 1.0))
    return math.degrees(math.acos(max(-1.0, min(1.0, up[2]))))


def heading_degrees(rot) -> float:
    """The angle of the object's own +X axis about the vertical, counter-clockwise from world +X."""
    x = mathutil.quat_rotate(rot, (1.0, 0.0, 0.0))
    if abs(x[0]) < 1e-9 and abs(x[1]) < 1e-9:
        return 0.0
    return math.degrees(math.atan2(x[1], x[0]))


def _reduce(shape: str, w: float, d: float, h: float) -> tuple:
    """The sizes a shape actually uses: a sphere is as wide as its longest side, a capsule as wide as its wider side."""
    if shape == "SPHERE":
        longest = max(w, d, h)
        return longest, longest, longest
    if shape == "CAPSULE":
        wide = max(w, d)
        return wide, wide, h
    if shape == "POINT":
        return MIN_POINT_SIZE_M, MIN_POINT_SIZE_M, MIN_POINT_SIZE_M
    return w, d, h


def measure(
    shape: str, mode: str, lo: Sequence[float], hi: Sequence[float], rot, scale: Sequence[float],
    dims: Optional[Sequence[float]] = None, tilt_limit: float = TILT_LIMIT_DEG,
) -> Shape3D:
    """The shape for an object whose local bounds are ``lo``..``hi``, turned by ``rot`` and scaled by ``scale``.

    ``mode`` is the bounds rule: "OBJECT" keeps the object's own axes, "WORLD" takes the box round it in the world's axes,
    "AUTO" keeps the object's axes unless it is tilted more than ``tilt_limit`` degrees. ``dims`` (width, depth, height),
    when given, replaces the bounds: a box of that size centred on the origin, turning with the object."""
    if shape == "POINT":
        return Shape3D(MIN_POINT_SIZE_M, MIN_POINT_SIZE_M, MIN_POINT_SIZE_M)
    if dims is not None:
        w, d, h = _reduce(shape, *(abs(v) for v in dims))
        return Shape3D(w, d, h)
    sx, sy, sz = (abs(v) for v in scale)
    world = mode == "WORLD" or (mode == "AUTO" and tilt_degrees(rot) > tilt_limit)
    if world:
        points = [mathutil.quat_rotate(rot, (c[0] * sx, c[1] * sy, c[2] * sz)) for c in _corners(lo, hi)]
        return measure_points(shape, points)
    w, d, h = (hi[0] - lo[0]) * sx, (hi[1] - lo[1]) * sy, (hi[2] - lo[2]) * sz
    centre = ((lo[0] + hi[0]) / 2 * sx, (lo[1] + hi[1]) / 2 * sy, (lo[2] + hi[2]) / 2 * sz)
    w, d, h = _reduce(shape, abs(w), abs(d), abs(h))
    return Shape3D(w, d, h, centre, True)


def measure_points(shape: str, points: Sequence[Sequence[float]]) -> Shape3D:
    """The shape of world-aligned bounds round ``points`` (relative to the origin the shape will be placed at)."""
    if not points:
        return Shape3D(MIN_POINT_SIZE_M, MIN_POINT_SIZE_M, MIN_POINT_SIZE_M, aligned=False)
    lo = [min(p[i] for p in points) for i in range(3)]
    hi = [max(p[i] for p in points) for i in range(3)]
    w, d, h = _reduce(shape, hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])
    return Shape3D(w, d, h, tuple((lo[i] + hi[i]) / 2 for i in range(3)), False)


def place(shape3d: Shape3D, shape: str, loc: Sequence[float], rot) -> Geometry:
    """Where a measured shape stands when its object is at ``loc`` turned by ``rot``."""
    if shape3d.aligned:
        o = mathutil.quat_rotate(rot, shape3d.offset)
        yaw = heading_degrees(rot)
    else:
        o = shape3d.offset
        yaw = 0.0
    if shape == "POINT":  # the point itself, not the middle of a base
        return Geometry(loc[0] + o[0], loc[1] + o[1], loc[2] + o[2], yaw, shape3d.width, shape3d.depth, shape3d.height)
    return Geometry(
        loc[0] + o[0], loc[1] + o[1], loc[2] + o[2] - shape3d.height / 2.0, yaw,
        shape3d.width, shape3d.depth, shape3d.height,
    )


# ------------------------------------------------------------------------------------------- the stream frame

class Framing:
    """Blender world to the stream frame, in wire units.

    ``scale`` is Blender units per wire unit and ``flips`` the mirrored axes (the add-on's *Axes and units*). ``transform``
    is where the stream frame stands in Blender world, ``base . S0^-1``, while Zero is active, else None (the frame is
    Blender's own). Positions and headings both go through the inverse of what ``runtime`` does to the camera."""

    def __init__(self, scale: float = 1.0, flips: Sequence[bool] = (False, False, False), transform=None):
        self.scale = scale if scale and scale > 0 else 1.0
        self.flips = tuple(flips)
        self.transform = transform
        self._inverse = mathutil.transform_inverse(transform) if transform is not None else None

    def _unflip(self, v: Sequence[float]) -> tuple:
        return tuple(-c if f else c for c, f in zip(v, self.flips))

    def point(self, p: Sequence[float]) -> tuple:
        """A Blender world position as a wire position."""
        if self._inverse is not None:
            p = mathutil.transform_mul(self._inverse, (tuple(p), mathutil.IDENTITY))[0]
        return tuple(c / self.scale for c in self._unflip(p))

    def yaw(self, world_degrees: float) -> float:
        """A heading (counter-clockwise from world +X) as the heading in the stream frame."""
        a = math.radians(world_degrees)
        d = (math.cos(a), math.sin(a), 0.0)
        if self._inverse is not None:
            d = mathutil.quat_rotate(self._inverse[1], d)
        d = self._unflip(d)
        if abs(d[0]) < 1e-9 and abs(d[1]) < 1e-9:
            return 0.0
        return math.degrees(math.atan2(d[1], d[0]))


# ------------------------------------------------------------------------------------------- bones

def bone_position(head: Sequence[float], tail: Sequence[float], along: float) -> tuple:
    """A point on a bone: ``along`` 0 is its head (the joint end), 1 its tail, 0.5 the middle."""
    t = max(0.0, min(1.0, along))
    return tuple(head[i] + (tail[i] - head[i]) * t for i in range(3))


def bone_key(object_name: str, bone_name: str) -> str:
    """The key of a bone marker, ``object/bone``, within 32 characters: the bone's name is kept whole when it can be and the
    object's name is cut instead, because that is the part that tells the markers of one rig apart."""
    room = ml.MAX_KEY_LENGTH - 1  # for the slash
    bone = bone_name[:room]
    obj = object_name[: max(1, room - len(bone))]
    return (obj + "/" + bone)[: ml.MAX_KEY_LENGTH]


# ------------------------------------------------------------------------------------------- the messages

def unique_keys(names: Sequence[str]) -> list:
    """Marker keys from object names: at most 32 characters, never empty, never twice the same (a number is added)."""
    out: list = []
    seen: set = set()
    for raw in names:
        base = (raw or "Marker")[: ml.MAX_KEY_LENGTH]
        key, n = base, 2
        while key in seen:
            suffix = " %d" % n
            key = base[: ml.MAX_KEY_LENGTH - len(suffix)] + suffix
            n += 1
        seen.add(key)
        out.append(key)
    return out


@dataclass(frozen=True)
class MarkerState:
    """One marker as the sender sees it this step: its definition and its place in the stream frame (wire units)."""
    key: str
    name: str
    shape: int  # markerlink.SHAPES
    color: int
    width: float  # metres
    depth: float
    height: float
    anchor: int
    x: float
    y: float
    z: float
    yaw: float
    visible: bool = True


def _same_definition(a: MarkerState, b: MarkerState) -> bool:
    return (
        a.key == b.key and a.name == b.name and a.shape == b.shape and a.color == b.color and a.anchor == b.anchor
        and a.visible == b.visible
        and abs(a.width - b.width) <= SIZE_STEP_M and abs(a.depth - b.depth) <= SIZE_STEP_M
        and abs(a.height - b.height) <= SIZE_STEP_M
    )


class MarkerSender:
    """Decides what to send. ``step`` is called often; it returns the datagrams to write now (often none).

    * the keys and definitions, as soon as they change (a size at most 10 times a second) and in any case once a second, so a
      phone that missed a packet or joined late catches up, and with them what this receiver can do;
    * the positions, when a marker moved or the scene time changed (at most ``max_hz`` times a second), and at least twice a
      second even when nothing moves (the phone calls a link quiet after three seconds);
    * the roles (``rolesync.RoleSync.message()``), as soon as they change and with the definitions.
    """

    def __init__(
        self, clock: Callable[[], float] = time.perf_counter, max_hz: float = 60.0,
        def_period: float = 1.0, heartbeat_period: float = 0.5, def_change_period: float = 0.1,
    ):
        self._clock = clock
        self._min_gap = 1.0 / max_hz
        self._def_period = def_period
        self._heartbeat = heartbeat_period
        self._def_change_gap = def_change_period
        self.seq = 0
        self._sent_defs: list = []
        self._defs_at = -1e9
        self._last_step = -1e9
        self._positions_at = -1e9
        self._sent_positions: Optional[list] = None
        self._sent_time: Optional[int] = None
        self._sent_roles: Optional[bytes] = None

    def due(self) -> bool:
        """False while it is too soon for another step, so the caller can skip the work of measuring."""
        return self._clock() - self._last_step >= self._min_gap

    def step(self, markers: Sequence[MarkerState], scene_time_us: int, roles: Optional[bytes] = None) -> list:
        now = self._clock()
        self._last_step = now
        markers = list(markers)[: ml.MAX_MARKERS]
        out: list = []
        send_defs = False
        if now - self._defs_at >= self._def_period:
            send_defs = True
        elif self._definitions_changed(markers) and now - self._defs_at >= self._def_change_gap:
            send_defs = True
        if send_defs:
            for m in markers:
                out.append(ml.encode_def(m.key, m.name, m.shape, m.color, m.width, m.depth, m.height, m.anchor, m.visible))
            out.append(ml.encode_keys([m.key for m in markers]))
            out.append(ml.encode_caps())
            self._sent_defs = markers
            self._defs_at = now
        if roles is not None and (send_defs or roles != self._sent_roles):
            out.append(roles)  # after the keys, so a role never names a marker the phone has not heard of yet
            self._sent_roles = roles

        places = [(m.x, m.y, m.z, m.yaw) for m in markers]
        moved = self._sent_positions is None or len(places) != len(self._sent_positions) or any(
            abs(a - b) > POSITION_EPSILON for p, q in zip(places, self._sent_positions) for a, b in zip(p, q)
        )
        if moved or scene_time_us != self._sent_time or now - self._positions_at >= self._heartbeat:
            out.append(ml.encode_positions(
                scene_time_us, self.seq, [(i, m.x, m.y, m.z, m.yaw) for i, m in enumerate(markers)],
            ))
            self.seq += 1
            self._positions_at = now
            self._sent_positions = places
            self._sent_time = scene_time_us
        return out

    def _definitions_changed(self, markers: Sequence[MarkerState]) -> bool:
        if len(markers) != len(self._sent_defs):
            return True
        return any(not _same_definition(a, b) for a, b in zip(markers, self._sent_defs))

    @staticmethod
    def bye() -> bytes:
        return ml.encode_bye()


def phone_status_text(link, seconds_linked: float) -> tuple:
    """What to tell the artist about the phone's end of the link, as (icon, text). ``link`` is the last
    ``osc.LinkStatus`` heard from the phone (None if nothing was heard lately); ``seconds_linked`` how long we have been sending."""
    if link is None:
        if seconds_linked < 3.0:
            return ("TIME", "Waiting for the phone to answer")
        return ("ERROR", "The phone does not answer: turn on Settings > Stream > Scene link in the app")
    if link.state == 0:
        return ("ERROR", "The phone's marker link is off: turn on Settings > Stream > Scene link")
    if link.state == 1:
        return ("TIME", "The phone is listening: allow this computer on the phone")
    return ("CHECKMARK", "Phone linked, %d marker%s" % (link.markers, "" if link.markers == 1 else "s"))
