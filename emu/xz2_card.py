#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""xz2_card.py - memory cards for the emulated cameras: SD, SDHC, SDXC, microSD in its adapter, and xD.

    py emu/xz2_card.py                                       the cards there are
    py emu/xz2_card.py sdxc-64g NEW.img                      a freshly formatted card as an image file (most of it takes no space)
    py emu/xz2_card.py --list CARD.img                       the files on an image, also one read from a real card
    py emu/xz2_card.py --extract FOLDER CARD.img

What a camera takes is in san_models.py. The firmware's own file system code does all the work on a card; the code here only makes
new ones and reads files off them. A card is a Disk, which stores just the parts that were written to.

Sizes and layouts follow the usual ones: FAT16 up to 2 GB, FAT32 on SDHC up to 32 GB, exFAT on SDXC. xD cards ended at 2 GB, so
they have FAT12 or FAT16, never FAT32. A card with "-blank" added has no file system: the camera asks to format it.
"""
import os
import struct
import subprocess
import sys

CHUNK = 1 << 16


class Missing(Exception):
    """A part of a disk that has not been read yet: (byte, length)."""


class Disk:
    """A block device in memory. Reads and writes like a bytearray, but only by slices."""
    def __init__(self, sectors, kind=0x100, chunks=None):
        self.sectors, self.kind, self.chunks, self.locked, self.partial = sectors, kind, chunks or {}, False, False

    def __len__(self):
        return self.sectors * 512

    def __getitem__(self, span):
        a, b, _ = span.indices(len(self))
        out, at = bytearray(max(0, b - a)), a
        while at < b:
            n, off = divmod(at, CHUNK)
            m = min(CHUNK - off, b - at)
            part = self.chunks.get(n)
            if part is None and self.partial:
                raise Missing(a // CHUNK * CHUNK, min(len(self), -(-b // CHUNK) * CHUNK) - a // CHUNK * CHUNK)
            if part is not None:
                out[at - a:at - a + m] = part[off:off + m]
            at += m
        return bytes(out)

    def __setitem__(self, span, data):
        a, b, _ = span.indices(len(self))
        if len(data) != b - a:
            raise ValueError("a disk does not change its size")
        at = a
        while at < b:
            n, off = divmod(at, CHUNK)
            m = min(CHUNK - off, b - at)
            piece = data[at - a:at - a + m]
            part = self.chunks.get(n)
            if part is None and (self.partial or any(piece)):
                part = self.chunks[n] = bytearray(CHUNK)
            if part is not None:
                part[off:off + m] = piece
            at += m

    def pack(self):
        """For saving."""
        used = [(n, d) for n, d in sorted(self.chunks.items()) if any(d)]
        return struct.pack("<8sQII", b"SANDISK1", self.sectors, self.kind, len(used)) + b"".join(struct.pack("<I", n) + bytes(d) for n, d in used)

    @classmethod
    def unpack(cls, data):
        if data[:8] != b"SANDISK1":                         # from before version 0.13, or the image of a card
            disk = cls(len(data) // 512, kind_of(len(data) // 512))
            disk[0:len(disk)] = memoryview(data)[:len(disk)]
            return disk
        sectors, kind, count = struct.unpack_from("<QII", data, 8)
        size = CHUNK + 4
        return cls(sectors, kind, {struct.unpack_from("<I", data, 24 + i * size)[0]: bytearray(data[28 + i * size:24 + (i + 1) * size]) for i in range(count)})

    @classmethod
    def load(cls, path):
        """An image file, of a whole card."""
        with open(path, "rb", buffering=0) as f:
            f.seek(0, 2)
            sectors = f.tell() // 512
            disk, at, zeros = cls(sectors, XD if sectors in XD_SHAPES else kind_of(sectors)), 0, bytes(CHUNK)
            while at < sectors * 512:
                if at % (64 * CHUNK) == 0 and hasattr(os, "SEEK_DATA"):     # jump over the holes that save() leaves
                    try:
                        at = max(at, os.lseek(f.fileno(), at, os.SEEK_DATA) // CHUNK * CHUNK)
                    except OSError:                         # nothing more in the file, or a file system without holes
                        if os.lseek(f.fileno(), 0, os.SEEK_HOLE) < sectors * 512:
                            break
                f.seek(at)
                data = f.read(CHUNK)
                if data != zeros[:len(data)]:
                    disk.chunks[at // CHUNK] = bytearray(data.ljust(CHUNK, b"\0"))
                at += CHUNK
        return disk

    def save(self, path):
        """As an image of the whole card. The empty part takes no room, if the disk's file system can do that."""
        with open(path, "wb") as f:
            if os.name == "nt":
                subprocess.run(["fsutil", "sparse", "setflag", path], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            f.truncate(len(self))
            for n, data in sorted(self.chunks.items()):
                f.seek(n * CHUNK)
                f.write(data[:len(self) - n * CHUNK])


XD = 0x800                                                  # own code; the others are the firmware's: 1 = high capacity, 0x10 = above 32 GB


def kind_of(sectors):
    return 0x100 if sectors <= 4 << 21 else 0x101 if sectors <= 0x4000000 else 0x111


# name: (what it is, sectors, kind, file system, sectors before the partition, sectors per cluster)
CARDS = {
    "sd-256m": ("SD 256 MB", 0x80000, 0x100, "FAT16", 0x80, 16),
    "sd-2g": ("SD 2 GB", 3842048, 0x100, "FAT16", 0x87, 64),
    "sdhc-8g": ("SDHC 8 GB", 15523840, 0x101, "FAT32", 8192, 64),
    "sdhc-32g": ("SDHC 32 GB", 62333952, 0x101, "FAT32", 8192, 64),
    "sdxc-64g": ("SDXC 64 GB", 124735488, 0x111, "exFAT", 32768, 256),
    "sdxc-128g": ("SDXC 128 GB", 249737216, 0x111, "exFAT", 32768, 256),
    "microsd-2g": ("microSD 2 GB", 3842048, 0x100, "FAT16", 0x87, 64),
    "microsdhc-8g": ("microSDHC 8 GB", 15523840, 0x101, "FAT32", 8192, 64),
    "microsdhc-32g": ("microSDHC 32 GB", 62333952, 0x101, "FAT32", 8192, 64),
    "xd-16m": ("xD 16 MB", 32000, XD, "FAT12", 41, 32),
    "xd-256m": ("xD 256 MB", 512000, XD, "FAT16", 49, 32),
    "xd-2g": ("xD 2 GB", 4095616, XD, "FAT16", 123, 64),
}
XD_SHAPES = {32000: (4, 16), 512000: (16, 32), 4095616: (66, 63)}     # heads, sectors: from the mju 7000's table, as the numbers above
SD = ("sd-256m", "sd-2g")
SDHC = SD + ("sdhc-8g", "sdhc-32g")
SDXC = SDHC + ("sdxc-64g", "sdxc-128g")
XD_ONLY = ("xd-16m", "xd-256m", "xd-2g")
XD_AND_MICROSD = XD_ONLY + ("microsd-2g", "microsdhc-8g", "microsdhc-32g")


def new(name="sd-256m"):
    """A new card by its name in CARDS."""
    name, _, blank = name.partition("-blank")[0], None, name.endswith("-blank")
    _, sectors, kind, system, start, per = CARDS[name]
    disk = Disk(sectors, kind)
    if not blank:
        (format_exfat if system == "exFAT" else format_fat)(disk, start, per, system)
    return disk


def partition(disk, start, code):
    disk[446:462] = struct.pack("<B3sB3sII", 0, b"\2\3\0", code, b"\xfe\xff\xff", start, disk.sectors - start)
    disk[510:512] = b"\x55\xaa"


def fat_layout(disk, start, per, system):
    """(bits of an entry, reserved sectors, sectors of a table, entries in the main folder)"""
    n, wide, bits = disk.sectors - start, system == "FAT32", int(system[3:])
    entries = 0 if wide else 256 if disk.kind == XD else 512
    reserved, root = 32 if wide else 1, entries // 16
    size = 1                                                # sectors of a table
    while (size * 512 * 8 // bits) < (n - reserved - root - 2 * size) // per + 2:
        size += max(1, (((n - reserved - root - 2 * size) // per + 2) * bits // 4096 - size) // 2)
    if disk.sectors == 0x80000:
        size = 128                                          # as in earlier versions of the emulator
    if wide:                                                # clusters begin at a multiple of 4 MB, as on cards from the shop
        reserved += -(start + reserved + 2 * size) % 8192
    return bits, reserved, size, entries


def order(disk):
    """What a camera of 2009 wants to know before it formats a card: the layout. SD cards of a size not known here are treated as the
    next one listed."""
    _, _, _, system, start, per = min(CARDS.values(), key=lambda c: (abs(c[1] - disk.sectors), c[2] != disk.kind))
    bits, reserved, size, entries = fat_layout(disk, start, per, system)
    heads, tracks = XD_SHAPES.get(disk.sectors, (255, 63))
    return struct.pack("<10IBBH", 0, heads, tracks, start, disk.sectors - start, (12, 16, 32).index(bits), per, reserved, size, 0xE9, 0, 0x80, entries)


def format_fat(disk, start, per, system):
    n, small, wide = disk.sectors - start, disk.sectors - start < 0x10000, system == "FAT32"
    bits, reserved, size, entries = fat_layout(disk, start, per, system)
    partition(disk, start, {12: 1, 16: 4 if small else 6, 32: 0xC}[bits])
    boot = start * 512
    head = struct.pack("<3s8sHBHBHHBHHHII", b"\xeb\x58\x90" if wide else b"\xeb\x3c\x90", b"XZ2LAB  ", 512, per, reserved, 2, entries,
                       n if small and not wide else 0, 0xF8, 0 if wide else size, 63, 255, start, 0 if small and not wide else n)
    tail = struct.pack("<BBBI11s8s", 0x80, 0, 0x29, 0x20122012, b"XZ2LAB     " if disk.sectors == 0x80000 else b"NO NAME    ", system.ljust(8).encode())
    if wide:
        head += struct.pack("<IHHIHH12x", size, 0, 0, 2, 1, 6)
        info = b"RRaA" + bytes(480) + struct.pack("<4sII12xI", b"rrAa", (n - reserved - 2 * size) // per - 1, 3, 0xAA550000)
    for at in (boot, boot + 6 * 512) if wide else (boot,):
        disk[at:at + len(head + tail)] = head + tail
        disk[at + 510:at + 512] = b"\x55\xaa"
        if wide:
            disk[at + 512:at + 1024] = info
    first = {12: b"\xf8\xff\xff", 16: b"\xf8\xff\xff\xff", 32: struct.pack("<3I", 0x0FFFFFF8, 0x0FFFFFFF, 0x0FFFFFFF)}[bits]
    for copy in (0, 1):
        at = boot + (reserved + size * copy) * 512
        disk[at:at + len(first)] = first


def upper_table():
    """exFAT's table of capital letters, runs that change nothing shortened: 0xFFFF, count."""
    out, code = [], 0
    while code < 0x10000:
        run = code
        while run < 0x10000 and capital(run) == run:
            run += 1
        if run - code > 2:
            out += [0xFFFF, run - code]
            code = run
        else:
            out.append(capital(code))
            code += 1
    return struct.pack(f"<{len(out)}H", *out)


def capital(code):
    c = chr(code).upper()
    return ord(c) if len(c) == 1 and ord(c) < 0x10000 and not 0xD800 <= code < 0xE000 else code


def rotated_sum(data, bits=32, value=0, skip=()):
    for i, b in enumerate(data):
        if i not in skip:
            value = ((value << bits - 1 | value >> 1) + b) & (1 << bits) - 1
    return value


def format_exfat(disk, start, per, _=None):
    n = disk.sectors - start
    table, heap = 16384, 32768                              # the first cluster 16 MB into the partition
    clusters = (n - heap) // per
    size = -(-(clusters + 2) * 4 // 512)
    partition(disk, start, 7)
    boot, cluster, capitals = start * 512, per * 512, upper_table()
    bitmap_clusters = -(-(-(-clusters // 8)) // cluster)
    letters, root = 2 + bitmap_clusters, 3 + bitmap_clusters
    sector = bytearray(struct.pack("<3s8s53xQQIIIIIIHHBBBBB7x", b"\xeb\x76\x90", b"EXFAT   ", start, n, table, size, heap, clusters, root,
                                   0x20122012, 0x100, 0, 9, per.bit_length() - 1, 1, 0x80, 0).ljust(510, b"\0") + b"\x55\xaa")
    region = bytes(sector) + (bytes(508) + b"\0\0\x55\xaa") * 8 + bytes(1024)
    region += struct.pack("<I", rotated_sum(region, skip=(106, 107, 112))) * 128
    for at in (boot, boot + 12 * 512):
        disk[at:at + len(region)] = region
    chain = [0xFFFFFFF8, 0xFFFFFFFF, *range(3, 2 + bitmap_clusters), 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF]
    disk[boot + table * 512:boot + table * 512 + 4 * len(chain)] = struct.pack(f"<{len(chain)}I", *chain)
    data = lambda c: boot + (heap + (c - 2) * per) * 512
    used = (1 << bitmap_clusters + 2) - 1
    disk[data(2):data(2) + 4] = struct.pack("<I", used)
    disk[data(letters):data(letters) + len(capitals)] = capitals
    disk[data(root):data(root) + 96] = struct.pack("<BB30x", 0x83, 0) + struct.pack("<BB18xIQ", 0x81, 0, 2, -(-clusters // 8)) + struct.pack(
        "<BB2xI12xIQ", 0x82, 0, rotated_sum(capitals), letters, len(capitals))


def files(disk):
    """{path: bytes} of everything on the first partition of a card, or on a disk in one bytearray."""
    if disk[510:512] != b"\x55\xaa":
        return {}
    boot = struct.unpack("<I", disk[454:458])[0] * 512
    head = bytes(disk[boot:boot + 512])
    if head[3:11] == b"EXFAT   ":
        return dict(exfat_files(disk, boot, head))
    bits = 32 if head[82:87] == b"FAT32" else {b"FAT12": 12, b"FAT16": 16}.get(head[54:59])
    if not bits:
        return {}
    per, reserved, copies, entries = struct.unpack_from("<BHBH", head, 13)
    size = struct.unpack_from("<I", head, 36)[0] if bits == 32 else struct.unpack_from("<H", head, 22)[0]
    cluster, fat = per * 512, boot + reserved * 512
    root = fat + copies * size * 512
    data = root + entries * 32

    def follow(c):
        if bits == 12:
            return struct.unpack("<H", disk[fat + c * 3 // 2:fat + c * 3 // 2 + 2])[0] >> 4 * (c & 1) & 0xFFF
        return struct.unpack("<I", disk[fat + 4 * c:fat + 4 * c + 4])[0] & 0x0FFFFFFF if bits == 32 else struct.unpack("<H", disk[fat + 2 * c:fat + 2 * c + 2])[0]

    def chain(c, most=1 << 40):
        return clusters(disk, data, cluster, c, follow, (1 << min(bits, 28)) - 16, most)

    def walk(table, prefix):
        for i in range(0, len(table), 32):
            e = table[i:i + 32]
            if e[0] == 0:
                break
            if e[0] in (0xE5, 0x2E) or e[11] & 8:
                continue
            name = e[:8].decode("latin-1").rstrip() + ("." + e[8:11].decode("latin-1") if e[8:11].strip() else "")
            first, length = struct.unpack_from("<HI", e, 26)
            first |= struct.unpack_from("<H", e, 20)[0] << 16 if bits == 32 else 0
            if e[11] & 0x10:
                yield from walk(chain(first), prefix + name.strip() + "/")
            else:
                yield prefix + name.strip(), chain(first, length)[:length]

    return dict(walk(chain(struct.unpack_from("<I", head, 44)[0]) if bits == 32 else bytes(disk[root:data]), ""))


def put(disk, folder, name, data):
    """Write a file into a folder of the main folder of a FAT16 or FAT32 card, as a computer would. Both names in 8.3 capitals. A folder
    of that name is thrown away first, with the files in it."""
    boot = struct.unpack("<I", disk[454:458])[0] * 512
    head = bytes(disk[boot:boot + 512])
    wide = head[82:87] == b"FAT32"
    if disk[510:512] != b"\x55\xaa" or not (wide or head[54:59] == b"FAT16"):
        raise ValueError("files can only be put on FAT16 and FAT32 cards")
    per, reserved, copies, entries = struct.unpack_from("<BHBH", head, 13)
    size = struct.unpack_from("<I", head, 36)[0] if wide else struct.unpack_from("<H", head, 22)[0]
    cluster, fat, width, end = per * 512, boot + reserved * 512, 4 if wide else 2, 0x0FFFFFFF if wide else 0xFFFF
    root = fat + copies * size * 512
    area = root + entries * 32
    table = list(struct.unpack(f"<{size * 512 // width}{'I' if wide else 'H'}", disk[fat:root - (copies - 1) * size * 512]))
    last = min(len(table), (len(disk) - area) // cluster + 2)
    if wide:
        root, entries = area + (struct.unpack_from("<I", head, 44)[0] - 2) * cluster, cluster // 32
    listed = disk[root:root + entries * 32]

    def free(c):
        got = b""
        while 2 <= c < last:
            got += disk[area + (c - 2) * cluster:area + (c - 1) * cluster] if len(got) < 1 << 16 else b""
            following, table[c] = table[c], 0
            c = following
        return got

    def begins(e):
        return struct.unpack_from("<H", e, 26)[0] | (struct.unpack_from("<H", e, 20)[0] << 16 if wide else 0)

    at = next((i for i in range(0, len(listed), 32) if listed[i:i + 11] == folder.ljust(11).encode()), None)
    if at is not None:
        inside = free(begins(listed[at:at + 32]))
        for i in range(64, len(inside), 32):
            if inside[i] and inside[i] != 0xE5 and not inside[i + 11] & 0x18:
                free(begins(inside[i:i + 32]))
    else:
        at = next(i for i in range(0, len(listed), 32) if listed[i] in (0, 0xE5))
    need = 1 + -(-len(data) // cluster)
    first = run = 2
    for c in range(2, last):                                # a place where it fits in one piece
        if table[c]:
            run = c + 1
        elif c - run + 1 == need:
            first = run
            break
    else:
        raise ValueError("the card is too full")
    table[first] = end
    table[first + 1:first + need] = [*range(first + 2, first + need), end]
    packed = struct.pack(f"<{len(table)}{'I' if wide else 'H'}", *table)
    for copy in range(copies):
        disk[fat + copy * size * 512:fat + (copy + 1) * size * 512] = packed

    def entry(name, kind, c, length):
        stem, _, ending = name.partition(".") if name.strip(".") else (name, "", "")
        return struct.pack("<8s3sB8xHHHHI", stem.ljust(8).encode(), ending.ljust(3).encode(), kind, c >> 16, 0x6000, 0x4D9B, c & 0xFFFF, length)

    disk[root + at:root + at + 32] = entry(folder, 0x10, first, 0)
    inside = entry(".", 0x10, first, 0) + entry("..", 0x10, 0, 0) + entry(name, 0x20, first + 1, len(data))
    where = area + (first - 2) * cluster
    disk[where:where + cluster] = inside.ljust(cluster, b"\0")
    disk[where + cluster:where + cluster + len(data)] = data
    if wide:                                                # the count of free clusters is not known any more
        disk[boot + 512 + 488:boot + 512 + 496] = b"\xff" * 8


def clusters(disk, data, cluster, c, follow, end, most):
    """The contents of a chain; neighbours are read in one go."""
    out, got = [], 0
    while 2 <= c < end and got < most:
        first = last = c
        c = follow(c)
        got += cluster
        while c == last + 1 and got < most:
            last, c, got = c, follow(c), got + cluster
        out.append(bytes(disk[data + (first - 2) * cluster:data + (last - 1) * cluster]))
    return b"".join(out)


def exfat_files(disk, boot, head):
    table, _, heap, count, root = struct.unpack_from("<5I", head, 80)
    cluster, fat, data = 512 << head[109], boot + table * 512, boot + heap * 512
    follow = lambda c: struct.unpack("<I", disk[fat + 4 * c:fat + 4 * c + 4])[0]

    def contents(c, length, joined):
        if joined:                                          # no chain is kept: all in one piece
            return bytes(disk[data + (c - 2) * cluster:data + (c - 2) * cluster + length]) if c >= 2 else b""
        return clusters(disk, data, cluster, c, follow, count + 2, length)[:length]

    def walk(entries, prefix):
        i = 0
        while i < len(entries) and entries[i]:
            if entries[i] == 0x85:
                more, kind = entries[i + 1], struct.unpack_from("<H", entries, i + 4)[0]
                flags, letters, valid, first, length = struct.unpack_from("<xBxB4xQ4xIQ", entries, i + 32)
                name = b"".join(entries[i + 32 * k + 2:i + 32 * k + 32] for k in range(2, more + 1)).decode("utf-16le", "replace")[:letters]
                inside = contents(first, length, flags & 2)
                if kind & 0x10:
                    yield from walk(inside, prefix + name + "/")
                else:
                    yield prefix + name, inside[:valid].ljust(length, b"\0")
                i += 32 * more
            i += 32

    yield from walk(contents(root, 1 << 40, False), "")


def main():
    import argparse
    import os
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("card", nargs="?", help="one of the names, or an image file")
    ap.add_argument("image", nargs="?", help="where to write the new card")
    ap.add_argument("--list", action="store_true", help="list the files")
    ap.add_argument("--extract", metavar="FOLDER", help="write the files here")
    a = ap.parse_args()
    if not a.card:
        for name, (what, sectors, _, system, _, _) in CARDS.items():
            print(f"{name:15s} {what:16s} {system}")
        return
    if a.list or a.extract:
        for name, data in files(Disk.load(a.card)).items():
            print(f"{len(data):12,}  {name}")
            if a.extract:
                path = os.path.join(a.extract, *(p for p in name.split("/") if p not in ("", ".", "..")))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(data)
        return
    if not a.image or a.card.removesuffix("-blank") not in CARDS:
        ap.error("give one of the names listed without arguments, and a file to write")
    new(a.card).save(a.image)


if __name__ == "__main__":
    sys.exit(main())
