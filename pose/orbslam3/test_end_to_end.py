"""End-to-end: fake board stream -> mac_orbslam_pose.py -> relay HTTP pose.

Stands up a WebSocket server that speaks the same pull-paced protocol as
pose/frame_stream.py, but serves the synthetic parallax scene from
test_node_tracking instead of a camera. The real entry point runs against it
unmodified, and the test asserts the relay ends up serving a tracked,
schema-valid pose.

This covers the whole Mac-side path without the board, the network or a webcam.
"""
import json
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frame_stream import pack_frame  # noqa: E402
from relay import validate  # noqa: E402
from test_node_smoke import NODE, SETTINGS, VOCABULARY  # noqa: E402
from test_node_tracking import plane_textures, render  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
ENTRY = ROOT / 'pose/orbslam3/mac_orbslam_pose.py'


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def sweep_frames(count=90):
    """The parallax sweep from test_node_tracking, pre-encoded as JPEG."""
    import numpy as np
    textures = plane_textures()
    encoded = []
    for index in range(count):
        offset = (-0.30 * np.sin(index / (count - 1) * np.pi), 0.0, -0.05 * index / (count - 1))
        ok, buffer = cv2.imencode('.jpg', render(textures, offset), [cv2.IMWRITE_JPEG_QUALITY, 92])
        assert ok
        encoded.append(buffer.tobytes())
    return encoded


class FakeBoard:
    """Serves frames on demand, exactly like frame_stream.make_frame_server."""

    def __init__(self, jpegs, port):
        from websockets.sync.server import serve
        self.jpegs = jpegs
        self.session = str(uuid.uuid4())
        self.index = 0
        self.server = serve(self.handler, '127.0.0.1', port, compression=None,
                            max_size=64, max_queue=1, close_timeout=.5)

    def handler(self, connection):
        from websockets.exceptions import ConnectionClosed
        try:
            while True:
                if connection.recv(timeout=30) != 'next':
                    return
                jpeg = self.jpegs[min(self.index, len(self.jpegs) - 1)]
                meta = dict(version=1, seq=self.index, session=self.session,
                            capture_ns=int(self.index * 1e9 / 30), age_ns=1_000_000,
                            width=640, height=480)
                self.index += 1
                connection.send(pack_frame(meta, jpeg))
        except (ConnectionClosed, TimeoutError):
            pass

    def serve_forever(self):
        self.server.serve_forever()


@unittest.skipUnless(NODE.exists(), 'run pose/orbslam3/build_macos.sh and build the node first')
@unittest.skipUnless(VOCABULARY.exists(), 'ORBvoc.txt not extracted')
class Pipeline(unittest.TestCase):
    def test_board_frames_become_a_tracked_pose_on_the_relay(self):
        board_port, http_port, preview_port, ws_port = (free_port() for _ in range(4))
        board = FakeBoard(sweep_frames(), board_port)
        threading.Thread(target=board.serve_forever, daemon=True).start()

        process = subprocess.Popen(
            [sys.executable, str(ENTRY),
             '--frames', f'ws://127.0.0.1:{board_port}/frames',
             '--scale', '2.5',
             '--http-port', str(http_port),
             '--preview-port', str(preview_port),
             '--ws-port', str(ws_port)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(ROOT))
        # ORB_SLAM3 is chatty. Drain both pipes continuously, or a full 64 KB
        # buffer blocks the child and the test hangs instead of failing.
        drained = {}
        for name, pipe in (('stdout', process.stdout), ('stderr', process.stderr)):
            drained[name] = []
            threading.Thread(target=lambda p=pipe, n=name: drained[n].extend(iter(p.readline, b'')),
                             daemon=True).start()
        try:
            pose = self.poll_for_tracking(http_port, process, drained, deadline=180)
            validate(pose)
            self.assertEqual(pose['tracking'], 'tracking')
            self.assertEqual(pose['scale'], 'estimated',
                             'monocular SLAM must not claim metric scale')
            self.assertEqual(pose['scale_factor'], 2.5)
            self.assertEqual(pose['source'], 'orbslam3-mono-mac')
            self.assertEqual(pose['frame'], 'opencv-c2w')
            self.assertTrue(any(abs(value) > 1e-6 for value in pose['position']),
                            'a tracked pose should not sit exactly at the origin')

            # The preview endpoint should be serving the frame that produced it.
            with urllib.request.urlopen(
                    f'http://127.0.0.1:{preview_port}/status', timeout=5) as response:
                status = json.load(response)
            self.assertEqual(status['pose_tracking'], 'tracking')
            self.assertEqual(status['slam_state'], 'ok')
            self.assertIsNone(status['error'])
        finally:
            process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            for pipe in (process.stdout, process.stderr):
                pipe.close()
            board.server.shutdown()

    def poll_for_tracking(self, http_port, process, drained, deadline):
        """Wait for the relay to serve a tracking pose, failing loudly if it never does."""
        started = time.monotonic()
        seen = set()
        while time.monotonic() - started < deadline:
            if process.poll() is not None:
                self.fail('mac_orbslam_pose.py exited: '
                          + b''.join(drained['stderr'][-40:]).decode()[-3000:])
            try:
                with urllib.request.urlopen(
                        f'http://127.0.0.1:{http_port}/api/pose', timeout=5) as response:
                    body = json.load(response)
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                time.sleep(.3)
                continue
            pose = body.get('pose')
            if pose:
                seen.add(pose['tracking'])
                if pose['tracking'] == 'tracking':
                    return pose
            time.sleep(.2)
        self.fail(f'no tracking pose within {deadline}s; states seen: {sorted(seen) or "none"}')


if __name__ == '__main__':
    unittest.main()
