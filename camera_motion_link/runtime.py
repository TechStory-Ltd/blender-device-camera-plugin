# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""The running receiver and the main-thread timer that applies it to the camera.

Blender's data may only be touched from the main thread, so the socket thread (receiver.py) just collects poses and
this module's `tick()` - driven by `bpy.app.timers` - renders the timeline and writes the camera. `tick()` is a plain
function so a headless test can call it directly.
"""
import collections
import time
import traceback

import bpy
from bpy.app.handlers import persistent
from mathutils import Quaternion, Vector

from . import animutil, commands, hints, lens, markers, mathutil, netinfo, osc, playback, receiver, recorder

TICK_SECONDS = 1.0 / 120.0
REDRAW_SECONDS = 0.25

# Only write a lens value when it moved this much, so a steady lens does not touch the camera 120 times a second.
FOCAL_EPSILON_MM = 0.01
FOCUS_EPSILON = 0.001
FSTOP_EPSILON = 0.01
SENSOR_EPSILON_MM = 0.001
RECORD_GRACE_SECONDS = 0.5  # playback gets this long to start after Record before its absence ends the take
RECORD_MIN_KEY_DELAY = 0.15  # a frame is keyed this long after the playhead passed it, so samples exist on both sides
LET_GO_SECONDS = 0.5  # with no pose for this long (and the Latency played out) the camera is left alone; the panel says "No signal"
MOTION_PATHS = ("location", "rotation_quaternion")
KEYED_PATHS = MOTION_PATHS + ("lens", "dof.focus_distance", "dof.aperture_fstop")

TakeKey = collections.namedtuple("TakeKey", "frame position rotation focal_mm focus_distance fstop")  # a lens value of None is not keyed

_receiver = None
_scene_name = ""
_zero = None  # (base transform, transform at zero) while Zero is active
_last_command = ""
_last_redraw = 0.0
_message = ""  # an error or notice to show in the panel
_lens_applied = lens.LensTargets()  # what was last written to the camera, for the panel
_recorder = None  # a recorder.Recorder from Record until its last key is written (it keeps going a moment after Stop)
_notice = ""  # a note about the last take, for the panel
_take_keys = []  # the take's TakeKey per frame, written to the camera when it ends
_take_camera = ""  # the name of the camera the take began on
_take_name = ""  # the action name of the take being recorded, "<camera> Take N"
_take_unnamed = []  # name suffixes of the take's datablocks that had no action at Record (their first key makes one)
_take_swaps = []  # (datablock, its action before the take, its slot identifier), to undo a take that keyed nothing
_take_copies = []  # (action set aside, its fake-user flag before), likewise
_started_at = 0.0  # perf_counter seconds when the receiver was started
_render_states = collections.deque(maxlen=240)  # recent timeline results: True where the camera was interpolated
_prev_quat = None  # the last rotation written, so successive quaternions keep one sign (keys then interpolate well)


def is_running():
    return _receiver is not None and _receiver.running


def status():
    return _receiver.status() if _receiver is not None else None


def stream_units(scene):
    """For the panel: the unit of the stream's positions in words (``osc.describe_units``) and the Blender units in one of them, which is
    what the camera and the markers are scaled by. Metres into the scene's Unit Scale until the stream names a unit."""
    s = scene.tracker_link
    if _receiver is not None:
        return osc.describe_units(_receiver.latest_units), _scale(scene, s, _receiver)
    return osc.describe_units(None), mathutil.blender_units_per_wire_unit(osc.DEFAULT_STREAM_UNIT_M, markers.scene_unit_scale(scene), s.position_scale)


def last_command():
    return _last_command


def message():
    return _message


def zero_active():
    return _zero is not None


def notice():
    return _notice


def smooth_fraction():
    """Share of the last ~2 s of ticks in which the camera was truly interpolated between two samples (rather than held
    or extrapolated because the newest sample was too old for the Latency). None until there is data. A low value
    means the Latency is too short for the link."""
    if not _render_states:
        return None
    return sum(_render_states) / len(_render_states)


