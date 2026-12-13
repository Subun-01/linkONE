// engined: the mechanism layer. Owns a virtual mouse+keyboard and a virtual absolute
// pointer (both /dev/uinput), and
// executes commands received on a Unix domain socket. No network code, no policy.
//
// Build: make        Run: ./engined [--dry-run] [--socket PATH]
//
// Safety properties this daemon guarantees:
//   * every pressed key/button is tracked, and released when its client disconnects
//     (crash, kill -9, cable pulled) or sends RELEASE_ALL, so keys never get stuck
//   * only the same Linux user may connect (SO_PEERCRED) and the socket is mode 0600
//   * malformed messages drop the connection instead of being guessed at
//   * the hot path (MOVE) never logs

#include <fcntl.h>
#include <linux/uinput.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#include <bitset>
#include <cerrno>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include "protocol.h"

namespace {

volatile std::sig_atomic_t g_stop = 0;
void on_signal(int) { g_stop = 1; }

// Keycodes the virtual device declares. Events for undeclared codes are silently
// dropped by the kernel, so we reject them up front instead.
bool code_allowed(std::uint16_t code) {
    return (code >= 1 && code <= 255) || code == BTN_LEFT || code == BTN_RIGHT ||
           code == BTN_MIDDLE;
}

class VirtualDevice {
public:
    bool open(bool dry_run) {
        dry_ = dry_run;
        if (dry_) return true;  // no kernel device; events are printed instead

        fd_ = ::open("/dev/uinput", O_WRONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd_ < 0) {
            std::fprintf(stderr, "open /dev/uinput: %s\n", std::strerror(errno));
            return false;
        }
        bool ok = ctl(UI_SET_EVBIT, EV_KEY) && ctl(UI_SET_EVBIT, EV_REL);
        for (int c = 1; ok && c <= 255; ++c) ok = ctl(UI_SET_KEYBIT, c);
        ok = ok && ctl(UI_SET_KEYBIT, BTN_LEFT) && ctl(UI_SET_KEYBIT, BTN_RIGHT) &&
             ctl(UI_SET_KEYBIT, BTN_MIDDLE) && ctl(UI_SET_RELBIT, REL_X) &&
             ctl(UI_SET_RELBIT, REL_Y) && ctl(UI_SET_RELBIT, REL_WHEEL) &&
             ctl(UI_SET_RELBIT, REL_HWHEEL);
        if (!ok) return false;

        uinput_setup setup{};
        setup.id.bustype = BUS_VIRTUAL;
        setup.id.vendor = 0x1234;
        setup.id.product = 0x0002;
        std::strncpy(setup.name, "linkONE virtual input", UINPUT_MAX_NAME_SIZE - 1);
        if (ioctl(fd_, UI_DEV_SETUP, &setup) < 0 || ioctl(fd_, UI_DEV_CREATE) < 0) {
            std::fprintf(stderr, "uinput device creation: %s\n", std::strerror(errno));
            return false;
        }
        created_ = true;
        if (!open_abs()) return false;
        usleep(500'000);  // let the compositor notice the new devices
        return true;
    }

    // Second device: an absolute pointer, like a drawing tablet or a VM's "USB tablet".
    // One uinput fd creates exactly one device, so it needs its own fd. It declares ABS_X/ABS_Y
    // plus BTN_LEFT only so udev/libinput classify it as a pointer (ID_INPUT_MOUSE with absolute
    // axes); clicks still go through the main device. The compositor has a single cursor, so a
    // click after an absolute move lands at the new position.
    bool open_abs() {
        abs_fd_ = ::open("/dev/uinput", O_WRONLY | O_NONBLOCK | O_CLOEXEC);
        if (abs_fd_ < 0) {
            std::fprintf(stderr, "open /dev/uinput (abs): %s\n", std::strerror(errno));
            return false;
        }
        if (ioctl(abs_fd_, UI_SET_EVBIT, EV_KEY) < 0 || ioctl(abs_fd_, UI_SET_KEYBIT, BTN_LEFT) < 0 ||
            ioctl(abs_fd_, UI_SET_EVBIT, EV_ABS) < 0) {
            std::fprintf(stderr, "abs device bits: %s\n", std::strerror(errno));
            return false;
        }
        for (int axis : {ABS_X, ABS_Y}) {
            uinput_abs_setup a{};
            a.code = static_cast<std::uint16_t>(axis);
            a.absinfo.minimum = 0;
            a.absinfo.maximum = proto::kAbsMax;
            if (ioctl(abs_fd_, UI_ABS_SETUP, &a) < 0) {
                std::fprintf(stderr, "UI_ABS_SETUP: %s\n", std::strerror(errno));
                return false;
            }
        }
        uinput_setup setup{};
        setup.id.bustype = BUS_VIRTUAL;
        setup.id.vendor = 0x1234;
        setup.id.product = 0x0003;
        std::strncpy(setup.name, "linkONE virtual touch pointer", UINPUT_MAX_NAME_SIZE - 1);
        if (ioctl(abs_fd_, UI_DEV_SETUP, &setup) < 0 || ioctl(abs_fd_, UI_DEV_CREATE) < 0) {
            std::fprintf(stderr, "abs device creation: %s\n", std::strerror(errno));
            return false;
        }
        abs_created_ = true;
        return true;
    }

    void close() {
        release_all();
        if (created_) ioctl(fd_, UI_DEV_DESTROY);
        if (fd_ >= 0) ::close(fd_);
        if (abs_created_) ioctl(abs_fd_, UI_DEV_DESTROY);
        if (abs_fd_ >= 0) ::close(abs_fd_);
        fd_ = abs_fd_ = -1;
        created_ = abs_created_ = false;
    }

    void move(int dx, int dy) {
        if (dx != 0) emit(EV_REL, REL_X, dx);
        if (dy != 0) emit(EV_REL, REL_Y, dy);
        sync();
    }

    // Hot path like move(): no logging. Values are already in 0..kAbsMax by type.
    void abs_move(std::uint16_t x, std::uint16_t y) {
        emit(EV_ABS, ABS_X, x, true);
        emit(EV_ABS, ABS_Y, y, true);
        emit(EV_SYN, SYN_REPORT, 0, true);
    }

    void scroll(int vertical, int horizontal) {
        if (vertical != 0) emit(EV_REL, REL_WHEEL, vertical);
        if (horizontal != 0) emit(EV_REL, REL_HWHEEL, horizontal);
        sync();
    }

    // Keys and mouse buttons are both EV_KEY events with different codes.
    void key(std::uint16_t code, bool down) {
        if (!code_allowed(code)) return;
        if (down_.test(code) == down) return;  // ignore duplicate press/release
        down_.set(code, down);
        emit(EV_KEY, code, down ? 1 : 0);
        sync();
    }

    void release_all() {
        bool any = false;
        for (std::size_t c = 0; c < down_.size(); ++c) {
            if (!down_.test(c)) continue;
            emit(EV_KEY, static_cast<std::uint16_t>(c), 0);
            down_.reset(c);
            any = true;
        }
        if (any) sync();
    }

private:
    bool ctl(unsigned long req, int arg) {
        if (ioctl(fd_, req, arg) < 0) {
            std::fprintf(stderr, "ioctl 0x%lx(%d): %s\n", req, arg, std::strerror(errno));
            return false;
        }
        return true;
    }

    void sync() { emit(EV_SYN, SYN_REPORT, 0); }

    void emit(std::uint16_t type, std::uint16_t code, std::int32_t value, bool to_abs = false) {
        int fd = to_abs ? abs_fd_ : fd_;
        if (dry_) {  // test mode only: never enabled during real use
            std::printf("EV type=%u code=%u value=%d%s\n", type, code, value, to_abs ? " dev=abs" : "");
            std::fflush(stdout);
            return;
        }
        input_event ev{};
        ev.type = type;
        ev.code = code;
        ev.value = value;
        if (write(fd, &ev, sizeof ev) != static_cast<ssize_t>(sizeof ev) && !write_err_logged_) {
            std::fprintf(stderr, "uinput write failed: %s (further errors suppressed)\n",
                         std::strerror(errno));
            write_err_logged_ = true;
        }
    }

    int fd_ = -1;
    int abs_fd_ = -1;
    bool dry_ = false;
    bool created_ = false;
    bool abs_created_ = false;
    bool write_err_logged_ = false;
    std::bitset<KEY_CNT> down_;
};

// Decode one message. Returns false on any protocol violation.
// memcpy into a struct avoids unaligned reads of the packed wire bytes.
bool dispatch(VirtualDevice& dev, const std::uint8_t* buf, std::size_t n) {
    if (n == 0) return false;
    switch (buf[0]) {
        case proto::kMove: {
            proto::Move m;
            if (n != sizeof m) return false;
            std::memcpy(&m, buf, sizeof m);
            dev.move(m.dx, m.dy);
            return true;
        }
        case proto::kButton: {
            proto::ButtonMsg m;
            if (n != sizeof m) return false;
            std::memcpy(&m, buf, sizeof m);
            std::uint16_t code;
            switch (m.button) {
                case proto::kLeft: code = BTN_LEFT; break;
                case proto::kRight: code = BTN_RIGHT; break;
                case proto::kMiddle: code = BTN_MIDDLE; break;
                default: return false;
            }
            dev.key(code, m.down != 0);
            return true;
        }
        case proto::kScroll: {
            proto::Scroll m;
            if (n != sizeof m) return false;
            std::memcpy(&m, buf, sizeof m);
            dev.scroll(m.vertical, m.horizontal);
            return true;
        }
        case proto::kKey: {
            proto::Key m;
            if (n != sizeof m) return false;
            std::memcpy(&m, buf, sizeof m);
            dev.key(m.code, m.down != 0);
            return true;
        }
        case proto::kAbs: {
            proto::Abs m;
            if (n != sizeof m) return false;
            std::memcpy(&m, buf, sizeof m);
            dev.abs_move(m.x, m.y);
            return true;
        }
        case proto::kReleaseAll:
            if (n != sizeof(proto::ReleaseAll)) return false;
            dev.release_all();
            return true;
        default:
            return false;
    }
}

std::string default_socket_path() {
    const char* rt = std::getenv("XDG_RUNTIME_DIR");
    return std::string(rt ? rt : "/tmp") + "/linkone/engine.sock";
}

int make_listener(const std::string& path) {
    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    if (path.size() >= sizeof addr.sun_path) {
        std::fprintf(stderr, "socket path too long\n");
        return -1;
    }
    std::memcpy(addr.sun_path, path.c_str(), path.size() + 1);

    std::string dir = path.substr(0, path.find_last_of('/'));
    if (mkdir(dir.c_str(), 0700) < 0 && errno != EEXIST) {
        std::fprintf(stderr, "mkdir %s: %s\n", dir.c_str(), std::strerror(errno));
        return -1;
    }

    int fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0) {
        std::perror("socket");
        return -1;
    }
    unlink(path.c_str());  // remove a stale socket from a previous run
    if (bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof addr) < 0 ||
        chmod(path.c_str(), 0600) < 0 || listen(fd, 4) < 0) {
        std::fprintf(stderr, "bind/listen %s: %s\n", path.c_str(), std::strerror(errno));
        ::close(fd);
        return -1;
    }
    return fd;
}

