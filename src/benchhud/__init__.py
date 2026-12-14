"""benchhud — a microsoldering / board-repair bench HUD.

A HUD shell that hosts pluggable panels (scope, thermal-fusion, instrument
telemetry, tool launcher), composites its output to a virtual camera for OBS,
and drives live board-repair diagnosis on stream.
"""

import os as _os

__version__ = "0.37.10"  # x-release-please-version

#: OpenCV's thread pool spins between jobs: a worker that runs out of work
#: busy-waits (yielding) for the next one, and the caller busy-waits for the
#: workers. At 15 compositions a second that spinning cost the bench a third of
#: a core in a worker that had little real work (#558). Zero means wait on a
#: condition instead. OpenCV reads these once, when it loads, so they're set
#: here, before any of benchhud imports cv2; a value already in the
#: environment wins.
OPENCV_POOL_ENV = (
    "OPENCV_THREAD_POOL_ACTIVE_WAIT_WORKER",
    "OPENCV_THREAD_POOL_ACTIVE_WAIT_MAIN",
)
for _name in OPENCV_POOL_ENV:
    _os.environ.setdefault(_name, "0")
