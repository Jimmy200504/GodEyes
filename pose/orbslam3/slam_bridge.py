"""Turn orbslam3_node's stdout into pose packets for the existing relay.

Kept separate from the WebSocket/HTTP plumbing so the translation from
ORB_SLAM3 output to the pose schema can be tested without a board or a socket.
"""
import collections
import json
import math
import struct
import subprocess
import uuid

# orbslam3_node tracking state -> the four states pose/relay.py accepts.
# `recently_lost` is ORB_SLAM3 attempting to recover against the existing map,
# which is exactly what the schema calls `relocalizing`.
STATES = {
    'ok': 'tracking',
    'recently_lost': 'relocalizing',
    'lost': 'lost',
    'not_initialized': 'initializing',
    'no_images_yet': 'initializing',
    'system_not_ready': 'initializing',
}


def pack_frame(jpeg, timestamp):
    """Frame the node's stdin protocol: length, timestamp, payload."""
    return struct.pack('!I', len(jpeg)) + struct.pack('!d', float(timestamp)) + jpeg


def normalized(quaternion):
    """Renormalize a quaternion; the relay rejects any that drifts off the unit sphere."""
    length = math.sqrt(sum(value * value for value in quaternion))
    return [value / length for value in quaternion]


class SlamBridge:
    """Feeds JPEGs to orbslam3_node and formats what comes back.

    Monocular SLAM has no metric scale: ORB_SLAM3's units are fixed arbitrarily
    when the map initializes. `scale_factor` converts those units to something
    the renderer can use, and the packets are labelled `estimated` rather than
    `metric` so the front end shows them as uncalibrated.
    """

    def __init__(self, node, vocabulary, settings, scale_factor=1.0, source='orbslam3-mono-mac'):
        if scale_factor <= 0:
            raise ValueError('scale factor must be positive')
        self.scale_factor = float(scale_factor)
        self.source = source
        self.session_id = str(uuid.uuid4())
        # One ORB_SLAM3 process owns one map. If the tracker ever rebuilds its
        # map the world origin moves, which is a new map_id; see reset().
        self.map_id = f'orbslam3:{self.session_id[:8]}'
        self.seq = 0
        self.origin_ns = None
        self.last_state = None
        # Held so a non-tracking frame reports the last known pose instead of
        # whatever TrackMonocular left in its return value.
        self.last_pose = dict(position=[0., 0., 0.], quaternion_xyzw=[0., 0., 0., 1.])
        # Non-JSON lines seen on the node's stdout, kept bounded for diagnosis.
        self.stray_output = collections.deque(maxlen=20)
        self.process = subprocess.Popen(
            [str(node), str(vocabulary), str(settings)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)

    def track(self, jpeg, capture_ns):
        """Push one frame through the node and return (packet, raw_record).

        Blocks until the node answers, which paces the caller to whatever rate
        ORB_SLAM3 can sustain and stops frames piling up in the pipe.
        """
        if self.origin_ns is None:
            self.origin_ns = capture_ns
        # Source-relative, like the ArUco path: board and Mac clocks are unrelated.
        relative_ns = max(0, capture_ns - self.origin_ns)
        self.process.stdin.write(pack_frame(jpeg, relative_ns / 1e9))
        # The node sends ORB_SLAM3's own logging to stderr, so stdout should be
        # pure JSON. Skip anything else rather than dropping the frame: a stray
        # line from a library is not a reason to tear down the SLAM session.
        while True:
            line = self.process.stdout.readline()
            if not line:
                raise RuntimeError('orbslam3_node exited: ' + str(self.process.poll()))
            if line.lstrip().startswith(b'{'):
                break
            self.stray_output.append(line.rstrip()[:200])
        record = json.loads(line)
        if 'state' not in record:
            return None, record  # e.g. a frame the node could not decode
        return self.to_packet(record, relative_ns), record

    @staticmethod
    def usable(record):
        """Reject a pose the relay would refuse: non-finite, or a degenerate rotation."""
        values = list(record['position']) + list(record['quaternion_xyzw'])
        if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in values):
            return False
        return math.sqrt(sum(v * v for v in record['quaternion_xyzw'])) > 1e-6

    def to_packet(self, record, relative_ns):
        tracking = STATES.get(record['state'], 'lost')
        # Only a tracked frame carries a meaningful pose. Outside that,
        # TrackMonocular's return value is not a pose the renderer should use,
        # so repeat the last good one and let `tracking` say it is not live.
        if tracking == 'tracking' and self.usable(record):
            self.last_pose = dict(position=list(record['position']),
                                  quaternion_xyzw=normalized(record['quaternion_xyzw']))
        elif tracking == 'tracking':
            tracking = 'lost'  # claimed OK but the numbers are not usable
        position = [value * self.scale_factor for value in self.last_pose['position']]
        packet = dict(
            version=1, frame='opencv-c2w', source=self.source,
            session_id=self.session_id, map_id=self.map_id, seq=self.seq,
            capture_monotonic_ns=int(relative_ns),
            tracking=tracking, tracking_reason=None if tracking == 'tracking' else record['state'],
            scale='estimated', scale_factor=self.scale_factor,
            position=position, quaternion_xyzw=list(self.last_pose['quaternion_xyzw']))
        self.seq += 1
        self.last_state = record['state']
        return packet

    def close(self):
        if self.process.poll() is None:
            try:
                self.process.stdin.close()
            except OSError:
                pass
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
