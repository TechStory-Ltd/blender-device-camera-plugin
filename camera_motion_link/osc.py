# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""Decoder for the LiveTracker OSC stream plus matching encoders for tests and tools.

Pure Python, no bpy. `parse()` never raises: anything that is not a well-formed, known message comes back as
None, so a receive loop can feed it whatever arrives on the socket.

Wire layout, all big-endian, one OSC message per datagram, no bundles:

    /livetracker/pose  ,iffffffiiih  84 bytes   camera id, pan tilt roll (deg), x y z, zoom focus iris, capture ns
    /livetracker/lens  ,iiiiffffffff 84 bytes   camera id, calibration flags + physical ranges, sensor size
    /livetracker/diag  ,ih           36 bytes   sequence, phone wall clock ms
    /livetracker/cmd   ,iis          36+string  camera id, press seq, command text
    /livetracker/link  ,iii          32 bytes   marker link state, marker count, newest seq
    /livetracker/link/roles ,isssiii            rev, focus aim ref keys, ref follow, look-at, overridden bits
    /livetracker/units ,sf           32 bytes   the unit of the stream's positions ("m"), the phone's Space scale (a gain)
    /livetracker/pose/ref ,iiiihiiis + 12 f + iii   reference-local pose: version,
                                                    camera id, stream session, sequence, capture ns, mode, reference generation,
                                                    follow, reference key, local x y z pan tilt roll, world x y z pan tilt roll,
                                                    zoom focus iris
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from typing import Optional, Union

POSE_ADDRESS = "/livetracker/pose"
LENS_ADDRESS = "/livetracker/lens"
DIAG_ADDRESS = "/livetracker/diag"
CMD_ADDRESS = "/livetracker/cmd"
LINK_ADDRESS = "/livetracker/link"
LINK_ROLES_ADDRESS = "/livetracker/link/roles"
UNITS_ADDRESS = "/livetracker/units"
REF_POSE_ADDRESS = "/livetracker/pose/ref"
TIME_PING_ADDRESS = "/livetracker/time/ping"
TIME_PONG_ADDRESS = "/livetracker/time/pong"
TIME_ACK_ADDRESS = "/livetracker/time/ack"
_READ_ADDRESSES = frozenset((
    POSE_ADDRESS, LENS_ADDRESS, DIAG_ADDRESS, CMD_ADDRESS, LINK_ADDRESS, LINK_ROLES_ADDRESS, UNITS_ADDRESS, REF_POSE_ADDRESS,
    TIME_PING_ADDRESS, TIME_ACK_ADDRESS,
))

POSE_TAGS = ",iffffffiiih"
LENS_TAGS = ",iiiiffffffff"
DIAG_TAGS = ",ih"
CMD_TAGS = ",iis"
LINK_TAGS = ",iii"
LINK_ROLES_TAGS = ",isssiii"
UNITS_TAGS = ",sf"
REF_POSE_TAGS = ",iiiihiiis" + "f" * 12 + "iii"
REF_POSE_VERSION = 1
TIME_PING_TAGS = ",iih"
TIME_PONG_TAGS = ",iihhhi"
TIME_ACK_TAGS = ",iihhhh"
TIME_VERSION = 1
MODE_WORLD, MODE_REF_LOCAL = 0, 1
# the bits of a reference-local camera's follow: the Ref's heading is passed on; its height is not (the local height counts from the
# stream's own zero: the phone has smoothed it or holds it level)
FOLLOW_HEADING, FOLLOW_OWN_HEIGHT = 1, 2
MAX_REF_KEY_BYTES = 96  # 32 UTF-16 code units, matching the phone marker-key limit

POSE_SIZE = 84
CMD_MAX_BYTES = 64
MAX_UNIT_BYTES = 7  # a unit name the decoder keeps: "m", "cm", "mm"

# Metres in one unit of the stream's positions. /livetracker/pose/ref version 1 is defined as metres, so that is what the stream is until it
# names a unit; the unit it names is one of these, anything else is not known (the receiver keeps metres).
DEFAULT_STREAM_UNIT_M = 1.0
_UNIT_METRES = {"m": 1.0, "cm": 0.01, "mm": 0.001}


