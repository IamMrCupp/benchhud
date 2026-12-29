# Bench setup (Linux)

Bringing benchhud up on the repair bench: identify the cameras and the
instrument, create the virtual-camera output your streaming app (Castwright or
OBS) reads, and point the config at them. Linux is the reference bench, so this
is the most-tested path. On a Mac the cameras and instrument work the same but
output goes into OBS's own virtual camera instead of a loopback node — see
[MACOS-SETUP.md](MACOS-SETUP.md). On Windows it goes out through softcam, a
DirectShow camera the installer ships — see [WINDOWS-SETUP.md](WINDOWS-SETUP.md).

> **The guided way.** If benchhud came from the bench apt repo,
> [`bench-setup`](https://github.com/IamMrCupp/bench-suite#readme) does the host
> steps on this page as prompts. `sudo bench-setup host` covers the
> virtual-camera output, torn frames and the two-card ARP settings;
> `sudo bench-setup cameras` covers the `/dev/cam-*` names and the thermal
> camera's autosuspend; `bench-setup obs` says what to point OBS at; and
> `bench-setup doctor` checks the lot without changing anything. Each shows the
> file it would write and asks first. This page stays the reference: it's what
> those commands do, and why.

The verified reference bench (Ubuntu 26.04): a Sipeed T256s thermal camera, a
BTER 4K scope camera, and an OWON SPM8104 combined PSU/DMM. Your device numbers
and model names will differ — identify them (step 2) rather than copying paths.

---

## 1. Prerequisites

- **Ubuntu 26.04** (or similar). Root/sudo for the kernel module and udev.
- **[uv](https://docs.astral.sh/uv/)** for the Python environment.
- Your user in the **`dialout`** (serial), **`video`** (V4L2), and **`plugdev`**
  groups. Check and, if needed, add — then log out and back in:

  ```bash
  groups
  sudo usermod -aG dialout,video,plugdev "$USER"
  ```

- Clone and sync:

  ```bash
  git clone https://github.com/IamMrCupp/benchhud.git
  cd benchhud
  uv sync
  ```

---

## 2. Identify the devices

Cameras enumerate as `/dev/videoN`. A single UVC camera usually claims **two**
nodes (video + metadata); the even one is normally the capture node. List them
with their model names:

```bash
v4l2-ctl --list-devices
```

On the reference bench this shows the **scope** (BTER 4K, `YW3609A`) at
`/dev/video4` and the **thermal** camera (Sipeed T256s, `Thermal Camera (UVC)`)
at `/dev/video6`. Note *your* numbers.

Confirm the thermal camera exposes the raw **Y16** format benchhud needs for real
per-pixel °C (note the **trailing space** in the fourcc — it's significant):

```bash
v4l2-ctl -d /dev/video6 --list-formats-ext | grep -A3 "'Y16 '"
```

Expect **192×256 @ 25 fps**. (256×192 is the native sensor res; 480×640 is
upscaled with no extra detail — use 192×256.)

The **OWON** appears as a USB-serial device (CH341/CH340 bridge). Find it:

```bash
ls -l /dev/serial/by-id/          # stable path, survives re-plug
dmesg | grep -i ch34              # shows which ttyUSBn it attached as
```

It's `/dev/ttyUSB0` on the reference bench, **115200 baud**. Sanity-check it
talks SCPI at 115200 8N1 — `*IDN?\n` should return `OWON,SPM8104,...`.

Smoke-test a camera device directly (which node is scope vs thermal):

```bash
uv run scripts/check_camera.py /dev/video4   # -> device=... open=True size=(w, h)
```

> **UVC single-access:** each camera allows exactly one reader. benchhud must be
> the sole reader — OBS gets the composited loopback output, never the raw cams.
> If a cam "can't open," something else (a browser tab, a prior benchhud, OBS
> pointed at the wrong device) is holding it.

---

### Cameras keep their names

`/dev/videoN` numbers are handed out in plug-in order, so a camera that drops off
USB and comes back can return under another number. benchhud saves each camera
by its stable name instead, for example
`/dev/v4l/by-id/usb-Sipeed_Ltd._Thermal_Camera__UVC__0123456789-video-index0`.
That name follows the camera, so after a drop the scope or thermal reconnects by
itself within a few seconds. The status bar says *reconnecting* meanwhile.
Configs with a plain `/dev/videoN` are converted on start.

### Give OBS names that don't move

OBS's Video Capture Device sources save `/dev/videoN`, so they don't follow a
camera. After the thermal camera drops off and comes back, the number OBS saved
for a webcam can belong to the thermal camera. OBS then opens it, and since a
camera allows one reader, the HUD can't. Give each camera a fixed name with udev:

```bash
benchhud udev-rules | sudo tee /etc/udev/rules.d/70-benchhud-cameras.rules
sudo udevadm control --reload && sudo udevadm trigger
ls -l /dev/cam-*
```

From a checkout, use `uv run benchhud udev-rules`. Run it with every camera
plugged in. The scope and thermal cameras from your config become
`/dev/cam-scope` and `/dev/cam-thermal`. The others are named after their model, for example `/dev/cam-c922-pro-stream-webcam`. Run it again after
adding a camera.

Then, in each of OBS's Video Capture Device sources, set the device to the
camera's `/dev/cam-*` name. If the device list doesn't offer it, close OBS and
edit `device_id` for that source in the scene collection
(`~/.config/obs-studio/basic/scenes/<collection>.json`). No OBS source should
use the scope or thermal camera; OBS gets those through the `benchhud` output.

When a camera won't open because something else has it, the status bar names
the program, for example *couldn't open Thermal Camera (UVC) — held by obs
(pid 1234)*.

### Open the HUD on the big display (KDE)

On Wayland a window can't place itself, so KDE opens the HUD on whichever
display has focus. Start it while OBS on the small display is focused and it
lands there. A KWin "force to screen" rule doesn't change that. A starting
position does, and benchhud writes it for you:

```bash
benchhud kwin-rule
```

It picks the biggest display, writes a starting position for the `benchhud`
window into KWin's window rules (`~/.config/kwinrulesrc`) and asks KWin to
reload them. A rule you already have for the HUD is reused, and only its
position changes. A rule that's switched off, or narrowed to one window title
or role, is left alone and a new one is added. The position only applies when
the window opens.

`benchhud kwin-rule --dry-run` says what it would write. `--output HDMI-A-2`
picks a display by the name `kscreen-doctor -o` gives it. The position is where
that display sits in the desktop today, so run it again after rearranging the
displays. It needs `kscreen-doctor`, `kreadconfig6` and `kwriteconfig6`, which
a Plasma 6 desktop has.

KWin changed the layout of its rules file in Plasma 6.8. The command handles
both and writes nothing when it can't tell which one the file is.

### Keep the thermal camera awake

Linux suspends idle USB devices after two seconds, and some thermal cameras
(the Sipeed T256s among them) don't wake cleanly; they reset and drop off the
bus. Turn autosuspend off for it:

```bash
echo 'ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="359f", ATTR{idProduct}=="4201", TEST=="power/control", ATTR{power/control}="on"' \
  | sudo tee /etc/udev/rules.d/60-benchhud-thermal.rules
sudo udevadm control --reload && sudo udevadm trigger
```

Check how often it has dropped since boot with
`journalctl -k -b | grep -c "USB disconnect"`. For a different camera, take its
`idVendor:idProduct` from `lsusb`.

The T256s also pauses for a second or two while its shutter recalibrates, and
it crashes if it's restarted during one. benchhud holds the last frame (dimmed,
marked "paused") through a pause, and waits 10 s before deciding the camera's
gone. Reconnect attempts then back off from 5 s to a minute.

If your hub can switch its ports (`uhubctl` lists it with `ppps`), benchhud can
reset a camera that stays gone. Find the hub and port with `sudo uhubctl`, let
your account run it without a password, and set it in the config:

```bash
echo "$USER ALL=(root) NOPASSWD: /usr/sbin/uhubctl" | sudo tee /etc/sudoers.d/benchhud-uhubctl
```

```toml
[panels.thermal]
reset_port = "1-4:4"
```

After 30 s gone, the port is cycled once. Some hubs advertise switching but
only cut the data lines; that's still enough to reset a hung camera.

#### Recovery Mode at boot

The T256s can also start up in its firmware's Recovery Mode. `lsusb` and
`journalctl -k` then name it `Thermal Camera (Recovery Mode)`, and it shows up as
a small USB disk with no video node, so benchhud can't open it. A power cycle of
its port brings it back as `Thermal Camera (UVC)`. With `reset_port` set,
benchhud does that by itself: it checks every 5 s while the thermal won't open,
and cycles the port at most once a minute. Without `reset_port`, the status bar
says the camera's in Recovery Mode and gives the value to set. To do it by hand:

```bash
sudo uhubctl -l 1-4 -p 4 -a cycle
```

### Drop torn frames

When part of a frame goes missing on USB, Linux's camera driver (`uvcvideo`)
can drop the frame or hand it over incomplete. Some kernels (7.0 on the
reference bench) hand it over: the thermal image then tears, with a band of
rows shifted out of place, most often while the OWON is being read on the same
hub. Have the driver drop them instead:

```bash
echo "options uvcvideo nodrop=0" | sudo tee /etc/modprobe.d/uvcvideo-nodrop.conf
echo 0 | sudo tee /sys/module/uvcvideo/parameters/nodrop
```

The first line keeps it across reboots; the second applies it now. Restart
benchhud so the cameras reopen with it. A dropped frame just holds the last one
on screen a moment longer. benchhud says so in the status bar while the driver
still passes torn frames on.

### Wired and Wi-Fi on one subnet

If the bench has Ethernet and Wi-Fi both up on the same subnet, it can boot with
no IPv4 routes at all. Network sources (a Mevo over SRT, say) go dark: OBS logs
`Failed to open media: 'srt://…'` and the box reports `Network is unreachable`.
SSH over IPv6 keeps working, which hides the problem. Some boots are fine; it's
a race each time a connection comes up.

Linux's default `arp_ignore=0` lets each card answer ARP for the other's
address. NetworkManager's address-conflict probes then get answered by the
bench's own other card, it logs `conflict detected for IP address 192.168.x.y
with host <your own MAC>`, holds the address as not ready and installs no
routes. Tell each card to answer only for its own addresses:

```bash
sudo tee /etc/sysctl.d/60-arp-multihome.conf <<'EOF'
net.ipv4.conf.all.arp_ignore = 1
net.ipv4.conf.all.arp_announce = 2
net.ipv4.conf.default.arp_ignore = 1
net.ipv4.conf.default.arp_announce = 2
EOF
sudo sysctl --system
```

`sysctl --system` applies it now; the file keeps it across reboots. Then
reconnect both cards (`nmcli connection down <name>; nmcli connection up <name>`)
and check:

```bash
sysctl net.ipv4.conf.all.arp_ignore net.ipv4.conf.all.arp_announce   # 1 and 2
ip route                                                              # a default route per card
journalctl -b -u NetworkManager | grep -c "conflict detected"         # 0
```

## 3. Create the virtual-camera output

benchhud writes its composite to a **v4l2loopback** node that OBS then reads as a
normal camera. Install and load the module:

```bash
sudo apt install v4l2loopback-dkms v4l2loopback-utils
sudo modprobe v4l2loopback exclusive_caps=1 card_label=benchhud video_nr=10
```

- **`exclusive_caps=1`** is what makes OBS (and most apps) list the node — omit
  it and the device often won't appear as a capture source.
- **`video_nr=10`** pins it to `/dev/video10` so the config path is stable;
  otherwise the module grabs the next free number. Pick one that isn't a real
  camera.

Confirm it exists:

```bash
v4l2-ctl --list-devices | grep -A1 benchhud   # -> /dev/video10
```

Make it load on boot. Without this, the first thing to load the module after a
reboot decides its options, and that's often OBS (below):

```bash
echo v4l2loopback | sudo tee /etc/modules-load.d/v4l2loopback.conf
printf 'options v4l2loopback exclusive_caps=1 card_label=benchhud video_nr=10\n' \
  | sudo tee /etc/modprobe.d/benchhud-loopback.conf
sudo update-initramfs -u
```

The last line matters every time that options file changes: see
[Rebuild the initramfs after changing the options](#rebuild-the-initramfs-after-changing-the-options).

### OBS loads the module too

OBS's **Start Virtual Camera** runs `modprobe v4l2loopback` with its own options
when the module isn't loaded yet. If OBS gets there first, the only node is
OBS's (`/dev/video5` "OBS Virtual Camera", say). Options only apply when the
module loads, so `video_nr=10` never happens. benchhud then says `/dev/video10
doesn't exist` and lists the nodes that do.

If you also use OBS's own virtual camera (for Zoom or Discord), give each one a
node. Quit OBS, then:

```bash
sudo modprobe -r v4l2loopback
sudo modprobe v4l2loopback devices=2 video_nr=10,11 \
  card_label=benchhud,OBS-Virtual-Camera exclusive_caps=1,1
printf 'options v4l2loopback devices=2 video_nr=10,11 card_label=benchhud,OBS-Virtual-Camera exclusive_caps=1,1\n' \
  | sudo tee /etc/modprobe.d/benchhud-loopback.conf
sudo update-initramfs -u
```

benchhud writes `/dev/video10`, and OBS's Start Virtual Camera takes the other
one.

### Separate scope and thermal feeds

To lay the cameras out in OBS yourself (scope above thermal, side by side, the
thermal alone), give benchhud two more nodes: one for the scope alone, one for
the thermal alone. Quit OBS and benchhud, then:

```bash
sudo modprobe -r v4l2loopback
sudo modprobe v4l2loopback devices=4 video_nr=10,11,12,13 \
  card_label=benchhud,OBS-Virtual-Camera,benchhud-scope,benchhud-thermal \
  exclusive_caps=1,1,1,1
printf 'options v4l2loopback devices=4 video_nr=10,11,12,13 card_label=benchhud,OBS-Virtual-Camera,benchhud-scope,benchhud-thermal exclusive_caps=1,1,1,1\n' \
  | sudo tee /etc/modprobe.d/benchhud-loopback.conf
sudo update-initramfs -u
```

Don't skip `update-initramfs -u`. Without it the two new nodes are there now and
gone after the next reboot
([why](#rebuild-the-initramfs-after-changing-the-options)).

Then set `scope_device` and `thermal_device` (below, or in Preferences →
Output), and add each node to OBS as its own Video Capture Device. The scope
feed is the output size; the thermal feed is the camera's own shape at the same
height (540x720 for the bench's portrait Sipeed at 720p), with the colour scale
when the overlay shows one. Neither
carries the meter or graph overlays: those stay on the composite.

A node nothing reads gets no new frames — v4l2loopback says how many readers
each node has, and scaling and colouring a picture for nobody cost the bench
about 12% of a core. The last frame still goes out ten times a second, so
anything that opens the node gets a picture at once and live ones from the next
frame. That goes for the composite node too. An older v4l2loopback that doesn't
report readers gets every frame, as before.

### Rebuild the initramfs after changing the options

The options file on disk isn't the copy the module reads at boot.
`/etc/modules-load.d/v4l2loopback.conf` gets the module loaded early, from the
initramfs, and the initramfs carries its own copy of
`/etc/modprobe.d/benchhud-loopback.conf` from the last time it was built. Edit
the file and reboot, and the module comes up with the old options.

That's how the bench lost its scope and thermal feeds: the file asked for four
nodes, the initramfs still had the two-node line, and only `/dev/video10` and
`/dev/video11` came back.

So after every change to the loopback options:

```bash
sudo update-initramfs -u
```

To check what the module loaded with, and that the initramfs carries the file:

```bash
cat /sys/module/v4l2loopback/parameters/video_nr     # -> 10,11,12,13,-1,-1,-1,-1
sudo lsinitramfs /boot/initrd.img-$(uname -r) | grep benchhud-loopback
```

The first shows the options the running module got. The second only confirms
the initramfs has a copy; rebuilding is what makes that copy current.

If the running module has the wrong options, quit OBS and benchhud and reload
it. No reboot needed:

```bash
sudo modprobe -r v4l2loopback && sudo modprobe v4l2loopback
```

### When it still won't load

- **`Key was rejected by service`:** Secure Boot is blocking the unsigned DKMS
  module. Reboot and finish the MOK enrollment screen the package set up, or
  turn Secure Boot off.
- **`Module v4l2loopback not found` after a kernel update:** rebuild it with
  `sudo dpkg-reconfigure v4l2loopback-dkms`.

---

## 4. Point the config at the devices

benchhud writes its live config per-OS (or set `$BENCHHUD_CONFIG`). You can edit
the devices in **Preferences** once it's running, or seed the file from
[`config.example.toml`](../config.example.toml). The bench-relevant stanzas:

```toml
[output]
enabled = true
device  = "/dev/video10"   # the loopback node from step 3
width   = 1280
height  = 720
fps     = 15               # the HUD's frame rate while the output is on; lower leaves CPU for OBS
scope_device   = ""        # e.g. "/dev/video12": the scope alone (blank = off)
thermal_device = ""        # e.g. "/dev/video13": the thermal alone (blank = off)

[panels.scope]
enabled = true
device  = "/dev/video4"    # your scope cam
reduced_live = true        # decode the live view small; false = full size (see below)

[panels.thermal]
enabled = true
device  = "/dev/video6"    # your thermal cam

[panels.telemetry]
enabled = true
port    = "/dev/ttyUSB0"   # the OWON
baud    = 115200
```

> Match `output.width`/`height` to what the loopback grants. benchhud asks the
> device for that size and **refuses to stream if the driver adjusts it**
> (rather than silently sending desynced frames) — if output won't open, check
> the sizes agree.

### Live decode size: CPU against sharpness

`panels.scope.reduced_live` (Preferences → Devices → "Decode the live view at
reduced size") decides how an MJPG scope camera is decoded for the live view and
the stream. It is on by default.

- **On:** a 1080p or 4K camera is decoded at 960x540. A camera at 1280x720 or
  smaller, or one that isn't sending MJPG, is left alone.
- **Off:** every frame is decoded at the camera's full size, as it was up to 0.12.6.

Capture to job and capture reference save the full-size frame either way.

Measured on the reference bench (Cam Link 4K at 1920x1080 MJPG, 1280x720 output
at 15 fps, thermal and both feeds on, OBS open), both holding 15.6 fps:

| `reduced_live` | benchhud CPU | Scope feed sharpness (Laplacian variance) |
|---|---|---|
| `false` (full-size decode) | 433% of a core | 27.9 |
| `true` | 249% of a core | 12.8 |

With it on, a 720p stream is scaled up from 960x540 instead of down from 1080p:
fine silkscreen and pad edges are softer, designators stay readable. Turn it off
if the stream needs the detail and the box has the CPU to spare.

```bash
benchhud config set panels.scope.reduced_live false
```

Restart benchhud after changing it from the command line; Preferences applies it
on save.

### OpenCV threads: CPU for nothing

`performance.opencv_threads` is how many threads OpenCV may spread a resize or a
blend over. It defaults to 2. OpenCV's own default is one per core, and on the
reference bench (8 threads) that cost a core more for the same output.

The live HUD, 1280x720 output at 15 fps, thermal and both feeds on, OBS open:

| OpenCV threads | benchhud CPU | Scope feed |
|---|---|---|
| 8 (OpenCV's default) | 240% of a core | 15.6 fps |
| 2 | 119% of a core | 15.6 fps |

The 8-thread reading was taken 5 hours after start and the 2-thread one 5 minutes
after, one sample each. `scripts/bench_hud.py --threads N` gave the same shape:
174% at 8, 119% at 4, 92% at 2, 72% at 1, all at 15.6 fps (see
[BENCHMARK.md](BENCHMARK.md)).

More threads make each frame render sooner (13.8 ms at 8 against 21.7 ms at 2 in
the benchmark), which a 15 fps cap doesn't need: a frame has 66 ms. If you raise
`output.fps` and the output falls short of the cap, try 4. `0` hands the choice
back to OpenCV.

```bash
benchhud config set performance.opencv_threads 2
```

Whatever the count, the pool waits on a condition between jobs instead of
spinning. OpenCV's own default is to busy-wait for the next job, and with 2
threads the idle worker burned a third of a core doing it (#558). benchhud sets
`OPENCV_THREAD_POOL_ACTIVE_WAIT_WORKER` and `OPENCV_THREAD_POOL_ACTIVE_WAIT_MAIN`
to 0 before OpenCV loads; set either in the environment to override it.

Quit benchhud before running that, and start it again after. There's no
Preferences control for it. benchhud logs the count OpenCV ended up with at
startup (`OpenCV threads: 2`). On macOS OpenCV schedules through the system and
ignores the setting; this is a Linux knob.

---

## 5. First run and verify

```bash
uv run benchhud
```

Bring-up checklist:

1. **Shell opens** with its docks (scope · thermal · meter · controls · tools ·
   jobs). A camera that won't open falls back to the synthetic feed rather than
   failing — so if the scope dock shows the animated placeholder, the device
   didn't open (wrong path, busy, or permissions).
2. **Scope + thermal show live frames.** The centre pane renders the composite.
3. **Meter reads the OWON** — V/A/W and the DMM header update.
4. **OBS sees `benchhud`** — add a Video Capture Device source and pick the
   loopback node. The composite should appear and update smoothly.
5. **Line the thermal up with the scope.** The thermal starts centred and
   filling the view (scale 1.0). The quick way is **Calibrate…** in the Controls
   dock:
   1. Touch a hot iron tip to the board and click the tip in the main view.
   2. Move the tip well away (opposite corners of the scope's view work best)
      and click it again.

   benchhud finds the tip in the thermal image itself and works out the scale,
   rotation and offset. **Undo** goes back, and Esc cancels halfway. Fine-tune
   with the Scale and Offset fields if you like; it's all saved for next time.

   The thermal camera usually sees far more than the microscope, so expect a
   scale well above 1. Changing the scope's focus height shifts the alignment a
   little (the cameras look from different angles), so calibrate at your working
   height.

   - **Use the thermal's macro lens for board work.** The bare lens sees a whole
     room and goes soft a few centimetres away. The macro lens narrows the view
     to a patch of board, so far more of its 256×192 pixels land on the parts
     you're probing, and it focuses close. Mount the camera at the lens's
     working distance, and calibrate again after fitting or removing it.
   - **A portrait thermal on a landscape scope** (the T256s is 192×256): use ⟲
     / ⟳ beside Rotation to turn it 90° at a time. The fit follows the turn, so
     it still fills the view at Scale 1.000. Calibrate… works out the turn by
     itself.
   - **Fine-tuning by hand:** Scale steps 0.005 and Rotation 0.1°. A small
     rotation tweak doesn't change the size, so set rotation and scale
     independently. Click into a box before using the mouse wheel on it;
     scrolling past the Controls panel leaves the values alone.

Once the hardware's up, the bench-workflow docs take over: [JOBS.md](JOBS.md)
for the repair log (captures, automatic fault logging, reports) and
[INTAKE.md](INTAKE.md) if you're pulling tickets from a shop intake system.

---

## 6. Controlling the supply (optional)

By default benchhud only **reads** the OWON. The Meter panel's **Supply** section
can also set the voltage and current limit, switch the output and change the
DMM mode, once you turn control on:

```toml
[instruments]
control = true
max_voltage = 5.5   # hard ceilings, enforced by the driver
max_current = 1.0
```

- **Output ON asks first**, naming the setpoints, and *No* is the default, so
  Enter can't energize a rail.
- **Output OFF always works,** even with control off.
- The spin boxes stop at the ceilings, and the driver refuses anything over them
  regardless.
- A command that fails is shown and **never retried**; decide yourself whether
  to send it again.
- If the supply stops answering mid-session, the section says so and leaves
  only **Output OFF** enabled until a reading comes back.
- benchhud turns the output off when it connects, disconnects and quits, and
  never inherits a live rail.

Voltage, current limit, output on/off and the DMM mode were verified on the
reference bench (#164, #283). The SPM8104's DMM has eight modes: DC and AC
volts, DC and AC amps, resistance, continuity, diode and capacitance.

## 7. Aiming the stream cameras (optional)

The **Cameras** panel moves a USB camera's pan, tilt and zoom, and saves shots
(Face, Desk, Reflow) you can jump back to with **Go**. OBS keeps the picture:
Linux lets benchhud change a camera's controls while another program streams
it, so nothing in OBS changes.

1. **Add…** lists the cameras benchhud finds; pick one and name it. It's saved
   by its `/dev/v4l/by-id` link, so a USB drop doesn't lose it.
2. The sliders are whatever the camera reports. A camera without pan, tilt or
   zoom gets none.
3. Point the camera, then **Save shot…** and name it.

What a camera offers, before you add it:

```bash
v4l2-ctl -d /dev/v4l/by-id/<camera> --list-ctrls | grep -E 'pan|tilt|zoom'
```

- Pan and tilt show in degrees; zoom shows as a factor of the camera's minimum.
- Dragging moves the camera when you let go; a click or an arrow key moves it
  at once.
- benchhud only sends absolute positions, never "keep moving", so a crash can't
  leave a motor running to its end stop.
- Turn the camera's own face tracking off before using shots. Tracking moves
  the gimbal and zoom without the camera reporting it, so the sliders show the
  last value *set*, not where it's pointing, and the next face in frame takes
  the framing back.

### From a hotkey or a script

`benchhud camera` goes to a saved shot on the HUD that's running, so a KDE
shortcut, a Stream Deck key or a script can switch framing mid-job:

```bash
benchhud camera list                    # cameras and their shots; * is the one shown
benchhud camera shot Reflow             # the one camera with a Reflow shot
benchhud camera shot Face --camera PIXY # when more than one camera has it
```

Names match exactly, or failing that in any case. `--camera` also takes the
camera's device path, for two cameras with the same name. The panel follows: it shows
the camera and the shot, and the sliders land where the camera went. It talks
to the app over the same local server and token as `benchhud job` (see
[JOBS.md](JOBS.md#from-a-terminal)), so it needs **Serve panels to OBS as
Browser sources** on, and says so if the app isn't running.

Checked on the reference bench (2026-12-28, #330), with the streaming app
holding both cameras: the EMEET PIXY pans, tilts and zooms at 1280×720, and the
OBSBOT Tiny 2 zooms. The scope, the capture card and the thermal camera report
no pan, tilt or zoom. Zoom on the Mevo needs NDI and isn't covered here (#628).

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Scope/thermal dock shows the animated placeholder | Device didn't open — wrong `/dev/videoN`, another reader holds it (UVC single-access), or not in the `video` group. The status bar names the holder. |
| Status bar says the camera is *held by obs* | An OBS source has a saved `/dev/videoN` that now belongs to this camera. Point OBS at the `/dev/cam-*` names ([Give OBS names that don't move](#give-obs-names-that-dont-move)). |
| OBS doesn't list `benchhud` | Module loaded without `exclusive_caps=1`. Re-`modprobe` with it. |
| A feed node (`/dev/video12`, `/dev/video13`) is gone after a reboot | The module loaded from the initramfs with the old options. Run `sudo update-initramfs -u`, then reload the module ([Rebuild the initramfs after changing the options](#rebuild-the-initramfs-after-changing-the-options)). |
| Output logs "unavailable" and falls back | Loopback node missing/wrong path, or another writer holds it. benchhud keeps running without the OBS feed — fix `output.device`. |
| Output logs the driver "adjusted the format" | `output.width`/`height` don't match what the loopback grants. Set them to the granted size. |
| Thermal image briefly freezes | The Sipeed's periodic **NUC shutter** — normal, not an error. |
| Mevo/SRT source won't connect, `Network is unreachable`, no IPv4 routes | Wired and Wi-Fi on one subnet; NetworkManager sees an ARP conflict with itself. See [Wired and Wi-Fi on one subnet](#wired-and-wi-fi-on-one-subnet). |
| No `/dev/ttyUSB0` | CH34x driver/permissions — check `dmesg | grep ch34` and `dialout` membership. |
| Frames stutter under load | All cams share one USB 2.0 bus (480M) on the reference bench — isochronous bandwidth is finite. Prefer the small 192×256 Y16 thermal; consider moving the scope cam to a USB 3 port. |
