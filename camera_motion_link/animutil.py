# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""Reading and removing an object's animation curves in every Blender version the add-on supports. No bpy import: it
only uses attributes, so it can be tested with stand-in objects.

Up to 4.3 an action holds its f-curves directly (`Action.fcurves`). From 4.4 an action has layers, strips and slots, and
an animated datablock is bound to one slot of its action (`animation_data.action_slot`); its curves live in that slot's
"channelbag" of the keyframe strip. In Blender 5 the old `Action.fcurves` is gone.
"""
import re


def _curve_collections(owner):
    """The f-curve collections that animate `owner`: the action's own (4.2, 4.3), or one per keyframe strip's channelbag
    for the bound slot (4.4 and newer). Each has `.remove(fcurve)`."""
    anim = getattr(owner, "animation_data", None) if owner is not None else None
    action = getattr(anim, "action", None) if anim is not None else None
    if action is None:
        return []
    layers = getattr(action, "layers", None)
    if layers is not None:  # slotted actions (4.4 and newer)
        slot = getattr(anim, "action_slot", None)
        if slot is None:
            return []
        collections = []
        for layer in layers:
            for strip in layer.strips:
                if strip.type != "KEYFRAME":
                    continue
                channelbag = strip.channelbag(slot)
                if channelbag is not None:
                    collections.append(channelbag.fcurves)
        return collections
    return [action.fcurves]  # 4.2 and 4.3


def fcurves_of(owner):
    """The f-curves that animate `owner` (an object, or object data such as a camera), or [] if it has none."""
    return [fcurve for curves in _curve_collections(owner) for fcurve in curves]


def animated_paths(owner):
    """The data paths whose value Blender sets from `owner`'s action on every frame it plays (a muted curve sets nothing)."""
    return {fc.data_path for fc in fcurves_of(owner) if not getattr(fc, "mute", False) and len(fc.keyframe_points)}


def find_fcurve(owner, data_path, index=0):
    """The f-curve for one property (and array index) of `owner`, or None."""
    for fcurve in fcurves_of(owner):
        if fcurve.data_path == data_path and fcurve.array_index == index:
            return fcurve
    return None


def append_keys(fcurve, points):
    """Add `points`, (frame, value) in rising frame order and after the curve's own keys, all at once. They get the handles
    of the curve's last key."""
    if not points:
        return
    keys = fcurve.keyframe_points
    old = len(keys)
    handles = {side: getattr(keys[old - 1], side) for side in ("handle_left_type", "handle_right_type")}
    keys.add(len(points))
    flat = [0.0] * (2 * len(keys))
    keys.foreach_get("co", flat)
    flat[2 * old:] = [float(x) for point in points for x in point]
    keys.foreach_set("co", flat)
    for side, name in handles.items():
        for key in keys[old:]:
            setattr(key, side, name)
    fcurve.update()


def remove_fcurves(owner, data_paths):
    """Remove the f-curves of `owner` for any of `data_paths` (every array index), keys and all. Other curves, and the
    curves of other slots of a shared action, stay. Returns how many were removed."""
    removed = 0
    for curves in _curve_collections(owner):
        for fcurve in [fc for fc in curves if fc.data_path in data_paths]:
            curves.remove(fcurve)
            removed += 1
    return removed


def slot_identifier(anim):
    """The identifier of the action slot `anim` (an `animation_data`) is bound to, or None (4.2 and 4.3 have no slots)."""
    slot = getattr(anim, "action_slot", None)
    return getattr(slot, "identifier", None) if slot is not None else None


def bind_slot(anim, identifier, id_type=None):
    """After an action is assigned, bind the slot with the previous one's `identifier`, so it animates the same
    datablock the same way. Without such a slot, and with an `id_type` ("OBJECT", "CAMERA"), keep a bound slot of that
    type or bind the first one. Nothing to do without slots (4.2, 4.3)."""
    action = getattr(anim, "action", None)
    slots = getattr(action, "slots", None) if action is not None else None
    if slots is None:
        return
    if identifier is not None:
        for slot in slots:
            if slot.identifier == identifier:
                if slot_identifier(anim) != identifier:
                    anim.action_slot = slot
                return
    current = getattr(anim, "action_slot", None)
    if id_type is None or (current is not None and getattr(current, "target_id_type", None) == id_type):
        return
    for slot in slots:
        if getattr(slot, "target_id_type", None) == id_type:
            anim.action_slot = slot
            return


def key_range(action, data_paths):
    """(first frame, last frame) of the keys on `data_paths` in `action`, in any slot, or None if there are none."""
    layers = getattr(action, "layers", None)
    if layers is None:
        curves = action.fcurves  # 4.2 and 4.3
    else:
        curves = [
            fc for layer in layers for strip in layer.strips if strip.type == "KEYFRAME"
            for bag in strip.channelbags for fc in bag.fcurves
        ]
    frames = [k.co[0] for fc in curves if fc.data_path in data_paths for k in fc.keyframe_points]
    return (int(round(min(frames))), int(round(max(frames)))) if frames else None


def has_slot_for(action, id_type):
    """Whether `action` has a slot for a datablock of `id_type` ("CAMERA"): from 4.4 one action can animate an object
    and its camera data. Always False before 4.4."""
    slots = getattr(action, "slots", None) if action is not None else None
    return slots is not None and any(getattr(slot, "target_id_type", None) == id_type for slot in slots)


def takes_of(names, base):
    """The takes of `base` (an object's name) among action `names`, newest first: (number, object action name or None,
    lens action name or None), from the names "<base> Take N" and "<base> Take N Lens"."""
    pattern = re.compile(r"^%s Take (\d+)( Lens)?$" % re.escape(base))
    found = {}
    for name in names:
        match = pattern.match(name)
        if match:
            entry = found.setdefault(int(match.group(1)), [None, None])
            entry[1 if match.group(2) else 0] = name
    return [(n, found[n][0], found[n][1]) for n in sorted(found, reverse=True)]


def next_take_number(names, base):
    """The number for the next take of `base` (an object's name): one more than the highest N among `names` that read
    "<base> Take N" (with anything after it, such as " Lens" or ".001"), or 1."""
    pattern = re.compile(r"^%s Take (\d+)(?=$|[ .])" % re.escape(base))
    numbers = [int(m.group(1)) for m in (pattern.match(name) for name in names) if m]
    return max(numbers, default=0) + 1