def recording_info():
    """(is recording, keyframe sets so far, first frame, last frame). True until the last key is written."""
    rec = _recorder
    if rec is None:
        return (False, 0, None, None)
    return (True, rec.keys, rec.first_frame, rec.last_frame)


def recording_phase():
    """"idle", "recording", or "finishing" (stopped, the frames already passed are still being keyed)."""
    rec = _recorder
    if rec is None:
        return "idle"
    return "recording" if rec.state == recorder.RECORDING else "finishing"


def lens_applied():
    return _lens_applied


def _scale(scene, s, rx):
    """Blender units in one unit of the stream's positions (``receiver.Receiver.blender_units_per_wire_unit``): the unit the stream is in
    (metres until it names one) through the scene's Unit Scale, times the Position scale. Take it before ``render()``, which holds the
    receiver's lock while it converts."""
    return rx.blender_units_per_wire_unit(markers.scene_unit_scale(scene), s.position_scale)


def _converter(s, scale):
    def convert(pose):
        return (
            mathutil.map_position(pose.x, pose.y, pose.z, scale, s.flip_x, s.flip_y, s.flip_z),
            mathutil.camera_quaternion(pose.pan, pose.tilt, pose.roll, s.invert_pan, s.invert_tilt, s.invert_roll),
        )
    return convert


def _local_context(scene, s, rx, scale):
    """What a reference-local sample needs from this scene (``receiver.LocalContext``): the Ref marker now, and the add-on's placement of
    a stream-frame camera, with the same `scale` as ``_converter``. None for an ordinary receiver. An axis sign flip (Invert pan, tilt or
    roll) is not carried through a composition with the reference, so with one on the reference is reported unresolvable and the world
    pose is used."""
    if not rx.ref_local:
        return None
    flips = (s.flip_x, s.flip_y, s.flip_z)
    status = rx.status()  # obtain before render() takes the receiver lock
    fresh = status.seconds_since_pose is not None and status.seconds_since_pose <= 0.5

    def ref():
        if not fresh or s.invert_pan or s.invert_tilt or s.invert_roll:
            return None
        return markers.reference_state(scene, s, stream_transform(), scale)

    def place(position, q):
        return mathutil.map_position(*position, scale, *flips), mathutil.quat_normalize(mathutil.quat_mul(q, mathutil.BRIDGE))

    return receiver.LocalContext(ref, place)


def addresses():
    """This computer's usable addresses, best first (what to type into the phone). Never blocks."""
    return netinfo.cache.get()


def connection_hints(scene):
    """Lines for the panel about a stream that is not arriving, as (icon, text) pairs, or []."""
    st = status()
    if st is None or not st.running:
        return []
    s = scene.tracker_link
    return hints.connection_hints(
        running=True, running_seconds=time.perf_counter() - _started_at, poses_total=st.poses_total,
        seconds_since_pose=st.seconds_since_pose, bad_datagrams=st.bad_datagrams, other_camera_id=st.other_camera,
        camera_filter=s.camera_id, port=s.port, addresses=addresses(), listen_on_local=s.listen_on == "LOCAL",
    )


def start(scene, host=None, ref_local=None):
    """Start listening for `scene`: on every interface, or on this computer only, as *Listen on* says (`host` overrides
    that, for tests). Returns an error string, or None on success. The saved reference-local option controls scene reconstruction. Both world and local modes use the current camera message."""
    global _receiver, _scene_name, _zero, _last_command, _message, _lens_applied, _notice, _prev_quat, _started_at
    stop()
    s = scene.tracker_link
    if s.target is None:
        if scene.camera is None:
            return "No camera to drive: pick one, or set a scene camera"
        s.target = scene.camera
    rx = receiver.Receiver(port=s.port, camera_id=s.camera_id, host=host or netinfo.bind_address(s.listen_on),
                           ref_local=getattr(s, "reference_local", True) if ref_local is None else ref_local)
    if not rx.start():
        return rx.status().error
    _receiver, _scene_name, _zero, _last_command, _message = rx, scene.name, None, "", ""
    _lens_applied = lens.LensTargets()
    _notice, _prev_quat = "", None
    _started_at = time.perf_counter()
    _render_states.clear()
    if not bpy.app.timers.is_registered(tick):
        bpy.app.timers.register(tick, first_interval=TICK_SECONDS, persistent=True)
    return None


