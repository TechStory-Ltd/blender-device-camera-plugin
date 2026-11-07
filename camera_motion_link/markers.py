# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""The marker link, Blender side: objects and collections marked as Tracker markers are measured and sent to the phone.

`runtime.tick()` calls `step()`; everything here runs on Blender's main thread, which is the only one allowed to read
object data. The maths (shapes from bounds, the stream frame, what to send when) is in the pure `markersend`, and the bytes
are `markerlink`. The phone's address is the one its poses arrive from, so the link needs the receiver running.
"""
import socket
import time
import traceback

import bpy
from mathutils import Vector

from . import markerlink as ml
from . import markersend as ms
from . import mathutil
from . import receiver
from . import rolesync

COLLECTION_NAME = "Tracker Markers"  # every object in it is a marker, with the settings it has
IP_RECHECK_SECONDS = 1.0
BYE_REPEATS = 2  # UDP is lossy and goodbye is sent once

# Object types that have geometry and so bounds worth taking; an Empty, a light or a camera has only an origin.
GEOMETRY_TYPES = frozenset({
    "MESH", "CURVE", "SURFACE", "FONT", "META", "VOLUME", "POINTCLOUD", "CURVES", "GPENCIL", "GREASEPENCIL", "LATTICE",
})

_sender = None  # a markersend.MarkerSender while the link is on
_sock = None
_dest = None  # (phone address, port)
_ip_checked = 0.0
_started_at = 0.0
_fixed = {}  # key -> (what it was measured for, markersend.Shape3D): sizes measured once, kept on the object
_message = ""  # an error or notice for the panel
_count = 0  # markers sent in the last step
_send_errors = 0
_roles = None  # a rolesync.RoleSync while the link is on
_reports_seen = 0  # the receiver's role report count last taken in
_report = None  # the phone's latest rolesync.Report, for the panel

ROLE_OF_SLOT = {rolesync.FOCUS: "FOCUS", rolesync.AIM: "AIM", rolesync.REF: "REF"}


def roles_of(st):
    """The roles on a marker's settings, as a set: its Roles, plus the one role a file from before role sets may still carry."""
    found = set(st.roles)
    legacy = getattr(st, "role", "NONE")
    if legacy != "NONE":
        found.add(legacy)
    return found


def set_roles(st, roles):
    """Writes a marker's roles (a set), dropping any old single role so it cannot come back."""
    if getattr(st, "role", "NONE") != "NONE":
        st.role = "NONE"
    st.roles = set(roles)


def migrate_roles(scene):
    """Moves the single role that files from before role sets kept into Roles. Returns how many markers it moved."""
    moved = 0
    for _name, _kind, _item, st in sources(scene):
        legacy = getattr(st, "role", "NONE")
        if legacy != "NONE":
            set_roles(st, set(st.roles) | {legacy})
            moved += 1
    return moved


def migrate_all():
    """`migrate_roles` for every scene in the file (what loading a file does)."""
    return sum(migrate_roles(scene) for scene in bpy.data.scenes)


def is_linked():
    return _sender is not None


def message():
    return _message


def marker_count():
    return _count


def seconds_linked():
    return time.perf_counter() - _started_at if _sender is not None else 0.0


def destination():
    return _dest


# ------------------------------------------------------------------------------------------------ what is marked

def sources(scene):
    """The markers in `scene` as (name, kind, datablock, settings), by name: objects marked as markers or in the
    `Tracker Markers` collection, bones picked on an armature (kind "BONE", the datablock is (armature object, bone item)),
    and collections marked as markers (one marker round everything in them)."""
    extra = bpy.data.collections.get(COLLECTION_NAME)
    in_extra = {o.name for o in extra.all_objects} if extra is not None else set()
    found = []
    for obj in scene.objects:
        st = obj.tracker_marker
        if st.enabled or obj.name in in_extra:
            found.append((obj.name, "OBJECT", obj, st))
        if obj.type == "ARMATURE":
            for item in obj.tracker_bones:
                if item.bone:
                    found.append((ms.bone_key(obj.name, item.bone), "BONE", (obj, item), item))
    for col in scene.collection.children_recursive:
        if col.tracker_marker.enabled and col.name != COLLECTION_NAME:
            found.append((col.name, "COLLECTION", col, col.tracker_marker))
    found.sort(key=lambda f: f[0].lower())
    return found


