#!/usr/bin/env python3
"""
flock_match — pure signature matcher for flock_detect.

No IO, no sockets, no globals: load a signature dict, hand it a parsed BLE
packet (from _blecore), get back the list of signals that fired. Easy to unit
test against synthetic adverts (see test_flock_match.py).

Four signal families, OR'd — a device matching ANY is a hit:
  1. manufacturer company id (0x09C8 XUNTONG)  -> "mfr:XUNTONG"
  2. device-name substring (case-insensitive)  -> "name:<substr>"
  3. MAC OUI prefix                             -> "oui:<prefix>"
  4. Raven service UUID                          -> "raven:<group>"
       proprietary UUIDs (0x3100-0x3500) are standalone hits;
       standard SIG UUIDs (0x1809/0x180a/0x1819) corroborate only and never
       fire on their own (any device may advertise them).

A Signatures object precompiles the file into fast lookup structures and is
reused across every packet.
"""
import _blecore as ble


def _norm_uuid(s):
    """'0x3100' / '3100' / 0x3100 -> int."""
    if isinstance(s, int):
        return s
    return int(str(s), 16)


class Signatures:
    """Compiled signature tables, built once from the JSON dict."""

    def __init__(self, data):
        self.version = data.get("version", "?")
        # mfr ids: int -> friendly name
        self.company_ids = {}
        for m in data.get("manufacturer_ids", []):
            self.company_ids[_norm_uuid(m["id"])] = m.get("name", "0x%04X" % _norm_uuid(m["id"]))
        # name substrings, lowercased for case-insensitive contains
        self.name_subs = [(s, s.lower()) for s in data.get("name_substrings", [])]
        # oui prefixes: normalize to lowercase "aa:bb:cc"
        self.oui_prefixes = set()
        for o in data.get("oui_prefixes", []):
            self.oui_prefixes.add(o.strip().lower())
        # raven uuids
        rv = data.get("raven_service_uuids", {})
        self.raven_proprietary = {_norm_uuid(u["uuid"]): u.get("group", "raven")
                                  for u in rv.get("proprietary", [])}
        self.raven_standard = {_norm_uuid(u["uuid"]): u.get("group", "raven")
                               for u in rv.get("standard", [])}

    # -- individual signal tests -------------------------------------------
    def _match_mfr(self, p):
        out = []
        for cid in ble.extract_company_ids(p):
            if cid in self.company_ids:
                out.append("mfr:%s" % self.company_ids[cid])
        return out

    def _match_name(self, p):
        out = []
        names = ble.extract_names(p)
        for orig, low in self.name_subs:
            if any(low in n.lower() for n in names):
                out.append("name:%s" % orig)
        return out

    def _match_oui(self, p):
        # addr_str is "AA:BB:CC:DD:EE:FF"; prefix is first 3 octets.
        prefix = p["addr_str"].lower()[:8]
        if prefix in self.oui_prefixes:
            return ["oui:%s" % prefix]
        return []

    def _match_raven(self, p):
        out = []
        uuids = ble.extract_uuid16s(p)
        for u in sorted(uuids):
            if u in self.raven_proprietary:
                out.append("raven:%s" % self.raven_proprietary[u])
        # standard SIG services corroborate only when a proprietary Raven UUID
        # already fired — never standalone (they'd false-positive on any
        # thermometer / device-info peripheral).
        if out:
            for u in sorted(uuids):
                if u in self.raven_standard:
                    out.append("raven-std:%s" % self.raven_standard[u])
        return out

    # -- public API --------------------------------------------------------
    def match(self, p):
        """Return the list of matched signal tags for packet p ([] = no hit)."""
        signals = []
        signals += self._match_mfr(p)
        signals += self._match_name(p)
        signals += self._match_oui(p)
        signals += self._match_raven(p)
        return signals


def load_signatures(path):
    """Read + compile a signature JSON file into a Signatures object."""
    import json
    with open(path, "r") as f:
        return Signatures(json.load(f))
