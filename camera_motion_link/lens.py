# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""Lens values from the stream to Blender camera settings. Pure Python, no bpy.

The pose message carries three lens integers. When the app has the channel calibrated they
are physical values times 1000: zoom is the focal length in micrometres, focus the distance in millimetres, iris the
f-number in milli-stops. When it is not calibrated they are positions in the app's encoder range and carry no physical
meaning, so they are ignored here; `/livetracker/lens` says which channels are calibrated. The same message carries the
sensor (filmback) size the app is using, which sets the camera's sensor so the focal length gives the same field of view.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from . import osc

FOCAL_RANGE_MM = (1.0, 5000.0)  # Blender's Camera.lens limits
FSTOP_RANGE = (0.1, 128.0)  # Blender's DOF aperture_fstop limits
SENSOR_RANGE_MM = (1.0, 100.0)  # Blender's Camera.sensor_width / sensor_height limits


@dataclass(frozen=True)
class LensTargets:
    focal_mm: Optional[float] = None
    focus_distance: Optional[float] = None  # Blender units
    fstop: Optional[float] = None
    sensor_width_mm: Optional[float] = None
    sensor_height_mm: Optional[float] = None


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def targets(
    zoom: float, focus: float, iris: float, lens: Optional[osc.Lens],
    drive_focal: bool, drive_dof: bool, unit_scale: float = 1.0, drive_sensor: bool = False,
) -> LensTargets:
    """What to set on the camera. A field is None when it should be left alone: switched off, not calibrated in the
    app, not known yet (no `/livetracker/lens` has arrived), or not a usable value. The sensor does not depend on
    calibration: it is whatever the app is using, as long as both sides are within Blender's limits.

    `unit_scale` is the scene's Unit Scale (metres per Blender unit); focus distance is metres on the wire."""
    if lens is None:
        return LensTargets()
    scale = unit_scale if unit_scale and unit_scale > 0 else 1.0

    focal = focus_distance = fstop = sensor_w = sensor_h = None
    if drive_sensor:
        lo, hi = SENSOR_RANGE_MM
        if lo <= lens.sensor_width_mm <= hi and lo <= lens.sensor_height_mm <= hi:  # both or neither
            sensor_w, sensor_h = lens.sensor_width_mm, lens.sensor_height_mm
    if drive_focal and lens.zoom_calibrated and zoom > 0:
        focal = _clamp(zoom / 1000.0, *FOCAL_RANGE_MM)
    if drive_dof:
        if lens.focus_calibrated and focus > 0:
            focus_distance = focus / 1000.0 / scale
        if lens.iris_calibrated and iris > 0:
            fstop = _clamp(iris / 1000.0, *FSTOP_RANGE)
    return LensTargets(focal, focus_distance, fstop, sensor_w, sensor_h)