def metres_per_unit(unit: str) -> Optional[float]:
    """Metres in one `unit` of the stream ("m" 1, "cm" 0.01, "mm" 0.001), None for a unit that is not known."""
    return _UNIT_METRES.get(unit)


def describe_units(units: Optional["Units"]) -> str:
    """The unit of the stream as the panel words it: "m (assumed)" before the stream names one, "m" or "cm" once it has, with the phone's
    own Space scale when it is not 1 ("m, phone x10"), or "unknown 'x', m assumed" for a unit this does not know."""
    if units is None:
        return "m (assumed)"
    gain = ", phone x%g" % units.space_scale if abs(units.space_scale - 1.0) > 1e-3 else ""
    if metres_per_unit(units.unit) is None:
        return "unknown '%s', m assumed%s" % (units.unit, gain)
    return units.unit + gain


@dataclass(frozen=True)
class Pose:
    camera_id: int
    pan: float
    tilt: float
    roll: float
    x: float
    y: float
    z: float
    zoom: int
    focus: int
    iris: int
    capture_ns: int  # phone's elapsedRealtimeNanos; only differences between two of them mean anything


@dataclass(frozen=True)
class Lens:
    camera_id: int
    zoom_calibrated: bool
    focus_calibrated: bool
    iris_calibrated: bool
    zoom_min: float  # mm
    zoom_max: float
    focus_min: float  # m
    focus_max: float
    iris_min: float  # f-number
    iris_max: float
    sensor_width_mm: float  # the filmback the app is using (its 3D-view sensor setting)
    sensor_height_mm: float


@dataclass(frozen=True)
class Diag:
    sequence: int
    send_unix_ms: int


@dataclass(frozen=True)
class Command:
    camera_id: int
    seq: int
    command: str


@dataclass(frozen=True)
class LinkStatus:
    """What the phone says about the marker link: 0 off, 1 listening, 2 linked; how many markers it holds; the newest seq."""
    state: int
    markers: int
    last_seq: int


@dataclass(frozen=True)
class LinkRoles:
    """The roles in force on the phone's live scene: the sender rev it follows, the marker keys
    ("" for none), the Ref's follow (0 position, 1 + heading), the look-at, and the slots the operator set (bits 0 focus, 1 aim,
    2 ref, 3 follow, 4 look-at)."""
    rev: int
    focus: str
    aim: str
    ref: str
    ref_follow: int
    look_at: int
    overridden: int


@dataclass(frozen=True)
class Units:
    """The unit of every position of the stream (``unit``, "m" for metres: the only one the app sends) and the phone's Space scale, a gain
    that is already in the positions (how many times as far the camera travels as the phone), for display."""
    unit: str
    space_scale: float


@dataclass(frozen=True)
class RefPose:
    """A camera relative to its Ref marker (OSC version 1). ``mode`` says which pose is authoritative: MODE_REF_LOCAL, the ``local``
    values relative to the reference named by ``ref_key`` (``follow`` the FOLLOW_ bits: 1 the heading too, 2 without the height), or MODE_WORLD, the ``world``
    values. The world pose is always there, the fallback for a receiver that cannot resolve the reference. Positions are wire units,
    angles degrees, both in the stream's Default frame; ``generation`` changes whenever the reference identity changes, and
    ``session`` is new for every stream, so samples of different ones are never interpolated."""
    camera_id: int
    session: int
    seq: int
    capture_ns: int
    mode: int
    generation: int
    follow: int
    ref_key: str
    local: tuple  # x y z pan tilt roll
    world: tuple  # x y z pan tilt roll
    zoom: int
    focus: int
    iris: int

    def as_world(self) -> "Pose":
        x, y, z, pan, tilt, roll = self.world
        return Pose(self.camera_id, pan, tilt, roll, x, y, z, self.zoom, self.focus, self.iris, self.capture_ns)

    def same_reference(self, other: "RefPose") -> bool:
        """Whether two samples may be interpolated as local poses: one stream, one reference, one generation, both local."""
        return (
            self.session == other.session and self.generation == other.generation and self.follow == other.follow
            and self.ref_key == other.ref_key and self.mode == other.mode == MODE_REF_LOCAL
        )


