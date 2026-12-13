// Wire protocol between the policy layer (Python) and the engine (C++).
//
// Transport: Unix domain socket, SOCK_SEQPACKET.
//   - one send() = one message, boundaries preserved, so no length prefix needed
//   - connection-oriented: the engine knows when a client dies and can release keys
//
// Layout: byte 0 is the message type. All multi-byte fields are little-endian
// (native on x86-64 and ARM64). Structs are packed so sizeof == bytes on the wire.
//
// Python equivalents (struct module):
//   MOVE        "<Bhh"   (5 bytes)  dx, dy in pixels, int16
//   BUTTON      "<BBB"   (3 bytes)  button id, down (1) / up (0)
//   SCROLL      "<Bhh"   (5 bytes)  vertical, horizontal wheel notches, int16
//   KEY         "<BHB"   (4 bytes)  Linux keycode (linux/input-event-codes.h), down/up
//   RELEASE_ALL "<B"     (1 byte)
//   ABS         "<BHH"   (5 bytes)  x, y as fractions of the whole desktop, 0..65535 (Unit 12)

#pragma once

#include <cstddef>
#include <cstdint>

namespace proto {

enum Type : std::uint8_t {
    kMove = 0x01,
    kButton = 0x02,
    kScroll = 0x03,
    kKey = 0x04,
    kReleaseAll = 0x05,
    kAbs = 0x06,
};

// Absolute coordinates span the whole desktop: 0 = left/top edge, kAbsMax = right/bottom edge.
constexpr std::uint16_t kAbsMax = 65535;

enum Button : std::uint8_t {
    kLeft = 0,
    kRight = 1,
    kMiddle = 2,
};

#pragma pack(push, 1)
struct Move {
    std::uint8_t type;
    std::int16_t dx;
    std::int16_t dy;
};
struct ButtonMsg {
    std::uint8_t type;
    std::uint8_t button;
    std::uint8_t down;
};
struct Scroll {
    std::uint8_t type;
    std::int16_t vertical;
    std::int16_t horizontal;
};
struct Key {
    std::uint8_t type;
    std::uint16_t code;
    std::uint8_t down;
};
struct ReleaseAll {
    std::uint8_t type;
};
struct Abs {
    std::uint8_t type;
    std::uint16_t x;
    std::uint16_t y;
};
#pragma pack(pop)

static_assert(sizeof(Move) == 5, "wire size of MOVE changed");
static_assert(sizeof(ButtonMsg) == 3, "wire size of BUTTON changed");
static_assert(sizeof(Scroll) == 5, "wire size of SCROLL changed");
static_assert(sizeof(Key) == 4, "wire size of KEY changed");
static_assert(sizeof(ReleaseAll) == 1, "wire size of RELEASE_ALL changed");
static_assert(sizeof(Abs) == 5, "wire size of ABS changed");

// Longest message the engine will accept; anything bigger is a protocol violation.
constexpr std::size_t kMaxMessage = 16;

}  // namespace proto