bool peer_is_same_user(int client_fd) {
    ucred cred{};
    socklen_t len = sizeof cred;
    if (getsockopt(client_fd, SOL_SOCKET, SO_PEERCRED, &cred, &len) < 0) return false;
    return cred.uid == geteuid();
}

}  // namespace

int main(int argc, char** argv) {
    bool dry_run = false;
    std::string path = default_socket_path();
    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--dry-run") == 0) {
            dry_run = true;
        } else if (std::strcmp(argv[i], "--socket") == 0 && i + 1 < argc) {
            path = argv[++i];
        } else {
            std::fprintf(stderr, "usage: %s [--dry-run] [--socket PATH]\n", argv[0]);
            return 2;
        }
    }

    // No SA_RESTART: a signal must interrupt poll() so the loop can notice g_stop.
    struct sigaction sa{};
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGINT, &sa, nullptr);
    sigaction(SIGTERM, &sa, nullptr);
    signal(SIGPIPE, SIG_IGN);

    VirtualDevice dev;
    if (!dev.open(dry_run)) return 1;
    int listener = make_listener(path);
    if (listener < 0) {
        dev.close();
        return 1;
    }
    std::fprintf(stderr, "engined ready%s on %s\n", dry_run ? " (dry-run)" : "", path.c_str());

    std::vector<pollfd> fds;
    fds.push_back({listener, POLLIN, 0});

    while (!g_stop) {
        if (poll(fds.data(), fds.size(), -1) < 0) {
            if (errno == EINTR) continue;
            std::perror("poll");
            break;
        }

        if (fds[0].revents & POLLIN) {
            int c = accept4(listener, nullptr, nullptr, SOCK_NONBLOCK | SOCK_CLOEXEC);
            if (c >= 0) {
                if (peer_is_same_user(c)) {
                    fds.push_back({c, POLLIN, 0});
                } else {
                    ::close(c);
                }
            }
        }

        for (std::size_t i = 1; i < fds.size();) {
            bool drop = false;
            if (fds[i].revents & (POLLIN | POLLHUP | POLLERR)) {
                // Drain everything queued from this client.
                for (;;) {
                    std::uint8_t buf[proto::kMaxMessage];
                    // MSG_TRUNC makes recv return the real message size even if it
                    // was larger than buf, so oversized messages are detectable.
                    ssize_t n = recv(fds[i].fd, buf, sizeof buf, MSG_TRUNC);
                    if (n > 0) {
                        if (static_cast<std::size_t>(n) > sizeof buf ||
                            !dispatch(dev, buf, static_cast<std::size_t>(n))) {
                            drop = true;  // protocol violation
                            break;
                        }
                    } else if (n == 0) {
                        drop = true;  // client closed
                        break;
                    } else if (errno == EAGAIN || errno == EWOULDBLOCK) {
                        break;
                    } else if (errno != EINTR) {
                        drop = true;
                        break;
                    }
                }
            }
            if (drop) {
                ::close(fds[i].fd);
                fds.erase(fds.begin() + static_cast<std::ptrdiff_t>(i));
                dev.release_all();  // the key-safety guarantee
            } else {
                ++i;
            }
        }
    }

    std::fprintf(stderr, "engined shutting down\n");
    for (std::size_t i = 1; i < fds.size(); ++i) ::close(fds[i].fd);
    ::close(listener);
    unlink(path.c_str());
    dev.close();
    return 0;
}
