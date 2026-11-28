# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""Scene settings. They save with the .blend; the running receiver does not."""
import bpy
from bpy.app.handlers import persistent
from bpy.props import (
    BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty, PointerProperty,
    StringProperty,
)


def _is_camera(self, obj):
    return obj.type == "CAMERA"


class TrackerLinkSettings(bpy.types.PropertyGroup):
    port: IntProperty(
        name="Port", description="UDP port to listen on: the app's Target Port",
        default=4000, min=1024, max=65535,
    )
    listen_on: EnumProperty(
        name="Listen on", description="Which networks the receiver accepts the phone's packets from",
        items=(
            ("NETWORK", "Local network", "Accept packets from other devices on the network: the phone. Windows may "
                                         "ask once whether Blender may receive them"),
            ("LOCAL", "This computer only", "Accept packets only from programs on this computer. A phone cannot reach it"),
        ),
        default="NETWORK",
    )
    camera_id: IntProperty(
        name="Camera ID", description="Only use packets from this camera ID (the app's Camera ID). -1 accepts any",
        default=1, min=-1, max=255,
    )
    target: PointerProperty(
        name="Camera", description="The camera object to drive. Empty: the scene camera when you press Start",
        type=bpy.types.Object, poll=_is_camera,
    )
    origin: PointerProperty(
        name="Origin", description=(
            "Where Zero puts the camera: this object's position, with the camera looking along its +Y axis. Empty: "
            "the world origin looking along +Y. Move or rotate it while streaming to re-place the shot"
        ),
        type=bpy.types.Object,
    )
    record_sync_ms: FloatProperty(
        name="Sync offset", description=(
            "Shift a recorded take against the timeline, in milliseconds, to line it up with video or audio. Positive "
            "makes the take later. Frames are already keyed from the phone's capture times at the moment the playhead "
            "was on them; this corrects for a delay Blender cannot know, such as the camera's video pipeline"
        ),
        default=0.0, min=-500.0, max=500.0, precision=0, step=100,
    )
    accept_commands: BoolProperty(
        name="Phone buttons", description=(
            "Let the phone's play, stop, record and frame buttons control Blender's timeline"
        ),
        default=True,
    )
    latency_ms: FloatProperty(
        name="Latency", description=(
            "How far behind real time the camera is shown. A little latency lets the receiver interpolate between "
            "samples and hide Wi-Fi jitter; 0 shows the newest sample at once"
        ),
        default=60.0, min=0.0, max=500.0, precision=0, step=500,
    )

    reference_local: BoolProperty(
        name="Reference-local camera",
        description=("Place the camera relative to this scene's current Ref marker to avoid reference round-trip delay. "
                     "Uses the enclosed world pose for unsupported cases. Restart the receiver after changing"),
        default=True,
    )

    position_scale: FloatProperty(
        name="Position scale", description=(
            "An extra multiplier on the position. The stream is in metres and the add-on already turns them into Blender units "
            "through the scene's Unit Scale, so leave this at 1. The phone's own Space scale is a gain too: set the gain in one place"
        ),
        default=1.0, min=0.0, soft_max=100.0, precision=4,
    )
    flip_x: BoolProperty(name="Flip X", description="Mirror the X position", default=False)
    flip_y: BoolProperty(name="Flip Y", description="Mirror the Y position", default=False)
    flip_z: BoolProperty(name="Flip Z", description="Mirror the Z position", default=False)

    drive_focal_length: BoolProperty(
        name="Focal length", description=(
            "Set the camera's focal length from the lens zoom. Only when the zoom is calibrated in the app "
            "(Settings > Lens); otherwise the value has no physical meaning and is ignored"
        ),
        default=True,
    )
    drive_sensor: BoolProperty(
        name="Sensor size", description=(
            "Set the camera's sensor width and height to the size the app is using (Settings > 3D view > Sensor), so "
            "the focal length gives the same field of view as on the real camera. Match the render resolution's "
            "aspect ratio to the sensor"
        ),
        default=True,
    )
    drive_dof: BoolProperty(
        name="Depth of field", description=(
            "Turn on depth of field and set the focus distance and f-stop from the lens focus and iris, for each "
            "that is calibrated in the app. A focus object set on the camera overrides the distance"
        ),
        default=False,
    )

    invert_pan: BoolProperty(name="Invert pan", description="Reverse the pan direction", default=False)
    invert_tilt: BoolProperty(name="Invert tilt", description="Reverse the tilt direction", default=False)
    invert_roll: BoolProperty(name="Invert roll", description="Reverse the roll direction", default=False)

    link_port: IntProperty(
        name="Phone link port", description=(
            "The UDP port the phone listens on for markers: the app's Settings > Stream > Scene link > Link port. "
            "The phone's address is the one its poses arrive from"
        ),
        default=4001, min=1024, max=65535,
    )
    ref_follow: EnumProperty(
        name="Ref follow", description="What the Ref marker passes on to the phone's camera",
        items=(
            ("POSITION", "Position", "The camera moves with the Ref marker but keeps its own heading: a reference offset"),
            ("HEADING", "Position + heading", "The camera moves and turns with the Ref marker: a camera on a vehicle"),
        ),
        default="POSITION",
    )
    set_look_at: BoolProperty(
        name="Set look-at", description=(
            "Set how far the phone turns the camera toward the Aim marker. Off: the operator chooses on the phone"
        ),
        default=False,
    )
    look_at: IntProperty(
        name="Look-at", description="How far the phone turns the streamed camera toward the Aim marker",
        default=50, min=0, max=100, subtype="PERCENTAGE",
    )
    mirror_phone: BoolProperty(
        name="Mirror the phone", description=(
            "When the operator picks a role on the phone, take it into these markers too, so both ends agree. Off: Blender "
            "keeps its roles and the panel shows what the phone has instead"
        ),
        default=True,
    )


