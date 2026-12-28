# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TechStory LTD
"""The Camera Link tab in the 3D viewport sidebar, and its operators."""
import textwrap

import bpy

from . import markers, playback, runtime
from . import markerlink as ml
from . import rolesync

ROLE_ICONS = {"FOCUS": "HIDE_OFF", "AIM": "PIVOT_CURSOR", "REF": "ORIENTATION_PARENT"}
ROLE_LABELS = {"FOCUS": "Focus", "AIM": "Aim", "REF": "Ref"}


def _wrapped(layout, text, icon, width=34):
    """A label that wraps: Blender cuts a long label off with an ellipsis, and the sidebar is narrow."""
    column = layout.column(align=True)  # aligned: the lines of one message sit close together
    for i, line in enumerate(textwrap.wrap(text, width) or [""]):
        column.label(text=line, icon=icon if i == 0 else "NONE")


class TRACKER_LINK_OT_start(bpy.types.Operator):
    bl_idname = "tracker_link.start"
    bl_label = "Start"
    bl_description = "Listen for the phone's OSC stream and drive the camera"

    def execute(self, context):
        error = runtime.start(context.scene)
        if error:
            self.report({"ERROR"}, error)
            return {"CANCELLED"}
        return {"FINISHED"}


class TRACKER_LINK_OT_stop(bpy.types.Operator):
    bl_idname = "tracker_link.stop"
    bl_label = "Stop"
    bl_description = "Stop listening. The camera stays where it is"

    def execute(self, context):
        runtime.stop()
        return {"FINISHED"}


class TRACKER_LINK_OT_zero(bpy.types.Operator):
    bl_idname = "tracker_link.zero"
    bl_label = "Zero"
    bl_description = (
        "Make the phone's current pose the start point: the camera goes to the Origin object (or the world origin), "
        "looking along its +Y, and follows the phone's motion from there"
    )

    def execute(self, context):
        error = runtime.zero(context.scene)
        if error:
            self.report({"WARNING"}, error)
            return {"CANCELLED"}
        return {"FINISHED"}


class TRACKER_LINK_OT_clear_zero(bpy.types.Operator):
    bl_idname = "tracker_link.clear_zero"
    bl_label = "Clear zero"
    bl_description = "Go back to the phone's own position and heading, as sent"

    def execute(self, context):
        runtime.clear_zero()
        return {"FINISHED"}


class TRACKER_LINK_OT_record(bpy.types.Operator):
    bl_idname = "tracker_link.record"
    bl_label = "Record"
    bl_description = (
        "Start playback and key the camera's position, rotation and lens on every frame, shifted back by the latency "
        "so the take matches the real motion. Each take is a new action; earlier takes stay in the Action Editor. "
        "Same as the phone's record button"
    )

    def execute(self, context):
        error = runtime.start_recording(context.scene)
        if error:
            self.report({"WARNING"}, error)
            return {"CANCELLED"}
        if not playback.is_playing():
            note = playback.play()
            if note:
                runtime.stop_recording()
                self.report({"WARNING"}, note)
                return {"CANCELLED"}
        return {"FINISHED"}


class TRACKER_LINK_OT_stop_recording(bpy.types.Operator):
    bl_idname = "tracker_link.stop_recording"
    bl_label = "Stop recording"
    bl_description = "End the take and stop playback. Same as the phone's stop button"

    def execute(self, context):
        runtime.stop_recording()  # the frames already passed are keyed over the next fraction of a second
        if playback.is_playing():
            playback.stop()
        return {"FINISHED"}


class TRACKER_LINK_OT_use_take(bpy.types.Operator):
    bl_idname = "tracker_link.use_take"
    bl_label = "Use take"
    bl_description = "Put this take on the camera: its motion and its lens. The take that was on it stays in the list"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    number: bpy.props.IntProperty()

    def execute(self, context):
        error = runtime.use_take(context.scene, self.number)
        if error:
            self.report({"WARNING"}, error)
            return {"CANCELLED"}
        return {"FINISHED"}


