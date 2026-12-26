#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""san_probe.py - first look at a Sanyo-built Olympus firmware (SAN_E_*.bin). Read-only.

    py emu/san_probe.py SAN_E_531_1300_0000_0000.bin [--split OUTDIR]

Answers, in order:
  1. Which scramble (if any) gives a readable container?
  2. Which records does it hold, and do LENGTH and SUM check out?
  3. For each program record: is it ARM code? Is the CPU MPU-based (ARM946-like)?
  4. Where is it linked, and which MMIO blocks does it use? (overlap with the SP-550UZ map)

Container facts used here come from Pixel-Meister/olympus-sp550uz-re (SP-550UZ) and
daqwankoenig/nikon-coolpix-research (Nikon P500, SLAVE record), plus the ND1/ND2/NPI labels first seen
on the XZ-2 (SG655). Every step prints what it saw. No third-party packages needed.
"""
import argparse
import collections
import hashlib
import math
import os
import re
import struct
import sys

SAN = [2, 0, 3, 1, 5, 7, 4, 6, 11, 10, 9, 8, 14, 12, 13, 15]   # SP-550UZ: out[i] = in[SAN[i]] ^ FF
OLY = [1, 3, 0, 2, 6, 4, 7, 5, 11, 10, 9, 8, 13, 14, 12, 15]   # MN103 bodies (exact inverse of SAN)
IDENT = list(range(16))
INVERT = bytes(i ^ 0xFF for i in range(256))
HEADER = re.compile(rb"(?:(?:N[A-Z0-9]{1,5}|SFIRM) )?LENGTH=\d+ [\x20-\x7e\r\n]{8,}")

# 64 KiB hardware register blocks (address >> 16) the SP-550UZ is known to use, for comparison
SP550_BLOCKS = {
    0xF000, 0xF001, 0xF002, 0xF003, 0xF004, 0xF008, 0xF009, 0xF00A, 0xF00B, 0xF010, 0xF011, 0xF012, 0xF013, 0xF015,
    0xF017, 0xF018, 0xF019, 0xF01A, 0xF01B, 0xF01C, 0xF01F, 0xF400, 0xF500, 0xF700,
}


def unscramble(data, perm, invert):
    n = len(data) & ~15
    out = bytearray(data)
    for i, p in enumerate(perm):
        out[i:n:16] = data[p:n:16]
    out = bytes(out)
    return out.translate(INVERT) if invert else out


def entropy(b):
    c, n = collections.Counter(b), len(b) or 1
    return -sum(v / n * math.log2(v / n) for v in c.values())


def unpack(data):
    """LZSS with 4 KB of history: a flag byte, then 8 items, each a byte (flag 1) or 12 bits position and 4 bits length."""
    out, i, n = bytearray(4096 - 18), 0, len(data)          # history starts as zeros; its position 0xFEE is output byte 0
    while i < n:
        flags = data[i]
        i += 1
        if flags == 0xFF and i + 8 <= n:
            out += data[i:i + 8]
            i += 8
            continue
        for bit in range(8):
            if i >= n:
                break
            if flags >> bit & 1:
                out.append(data[i])
                i += 1
            elif i + 1 < n:
                a, b = data[i], data[i + 1]
                i += 2
                back = (len(out) - (a | (b & 0xF0) << 4)) % 4096 or 4096
                at, size = len(out) - back, (b & 15) + 3
                if at < 0:
                    out += bytes(size)
                elif back >= size:
                    out += out[at:at + size]
                else:
                    out += (out[at:] * size)[:size]
    return bytes(out[4096 - 18:])


def sections(data):
    """The section table of a packed program (XZ-10): {name: (address, size)}, or {} if there is none."""
    out, at = {}, 0x40
    while 0x40 <= at < 0x1000 and at + 28 <= len(data):
        after, name, address, size = struct.unpack_from("<4I", data, at)
        text = data[name:name + 20].split(b"\0")[0]
        if not text.startswith(b"."):
            return {}
        out[text.decode("latin1")] = address, size
        if after <= at:
            break
        at = after
    return out


def expand(data):
    """A main program as it stands in memory. The XZ-10's is stored with its three big sections packed."""
    table = sections(data)
    if not {".ROM.text", ".ROM.rodata", ".ROM.data", ".text", ".rodata", ".data"} <= set(table):
        return data
    out = bytearray(data[:table[".text"][0]])
    for name in (".text", ".rodata", ".data"):
        at, size = table[name][0] & 0x0FFFFFFF, table[name][1]
        start, packed = table[".ROM" + name][0] & 0x0FFFFFFF, table[".ROM" + name][1]
        plain = unpack(data[start:start + packed])
        if len(plain) != size:
            raise ValueError(f"section {name} unpacks to {len(plain):,} bytes instead of {size:,}")
        out = out.ljust(at + size, b"\0")
        out[at:at + size] = plain
    return bytes(out)


