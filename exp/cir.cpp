// Unit 1: create a virtual mouse via /dev/uinput and move the cursor in a circle.
// Build: g++ -std=c++17 -O2 -Wall -Wextra -o circle circle.cpp
// Run:   ./circle            (no sudo needed once the udev rule is in place)

#include <fcntl.h>
#include <linux/uinput.h>
#include <unistd.h>

#include <cerrno>
#include <cmath>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstring>

namespace {

volatile std::sig_atomic_t g_stop = 0;
void on_signal(int) { g_stop = 1; }

// One input_event write. The kernel timestamps it for us, so time stays zeroed.
bool emit(int fd, std::uint16_t type, std::uint16_t code, std::int32_t value) {
    input_event ev{};
    ev.type = type;
    ev.code = code;
    ev.value = value;
    return write(fd, &ev, sizeof ev) == static_cast<ssize_t>(sizeof ev);
}

// A "frame" of events only takes effect when SYN_REPORT follows it.
bool move_rel(int fd, int dx, int dy) {
    if (dx != 0 && !emit(fd, EV_REL, REL_X, dx)) return false;
    if (dy != 0 && !emit(fd, EV_REL, REL_Y, dy)) return false;
    return emit(fd, EV_SYN, SYN_REPORT, 0);
}

bool ioctl_ok(int fd, unsigned long req, int arg, const char* what) {
    if (ioctl(fd, req, arg) < 0) {
        std::fprintf(stderr, "ioctl %s failed: %s\n", what, std::strerror(errno));
        return false;
    }
    return true;
}

}  // namespace

int main() {
    int fd = open("/dev/uinput", O_WRONLY | O_NONBLOCK);
    if (fd < 0) {
        std::fprintf(stderr, "open /dev/uinput: %s\n(is the udev rule installed and uinput loaded?)\n",
                     std::strerror(errno));
        return 1;
    }

    // Declare capabilities BEFORE creating the device: what events it may emit.
    bool ok = ioctl_ok(fd, UI_SET_EVBIT, EV_KEY, "UI_SET_EVBIT EV_KEY") &&
              ioctl_ok(fd, UI_SET_KEYBIT, BTN_LEFT, "UI_SET_KEYBIT BTN_LEFT") &&
              ioctl_ok(fd, UI_SET_KEYBIT, BTN_RIGHT, "UI_SET_KEYBIT BTN_RIGHT") &&
              ioctl_ok(fd, UI_SET_EVBIT, EV_REL, "UI_SET_EVBIT EV_REL") &&
              ioctl_ok(fd, UI_SET_RELBIT, REL_X, "UI_SET_RELBIT REL_X") &&
              ioctl_ok(fd, UI_SET_RELBIT, REL_Y, "UI_SET_RELBIT REL_Y");
    if (!ok) return 1;

    uinput_setup setup{};
    setup.id.bustype = BUS_VIRTUAL;
    setup.id.vendor = 0x1234;   // arbitrary, not a real vendor
    setup.id.product = 0x0001;
    std::strncpy(setup.name, "phone-remote virtual mouse", UINPUT_MAX_NAME_SIZE - 1);

    if (ioctl(fd, UI_DEV_SETUP, &setup) < 0 || ioctl(fd, UI_DEV_CREATE) < 0) {
        std::fprintf(stderr, "device creation failed: %s\n", std::strerror(errno));
        return 1;
    }

    std::signal(SIGINT, on_signal);
    std::signal(SIGTERM, on_signal);

    // Give GNOME/libinput a moment to notice the new device before we use it.
    usleep(1'000'000);
    std::puts("virtual mouse created; drawing circles (Ctrl+C to stop)");

    constexpr double kRadius = 150.0;    // pixels (before pointer acceleration)
    constexpr int kStepsPerLap = 240;    // 2 seconds per lap at 120 Hz
    constexpr useconds_t kFrameUs = 8333;  // ~120 Hz

    // Send the DIFFERENCE between consecutive integer positions on the circle,
    // so rounding errors never accumulate into drift.
    const double two_pi = 6.283185307179586;
    int prev_x = static_cast<int>(std::lround(kRadius));
    int prev_y = 0;
    for (int step = 1; !g_stop && step <= 3 * kStepsPerLap; ++step) {
        const double a = two_pi * step / kStepsPerLap;
        const int x = static_cast<int>(std::lround(kRadius * std::cos(a)));
        const int y = static_cast<int>(std::lround(kRadius * std::sin(a)));
        if (!move_rel(fd, x - prev_x, y - prev_y)) {
            std::fprintf(stderr, "write failed: %s\n", std::strerror(errno));
            break;
        }
        prev_x = x;
        prev_y = y;
        usleep(kFrameUs);
    }

    // Always tear the device down, so no ghost device is left behind.
    usleep(200'000);
    ioctl(fd, UI_DEV_DESTROY);
    close(fd);
    std::puts("done");
    return 0;
}