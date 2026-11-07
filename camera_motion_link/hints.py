# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""What to tell the user when the phone's stream does not arrive. Pure Python, no bpy.

Most failed first connections are one of a handful of mistakes, and the receiver can tell several of them apart: poses
arrive but from another camera ID; something arrives on the port that is not the tracker's OSC (the phone is still on
FreeD or WebSocket); or nothing arrives at all. `connection_hints` picks the lines that apply, as (icon, text) pairs for
the panel to show.
"""

ERROR = "ERROR"
INFO = "INFO"
NONE = "NONE"

WAIT_SECONDS = 5.0  # how long after Start before "nothing yet" is worth saying
STALE_SECONDS = 2.0  # a stream silent for this long has stopped


def connection_hints(
    *, running, running_seconds, poses_total, seconds_since_pose, bad_datagrams, other_camera_id, camera_filter,
    port, addresses, listen_on_local,
):
    """Lines for the panel, or [] when there is nothing to say (not running, still waiting, or a healthy stream)."""
    if not running:
        return []
    if seconds_since_pose is not None and seconds_since_pose <= STALE_SECONDS:
        return []  # poses are arriving

    lines = []
    if listen_on_local:
        lines.append((ERROR, "Listening on this computer only: a phone cannot reach it. Set Listen on to Local network."))

    # Poses that are clearly arriving, with another camera ID, are the likeliest mistake and need no waiting to name.
    if other_camera_id is not None:
        lines.append((ERROR, "The phone is sending camera ID %d, but this listens for %d. Change the Camera ID here, "
                             "or set it to -1 to accept any." % (other_camera_id, camera_filter)))
        return lines

    # It was working and has gone quiet. (seconds_since_pose is None again right after the Camera ID is changed.)
    if poses_total > 0 and seconds_since_pose is not None:
        return lines + [
            (ERROR, "The stream has stopped."),
            (NONE, "Is the phone still streaming, and on the same Wi-Fi?"),
        ]

    if running_seconds < WAIT_SECONDS:
        return lines  # still waiting; only the this-computer-only warning, which is certain, is already in it

    if bad_datagrams > 0:
        lines.append((ERROR, "Data is arriving on port %d, but it is not the tracker's OSC. On the phone set the "
                             "Protocol to OSC (FreeD and WebSocket do not work here)." % port))
        return lines

    target = addresses[0] if addresses else "this computer's address"
    lines.append((INFO, "Nothing has arrived yet. Check:"))
    lines.append((NONE, "- the phone and this computer are on the same Wi-Fi"))
    lines.append((NONE, "- on the phone: Protocol OSC, Target IP %s, Port %d, and streaming started" % (target, port)))
    lines.append((NONE, "- the firewall lets Blender receive (Windows asks when you first press Start)"))
    return lines
