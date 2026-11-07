# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""What each button on the phone does in Blender. Pure Python, no bpy: `plan()` decides, runtime.py performs.

The app's built-in buttons are explicit, never toggles, so a repeat that slips through
the receiver's de-duplication does no harm; `plan()` keeps it that way by doing nothing when the state already matches
("play" while playing, "stop" while stopped). Any other text an operator puts on a button is unknown here and ignored.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

PLAY = "play"
STOP = "stop"
RECORD = "record"
FRAME = "frame"
NONE = "none"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Action:
    kind: str
    frame: Optional[int] = None  # for FRAME
    note: str = ""  # shown next to the command in the panel when it was not carried out


def plan(
    command: str, playing: bool, frame: int, range_start: int, range_end: int, recording: bool = False,
) -> Action:
    """The action for `command`, given the timeline: is it playing, the current frame, the playback range, and
    whether a take is being recorded."""
    if command == "play":
        return Action(NONE, note="already playing") if playing else Action(PLAY)
    if command == "stop":
        return Action(STOP) if playing or recording else Action(NONE, note="already stopped")
    if command == "goto_start":
        return Action(FRAME, range_start)
    if command == "goto_end":
        return Action(FRAME, range_end)
    if command == "step_forward":
        return Action(FRAME, frame + 1)
    if command == "step_back":
        return Action(FRAME, frame - 1)
    if command == "record":
        return Action(NONE, note="already recording") if recording else Action(RECORD)
    return Action(UNKNOWN, note="ignored")
