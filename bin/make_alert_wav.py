#!/usr/bin/env python3
"""
Regenerate alert.wav — the bundled "here's one!" alert tone.

A short rising two-tone chirp (B5 -> E6) with fade in/out on each tone so it
doesn't click over the uConsole's noisy PWM audio. Mono, 22050 Hz, 16-bit;
stdlib `wave` only, so the asset is reproducible from source.

    python3 bin/make_alert_wav.py        # writes share/alert.wav
"""
import math
import os
import struct
import wave

SR = 22050


def tone(freq, ms, vol=0.5):
    n = int(SR * ms / 1000)
    out = []
    for i in range(n):
        env = min(1.0, i / 200.0, (n - i) / 200.0)   # ~9ms linear fade edges
        s = 0.0 if freq == 0 else math.sin(2 * math.pi * freq * i / SR)
        out.append(int(vol * env * 32767 * s))
    return out


def main():
    samples = tone(988, 120) + tone(0, 40) + tone(1319, 160)   # B5 .. gap .. E6
    root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    path = os.path.join(root, "share", "alert.wav")
    w = wave.open(path, "w")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(SR)
    w.writeframes(b"".join(struct.pack("<h", s) for s in samples))
    w.close()
    print("wrote", path, "(%d samples, %.2fs)" % (len(samples), len(samples) / SR))


if __name__ == "__main__":
    main()
