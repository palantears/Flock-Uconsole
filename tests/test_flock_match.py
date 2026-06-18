#!/usr/bin/env python3
"""
Unit tests for the pure matcher. Stdlib unittest, no hardware, no root:

    python3 tests/test_flock_match.py        # (or: python3 -m unittest from repo root)

Builds synthetic adverts, parses them through _blecore, asserts the matcher
returns the expected signal tags.
"""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lib"))
import _blecore as ble        # noqa: E402
import flock_match            # noqa: E402

SIG_PATH = os.path.join(ROOT, "share", "flock_signatures.json")
SIGS = flock_match.load_signatures(SIG_PATH)


def ad(t, payload):
    """One AD structure: [len][type][payload]."""
    return bytes([len(payload) + 1, t]) + payload


def packet(adv, addr_str="AA:BB:CC:DD:EE:FF"):
    """Wrap raw advert bytes into the minimal packet dict the matcher reads."""
    return {"ads": ble.parse_ad_structures(adv), "addr_str": addr_str}


def uuid128_over_base(u16):
    """Build the 16-byte little-endian advert form of 0000XXXX-...-34fb."""
    return ble.BT_BASE_LO12 + bytes([u16 & 0xFF, (u16 >> 8) & 0xFF]) + ble.BT_BASE_HI2


class TestManufacturer(unittest.TestCase):
    def test_xuntong_company_id(self):
        adv = ad(0xFF, bytes([0xC8, 0x09]) + b"\xde\xad")
        self.assertEqual(SIGS.match(packet(adv)), ["mfr:XUNTONG"])

    def test_other_company_id_ignored(self):
        adv = ad(0xFF, bytes([0x4C, 0x00]) + b"\x01")  # Apple
        self.assertEqual(SIGS.match(packet(adv)), [])


class TestName(unittest.TestCase):
    def test_exact_name(self):
        adv = ad(0x09, b"FS Ext Battery")
        self.assertEqual(SIGS.match(packet(adv)), ["name:FS Ext Battery"])

    def test_case_insensitive_substring(self):
        adv = ad(0x09, b"my-penguin-cam-7")
        self.assertEqual(SIGS.match(packet(adv)), ["name:Penguin"])

    def test_shortened_name_field(self):
        adv = ad(0x08, b"Pigvision")
        self.assertEqual(SIGS.match(packet(adv)), ["name:Pigvision"])

    def test_unrelated_name(self):
        adv = ad(0x09, b"Galaxy Buds")
        self.assertEqual(SIGS.match(packet(adv)), [])


class TestOui(unittest.TestCase):
    def test_known_prefix(self):
        # 82:6b:f2 is the DeFlockJoplin prefix
        p = packet(ad(0x01, b"\x06"), addr_str="82:6B:F2:11:22:33")
        self.assertEqual(SIGS.match(p), ["oui:82:6b:f2"])

    def test_unknown_prefix(self):
        p = packet(ad(0x01, b"\x06"), addr_str="11:22:33:44:55:66")
        self.assertEqual(SIGS.match(p), [])


class TestRaven(unittest.TestCase):
    def test_proprietary_uuid16_standalone(self):
        adv = ad(0x03, bytes([0x00, 0x31]))  # 0x3100 gps
        self.assertEqual(SIGS.match(packet(adv)), ["raven:gps"])

    def test_proprietary_uuid128_over_base(self):
        adv = ad(0x06, uuid128_over_base(0x3300))  # network, 128-bit form
        self.assertEqual(SIGS.match(packet(adv)), ["raven:network"])

    def test_standard_uuid_alone_does_not_fire(self):
        adv = ad(0x03, bytes([0x0A, 0x18]))  # 0x180a device-info ONLY
        self.assertEqual(SIGS.match(packet(adv)), [])

    def test_standard_corroborates_when_proprietary_present(self):
        adv = ad(0x03, bytes([0x00, 0x31, 0x0A, 0x18]))  # 0x3100 + 0x180a
        self.assertEqual(SIGS.match(packet(adv)),
                         ["raven:gps", "raven-std:device-info"])


class TestCombined(unittest.TestCase):
    def test_multiple_signals_on_one_device(self):
        adv = (ad(0x09, b"FS Ext Battery")
               + ad(0xFF, bytes([0xC8, 0x09]))
               + ad(0x03, bytes([0x00, 0x31])))
        p = packet(adv, addr_str="70:C9:4E:00:11:22")
        self.assertEqual(set(SIGS.match(p)),
                         {"mfr:XUNTONG", "name:FS Ext Battery", "oui:70:c9:4e", "raven:gps"})

    def test_empty_advert_no_hit(self):
        self.assertEqual(SIGS.match(packet(b"")), [])


class TestSignatureFile(unittest.TestCase):
    def _load(self):
        with open(SIG_PATH) as f:
            return json.load(f)

    def test_oui_count_is_canonical_31(self):
        self.assertEqual(len(self._load()["oui_prefixes"]), 31)

    def test_no_duplicate_ouis(self):
        ouis = self._load()["oui_prefixes"]
        self.assertEqual(len(ouis), len(set(ouis)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