def stream_transform():
    """Where the phone's stream frame stands in Blender's world: `base . S0^-1` while Zero is active (the frame the camera is
    placed in), else None, when the stream frame is Blender's own. The marker link puts its positions through the inverse."""
    if _zero is None:
        return None
    base, at_zero = _zero
    return mathutil.transform_mul(base, mathutil.transform_inverse(at_zero))


def link_markers(scene):
    """Start sending the marked objects to the phone. Returns an error string, or None."""
    return markers.link(scene, _receiver)


def marker_phone_line():
    return markers.phone_line(_receiver)


def stop():
    global _receiver, _zero
    markers.unlink()
    stop_recording(immediate=True)
    rx, _receiver, _zero = _receiver, None, None
    if rx is not None:
        rx.stop()
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)


def zero(scene):
    """Make the phone's current pose the start point. The camera goes to the Origin object (or the world origin),
    looking along its +Y, and from then on follows the phone's motion relative to that."""
    global _zero
    s = scene.tracker_link
    if _receiver is None or s.target is None:
        return "Start the receiver first"
    scale = _scale(scene, s, _receiver)
    at_zero = _receiver.render(time.perf_counter_ns(), int(s.latency_ms * 1e6), _converter(s, scale), _local_context(scene, s, _receiver, scale))
    if at_zero is None:
        return "No pose has arrived yet"
    _zero = (_origin_base(s), (at_zero.position, at_zero.rotation))
    _forget_rotation()
    return None


def _origin_base(s):
    """The camera's placement at the moment of Zero: the Origin object (or the world origin) looking along its +Y.
    The origin is a frame with +Y forward and +Z up, like the wire; a Blender camera needs the extra BRIDGE turn."""
    if s.origin is not None:
        loc, rot, _scale = s.origin.matrix_world.decompose()
        origin = (tuple(loc), tuple(rot))
    else:
        origin = ((0.0, 0.0, 0.0), mathutil.IDENTITY)
    return mathutil.transform_mul(origin, ((0.0, 0.0, 0.0), mathutil.BRIDGE))


def clear_zero():
    global _zero
    _zero = None
    _forget_rotation()


def _forget_rotation():
    global _prev_quat
    _prev_quat = None


def start_recording(scene):
    """Arm a take: the camera gets a new action for it (an earlier take is kept, see `_start_take`), and from now on,
    while Blender plays, the frames are collected; `_write_take` keys them when the take ends. Returns an error string, or
    None."""
    global _recorder, _notice, _take_keys, _take_camera
    s = scene.tracker_link
    rx = _receiver
    if rx is None:
        return "Start the receiver first"
    if _recorder is not None:
        return "Already recording"
    if s.target is None:
        return "No camera to record"
    seen = rx.status().seconds_since_pose
    if seen is None or seen > 0.5:
        return "No signal from the phone, nothing to record"
    _start_take(s.target, s, rx)
    _take_keys, _take_camera = [], s.target.name
    fps = scene.render.fps / scene.render.fps_base
    key_delay = max(s.latency_ms / 1000.0, RECORD_MIN_KEY_DELAY) + max(0.0, -s.record_sync_ms / 1000.0)
    _recorder, _notice = recorder.Recorder(scene.frame_current, fps, key_delay, time.perf_counter()), ""
    return None


def _take_owners(obj, s, rx):
    """(datablock, the paths the stream drives on it, suffix for its take action's name): the object's position and
    rotation, and the camera data's focal length / focus / f-stop when they are driven and calibrated."""
    owners = [(obj, ("location", "rotation_quaternion"), "")]
    data = obj.data
    if obj.type != "CAMERA" or data is None:
        return owners
    calibration = rx.latest_lens
    paths = []
    if s.drive_focal_length and calibration is not None and calibration.zoom_calibrated:
        paths.append("lens")
    if s.drive_dof and calibration is not None:
        if calibration.focus_calibrated:
            paths.append("dof.focus_distance")
        if calibration.iris_calibrated:
            paths.append("dof.aperture_fstop")
    if paths:
        owners.append((data, tuple(paths), " Lens"))
    return owners


