"""Offline check that orbslam3_node speaks the stdin/stdout protocol.

Feeds synthetic frames through the real binary and asserts the framing, the
JSON shape and the reported tracking states. A textured scene viewed by a
translating virtual camera is enough to exercise decode -> track -> emit
without the board, a webcam or a dataset.

This does not assert that ORB_SLAM3 initializes on synthetic imagery; that is a
tracking-quality question for real frames. It asserts the wiring.
"""
import json
from pathlib import Path
import struct
import subprocess
import unittest

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
NODE = ROOT / 'build/orbslam3/orbslam3_node'
SETTINGS = ROOT / 'pose/orbslam3/logitech-c270-640x480.yaml'
VOCABULARY = Path.home() / 'GodEyes-thirdparty/ORB_SLAM3/Vocabulary/ORBvoc.txt'

VALID_STATES = {'system_not_ready', 'no_images_yet', 'not_initialized',
                'ok', 'recently_lost', 'lost'}


def pack(jpeg, timestamp):
    return struct.pack('!I', len(jpeg)) + struct.pack('!d', timestamp) + jpeg


def textured_frame(shift):
    """A high-contrast random-dot wall, panned by `shift` pixels."""
    rng = np.random.default_rng(7)
    wall = rng.integers(0, 255, (480, 900), dtype=np.uint8)
    wall = cv2.resize(wall, (1800, 960), interpolation=cv2.INTER_NEAREST)
    x = int(shift) % (wall.shape[1] - 640)
    return wall[240:720, x:x + 640]


@unittest.skipUnless(NODE.exists(), 'run pose/orbslam3/build_macos.sh and build the node first')
@unittest.skipUnless(VOCABULARY.exists(), 'ORBvoc.txt not extracted')
class NodeProtocol(unittest.TestCase):
    def run_node(self, payload, timeout=180):
        process = subprocess.run(
            [str(NODE), str(VOCABULARY), str(SETTINGS)],
            input=payload, capture_output=True, timeout=timeout)
        lines = [line for line in process.stdout.decode().splitlines() if line.startswith('{')]
        return process, [json.loads(line) for line in lines]

    def test_emits_one_json_object_per_frame(self):
        frames = []
        for index in range(12):
            ok, encoded = cv2.imencode('.jpg', textured_frame(index * 12))
            self.assertTrue(ok)
            frames.append(pack(encoded.tobytes(), index / 30))
        process, records = self.run_node(b''.join(frames))

        self.assertEqual(process.returncode, 0, process.stderr.decode()[-2000:])
        self.assertEqual(len(records), 12, 'one line per frame')
        for index, record in enumerate(records, start=1):
            self.assertEqual(record['frames'], index, 'frame counter is monotonic')
            self.assertIn(record['state'], VALID_STATES)
            self.assertEqual(len(record['position']), 3)
            self.assertEqual(len(record['quaternion_xyzw']), 4)
            self.assertIs(type(record['ok']), bool)
            self.assertEqual(record['ok'], record['state'] == 'ok')
            self.assertTrue(all(np.isfinite(record['position'])))

    def test_reports_undecodable_jpeg_without_dying(self):
        ok, encoded = cv2.imencode('.jpg', textured_frame(0))
        self.assertTrue(ok)
        payload = pack(b'this is not a jpeg', 0.0) + pack(encoded.tobytes(), 1 / 30)
        process, records = self.run_node(payload)

        self.assertEqual(process.returncode, 0, process.stderr.decode()[-2000:])
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0], dict(ok=False, error='jpeg_decode_failed'))
        self.assertEqual(records[1]['frames'], 1, 'a rejected frame is not counted')

    def test_rejects_an_out_of_range_length_prefix(self):
        process, _ = self.run_node(struct.pack('!I', 99_000_000) + struct.pack('!d', 0.0))
        self.assertEqual(process.returncode, 3)
        self.assertIn('bad frame length', process.stderr.decode())


if __name__ == '__main__':
    unittest.main()
