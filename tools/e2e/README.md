# End-to-end tests

```bash
make -C engine
python3 tools/e2e/e2e.py              # 24 checks; --no-browser skips headless Chrome
python3 tools/e2e/latency.py          # loopback latency floor
```

Both use a temporary directory (config, CA, sockets) and the engine in `--dry-run`, so they never
touch your real `/dev/uinput`, paired phones or running services. Lock/suspend are checked with
fake `loginctl`/`systemctl` scripts placed first on the server's `PATH`.

Set `PYTHON=` to the server venv's interpreter (it needs `websockets`) and `CHROME=` to a Chrome/Chromium binary if
`google-chrome` is not on `PATH`.