def _start_take(obj, s, rx):
    """Each take goes into its own action, and the earlier ones are kept. While playing, Blender sets an animated
    property to its keyed value on every frame, so an earlier take left on the camera would fight the live pose and the
    new take's view would stutter. So when the camera's action has keys on a channel the stream drives, that action is
    set aside with a fake user (it stays in the file, pick it again in the Action Editor) and the camera gets a copy
    named "<camera> Take N" without those channels; keys on anything else (scale, sensor) carry over. A camera with no
    action gets one from the first key, and `_finish_take` names it.

    From 4.4 the object and its camera data usually share one action (a slot each): one copy then serves both. A take
    that keys nothing is undone by `_undo_take`."""
    global _take_name, _take_unnamed, _take_swaps, _take_copies
    _take_name = "%s Take %d" % (obj.name, animutil.next_take_number([a.name for a in bpy.data.actions], obj.name))
    _take_unnamed, _take_swaps, _take_copies = [], [], []
    copies = {}  # old action (as_pointer) -> its copy, for an action the object and its data share
    for owner, paths, suffix in _take_owners(obj, s, rx):
        anim = owner.animation_data
        old = anim.action if anim is not None else None
        if old is None:
            _take_unnamed.append(suffix)
            continue
        new = copies.get(old.as_pointer())
        if new is None:
            if not any(fc.data_path in paths for fc in animutil.fcurves_of(owner)):
                continue  # nothing in it fights the live camera: the take is keyed into this action
            _take_copies.append((old, old.use_fake_user))
            old.use_fake_user = True
            new = old.copy()
            new.use_fake_user = True  # every take stays in the file when another is put on the camera
            new.name = _take_name + suffix
            copies[old.as_pointer()] = new
        identifier = animutil.slot_identifier(anim)
        _take_swaps.append((owner, old, identifier))
        anim.action = new
        animutil.bind_slot(anim, identifier)
        animutil.remove_fcurves(owner, paths)


def _undo_take():
    """A take that keyed nothing leaves the camera as it was: its earlier actions back, the empty copies removed."""
    global _take_swaps, _take_copies
    swaps, copies, _take_swaps, _take_copies = _take_swaps, _take_copies, [], []
    try:
        made = {owner.animation_data.action.as_pointer(): owner.animation_data.action for owner, _old, _id in swaps}
        for owner, old, identifier in swaps:
            owner.animation_data.action = old
            animutil.bind_slot(owner.animation_data, identifier)
        for old, fake_user in copies:
            old.use_fake_user = fake_user
        for action in made.values():
            bpy.data.actions.remove(action)
    except ReferenceError:  # the camera or an action was deleted meanwhile: nothing left to put back
        pass


def _name_new_actions(obj):
    """Name the actions the take's first keys created, as `_start_take` would have (an action the camera data shares
    with the object keeps the object's name). Returns the object's action name."""
    obj_anim = obj.animation_data
    obj_action = obj_anim.action if obj_anim is not None else None
    if obj_action is not None and "" in _take_unnamed:
        obj_action.name = _take_name
        obj_action.use_fake_user = True
    data_anim = getattr(obj.data, "animation_data", None) if obj.data is not None else None
    data_action = data_anim.action if data_anim is not None else None
    if data_action is not None and " Lens" in _take_unnamed and data_action != obj_action:
        data_action.name = _take_name + " Lens"
        data_action.use_fake_user = True
    return obj_action.name if obj_action is not None else None


# --- the takes list ---

def take_camera(scene):
    """The camera the takes belong to: the add-on's camera, else the scene camera."""
    s = scene.tracker_link
    return s.target if s.target is not None else scene.camera


