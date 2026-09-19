# ORB_SLAM3 on the Mac, fed by the board's frame stream

Replaces the ArUco board tracker with monocular SLAM. The board keeps doing
exactly what it already does — capture 640×480 and send JPEGs — and the Mac
runs ORB_SLAM3 instead of `detectMarkers` + PnP. No printed marker has to stay
in view.

```
iMX93  ──WS(JPEG)──►  mac_orbslam_pose.py  ──stdin──►  orbslam3_node (C++)
                              ▲                             │ stdout: pose JSON
                              └─────────────────────────────┘
                              │
                        relay :8765 / :8767  ──►  website on :5181
```

`orbslam3_node` only turns JPEGs into poses. The WebSocket client, the relay
and the pose schema stay in Python, unchanged from the ArUco path.

## Scale is not metric

Monocular SLAM cannot recover distance in metres. It fixes its unit arbitrarily
when the map initializes, so "the camera moved 1.0" means nothing on its own.
Packets are therefore published as `scale: "estimated"`, never `"metric"`, and
`--scale` multiplies positions until motion in the renderer matches the room.
Re-tune it whenever the map re-initializes, because the arbitrary unit is
redrawn each time.

Rotation does not have this problem: head turns are recovered correctly without
any calibration. It is only translation magnitude that is unobservable.

Getting true metres later means adding information the camera alone does not
have — an IMU (mono-inertial ORB_SLAM3), or a one-off calibration against the
existing ArUco board, which is already metric.

## Build

```sh
bash pose/orbslam3/build_macos.sh          # deps + patched ORB_SLAM3, ~15 min
cmake -S pose/orbslam3 -B build/orbslam3
cmake --build build/orbslam3
```

`build_macos.sh` puts everything under `~/GodEyes-thirdparty/` and leaves the
repo clean. It documents every upstream patch it applies; see "macOS notes".

## Run

Three terminals, same shape as the ArUco experiment in `../MAC_FRAME_POSE.md`.

1. Forward the board's frame socket:

```sh
ssh -N -o ExitOnForwardFailure=yes -L 8781:127.0.0.1:8781 root@100.86.170.121
```

2. Run SLAM. Serves HTTP 8765, preview 8766, pose WebSocket 8767 — do not also
   start `relay.py`:

```sh
.venv/bin/python -u pose/orbslam3/mac_orbslam_pose.py --scale 1.0
```

3. Serve the site:

```sh
npm run preview -- --host 127.0.0.1 --port 5181 --strictPort
```

Then move the camera **sideways** for a second or two. Monocular SLAM cannot
initialize from rotation alone — it needs parallax, which only translation
produces. Until it initializes, poses report `tracking: "initializing"`.

`http://127.0.0.1:8766/status` shows `slam_state` (ORB_SLAM3's own state),
`pose_tracking`, frame rate and per-frame tracking cost.

## macOS notes

Upstream targets Ubuntu, gcc, OpenCV 4.4, Pangolin v0.6 and C++11. On current
macOS arm64 none of that lines up, so `build_macos.sh` handles:

- **Homebrew `opencv` is 5.x** — unsupported by ORB_SLAM3. Uses keg-only `opencv@4`.
- **Homebrew `eigen` is 5.x** — Sophus and g2o do not compile against it, and
  installing `opencv@4` pulls it in. Pins the 3.4 keg explicitly.
- **Pangolin v0.6 does not build on arm64** — uses v0.9.3, which needs C++17,
  so ORB_SLAM3 moves from C++11 to C++17 too.
- **CMake 4 rejects `cmake_minimum_required(VERSION 2.8)`** — sets
  `CMAKE_POLICY_VERSION_MINIMUM=3.5` rather than rewriting every CMakeLists.
- **libc++ has no `<tr1/*>` and no `<stdint-gcc.h>`** — rewrites those includes.
- **C++17 forbids `++` on a `bool`** — `LoopClosing::mnFullBAIdx` is declared
  `bool` upstream despite the name. Replaced with `= true`, preserving the exact
  C++11 behaviour rather than silently changing tracker semantics.
- **`-march=native` is not an Apple clang arm64 flag** — removed.
- **macOS links `.dylib`, not `.so`** — fixes the hardcoded library paths.

**The Pangolin viewer cannot run.** ORB_SLAM3 starts its viewer on a worker
thread, and Cocoa aborts any window created off the main thread:

```
NSInternalInconsistencyException: nextEventMatchingMask should only be called
from the Main Thread!
```

This is architectural, not a build error. `orbslam3_node` passes
`bUseViewer=false`; the renderer is the web page, so nothing is lost. It also
means the stock `Examples/` binaries that hardcode `true` will abort.

## Tests

```sh
.venv/bin/python -m unittest discover -s pose/orbslam3 -p 'test_*.py'
```

| File | Covers |
|---|---|
| `test_slam_bridge.py` | pose-schema translation, scale, state mapping, bad poses |
| `test_node_smoke.py` | the stdin/stdout framing contract against the real binary |
| `test_node_tracking.py` | that ORB_SLAM3 initializes and holds tracking |
| `test_end_to_end.py` | fake board stream → entry point → relay serves a tracked pose |

None of these need the board, a webcam or a dataset; the last two render a
synthetic scene with real parallax.

They verify the pipeline, not tracking accuracy. The synthetic scene is three
textured planes composited into fixed vertical bands, and the seams between
bands sit still in image space no matter how the camera moves, so ORB finds
strong corners there that contradict the real scene geometry. That is good
enough to force initialization, but it means recovered direction wobbles
between runs — accuracy belongs to real frames from the board.

One further caveat: ORB_SLAM3 has occasionally thrown
`mutex lock failed: Invalid argument` from `Shutdown()` while joining its
threads. Seen once in many runs, at teardown only, never during tracking.
