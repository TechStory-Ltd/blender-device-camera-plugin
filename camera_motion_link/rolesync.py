# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""The marker roles between Blender and the phone: what Blender sends, and what it takes
back from the phone's report.

Pure Python (no bpy). The phone follows Blender's roles; an operator who picks a role on the phone overrides that one role
until Blender changes it. The phone reports the roles in force and which ones the operator set
(``/livetracker/link/roles``); with "Mirror the phone" on, Blender writes those into its own markers, so the panel shows what
is in force and both ends agree again.

Two guards keep a stale report from undoing a change made in Blender a moment ago:

* **per role**: a role the artist just changed in Blender is not mirrored until the phone reports it as no longer the
  operator's (it has taken Blender's change), or for at most ``PENDING_SECONDS``;
* **rev**: ``rev`` only goes up on "Send roles to phone" (the phone then gives every role back to Blender); a report that
  still carries the old rev is not mirrored.
"""
import time
from dataclasses import dataclass, replace
from typing import Callable, Dict, Optional

from . import markerlink as ml

# The slots, in the order of the phone's ``overridden`` bits.
FOCUS, AIM, REF, FOLLOW, LOOK_AT = "focus", "aim", "ref", "ref_follow", "look_at"
SLOTS = (FOCUS, AIM, REF, FOLLOW, LOOK_AT)
ROLE_SLOTS = (FOCUS, AIM, REF)

PENDING_SECONDS = 3.0


@dataclass(frozen=True)
class Roles:
    """Marker keys for Focus, Aim and Ref ("" for none), what the Ref passes on, and the look-at strength (-1: the phone's)."""
    focus: str = ""
    aim: str = ""
    ref: str = ""
    ref_follow: int = ml.REF_FOLLOW["POSITION"]
    look_at: int = -1

    def get(self, slot: str):
        return getattr(self, slot)


@dataclass(frozen=True)
class Report:
    """The phone's ``/livetracker/link/roles``: the rev it follows, the roles in force on its live scene, the operator's slots."""
    rev: int
    roles: Roles
    overridden: int

    def is_overridden(self, slot: str) -> bool:
        return bool(self.overridden & (1 << SLOTS.index(slot)))


def report_from(args) -> Optional[Report]:
    """A ``Report`` from the decoded arguments ``rev focus aim ref refFollow lookAt overridden``, or None when they are not that."""
    if len(args) != 7:
        return None
    rev, focus, aim, ref, follow, look_at, overridden = args
    if not all(isinstance(v, int) for v in (rev, follow, look_at, overridden)) or not all(isinstance(k, str) for k in (focus, aim, ref)):
        return None
    return Report(rev, Roles(focus, aim, ref, follow, look_at), overridden)


class RoleSync:
    """Keeps Blender's roles and the phone's in step. Call ``local`` with Blender's roles every step, ``message`` for the
    datagram to send, ``report`` with each new report from the phone, and ``mirrored`` once its changes are written."""

    def __init__(self, clock: Callable[[], float] = time.perf_counter):
        self._clock = clock
        self.rev = 1
        self._local: Optional[Roles] = None
        self._pending: Dict[str, float] = {}

    @property
    def roles(self) -> Roles:
        return self._local or Roles()

    def local(self, roles: Roles) -> None:
        """Blender's roles now. A slot that changed since the last call (and not by ``mirrored``) is the artist's change."""
        now = self._clock()
        if self._local is not None:
            for slot in SLOTS:
                if roles.get(slot) != self._local.get(slot):
                    self._pending[slot] = now
        self._local = roles

    def send_again(self) -> None:
        """"Send roles to phone": a new rev, so the phone gives every role back to Blender."""
        self.rev += 1
        now = self._clock()
        for slot in SLOTS:
            self._pending[slot] = now

    def message(self) -> bytes:
        r = self.roles
        return ml.encode_roles(self.rev, r.focus, r.aim, r.ref, r.ref_follow, r.look_at)

    def pending(self, slot: str) -> bool:
        since = self._pending.get(slot)
        return since is not None and self._clock() - since < PENDING_SECONDS

    def report(self, rep: Report, mirror: bool) -> Dict[str, object]:
        """Takes a report in; returns the slots to write into Blender (empty unless ``mirror``): those the operator set on the
        phone that Blender has not just changed, and that differ from Blender's."""
        if rep.rev != self.rev:
            return {}
        for slot in SLOTS:
            if not rep.is_overridden(slot):
                self._pending.pop(slot, None)  # the phone follows Blender's value here: nothing is waiting any more
        if not mirror:
            return {}
        local = self.roles
        out: Dict[str, object] = {}
        for slot in SLOTS:
            if not rep.is_overridden(slot) or self.pending(slot):
                continue
            if slot == LOOK_AT and local.look_at < 0:
                continue  # Blender leaves the strength to the phone: nothing to mirror
            value = rep.roles.get(slot)
            if value != local.get(slot):
                out[slot] = value
        return out

    def mirrored(self, changes: Dict[str, object]) -> None:
        """The changes ``report`` returned are now Blender's: take them as the local roles without counting them as the artist's."""
        if changes:
            self._local = replace(self.roles, **changes)

    def differs(self, rep: Optional[Report]) -> Dict[str, object]:
        """For the panel: the slots where the phone has something other than Blender (the operator's choices), slot -> value."""
        if rep is None:
            return {}
        local = self.roles
        return {s: rep.roles.get(s) for s in SLOTS if rep.is_overridden(s) and rep.roles.get(s) != local.get(s)}