def takes(scene):
    """The camera's takes, newest first: (number, (first frame, last frame) or None, is on the camera now). A take is an
    action named "<camera> Take N" (and "<camera> Take N Lens" for the camera data, before Blender 4.4)."""
    obj = take_camera(scene)
    if obj is None:
        return []
    anim = obj.animation_data
    on_camera = anim.action.name if anim is not None and anim.action is not None else None
    result = []
    for number, obj_name, lens_name in animutil.takes_of([a.name for a in bpy.data.actions], obj.name):
        action = bpy.data.actions.get(obj_name or lens_name)
        frames = animutil.key_range(action, KEYED_PATHS)  # the recorded channels only, not keys carried over
        result.append((number, frames, obj_name is not None and obj_name == on_camera))
    return result


def _find_take(obj, number):
    for entry in animutil.takes_of([a.name for a in bpy.data.actions], obj.name):
        if entry[0] == number:
            return entry
    return None


def _put_action(owner, action, id_type):
    """Animate `owner` with `action`, bound to the slot it had or one for its type. The action it leaves stays in the
    file (fake user)."""
    anim = owner.animation_data or owner.animation_data_create()
    current = anim.action
    if current is not None and current != action:
        current.use_fake_user = True
    identifier = animutil.slot_identifier(anim)
    anim.action = action
    animutil.bind_slot(anim, identifier, id_type)


def use_take(scene, number):
    """Put take `number` on the camera: its motion, and its lens (focal length, focus, f-stop) on the camera data. A
    lens animated by another take is taken off when this take has no lens keys. Returns an error string, or None."""
    if _recorder is not None:
        return "Wait for the take being recorded to end"
    obj = take_camera(scene)
    if obj is None:
        return "No camera"
    entry = _find_take(obj, number)
    if entry is None:
        return "Take %d is not in this file any more" % number
    _number, obj_name, lens_name = entry
    obj_action = bpy.data.actions.get(obj_name) if obj_name else None
    if obj_action is not None:
        if obj.rotation_mode != "QUATERNION":
            obj.rotation_mode = "QUATERNION"
        _put_action(obj, obj_action, "OBJECT")
    data = obj.data if obj.type == "CAMERA" else None
    if data is None:
        return None
    if lens_name:
        lens_action = bpy.data.actions.get(lens_name)
    elif animutil.has_slot_for(obj_action, "CAMERA"):
        lens_action = obj_action
    else:
        lens_action = None
    if lens_action is not None:
        _put_action(data, lens_action, "CAMERA")
    else:
        anim = data.animation_data
        if anim is not None and anim.action is not None and animutil.takes_of([anim.action.name], obj.name):
            anim.action.use_fake_user = True
            anim.action = None  # another take's lens: not this take's
    return None


def delete_take(scene, number):
    """Remove take `number`'s actions from the file (the camera is left unanimated if it was on). Returns an error
    string, or None."""
    if _recorder is not None:
        return "Wait for the take being recorded to end"
    obj = take_camera(scene)
    if obj is None:
        return "No camera"
    entry = _find_take(obj, number)
    if entry is None:
        return "Take %d is not in this file any more" % number
    for name in entry[1:]:
        action = bpy.data.actions.get(name) if name else None
        if action is not None:
            bpy.data.actions.remove(action)
    return None


def stop_recording(immediate=False):
    """End the take. Normally the frames the playhead has already passed are still keyed over the next fraction of a
    second (the tick finishes the job and the panel then shows the summary); `immediate` keys them at once from what
    the timeline has, for when the receiver is going away. Returns the summary if the take is over, else None."""
    rec = _recorder
    if rec is None:
        return None
    rec.close("stopped")
    if immediate:
        scene = bpy.data.scenes.get(_scene_name)
        rx = _receiver
        if scene is not None and rx is not None:
            s = scene.tracker_link
            try:
                rec.pump(time.perf_counter(), _render_at(rx, s, _scale(scene, s, rx)), _key_function(scene, s, rx, rec), force=True)
            except Exception:  # losing the last few frames of a take is better than failing to stop
                traceback.print_exc()
        _finish_take()
        return _notice
    return None