def reference_state(scene, s, transform, scale):
    """The Ref marker as Blender evaluates it right now, in the stream frame and wire units (``receiver.RefState``), for a reference-local
    camera: the same place and heading the marker link would send, taken from the
    scene this tick. None when there is no Ref marker or it is not one this supports: an object marker that is a point or has its
    anchor at the base (the first version takes the middle of the base as the reference, so a CENTRE or TOP anchor sends the world pose; the
    marker's height is metres and so is the wire, so this is a scope decision and not a units problem). `scale` is
    the Blender units per wire unit the camera uses (``runtime._scale``)."""
    for key, _name, kind, item, st in keyed_sources(scene):
        if "REF" not in roles_of(st):
            continue
        if kind != "OBJECT" or (st.shape != "POINT" and getattr(st, "anchor", "CENTRE") != "BASE"):
            return None
        geo = _object_geometry(key, item, st, scene, bpy.context.evaluated_depsgraph_get())
        if geo is None:
            return None
        framing = ms.Framing(scale, (s.flip_x, s.flip_y, s.flip_z), transform)
        return receiver.RefState(key, tuple(framing.point((geo.x, geo.y, geo.z))), framing.yaw(geo.yaw), ml.REF_FOLLOW[s.ref_follow])
    return None


def keyed_sources(scene):
    """The markers that are sent, as (key, name, kind, datablock, settings): the keys are the ones the phone knows them by."""
    srcs = sources(scene)[: ml.MAX_MARKERS]
    keys = ms.unique_keys([name for name, _k, _d, _s in srcs])
    return [(key,) + src for key, src in zip(keys, srcs)]


def current_roles(scene):
    """Blender's roles: the keys of the markers whose Roles hold Focus, Aim and Ref, the Ref follow and the look-at."""
    s = scene.tracker_link
    keys = {"FOCUS": "", "AIM": "", "REF": ""}
    for key, _name, _kind, _item, st in keyed_sources(scene):
        for role in roles_of(st):
            if role in keys and not keys[role]:
                keys[role] = key
    return rolesync.Roles(
        focus=keys["FOCUS"], aim=keys["AIM"], ref=keys["REF"],
        ref_follow=ml.REF_FOLLOW[s.ref_follow], look_at=s.look_at if s.set_look_at else -1,
    )


def apply_roles(scene, changes):
    """Writes roles that came from the phone into Blender's markers and settings (what "Mirror the phone" does).

    A marker holds any set of roles, as the phone's does, so every slot is mirrored as it is: the marker the
    slot names gets the role, and no other marker keeps it."""
    s = scene.tracker_link
    found = keyed_sources(scene)
    for slot, value in changes.items():
        if slot in ROLE_OF_SLOT:
            role = ROLE_OF_SLOT[slot]
            if value and all(key != value for key, *_rest in found):
                continue  # a marker this scene does not have
            for key, _name, _kind, _item, st in found:
                have = roles_of(st)
                want = (have | {role}) if (value and key == value) else (have - {role})
                if want != have:
                    set_roles(st, want)
        elif slot == rolesync.FOLLOW:
            s.ref_follow = "HEADING" if value == ml.REF_FOLLOW["HEADING"] else "POSITION"
        elif slot == rolesync.LOOK_AT and isinstance(value, int) and value >= 0:
            s.look_at = value


def send_roles_again():
    """"Send roles to phone": the phone gives every role back to Blender's."""
    if _roles is not None:
        _roles.send_again()


def phone_roles():
    """(the phone's latest report or None, the slots where it has something other than Blender) for the panel."""
    if _roles is None or _report is None:
        return None, {}
    return _report, _roles.differs(_report)


def local_bounds(ev):
    """The evaluated object's bounds in its own axes as (low, high), or zeros for an object with no geometry."""
    if ev.type in GEOMETRY_TYPES:
        box = ev.bound_box
        lo = tuple(min(v[i] for v in box) for i in range(3))
        hi = tuple(max(v[i] for v in box) for i in range(3))
        return lo, hi
    return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)


def _collection_points(col, depsgraph):
    """World positions round everything in a collection: the corners of each object's bounds, or its origin."""
    points = []
    for obj in col.all_objects:
        ev = obj.evaluated_get(depsgraph)
        m = ev.matrix_world
        if ev.type in GEOMETRY_TYPES:
            points.extend(tuple(m @ Vector(c)) for c in ev.bound_box)
        else:
            points.append(tuple(m.translation))
    return points


def _object_points(obj, depsgraph):
    """World positions round a mesh (or any object with geometry): the corners of its evaluated bounds."""
    ev = obj.evaluated_get(depsgraph)
    m = ev.matrix_world
    return [tuple(m @ Vector(c)) for c in ev.bound_box]


