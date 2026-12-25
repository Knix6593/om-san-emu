#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""san_survey.py - how much another Sanyo-built camera shares with the XZ-2.

    py san_survey.py XZ2.bin OTHER.bin [MORE.bin ...] [--no-start] [--csv FILE]

Every file may be the firmware as downloaded (SAN_E_*.bin) or a main record from san_probe.py --split. Read-only, and
nothing of the firmware is written anywhere. For each camera it reports:

  code       share of its code that also occurs in the XZ-2's, as runs of 8 instructions without addresses and constants
  kernel     where the XZ-2's basic routines are found again (task start, waiting, flash, interrupts)
  hardware   which of its register blocks xz2_boot.py knows, and how many of its registers are the XZ-2's
  start      what happens when it is started on the emulated XZ-2 with the routines found

A match in the start means same processor and kernel; a hardware match means the devices are likely to work the same way.
"""
import argparse
import collections
import csv
import os
import sys

import numpy as np

import san_probe

# XZ-2 v1.3: routine, start, number of instructions to compare
ROUTINES = (("reset", 0x0, 1), ("interrupt entry", 0x84C, 34), ("wait for interrupt", 0xBE8, 3), ("delay loop", 0xBDC, 3),
            ("store delay loops", 0x14FC, 12), ("idle loop", 0xD18, 6), ("create task", 0x3CF0, 40), ("start task", 0x3FA0, 40),
            ("wait for a time", 0x4CF0, 30), ("time since start", 0x6F44, 12), ("flash access", 0xB5FC, 20),
            ("message to second processor", 0x64FD30, 24), ("touch driver", 0x686A78, 40))
HOOKS = {"wait for interrupt": 4, "create task": 0, "start task": 0, "store delay loops": 0x24}     # emulator's place in each
BLOCKS = {                                                  # what xz2_boot.py models, by 64 KiB block
    0x8000: "buttons, clock", 0xA003: "stabiliser", 0xA005: "focus motor", 0xA006: "motor driver", 0xA009: "pulse outputs",
    0xA00D: "stabiliser", 0xA00E: "stabiliser filters", 0xE080: "JPEG tables", 0xE100: "USB", 0xE110: "I2C", 0xE114: "I2C 2",
    0xE120: "serial port", 0xE1E0: "interrupts, timers, SPI", 0xF000: "clocks", 0xF003: "memory fill", 0xF005: "metering",
    0xF008: "pins", 0xF009: "zoom motor", 0xF00B: "pin functions", 0xF010: "sensor timing", 0xF011: "raw development, scaler",
    0xF015: "sound, analogue inputs", 0xF016: "memory copy", 0xF018: "image processor", 0xF019: "display, HDMI",
    0xF01A: "resizer", 0xF01B: "JPEG"}


def program(path):
    """The main program of a firmware file, and its version text."""
    raw = open(path, "rb").read()
    if san_probe.looks_arm(san_probe.words(raw[:0x400000]))[0]:
        return raw, ""
    best = None
    for perm, invert in ((san_probe.SAN, True), (san_probe.IDENT, False), (san_probe.OLY, True), (san_probe.IDENT, True)):
        img = san_probe.unscramble(raw, perm, invert)
        found = [r for r in san_probe.records(img) if len(img) >= r[4] + r[5]]
        if found:
            best = img, found
            break
    if not best:
        raise ValueError("no readable record header: another scramble, compressed or encrypted (san_probe.py tells more)")
    img, found = best
    code = [r for r in found if san_probe.looks_arm(san_probe.words(img[r[4]:r[4] + r[5]][:0x400000]))[0]]
    if not code:
        raise ValueError("no ARM program among its records " + ", ".join(r[1] for r in found) + ": not one of this family")
    r = max(code, key=lambda r: r[5])
    return img[r[4]:r[4] + r[5]], " ".join(f"{k}={v}" for k, v in r[3].items() if k in ("VER", "DVR"))


class Code:
    def __init__(self, data):
        self.data, self.w = data, np.frombuffer(data[:len(data) & ~3], "<u4").copy()
        w, kind = self.w, self.w >> 25 & 7
        n = w.copy()                                        # instructions without what differs from build to build
        n[kind == 5] &= 0xFF000000                          # branches: not where to
        n[w & 0x0F7F0000 == 0x051F0000] &= 0xFF7FF000       # constants from memory: not from where
        n[(kind == 1) & (w & 0x0FB00000 != 0x03200000)] &= 0xFFFFF000
        self.n, self.arm = n, w >> 28 == 0xE
        self.base = self.link_base()
        self.registers, self.region = self.hardware(), self.regions()

    def link_base(self):
        """Where the program expects to be: the start-up code or, failing that, its strings tell."""
        starts = set(np.flatnonzero((self.w[:-1] >> 24 == 0) & np.isin(self.w[1:] & 0xFF, np.arange(0x20, 0x7F))) * 4 + 4)
        lits = np.unique(self.literals())
        return max((0, 0x40000000, 0x60000000), key=lambda b: sum(int(v) - b in starts for v in lits[(lits >= b) & (lits < b + len(self.data))]))

    def literals(self):
        i = np.flatnonzero(self.w & 0x0F7F0000 == 0x051F0000)
        off = (self.w[i] & 0xFFF).astype(np.int64)
        t = i * 4 + 8 + np.where(self.w[i] >> 23 & 1, off, -off)
        t = t[(t >= 0) & (t < len(self.w) * 4) & (t % 4 == 0)] // 4
        return self.w[t]

    def hardware(self):
        v = np.unique(self.literals())
        return {int(a) for a in v if int(a) >> 16 in BLOCKS or 0xF000 <= int(a) >> 16 < 0xF020}

    def regions(self):
        """MPU region registers written: 8 on an ARM946E-S."""
        x = self.w[self.w & 0x0FFF0F10 == 0x0E060F10] & 0xF
        return len(set(x[x < 8].tolist()))

    def runs(self, k=8):
        """Hashes of all runs of k plain ARM instructions."""
        n, ok = self.n.astype(np.uint64), self.arm.astype(np.int32)
        h, good = np.zeros(len(n) - k + 1, np.uint64), np.zeros(len(n) - k + 1, np.int32)
        for i in range(k):
            h = h * np.uint64(0x9E3779B97F4A7C15) + n[i:len(n) - k + 1 + i] + np.uint64(1)
            good += ok[i:len(n) - k + 1 + i]
        return h[good >= k - 1]


def find(known, other, at, count):
    """The place in the other program most like a routine of the known one: (address, share of equal instructions)."""
    f, n = known.n[at // 4:at // 4 + count], other.n
    score = np.zeros(len(n) - count, np.uint8)
    for i, v in enumerate(f):
        score += n[i:len(n) - count + i] == v
    best = int(score.argmax())
    unique = int((score == score[best]).sum())
    return best * 4, score[best] / count, unique


def survey(known, name, other, start=True, seconds=20):
    share = float(np.isin(other.runs(), known.unique).mean())
    row = {"camera": name, "size": len(other.data), "linked at": hex(other.base), "MPU regions": other.region, "code": f"{share:.0%}"}
    print(f"\n{name}: {len(other.data):,} bytes, linked at 0x{other.base:X}, {other.region} MPU regions")
    print(f"  code: {share:.0%} of its runs of 8 instructions are in the XZ-2 too")
    places = {}
    for what, at, count in ROUTINES[1:]:
        a, like, times = find(known, other, at, count)
        sure = like >= 0.75 and (times < 3 or count < 8)
        print(f"  {what:28s} " + (f"0x{a + other.base:08X}  {like:.0%} alike" + (f", {times} places" if times > 1 else "") if like >= 0.6 else "not found"))
        if sure:
            places[what] = a
    row["routines"] = f"{len(places)} of {len(ROUTINES) - 1}"
    mine, theirs = collections.Counter(a >> 16 for a in known.registers), collections.Counter(a >> 16 for a in other.registers)
    same = collections.Counter(a >> 16 for a in other.registers & known.registers)
    total = sum(theirs.values())
    row["registers"] = f"{sum(same.values()) / max(1, total):.0%}"
    print(f"  hardware: {len(set(theirs) & set(mine))} of its {len(theirs)} blocks and {sum(same.values())} of its {total} registers are the XZ-2's")
    for b in sorted(theirs, key=lambda b: -theirs[b]):
        print(f"    0x{b:04X}0000 {theirs[b]:5d} registers, {same[b] / theirs[b]:4.0%} shared   {BLOCKS.get(b, '' if b in mine else 'not on the XZ-2')}")
    row["start"] = trial(other, places, seconds) if start else ""
    print("  start: " + row["start"]) if start else None
    return row


def trial(other, places, seconds):
    if "wait for interrupt" not in places:
        return "not tried: no 'wait for interrupt' routine found"
    import xz2_boot
    kernel = {k: places[k] + off + other.base for k, off in HOOKS.items() if k in places}
    try:
        m = xz2_boot.XZ2(other.data, kernel=kernel, start=other.base)
        m.run(seconds, until_ms=3000)
    except Exception as e:
        return f"{type(e).__name__}: {e}"
    return (f"{m.stop_reason} after {m.ms} ms; {len(m.tasks)} tasks created, {len(m.started)} started, {m.irqs[xz2_boot.TICK_IRQ]} timer "
            f"interrupts, idle {m.idle} times, {len(m.first)} registers touched")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("xz2")
    ap.add_argument("others", nargs="+")
    ap.add_argument("--no-start", action="store_true", help="do not try to run them")
    ap.add_argument("--csv", metavar="FILE", help="also write the summary as a table")
    a = ap.parse_args()
    known = Code(program(a.xz2)[0])
    known.unique = np.unique(known.runs())
    rows = []
    for path in a.others:
        name = os.path.splitext(os.path.basename(path))[0]
        try:
            data, version = program(path)
            rows.append(survey(known, f"{name} {version}".strip(), Code(data), not a.no_start))
        except (OSError, ValueError) as e:
            print(f"\n{name}: {e}")
            rows.append({"camera": name, "start": str(e)})
    print("\nSummary")
    keys = ["camera", "size", "linked at", "MPU regions", "code", "routines", "registers", "start"]
    for r in rows:
        print("  " + " | ".join(str(r.get(k, "-")) for k in keys))
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, keys)
            w.writeheader()
            w.writerows(rows)


if __name__ == "__main__":
    sys.exit(main())
