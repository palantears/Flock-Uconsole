#!/usr/bin/env python3
"""
_blecore — raw-HCI BLE advertising ingest + AD-structure parser.

A self-contained BLE capture/parse core for flock_detect, with no external
dependencies. It does exactly what the detector needs: open an HCI socket, run a continuous passive LE
scan with duplicate filtering OFF (so every advertising-channel broadcast is
seen), and decode LE Advertising / Extended Advertising reports into packet
dicts with fully-parsed AD structures.

Critical gotcha preserved from the original: the HCI RX filter struct must be
the padded 16-byte form (`<IQHxx`), or setsockopt(HCI_FILTER) rejects EINVAL.

Pure stdlib. Needs root (raw HCI socket + scan control).

A parsed packet is a dict:
    seq, ts, event_type, addr_type, addr (6 bytes, LE), addr_str (AA:BB:..),
    rssi (dBm), adv_data (bytes), ads ([(ad_type, bytes), ...]), raw, ext

Helper extractors (names / company id / service uuids) are provided so callers
don't re-walk the AD list.
"""
import select
import socket
import struct
import threading
import time
from collections import deque

# ---- HCI constants -------------------------------------------------------
HCI_COMMAND_PKT = 0x01
HCI_EVENT_PKT = 0x04
EVT_LE_META_EVENT = 0x3E
LE_ADVERTISING_REPORT = 0x02
LE_EXT_ADVERTISING_REPORT = 0x0D
OGF_LE_CTL = 0x08
OCF_LE_SET_SCAN_PARAMETERS = 0x000B
OCF_LE_SET_SCAN_ENABLE = 0x000C

EVENT_TYPE_NAME = {
    0x00: "ADV_IND", 0x01: "ADV_DIRECT_IND", 0x02: "ADV_SCAN_IND",
    0x03: "ADV_NONCONN_IND", 0x04: "SCAN_RSP",
}
ADDR_TYPE_NAME = {
    0x00: "public", 0x01: "random", 0x02: "public-id", 0x03: "random-id",
}

# AD types we care about for extraction.
AD_SHORT_NAME = 0x08
AD_COMPLETE_NAME = 0x09
AD_UUID16_INCOMPLETE = 0x02
AD_UUID16_COMPLETE = 0x03
AD_UUID128_INCOMPLETE = 0x06
AD_UUID128_COMPLETE = 0x07
AD_MANUFACTURER = 0xFF


def cmd_opcode(ogf, ocf):
    return (ogf << 10) | ocf


def hci_send_cmd(sock, ogf, ocf, params=b""):
    pkt = struct.pack("<BHB", HCI_COMMAND_PKT, cmd_opcode(ogf, ocf), len(params)) + params
    sock.send(pkt)


def open_hci(dev_id, active=False):
    """Open + configure a raw HCI socket and start LE scanning.

    active=False (default) = passive, listen-only: we never transmit scan
    requests. That is the whole point here — purely receive public adverts.
    """
    sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
    sock.bind((dev_id,))
    # RX filter: deliver HCI event packets only, all event codes.
    # struct hci_filter is padded to 16 bytes; the kernel rejects a short copy.
    flt = struct.pack("<IQHxx", 1 << HCI_EVENT_PKT, 0xFFFFFFFFFFFFFFFF, 0)
    sock.setsockopt(socket.SOL_HCI, socket.HCI_FILTER, flt)
    # Stop any in-progress scan, set params, (re)enable with duplicates OFF so
    # we see every single packet -- the whole point of a sniffer.
    scan_type = 0x01 if active else 0x00          # active TX scan-reqs vs passive listen
    interval = window = 0x0010                      # 10ms / 10ms == continuous scan
    try:
        hci_send_cmd(sock, OGF_LE_CTL, OCF_LE_SET_SCAN_ENABLE, struct.pack("<BB", 0x00, 0x00))
        hci_send_cmd(sock, OGF_LE_CTL, OCF_LE_SET_SCAN_PARAMETERS,
                     struct.pack("<BHHBB", scan_type, interval, window, 0x00, 0x00))
        hci_send_cmd(sock, OGF_LE_CTL, OCF_LE_SET_SCAN_ENABLE, struct.pack("<BB", 0x01, 0x00))
    except OSError as e:
        sock.close()
        raise RuntimeError("failed to start LE scan: %s "
                           "(adapter down? try: sudo hciconfig hci%d up)" % (e, dev_id))
    return sock


def close_hci(sock):
    try:
        hci_send_cmd(sock, OGF_LE_CTL, OCF_LE_SET_SCAN_ENABLE, struct.pack("<BB", 0x00, 0x00))
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


# ---- parsing -------------------------------------------------------------
def parse_ad_structures(data):
    out, i = [], 0
    while i < len(data):
        length = data[i]
        if length == 0:
            break
        if i + 1 + length > len(data):
            out.append((-1, data[i + 1:]))  # truncated
            break
        out.append((data[i + 1], data[i + 2:i + 1 + length]))
        i += 1 + length
    return out


def parse_hci_event(data, counter):
    """Return a list of packet dicts (usually one) parsed from one HCI event.

    `counter` is a one-element list used as a shared monotonic sequence number,
    matching the original's call convention.
    """
    if len(data) < 3 or data[0] != HCI_EVENT_PKT:
        return []
    plen = data[2]
    params = data[3:3 + plen]
    if not params or data[1] != EVT_LE_META_EVENT:
        return []
    sub = params[0]
    if sub == LE_ADVERTISING_REPORT:
        return _parse_legacy(params, data, counter, ext=False)
    if sub == LE_EXT_ADVERTISING_REPORT:
        return _parse_ext(params, data, counter)
    return []