class TRACKER_LINK_OT_delete_take(bpy.types.Operator):
    bl_idname = "tracker_link.delete_take"
    bl_label = "Delete take"
    bl_description = "Remove this take's animation from the file (Ctrl+Z brings it back)"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    number: bpy.props.IntProperty()

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        error = runtime.delete_take(context.scene, self.number)
        if error:
            self.report({"WARNING"}, error)
            return {"CANCELLED"}
        return {"FINISHED"}


class TRACKER_LINK_OT_preview_dof(bpy.types.Operator):
    bl_idname = "tracker_link.preview_dof"
    bl_label = "Show in Solid view"
    bl_description = (
        "Turn on Viewport Shading > Options > Depth of Field for this 3D view, so the depth of field the camera is "
        "getting shows in Solid shading. (Rendered and Material Preview show it without this.)"
    )

    @classmethod
    def poll(cls, context):
        return context.space_data is not None and context.space_data.type == "VIEW_3D"

    def execute(self, context):
        context.space_data.shading.use_dof = True
        return {"FINISHED"}


class TRACKER_LINK_OT_link_markers(bpy.types.Operator):
    bl_idname = "tracker_link.link_markers"
    bl_label = "Link markers to the phone"
    bl_description = (
        "Send the objects marked as Tracker markers to the phone, so it can aim and focus on them. The phone must have "
        "Settings > Stream > Scene link switched on, and asks you to allow this computer"
    )

    def execute(self, context):
        error = runtime.link_markers(context.scene)
        if error:
            self.report({"WARNING"}, error)
            return {"CANCELLED"}
        return {"FINISHED"}


class TRACKER_LINK_OT_unlink_markers(bpy.types.Operator):
    bl_idname = "tracker_link.unlink_markers"
    bl_label = "Unlink"
    bl_description = "Stop sending markers. The phone closes its live scene"

    def execute(self, context):
        markers.unlink()
        return {"FINISHED"}


class TRACKER_LINK_OT_update_sizes(bpy.types.Operator):
    bl_idname = "tracker_link.update_marker_sizes"
    bl_label = "Update sizes"
    bl_description = "Measure the markers again. Markers that do not follow the animation keep the size they had when the link started"

    def execute(self, context):
        markers.update_sizes()
        return {"FINISHED"}


class TRACKER_LINK_OT_send_roles(bpy.types.Operator):
    bl_idname = "tracker_link.send_roles"
    bl_label = "Send roles to phone"
    bl_description = "Give every role on the phone back to the ones set here, including those the operator changed on the phone"

    @classmethod
    def poll(cls, context):
        return markers.is_linked()

    def execute(self, context):
        markers.send_roles_again()
        return {"FINISHED"}


class TRACKER_LINK_OT_mark_selected(bpy.types.Operator):
    bl_idname = "tracker_link.mark_selected"
    bl_label = "Mark selected"
    bl_description = "Make the selected objects Tracker markers"

    def execute(self, context):
        for obj in context.selected_objects:
            obj.tracker_marker.enabled = True
        return {"FINISHED"}


class TRACKER_LINK_OT_unmark_selected(bpy.types.Operator):
    bl_idname = "tracker_link.unmark_selected"
    bl_label = "Unmark selected"
    bl_description = "Stop sending the selected objects as markers"

    def execute(self, context):
        for obj in context.selected_objects:
            obj.tracker_marker.enabled = False
        return {"FINISHED"}


_bone_choices = []  # the enum items must outlive the callback that returns them


def _unmarked_bones(self, context):
    obj = context.object
    _bone_choices.clear()
    if obj is not None and obj.type == "ARMATURE":
        used = {item.bone for item in obj.tracker_bones}
        _bone_choices.extend((b.name, b.name, "") for b in obj.data.bones if b.name not in used)
    return _bone_choices


