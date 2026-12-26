#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""san_port.py - finds the places the emulator needs in another Sanyo-built camera's firmware.

    py tools/san_port.py XZ2.bin OTHER.bin [--via MIDDLE.bin ...]        places, moved register blocks, interrupt numbers
    py tools/san_port.py --family XZ2.bin A.bin B.bin ...                how much code each pair of cameras shares

Files are the updates as downloaded, or main records from san_probe.py --split. Read-only.

The idea is om-emu's (https://github.com/flatpanda/om-emu): name every address once, for one reference camera, and carry it to
the others by comparing the two programs. Runs of instructions that occur once in both are paired first, then whatever their
calls lead to, then data by the instructions that load it. --via goes through cameras in between; a place found on both ways
must agree. Whatever is not certain is printed as None with the best candidates, to be settled by hand in san_models.py.
"""
import argparse
import collections
import os
import sys

import numpy as np

sys.path.insert(1, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "emu"))
import san_models
import san_probe


def main_program(path):
    """The program of a firmware file as it stands in memory."""
    with open(path, "rb") as f:
        raw = f.read()
    if san_probe.looks_arm(san_probe.words(raw[:0x400000]))[0]:
        return san_probe.expand(raw)
    for perm, invert in ((san_probe.SAN, True), (san_probe.IDENT, False)):
        img = san_probe.unscramble(raw, perm, invert)
        found = [r for r in san_probe.records(img) if len(img) >= r[4] + r[5]]
        if found:
            bodies = [san_probe.expand(img[r[4]:r[4] + r[5]]) for r in found if r[1].startswith(("MAIN", "NPROG"))]
            code = [b for b in bodies if san_probe.looks_arm(san_probe.words(b[:0x400000]))[0]]
            if code:
                return max(code, key=len)
            if any(map(san_probe.is_sparc, bodies)):
                raise ValueError("a SPARC program, from before Sanyo used ARM processors: nothing in common with the XZ-2")
    raise ValueError("no ARM program found (san_probe.py tells more)")


class Program:
    """Instructions, and the same without what differs from build to build: where branches go and constants come from."""
    def __init__(self, data):
        self.data, self.w = data, np.frombuffer(data[:len(data) & ~3], "<u4")
        w, kind, i = self.w, self.w >> 25 & 7, np.arange(len(data) // 4, dtype=np.int64)
        real, literal = w >> 28 != 15, w & 0x0F7F0000 == 0x051F0000
        n = w.copy()
        n[kind == 5] &= 0xFF000000
        n[literal] &= 0xFF7FF000
        n[(kind == 1) & (w & 0x0FB00000 != 0x03200000)] &= 0xFFFFF000
        self.n = n
        off = (w & 0xFFFFFF).astype(np.int64)
        to = np.where((kind == 5) & real, i + 2 + off - ((off & 0x800000) << 1), -1)
        self.branch = np.where((to >= 0) & (to < len(w)), to, -1)
        off = (w & 0xFFF).astype(np.int64)
        to = i * 4 + 8 + np.where(w >> 23 & 1, off, -off)
        self.load = np.where(literal & real & (to % 4 == 0) & (to >= 0) & (to // 4 < len(w)), to // 4, -1)
        self.arm = w >> 28 == 14

    def once(self, k):
        """Runs of k instructions that occur only once: hashes and places."""
        n = self.n.astype(np.uint64)
        h, good = np.zeros(len(n) - k + 1, np.uint64), np.zeros(len(n) - k + 1, np.int32)
        for i in range(k):
            h = h * np.uint64(0x9E3779B97F4A7C15) + n[i:len(n) - k + 1 + i] + np.uint64(1)
            good += self.arm[i:len(n) - k + 1 + i]
        h, at, times = np.unique(np.where(good >= k - 3, h, np.uint64(0)), return_index=True, return_counts=True)
        keep = (times == 1) & (h != 0)
        return h[keep], at[keep]

    def length(self, i):
        """Instructions to the next return."""
        for k in range(i, min(i + 200, len(self.w))):
            w = int(self.w[k])
            if w == 0xE12FFF1E or w & 0xFFFF8000 == 0xE8BD8000 or w & 0xFFFFF000 == 0xE49DF000:
                return k - i + 1
        return 40


class Pairing:
    """Which instruction of program b is which of program a: to[i], or -1."""
    def __init__(self, a, b):
        self.a, self.b = a, b
        self.to, self.back = np.full(len(a.w), -1, np.int64), np.full(len(b.w), -1, np.int64)
        for k in (24, 12, 8):
            (ha, ia), (hb, ib) = a.once(k), b.once(k)
            _, x, y = np.intersect1d(ha, hb, assume_unique=True, return_indices=True)
            for i, j in zip(ia[x].tolist(), ib[y].tolist()):
                self.grow(i, j)
            while self.follow_calls() >= 50:
                pass
        i = np.flatnonzero((self.to >= 0) & (a.load >= 0))
        i = i[b.load[self.to[i]] >= 0]
        self.data = collections.defaultdict(collections.Counter)
        for va, vb in zip(a.w[a.load[i]].tolist(), b.w[b.load[self.to[i]]].tolist()):
            self.data[va][vb] += 1

    def grow(self, i, j):
        """Pair two instructions and their neighbours, as far as they stay alike. Returns how many."""
        to, back, na, nb, count = self.to, self.back, self.a.n, self.b.n, 0
        if to[i] >= 0 or back[j] >= 0:
            return 0
        for step in (1, -1):
            x, y, bad, waiting = (i, j, 0, []) if step == 1 else (i - 1, j - 1, 0, [])
            while 0 <= x < len(na) and 0 <= y < len(nb) and to[x] < 0 and back[y] < 0:
                if na[x] == nb[y]:
                    for p, q in waiting + [(x, y)]:
                        to[p], back[q] = q, p
                    waiting, bad, count = [], max(0, bad - 0.25), count + 1
                else:
                    bad += 1
                    waiting.append((x, y))
                    if bad > 2:
                        break
                x, y = x + step, y + step
        return count

    def follow_calls(self):
        a, b = self.a, self.b
        i = np.flatnonzero((self.to >= 0) & (a.branch >= 0))
        i = i[b.branch[self.to[i]] >= 0]
        ta, tb = a.branch[i], b.branch[self.to[i]]
        free = (self.to[ta] < 0) & (self.back[tb] < 0)
        best = {}
        for (x, y), _ in collections.Counter(zip(ta[free].tolist(), tb[free].tolist())).most_common():
            best.setdefault(x, y)
        return sum(self.grow(x, y) for x, y in best.items() if (a.n[x:x + 3] == b.n[y:y + 3]).sum() >= 2)

    def alike(self, i, j, count):
        """Share of equal instructions, small constants included: short routines often differ in nothing else."""
        x, y = self.a, self.b
        same = x.n[i:i + count] == y.n[j:j + count]
        exact = (x.w[i:i + count] == y.w[j:j + count]) | (x.w[i:i + count] >> 25 & 7 == 5) | (x.load[i:i + count] >= 0)
        return float(same.mean()), bool(exact.all())

    def between(self, i, count):
        """The best places for a routine that was not paired, between those of its paired neighbours."""
        lo = hi = i
        while lo > 0 and self.to[lo] < 0:
            lo -= 1
        while hi < len(self.to) - 1 and self.to[hi] < 0:
            hi += 1
        lo, hi, span = int(self.to[lo]), int(self.to[hi]), hi - lo
        if not 0 <= lo < hi or hi - lo > span * 3 + 400:
            return []
        score = np.zeros(hi - lo + 1)
        for k in range(count):
            part = self.b.n[lo + k:hi + k + 1]
            score[:len(part)] += part == self.a.n[i + k]
        best = np.argsort(-score)[:2]
        return [(lo + int(x), score[x] / count) for x in best]

    def code(self, address):
        """(place in b or None, how it was found)."""
        i = address // 4
        count = max(6, self.a.length(i))
        if self.to[i] >= 0:
            j = int(self.to[i])
            share, exact = self.alike(i, j, count)
            calls = [k for k in range(i, i + count) if self.a.branch[k] >= 0 and self.to[k] >= 0 and self.to[self.a.branch[k]] >= 0]
            if any(self.to[self.a.branch[k]] != self.b.branch[self.to[k]] for k in calls):
                return None, f"0x{j * 4:X} is alike but calls something else"
            if count < 12 and not exact:
                return None, f"0x{j * 4:X} is alike but for its constants"
            return j * 4, f"paired, {float((self.to[i:i + count] >= 0).mean()):.0%} of its {count} instructions"
        found = self.between(i, count)
        if found and found[0][1] >= 0.6 and (len(found) < 2 or found[1][1] <= found[0][1] / 2):
            return found[0][0] * 4, f"between its neighbours, {found[0][1]:.0%} of {count} instructions alike"
        return None, "candidates: " + (", ".join(f"0x{j * 4:X} ({s:.0%})" for j, s in found) or "none")

    def value(self, address):
        votes = self.data.get(address)
        if votes:
            (best, n), total = votes.most_common(1)[0], sum(votes.values())
            if n >= 2 and n >= 0.8 * total:
                return best, f"{n} of {total} loads agree"
            return None, f"candidates: " + ", ".join(f"0x{v:X} ({n})" for v, n in votes.most_common(3))
        votes = collections.Counter()                       # its code was not paired: look at the places between neighbours
        for i in np.flatnonzero((self.a.load >= 0) & (self.a.w[np.maximum(self.a.load, 0)] == address)):
            found = self.between(int(i) - 12, 25)
            if found and found[0][1] >= 0.6 and self.b.load[found[0][0] + 12] >= 0:
                votes[int(self.b.w[self.b.load[found[0][0] + 12]])] += 1
        if len(votes) == 1:
            return next(iter(votes)), f"loaded at the same point in {sum(votes.values())} similar routines"
        return None, "candidates: " + (", ".join(f"0x{v:X} ({n})" for v, n in votes.most_common(3)) or "none")

    def find(self, address):
        return self.code(address) if address < len(self.a.data) else self.value(address)

    def share(self):
        return float(((self.to >= 0) & self.a.arm).sum() / self.a.arm.sum())

    def moved(self):
        """64 KB register blocks that are somewhere else in b: {there: here}."""
        votes = collections.defaultdict(collections.Counter)
        for va, found in self.data.items():
            if va >> 28 in (8, 0xA, 0xE, 0xF) and va & 0xFFFF < 0xF000:
                for vb, n in found.items():
                    if vb >> 28 in (8, 0xA, 0xE, 0xF) and vb & 0xFFFF == va & 0xFFFF:
                        votes[va >> 16][vb >> 16] += n
        return {there: here for here, v in votes.items() for there, n in v.most_common(1) if there != here and n >= 10}


def handlers(program, register):
    """{interrupt: handler}, from the calls that register them with both given as constants."""
    out = {}
    for i in np.flatnonzero(program.branch == register // 4).tolist():
        number = handler = None
        for j in range(i - 1, i - 9, -1):
            w = int(program.w[j])
            if number is None and w & 0xFFFFFF00 == 0xE3A00000:
                number = w & 0xFF
            if handler is None and program.load[j] >= 0:
                handler = int(program.w[program.load[j]])
        if number is not None and handler is not None and handler < len(program.data):
            out[number] = handler
    return out


def registrar(program):
    """The kernel routine that is called with the most interrupt numbers and handlers."""
    calls = collections.Counter(program.branch[program.branch >= 0].tolist())
    return max((4 * t for t, n in calls.items() if n >= 25 and t < 0x4000), key=lambda t: len(handlers(program, t)), default=None)


def port(reference, other, via=()):
    """{name: (address or None, how)} for all places of the reference camera."""
    direct = Pairing(reference, other)
    known = san_models.XZ2["places"]
    out = {name: direct.find(at) if at else (None, "not a place of the XZ-2") for name, at in known.items()}
    if via:
        carried, last = dict(known), reference
        for program in [*via, other]:
            step = Pairing(last, program)
            carried = {k: step.find(v)[0] if v else None for k, v in carried.items()}
            last = program
        for name, at in carried.items():
            if at is None:
                continue
            if out[name][0] is None:
                out[name] = at, "by way of the cameras between"
            elif out[name][0] != at:
                out[name] = None, f"directly 0x{out[name][0]:X}, by way of the others 0x{at:X}"
    return out, direct


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("xz2")
    ap.add_argument("others", nargs="+")
    ap.add_argument("--via", nargs="+", default=[], metavar="FILE", help="cameras in between, nearest to the XZ-2 first")
    ap.add_argument("--family", action="store_true", help="compare all pairs instead")
    a = ap.parse_args()
    if a.family:
        cameras = []
        for path in [a.xz2, *a.others]:
            try:
                cameras.append((os.path.splitext(os.path.basename(path))[0][:14], Program(main_program(path))))
            except ValueError as e:
                print(f"{os.path.basename(path)}: {e}")
        print("share of the code of the camera on the left that is found in the one above")
        print(" " * 15 + "".join(f"{n:>15s}" for n, _ in cameras))
        for n, p in cameras:
            print(f"{n:15s}" + "".join(f"{'' if p is q else format(Pairing(p, q).share(), '.0%'):>15s}" for _, q in cameras), flush=True)
        return
    reference = Program(main_program(a.xz2))
    for path in a.others:
        places, pairing = port(reference, Program(main_program(path)), [Program(main_program(p)) for p in a.via])
        print(f"\n{os.path.basename(path)}: {pairing.share():.0%} of the XZ-2's code found, "
              f"{sum(at is not None for at, _ in places.values())} of {len(places)} places")
        for name, (at, how) in places.items():
            print(f"        {name!r}: {'None' if at is None else f'0x{at:X}'},".ljust(48) + f"# {how}")
        print('    "moved": {' + ", ".join(f"0x{t:04X}: 0x{h:04X}" for t, h in sorted(pairing.moved().items())) + "}")
        register = registrar(pairing.b)
        mine, theirs = handlers(reference, registrar(reference)), handlers(pairing.b, register) if register else {}
        if len(theirs) > 20:
            changed = {}
            for n, h in mine.items():
                at = pairing.code(h)[0]
                same = [k for k, v in theirs.items() if v == at] if at is not None else [n]
                if n not in same:
                    changed[n] = same
            print(f"    interrupts: {len(set(mine) & set(theirs))} of the XZ-2's {len(mine)} in use; other number: {changed or 'none'}; "
                  f"new: {sorted(set(theirs) - set(mine))}")


if __name__ == "__main__":
    sys.exit(main())
