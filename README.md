# Camera Motion Link for Blender

Drive a Blender camera live from your phone with the **[Camera Motion Studio](https://play.google.com/store/apps/details?id=com.techstory.livetracker)** app.

The add-on receives the app's OSC stream over your local network and moves a Blender camera in real time: position,
rotation, sensor size, focal length and, if you want it, depth of field (focus distance and f-stop). It can record the
motion as keyframes, the phone's buttons can play, stop and record Blender's timeline, and objects in your scene can be
sent back to the phone as markers to aim at and hold focus on.

* Blender **4.2 LTS or newer** (tested with 4.2 LTS and 5.2 LTS)
* Windows, macOS and Linux: plain Python, no other dependencies
* The **[Camera Motion Studio](https://play.google.com/store/apps/details?id=com.techstory.livetracker)** app on an Android phone, on the same network as the computer

![The camera following the phone](images/04_overview.png)

## Contents

- [Install](#install)
- [Connect the phone](#connect-the-phone)
- [Place the camera with Zero](#place-the-camera-with-zero)
- [Lens and depth of field](#lens-and-depth-of-field)
- [Record a take](#record-a-take)
- [Control the timeline from the phone](#control-the-timeline-from-the-phone)
- [Scene markers](#scene-markers)
- [Panel settings](#panel-settings)
- [If nothing arrives](#if-nothing-arrives)
- [Good to know](#good-to-know)
- [License](#license)

## Install

1. Download `camera_motion_link-<version>.zip` from the [Releases](../../releases) page. Do not unzip it.

   Or build the zip yourself from this repository with Blender 4.2 or newer:

   ```
   blender --command extension build --source-dir camera_motion_link --output-dir dist
   ```

2. In Blender open **Edit > Preferences > Add-ons**, open the drop-down at the top right and choose
   **Install from Disk...**, then pick the zip. (You can also drag the zip onto the Blender window.)

   ![Install from Disk in the Add-ons drop-down](images/00_install_from_disk.png)

3. **Camera Motion Link** is now in the list, switched on. It asks for one permission, **network**: to listen for the
   phone's UDP packets and, only when you link markers, to send markers back to the phone on your local network.

   ![Camera Motion Link in Preferences](images/01_preferences_addon.png)

## Connect the phone

1. In Blender open the 3D viewport sidebar (**N**) and choose the **Camera Link** tab.

   ![The Camera Motion Link panel, stopped](images/02_panel_stopped.png)

   **Phone Target IP** is this computer's address on your network. If the computer has several network adapters, the
   others are listed below it; use the one on the phone's Wi-Fi.

2. On the phone, in [Camera Motion Studio](https://play.google.com/store/apps/details?id=com.techstory.livetracker) open **Settings > Stream** and set:
   * **Protocol**: OSC
   * **Target IP**: the *Phone Target IP* shown in Blender
   * **Port**: the same port as in Blender (default 4000)
   * **Camera ID**: any number (default 1)
   * **Stream rate**: 30 to 60 Hz is plenty
   * **Send mode**: Unicast

3. In Blender set the same **Port** and **Camera ID** (or -1 to accept any), pick the **Camera** to drive (leave it
   empty to use the scene camera) and press **Start**. Keep **Listen on** at *Local network*.

   The first time Blender listens on a port, Windows asks whether to allow it through the firewall: allow it for the
   network the phone is on.

4. Start streaming on the phone. The panel shows the pose rate and the network jitter, and the camera follows the phone.

   ![Receiving](images/03_panel_receiving.png)

5. Look through the camera with **Numpad 0** (or View > Cameras > Active Camera).

   ![The view through the camera](images/05_camera_view.png)

**Latency** is how far behind real time the camera is shown (default 60 ms). The add-on places every pose on the
phone's own clock, so Wi-Fi jitter and late packets do not show in the picture. More latency hides more jitter but adds
lag; 0 shows the newest pose at once. If the panel says *"Smooth 80%: raise Latency"*, raise it.

With Camera Motion Studio 1.6 or newer the panel also shows how long a pose takes from the phone's sensor to Blender, for
example *"Arrives 15 ms after capture"*, and the phone shows the same number on its status line. It is measured; there is
nothing to set up.

## Place the camera with Zero

At first the camera sits at the world origin, wherever the phone started. To put it where you want it:

1. Add an **Empty** where the camera should start and rotate it so its **Y** axis (the green arrow) points where the
   camera should look. Pick it as the **Origin** in the panel.
2. Hold the phone where you want the start of the shot and press **Zero**. The camera jumps to the Origin and from then
   on follows the phone's motion relative to it.

Move or rotate the Origin while streaming to re-place the shot. **Clear zero** goes back to the phone's own position and
heading.

## Lens and depth of field

![The Lens panel](images/section_lens.png)

* **Sensor size** (on by default): the camera's sensor is set to the sensor chosen in the app (Settings > 3D view >
  Sensor, Super 35 unless you changed it), so a focal length gives the same field of view as the real camera. Set the
  render resolution to the same aspect ratio; the panel warns if it differs.
* **Focal length**: the lens zoom sets the camera's focal length.
* **Depth of field** (off by default): the lens focus sets the focus distance, the iris sets the f-stop, and depth of
  field is switched on. If the camera has a *Focus Object*, Blender uses that instead of the distance.

Lens values are used only for channels that are **calibrated in the app** (Settings > Lens); the panel says
*"not calibrated in the app"* otherwise.

**To see depth of field in the viewport**, look through the camera in *Material Preview* or *Rendered* shading. In
*Solid* shading tick *Viewport Shading > Options > Depth of Field* (the **Show in Solid view** button does this).

Without and with depth of field, from a phone at 50 mm, f/1.4, focused at 3 m (the yellow pillar):

![Rendered view, depth of field off](images/06_rendered_no_dof.jpg)

![Rendered view, depth of field on](images/07_rendered_dof.jpg)

## Record a take

Press **Record** in the panel (or the phone's `record` button). Blender starts playing and the camera is keyed on every
frame until the playback range ends, or until you press **Stop recording** (or the phone's `stop`).

![Recording](images/section_recording.png)

The keys go into the camera's action as linear keys on location, rotation and, when they are driven, focal length,
focus distance and f-stop:

![The take in the Dope Sheet](images/13_dopesheet_take.png)

* Each frame is keyed from the phone's pose **at the moment the playhead was on that frame**, using the phone's own
  timestamps, so the take is even however the network behaved. Frames are taken about 0.15 s behind the playhead; when
  you stop, the last frames are still taken (*"Finishing the take"* shows for a moment).
* **The keys appear when the take ends**, all at once, so they cannot disturb the live view while you record. Until then the
  take is only in memory: let it end before you save or close the file.
* The take ends where the playback range ends, so it never records over itself. It also ends if you stop playback in
  Blender (Space) or scrub far ahead. Nothing is keyed before the frame you started on.
* Recording is refused when there is no signal from the phone.
* **Each take is its own action, and earlier takes are kept.** The first take goes into an action named
  `<camera> Take 1`; the panel names it when the take ends. Pressing Record again keeps that action in the file and
  records into `<camera> Take 2`, a copy without the channels the phone drives, so the old take cannot fight the live
  camera. Keys on anything else (scale, sensor size, a lens setting the phone does not drive) carry over into the copy.
  A take that keys nothing leaves the camera on the action it had.
* **Takes** (under Recording) lists the camera's takes, newest first, with the frames each one recorded; the take on the
  camera has a check mark. Click a take to put it on the camera, its motion and its lens together. The X button deletes
  a take after asking (Ctrl+Z brings it back). A take renamed by hand drops out of the list but is still in the Dope
  Sheet's Action Editor.
* **Playing a take back**: while Blender plays, a camera with keys follows them and not the phone, so the receiver can stay
  on. When playback stops, the phone drives the camera again if it is streaming.
* **When the phone stops streaming** the camera stays where it is, and after half a second you can scrub the timeline or move
  the camera by hand with the receiver still on.
* **Sync offset** (milliseconds, positive = later) shifts the whole take, to line it up with video or audio that has a
  delay of its own.

## Control the timeline from the phone

The app's **OSC buttons** (Pro) control Blender's timeline while **Phone buttons** is on (the default). Only the
receiver has to be started: you can rewind and arm a take from the phone before streaming.

| Button | In Blender |
|---|---|
| `play` | Play (ignored if already playing) |
| `stop` | Stop on the current frame, and end a recording |
| `record` | Start a take (ignored if already recording) |
| `goto_start` | Go to the first frame of the playback range (the preview range, if it is on) |
| `goto_end` | Go to the last frame of the playback range |
| `step_forward` / `step_back` | One frame forward / back |

Any other button text is ignored and shown as *"ignored"* next to *Last button*. The **Camera ID** filter applies to
buttons too.

![The phone's last button in the panel](images/section_connection.png)

## Scene markers

Objects in your scene can be sent to the phone as **markers**: shapes the operator can aim at and hold focus on. On the
phone they appear as the **Live scene**, which follows the objects' animation on Blender's timeline. Nothing is sent
until you press **Link markers to the phone**, and the phone has to allow it.

The **Scene markers** panel is in the **Camera Link** tab, below the connection panel:

![The Scene markers panel before linking](images/20_panel_markers_before.png)

1. **Mark objects.** Select them and press **Mark selected**, or tick **Tracker marker** in the Object properties tab
   (for a collection, in the Collection tab: one marker around everything in it). Everything in a collection called
   `Tracker Markers` is a marker too. **Unmark selected** removes them. Up to 16 markers are sent.

2. **Set the shape** in the **Tracker marker** panel of the Object tab:

   ![The Tracker marker panel of a mesh](images/22_object_marker.png)

   * *Box*: the object's bounding box, standing on its bottom and turned with the object.
   * *Sphere*: as wide as the longest side of the bounds, around their middle.
   * *Capsule*: a stand-in for a person.
   * *Point*: the object's origin, for an Empty, a light or a camera.

   The size comes **from the object** (its bounds, with its scale) or is **typed** in metres. *Colour* and *Aim point*
   (base, centre or top, for example a head) are what the phone shows and aims at.

3. **Follow the animation.** Off (the default), the size is measured once when the link starts. On, it is measured
   every step. **Update sizes** measures again.

4. **Characters and bones.** A marked *armature* becomes one shape around the meshes on the skeleton, following the
   character. For a part of the body, open **Bone markers** under *Tracker marker* and add bones with **Pick a bone...**
   or **Add selected bones** (from Pose Mode). Each bone is a *Point* or a *Sphere* at a spot along the bone (0 at its
   joint, 1 at its tail): a head, a hand, a prop.

   ![The Tracker marker and Bone markers panels of an armature](images/23_bone_markers.png)

5. **Link.** On the phone turn on **Settings > Stream > Scene link > Accept a marker link** (port 4001). In Blender press
   **Start**, then **Link markers to the phone**, and tap **Allow** on the phone.

   ![The Scene markers panel linked: Phone linked, 5 markers](images/21_panel_markers_linked.png)

   If it does not link, the panel says what is missing: *the phone does not answer* (is it streaming OSC?), *the phone's
   marker link is off*, or *allow this computer on the phone*. **Unlink**, or stopping the receiver, closes the Live
   scene on the phone.

6. **Roles.** In a marker's *Tracker marker* panel switch on its roles:
   * **Focus**: the phone holds focus on it.
   * **Aim**: the phone turns the camera toward it, as strongly as the look-at strength.
   * **Ref**: the phone's camera moves with it, for example a vehicle the camera rides on.

   One marker can have any combination of roles, and each role belongs to one marker at a time. Under the list,
   **Ref follow** chooses whether the camera follows only the Ref's *Position* (default) or *Position + heading*, and
   **Look-at** sets the look-at strength (unticked: the operator chooses it on the phone). The operator can also pick
   roles on the phone; with **Mirror the phone** on (the default) those choices show up here too. **Send roles to phone**
   puts back the roles set in Blender.

   With **Reference-local camera** on (the default; restart the receiver after changing it), a camera that rides a Ref
   marker is placed relative to it directly in Blender, so it does not lag behind a moving Ref. Recording still keys the
   phone's world pose. Use a camera that is not parented to anything.

   How the camera takes the Ref's ups and downs is chosen on the phone (a Camera Motion Studio version that has **Ref height**
   in its Scene tab): *Follow* takes them as they are, *Smooth* leaves out footsteps and jumps and follows climbs and falls
   softly, and *Ground* leaves them all out, so the camera stays level.

Markers go through the same units, *Position scale*, flips and **Zero** as the camera, so a marker stands where the camera
would see it.

## Panel settings

All settings are in the **Camera Link** tab and are saved with the .blend file.

![The panel with everything open](images/08_panel_all.png)

| Setting | What it does |
|---|---|
| **Start / Stop** | Start or stop listening. Stop leaves the camera where it is |
| **Port** | UDP port to listen on (default 4000) |
| **Listen on** | *Local network* (default) for a phone; *This computer only* accepts packets from this computer only |
| **Phone Target IP** | This computer's address: type it into the phone's Target IP |
| **Camera ID** | Accept only this camera ID, -1 for any |
| **Camera** | The camera to drive (empty: the scene camera) |
| **Latency** | How far behind real time the camera is shown, in ms (default 60) |
| **Origin** | Where **Zero** puts the camera, looking along its +Y (empty: the world origin) |
| **Zero / Clear zero** | Make the phone's current pose the start point / go back to the phone's own pose |
| **Phone buttons** | Act on the app's OSC buttons (default on) |
| **Record / Stop recording** | Start or end a take |
| **Takes** | Put an earlier take back on the camera, or delete one |
| **Sync offset** | Shift a take against the timeline, in ms |
| **Sensor size, Focal length, Depth of field** | Which lens values drive the camera |
| **Link markers to the phone / Unlink** | Start or stop sending markers (the receiver must be running) |
| **Phone link port** | The port the phone listens on for markers (default 4001) |
| **Mark selected / Unmark selected** | Make the selected objects markers, or stop sending them |
| **Update sizes** | Measure the markers again |
| **Ref follow, Look-at, Mirror the phone, Send roles to phone** | Marker roles, see [Scene markers](#scene-markers) |
| **Reference-local camera** | Place a camera riding the Ref marker relative to it in Blender (default on) |

**Axes and units** (closed by default):

![Axes and units](images/section_axes.png)

| Setting | What it does |
|---|---|
| **Position scale** | An extra multiplier on positions; keep it at 1 |
| **Flip X / Y / Z** | Mirror a position axis, if the app's axis mapping is not *Default* |
| **Invert pan / tilt / roll** | Reverse an angle |

The phone sends metres, and the add-on converts them to Blender units using the scene's **Unit Scale**: 1 unit per metre
in a metre scene, 100 in a centimetre scene (Unit Scale 0.01). With Unit System *None* the Unit Scale is ignored. The
app's *Space scale* is a gain that is already in the positions, so set the gain in one place only. With the app's
*Default* axis mapping nothing needs flipping.

## If nothing arrives

The panel recognises the usual mistakes and says what to change.

The phone sends a different **Camera ID** from the one set in Blender:

![The phone is sending camera ID 1, but this listens for 2](images/15_panel_wrong_camera_id.png)

Nothing arrives at all:

![Nothing has arrived yet](images/16_panel_nothing_arrives.png)

Check that:

* the phone and the computer are on the same Wi-Fi network,
* the phone's **Protocol** is **OSC** (not FreeD or WebSocket),
* the phone's **Target IP** is the *Phone Target IP* shown in Blender, and the **Port** matches,
* the firewall lets Blender receive UDP on that port,
* **Listen on** is *Local network*.

## Good to know

* The camera is driven through its own (local) transform, so a parented camera is placed relative to its parent.
* While the phone is streaming it moves the camera, so keys on the camera show only while Blender plays, not when you scrub.
  To scrub a take, stop the stream on the phone or press **Stop** in the panel.
* Settings are saved per .blend file.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).

Copyright 2026 TechStory LTD.