@dataclass(frozen=True)
class TimePing:
    """`/livetracker/time/ping`: answer it with a pong to where it came from. ``t1`` is on the phone's
    capture clock."""
    seq: int
    t1: int


@dataclass(frozen=True)
class TimeAck:
    """`/livetracker/time/ack`: the four times of one exchange. t1 and t4 on the phone's capture clock, t2 and t3 on this receiver's."""
    seq: int
    t1: int
    t2: int
    t3: int
    t4: int


Message = Union[Pose, Lens, Diag, Command, LinkStatus, LinkRoles, Units, RefPose, TimePing, TimeAck]


def _read_string(buf: bytes, off: int) -> Optional[tuple[bytes, int]]:
    """An OSC string at `off`: bytes up to the first NUL, and the offset of the next 4-byte boundary.
    None if there is no NUL, or the padding runs past the end of the datagram."""
    end = buf.find(b"\0", off)
    if end < 0:
        return None
    nxt = (end + 4) & ~3
    if nxt > len(buf):
        return None
    return buf[off:end], nxt


def parse(data: bytes) -> Optional[Message]:
    """Decode one datagram. None for unknown addresses, wrong type tags, truncated or malformed packets,
    and poses with non-finite numbers."""
    try:
        return _parse(bytes(data))
    except (struct.error, UnicodeDecodeError, ValueError):
        return None


def is_unread_app_message(data: bytes) -> bool:
    """True for a message of the app that this add-on has no use for (`/livetracker/status`, `/livetracker/imu`, one a newer app adds).
    Nothing is wrong with it. An address that ``parse`` reads and rejected is a bad datagram, so that is False."""
    got = _read_string(data, 0)
    return got is not None and got[0].startswith(b"/livetracker/") and got[0].decode("ascii", "replace") not in _READ_ADDRESSES


def _valid_marker_key(raw: bytes) -> bool:
    # A key is an identity: accept the complete marker key, never a shortened alias.
    return len(raw) <= MAX_REF_KEY_BYTES and len(raw.decode("utf-8").encode("utf-16-le")) <= 64


