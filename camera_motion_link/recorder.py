# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""Deciding which Blender frame to key, and when. Pure Python, no bpy: the keyframe calls are `key()` callbacks.

A frame is keyed from the phone's pose at the time the playhead was on it, not from whatever the camera shows when the
playhead is noticed. The pose comes from the receiver's timeline (capture times mapped onto this machine's clock), the
time comes from `FrameClock`, and a frame is only taken once the timeline has had `key_delay` seconds to receive the
packets for that moment, so there are samples on both sides of it. Frames are therefore keyed a little behind the
playhead, in order, each exactly once; stopping flushes the ones still waiting. (`key()` only collects the values: the
keyframes are written when the take is over, see `runtime._write_take`.)

A take also ends by itself where it should: when the playhead goes back (the playback range looped) or jumps far ahead
(someone scrubbed), so it never writes over what it already recorded.
"""
from __future__ import annotations

from typing import Callable, Optional

from .frameclock import FrameClock

RECORDING = "recording"
FINISHING = "finishing"  # no more frames will be added, the ones already passed are still being keyed
DONE = "done"

MAX_FORWARD_JUMP_SECONDS = 2.0  # a playhead step bigger than this (in playback time) is a scrub, not a dropped frame


class Recorder:
    def __init__(self, start_frame: int, fps: float, key_delay: float, started_at: float):
        self.start_frame = start_frame
        self.fps = fps
        self.key_delay = key_delay
        self.started_at = started_at  # seconds, to give playback a moment to start
        self.clock = FrameClock(fps)
        self.state = RECORDING
        self.reason = ""
        self.next_frame = start_frame
        self.end_frame: Optional[int] = None
        self.last_observed: Optional[int] = None
        self._first_sighting: Optional[tuple] = None
        self.keys = 0
        self.degraded = 0  # frames keyed from held or extrapolated data
        self.first_frame: Optional[int] = None
        self.last_frame: Optional[int] = None
        self._prev_quat: Optional[tuple] = None

    # --- the playhead ---

    def observe(self, frame: int, t: float) -> None:
        """The playhead is on `frame` at time `t`. Closes the take if it went back or jumped away.

        The first frame seen is not used to time the others: the playhead was already there when the take began (it may
        have been parked on it for a minute), so when it arrived is unknown. Only frames the playhead is seen to move
        onto are."""
        if self.state != RECORDING:
            return
        last = self.last_observed
        if last is None:
            self.last_observed = frame
            self._first_sighting = (frame, t)
            return
        if frame == last:
            return  # still on the same frame: only the move onto it says when it came up
        if frame < last:
            self.close("reached the end of the range")
            return
        if (frame - last) / self.fps > MAX_FORWARD_JUMP_SECONDS:
            self.close("the playhead jumped")
            return
        self.last_observed = frame
        self.clock.observe(frame, t)

    def close(self, reason: str) -> None:
        """No more frames from now on; the ones already passed are still keyed by `pump`."""
        if self.state != RECORDING:
            return
        self.reason = reason
        self.end_frame = self.last_observed if self.last_observed is not None else self.start_frame - 1
        self.state = FINISHING
        self._finish_if_flushed()

    @property
    def active(self) -> bool:
        return self.state != DONE

    # --- keying ---

    def pump(
        self, now: float, render_at: Callable[[float], object], key: Callable[[int, object], None], force: bool = False,
    ) -> None:
        """Key every frame that is due. `render_at(t)` is the pose at time `t` (None if there is none), `key(frame, r)`
        writes it. With `force`, frames still waiting are keyed from whatever the timeline has."""
        if self.clock.count == 0 and self._first_sighting is not None and self.state != RECORDING:
            self.clock.observe(*self._first_sighting)  # a take that never left its first frame: time it by that
        if self.state == DONE or self.clock.count == 0:
            self._finish_if_flushed()
            return
        if self.state == RECORDING and not force and self.clock.count < FrameClock.MIN_OBSERVATIONS:
            return  # too few sightings to know the playback rate yet; a stop flushes with what it has
        limit = self.last_observed if self.state == RECORDING else self.end_frame
        while limit is not None and self.next_frame <= limit:
            t = self.clock.time_of(self.next_frame)
            if not force and now < t + self.key_delay:
                break
            rendered = render_at(t)
            if rendered is not None:
                key(self.next_frame, rendered)
                self.keys += 1
                if getattr(rendered, "state", "interpolated") != "interpolated":
                    self.degraded += 1
                if self.first_frame is None:
                    self.first_frame = self.next_frame
                self.last_frame = self.next_frame
            self.next_frame += 1
        self._finish_if_flushed()

    def align(self, rotation: tuple) -> tuple:
        """`rotation` with the sign of the quaternion that keeps it closest to the previous key's (q and -q are one
        rotation, but keys that flip sign between frames interpolate the long way round)."""
        if self._prev_quat is not None and sum(a * b for a, b in zip(rotation, self._prev_quat)) < 0.0:
            rotation = tuple(-c for c in rotation)
        self._prev_quat = rotation
        return rotation

    def _finish_if_flushed(self) -> None:
        if self.state == FINISHING and self.end_frame is not None and self.next_frame > self.end_frame:
            self.state = DONE

    def summary(self) -> str:
        if not self.keys:
            return "Recording ended: nothing was keyed"
        text = "Recorded %d keyframes, frames %d to %d" % (self.keys, self.first_frame, self.last_frame)
        if self.reason:
            text += " (%s)" % self.reason
        if self.degraded:
            text += ". %d frames used stale data: raise Latency" % self.degraded
        return text
