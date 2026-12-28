# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""The marker link, as a sender writes it: OSC messages that define markers and give their positions to the phone.

Pure Python (no bpy), so it is tested on its own and can be used outside Blender too. The messages, as the phone reads them:

* ``/livetracker/marker/def``  ``,ssiifffii``: ``key name shape color width depth height anchor flags``
* ``/livetracker/marker/list`` ``,i`` then ``s`` for each key: the keys, in the order positions count them
* ``/livetracker/markers``     ``,hii`` then ``iffff`` for each marker: ``sceneTimeUs seq count`` and ``index x y z yawDeg``
* ``/livetracker/marker/bye``  no arguments
* ``/livetracker/marker/roles`` ``,isssii``: ``rev focus aim ref refFollow lookAt``

The phone answers on the pose stream with ``/livetracker/link`` (``,iii``) and, while its Live scene shows, ``/livetracker/link/roles``
(``,isssiii``: ``rev focus aim ref refFollow lookAt overridden``).

Positions are in the stream frame, in the units of ``/livetracker/pose``. One message per datagram.
"""
import struct
from typing import Iterable, Sequence

MAX_MARKERS = 16
MAX_KEY_LENGTH = 32

SHAPES = {"POINT": 0, "BOX": 1, "SPHERE": 2, "CAPSULE": 3}
ANCHORS = {"BASE": 0, "CENTRE": 1, "TOP": 2}
FLAG_VISIBLE = 1


def _string(text: str) -> bytes:
    data = text.encode("utf-8") + b"\x00"
    return data + b"\x00" * (-len(data) % 4)


def _message(address: str, tags: str, payload: bytes) -> bytes:
    return _string(address) + _string("," + tags) + payload


def encode_def(
    key: str, name: str, shape: int, color: int, width: float, depth: float, height: float,
    anchor: int = ANCHORS["CENTRE"], visible: bool = True,
) -> bytes:
    """The definition of one marker. ``key`` identifies it (a Blender object name, at most 32 characters)."""
    if not key or len(key) > MAX_KEY_LENGTH:
        raise ValueError("a marker key is 1 to %d characters" % MAX_KEY_LENGTH)
    payload = _string(key) + _string(name) + struct.pack(
        ">iifffii", shape, color, width, depth, height, anchor, FLAG_VISIBLE if visible else 0,
    )
    return _message("/livetracker/marker/def", "ssiifffii", payload)


def encode_keys(keys: Sequence[str]) -> bytes:
    """The list of keys, in the order the positions message counts them."""
    if len(keys) > MAX_MARKERS:
        raise ValueError("at most %d markers" % MAX_MARKERS)
    payload = struct.pack(">i", len(keys)) + b"".join(_string(k) for k in keys)
    return _message("/livetracker/marker/list", "i" + "s" * len(keys), payload)


def encode_positions(scene_time_us: int, seq: int, items: Iterable[Sequence[float]]) -> bytes:
    """Positions at ``scene_time_us``. Each item is ``(index, x, y, z, yaw_degrees)``; ``seq`` counts up by one per message."""
    items = list(items)
    if len(items) > MAX_MARKERS:
        raise ValueError("at most %d markers" % MAX_MARKERS)
    payload = struct.pack(">qii", scene_time_us, _wrap_int32(seq), len(items))
    for index, x, y, z, yaw in items:
        payload += struct.pack(">iffff", int(index), x, y, z, yaw)
    return _message("/livetracker/markers", "hii" + "iffff" * len(items), payload)


def encode_bye() -> bytes:
    return _message("/livetracker/marker/bye", "", b"")


REF_FOLLOW = {"POSITION": 0, "HEADING": 1}


def encode_roles(rev: int, focus: str = "", aim: str = "", ref: str = "", ref_follow: int = REF_FOLLOW["POSITION"], look_at: int = -1) -> bytes:
    """The roles of the markers: the keys for Focus, Aim and Ref ("" for none), what the Ref passes on, and the look-at strength
    (0 to 100, or -1 to leave it to the phone). ``rev`` goes up by one whenever the sender changes a role; resending the same roles
    with a new ``rev`` makes the phone take them back from the operator."""
    for key in (focus, aim, ref):
        if len(key) > MAX_KEY_LENGTH:
            raise ValueError("a marker key is at most %d characters" % MAX_KEY_LENGTH)
    if ref_follow not in REF_FOLLOW.values() or not -1 <= look_at <= 100:
        raise ValueError("ref_follow is 0 or 1, look_at -1 to 100")
    payload = struct.pack(">i", _wrap_int32(rev)) + _string(focus) + _string(aim) + _string(ref) + struct.pack(">ii", ref_follow, look_at)
    return _message("/livetracker/marker/roles", "isssii", payload)


CAP_OWN_HEIGHT = 1  # the receiver can place a camera whose height is the phone's own (the app's Ref height Smooth and Ground)


def encode_caps(bits: int = CAP_OWN_HEIGHT) -> bytes:
    """What this receiver can do. To a sender that does not say so the phone sends the finished world pose instead."""
    return _message("/livetracker/marker/caps", "i", struct.pack(">i", bits))


def _wrap_int32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - (1 << 32) if value >= (1 << 31) else value


# ---------------------------------------------------------------- reading (the phone's reply, and the tests)

def decode(data: bytes):
    """One OSC message as ``(address, [arguments])``, or None when it is not valid. Understands ``i f s h d``."""
    try:
        address, at = _read_string(data, 0)
        if at >= len(data):
            return address, []
        tags, at = _read_string(data, at)
        if not tags.startswith(","):
            return None
        args = []
        for tag in tags[1:]:
            if tag == "i":
                args.append(struct.unpack_from(">i", data, at)[0])
                at += 4
            elif tag == "f":
                args.append(struct.unpack_from(">f", data, at)[0])
                at += 4
            elif tag == "h":
                args.append(struct.unpack_from(">q", data, at)[0])
                at += 8
            elif tag == "d":
                args.append(struct.unpack_from(">d", data, at)[0])
                at += 8
            elif tag == "s":
                text, at = _read_string(data, at)
                args.append(text)
            else:
                return None
        return address, args
    except (struct.error, ValueError):
        return None


def _read_string(data: bytes, at: int):
    end = data.index(b"\x00", at)
    text = data[at:end].decode("utf-8")
    return text, at + ((end - at) // 4 + 1) * 4