def load_update(path):
    """(camera from san_models.py, main program, two resource records) from an update file as downloaded, or from the main record with the
    other two beside it. ValueError if the emulator does not know this firmware."""
    import san_models
    with open(path, "rb") as f:
        data = f.read()
    model = san_models.BY_PROGRAM.get(hashlib.sha256(data).hexdigest())
    if model:
        out, folder = [data], os.path.dirname(os.path.abspath(path))
        for start, magic in (("01_ND1", b"321E"), ("02_ND2", b"021E")):
            names = [n for n in os.listdir(folder) if start in n and n.lower().endswith(".bin")]
            if not names:
                raise ValueError(f"The {start} file must be in the same folder as the main program.")
            with open(os.path.join(folder, names[0]), "rb") as f:
                out.append(f.read())
            if out[-1][:4] != magic:
                raise ValueError(f"{names[0]} is not the record it is named after.")
        return model, *out
    found = {}
    if len(data) > 1 << 20:
        image = unscramble(data, SAN, True)
        for _, kind, _, _, at, n in records(image):
            found.setdefault(kind, image[at:at + n])
    if "MAIN" not in found:
        raise ValueError("This is neither an Olympus SAN_E update file nor the main program from one.")
    main = expand(found["MAIN"])
    model = san_models.BY_PROGRAM.get(hashlib.sha256(main).hexdigest())
    if not model or not set(model["records"]) <= set(found):
        raise ValueError("The emulator does not know this firmware. It runs " +
                         ", ".join(f"{m['name']} ({m['update']})" for m in san_models.MODELS) + ".")
    return (model, main, *(found[n] for n in model["records"]))


def is_sparc(b):
    """Big-endian SPARC: the C-3020 and C-4000 begin with a trap table that reads the state register."""
    w = struct.unpack(f">{min(len(b), 0x40000) // 4}I", b[:min(len(b), 0x40000) & ~3])
    return len(w) > 1000 and sum(x >> 22 & 0x1C7 == 4 or x >> 30 == 1 or x == 0x01000000 for x in w) / len(w) > 0.12 and \
        any(x & 0xC1FFFFFF == 0x81480000 or x & 0xFFFFC000 == 0x81900000 for x in w[:64])


def pick_transform(raw):
    best = None
    for name, perm, inv in (("none", IDENT, False), ("invert only", IDENT, True),
                            ("SAN permutation + invert", SAN, True), ("OLY permutation + invert", OLY, True),
                            ("SAN permutation only", SAN, False), ("OLY permutation only", OLY, False)):
        hits = len(HEADER.findall(unscramble(raw, perm, inv)))
        print(f"  {name:26s} readable record headers: {hits}")
        if hits and (best is None or hits > best[0]):
            best = (hits, name, perm, inv)
    return best


