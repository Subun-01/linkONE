# Latency log

Measure, then claim. This file is where the numbers live; replace the blanks with your own.

## How to measure

1. Phone and PC on the same Wi-Fi (note the band: 2.4 GHz or 5 GHz).
2. Open the app, tap the status bar to show the latency overlay, leave it for 30 s.
3. Note p50 / p95 of the round-trip time (RTT) and the frame rate shown.
4. Run once idle, once while moving the cursor continuously, once with the PC under load.

RTT here is phone -> server -> phone over the WebSocket. It excludes the last hop
(engine -> kernel -> screen), which is a few hundred microseconds.

## Results

| Date | Phone | Wi-Fi (band / router) | p50 RTT | p95 RTT | Notes |
|---|---|---|---|---|---|
| | | | | | |

## Budget (what "good" looks like)

| Stage | Target |
|---|---|
| Touch event -> batched frame (once per animation frame) | <= 16 ms |
| Wi-Fi round trip | 3-15 ms typical, spikes happen |
| Server + engine + uinput | < 1 ms |
| Felt latency | under ~50 ms feels instant |

## Ideas when the numbers are bad

- Disable Wi-Fi power saving on the PC: `iwconfig` / `iw dev wlan0 set power_save off`.
- Prefer 5 GHz; avoid crowded channels.
- Check for bufferbloat: other traffic on the network inflates p95.
- Sticking point is almost always the radio, not the code. Prove it: compare with `ping <phone>`.