def _armature_points(arm, scene, depsgraph):
    """World positions round a character: the bounds of the meshes on the skeleton (its children, and the objects with an
    Armature modifier pointing at it); the bones themselves when there are none."""
    meshes = {o.name: o for o in arm.children_recursive if o.type in GEOMETRY_TYPES}
    for o in scene.objects:
        if o.type in GEOMETRY_TYPES and any(m.type == "ARMATURE" and m.object == arm for m in o.modifiers):
            meshes[o.name] = o
    points = []
    for o in meshes.values():
        points.extend(_object_points(o, depsgraph))
    if points:
        return points
    ev = arm.evaluated_get(depsgraph)
    m = ev.matrix_world
    for pb in ev.pose.bones:
        points.append(tuple(m @ pb.head))
        points.append(tuple(m @ pb.tail))
    return points


def _signature(st):
    return (st.shape, st.bounds, st.size_source, tuple(st.size))


def _shape_of(key, st, ev, unit):
    """The measured shape of an object marker: measured again every step when it follows the animation, otherwise
    once (when the link starts, or on Update sizes) and kept rigidly on the object."""
    sig = _signature(st)
    if not st.live_size:
        kept = _fixed.get(key)
        if kept is not None and kept[0] == sig:
            return kept[1]
    loc, rot, scale = ev.matrix_world.decompose()
    lo, hi = local_bounds(ev)
    dims = tuple(v / unit for v in st.size) if st.size_source == "TYPED" else None
    shape3d = ms.measure(st.shape, st.bounds, lo, hi, tuple(rot), tuple(scale), dims)
    if not st.live_size:
        _fixed[key] = (sig, shape3d)
    return shape3d


def scene_unit_scale(scene):
    """Metres in one Blender unit for this scene (``mathutil.metres_per_blender_unit``): its Unit Scale, or 1 with Unit System None. The one
    place the add-on reads the scene's units, so the camera, the markers, the sizes and the lens all agree."""
    units = scene.unit_settings
    return mathutil.metres_per_blender_unit(units.system, units.scale_length)


def _object_geometry(key, item, st, scene, depsgraph):
    """One exported anchor/heading calculation for both marker sending and camera reconstruction."""
    if item.type == "ARMATURE" and st.size_source == "AUTO" and st.shape != "POINT":
        points = _armature_points(item, scene, depsgraph)
        if not points:
            return None
        return ms.place(ms.measure_points(st.shape, points), st.shape, (0.0, 0.0, 0.0), mathutil.IDENTITY)
    ev = item.evaluated_get(depsgraph)
    loc, rot, _scale = ev.matrix_world.decompose()
    shape3d = _shape_of(key, st, ev, scene_unit_scale(scene))
    return ms.place(shape3d, st.shape, tuple(loc), tuple(rot))


def build_states(scene, s, framing, depsgraph):
    """Every marker as the sender needs it this step: definition and place in the stream frame (wire units)."""
    unit = scene_unit_scale(scene)  # metres per Blender unit: sizes go out in metres
    srcs = sources(scene)[: ml.MAX_MARKERS]
    keys = ms.unique_keys([name for name, _k, _d, _s in srcs])
    states = []
    for key, (name, kind, item, st) in zip(keys, srcs):
        anchor = getattr(st, "anchor", "CENTRE")
        if kind == "BONE":
            arm, bone = item
            ev = arm.evaluated_get(depsgraph)
            pb = ev.pose.bones.get(bone.bone)
            if pb is None:
                continue
            m = ev.matrix_world
            at = ms.bone_position(tuple(m @ pb.head), tuple(m @ pb.tail), bone.along)
            if bone.shape == "SPHERE":
                dia = bone.diameter / unit
                geo = ms.place(ms.Shape3D(dia, dia, dia, aligned=False), "SPHERE", at, mathutil.IDENTITY)
            else:
                geo = ms.place(ms.measure("POINT", "AUTO", (0, 0, 0), (0, 0, 0), mathutil.IDENTITY, (1, 1, 1)), "POINT", at, mathutil.IDENTITY)
        elif kind == "OBJECT":
            geo = _object_geometry(key, item, st, scene, depsgraph)
            if geo is None:
                continue
        else:
            points = _collection_points(item, depsgraph)
            if not points:
                continue
            geo = ms.place(ms.measure_points(st.shape, points), st.shape, (0.0, 0.0, 0.0), mathutil.IDENTITY)
        x, y, z = framing.point((geo.x, geo.y, geo.z))
        if kind == "BONE":
            shape_name = bone.shape
        else:
            shape_name = st.shape
        if shape_name == "POINT":
            w = d = h = ms.MIN_POINT_SIZE_M
        else:
            w, d, h = geo.width * unit, geo.depth * unit, geo.height * unit
        states.append(ms.MarkerState(
            key=key, name=name[: ml.MAX_KEY_LENGTH], shape=ml.SHAPES[shape_name], color=int(st.color),
            width=w, depth=d, height=h, anchor=ml.ANCHORS[anchor], x=x, y=y, z=z, yaw=framing.yaw(geo.yaw),
        ))
    return states


