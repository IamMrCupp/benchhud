# Benchmark

`scripts/bench_hud.py` runs the HUD's frame pipeline with no display, no cameras
and no v4l2loopback, for a fixed time, and says how fast it went and what it
cost. It's there so a perf change is measured the same way before and after,
instead of by hand on the live HUD. The tracking issue is
[#351](https://github.com/IamMrCupp/benchhud/issues/351).

## Run it

```bash
uv run scripts/bench_hud.py
```

That's 3 s of warm-up and 20 s measured, at the bench's settings: 1280x720
output capped at 15 fps, `reduced_live` on, thermal on, the overlay side by side,
both extra feeds on and nobody reading them. On the bench Castwright reads only
the composite (2026-12-28), and the HUD skips a feed nobody reads (#558), so a
run that counts them as read measures work the bench doesn't do.

The switches that matter on the bench:

| Switch | Config it stands for | Default |
|---|---|---|
| `--size 1280x720` | `output.width`, `output.height` | 1280x720 |
| `--fps 15` | `output.fps`, the frame cap | 15 |
| `--reduced-live` / `--no-reduced-live` | `panels.scope.reduced_live` | on |
| `--feeds` / `--no-feeds` | `output.scope_device`, `output.thermal_device` | on |
| `--thermal` / `--no-thermal` | `panels.thermal.enabled` | on |
| `--overlays` / `--no-overlays` | `telemetry_overlay` and `graph_overlay`, fed demo telemetry | off |
| `--overlay-mode side-by-side` | `overlay.mode` | side-by-side |
| `--unread scope thermal` | feeds with no reader: `composite`, `scope`, `thermal`. `--unread` with none counts every feed as read | scope thermal |
| `--threads 2` | `performance.opencv_threads`; 0 leaves OpenCV's one per core | the app's default, 2 |
| `--rgb-node` | the composite node answers RGB3 (a node OBS already holds), so each frame is swapped | off |

`--duration` and `--warmup` set the times. `--help` lists the rest (camera
rates, clip size, window size).

To compare two runs, save each and diff them:

```bash
uv run scripts/bench_hud.py --no-reduced-live --json before.json
```

```bash
uv run scripts/bench_hud.py --json after.json
```

```bash
uv run scripts/bench_hud.py --compare before.json after.json
```

`--compare` prints both columns and the change, and says so when the two runs
differ in config, host or clip.

On the bench there's no `uv` and no checkout. Copy the script over and run it
on the installed package:

```bash
scp scripts/bench_hud.py repair-bench:/tmp/
```

```bash
PYTHONPATH=/usr/lib/benchhud/app:/usr/lib/benchhud/app_packages python3 /tmp/bench_hud.py
```

That measures the version installed there, not the checkout the script came
from. It opens no camera and no loopback node, so it runs next to the live HUD,
but the two share the CPU: the default run measured 215% of a core with the HUD
and OBS running and 194% with the HUD stopped (0.14.0, 2026-11-16). For numbers
worth keeping, stop the HUD first and start it again after.

## What runs, and what's swapped

The script builds the real `MainWindow` on Qt's offscreen platform and starts
its preview, thermal and output loops. Decode on demand, the reduced decode, the
compose, the overlays, the panels and the loopback writer are the app's own
code. Three ends are stand-ins:

- **Scope.** A 1080p MJPEG clip, served at 30 fps by a stand-in for
  `cv2.VideoCapture` that blocks between frames like a camera. The real
  `CameraFrameSource` sits on top of it.
- **Thermal.** Synthetic Y16 frames (192x256 at 25 fps, a hot spot walking
  around) under the real `Y16Camera`.
- **Output.** The real `V4l2LoopbackSink` behind the real `SteadySink` writer
  thread, as the app opens them, writing to a device that throws the bytes away
  and reports the reader count `--unread` gives it. The kernel's copy into the
  loopback isn't in the numbers.

### The clip

There's no clip in the repo. By default the script generates 30 frames in
memory at start: a blurred random texture with per-pixel noise, shifted a little
each frame, JPEG at quality 85. It's seeded, so every run on every machine
decodes the same bytes, and nothing binary has to be committed or kept in step.

A generated frame is a stand-in, not what a camera sends: its size (about
640 KiB) and its noise are its own, and decode cost follows both. For anything
that hinges on decode cost, use frames off the camera:

```bash
uv run scripts/bench_mjpeg_decode.py grab /dev/video4 1920x1080 frames-1080p/
```

```bash
uv run scripts/bench_hud.py --clip frames-1080p/
```

`grab` saves the compressed frames untouched, 30 by default. Keep them out of
the repo.

## Reading the result

```text
config  output 1280x720 capped at 15 fps, reduced_live on, extra feeds on, overlays off, composite node BGR3
        overlay mode side-by-side, unread feeds: scope, thermal
window  30.21 s measured after 5 s warm-up

composite out                15.63 fps
scope feed out                0.00 fps
thermal feed out              0.00 fps
scope frames decoded         15.63 fps
thermal frames in            24.99 fps
CPU, whole process            27.5 % of one core
peak RSS                     222.7 MB
RSS at the end               222.7 MB

thread                               CPU %
scope reader                          14.7
main (GUI, compose, fit)               9.6
thermal reader                         1.7
other: python                          1.3
other: loopback writer                 0.1

stage                             thread            calls   ms/call  % core
scope decode                      scope reader        472     9.305    14.5
thermal read + convert            thermal reader      755     0.694     1.7
scope tick                        main                472     4.087     6.4
  scope panel                     main                472     0.626     1.0
  render composite                main                472     3.424     5.3
    scope feed                    main                472     0.018     0.0
    compose (blend)               main                472     1.347     2.1
    overlays                      main                472     0.017     0.0
    composite view                main                472     0.164     0.3
    output (fit + send)           main                472     0.793     1.2
thermal tick                      main                472     1.032     1.6
  thermal panel                   main                472     1.003     1.6
```

That run is from a Linux container on an Apple M4 Pro laptop (#636), here to
show the layout. It says nothing about the bench. The scope and thermal feeds
read 0.00 because nobody reads them by default, as on the bench, so the HUD
skips them and their stages (`thermal feed colourise`, `thermal feed`) don't
appear. `--unread` with no names brings them back.

- **Output fps** is frames handed to each sink's writer thread over the
  measured time. Repeats the writer sends on its own (a held feed, a late
  frame) aren't counted. The cap is a Qt timer, and a cap of 15 measures about
  15.6, here and on the live HUD. Well below the cap, the pipeline can't keep
  up. `scope frames decoded` under the camera's 30 is decode on demand doing its
  job (#346), not a drop.
- **CPU, whole process** is user plus system time over wall time, in percent of
  one core, the unit `top` uses. 250 is two and a half cores.
- **Per thread.** On Linux every thread is read from `/proc/self/task` and
  grouped by thread name. On the bench the workers all carry the process name,
  so OpenCV's and Qt's come out as one `other: python3` line. Elsewhere only the
  main thread and the two readers can be read, and the rest is one line, the
  remainder. OpenCV spreads a resize or a blend over its worker threads, so
  work that a main-thread stage asked for can show up there.
- **Stages** are wall time around each step, mean per call, and `% core` is
  that stage's share of the measured time. The indent is nesting: a parent
  includes its children, and what's left over in `render composite` is the
  reference compare and the scale down to the compose size. The scope decode
  excludes the wait for the next frame. Wall time on a loaded machine includes
  time the thread didn't get to run, so compare stages between runs on a quiet
  box, and trust the CPU lines over the stage lines when they disagree.
- **Peak RSS** is the process's high-water mark, clip generation included.
  `RSS at the end` is printed on Linux only.

The JSON has the same numbers plus the host, the versions and the settings.

## Memory

Two switches look at memory instead of time. They're one at a time, and both
slow the run, so read their fps and CPU lines as "under a profiler", not as
the pipeline's speed.

```bash
uv run scripts/bench_hud.py --tracemalloc --duration 600
```

```bash
uv run --with memray scripts/bench_hud.py --memray window.bin --duration 120
```

- **`--tracemalloc`** traces Python objects and numpy's array buffers from
  before the window is built. It reports what's traced at the start and end of
  the measured window (the difference is growth: a leak shows up here), the
  peak, how far a scope tick and a thermal tick take the heap above where they
  started ("held at once"), and the top sites by size and by count: what's live
  at the end, and what grew. The start and end totals leave out the
  benchmark's own sites (below), which would otherwise read as growth. "Held at
  once" is the whole process's heap, so what the reader threads allocate during
  a tick is in it too. It can't see memory Qt or OpenCV allocate in C++,
  and it can't count memory that's allocated and freed between two snapshots.
- **`--memray FILE`** records every allocation in the measured window with
  [memray](https://github.com/bloomberg/memray), freed or not, malloc and all,
  so Qt's and OpenCV's buffers count too. It reports what the HUD allocates per
  composite frame and per second, leaving out the benchmark's own sites, and
  the top sites by size and by count. The thermal is read at the camera's rate
  whatever the cap, so per frame changes with `--fps`: compare runs at the same
  rate.
  That's churn: memory that isn't leaked but is allocated, filled and thrown
  away every frame. Python's small objects come from pymalloc's arenas, so they
  show as arenas, not one by one. The capture stays in `FILE` for
  `memray stats` or `memray flamegraph`. memray isn't a dependency of the app;
  `uv run --with memray` brings it in for the run.

A site is named after the innermost line in benchhud's own code, so the array
numpy allocates inside `np.clip` is charged to the benchhud line that called
`np.clip`. Memory the script allocates itself (the stand-in cameras, the
generated clip) is marked `(benchmark)`: on the bench a camera driver does
that work instead. `(no Python frame)` is memory OpenCV's and Qt's own threads
allocate. `--top` sets how many sites each table lists.

`--compare` lines up the memory numbers too, when both runs have them.

## What it can't tell you

- **The bench's frame rate.** A laptop isn't a Ryzen Embedded with OBS on the
  same box. Numbers are comparable between runs on one machine, with nothing
  else changed. Bench numbers come from running it on the bench.
- **Camera and kernel cost.** USB capture, the UVC driver and the v4l2loopback
  copy aren't in it.
- **Painting to a screen.** Offscreen Qt does the pixmap work but never hands a
  frame to a compositor or a GPU.
- **Long-uptime drift.** It measures minutes at most. The live HUD is
  measured five minutes or more after start, reading the feed node OBS doesn't
  hold. Its memory over days is read from `/proc` and the unit's cgroup, not
  from here.

## Keeping it honest

`tests/test_bench_hud.py` runs the benchmark for about a second and checks every
field and every stage row is there. The script times the pipeline by wrapping
methods on the main window, some of them private. Rename one and that test
fails in CI, not on the bench three weeks later.
