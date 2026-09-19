// Monocular ORB_SLAM3 as a stdin/stdout filter.
//
// The Python side owns the frame WebSocket, the relay and the pose schema
// (exactly as pose/mac_frame_pose.py does for ArUco); this process only turns
// JPEGs into camera poses, so the C++ surface stays small and testable.
//
//   stdin  : repeated [uint32 be jpeg_len][float64 be timestamp_s][jpeg bytes]
//   stdout : one JSON object per frame, newline terminated
//   stderr : ORB_SLAM3's own chatter, passed through for logs
//
// No Pangolin viewer: on macOS the viewer thread calls Cocoa off the main
// thread and aborts, and the renderer is the web page anyway.

#include <arpa/inet.h>
#include <unistd.h>

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <string>
#include <vector>

#include <opencv2/opencv.hpp>

#include "System.h"

namespace {

// Big enough for a 640x480 JPEG many times over; guards against a desynced stream.
constexpr uint32_t kMaxJpegBytes = 4u * 1024u * 1024u;

bool ReadExactly(void *out, size_t want) {
    auto *cursor = static_cast<uint8_t *>(out);
    while (want > 0) {
        const ssize_t got = ::read(STDIN_FILENO, cursor, want);
        if (got == 0) return false;               // clean EOF: parent closed the pipe
        if (got < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        cursor += got;
        want -= static_cast<size_t>(got);
    }
    return true;
}

double NetworkToDouble(uint64_t be) {
    // htonll is not portable; move the bytes explicitly.
    uint64_t host = 0;
    const auto *src = reinterpret_cast<const uint8_t *>(&be);
    for (int i = 0; i < 8; ++i) host = (host << 8) | src[i];
    double value;
    std::memcpy(&value, &host, sizeof value);
    return value;
}

const char *StateName(int state) {
    switch (state) {
        case -1: return "system_not_ready";
        case 0:  return "no_images_yet";
        case 1:  return "not_initialized";
        case 2:  return "ok";
        case 3:  return "recently_lost";
        case 4:  return "lost";
        default: return "unknown";
    }
}

}  // namespace

int main(int argc, char **argv) {
    if (argc != 3) {
        std::fprintf(stderr, "usage: %s path_to_vocabulary path_to_settings\n", argv[0]);
        return 2;
    }

    // ORB_SLAM3 logs to std::cout throughout, which would interleave with the
    // pose JSON and leave the reader parsing half a line. Send everything it
    // writes to stderr instead; this process's own output goes through C stdio,
    // so stdout carries nothing but one JSON object per frame.
    std::cout.rdbuf(std::cerr.rdbuf());

    // bUseViewer = false; see the file header.
    ORB_SLAM3::System slam(argv[1], argv[2], ORB_SLAM3::System::MONOCULAR, false);

    std::vector<uint8_t> jpeg;
    uint64_t frames = 0;

    for (;;) {
        uint32_t length_be = 0;
        if (!ReadExactly(&length_be, sizeof length_be)) break;
        const uint32_t length = ntohl(length_be);
        if (length == 0 || length > kMaxJpegBytes) {
            std::fprintf(stderr, "orbslam3_node: bad frame length %u, aborting\n", length);
            return 3;
        }

        uint64_t stamp_be = 0;
        if (!ReadExactly(&stamp_be, sizeof stamp_be)) break;
        const double timestamp = NetworkToDouble(stamp_be);

        jpeg.resize(length);
        if (!ReadExactly(jpeg.data(), length)) break;

        const cv::Mat image = cv::imdecode(jpeg, cv::IMREAD_GRAYSCALE);
        if (image.empty()) {
            std::printf("{\"ok\":false,\"error\":\"jpeg_decode_failed\"}\n");
            std::fflush(stdout);
            continue;
        }

        const Sophus::SE3f Tcw = slam.TrackMonocular(image, timestamp);
        const int state = slam.GetTrackingState();
        ++frames;

        // ORB_SLAM3 returns world->camera; the pose schema wants camera->world.
        const Sophus::SE3f Twc = Tcw.inverse();
        const Eigen::Vector3f t = Twc.translation();
        const Eigen::Quaternionf q = Twc.unit_quaternion();

        // state 2 == OK. Anything else means the pose is not usable this frame;
        // report it rather than emitting a stale or identity pose as if it were real.
        std::printf(
            "{\"ok\":%s,\"state\":\"%s\",\"frames\":%llu,\"timestamp\":%.9f,"
            "\"position\":[%.9g,%.9g,%.9g],\"quaternion_xyzw\":[%.9g,%.9g,%.9g,%.9g]}\n",
            state == 2 ? "true" : "false", StateName(state),
            static_cast<unsigned long long>(frames), timestamp,
            t.x(), t.y(), t.z(), q.x(), q.y(), q.z(), q.w());
        std::fflush(stdout);
    }

    slam.Shutdown();
    return 0;
}
