#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""The XZ-2's H.264 movie encoder and decoder, 0xF00C0000, interrupt 50.

Once started it takes every picture of the sensor by itself and appends it to a ring of H.264 data in RAM ("Annex B": each
unit begins with 00 00 00 01; the first picture has the sequence and picture parameters in front). The firmware follows two
counters and a table, and builds the MOV file:

  +0x200 command, +0x30C clock  answered with one of bits 15, 5, 4, 3, 2 in +0x280 and an interrupt
  +0x280 / +0x284               what has happened (write 1 to clear) / 1 = no interrupt for it
  +0x2C0 bit 1, bit 3           record; play
  +0x26C, +0x2EC                pixels per line / 4, lines / 2
  +0x380, +0x384                the ring's address in units of 4 KB, and length in KB, with the table's 64 KB at its end
  +0x398 / +0x394               how far it is written / read, in KB
  +0x3A0                        pictures finished, 13 bits: index into the table, 8 bytes each:
                                bits 0-23 length, 24-29 quantiser, 30-31 kind of picture

In playback the roles in the ring are swapped: the firmware writes and moves +0x394, the decoder reads and moves +0x398.
Command 9 starts at the beginning of the ring and every command 5 asks for the next picture, answered with bit 2.

  +0x240, +0x244, +0x250        decoded pictures: address in units of 4 KB, distance, how many more buffers take turns

The buffers are those of the display, which follows the decoder by itself. Here all pictures go into the first one.

The compression is done by x264, by way of PyAV, so the pictures are real but not bit for bit those of the camera.
PyAV is optional (requirements-movies.txt). Without it available() is False and the movie button is ignored.
"""
import concurrent.futures
import ctypes
import fractions
import functools
import importlib.util
import struct

import numpy as np

BASE, IRQ = 0xF00C0000, 50
WORKER = concurrent.futures.ThreadPoolExecutor(1)            # one: x264 takes the pictures of a movie one after the other
ANSWERS = {0x2001: 0x8000, 0xA001: 0x8000, 0x4001: 0x8000, 0x69: 0x20, 0x11: 0x10, 9: 8, 5: 4}


@functools.lru_cache(1)
def available():
    """Whether PyAV is there. It is not part of this project and is only needed for movies."""
    return importlib.util.find_spec("av") is not None


class Encoder:
    def __init__(self, camera):
        self.camera, self.happened, self.masked = camera, 0, 0xFFFFFFFF
        self.player = None
        self.codec, self.busy, self.count, self.at, self.sizes, self.lost, self.error = None, 0, 0, 0, [], 0, None
        for off, get in ((0x280, lambda: self.happened), (0x398, lambda: self.at >> 10), (0x3A0, lambda: self.count)):
            camera.fixed[BASE + off] = get

    def reg(self, off):
        return self.camera.reg.get(BASE + off, 0)

    def tell(self, bits):
        self.happened |= bits
        if self.happened & ~self.masked & 0xFFFF:
            self.camera.pending |= 1 << IRQ

    def write(self, off, v):
        if off == 0x280:
            self.happened &= ~v
        elif off == 0x284:
            self.masked = v
            self.tell(0)
        elif off == 0x200 and v in ANSWERS:
            if v == 0x2001:                                 # begin
                self.codec, self.count, self.at = None, 0, 0
            if self.reg(0x2C0) & 8 and v in (5, 9):
                self.play(v)
                if v == 5:
                    return
            self.camera.jobs.append((self.camera.ms + 2, lambda: self.tell(ANSWERS[v])))
        elif off == 0x30C and v == 4:
            self.camera.jobs.append((self.camera.ms + 2, lambda: self.tell(0x8000)))
        elif off == 0x2C0 and v & 2 and not self.codec:
            self.start()

    @property
    def size(self):
        h = (self.reg(0x2EC) & 0xFFF) * 2
        return self.reg(0x26C) * 4, 1080 if h == 1088 else h

    def start(self):
        w, h = self.size
        self.count = self.at = 0
        self.sizes = []
        try:
            self.codec = encoder(w, h)
        except Exception as e:
            self.error, self.codec = f"{type(e).__name__}: {e}", None

    def frame(self):
        """A picture of the sensor is complete."""
        if not self.codec or not self.reg(0x2C0) & 2:
            self.codec = None
            return
        if self.busy > 2:                                   # this PC cannot keep up: leave one out
            self.lost += 1
            return
        self.busy += 1
        codec, size, picture = self.codec, self.size, self.camera.movie_picture(*self.size)

        def work():
            try:
                return codec, encode(codec, picture(), size)
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"

        self.camera.background(work, self.store, WORKER)

    def store(self, result):
        self.busy -= 1
        if not result or result[0] is not self.codec:
            return
        data, first = result[1]
        base, length = self.reg(0x380) << 12, (self.reg(0x384) << 10) - 0x10000
        ram, host = len(self.camera.ram), self.camera.host
        view = np.frombuffer(self.camera.ram, np.uint8)
        n = min(len(data), length - self.at)
        view[(base + self.at) % ram:][:n] = np.frombuffer(data, np.uint8)[:n]
        view[base % ram:][:len(data) - n] = np.frombuffer(data, np.uint8)[n:]
        self.at = (self.at + len(data)) % length
        struct.pack_into("<II", self.camera.ram, (base + length + 8 * self.count) % ram, len(data) | 26 << 24 | (0 if first else 1) << 30, 0)
        self.count = (self.count + 1) % 0x2000
        self.sizes.append(len(data))
        self.tell(4)


    def play(self, v):
        if v == 9:
            self.count = self.at = 0
            try:
                self.player = decoder()
            except Exception as e:
                self.error, self.player = f"{type(e).__name__}: {e}", None
            return
        player, data = self.player, self.next_unit()

        def work():
            try:
                return player, decode(player, data) if player and data else None
            except Exception as e:                          # damaged data: the picture before stays
                self.error = f"{type(e).__name__}: {e}"

        self.camera.background(work, self.show, WORKER)
        if self.camera.working:                             # the firmware gives up after 66 ms: let the camera wait for a slow PC
            late = self.camera.working[-1][0]
            self.camera.jobs.append((self.camera.ms + 45, lambda: concurrent.futures.wait([late])))

    def next_unit(self):
        """The ring's data up to and with the next picture."""
        base, length = (self.reg(0x380) << 12) % len(self.camera.ram), self.reg(0x384) << 10
        ready = ((self.reg(0x394) + 1 << 10) - self.at) % length
        data = b""
        for size in (min(ready, 0x40000), ready):           # nearly always enough
            n = min(size, length - self.at)
            data = ctypes.string_at(self.camera.host + base + self.at, n) + ctypes.string_at(self.camera.host + base, size - n)
            start = picture = data.find(b"\0\0\1")
            while start >= 0 and data[start + 3:start + 4] and data[start + 3] & 31 not in (1, 5):
                start = data.find(b"\0\0\1", start + 3)
            end = data.find(b"\0\0\1", start + 3) if start >= 0 else -1
            if end >= 0:
                break
        if picture < 0 or start < 0:
            return b""
        if end >= 0:
            data = data[:end]
        self.at = (self.at + len(data)) % length
        return data

    def show(self, result):
        if result and result[0] is self.player and result[1]:
            (w, h), pixels = result[1]
            dst, pitch = (self.reg(0x240) << 12) % len(self.camera.ram), self.reg(0x26C) * 8
            if pitch >= w * 2 and dst + h * pitch <= len(self.camera.ram):
                for y in range(h if pitch != w * 2 else 1):
                    n = w * 2 if pitch != w * 2 else len(pixels)
                    ctypes.memmove(self.camera.host + dst + y * pitch, pixels[y * w * 2:][:n] if y else pixels, n)
                self.camera.picture(dst, (w, h), pixels)
        self.count = (self.count + 1) % 0x2000
        self.tell(4)