class TRACKER_LINK_OT_pick_bone(bpy.types.Operator):
    bl_idname = "tracker_link.pick_bone"
    bl_label = "Pick a bone"
    bl_description = "Search the armature's bones and send the one you choose as a marker: any bone, a hand, a foot, a prop's joint"
    bl_property = "bone"

    bone: bpy.props.EnumProperty(name="Bone", description="The bone to send", items=_unmarked_bones)

    @classmethod
    def poll(cls, context):
        return context.object is not None and context.object.type == "ARMATURE"

    def invoke(self, context, _event):
        context.window_manager.invoke_search_popup(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        if not self.bone:
            self.report({"INFO"}, "Every bone is a marker already")
            return {"CANCELLED"}
        _add_bone(context.object, self.bone)
        return {"FINISHED"}


def selected_bone_names(obj):
    """The names of the selected bones of an armature object. Where the selection lives depends on the Blender version
    (a flag of the pose bone from 5.0, of the bone before) and on the mode (Edit Mode has its own bones)."""
    if obj.mode == "EDIT":
        return [b.name for b in obj.data.edit_bones if b.select]
    if "select" in bpy.types.PoseBone.bl_rna.properties:
        return [pb.name for pb in obj.pose.bones if pb.select]
    return [b.name for b in obj.data.bones if b.select]


class TRACKER_LINK_OT_add_selected_bones(bpy.types.Operator):
    bl_idname = "tracker_link.add_selected_bones"
    bl_label = "Add selected bones"
    bl_description = "Send the bones selected in Pose Mode (or Edit Mode) as markers, one each"

    @classmethod
    def poll(cls, context):
        return context.object is not None and context.object.type == "ARMATURE"

    def execute(self, context):
        obj = context.object
        names = selected_bone_names(obj)
        active = obj.data.bones.active
        if active is not None and active.name not in names:
            names.append(active.name)
        if not names:
            self.report({"WARNING"}, "Select bones in Pose Mode first, or use Pick a bone")
            return {"CANCELLED"}
        for name in names:
            _add_bone(obj, name)
        return {"FINISHED"}


class TRACKER_LINK_OT_remove_bone_marker(bpy.types.Operator):
    bl_idname = "tracker_link.remove_bone_marker"
    bl_label = "Remove"
    bl_description = "Stop sending this bone"

    index: bpy.props.IntProperty()

    def execute(self, context):
        obj = context.object
        if obj is not None and 0 <= self.index < len(obj.tracker_bones):
            obj.tracker_bones.remove(self.index)
        return {"FINISHED"}


def _add_bone(obj, name):
    for item in obj.tracker_bones:
        if item.bone == name:
            return item
    item = obj.tracker_bones.add()
    item.bone = name
    return item


SHAPE_ICONS = {"BOX": "MESH_CUBE", "SPHERE": "MESH_UVSPHERE", "CAPSULE": "MESH_CAPSULE", "POINT": "EMPTY_AXIS"}


class TRACKER_LINK_PT_main(bpy.types.Panel):
    bl_label = "Camera Motion Link"
    bl_idname = "TRACKER_LINK_PT_main"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Camera Link"

    def draw(self, context):
        layout = self.layout
        s = context.scene.tracker_link
        running = runtime.is_running()

        # The status always takes two lines, so the Start / Stop button below never moves when the
        # second line (the smoothing hint) comes and goes from one redraw to the next.
        st = runtime.status() if running else None
        hint = None
        if running and st is not None:
            if st.seconds_since_pose is None:
                layout.label(text="Listening on port %d" % s.port, icon="TIME")
            elif st.seconds_since_pose > 0.5:
                layout.label(text="No signal", icon="ERROR")
            else:
                layout.label(
                    text="Receiving %d Hz, jitter %.0f ms" % (st.poses_per_second, st.spread_ms), icon="CHECKMARK"
                )
                if st.latency_ms is not None:
                    # Clock sync with the phone: capture on the phone to arrival here.
                    layout.label(text="Arrives %.0f ms after capture (clock \u00b1%.1f ms)" % (st.latency_ms, st.clock_uncertainty_ms or 0.0), icon="TIME")
                smooth = runtime.smooth_fraction()
                if smooth is not None and smooth < 0.9:
                    hint = "Smooth %d%%: raise Latency" % round(smooth * 100)
            if runtime.playing_take(context.scene):
                hint = "Playing the camera's keys, not the phone"
        else:
            layout.label(text="Stopped", icon="RADIOBUT_OFF")
        if hint:
            layout.label(text=hint, icon="INFO")
        else:
            layout.label(text="", icon="BLANK1")
        if running and st is not None:
            layout.operator("tracker_link.stop", icon="PAUSE")
        else:
            layout.operator("tracker_link.start", icon="PLAY")
        if runtime.message():
            _wrapped(layout, runtime.message(), "ERROR")
        if runtime.last_command():
            layout.label(text="Last button: %s" % runtime.last_command(), icon="DOT")

        # What to type into the phone.
        if s.listen_on == "NETWORK":
            found = runtime.addresses()
            if found:
                layout.label(text="Phone Target IP: %s" % found[0], icon="URL")
                if len(found) > 1:
                    _wrapped(layout, "Other addresses: %s" % ", ".join(found[1:]), "NONE")
            else:
                layout.label(text="This computer's address: looking up", icon="URL")
        else:
            layout.label(text="This computer only", icon="URL")
        for icon, text in runtime.connection_hints(context.scene):
            _wrapped(layout, text, icon)

        col = layout.column(align=True)
        col.enabled = not running
        col.prop(s, "port")
        col.prop(s, "listen_on", expand=True)
        col.prop(s, "reference_local")
        layout.prop(s, "camera_id")
        layout.prop(s, "target")
        layout.prop(s, "latency_ms")
        layout.prop(s, "origin")
        layout.prop(s, "accept_commands")

        row = layout.row(align=True)
        row.operator("tracker_link.zero")
        row.operator("tracker_link.clear_zero")
        if runtime.zero_active():
            layout.label(text="Zero active: relative to the origin", icon="PINNED")


class TRACKER_LINK_PT_recording(bpy.types.Panel):
    bl_label = "Recording"
    bl_idname = "TRACKER_LINK_PT_recording"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Camera Link"
    bl_parent_id = "TRACKER_LINK_PT_main"

    def draw(self, context):
        layout = self.layout
        if not runtime.is_running():
            layout.label(text="Start the receiver to record", icon="INFO")
            return
        s = context.scene.tracker_link
        active, keys, first, last = runtime.recording_info()
        phase = runtime.recording_phase()
        if phase == "recording":
            if keys:
                layout.label(text="Recording: %d frames (%d to %d)" % (keys, first, last), icon="REC")
            else:
                layout.label(text="Recording: waiting for the playhead", icon="REC")
            layout.operator("tracker_link.stop_recording", icon="SNAP_FACE")
        elif phase == "finishing":
            layout.label(text="Finishing the take: %d frames" % keys, icon="TIME")
        else:
            layout.operator("tracker_link.record", icon="REC")
            if runtime.notice():
                _wrapped(layout, runtime.notice(), "INFO")
            layout.label(text="Keys the camera while Blender plays")
        layout.prop(s, "record_sync_ms")


MAX_TAKES_SHOWN = 12


class TRACKER_LINK_PT_takes(bpy.types.Panel):
    bl_label = "Takes"
    bl_idname = "TRACKER_LINK_PT_takes"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Camera Link"
    bl_parent_id = "TRACKER_LINK_PT_recording"

    def draw(self, context):
        layout = self.layout
        takes = runtime.takes(context.scene)
        if not takes:
            layout.label(text="Each Record makes a take here", icon="INFO")
            return
        layout.enabled = runtime.recording_phase() == "idle"
        column = layout.column(align=True)
        for number, frames, current in takes[:MAX_TAKES_SHOWN]:
            row = column.row(align=True)
            text = "Take %d" % number
            if frames is not None:
                text += "   frames %d to %d" % frames
            use = row.operator("tracker_link.use_take", text=text, icon="CHECKMARK" if current else "ACTION",
                               depress=current)
            use.number = number
            row.operator("tracker_link.delete_take", text="", icon="X").number = number
        if len(takes) > MAX_TAKES_SHOWN:
            layout.label(text="%d older takes are in the Action Editor" % (len(takes) - MAX_TAKES_SHOWN))


class TRACKER_LINK_PT_lens(bpy.types.Panel):
    bl_label = "Lens"
    bl_idname = "TRACKER_LINK_PT_lens"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Camera Link"
    bl_parent_id = "TRACKER_LINK_PT_main"

    def draw(self, context):
        s = context.scene.tracker_link
        layout = self.layout
        layout.prop(s, "drive_sensor")
        layout.prop(s, "drive_focal_length")
        layout.prop(s, "drive_dof")

        st = runtime.status() if runtime.is_running() else None
        if st is None:
            return
        lens = st.lens
        if lens is None:
            layout.label(text="Waiting for lens info from the app", icon="TIME")
            return
        applied = runtime.lens_applied()
        col = layout.column(align=True)
        if s.drive_sensor and applied.sensor_width_mm is not None:
            col.label(
                text="Sensor: %.2f x %.2f mm" % (applied.sensor_width_mm, applied.sensor_height_mm), icon="CHECKMARK"
            )
            render = context.scene.render
            sensor_aspect = applied.sensor_width_mm / applied.sensor_height_mm
            render_aspect = render.resolution_x / max(render.resolution_y, 1)
            if abs(render_aspect / sensor_aspect - 1.0) > 0.01:
                col.label(text="Render %.2f:1 differs from sensor %.2f:1" % (render_aspect, sensor_aspect), icon="ERROR")
        rows = (
            ("Zoom", s.drive_focal_length, lens.zoom_calibrated, applied.focal_mm, "%.1f mm"),
            ("Focus", s.drive_dof, lens.focus_calibrated, applied.focus_distance, "%.2f"),
            ("Iris", s.drive_dof, lens.iris_calibrated, applied.fstop, "f/%.1f"),
        )
        for name, wanted, calibrated, value, fmt in rows:
            if not wanted:
                continue
            if not calibrated:
                col.label(text="%s: not calibrated in the app" % name, icon="INFO")
            elif value is not None:
                col.label(text="%s: %s" % (name, fmt % value), icon="CHECKMARK")
        target = s.target
        if s.drive_dof and target is not None and target.type == "CAMERA" and target.data.dof.focus_object is not None:
            col.label(text="The camera's focus object overrides the distance", icon="ERROR")
        if s.drive_dof:
            col.label(text="Visible in Rendered or Material", icon="INFO")
            col.label(text="Preview. In Solid, use the button:")
            col.operator("tracker_link.preview_dof")


class TRACKER_LINK_PT_mapping(bpy.types.Panel):
    bl_label = "Axes and units"
    bl_idname = "TRACKER_LINK_PT_mapping"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Camera Link"
    bl_parent_id = "TRACKER_LINK_PT_main"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        s = context.scene.tracker_link
        layout = self.layout
        unit_words, per_unit = runtime.stream_units(context.scene)
        layout.label(text="Stream: %s" % unit_words)
        layout.label(text="1 stream unit = %g Blender units" % per_unit)
        layout.prop(s, "position_scale")
        row = layout.row(align=True)
        row.prop(s, "flip_x", toggle=True)
        row.prop(s, "flip_y", toggle=True)
        row.prop(s, "flip_z", toggle=True)
        row = layout.row(align=True)
        row.prop(s, "invert_pan", toggle=True)
        row.prop(s, "invert_tilt", toggle=True)
        row.prop(s, "invert_roll", toggle=True)


class TRACKER_LINK_PT_markers(bpy.types.Panel):
    bl_label = "Scene markers"
    bl_idname = "TRACKER_LINK_PT_markers"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Camera Link"
    bl_parent_id = "TRACKER_LINK_PT_main"

    def draw(self, context):
        layout = self.layout
        s = context.scene.tracker_link
        found = markers.sources(context.scene)
        if markers.is_linked():
            icon, text = runtime.marker_phone_line()
            _wrapped(layout, text, icon)
            dest = markers.destination()
            if dest is not None:
                layout.label(text="Sending %d to %s:%d" % (markers.marker_count(), dest[0], dest[1]), icon="EXPORT")
            row = layout.row(align=True)
            row.operator("tracker_link.unlink_markers", icon="PAUSE")
            row.operator("tracker_link.update_marker_sizes", icon="FILE_REFRESH")
        else:
            if not runtime.is_running():
                layout.label(text="Start the receiver to link markers", icon="INFO")
            layout.operator("tracker_link.link_markers", icon="LINKED")
        if markers.message():
            _wrapped(layout, markers.message(), "ERROR")
        col = layout.column()
        col.enabled = not markers.is_linked()
        col.prop(s, "link_port")

        row = layout.row(align=True)
        row.operator("tracker_link.mark_selected", icon="ADD")
        row.operator("tracker_link.unmark_selected", icon="REMOVE")
        if not found:
            _wrapped(
                layout, "No markers yet. Select objects and press Mark selected, or put them in a collection named "
                "Tracker Markers.", "INFO",
            )
            return
        box = layout.box()
        for name, kind, _item, st in found[:16]:
            if kind == "COLLECTION":
                icon = "OUTLINER_COLLECTION"
            elif kind == "BONE":
                icon = "BONE_DATA"
            else:
                icon = SHAPE_ICONS.get(st.shape, "DOT")
            row = box.row()
            row.label(text=name, icon=icon)
            roles = [r for r in ("FOCUS", "AIM", "REF") if r in markers.roles_of(st)]
            if roles:
                row.label(text=" + ".join(ROLE_LABELS[r] for r in roles), icon=ROLE_ICONS[roles[0]])
        if len(found) > 16:
            _wrapped(layout, "Only the first 16 are sent.", "ERROR")
        _draw_roles(layout, context.scene)


def _draw_roles(layout, scene):
    """The roles the phone is given, and what the phone has."""
    s = scene.tracker_link
    box = layout.box()
    box.label(text="Roles on the phone", icon="ORIENTATION_PARENT")
    col = box.column()
    col.use_property_split = True
    col.use_property_decorate = False
    col.prop(s, "ref_follow")
    row = col.row(heading="Look-at")
    row.prop(s, "set_look_at", text="")
    sub = row.row()
    sub.active = s.set_look_at
    sub.prop(s, "look_at", text="")
    col.prop(s, "mirror_phone")
    if not markers.is_linked():
        box.label(text="Give a marker a Role in its Tracker marker panel", icon="INFO")
        return
    report, differs = markers.phone_roles()
    if report is None:
        _wrapped(box, "The phone reports its roles while its Live scene shows and it streams OSC here.", "TIME")
    elif differs:
        names = {rolesync.FOCUS: "Focus", rolesync.AIM: "Aim", rolesync.REF: "Ref", rolesync.FOLLOW: "Ref follow", rolesync.LOOK_AT: "Look-at"}
        for slot, value in differs.items():
            if slot == rolesync.FOLLOW:
                shown = "Position + heading" if value == ml.REF_FOLLOW["HEADING"] else "Position"
            elif slot == rolesync.LOOK_AT:
                shown = "%d %%" % value
            else:
                shown = value or "none"
            box.label(text="Phone: %s = %s (set on phone)" % (names[slot], shown), icon="INFO")
    else:
        box.label(text="The phone has these roles", icon="CHECKMARK")
    box.operator("tracker_link.send_roles", icon="EXPORT")


def _draw_marker_settings(layout, st, kind="OBJECT"):
    layout.use_property_split = True
    layout.use_property_decorate = False
    layout.prop(st, "shape")
    if st.shape != "POINT":
        if kind == "ARMATURE":
            layout.label(text="Sized by the meshes on the skeleton,")
            layout.label(text="measured again every step")
        elif kind == "OBJECT":
            layout.prop(st, "size_source")
            if st.size_source == "TYPED":
                layout.prop(st, "size")
            else:
                layout.prop(st, "bounds")
                layout.prop(st, "live_size")
        else:
            layout.label(text="Sized by everything in the collection", icon="INFO")
    layout.prop(st, "color")
    layout.prop(st, "anchor")
    _draw_role_toggles(layout, st)


def _draw_role_toggles(layout, st):
    """Focus, Aim and Ref as three switches: any combination on one marker, or none (one marker per role)."""
    split = layout.split(factor=0.3)
    split.label(text="Roles")
    row = split.row(align=True)
    for flag, prop in (("FOCUS", "role_focus"), ("AIM", "role_aim"), ("REF", "role_ref")):
        row.prop(st, prop, toggle=True, icon=ROLE_ICONS[flag])


class TRACKER_LINK_PT_object_marker(bpy.types.Panel):
    bl_label = "Tracker marker"
    bl_idname = "TRACKER_LINK_PT_object_marker"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "object"

    @classmethod
    def poll(cls, context):
        return context.object is not None

    def draw_header(self, context):
        self.layout.prop(context.object.tracker_marker, "enabled", text="")

    def draw(self, context):
        obj = context.object
        st = obj.tracker_marker
        self.layout.active = st.enabled
        _draw_marker_settings(self.layout, st, "ARMATURE" if obj.type == "ARMATURE" else "OBJECT")
        if (
            st.enabled and st.shape != "POINT" and st.size_source == "AUTO"
            and obj.type not in markers.GEOMETRY_TYPES and obj.type != "ARMATURE"
        ):
            _wrapped(self.layout, "This object has no geometry to measure: pick Point, or type a size.", "ERROR")


class TRACKER_LINK_PT_bone_markers(bpy.types.Panel):
    bl_label = "Bone markers"
    bl_idname = "TRACKER_LINK_PT_bone_markers"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "object"
    bl_parent_id = "TRACKER_LINK_PT_object_marker"

    @classmethod
    def poll(cls, context):
        return context.object is not None and context.object.type == "ARMATURE"

    def draw(self, context):
        layout = self.layout
        obj = context.object
        row = layout.row(align=True)
        row.operator("tracker_link.pick_bone", text="Pick a bone...", icon="BONE_DATA")
        row.operator("tracker_link.add_selected_bones", icon="ADD")
        for i, item in enumerate(obj.tracker_bones):
            box = layout.box()
            row = box.row(align=True)
            row.prop_search(item, "bone", obj.data, "bones", text="")
            row.operator("tracker_link.remove_bone_marker", text="", icon="X").index = i
            box.prop(item, "shape")
            if item.shape == "SPHERE":
                box.prop(item, "diameter")
            box.prop(item, "along")
            box.prop(item, "color")
            _draw_role_toggles(box, item)
            if item.bone and item.bone not in obj.data.bones:
                box.label(text="No such bone", icon="ERROR")
        if obj.tracker_bones:
            layout.label(text="Sent as %s/<bone>" % obj.name[:12], icon="INFO")


class TRACKER_LINK_PT_collection_marker(bpy.types.Panel):
    bl_label = "Tracker marker"
    bl_idname = "TRACKER_LINK_PT_collection_marker"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "collection"

    @classmethod
    def poll(cls, context):
        return context.collection is not None and context.collection != context.scene.collection

    def draw_header(self, context):
        self.layout.prop(context.collection.tracker_marker, "enabled", text="")

    def draw(self, context):
        st = context.collection.tracker_marker
        self.layout.active = st.enabled
        _draw_marker_settings(self.layout, st, "COLLECTION")


classes = (
    TRACKER_LINK_OT_link_markers,
    TRACKER_LINK_OT_unlink_markers,
    TRACKER_LINK_OT_update_sizes,
    TRACKER_LINK_OT_send_roles,
    TRACKER_LINK_OT_mark_selected,
    TRACKER_LINK_OT_unmark_selected,
    TRACKER_LINK_OT_pick_bone,
    TRACKER_LINK_OT_add_selected_bones,
    TRACKER_LINK_OT_remove_bone_marker,
    TRACKER_LINK_OT_start,
    TRACKER_LINK_OT_stop,
    TRACKER_LINK_OT_zero,
    TRACKER_LINK_OT_clear_zero,
    TRACKER_LINK_OT_record,
    TRACKER_LINK_OT_stop_recording,
    TRACKER_LINK_OT_use_take,
    TRACKER_LINK_OT_delete_take,
    TRACKER_LINK_OT_preview_dof,
    TRACKER_LINK_PT_main,
    TRACKER_LINK_PT_recording,
    TRACKER_LINK_PT_takes,
    TRACKER_LINK_PT_lens,
    TRACKER_LINK_PT_mapping,
    TRACKER_LINK_PT_markers,
    TRACKER_LINK_PT_object_marker,
    TRACKER_LINK_PT_bone_markers,
    TRACKER_LINK_PT_collection_marker,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