def _parse(buf: bytes) -> Optional[Message]:
    head = _read_string(buf, 0)
    if head is None:
        return None
    address, off = head
    tags_s = _read_string(buf, off)
    if tags_s is None:
        return None
    tags, off = tags_s

    if address == POSE_ADDRESS.encode() and tags == POSE_TAGS.encode():
        if len(buf) - off < 48:
            return None
        v = struct.unpack_from(">iffffffiiiq", buf, off)
        if not all(math.isfinite(f) for f in v[1:7]):
            return None
        return Pose(*v)

    if address == CMD_ADDRESS.encode() and tags == CMD_TAGS.encode():
        if len(buf) - off < 8:
            return None
        camera_id, seq = struct.unpack_from(">ii", buf, off)
        text = _read_string(buf, off + 8)
        if text is None:
            return None
        raw = text[0]
        if not raw or len(raw) > CMD_MAX_BYTES:
            return None
        return Command(camera_id, seq, raw.decode("utf-8"))

    if address == LENS_ADDRESS.encode() and tags == LENS_TAGS.encode():
        if len(buf) - off < 48:
            return None
        cam, z, f, i, *floats = struct.unpack_from(">iiiiffffffff", buf, off)
        if not all(math.isfinite(r) for r in floats):
            return None
        return Lens(cam, z != 0, f != 0, i != 0, *floats)

    if address == LINK_ADDRESS.encode() and tags == LINK_TAGS.encode():
        if len(buf) - off < 12:
            return None
        return LinkStatus(*struct.unpack_from(">iii", buf, off))

    if address == LINK_ROLES_ADDRESS.encode() and tags == LINK_ROLES_TAGS.encode():
        if len(buf) - off < 4:
            return None
        (rev,) = struct.unpack_from(">i", buf, off)
        off += 4
        keys = []
        for _ in range(3):
            got = _read_string(buf, off)
            if got is None or not _valid_marker_key(got[0]):
                return None
            keys.append(got[0].decode("utf-8"))
            off = got[1]
        if len(buf) - off < 12:
            return None
        follow, look_at, overridden = struct.unpack_from(">iii", buf, off)
        return LinkRoles(rev, keys[0], keys[1], keys[2], follow, look_at, overridden)

    if address == UNITS_ADDRESS.encode() and tags == UNITS_TAGS.encode():
        got = _read_string(buf, off)
        if got is None or not got[0] or len(got[0]) > MAX_UNIT_BYTES or len(buf) - got[1] < 4:
            return None
        (gain,) = struct.unpack_from(">f", buf, got[1])
        if not math.isfinite(gain):
            return None
        return Units(got[0].decode("ascii"), gain)

    if address == REF_POSE_ADDRESS.encode() and tags == REF_POSE_TAGS.encode():
        if len(buf) - off < 36:
            return None
        version, camera_id, session, seq, capture_ns, mode, generation, follow = struct.unpack_from(">iiiiqiii", buf, off)
        off += 36  # four ints, the int64 and three ints
        key = _read_string(buf, off)
        if key is None or not _valid_marker_key(key[0]):
            return None
        off = key[1]
        if len(buf) - off < 12 * 4 + 3 * 4:
            return None
        floats = struct.unpack_from(">" + "f" * 12, buf, off)
        zoom, focus, iris = struct.unpack_from(">iii", buf, off + 48)
        if version != REF_POSE_VERSION or mode not in (MODE_WORLD, MODE_REF_LOCAL) or not 0 <= follow <= FOLLOW_HEADING | FOLLOW_OWN_HEIGHT:
            return None
        if not all(math.isfinite(f) for f in floats):
            return None
        return RefPose(camera_id, session, seq, capture_ns, mode, generation, follow, key[0].decode("utf-8"),
                       tuple(floats[:6]), tuple(floats[6:]), zoom, focus, iris)

    if address == TIME_PING_ADDRESS.encode() and tags == TIME_PING_TAGS.encode():
        if len(buf) - off < 16:
            return None
        version, seq, t1 = struct.unpack_from(">iiq", buf, off)
        return TimePing(seq, t1) if version == TIME_VERSION else None

    if address == TIME_ACK_ADDRESS.encode() and tags == TIME_ACK_TAGS.encode():
        if len(buf) - off < 40:
            return None
        version, seq, t1, t2, t3, t4 = struct.unpack_from(">iiqqqq", buf, off)
        return TimeAck(seq, t1, t2, t3, t4) if version == TIME_VERSION else None

    if address == DIAG_ADDRESS.encode() and tags == DIAG_TAGS.encode():
        if len(buf) - off < 12:
            return None
        sequence, send_ms = struct.unpack_from(">iq", buf, off)
        return Diag(sequence, send_ms)

    return None


# --- encoders: for tests and tools that stand in for the phone; the add-on itself only decodes ---