def _mk(counter, et, at, addr, rssi, adv, raw, ext):
    addr_str = ":".join("%02X" % b for b in reversed(addr))
    return {
        "seq": counter, "ts": time.time(), "event_type": et, "addr_type": at,
        "addr": addr, "addr_str": addr_str, "rssi": rssi,
        "adv_data": adv, "ads": parse_ad_structures(adv), "raw": raw, "ext": ext,
    }


def _parse_legacy(params, raw, counter, ext):
    out = []
    try:
        num = params[1]
        i = 2
        for _ in range(num):
            et = params[i]; at = params[i + 1]
            addr = params[i + 2:i + 8]; i += 8
            dlen = params[i]; i += 1
            adv = params[i:i + dlen]; i += dlen
            rssi = params[i]; i += 1
            rssi = rssi - 256 if rssi > 127 else rssi
            out.append(_mk(counter[0], et, at, addr, rssi, adv, raw, ext))
            counter[0] += 1
    except IndexError:
        pass
    return out


def _parse_ext(params, raw, counter):
    out = []
    try:
        num = params[1]
        i = 2
        for _ in range(num):
            et = params[i] | (params[i + 1] << 8); i += 2
            at = params[i]; i += 1
            addr = params[i:i + 6]; i += 6
            i += 3                       # primary_phy, secondary_phy, adv_sid
            i += 1                       # tx_power
            rssi = params[i]; i += 1
            rssi = rssi - 256 if rssi > 127 else rssi
            i += 2                       # periodic_adv_interval
            i += 1 + 6                   # direct_addr_type + direct_addr
            dlen = params[i]; i += 1
            adv = params[i:i + dlen]; i += dlen
            out.append(_mk(counter[0], et & 0x07, at, addr, rssi, adv, raw, True))
            counter[0] += 1
    except IndexError:
        pass
    return out


# ---- AD extraction helpers (so callers needn't re-walk the AD list) ------
def addr_type_name(at):
    return ADDR_TYPE_NAME.get(at, "0x%02X" % at)


def pdu_name(p):
    if p["ext"]:
        return "EXT_ADV"
    return EVENT_TYPE_NAME.get(p["event_type"], "0x%02X" % p["event_type"])


def extract_names(p):
    """All advertised names (shortened + complete), decoded, stripped."""
    names = []
    for t, d in p["ads"]:
        if t in (AD_SHORT_NAME, AD_COMPLETE_NAME):
            s = d.decode("utf-8", "replace").strip("\x00").strip()
            if s:
                names.append(s)
    return names


def extract_company_ids(p):
    """Manufacturer-data company IDs (ints) from all 0xFF AD structures."""
    cids = []
    for t, d in p["ads"]:
        if t == AD_MANUFACTURER and len(d) >= 2:
            cids.append(d[0] | (d[1] << 8))
    return cids


def extract_uuid16s(p):
    """All advertised 16-bit service UUIDs (ints), from complete + incomplete
    16-bit lists AND any 16-bit UUIDs riding the standard base inside 128-bit
    lists (0000XXXX-0000-1000-8000-00805f9b34fb -> XXXX)."""
    uuids = set()
    for t, d in p["ads"]:
        if t in (AD_UUID16_INCOMPLETE, AD_UUID16_COMPLETE):
            for j in range(0, len(d) - 1, 2):
                uuids.add(d[j] | (d[j + 1] << 8))
        elif t in (AD_UUID128_INCOMPLETE, AD_UUID128_COMPLETE):
            for j in range(0, len(d) - 15, 16):
                chunk = d[j:j + 16]
                # standard base: bytes 0-11 fixed, the 16-bit value at [12:14] (LE)
                if chunk[0:12] == BT_BASE_LO12 and chunk[14:16] == BT_BASE_HI2:
                    uuids.add(chunk[12] | (chunk[13] << 8))
    return uuids


# A 16-bit UUID 0000XXXX-0000-1000-8000-00805f9b34fb is carried in a 128-bit AD
# list little-endian (reversed): fb 34 9b 5f 80 00 00 80 00 10 00 00 XX XX 00 00.
# So bytes [0:12] are the fixed low base, [12:14] is XX XX (LE), [14:16] is 00 00.
BT_BASE_LO12 = bytes.fromhex("fb349b5f8000008000100000")
BT_BASE_HI2 = b"\x00\x00"


# ---- capture thread ------------------------------------------------------
class Sniffer(threading.Thread):
    """Background HCI capture. Pushes parsed packet dicts to a thread-safe
    deque; callers poll drain() to get new packets since the last call.
    """

    def __init__(self, dev_id, active=False, bufsize=512):
        super().__init__(daemon=True)
        self.dev_id = dev_id
        self.active = active
        self.packets = deque(maxlen=bufsize)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.total = 0
        self.error = None
        self._counter = [0]
        self._drained = 0     # seq high-water mark already handed to caller

    def run(self):
        try:
            sock = open_hci(self.dev_id, self.active)
        except Exception as e:                       # surface to caller
            self.error = str(e)
            return
        try:
            while not self.stop.is_set():
                r, _, _ = select.select([sock], [], [], 0.4)
                if not r:
                    continue
                try:
                    data = sock.recv(260)
                except OSError:
                    continue
                for pkt in parse_hci_event(data, self._counter):
                    self.total += 1
                    with self.lock:
                        self.packets.append(pkt)
        finally:
            close_hci(sock)

    def drain(self):
        """Return packets captured since the previous drain(), in order."""
        with self.lock:
            snap = list(self.packets)
        fresh = [p for p in snap if p["seq"] >= self._drained]
        if fresh:
            self._drained = fresh[-1]["seq"] + 1
        return fresh
