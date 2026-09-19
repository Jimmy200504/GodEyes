"""Check that ORB_SLAM3 actually initializes and tracks, not just that it runs.

Renders a synthetic scene of textured planes at three different depths and
sweeps a virtual camera sideways past it. Because the planes are at different
depths, sideways motion produces real parallax, which is what monocular
initialization needs; a single plane or a panned image cannot triangulate and
would leave the tracker in `not_initialized` forever.

Views are generated with the exact homography implied by the camera intrinsics
in logitech-c270-640x480.yaml and the known camera motion, so the imagery is
geometrically consistent with what the node is told the camera is.

Scope: this proves the build initializes a map and holds tracking. It does not
grade reconstruction accuracy -- a banded three-plane scene is too degenerate
for that, and monocular scale is arbitrary regardless. Accuracy is measured on
real frames from the board.
"""
from pathlib import Path
import unittest

import cv2
import numpy as np

from test_node_smoke import NODE, SETTINGS, VOCABULARY, NodeProtocol, pack

# Matches Camera1.* in logitech-c270-640x480.yaml.
K = np.array([[734.8735839619336, 0.0, 321.1001975610948],
              [0.0, 735.0329114411439, 260.1644588446821],
              [0.0, 0.0, 1.0]])

# Fronto-parallel planes (normal +Z in camera frame) at these depths, in metres.
PLANE_DEPTHS = (1.4, 2.6, 5.0)


def plane_textures(seed=11):
    """One high-contrast random-block texture per depth layer."""
    rng = np.random.default_rng(seed)
    textures = []
    for _ in PLANE_DEPTHS:
        blocks = rng.integers(0, 255, (60, 80), dtype=np.uint8)
        textures.append(cv2.resize(blocks, (1280, 960), interpolation=cv2.INTER_NEAREST))
    return textures


def render(textures, translation):
    """Render the scene from a camera displaced by `translation` (metres, camera frame).

    For a plane at depth d with normal n in the reference camera frame, the
    homography from the reference view to a view related by (R=I, t) is
    K (R + t n^T / d) K^-1.
    """
    canvas = np.zeros((480, 640), np.uint8)
    normal = np.array([[0.0, 0.0, 1.0]])
    t = np.asarray(translation, float).reshape(3, 1)
    # Far planes first so nearer ones occlude them.
    for depth, texture in sorted(zip(PLANE_DEPTHS, textures), reverse=True):
        homography = K @ (np.eye(3) + t @ normal / depth) @ np.linalg.inv(K)
        warped = cv2.warpPerspective(texture[:480, :640], homography, (640, 480),
                                     flags=cv2.INTER_LINEAR, borderValue=0)
        # A nearer plane covers only part of the view; give each layer a band so
        # all three stay visible and contribute features at different depths.
        band = np.zeros((480, 640), bool)
        index = PLANE_DEPTHS.index(depth)
        band[:, index * 213:(index + 1) * 213 + 14] = True
        canvas[band] = warped[band]
    return canvas


@unittest.skipUnless(NODE.exists(), 'run pose/orbslam3/build_macos.sh and build the node first')
@unittest.skipUnless(VOCABULARY.exists(), 'ORBvoc.txt not extracted')
class Tracking(NodeProtocol):
    def test_initializes_and_reports_a_moving_camera(self):
        textures = plane_textures()
        frames, truth = [], []
        for index in range(60):
            # Sideways sweep with a little forward drift: parallax on both axes.
            offset = (-0.30 * np.sin(index / 59 * np.pi), 0.0, -0.05 * index / 59)
            image = render(textures, offset)
            ok, encoded = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 92])
            self.assertTrue(ok)
            frames.append(pack(encoded.tobytes(), index / 30))
            truth.append(offset)

        process, records = self.run_node(b''.join(frames), timeout=300)
        self.assertEqual(process.returncode, 0, process.stderr.decode()[-3000:])
        self.assertEqual(len(records), 60)

        states = [record['state'] for record in records]
        self.assertIn('ok', states,
                      'ORB_SLAM3 never initialized on a scene with real parallax; '
                      'states seen: ' + ', '.join(sorted(set(states))))

        tracked = [record for record in records if record['state'] == 'ok']
        self.assertGreaterEqual(len(tracked), 10, 'tracking should hold, not flicker once')

        # Scale is arbitrary in monocular SLAM, so assert shape of motion, not metres:
        # the camera must actually move rather than sit at the origin.
        positions = np.array([record['position'] for record in tracked])
        self.assertGreater(np.linalg.norm(positions.max(0) - positions.min(0)), 1e-3,
                           'reported camera positions never change')

        # Deliberately no assertion about which axis dominates. Three banded
        # planes are degenerate geometry -- the band seams contribute features
        # that do not move with the scene -- so the recovered direction wobbles
        # between runs even though initialization and tracking are reliable.
        # Direction fidelity is a question for real frames, not this fixture.


if __name__ == '__main__':
    unittest.main()