def encoder(w, h):
    import av
    c = av.CodecContext.create("libx264", "w")
    c.width, c.height, c.pix_fmt, c.time_base = w, h, "yuv420p", fractions.Fraction(1, 30)
    c.gop_size, c.max_b_frames, c.thread_count = 15, 0, 1
    c.options = {"preset": "ultrafast", "tune": "zerolatency", "crf": "20", "profile": "high",
                 "x264-params": f"slices=1:scenecut=0:fullrange=on:colormatrix=smpte170m:vbv-maxrate={w * h // 104}:vbv-bufsize={w * h // 104}"}
    return c


def decoder():
    import av
    c = av.CodecContext.create("h264", "r")
    c.thread_count = 1
    c.flags |= av.codec.context.Flags.low_delay
    return c


def test():
    """One picture there and back: length, and what came out."""
    grey = np.full((64, 256), 200, np.uint8)
    data, _ = encode(encoder(128, 64), grey, (128, 64))
    size, pixels = decode(decoder(), data)
    if size != (128, 64) or abs(int(pixels[5000]) - 200) > 3:
        raise ValueError(f"movie encoder: {size}, {pixels[5000]}")
    return len(data), size


def decode(player, data):
    """The next picture as (width, height), Y Cb Y Cr lines."""
    import av
    for f in player.decode(av.Packet(data)):
        g = f.reformat(format="yuyv422", src_color_range=2, dst_color_range=2)          # full range, and it must stay so
        p, n = bytes(g.planes[0]), g.planes[0].line_size
        w, h = g.width, g.height
        return (w, h), p[:w * 2 * h] if n == w * 2 else b"".join(p[y * n:][:w * 2] for y in range(h))


def encode(codec, picture, size):
    """One picture (Y Cb Y Cr lines): its H.264 units, and whether it stands by itself."""
    import av
    w, h = size
    planes = np.vstack([picture[:, 0::2], picture[0::2, 1::4].reshape(-1, w), picture[0::2, 3::4].reshape(-1, w)])
    f = av.VideoFrame.from_ndarray(planes, format="yuv420p")
    data = b"".join(bytes(p) for p in codec.encode(f))
    units = [u for u in data.replace(b"\0\0\0\1", b"\0\0\1").split(b"\0\0\1") if u]
    keep = [u for u in units if u[0] & 31 in (1, 5, 7, 8)]  # without the encoder's remarks
    # the firmware copies the parameter sets in steps of 4 bytes; more zeros after a unit are allowed
    keep = [u.ljust(-(-len(u) // 4) * 4, b"\0") if u[0] & 31 in (7, 8) else u for u in keep]
    return b"".join(b"\0\0\0\1" + u for u in keep), any(u[0] & 31 == 5 for u in keep)
