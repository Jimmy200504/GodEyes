"""Unit tests for the ORB_SLAM3 -> pose packet translation.

These exercise SlamBridge.to_packet directly against relay.validate, so the
schema contract is checked without starting the SLAM process.
"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from relay import validate  # noqa: E402
from slam_bridge import STATES, SlamBridge, normalized, pack_frame  # noqa: E402


def record(state='ok', position=(0.2, -0.1, 0.5), quaternion=(0.0, 0.0, 0.0, 1.0)):
    return dict(ok=state == 'ok', state=state, frames=1, timestamp=0.0,
                position=list(position), quaternion_xyzw=list(quaternion))


class Translation(unittest.TestCase):
    def bridge(self, scale_factor=1.0):
        # Bypass __init__ so no ORB_SLAM3 process is started.
        instance = SlamBridge.__new__(SlamBridge)
        instance.scale_factor = scale_factor
        instance.source = 'orbslam3-mono-mac'
        instance.session_id = 'test-session'
        instance.map_id = 'orbslam3:test'
        instance.seq = 0
        instance.origin_ns = 0
        instance.last_state = None
        instance.last_pose = dict(position=[0., 0., 0.], quaternion_xyzw=[0., 0., 0., 1.])
        return instance

    def test_tracked_frame_produces_a_valid_pose_packet(self):
        packet = self.bridge().to_packet(record(), 1_000_000)
        validate(packet)
        self.assertEqual(packet['tracking'], 'tracking')
        self.assertEqual(packet['scale'], 'estimated')
        self.assertEqual(packet['capture_monotonic_ns'], 1_000_000)
        self.assertEqual(packet['position'], [0.2, -0.1, 0.5])
        self.assertIsNone(packet['tracking_reason'])

    def test_scale_factor_multiplies_position_but_not_rotation(self):
        quaternion = normalized((0.1, 0.2, 0.3, 0.9))
        packet = self.bridge(scale_factor=4.0).to_packet(
            record(position=(0.25, 0.5, -1.0), quaternion=quaternion), 0)
        validate(packet)
        self.assertEqual(packet['position'], [1.0, 2.0, -4.0])
        for got, want in zip(packet['quaternion_xyzw'], quaternion):
            self.assertAlmostEqual(got, want)
        self.assertEqual(packet['scale_factor'], 4.0)

    def test_every_node_state_maps_to_a_state_the_relay_accepts(self):
        for state in STATES:
            with self.subTest(state=state):
                packet = self.bridge().to_packet(record(state=state), 0)
                validate(packet)

    def test_unknown_state_is_reported_lost_rather_than_guessed(self):
        packet = self.bridge().to_packet(record(state='something_new'), 0)
        validate(packet)
        self.assertEqual(packet['tracking'], 'lost')
        self.assertEqual(packet['tracking_reason'], 'something_new')

    def test_non_tracking_frame_repeats_the_last_good_pose(self):
        bridge = self.bridge()
        bridge.to_packet(record(position=(1.0, 2.0, 3.0)), 0)
        packet = bridge.to_packet(record(state='lost', position=(9.9, 9.9, 9.9)), 1)
        validate(packet)
        self.assertEqual(packet['tracking'], 'lost')
        self.assertEqual(packet['position'], [1.0, 2.0, 3.0],
                         'a lost frame must not publish the tracker residue as a pose')

    def test_a_non_finite_pose_claiming_ok_is_downgraded_not_published(self):
        bridge = self.bridge()
        bridge.to_packet(record(position=(1.0, 2.0, 3.0)), 0)
        packet = bridge.to_packet(record(position=(float('nan'), 0.0, 0.0)), 1)
        validate(packet)
        self.assertEqual(packet['tracking'], 'lost')
        self.assertEqual(packet['position'], [1.0, 2.0, 3.0])

    def test_a_drifted_quaternion_is_renormalized(self):
        packet = self.bridge().to_packet(record(quaternion=(0.0, 0.0, 0.0, 1.05)), 0)
        validate(packet)  # relay rejects |q| off the unit sphere by more than 0.001
        self.assertAlmostEqual(packet['quaternion_xyzw'][3], 1.0)

    def test_sequence_numbers_increase_for_every_frame(self):
        bridge = self.bridge()
        sequences = [bridge.to_packet(record(), index)['seq'] for index in range(5)]
        self.assertEqual(sequences, [0, 1, 2, 3, 4])

    def test_scale_factor_must_be_positive(self):
        with self.assertRaises(ValueError):
            SlamBridge('node', 'vocab', 'settings', scale_factor=0)


class Framing(unittest.TestCase):
    def test_frame_header_is_length_then_timestamp(self):
        packed = pack_frame(b'abcd', 1.5)
        self.assertEqual(len(packed), 4 + 8 + 4)
        self.assertEqual(packed[:4], b'\x00\x00\x00\x04')
        self.assertEqual(packed[12:], b'abcd')


if __name__ == '__main__':
    unittest.main()
