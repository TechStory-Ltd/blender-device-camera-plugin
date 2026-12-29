# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""Which wall-clock time each Blender frame belongs to, during playback. Pure Python, no bpy.

Blender plays in real time, but a script only sees the playhead when its timer happens to run, and the timer, the
redraws and the playback loop each add a few milliseconds of slop. Reading the time off the first tick that saw a frame
therefore gives frames that are unevenly spaced, and a take keyed that way shimmers.

`FrameClock` fits a straight line through the recent (frame, time) observations instead. The slop averages out, a
steady real playback rate comes out as the slope, and a skipped frame (Blender dropped it) costs nothing because the
line still knows where it would have been. A heavy scene may play at any fraction of its frame rate, so a slow line is as
good as a fast one. With too few observations, or a rate too fast to be playback, the line has the scene's own frame rate.

Playback that changes speed (a hitch, a scene that gets heavier) is not a straight line. When the sightings are further from the
line than slop can explain, the times come from the sightings themselves: uneven by a few milliseconds, but never far off.
"""
from __future__ import annotations

import bisect
import collections
import math


class FrameClock:
    MIN_OBSERVATIONS = 8
    MAX_SPEED = 2.0  # a fitted rate more than this many times the scene's is not playback (someone drags the playhead)
    MAX_SLOP_SECONDS = 0.04  # sightings further than this from the line (rms), and than MAX_SLOP_FRAMES of a frame, are
    MAX_SLOP_FRAMES = 0.25  # no slop: the speed changed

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
        return slope if slope >= self.nominal / self.MAX_SPEED else self.nominal

    def time_of(self, frame: float) -> float:
        """The time `frame` was (or will be) on the playhead. Needs at least one observation."""
        n = len(self._obs)
        if n == 0:
            raise ValueError("no observations yet")
        mf = sum(f for f, _ in self._obs) / n
        mt = sum(t for _, t in self._obs) / n
        rate = self.seconds_per_frame()
        off = math.sqrt(sum((mt + rate * (f - mf) - t) ** 2 for f, t in self._obs) / n)
        if off > max(self.MAX_SLOP_SECONDS, self.MAX_SLOP_FRAMES * rate):
            return self._time_between_sightings(frame, rate)
        return mt + rate * (frame - mf)

    def _time_between_sightings(self, frame: float, rate: float) -> float:
        """The time of `frame` on the straight piece between the sightings around it, or carried on at `rate` outside them."""
        obs = list(self._obs)
        i = bisect.bisect_left(obs, (frame, -math.inf))
        if i == len(obs) or obs[i][0] == frame or i == 0:
            f, t = obs[min(i, len(obs) - 1)]
            return t + rate * (frame - f)
        (f0, t0), (f1, t1) = obs[i - 1], obs[i]
        return t0 + (t1 - t0) * (frame - f0) / (f1 - f0)