MARKER_ROLES = (
    ("NONE", "None", "No role"),
    ("FOCUS", "Focus", "The phone holds focus on this marker"),
    ("AIM", "Aim", "The phone aims the camera at this marker (as far as the look-at strength)"),
    ("REF", "Ref", "The phone's camera moves from this marker: a reference offset, or a vehicle it rides on"),
)


# The roles as a set per marker: any combination of Focus, Aim and Ref on one marker, one marker per role.
MARKER_ROLE_FLAGS = (
    ("FOCUS", "Focus", "The phone holds focus on this marker"),
    ("AIM", "Aim", "The phone aims the camera at this marker (as far as the look-at strength)"),
    ("REF", "Ref", "The phone's camera moves from this marker: a reference offset, or a vehicle it rides on"),
)


def _roles_changed(self, context):
    """One marker per role: giving this marker a role takes it off any other marker in the scene."""
    mine = set(self.roles)
    if not mine:
        return
    from . import markers  # late: markers imports bpy-side helpers that import this module
    scene = context.scene if context is not None and context.scene is not None else bpy.context.scene
    for _name, _kind, _item, st in markers.sources(scene):
        if st != self:
            theirs = set(st.roles)
            if theirs & mine:
                st.roles = theirs - mine


def _role_toggle(flag, name, description):
    """One role as a switch of its own (on / off, independent of the others) over the marker's Roles set.

    Blender draws an ENUM_FLAG set as buttons where a plain click selects only the one clicked and Shift adds or clears; these switches
    toggle one role each, so any combination, or none, is a click per role. Nothing is stored here: the set stays the single source
    (files, the link and `_roles_changed`'s one marker per role read and write `roles`)."""

    def get(self):
        return flag in self.roles

    def set_(self, value):
        roles = set(self.roles)
        if value:
            roles.add(flag)
        else:
            roles.discard(flag)
        self.roles = roles  # runs _roles_changed: the role comes off any other marker

    return BoolProperty(name=name, description=description, get=get, set=set_, options={"SKIP_SAVE"})


MARKER_COLORS = (
    ("0", "Orange", ""), ("1", "Blue", ""), ("2", "Green", ""), ("3", "Purple", ""),
    ("4", "Yellow", ""), ("5", "Red", ""), ("6", "White", ""), ("7", "Teal", ""),
)


