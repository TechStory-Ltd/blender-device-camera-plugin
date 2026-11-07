# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""Blender's timeline, as the phone's buttons need it: play, stop, jump to a frame.

The receiver's timer has no window or area of its own, and Blender's playback operators want one, so they run under
`temp_override` with the first window. With no window at all (background mode) playback cannot run, and `play()`
says so instead of pretending.
"""
import bpy
from bpy.app.handlers import persistent

_playing_flag = False  # kept by the playback handlers; used when there is no window to ask


@persistent
def _on_play_start(*_args):
    global _playing_flag
    _playing_flag = True


@persistent
def _on_play_stop(*_args):
    global _playing_flag
    _playing_flag = False


def _window():
    wm = bpy.context.window_manager
    return wm.windows[0] if wm is not None and len(wm.windows) else None


def _override(window):
    """A context for the playback operators: the window, its screen, and a 3D view if there is one."""
    ctx = {"window": window, "screen": window.screen}
    for area in window.screen.areas:
        if area.type == "VIEW_3D":
            ctx["area"] = area
            for region in area.regions:
                if region.type == "WINDOW":
                    ctx["region"] = region
            break
    return ctx


def is_playing():
    window = _window()
    if window is not None:
        return bool(window.screen.is_animation_playing)
    return _playing_flag


def frame_range(scene):
    """The range playback runs over: the preview range if it is on, else the scene's."""
    if scene.use_preview_range:
        return scene.frame_preview_start, scene.frame_preview_end
    return scene.frame_start, scene.frame_end


def play():
    """Start playback. Returns a note if it could not be done, else None."""
    window = _window()
    if window is None:
        return "no window to play in"
    with bpy.context.temp_override(**_override(window)):
        bpy.ops.screen.animation_play()
    return None


def stop():
    """Stop playback, staying on the frame it reached."""
    window = _window()
    if window is None:
        return "no window to stop in"
    with bpy.context.temp_override(**_override(window)):
        bpy.ops.screen.animation_cancel(restore_frame=False)
    return None


def set_frame(scene, frame):
    scene.frame_set(int(frame))


def register():
    if _on_play_start not in bpy.app.handlers.animation_playback_pre:
        bpy.app.handlers.animation_playback_pre.append(_on_play_start)
    if _on_play_stop not in bpy.app.handlers.animation_playback_post:
        bpy.app.handlers.animation_playback_post.append(_on_play_stop)


def unregister():
    if _on_play_start in bpy.app.handlers.animation_playback_pre:
        bpy.app.handlers.animation_playback_pre.remove(_on_play_start)
    if _on_play_stop in bpy.app.handlers.animation_playback_post:
        bpy.app.handlers.animation_playback_post.remove(_on_play_stop)