def records(img):
    """Yield (offset, label, fields, payload_offset, length) for every ASCII header: 0x60 bytes, or 0x100 on the XZ-10."""
    for m in HEADER.finditer(img):
        head = img[m.start():m.start() + 0x60]
        size = 0x100 if img[m.start() + 0x60:m.start() + 0xF0].strip(b" ") == b"" else 0x60
        text = head.decode("latin1").rstrip()
        fields = dict(re.findall(r"([A-Z]+)=(\S+)", text))
        kind = text.split(" ")[0] if not text.startswith("LENGTH") else "MAIN"
        if "SLAVE" in text:
            kind += "/SLAVE"
        yield m.start(), kind, text, fields, m.start() + size, int(fields["LENGTH"])


def resource_dir(b):
    """C!24 / E12x resource block: magic, u16 data start (sector + 0x20), u16 sectors, (size, start) pairs."""
    if len(b) < 16 or b[:4] not in (b"42!C", b"321E", b"021E"):
        return
    first, sectors = struct.unpack_from("<HH", b, 4)
    first, count = first - 0x20, 61
    if first < 0 or 512 > len(b):
        return
    ent = [struct.unpack_from("<II", b, 8 + i * 8) for i in range(count)]
    if (0, 0) in ent:
        ent = ent[:ent.index((0, 0))]
    used = ent
    chain = sum(y[1] == x[1] + -(-x[0] // 512) for x, y in zip(used, used[1:]))
    print(f"  resource directory {b[:4][::-1].decode()}: {len(used)} entries, data from sector {first}, {sectors} sectors "
          f"({sectors * 512:,} of {len(b):,} bytes); {chain} of {max(len(used) - 1, 0)} entries follow on exactly")
    for i, (size, start) in enumerate(ent):
        if size:
            print(f"      [{i:2d}] sector {start:6d}  {size:>10,} bytes")


def words(b):
    n = len(b) & ~3
    return struct.unpack(f"<{n // 4}I", b[:n])


def looks_arm(w):
    if len(w) < 0x2000:
        return False, 0.0
    al = sum((x >> 28) == 0xE for x in w) / len(w)
    vec = sum((x >> 24) in (0xEA, 0xE5, 0xE1) for x in w[:8])
    entry = any(x & 0xFFFFFFC0 == 0xE3A000C0 or x >> 24 == 0xE1 and x & 0xFFFFF0 == 0x21F000 for x in w[:4])      # C-5060: starts at once
    return al > 0.6 or al > 0.25 and (vec >= 5 or entry), al          # the oldest have no vector table at the start


def analyse_code(b):
    w = words(b)
    ok, al = looks_arm(w)
    print(f"    ARM-state share of words: {al:.0%}; first 8 words: {' '.join(f'{x:08X}' for x in w[:8])}")
    if not ok and is_sparc(b):
        print("    -> SPARC, big-endian (an older processor; nothing here can run it)")
        return
    if not ok:
        print("    -> not recognisable as an ARM program image")
        return
    print("    -> ARM little-endian program with a vector table")

    # CP15: PMSA (ARM946-like) writes c6,c0..c7 as region registers.
    regions = set()
    for x in w:
        if x & 0xFFF00F10 == 0xEE000F10 or x & 0xFFF00F10 == 0xEE100F10:
            crn, crm, op2, load = (x >> 16) & 15, x & 15, (x >> 5) & 7, (x >> 20) & 1
            if crn == 6 and crm < 8 and op2 in (0, 1) and not load:
                regions.add(crm)
    if len(regions) >= 3:
        print(f"    CP15 c6 region writes: {sorted(regions)} -> MPU core, consistent with ARM946E-S")
    else:
        print(f"    CP15 c6 region writes: {sorted(regions)} -> no MPU setup found; core may differ (check by hand)")

    # Literal-pool values actually loaded by LDR Rx,[PC,#imm]
    lits = collections.Counter()
    for i, x in enumerate(w):
        if x & 0x0F7F0000 == 0x051F0000:
            off = x & 0xFFF
            t = i * 4 + 8 + (off if x & 0x00800000 else -off)
            if 0 <= t < len(w) * 4 and t % 4 == 0:
                lits[w[t // 4]] += 1
    print(f"    PC-relative literal loads: {sum(lits.values())}")

    # Link base: literals that land exactly on the start of a C string
    starts = {m.start() + 1 for m in re.finditer(rb"\x00(?=[\x20-\x7e]{8,})", b)}
    starts = {s for s in starts if s % 4 == 0}
    votes = collections.Counter()
    sample = list(starts)[:4000]
    top = [v for v, _ in lits.most_common(60000) if v % 4 == 0]
    cand = collections.Counter()
    for v in top[:6000]:
        for s in sample:
            d = v - s
            if d >= 0 and d & 0xFFFF == 0:
                cand[d] += 1
    for base, _ in cand.most_common(12):
        votes[base] = sum((v - base) in starts for v in lits)
    votes[0] = sum(v in starts for v in lits)
    ranked = [(a, n) for a, n in votes.most_common(3) if n]
    print("    link base votes (64 KiB grid): " + (", ".join(f"0x{a:08X}={n}" for a, n in ranked) or "none"))

    blocks = collections.Counter()
    for v, n in lits.items():
        if v >> 28 in (0xC, 0xF) and v < 0xFFFF0000:
            blocks[v >> 16] += n
    known = {k: n for k, n in blocks.items() if k in SP550_BLOCKS}
    print(f"    MMIO-looking 64 KiB blocks: {len(blocks)}; also used by the SP-550UZ: "
          f"{len(known)} of {len(SP550_BLOCKS)}")
    for k, n in blocks.most_common(24):
        print(f"      0x{k:04X}0000  {n:6d} loads  {'also on the SP-550UZ' if k in SP550_BLOCKS else ''}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("firmware")
    ap.add_argument("--split", metavar="OUTDIR", help="also write each record's payload here")
    a = ap.parse_args()
    raw = open(a.firmware, "rb").read()
    print(f"{os.path.basename(a.firmware)}: {len(raw):,} bytes, entropy {entropy(raw):.3f} bits/byte")
    print("1. Scramble test")
    best = pick_transform(raw)
    if not best:
        print("  No readable header with any known transform.")
        print("  Entropy near 8.0 means compressed or encrypted (the Nikon P520 is like that);")
        print("  clearly lower means a different byte shuffle, which can be solved from known header text.")
        print("  First 64 bytes:", raw[:64].hex(" "))
        sys.exit(2)
    _, name, perm, inv = best
    print(f"  -> {name}")
    img = unscramble(raw, perm, inv)
    print("2. Records")
    recs = []
    for off, kind, text, f, p, n in records(img):
        body = img[p:p + n]
        total = sum(body)
        want = int(f["SUM"]) if f.get("SUM", "").isdigit() else None
        state = "no SUM field" if want is None else ("SUM OK" if total == want else f"SUM BAD (got {total})")
        if len(body) != n:
            state += ", TRUNCATED"
        print(f"  0x{off:08X} {kind:12s} {n:>11,} bytes  {state}\n      {text!r}")
        recs.append((off, kind, body))
        if a.split:
            os.makedirs(a.split, exist_ok=True)
            fn = f"{len(recs) - 1:02d}_{kind.replace('/', '_')}_{off:08X}.bin"
            with open(os.path.join(a.split, fn), "wb") as h:
                h.write(body)
        resource_dir(body)
    print("3-4. Program records")
    for off, kind, body in recs:
        if kind.startswith(("MAIN", "NPROG")):
            print(f"  [{kind} @0x{off:X}] entropy {entropy(body):.2f}")
            if sections(body):
                body = expand(body)
                print(f"    packed program, {len(body):,} bytes unpacked")
            analyse_code(body)


if __name__ == "__main__":
    main()