class TrackerMarkerSettings(bpy.types.PropertyGroup):
    """An object (or a collection) that is sent to the phone as a marker: a shape to look at or focus on."""
    enabled: BoolProperty(
        name="Tracker marker", description="Send this to the phone as a marker, while the marker link is on", default=False,
    )
    shape: EnumProperty(
        name="Shape", description="How the phone draws it and what its size is taken from",
        items=(
            ("BOX", "Box", "A box the size of the bounding box, standing on the bottom of the bounds and turned with the object"),
            ("SPHERE", "Sphere", "A ball as wide as the longest side of the bounds, round their middle"),
            ("CAPSULE", "Capsule", "A person stand-in: the height of the bounds, as wide as the wider of their width and depth"),
            ("POINT", "Point", "A cross at the object's origin: an Empty, a light, a camera"),
        ),
        default="BOX",
    )
    size_source: EnumProperty(
        name="Size", description="Where the size comes from",
        items=(
            ("AUTO", "From the object", "The bounding box of the object, with its scale. Empties, cameras and lights have no bounds"),
            ("TYPED", "Typed", "A size you type, centred on the object's origin"),
        ),
        default="AUTO",
    )
    size: FloatVectorProperty(
        name="Width, depth, height", description="The size in metres (a sphere uses the largest, a capsule the wider of width and depth)",
        size=3, default=(0.6, 0.4, 1.8), min=0.05, max=20.0, unit="LENGTH",
    )
    live_size: BoolProperty(
        name="Follow the animation", description=(
            "Measure the bounds again as the object moves, so the size follows the animation. Off: measured once when the link "
            "starts (or on Update sizes) and kept rigidly on the object, which is steadier for a walking character"
        ),
        default=False,
    )
    bounds: EnumProperty(
        name="Bounds", description="Which box to take round the object",
        items=(
            ("AUTO", "Auto", "The object's own bounds, unless it is tilted more than 5 degrees: then the box round it in world axes"),
            ("OBJECT", "Object", "The object's own bounds and heading, always"),
            ("WORLD", "World", "The box round the object in world axes, no heading"),
        ),
        default="AUTO",
    )
    color: EnumProperty(name="Colour", description="The marker's colour on the phone", items=MARKER_COLORS, default="0")
    anchor: EnumProperty(
        name="Aim point", description="Where inside the marker the phone's Focus and Aim point",
        items=(("BASE", "Base", "The bottom"), ("CENTRE", "Centre", "The middle"), ("TOP", "Top", "The top: a head")),
        default="CENTRE",
    )
    roles: EnumProperty(
        name="Roles", description=(
            "What the phone does with this marker: Focus, Aim and Ref in any combination; one marker per role"
        ),
        items=MARKER_ROLE_FLAGS, options={"ENUM_FLAG"}, default=set(), update=_roles_changed,
    )
    role_focus: _role_toggle("FOCUS", "Focus", MARKER_ROLE_FLAGS[0][2])
    role_aim: _role_toggle("AIM", "Aim", MARKER_ROLE_FLAGS[1][2])
    role_ref: _role_toggle("REF", "Ref", MARKER_ROLE_FLAGS[2][2])
    role: EnumProperty(
        name="Role", description="The one role files from before role sets kept; moved into Roles when read (markers.migrate_roles)",
        items=MARKER_ROLES, default="NONE", options={"HIDDEN"},
    )


class TrackerBoneMarker(bpy.types.PropertyGroup):
    """One bone of an armature sent as a marker, keyed `Object/bone`: a head to aim at, a hand to follow."""
    bone: StringProperty(name="Bone", description="The bone to follow")
    shape: EnumProperty(
        name="Shape", description="How the phone draws it",
        items=(
            ("POINT", "Point", "A cross at the spot on the bone"),
            ("SPHERE", "Sphere", "A ball round the spot on the bone"),
        ),
        default="POINT",
    )
    diameter: FloatProperty(
        name="Diameter", description="The ball's width in metres", default=0.25, min=0.05, max=20.0, unit="LENGTH",
    )
    along: FloatProperty(
        name="Along the bone", description=(
            "Where on the bone the marker sits: 0 at its joint end (the bone's head), 1 at its tail, 0.5 in the middle"
        ),
        default=0.5, min=0.0, max=1.0,
    )
    color: EnumProperty(name="Colour", description="The marker's colour on the phone", items=MARKER_COLORS, default="3")
    roles: EnumProperty(
        name="Roles", description=(
            "What the phone does with this marker: Focus, Aim and Ref in any combination; one marker per role"
        ),
        items=MARKER_ROLE_FLAGS, options={"ENUM_FLAG"}, default=set(), update=_roles_changed,
    )
    role_focus: _role_toggle("FOCUS", "Focus", MARKER_ROLE_FLAGS[0][2])
    role_aim: _role_toggle("AIM", "Aim", MARKER_ROLE_FLAGS[1][2])
    role_ref: _role_toggle("REF", "Ref", MARKER_ROLE_FLAGS[2][2])
    role: EnumProperty(
        name="Role", description="The one role files from before role sets kept; moved into Roles when read (markers.migrate_roles)",
        items=MARKER_ROLES, default="NONE", options={"HIDDEN"},
    )


classes = (TrackerLinkSettings, TrackerMarkerSettings, TrackerBoneMarker)


@persistent
def _migrate_roles_on_load(_dummy=None):
    """A file from before role sets keeps one role per marker in `role`; move them into `roles` as the file opens."""
    from . import markers
    markers.migrate_all()


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    if _migrate_roles_on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_migrate_roles_on_load)
    bpy.types.Scene.tracker_link = PointerProperty(type=TrackerLinkSettings)
    bpy.types.Object.tracker_marker = PointerProperty(type=TrackerMarkerSettings)
    bpy.types.Collection.tracker_marker = PointerProperty(type=TrackerMarkerSettings)
    bpy.types.Object.tracker_bones = CollectionProperty(type=TrackerBoneMarker)


def unregister():
    if _migrate_roles_on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_migrate_roles_on_load)
    del bpy.types.Object.tracker_bones
    del bpy.types.Collection.tracker_marker
    del bpy.types.Object.tracker_marker
    del bpy.types.Scene.tracker_link
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