def _finish_take():
    """The take is over and every frame is collected: write the keys, make them linear, name a newly made action, and keep
    the summary for the panel."""
    global _recorder, _notice, _take_keys
    rec, _recorder = _recorder, None
    keys, _take_keys = _take_keys, []
    if rec is None:
        return
    obj = bpy.data.objects.get(_take_camera)
    if obj is None and keys:
        _notice = "The take was lost: its camera was deleted or renamed while it recorded"
        return
    action_name = None
    if keys:
        _write_take(obj, keys)
    if not rec.keys:
        _undo_take()
    elif obj is not None:
        _make_linear(obj, rec.first_frame, rec.last_frame)
        action_name = _name_new_actions(obj)
    _notice = rec.summary()
    if rec.keys and action_name:
        _notice += '. Action "%s"' % action_name


def _make_linear(obj, first, last):
    """A tracked camera has no handles to ease, and Bezier overshoots between samples. Blender's "new keyframe
    interpolation" preference is ignored by Python keying, so the interpolation is set on the keys themselves."""
    if first is None or last is None:
        return
    for owner in (obj, obj.data):
        for fc in animutil.fcurves_of(owner):
            if fc.data_path in KEYED_PATHS:
                for point in fc.keyframe_points:
                    if first <= point.co.x <= last:
                        point.interpolation = "LINEAR"


def _render_at(rx, s, scale):
    """The pose at a given time (seconds on this machine's clock), for keying a frame. `record_sync_ms` shifts the take
    against the playhead to line it up with video or audio: positive makes it later."""
    convert = _converter(s, scale)
    sync = s.record_sync_ms / 1000.0
    # No reference-local context: a frame is keyed well after the playhead passed it, and the reference this scene has now is not the one
    # it had then, so a reference-local take would be composed with the wrong parent. The world pose each sample carries is used instead
    # (recording the reference-local pose is not supported yet).
    return lambda t: rx.render(int((t - sync) * 1e9), 0, convert)


def _key_function(scene, s, rx, rec):
    """Collects one frame of the take. The camera is not keyed yet: while Blender plays it sets every keyed property to its
    keys on each new frame, and with the take's own keys (a moment behind the playhead) on the camera, the live view would
    jump back to them and forward again."""
    def key(frame, render):
        position, rotation = _placement(render)
        t = lens.targets(
            render.zoom, render.focus, render.iris, rx.latest_lens,
            s.drive_focal_length, s.drive_dof, markers.scene_unit_scale(scene), False,
        )
        _take_keys.append(TakeKey(frame, tuple(position), tuple(rec.align(rotation)), t.focal_mm, t.focus_distance, t.fstop))
    return key


def _write_take(obj, keys):
    """Key the collected frames on the camera, and leave it where the live pose had put it."""
    if obj.rotation_mode != "QUATERNION":
        obj.rotation_mode = "QUATERNION"
    _key_channel(obj, obj, "location", [(k.frame, k.position) for k in keys])
    _key_channel(obj, obj, "rotation_quaternion", [(k.frame, k.rotation) for k in keys])
    data = obj.data
    if obj.type == "CAMERA" and data is not None:
        _key_channel(data, data, "lens", [(k.frame, k.focal_mm) for k in keys])
        _key_channel(data, data.dof, "focus_distance", [(k.frame, k.focus_distance) for k in keys], "dof.")
        _key_channel(data, data.dof, "aperture_fstop", [(k.frame, k.fstop) for k in keys], "dof.")


def _key_channel(owner, holder, name, values, prefix=""):
    """Key property `name` of `holder` (the datablock `owner`, or a part of it, whose data path starts with `prefix`) at each
    (frame, value). Blender makes the action, the slot and the curves with the first key; the others are put into the curves
    in one go, because keying them one by one takes the time of the square of the take's length."""
    values = [(frame, value) for frame, value in values if value is not None]
    if not values:
        return  # this channel was not driven
    saved = getattr(holder, name)
    saved = saved.copy() if hasattr(saved, "copy") else saved

    def insert(some):
        for frame, value in some:  # keyframe_insert keys the value the property has now
            setattr(holder, name, value)
            holder.keyframe_insert(data_path=name, frame=frame)

    insert(values[:1])
    curves = [fc for fc in animutil.fcurves_of(owner) if fc.data_path == prefix + name]
    if curves and all(len(fc.keyframe_points) == 1 for fc in curves):
        for fc in curves:
            animutil.append_keys(fc, [(f, v[fc.array_index] if hasattr(v, "__len__") else v) for f, v in values[1:]])
    else:
        insert(values[1:])  # the curve has other keys to fit in between
    setattr(holder, name, saved)


