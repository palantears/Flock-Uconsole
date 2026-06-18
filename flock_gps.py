#!/usr/bin/env python3
"""
flock_gps — cooperative gpsd JSON-socket reader with fix-age + mode awareness.

Connects to gpsd's TCP JSON socket (default localhost:2947), sends ?WATCH, and
tracks the latest TPV (time-position-velocity) report in a background thread.
Rather than stopping gpsd to read the raw UART, this rides alongside gpsd over
its JSON socket, so it never fights for the serial port.

Two failure modes are guarded, both documented for this deck:

  * mode < 2  — gpsd has no 2D/3D fix yet (cold start, indoors). lat/lon are
    meaningless; status -> "none".
  * frozen fix — gpsd can replay a STALE position while the u-blox is in UBX
    binary mode or the link is corrupted: mode looks like 3 and lat/lon look
    valid, but the gpsd `time` field stops advancing. We track when `time`
    last *changed*; if it hasn't moved within `stale_after` seconds while
    packets keep arriving, status -> "stale".

current() returns a snapshot the logger stamps onto every detection, so a hit
recorded with no good fix is still logged (you saw the camera) but marked
honestly as gps none/stale rather than carrying a wrong position.

Pure stdlib (socket + json + threading). No root needed.
"""
import json
import socket
import threading
import time


class GpsReader(threading.Thread):
    def __init__(self, host="127.0.0.1", port=2947, stale_after=5.0):
        super().__init__(daemon=True)
        self.host = host
        self.port = port
        self.stale_after = stale_after
        self.stop = threading.Event()
        self._lock = threading.Lock()
        # latest parsed TPV state
        self._lat = None
        self._lon = None
        self._alt = None
        self._mode = 0
        self._fix_time = None              # gpsd 'time' string of last TPV
        self._fix_time_changed_mono = None  # monotonic when 'time' last advanced
        self._last_rx_mono = None          # monotonic of last TPV received at all
        self.connected = False
        self.error = None

    # -- background loop ---------------------------------------------------
    def run(self):
        while not self.stop.is_set():
            try:
                self._session()
            except OSError as e:
                self.connected = False
                self.error = str(e)
                # brief backoff before reconnecting
                self.stop.wait(2.0)

    def _session(self):
        with socket.create_connection((self.host, self.port), timeout=4) as s:
            s.settimeout(1.0)
            s.sendall(b'?WATCH={"enable":true,"json":true};\n')
            self.connected = True
            self.error = None
            buf = b""
            while not self.stop.is_set():
                try:
                    chunk = s.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break  # gpsd closed; outer loop reconnects
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.strip()
                    if line:
                        self._ingest(line)
        self.connected = False

    def _ingest(self, line):
        try:
            o = json.loads(line)
        except ValueError:
            return
        if o.get("class") != "TPV":
            return
        now = time.monotonic()
        ftime = o.get("time")
        with self._lock:
            self._last_rx_mono = now
            self._mode = o.get("mode", 0) or 0
            if self._mode >= 2:
                if o.get("lat") is not None:
                    self._lat = o.get("lat")
                    self._lon = o.get("lon")
                    self._alt = o.get("alt")
            # track when the gpsd time string actually advances (frozen guard)
            if ftime and ftime != self._fix_time:
                self._fix_time = ftime
                self._fix_time_changed_mono = now

    # -- snapshot ----------------------------------------------------------
    def current(self):
        """Return a fix snapshot dict the logger stamps on each detection.

        Keys: status ("3d"/"2d"/"none"/"stale"), mode, lat, lon, alt,
        fix_time (gpsd ISO string), age (seconds since the fix's time last
        advanced, or None).
        """
        now = time.monotonic()
        with self._lock:
            mode = self._mode
            lat, lon, alt = self._lat, self._lon, self._alt
            fix_time = self._fix_time
            changed = self._fix_time_changed_mono
            last_rx = self._last_rx_mono

        age = None
        if changed is not None:
            age = round(now - changed, 1)

        # No usable fix yet.
        if mode < 2 or lat is None:
            status = "none"
        # Have a fix, but gpsd's clock stopped advancing while data still flows
        # (or we've simply heard nothing recently): the replayed/frozen case.
        elif age is not None and age > self.stale_after:
            status = "stale"
        elif last_rx is not None and (now - last_rx) > self.stale_after:
            status = "stale"
        else:
            status = "3d" if mode >= 3 else "2d"

        snap = {
            "status": status, "mode": mode, "fix_time": fix_time, "age": age,
            "lat": lat if status in ("2d", "3d") else None,
            "lon": lon if status in ("2d", "3d") else None,
            "alt": alt if status in ("2d", "3d") else None,
        }
        return snap


def open_gps(host="127.0.0.1", port=2947, stale_after=5.0):
    """Construct + start a GpsReader. Returns it immediately (fix arrives async)."""
    r = GpsReader(host, port, stale_after)
    r.start()
    return r


if __name__ == "__main__":
    # quick manual check: print the fix snapshot once a second
    import sys
    r = open_gps()
    try:
        for _ in range(int(sys.argv[1]) if len(sys.argv) > 1 else 10):
            time.sleep(1)
            print(r.current())
    except KeyboardInterrupt:
        pass
    finally:
        r.stop.set()
