# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""Camera Motion Link: drives a Blender camera from a phone tracker app's OSC stream.

`bpy` is imported only inside `register()`, so the pure modules (`osc`, `mathutil`, `receiver`) can be imported and
unit-tested under plain Python. Do not add a top-level `import bpy` here.
"""

_registered = []


def register():
    from . import props, runtime, ui  # these import bpy

    for module in (props, runtime, ui):
        module.register()
        _registered.append(module)


def unregister():
    while _registered:
        _registered.pop().unregister()
