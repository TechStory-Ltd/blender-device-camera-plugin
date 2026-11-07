# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""UDP receiver and jitter-absorbing timeline for the LiveTracker stream. Pure Python, no bpy.

`Receiver` owns a socket thread that decodes datagrams (osc.py), keeps poses in a `Timeline`, and queues button
commands. The Blender side (runtime.py) only calls `render()` and `drain_commands()` from its main-thread timer.

The Timeline places each pose on the phone's capture clock instead of trusting arrival order and arrival time:

  - poses are kept sorted by capture time, so a packet that arrives late is still used, and a repeat of the same
    sensor sample (equal capture time) is dropped;
  - the offset between the two clocks is the smallest `arrival - capture` seen in the last few seconds, which is the
    best-case network delay and ignores the packets that were late. It follows a faster path down at once and a
    slower one up gradually, so a change in delay does not make the camera lurch;
  - rendering interpolates between the two samples around `now - offset - delay`, holding or briefly extrapolating
    past the newest sample.

Arrival times must come from a high-resolution clock. `time.monotonic()` ticks every 15.6 ms on Windows before
Python 3.13, so the default here is `time.perf_counter_ns`.
"""
from __future__ import annotations

import bisect
import collections
import queue
import socket
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from . import mathutil, osc

Convert = Callable[[osc.Pose], tuple]  # Pose -> (position Vec3, rotation Quat)


@dataclass(frozen=True)
class RefState:
    """The Ref marker as the host evaluates it now, in the stream frame and wire units: the anchor point and the heading (degrees,
    counter-clockwise about +Z; used only when the sample's follow mode passes the heading on)."""
    key: str
    offset: tuple
    yaw_deg: float
    follow: Optional[int] = None  # None for older fixture producers


@dataclass(frozen=True)
class LocalContext:
    """What a reference-local sample needs from the host: ``ref()`` the reference now (None when it cannot be resolved), and
    ``place(position, wire_quaternion)`` the add-on's placement of a stream-frame camera (axis map and camera bridge)."""
    ref: Callable[[], Optional[RefState]]
    place: Callable[[tuple, tuple], tuple]

DEFAULT_PORT = 4000


@dataclass(frozen=True)
class Render:
    position: tuple
    rotation: tuple
    zoom: float  # lens integers as sent, interpolated: calibrated zoom is micrometres (focal length x 1000)
    focus: float
    iris: float
    state: str  # "interpolated", "extrapolated" or "held"


class Timeline:
    def __init__(
        self,
        max_samples: int = 512,
        offset_window_ns: int = 5_000_000_000,
        slew_up_ns_per_s: int = 2_000_000,
        reboot_jump_ns: int = 10_000_000_000,
        extrapolate_limit_ns: int = 50_000_000,
    ):
        self.max_samples = max_samples
        self.offset_window_ns = offset_window_ns
        self.slew_up_ns_per_s = slew_up_ns_per_s
        self.reboot_jump_ns = reboot_jump_ns
        self.extrapolate_limit_ns = extrapolate_limit_ns
        self.reset()

    def reset(self) -> None:
        self._caps: list = []  # capture times, ascending
        self._poses: list = []  # the matching osc.Pose objects
        self._diffs: collections.deque = collections.deque()  # (arrival_ns, arrival_ns - capture_ns)
        self.offset_ns: Optional[float] = None
        self._offset_at_ns = 0

    @property
    def sample_count(self) -> int:
        return len(self._caps)

    @property
    def spread_ms(self) -> float:
        """Largest minus smallest `arrival - capture` in the window: the network jitter, as a receiver sees it."""
        if not self._diffs:
            return 0.0
        values = [d for _, d in self._diffs]
        return (max(values) - min(values)) / 1e6

    def add(self, pose: osc.Pose, arrival_ns: int) -> str:
        """Returns "new", "repeat" (same sensor sample again), "stale" (older than everything kept) or "reset"
        (the phone's clock restarted: everything before it was dropped)."""
        result = "new"
        cap = pose.capture_ns
        if self._caps and cap < self._caps[-1] - self.reboot_jump_ns:
            self.reset()
            result = "reset"

        # The clock offset: smallest arrival - capture over the window.
        self._diffs.append((arrival_ns, arrival_ns - cap))
        while self._diffs and self._diffs[0][0] < arrival_ns - self.offset_window_ns:
            self._diffs.popleft()
        target = min(d for _, d in self._diffs)
        if self.offset_ns is None:
            self.offset_ns = float(target)
        elif target <= self.offset_ns:
            self.offset_ns = float(target)
        else:
            max_up = self.slew_up_ns_per_s * (arrival_ns - self._offset_at_ns) / 1e9
            self.offset_ns = min(float(target), self.offset_ns + max_up)
        self._offset_at_ns = arrival_ns

        i = bisect.bisect_left(self._caps, cap)
        if i < len(self._caps) and self._caps[i] == cap:
            return "repeat"
        if i == 0 and len(self._caps) >= self.max_samples:
            return "stale"
        self._caps.insert(i, cap)
        self._poses.insert(i, pose)
        if len(self._caps) > self.max_samples:
            del self._caps[0]
            del self._poses[0]
        return result

    def render(self, now_ns: int, delay_ns: int, convert: Convert, local: Optional[LocalContext] = None) -> Optional[Render]:
        """The camera state at `now - delay`, in the phone's timeline. None until a pose has arrived. ``local`` resolves the
        reference of reference-local samples (osc.RefPose) against the host's own scene, now."""
        if not self._caps or self.offset_ns is None:
            return None
        t = now_ns - self.offset_ns - delay_ns  # on the phone's capture clock
        caps, poses = self._caps, self._poses
        i = bisect.bisect_right(caps, t)

        if i == 0:
            return _single(poses[0], convert, local, "held")
        if i == len(caps):
            last = poses[-1]
            over = t - caps[-1]
            if len(caps) >= 2 and 0 < over <= self.extrapolate_limit_ns:
                dt = caps[-1] - caps[-2]
                if dt >= 1_000_000:  # two samples under 1 ms apart say nothing about velocity
                    return _blend(poses[-2], last, 1.0 + over / dt, convert, local, "extrapolated")
            return _single(last, convert, local, "held")

        a, b = poses[i - 1], poses[i]
        frac = (t - caps[i - 1]) / (caps[i] - caps[i - 1])
        return _blend(a, b, frac, convert, local, "interpolated")


def _local_render(a: osc.RefPose, b: Optional[osc.RefPose], frac: float, local: Optional[LocalContext], state: str) -> Optional[Render]:
    """The local pose of ``a`` (or the blend of ``a`` and ``b``, when they share one reference) composed with the host's reference
    now: ``R(now) * local``. None when the sample is not local, or the host cannot resolve the same reference."""
    if local is None or a.mode != osc.MODE_REF_LOCAL or (b is not None and not a.same_reference(b)):
        return None
    ref = local.ref()
    if ref is None or ref.key != a.ref_key or (ref.follow is not None and ref.follow != a.follow):
        return None
    qa = mathutil.wire_quaternion(*a.local[3:])
    if b is None:
        position, q, zoom, focus, iris = a.local[:3], qa, float(a.zoom), float(a.focus), float(a.iris)
    else:
        position = mathutil.lerp3(a.local[:3], b.local[:3], frac)
        q = mathutil.quat_slerp(qa, mathutil.wire_quaternion(*b.local[3:]), frac)
        zoom, focus, iris = (x + (y - x) * frac for x, y in ((a.zoom, b.zoom), (a.focus, b.focus), (a.iris, b.iris)))
    turn = mathutil.quat_from_axis_angle((0.0, 0.0, 1.0), ref.yaw_deg if a.follow == 1 else 0.0)
    turned = mathutil.quat_rotate(turn, position)
    world_position = (turned[0] + ref.offset[0], turned[1] + ref.offset[1], turned[2] + ref.offset[2])
    world_q = mathutil.quat_normalize(mathutil.quat_mul(turn, q))
    pos, rot = local.place(world_position, world_q)
    return Render(pos, rot, zoom, focus, iris, state)


def _single(pose, convert: Convert, local: Optional[LocalContext], state: str) -> Render:
    if isinstance(pose, osc.RefPose):
        got = _local_render(pose, None, 0.0, local, state)
        if got is not None:
            return got
        pose = pose.as_world()
    pos, rot = convert(pose)
    return Render(pos, rot, float(pose.zoom), float(pose.focus), float(pose.iris), state)


def _blend(a, b, frac: float, convert: Convert, local: Optional[LocalContext], state: str) -> Render:
    if isinstance(a, osc.RefPose) and isinstance(b, osc.RefPose):
        got = _local_render(a, b, frac, local, state)
        if got is not None:
            return got
        if a.session != b.session or a.generation != b.generation or a.follow != b.follow or a.ref_key != b.ref_key or a.mode != b.mode:
            return _single(b if frac >= 1.0 else a, convert, local, "held")  # never interpolate across a reference boundary
        a, b = a.as_world(), b.as_world()
    elif isinstance(a, osc.RefPose) or isinstance(b, osc.RefPose):
        a = a.as_world() if isinstance(a, osc.RefPose) else a
        b = b.as_world() if isinstance(b, osc.RefPose) else b
    pa, ra = convert(a)
    pb, rb = convert(b)
    return Render(
        mathutil.lerp3(pa, pb, frac),
        mathutil.quat_slerp(ra, rb, frac),
        a.zoom + (b.zoom - a.zoom) * frac,
        a.focus + (b.focus - a.focus) * frac,
        a.iris + (b.iris - a.iris) * frac,
        state,
    )


@dataclass(frozen=True)
class Status:
    running: bool
    error: Optional[str]
    poses_per_second: float
    seconds_since_pose: Optional[float]  # None until the first pose
    spread_ms: float
    poses_total: int
    bad_datagrams: int
    lens: Optional[osc.Lens]
    other_camera: Optional[int] = None  # a camera ID that poses are arriving with, other than the one listened for
    phone_ip: Optional[str] = None  # where the poses come from: the phone, and so where the marker link is sent
    link: Optional[osc.LinkStatus] = None  # the phone's last word on the marker link, if it was heard in the last 5 s
    link_roles: Optional[osc.LinkRoles] = None  # the roles in force on the phone's live scene, if heard in the last 5 s
    link_roles_count: int = 0  # how many role reports have arrived: a new one is a new number
    units: Optional[osc.Units] = None  # the unit the stream named for its positions, if it has (metres are assumed until then)


class Receiver:
    """Listens on a UDP port. `start()` binds on the calling thread so a bind failure is reported at once."""

    def __init__(
        self,
        port: int = DEFAULT_PORT,
        camera_id: int = 1,
        host: str = "0.0.0.0",
        clock_ns: Callable[[], int] = time.perf_counter_ns,
        ref_local: bool = False,
    ):
        self.ref_local = ref_local
        self._ref_identity = None
        self._ref_seq = None
        self._retired_ref_sessions = collections.deque(maxlen=16)
        self.legacy_ignored = 0
        self.port = port
        self.host = host
        self._camera_id = camera_id
        self._clock_ns = clock_ns
        self._lock = threading.Lock()
        self._timeline = Timeline()
        self._commands: queue.Queue = queue.Queue()
        self._command_seen: dict = {}
        self._arrivals: collections.deque = collections.deque()
        self._lens: Optional[osc.Lens] = None
        self._units: Optional[osc.Units] = None
        self._last_pose_ns: Optional[int] = None
        self._other_camera: Optional[int] = None
        self._other_camera_ns = 0
        self._phone_ip: Optional[str] = None
        self._link: Optional[osc.LinkStatus] = None
        self._link_ns = 0
        self._link_roles: Optional[osc.LinkRoles] = None
        self._link_roles_ns = 0
        self._link_roles_count = 0
        self._poses_total = 0
        self._bad = 0
        self._error: Optional[str] = None
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

    # --- control (main thread) ---

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        if self.running:
            return True
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind((self.host, self.port))
        except OSError as e:
            sock.close()
            self._error = "Cannot listen on UDP port %d: %s" % (self.port, e.strerror or e)
            return False
        sock.settimeout(0.1)
        self.port = sock.getsockname()[1]  # the real port when 0 was asked for
        self._sock = sock
        self._error = None
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="CameraTrackerLink", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)
        sock, self._sock = self._sock, None
        if sock is not None:
            sock.close()

    def set_camera_id(self, camera_id: int) -> None:
        if camera_id != self._camera_id:
            with self._lock:
                self._camera_id = camera_id
                self._timeline.reset()
                self._arrivals.clear()
                self._last_pose_ns = None
                self._other_camera = None
                self._phone_ip = None
                self._lens = None  # it described the previous camera
                self._ref_identity = self._ref_seq = None
                self._retired_ref_sessions.clear()

    def reset_timeline(self) -> None:
        with self._lock:
            self._timeline.reset()

    # --- reading (main thread) ---

    def render(self, now_ns: int, delay_ns: int, convert: Convert, local: Optional[LocalContext] = None) -> Optional[Render]:
        with self._lock:
            return self._timeline.render(now_ns, delay_ns, convert, local)

    @property
    def latest_lens(self) -> Optional[osc.Lens]:
        """The newest `/livetracker/lens` (which channels are calibrated, and their physical ranges)."""
        return self._lens

    @property
    def latest_units(self) -> Optional[osc.Units]:
        """The newest `/livetracker/units`: the unit the stream says its positions are in, and the phone's Space scale."""
        return self._units

    def blender_units_per_wire_unit(self, scale_length: float, extra: float = 1.0) -> float:
        """Blender units in one unit of the stream's positions, for a scene at Unit Scale `scale_length` and the add-on's Position scale
        `extra`. The stream is in metres until it names a unit this knows. Safe to call from a ``convert`` callback: it reads the unit
        without the lock that ``render`` holds."""
        units = self._units
        metres = osc.metres_per_unit(units.unit) if units is not None else None
        return mathutil.blender_units_per_wire_unit(osc.DEFAULT_STREAM_UNIT_M if metres is None else metres, scale_length, extra)

    def drain_commands(self) -> list:
        out = []
        while True:
            try:
                out.append(self._commands.get_nowait())
            except queue.Empty:
                return out

    def status(self) -> Status:
        now = self._clock_ns()
        with self._lock:
            while self._arrivals and self._arrivals[0] < now - 1_000_000_000:
                self._arrivals.popleft()
            return Status(
                running=self.running,
                error=self._error,
                poses_per_second=float(len(self._arrivals)),
                seconds_since_pose=None if self._last_pose_ns is None else (now - self._last_pose_ns) / 1e9,
                spread_ms=self._timeline.spread_ms,
                poses_total=self._poses_total,
                bad_datagrams=self._bad,
                lens=self._lens,
                units=self._units,
                other_camera=self._other_camera if now - self._other_camera_ns < 5_000_000_000 else None,
                phone_ip=self._phone_ip,
                link=self._link if now - self._link_ns < 5_000_000_000 else None,
                link_roles=self._link_roles if now - self._link_roles_ns < 5_000_000_000 else None,
                link_roles_count=self._link_roles_count,
            )

    # --- socket thread ---

    def _run(self) -> None:
        sock = self._sock
        while not self._stop.is_set():
            try:
                data, sender = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except ConnectionResetError:
                continue  # Windows reports an earlier ICMP error on a UDP socket; nothing to do
            except OSError as e:
                if not self._stop.is_set():
                    self._error = "Socket error: %s" % (e.strerror or e)
                return
            self._handle(data, sender[0], self._clock_ns())

    def _handle(self, data: bytes, sender_ip: str, arrival_ns: int) -> None:
        msg = osc.parse(data)
        if msg is None:
            self._bad += 1
            return
        camera_filter = self._camera_id
        if isinstance(msg, osc.Pose):
            self.legacy_ignored += 1  # retired wire format: never drive a camera from it
            return
        if isinstance(msg, (osc.Pose, osc.RefPose)):
            if 0 <= camera_filter != msg.camera_id:
                self._other_camera, self._other_camera_ns = msg.camera_id, arrival_ns  # for the "wrong ID" hint
                return
            with self._lock:
                if isinstance(msg, osc.RefPose):
                    identity = (sender_ip, msg.camera_id, msg.session)
                    if identity in self._retired_ref_sessions:
                        return
                    if identity != self._ref_identity:
                        if self._ref_identity is not None:
                            self._retired_ref_sessions.append(self._ref_identity)
                        self._ref_identity, self._ref_seq = identity, None
                        self._timeline.reset()
                    if self._ref_seq is not None:
                        delta = (msg.seq - self._ref_seq) & 0xffffffff
                        if delta == 0 or delta >= 0x80000000:
                            return
                    self._ref_seq = msg.seq
                self._timeline.add(msg, arrival_ns)
                self._arrivals.append(arrival_ns)
                self._last_pose_ns = arrival_ns
                self._phone_ip = sender_ip
                self._poses_total += 1
        elif isinstance(msg, osc.Command):
            if 0 <= camera_filter != msg.camera_id:
                return
            # The app sends each press three times with the same seq; act on the first, forget after 5 s.
            key = (sender_ip, msg.camera_id, msg.seq)
            horizon = arrival_ns - 5_000_000_000
            self._command_seen = {k: t for k, t in self._command_seen.items() if t >= horizon}
            if key not in self._command_seen:
                self._command_seen[key] = arrival_ns
                self._commands.put(msg)
        elif isinstance(msg, osc.LinkStatus):
            self._link, self._link_ns = msg, arrival_ns
        elif isinstance(msg, osc.LinkRoles):
            self._link_roles, self._link_roles_ns = msg, arrival_ns
            self._link_roles_count += 1
        elif isinstance(msg, osc.Units):
            self._units = msg  # about once a second; it has no camera id, so no camera filter
        elif isinstance(msg, osc.Lens):
            if 0 <= camera_filter != msg.camera_id:
                return
            self._lens = msg
