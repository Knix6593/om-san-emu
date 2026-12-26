#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""san_generations.py - how much the generations of Sanyo's camera chip have in common, from the firmware of their cameras.

    py tools/san_generations.py FIRMWARE.bin [MORE.bin ...] [--blocks]

Every file may be the firmware as downloaded or a main record from san_probe.py --split. Read-only. It prints, for each pair of
cameras, how much of the one on the left is also in the one above:

  code        runs of 16 instructions, without registers, addresses and the stack. Those depend on the compiler, which changed
              more than once; san_port.py --family compares them too and so finds less. About 5 % means nothing in common
  registers   hardware registers that the program names
  text        messages and names of at least 8 letters

--blocks lists the hardware blocks, with the number of registers that each camera uses.
"""
import argparse
import collections
import re

import numpy as np

import san_port

RUN = 16
CHIPS = {"SX7": "SX7", "SX8": "SX8", **{f"SG{n}": f"EV{n}" for n in range(1, 8)}}      # by the first digit of the program's own code


class Firmware:
    def __init__(self, path):
        data = san_port.main_program(path)
        code = collections.Counter(re.findall(rb"S[GX]\d{3}", data)).most_common(1)
        self.code = code[0][0].decode() if code else "?"
        self.chip, self.size = CHIPS.get(self.code[:3], "?"), len(data)
        w = np.frombuffer(data[:len(data) & ~3], "<u4")
        self.arm = np.convolve((w >> 28 == 14).astype(int), np.ones(9, int), "same") >= 6        # among other instructions
        self.runs, self.registers = self.instructions(w), self.hardware(w)
        self.text = {s for s in re.findall(rb"[\x20-\x7e]{8,}", data) if len(set(s)) > 4 and re.search(rb"[A-Za-z]{4}", s)}

    def instructions(self, w):
        kind, literal = w >> 25 & 7, w & 0x0F7F0000 == 0x051F0000
        does = np.zeros_like(w)
        for k, mask in enumerate((0xFFF00FF0, 0xFFF00FFF, 0xFFF00FFF, 0xFFF00FF0, 0xFFF00000, 0xFF000000, 0xFF000000, 0xFF000000)):
            does = np.where(kind == k, w & mask, does)
        does = np.where((kind == 0) & (w & 0x90 == 0x90), w & 0xFFF000F0, does)                  # multiplications, half-words
        does = np.where(literal, w & 0xFF7F0000, does)
        stack = (w >> 16 & 15 == 13) & np.isin(kind, (1, 2, 4))
        at = np.flatnonzero(self.arm & ~stack & (w & 0x0FEF0FF0 != 0x01A00000))                  # nor copies between registers
        does, n = does[at].astype(np.uint64), len(at) - RUN + 1
        h = np.zeros(n, np.uint64)
        for j in range(RUN):
            h = h * np.uint64(0x9E3779B97F4A7C15) + does[j:n + j] + np.uint64(1)
        varied = np.convolve((does[1:] != does[:-1]).astype(int), np.ones(RUN - 1, int), "valid")[:n] >= RUN // 2
        return h[(at[RUN - 1:] - at[:n] < RUN * 3) & varied]

    def hardware(self, w):
        i = np.flatnonzero((w & 0x0F7F0000 == 0x051F0000) & self.arm)
        off = (w[i] & 0xFFF).astype(np.int64)
        to = i * 4 + 8 + np.where(w[i] >> 23 & 1, off, -off)
        v = w[to[(to % 4 == 0) & (to >= 0) & (to < len(w) * 4)] // 4]
        return set(v[(v >> 28 == 0xA) | (v >> 28 == 0xE) | (v >> 28 == 0xF) & (v < 0xF0200000) | (v >> 16 == 0x8000)].tolist())


def table(title, cameras, share):
    print(f"\n{title}\n{'':14s}" + "".join(f"{c.code:>7s}" for c in cameras) + f"\n{'':14s}" + "".join(f"{c.chip:>7s}" for c in cameras))
    for a in cameras:
        print(f"{a.code:8s}{a.chip:6s}" + "".join(f"{'' if a is b else format(share(a, b), '.0%'):>7s}" for b in cameras))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("firmware", nargs="+")
    ap.add_argument("--blocks", action="store_true")
    a = ap.parse_args()
    cameras = [Firmware(p) for p in a.firmware]
    for c, path in zip(cameras, a.firmware):
        print(f"{c.code} {c.chip:4s} {c.size:11,} bytes  {int(c.arm.sum()) * 4:10,} of code  {len(c.registers):5d} registers  {path}")
    known = {id(c): np.unique(c.runs) for c in cameras}
    table("code", cameras, lambda a, b: float(np.isin(a.runs, known[id(b)]).mean()))
    table("registers", cameras, lambda a, b: len(a.registers & b.registers) / len(a.registers))
    table("text", cameras, lambda a, b: len(a.text & b.text) / len(a.text))
    if a.blocks:
        used = [collections.Counter(r >> 16 for r in c.registers) for c in cameras]
        print("\nblocks" + " " * 8 + "".join(f"{c.chip:>7s}" for c in cameras))
        for block in sorted(set().union(*used)):
            if max(u[block] for u in used) >= 10:
                print(f"0x{block:04X}0000    " + "".join(f"{u[block] or '':>7}" for u in used))


if __name__ == "__main__":
    main()