def scene_time_us(scene):
    fps = scene.render.fps / scene.render.fps_base
    return int(round((scene.frame_current + scene.frame_subframe) / fps * 1_000_000))


# ------------------------------------------------------------------------------------------------ the link

def link(scene, rx):
    """Start sending markers to the phone the poses come from. Returns an error string, or None."""
    global _sender, _sock, _dest, _message, _started_at, _ip_checked, _count, _send_errors, _roles, _report, _reports_seen
    unlink()
    migrate_roles(scene)  # a file from before role sets: its single roles move into Roles now
    if rx is None or not rx.running:
        return "Start the receiver first: the phone's address is learned from its poses"
    ip = rx.status().phone_ip
    if ip is None:
        return "No signal from the phone yet: the phone's address is learned from its poses"
    port = scene.tracker_link.link_port
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    _sock, _dest, _sender = sock, (ip, port), ms.MarkerSender()
    _roles, _report = rolesync.RoleSync(), None
    _reports_seen = rx.status().link_roles_count  # a report from before this link says nothing about it
    _message, _count, _send_errors = "", 0, 0
    _started_at = _ip_checked = time.perf_counter()
    _fixed.clear()
    return None


def unlink():
    """Stop sending, and tell the phone so its Live scene closes at once."""
    global _sender, _sock, _dest, _count, _roles, _report
    sock, dest, _sender, _sock, _dest, _count = _sock, _dest, None, None, None, 0
    _roles, _report = None, None
    if sock is None:
        return
    for _ in range(BYE_REPEATS):
        try:
            sock.sendto(ms.MarkerSender.bye(), dest)
        except OSError:
            break
    sock.close()


def update_sizes():
    """Measure the markers that keep their size again, the next step."""
    _fixed.clear()


def _send(datagram):
    global _send_errors
    try:
        _sock.sendto(datagram, _dest)
    except OSError:  # nobody listening, a full buffer, a network that went away: the next step tries again
        _send_errors += 1


def step(scene, s, rx, transform):
    """Called from the tick: measure and send what is due. `transform` is where the stream frame stands in Blender's
    world while Zero is active (`runtime.stream_transform()`), else None."""
    global _dest, _ip_checked, _count, _message, _reports_seen, _report
    sender = _sender
    if sender is None or not sender.due():
        return
    try:
        now = time.perf_counter()
        status = rx.status()
        if now - _ip_checked >= IP_RECHECK_SECONDS:
            _ip_checked = now
            if status.phone_ip is not None:
                _dest = (status.phone_ip, s.link_port)
        roles = _roles
        roles.local(current_roles(scene))
        if status.link_roles_count != _reports_seen:
            _reports_seen = status.link_roles_count
            lr = status.link_roles
            rep = rolesync.report_from((lr.rev, lr.focus, lr.aim, lr.ref, lr.ref_follow, lr.look_at, lr.overridden)) if lr else None
            if rep is not None:
                _report = rep
                changes = roles.report(rep, s.mirror_phone)
                if changes:
                    apply_roles(scene, changes)
                    roles.mirrored(changes)
        # the marker positions go the other way through the same factor as the camera: the stream's unit through the scene's Unit Scale
        scale = rx.blender_units_per_wire_unit(scene_unit_scale(scene), s.position_scale)
        framing = ms.Framing(scale, (s.flip_x, s.flip_y, s.flip_z), transform)
        states = build_states(scene, s, framing, bpy.context.evaluated_depsgraph_get())
        _count = len(states)
        for datagram in sender.step(states, scene_time_us(scene), roles.message()):
            _send(datagram)
    except Exception as e:  # never let the tick raise
        traceback.print_exc()
        _message = "The marker link stopped after an error: %r" % (e,)
        unlink()


def phone_line(rx):
    """(icon, text) for the phone's end of the link."""
    st = rx.status() if rx is not None else None
    return ms.phone_status_text(st.link if st is not None else None, seconds_linked())
