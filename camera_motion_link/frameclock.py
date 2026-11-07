# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""Which wall-clock time each Blender frame belongs to, during playback. Pure Python, no bpy.

Blender plays in real time, but a script only sees the playhead when its timer happens to run, and the timer, the
redraws and the playback loop each add a few milliseconds of slop. Reading the time off the first tick that saw a frame
therefore gives frames that are unevenly spaced, and a take keyed that way shimmers.

`FrameClock` fits a straight line through the recent (frame, time) observations instead. The slop averages out, a
steady real playback rate comes out as the slope, and a skipped frame (Blender dropped it) costs nothing because the
line still knows where it would have been. With too few observations, or a fitted rate that cannot be real playback,
it falls back to the scene's own frame rate.
"""
from __future__ import annotations

import collections


class FrameClock:
    MIN_OBSERVATIONS = 8
    MAX_RATE_ERROR = 2.0  # a fitted frame time further than this factor from nominal is not real playback

    def __init__(self, fps: float, window: int = 90):
        self.nominal = 1.0 / fps
        self._obs: collections.deque = collections.deque(maxlen=window)

    @property
    def count(self) -> int:
        return len(self._obs)

    def observe(self, frame: int, t: float) -> None:
        """The playhead was seen on `frame` at time `t` (seconds). A repeat of the same frame is ignored: the first
        sighting is the closest to the moment the frame came up."""
        if self._obs and self._obs[-1][0] == frame:
            return
        self._obs.append((float(frame), float(t)))

    def seconds_per_frame(self) -> float:
        n = len(self._obs)
        if n < self.MIN_OBSERVATIONS:
            return self.nominal
        mf = sum(f for f, _ in self._obs) / n
        mt = sum(t for _, t in self._obs) / n
        sxx = sum((f - mf) ** 2 for f, _ in self._obs)
        if sxx <= 0.0:
            return self.nominal
        slope = sum((f - mf) * (t - mt) for f, t in self._obs) / sxx
        if self.nominal / self.MAX_RATE_ERROR <= slope <= self.nominal * self.MAX_RATE_ERROR:
            return slope
        return self.nominal

    def time_of(self, frame: float) -> float:
        """The time `frame` was (or will be) on the playhead. Needs at least one observation."""
        n = len(self._obs)
        if n == 0:
            raise ValueError("no observations yet")
        mf = sum(f for f, _ in self._obs) / n
        mt = sum(t for _, t in self._obs) / n
        return mt + self.seconds_per_frame() * (frame - mf)
