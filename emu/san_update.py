#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""san_update.py - the camera's own firmware update, from an SD card, in the emulator (XZ-2 only so far).

    py emu/san_update.py UPDATE.bin CARD.img                    a card with FIRMWARE/FIRMWARE.BIN on it
    py emu/san_update.py UPDATE.bin CARD.img --patch my.json    the same with changes, see san_patch.py

Insert the card in the emulated camera, press playback, choose YES with the left arrow and press OK. The camera checks the file, writes it
to its flash, shows the version and switches off. From then on the emulator starts the program that is in the flash.
camera_gui.py does all this from its Card menu.

FOR THE EMULATOR ONLY. A real camera would accept such a file too, and nobody knows a way back if it does not start afterwards.
"""
import argparse
import re
import struct
import sys

import san_patch
import san_probe
import xz2_card

LOST = 0xBADC0DE                                            # in the boot record while the program is being written


class NoProgram(ValueError):
    pass


def scramble(b):
    """What the camera undoes: the inverse of san_probe.unscramble()."""
    b = bytes(b) + bytes(-len(b) % 16)
    out, b = bytearray(len(b)), b.translate(san_probe.INVERT)
    for i, p in enumerate(san_probe.SAN):
        out[p::16] = b[i::16]
    return bytes(out)


def add_up(record):
    """A resource record holds the sum of its other 32-bit words at 0x1FC of its first sector. The camera checks ND1's."""
    n = len(record) & ~3
    total = sum(struct.unpack(f"<{n // 4}I", record[:n])) - struct.unpack_from("<I", record, 0x1FC)[0]
    return record[:0x1FC] + struct.pack("<I", total & 0xFFFFFFFF) + record[0x200:]


def build(path, patches=()):
    """FIRMWARE.BIN from an update file as downloaded, with the changes of some patch files in it."""
    with open(path, "rb") as f:
        raw = f.read()
    plain = bytearray(san_probe.unscramble(raw, san_probe.SAN, True))
    model, new, changes, _ = san_patch.load(path, patches)
    if not model["places"].get("flash room"):
        raise ValueError(f"The update of the {model['name']} has not been tried yet, only the XZ-2's.")
    if not changes:
        return raw
    new = dict(zip(("MAIN", *model["records"]), new))
    seen = set()
    for start, kind, _, _, at, n in list(san_probe.records(plain)):
        if kind not in new or kind in seen:
            continue
        seen.add(kind)
        data = new[kind]
        if len(data) != n:
            raise ValueError("This program is packed in its update file; that is not supported.")
        if kind == "ND1":
            data = add_up(data)
        plain[at:at + n] = data
        head = re.sub(rb"SUM=\d+", b"SUM=%d" % sum(data), bytes(plain[start:at]))
        plain[start:at] = head.rstrip(b" ").ljust(at - start) if len(head) <= at - start else head.rstrip(b" ")
    if seen != set(new):
        raise ValueError("This is not an update file as downloaded: parts of it are missing.")
    return scramble(plain)[:len(raw)]


def installed(model, parts, size):
    """The main program that an update left in the flash, or None if there never was one. size: of the original program."""
    info = bytes(parts.get(0x65, b"")[:0x38])
    if info[:4] != b"0IPI" and model["places"].get("flash room") and info.strip(b"\xff"):
        raise NoProgram("The update was interrupted while the boot record was being written. A real camera may not know where its program is.")
    if info[:4] != b"0IPI" or not model["places"].get("flash room"):
        return None
    if struct.unpack_from("<I", info, 0xC)[0] == LOST:
        raise NoProgram("The update was interrupted while the program was being written. This camera has none now.")
    start, length = struct.unpack_from("<2I", info, 0x24)    # the place for programs without LOADADDRESS= in their header
    if not info[0x34] or length != size:
        return None
    return bytes(parts[0x69][start * 512:start * 512 + length])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("update")
    ap.add_argument("card", help="the card image to write")
    ap.add_argument("--patch", action="append", default=[])
    ap.add_argument("--size", default="sd-256m", choices=[n for n, c in xz2_card.CARDS.items() if c[3] in ("FAT16", "FAT32") and n.startswith("sd")])
    a = ap.parse_args()
    try:
        data = build(a.update, a.patch)
    except ValueError as e:
        sys.exit(str(e))
    card = xz2_card.new(a.size)
    xz2_card.put(card, "FIRMWARE", "FIRMWARE.BIN", data)
    card.save(a.card)
    print(f"{a.card}: {len(data):,} bytes in FIRMWARE/FIRMWARE.BIN. For the emulator only, never for a real camera.")


if __name__ == "__main__":
    main()