def tick():
    """Timer callback. Returns the delay to the next call, or None to stop the timer."""
    global _last_command, _last_redraw, _message, _zero
    rx = _receiver
    if rx is None:
        return None
    try:
        scene = bpy.data.scenes.get(_scene_name)
        if scene is None:
            stop()
            return None
        s = scene.tracker_link
        rx.set_camera_id(s.camera_id)

        for cmd in rx.drain_commands():
            _last_command = _run_command(scene, s, cmd)

        if _zero is not None:  # the Origin object can be moved or rotated while streaming
            _zero = (_origin_base(s), _zero[1])

        obj = s.target
        scale = _scale(scene, s, rx)
        render = None if obj is None else rx.render(time.perf_counter_ns(), int(s.latency_ms * 1e6), _converter(s, scale), _local_context(scene, s, rx, scale))
        if render is not None:
            _render_states.append(render.state == "interpolated")
            if _phone_is_live(rx, s):
                keyed = _played_paths(obj)
                if not keyed.intersection(MOTION_PATHS):
                    _apply(obj, render)
                _apply_lens(obj, render, s, scene, rx.latest_lens, keyed)
        if markers.is_linked():
            markers.step(scene, s, rx, stream_transform())
        if _recorder is not None:
            _record_step(scene, s, rx)

        if not rx.running:  # the socket thread died; its error is in the status
            _message = rx.status().error or "The receiver stopped"
            stop()
            _redraw()
            return None

        now = time.perf_counter()
        if now - _last_redraw >= REDRAW_SECONDS:
            _last_redraw = now
            _redraw()
    except Exception as e:  # never let a timer raise: Blender would print it every tick
        traceback.print_exc()
        _message = "Stopped after an error: %r" % (e,)
        stop()
        return None
    return TICK_SECONDS


def _phone_is_live(rx, s):
    """Whether poses are arriving. When they have stopped the last one is not written again and again: the camera stays where
    it is, and is free to be scrubbed, moved by hand or animated."""
    since = rx.seconds_since_pose()
    return since is not None and since <= LET_GO_SECONDS + s.latency_ms / 1000.0


def _played_paths(obj):
    """The camera's properties that belong to its action right now: the keyed ones, while Blender plays. Blender sets them on
    every frame, so writing the live pose as well would throw the camera back and forth between the two. A take being recorded
    is not on the camera yet, so the camera is live then."""
    if _recorder is not None or not playback.is_playing():
        return set()
    return animutil.animated_paths(obj) | animutil.animated_paths(obj.data)


def playing_take(scene):
    """For the panel: whether the camera is following its own keys, not the phone, because Blender is playing them."""
    obj = scene.tracker_link.target
    return is_running() and obj is not None and bool(_played_paths(obj).intersection(MOTION_PATHS))


def _placement(render):
    """Where the camera goes for a timeline result: the phone's pose, relative to the Origin when Zero is on."""
    position, rotation = render.position, render.rotation
    if _zero is not None:
        base, at_zero = _zero
        position, rotation = mathutil.rezero(base, at_zero, (position, rotation))
    return position, rotation


def _apply(obj, render):
    global _prev_quat
    position, rotation = _placement(render)
    # q and -q are the same rotation, but keys that flip sign between frames interpolate the long way round.
    if _prev_quat is not None and sum(a * b for a, b in zip(rotation, _prev_quat)) < 0.0:
        rotation = tuple(-c for c in rotation)
    _prev_quat = rotation
    if obj.rotation_mode != "QUATERNION":
        obj.rotation_mode = "QUATERNION"
    obj.location = Vector(position)
    obj.rotation_quaternion = Quaternion(rotation)