def _ostr(text: bytes) -> bytes:
    padded = ((len(text) + 1 + 3) // 4) * 4
    return text + b"\0" * (padded - len(text))


def encode_pose(
    camera_id: int, pan: float, tilt: float, roll: float, x: float, y: float, z: float,
    zoom: int, focus: int, iris: int, capture_ns: int,
) -> bytes:
    return (
        _ostr(POSE_ADDRESS.encode()) + _ostr(POSE_TAGS.encode())
        + struct.pack(">iffffffiiiq", camera_id, pan, tilt, roll, x, y, z, zoom, focus, iris, capture_ns)
    )


def encode_lens(
    camera_id: int,
    zoom_calibrated: bool, focus_calibrated: bool, iris_calibrated: bool,
    zoom_min: float, zoom_max: float, focus_min: float, focus_max: float, iris_min: float, iris_max: float,
    sensor_width_mm: float, sensor_height_mm: float,
) -> bytes:
    return (
        _ostr(LENS_ADDRESS.encode()) + _ostr(LENS_TAGS.encode())
        + struct.pack(
            ">iiiiffffffff", camera_id, int(zoom_calibrated), int(focus_calibrated), int(iris_calibrated),
            zoom_min, zoom_max, focus_min, focus_max, iris_min, iris_max, sensor_width_mm, sensor_height_mm,
        )
    )


def encode_time_pong(seq: int, t1: int, t2: int, t3: int, latency_us: int) -> bytes:
    """The answer to a ping (the add-on sends this one): the ping's seq and t1, this receiver's receive and reply times, and the latency it
    measures in microseconds (-1 while it has none)."""
    latency_us = max(-1, min(int(latency_us), 0x7FFFFFFF))
    return (
        _ostr(TIME_PONG_ADDRESS.encode()) + _ostr(TIME_PONG_TAGS.encode())
        + struct.pack(">iiqqqi", TIME_VERSION, seq, t1, t2, t3, latency_us)
    )


def encode_time_ping(seq: int, t1: int) -> bytes:
    return _ostr(TIME_PING_ADDRESS.encode()) + _ostr(TIME_PING_TAGS.encode()) + struct.pack(">iiq", TIME_VERSION, seq, t1)


def encode_time_ack(seq: int, t1: int, t2: int, t3: int, t4: int) -> bytes:
    return _ostr(TIME_ACK_ADDRESS.encode()) + _ostr(TIME_ACK_TAGS.encode()) + struct.pack(">iiqqqq", TIME_VERSION, seq, t1, t2, t3, t4)


def encode_diag(sequence: int, send_unix_ms: int) -> bytes:
    return _ostr(DIAG_ADDRESS.encode()) + _ostr(DIAG_TAGS.encode()) + struct.pack(">iq", sequence, send_unix_ms)


def encode_link(state: int, markers: int, last_seq: int) -> bytes:
    return _ostr(LINK_ADDRESS.encode()) + _ostr(LINK_TAGS.encode()) + struct.pack(">iii", state, markers, last_seq)


def encode_units(unit: str, space_scale: float) -> bytes:
    return _ostr(UNITS_ADDRESS.encode()) + _ostr(UNITS_TAGS.encode()) + _ostr(unit.encode("ascii")) + struct.pack(">f", space_scale)


def encode_link_roles(rev: int, focus: str, aim: str, ref: str, ref_follow: int, look_at: int, overridden: int) -> bytes:
    return (
        _ostr(LINK_ROLES_ADDRESS.encode()) + _ostr(LINK_ROLES_TAGS.encode()) + struct.pack(">i", rev)
        + b"".join(_ostr(k.encode("utf-8")) for k in (focus, aim, ref)) + struct.pack(">iii", ref_follow, look_at, overridden)
    )


def encode_ref_pose(
    camera_id: int, session: int, seq: int, capture_ns: int, mode: int, generation: int, follow: int, ref_key: str,
    local: tuple, world: tuple, zoom: int = 0, focus: int = 0, iris: int = 0, version: int = REF_POSE_VERSION,
) -> bytes:
    return (
        _ostr(REF_POSE_ADDRESS.encode()) + _ostr(REF_POSE_TAGS.encode())
        + struct.pack(">iiiiqiii", version, camera_id, session, seq, capture_ns, mode, generation, follow)
        + _ostr(ref_key.encode("utf-8")) + struct.pack(">" + "f" * 12, *local, *world) + struct.pack(">iii", zoom, focus, iris)
    )


def encode_cmd(camera_id: int, seq: int, command: str) -> bytes:
    return (
        _ostr(CMD_ADDRESS.encode()) + _ostr(CMD_TAGS.encode())
        + struct.pack(">ii", camera_id, seq) + _ostr(command.encode("utf-8"))
    )


_camera_sequence = 0


def encode_camera_pose(camera_id, pan, tilt, roll, x, y, z, zoom=0, focus=0, iris=0, capture_ns=0):
    """Current camera message, WORLD mode. Test/live senders share the same envelope as local cameras."""
    global _camera_sequence
    _camera_sequence = (_camera_sequence + 1) & 0x7fffffff
    return encode_ref_pose(camera_id, 1, _camera_sequence, capture_ns, MODE_WORLD, 0, 0, "",
                           (0.,) * 6, (x, y, z, pan, tilt, roll), zoom, focus, iris)
