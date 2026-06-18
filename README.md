# Flock-Uconsole

A **passive BLE detector** for [Flock Safety](https://en.wikipedia.org/wiki/Flock_Safety)
ALPR cameras and **Raven** gunshot-detection units, with GPS-tagged wardrive
logging — built for the **ClockworkPi uConsole (CM5) + Hacker Gadgets AIO V2**
cyberdeck.

It's *Flock-You, but for a clockwork uConsole*: a spiritual BLE port of
[colonelpanichacks/flock-you](https://github.com/colonelpanichacks/flock-you).
Where flock-you targets an ESP32-S3 and is mostly WiFi-probe based, this is the
**BLE half**, built on the uConsole's onboard Bluetooth adapter.

> **Listen-only / passive.** It only *receives* public BLE advertisements — no
> transmit, no scan-requests, no deauth. It's for spotting surveillance
> infrastructure broadcasting in public. Know your local laws before logging.

The WiFi-probe half is **deferred** until an AC1200 module arrives (the
uConsole's stock WiFi can't do monitor mode). BLE + GPS work today.

---

## How it works

```
HCI advert ingest (_blecore)  ->  signature match (flock_match)
   ->  dedupe + audible alert  ->  GPS tag (flock_gps)  ->  JSON / CSV / KML
```

A device is a **hit** if it matches **any** of four signal families; each
detection records *which* signal(s) fired, for triage:

1. **Manufacturer company ID `0x09C8` (XUNTONG)** — strongest BLE signal,
   catches devices broadcasting no name.
2. **Device-name substring** (case-insensitive): `FS Ext Battery`, `Penguin`,
   `Flock`, `Pigvision`.
3. **MAC OUI prefix** — 31 known Flock prefixes.
4. **Raven service UUIDs** — the proprietary `0x3100`–`0x3500` services
   (GPS / power / network / upload / error) are standalone hits; the standard
   SIG services (`0x1809`/`0x180a`/`0x1819`) only corroborate, never fire alone
   (any device may advertise them).

Signatures live in [`share/flock_signatures.json`](share/flock_signatures.json) —
updatable, because Flock/Raven hardware drifts.

---

## Hardware / runtime requirements

- **BLE:** raw HCI socket on `hci0`, duplicate-filter OFF → **needs root**.
- **GPS:** u-blox on `/dev/ttyAMA0`, managed by `gpsd`. Power the rail with
  `radio gps on` (GPIO 27). flock_detect reads gpsd's JSON socket on `:2947`
  cooperatively (it does *not* stop gpsd).
  - Keep gpsd in NMEA, not UBX-binary, mode or fixes freeze:
    set `GPSD_OPTIONS="-b"` (read-only) in `/etc/default/gpsd`. flock_detect
    guards against a frozen/stale fix regardless (see below).
- **Audio:** the alert is a real wav (`alert.wav`) — the uConsole's terminal
  bell does nothing (PWM audio, no routed bell). Two deck quirks are handled
  automatically: the gated speaker amp is un-muted via `radio spk on` at
  startup, and because the tool runs as root while PipeWire lives in your user
  session, playback is dropped to `SUDO_USER` (so `sudo paplay` doesn't hit
  "Connection refused"). Test it with `sudo bin/flock_detect --test-audio`.
- **Output path** from the config must be writeable, or the tool refuses to
  start (no silent fallback).

Pure Python 3.11+ stdlib — **no pip installs**.

## GPS honesty

Every detection is stamped with the fix **mode + age**. A hit seen with no good
fix is still logged (you saw the camera) but marked `gps: none` or `gps: stale`
rather than carrying a wrong position:

- `none` — gpsd has no 2D/3D fix (`mode < 2`).
- `stale` — gpsd's `time` stopped advancing while packets kept arriving (the
  UBX-replay / frozen-fix failure documented for this deck).
- `2d` / `3d` — a live fix; lat/lon are trustworthy.

---

## Usage

```sh
git clone https://github.com/palantears/Flock-Uconsole
cd Flock-Uconsole

# live capture (needs root for the HCI socket)
sudo bin/flock_detect

# options
sudo bin/flock_detect --config my.toml      # alternate config
sudo bin/flock_detect -i hci1 --no-audio    # different adapter, silent
bin/flock_detect --print-config             # show effective config, exit

# exercise the whole pipeline with synthetic adverts — no root, no hardware:
bin/flock_detect --self-test

# amp on + play the alert tone once, then exit (run with sudo for the live path):
sudo bin/flock_detect --test-audio

# unit-test the pure matcher:
python3 tests/test_flock_match.py
```

### Install on PATH (optional)

The launcher locates `lib/` and `share/` from its own real path, so either of
these works — no extra setup, no `--lib` flag:

```sh
# A) add bin/ to your PATH (e.g. in ~/.bashrc)
export PATH="$HOME/Projects/Flock-Uconsole/bin:$PATH"

# B) symlink just the launcher into an existing PATH dir
sudo ln -s ~/Projects/Flock-Uconsole/bin/flock_detect /usr/local/bin/flock_detect
```

The symlink case works because the script resolves its location with `realpath`,
following the link back to the repo. Logs still default to `<repo>/flock_logs/`;
set an absolute `[output].path` in the config if you'd rather log elsewhere.

### Output

Output goes to `<output.path>.{jsonl,csv,kml}`:

- **`.jsonl`** — append-only event stream (one line per new device / re-alert).
- **`.csv`** — consolidated per-device snapshot (best-RSSI, count, last-seen).
- **`.kml`** — opens straight in Google Earth / OsmAnd to map where each device
  was seen (devices without a fix are omitted from the map).

Each record carries: timestamp, MAC, address-type, name(s), company ID,
matched signal(s), RSSI, lat/lon, fix mode + age.

> Run via `sudo` and the log files are root-owned. Point `[output].path` at a
> directory you're happy to have root write to.

### Configuration

See [`flock_detect.toml`](flock_detect.toml) — output path (refuse-if-not-
writeable), signature file, BLE device, gpsd socket, audio, dedupe re-alert
window. CLI flags override the config where they overlap.

---

## Layout

```
bin/
  flock_detect            the tool (headless, line-per-detection)
  make_alert_wav.py       regenerates share/alert.wav (reproducible)
lib/
  _blecore.py             raw-HCI BLE ingest + AD-structure parser
  flock_match.py          pure signature matcher (unit-tested)
  flock_gps.py            cooperative gpsd JSON reader (fix-age/mode aware)
share/
  flock_signatures.json   OUI prefixes, names, mfr IDs, Raven UUIDs — updatable
  alert.wav               bundled alert tone
tests/
  test_flock_match.py     matcher unit tests
flock_detect.toml         configuration
```

---

## Attribution

This tool stands on prior research. The detection **signatures** are sourced
from:

- **[colonelpanichacks/flock-you](https://github.com/colonelpanichacks/flock-you)**
  — origin project; the OUI prefix list and the Raven `raven_configurations.json`.
- **@NitekryDPaul / OrdoOuroborous** — the nite-oui-collection Flock OUI list.
- **Michael / [DeFlockJoplin](https://github.com/DeflockJoplin/flock-you)** — the
  `82:6b:f2` prefix and wildcard-probe field research.
- **Will Greenberg** — the BLE manufacturer ID `0x09C8` (XUNTONG) signal.
- **GainSec** — the Raven GATT service/characteristic configurations.

The BLE capture core is self-contained in this repo. All code here is original
and MIT-licensed (see [LICENSE](LICENSE)); the signature *data* above is factual
and credited to its researchers.

## Legal / ethics

Passive, receive-only detection of devices broadcasting in public. Intended for
transparency research and personal awareness of surveillance infrastructure.
You are responsible for complying with the laws of your jurisdiction.