def _record_step(scene, s, rx):
    """Follow the playhead, key the frames that are due, and finish the take when its last key is written."""
    rec = _recorder
    now = time.perf_counter()
    if rec.state == recorder.RECORDING:
        if playback.is_playing():
            # The tick saw the playhead on average half a tick after the frame came up.
            rec.observe(scene.frame_current, now - TICK_SECONDS / 2)
            if rec.state != recorder.RECORDING and rec.reason == "reached the end of the range":
                playback.stop()  # the range looped: this take is over, do not play on over it
        elif now - rec.started_at > RECORD_GRACE_SECONDS:
            rec.close("playback stopped")
    rec.pump(now, _render_at(rx, s, _scale(scene, s, rx)), _key_function(scene, s, rx, rec))
    if not rec.active:
        _finish_take()


def _apply_lens(obj, render, s, scene, lens_msg, keyed=frozenset()):
    """Sensor size, zoom -> focal length, and (if asked) focus/iris -> depth of field, for the channels the app has
    calibrated. The paths in `keyed` are being played from the camera's action and are left to it; when that is the camera's
    motion, all of the lens is left alone, so a take is not seen through the phone's lens of now."""
    global _lens_applied
    data = obj.data
    if obj.type != "CAMERA" or data is None or keyed.intersection(MOTION_PATHS):
        return
    t = lens.targets(
        render.zoom, render.focus, render.iris, lens_msg,
        s.drive_focal_length, s.drive_dof, markers.scene_unit_scale(scene), s.drive_sensor,
    )
    if t.sensor_width_mm is not None:
        if abs(data.sensor_width - t.sensor_width_mm) > SENSOR_EPSILON_MM:
            data.sensor_width = t.sensor_width_mm
        if abs(data.sensor_height - t.sensor_height_mm) > SENSOR_EPSILON_MM:
            data.sensor_height = t.sensor_height_mm
    if t.focal_mm is not None and "lens" not in keyed and abs(data.lens - t.focal_mm) > FOCAL_EPSILON_MM:
        data.lens = t.focal_mm
    if t.focus_distance is not None or t.fstop is not None:
        if not data.dof.use_dof:
            data.dof.use_dof = True
        if t.focus_distance is not None and "dof.focus_distance" not in keyed and abs(data.dof.focus_distance - t.focus_distance) > FOCUS_EPSILON:
            data.dof.focus_distance = t.focus_distance
        if t.fstop is not None and "dof.aperture_fstop" not in keyed and abs(data.dof.aperture_fstop - t.fstop) > FSTOP_EPSILON:
            data.dof.aperture_fstop = t.fstop
    _lens_applied = t


def _run_command(scene, s, cmd):
    """Carry out one button press on the timeline. Returns the text for the panel."""
    if not s.accept_commands:
        return "%s (buttons are off)" % cmd.command
    start, end = playback.frame_range(scene)
    action = commands.plan(
        cmd.command, playback.is_playing(), scene.frame_current, start, end, recording=_recorder is not None
    )
    note = action.note
    try:
        if action.kind == commands.PLAY:
            note = playback.play() or ""
        elif action.kind == commands.STOP:
            stop_recording()
            if playback.is_playing():
                note = playback.stop() or ""
        elif action.kind == commands.RECORD:
            note = start_recording(scene) or ""
            if not note and not playback.is_playing():
                note = playback.play() or ""
                if note:
                    stop_recording()
        elif action.kind == commands.FRAME:
            playback.set_frame(scene, action.frame)
    except RuntimeError as e:  # an operator that cannot run in this context
        note = "failed: %s" % (str(e).strip().splitlines()[-1] if str(e).strip() else "no reason given")
    return "%s (%s)" % (cmd.command, note) if note else cmd.command


def _redraw():
    wm = bpy.context.window_manager
    if wm is None:
        return
    for window in wm.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


@persistent
def _on_load(*_args):
    stop()  # a new file starts with the receiver off


def register():
    playback.register()
    if _on_load not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_on_load)


def unregister():
    stop()
    playback.unregister()
    if _on_load in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_on_load)
