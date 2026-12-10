#!/usr/bin/env bash
set -euo pipefail

# Clean up stale Chromium lock files if a previous container exited abruptly
PROFILE_BASE="${CHROME_PROFILE_DIR:-/app/.browser_profile}"
rm -f "${PROFILE_BASE}/chrome_profile/SingletonLock" \
      "${PROFILE_BASE}/chrome_profile/SingletonSocket" \
      "${PROFILE_BASE}/chrome_profile/SingletonCookie" 2>/dev/null || true

# Start PulseAudio with a virtual null sink so Chrome playback is captured via meet_sink.monitor
pulseaudio --check 2>/dev/null || pulseaudio --start --exit-idle-time=-1 --disallow-exit
if ! pactl list short sinks | grep -q "meet_sink"; then
    pactl load-module module-null-sink sink_name=meet_sink sink_properties=device.description=Meet_Sink >/dev/null
fi
pactl set-default-sink meet_sink

# Start a virtual X display so Chrome runs with HEADLESS=false (better Meet compatibility)
export DISPLAY="${DISPLAY:-:99}"
Xvfb "${DISPLAY}" -screen 0 1280x900x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &
XVFB_PID=$!

cleanup() {
    kill "${XVFB_PID}" 2>/dev/null || true
}
trap cleanup EXIT

for _ in $(seq 1 30); do
    if [ -e "/tmp/.X11-unix/X${DISPLAY#:}" ]; then
        break
    fi
    sleep 0.2
done

# Expose VNC on port 5900 during setup-login (or when ENABLE_VNC=true) for manual Google sign-in
if [ "${ENABLE_VNC:-false}" = "true" ] || [ "${1:-}" = "setup-login" ]; then
    x11vnc -display "${DISPLAY}" -forever -nopw -shared -rfbport 5900 >/tmp/x11vnc.log 2>&1 &
fi

exec /app/.venv/bin/python main.py "$@"
