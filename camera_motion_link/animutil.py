# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""Reading an object's animation curves in every Blender version the add-on supports. No bpy import: it only reads
attributes, so it can be tested with stand-in objects.

Up to 4.3 an action holds its f-curves directly (`Action.fcurves`). From 4.4 an action has layers, strips and slots, and
an animated datablock is bound to one slot of its action (`animation_data.action_slot`); its curves live in that slot's
"channelbag" of the keyframe strip. In Blender 5 the old `Action.fcurves` is gone.
"""


def fcurves_of(owner):
    """The f-curves that animate `owner` (an object, or object data such as a camera), or [] if it has none."""
    anim = getattr(owner, "animation_data", None) if owner is not None else None
    action = getattr(anim, "action", None) if anim is not None else None
    if action is None:
        return []
    layers = getattr(action, "layers", None)
    if layers is not None:  # slotted actions (4.4 and newer)
        slot = getattr(anim, "action_slot", None)
        if slot is None:
            return []
        curves = []
        for layer in layers:
            for strip in layer.strips:
                if strip.type != "KEYFRAME":
                    continue
                channelbag = strip.channelbag(slot)
                if channelbag is not None:
                    curves.extend(channelbag.fcurves)
        return curves
    return list(action.fcurves)  # 4.2 and 4.3


def find_fcurve(owner, data_path, index=0):
    """The f-curve for one property (and array index) of `owner`, or None."""
    for fcurve in fcurves_of(owner):
        if fcurve.data_path == data_path and fcurve.array_index == index:
            return fcurve
    return None
