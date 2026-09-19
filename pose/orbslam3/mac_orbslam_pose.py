"""Mac: receive board JPEGs, run monocular ORB_SLAM3, and serve pose locally.

The ORB_SLAM3 replacement for pose/mac_frame_pose.py. Same board stream, same
relay ports, same pose schema; the ArUco board is swapped for full monocular
SLAM, so the camera no longer has to keep a printed marker in view.

Scale is not metric. Monocular SLAM fixes its unit arbitrarily at map
initialization, so packets are published as `scale: "estimated"` and scaled by
--scale, which you tune by hand until motion in the renderer matches the room.
"""
import argparse
import json
from pathlib import Path
import sys
import threading
import time

from websockets.sync.client import connect
from websockets.exceptions import WebSocketException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frame_stream import MAX_MESSAGE, unpack_frame  # noqa: E402
from mac_frame_pose import Preview, make_preview_server  # noqa: E402
from relay import Store, make_server, make_websocket_server  # noqa: E402
from slam_bridge import SlamBridge  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DEFAULT_NODE = ROOT / 'build/orbslam3/orbslam3_node'
DEFAULT_SETTINGS = HERE / 'logitech-c270-640x480.yaml'
DEFAULT_VOCABULARY = Path.home() / 'GodEyes-thirdparty/ORB_SLAM3/Vocabulary/ORBvoc.txt'

# Frames older than this are dropped rather than tracked late. SLAM is stateful,
# so unlike the ArUco path a dropped frame costs continuity; the bound is
# therefore looser than the 250 ms the marker tracker uses.
MAX_AGE_S = .5


def receive(url, bridge, store, preview):
    last_report = time.monotonic()
    frames = stale = skipped = 0
    last_seq, last_session = -1, None
    while True:
        try:
            with connect(url, proxy=None, compression=None, max_size=MAX_MESSAGE,
                         max_queue=1, open_timeout=3, close_timeout=.5) as connection:
                while True:
                    started = time.monotonic()
                    connection.send('next')
                    message = connection.recv(timeout=3)
                    received = time.monotonic()
                    meta, jpeg = unpack_frame(message)
                    # Conservative: board and Mac clocks are not synchronized, so
                    # bound the age by our own request time minus the reported age.
                    captured_bound = started - meta['age_ns'] / 1e9
                    if received - captured_bound > MAX_AGE_S:
                        stale += 1
                        with preview.lock:
                            preview.state.update(
                                error=f'frame older than {int(MAX_AGE_S*1000)} ms', stale_frames=stale)
                        continue

                    packet, record = bridge.track(jpeg, meta['capture_ns'])
                    now = time.monotonic()
                    if packet is None:
                        with preview.lock:
                            preview.state.update(error=record.get('error', 'node rejected frame'))
                        continue

                    if meta['session'] == last_session:
                        skipped += max(0, meta['seq'] - last_seq - 1)
                    last_seq, last_session = meta['seq'], meta['session']

                    with store.lock:
                        store.put(packet)
                        # Keep image age, not solve time, in the relay's age_ms.
                        store.received = captured_bound

                    frames += 1
                    elapsed = now - last_report
                    with preview.lock:
                        # The board sends no annotated preview in this mode and the
                        # node draws nothing, so serve the raw frame as-is.
                        preview.jpeg, preview.updated = jpeg, captured_bound
                        preview.state = dict(
                            error=None,
                            slam_state=record['state'],
                            pose_tracking=packet['tracking'],
                            scale='estimated', scale_factor=bridge.scale_factor,
                            tracked_frames=record['frames'],
                            fps=round(frames / elapsed, 1) if elapsed else 0,
                            track_ms=round((now - received) * 1000, 2),
                            age_upper_bound_ms=round((now - captured_bound) * 1000, 2),
                            stale_frames=stale, skipped_frames=skipped)
                        report = dict(preview.state)
                    if elapsed >= 2:
                        print(json.dumps(report), flush=True)
                        frames = 0
                        last_report = now
        except (OSError, WebSocketException, TimeoutError, ValueError, RuntimeError) as error:
            with preview.lock:
                preview.state.update(error=str(error))
            print('Frame stream reconnecting: ' + str(error), flush=True)
            if bridge.process.poll() is not None:
                raise  # the SLAM process died; reconnecting will not help
            time.sleep(.5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frames', default='ws://127.0.0.1:8781/frames')
    parser.add_argument('--node', default=str(DEFAULT_NODE))
    parser.add_argument('--vocabulary', default=str(DEFAULT_VOCABULARY))
    parser.add_argument('--settings', default=str(DEFAULT_SETTINGS))
    parser.add_argument('--scale', type=float, default=1.0,
                        help='multiplies ORB_SLAM3 units; tune until motion looks right')
    parser.add_argument('--http-port', type=int, default=8765)
    parser.add_argument('--preview-port', type=int, default=8766)
    parser.add_argument('--ws-port', type=int, default=8767)
    args = parser.parse_args()

    for label, path in (('node', args.node), ('vocabulary', args.vocabulary),
                        ('settings', args.settings)):
        if not Path(path).exists():
            parser.error(f'{label} not found: {path}\n'
                         'Run pose/orbslam3/build_macos.sh, then '
                         'cmake -S pose/orbslam3 -B build/orbslam3 && cmake --build build/orbslam3')

    bridge = SlamBridge(args.node, args.vocabulary, args.settings, args.scale)
    store, preview = Store(), Preview()
    servers = []
    try:
        for create in (lambda: make_server('127.0.0.1', args.http_port, store),
                       lambda: make_preview_server(preview, args.preview_port),
                       lambda: make_websocket_server(store, '127.0.0.1', args.ws_port)):
            server = create()
            threading.Thread(target=server.serve_forever, daemon=True).start()
            servers.append(server)
        print(f'ORB_SLAM3 pose receiver ready (scale={args.scale}, estimated units); '
              'run the local website on port 5181.', flush=True)
        receive(args.frames, bridge, store, preview)
    except KeyboardInterrupt:
        pass
    finally:
        bridge.close()
        for server in servers:
            server.shutdown()
            if hasattr(server, 'server_close'):
                server.server_close()


if __name__ == '__main__':
    main()
