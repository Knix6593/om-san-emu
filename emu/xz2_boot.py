#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""xz2_boot.py - runs the Olympus XZ-2 v1.3 main program in Unicorn, and that of the XZ-10 v1.1 as far as live view and menus.

    py -m pip install unicorn pillow numpy av
    py emu/xz2_boot.py SAN_E_531_1300_0000_0000.bin --camera-ms 4000 --out boot_out

The update file as downloaded is enough; the records from san_probe.py --split also work (MAIN, --nd1, --nd2). What differs
between cameras is in san_models.py. With both flash records it reaches the shooting screen. A blank virtual camera is powered on once so the
firmware writes its own factory defaults, then booted again for real. Without them it ends at "NO NAND".

Take a photo (hold half-press for autofocus, then full press), then play it back. The mode dial starts at P:

    ... --camera-ms 11000 --press half@2000+2500 --press shutter@4200+300 --press play@7500 --out shot

Files the firmware saves are copied to shot/card/ (or shot/internal/ with --no-card), every sound it plays to
shot/sound/. A movie is started and stopped with --press movie@... view.png is what the screen in use shows at the end. Cables are plugged in like buttons, and stay in
unless a time is given:

    --press usb@8000        a virtual computer finds the camera and copies its files to shot/usb/
    --press hdmi@8000       a 1080i television on the HDMI socket: the camera changes to playback
    --press av@8000         the analogue video cable
    --press vf4@3000        a viewfinder on the accessory port (vf2, vf3 or vf4); vf-button switches to it and back

This is a lab, not a camera, and a good run here says nothing about whether a file is safe to flash.
Nothing is written to the firmware files or to any device.

MODELLED from the firmware's own drivers: interrupt controller, six timers, memory-fill and copy engines, JPEG
encoder and decoder (need pillow), resizer and image-processor completion, sensor timing generator, buttons, mode
dial, rear dial, front ring, touch screen, raw development and scaling, movie encoder and decoder (xz2_movie.py, needs the optional package av), the sensor's serial bus, zoom motor with encoder, end stops and vane, focus home sensor, aperture motor and grey filter, audio engine, USB device
controller, HDMI hot-plug and EDID bus, input clock, general-purpose pins, the second processor with its own program (xz2_stabiliser.py), clock-chip link,
display pointers and palette, flash partitions and internal memory (at the firmware's read/write calls, not the
OneNAND chip itself), CP15 TCM registers, IRQ/SWI entry, wait-for-interrupt.

STAND-INS, which invent what the camera sees:
  sensor  frame timing, an even scene of --light brightness that is sharpest at one focus position, a drawn test chart in
          place of live view and in movies, and the same chart as raw sensor data for photos (xz2_image.py). All get lighter
          and darker with shutter time, aperture and gain                 --real-sensor -> live view never starts
  card    a blank 256 MB FAT16 card at the firmware's block read/write calls; the file system is the firmware's own
                                                                         --no-card     -> internal memory
  microphone  a 440 Hz tone
  television, computer, viewfinder   see above; the viewfinder answers at the firmware's I2C read/write calls
  The zoom motor's speed and far end stop are guesses.                   --jammed-lens -> "Zoom Error"

NOT MODELLED: what the settings do to the colours (white balance, picture modes, art filters), noise, the stabiliser's filters and lens group, HDMI copy protection, printing, writing
to the camera over USB, remote cable, wireless flash.

GUESSED: flash times and what a power loss leaves (san_models.py, FlashJob), the grey filter's strength (3 stops), the exposure a middle grey needs, sensor-ADC readings (battery full, everything else mid-scale), TCM size, 60 Hz panel, 72 MHz sensor clock,
tick rate (one per --period code blocks, not real time), and every other register, which reads back the last value
written. A register polled over 64 times from one place (4096 if the firmware wrote it) gets made-up changing
values; those are the "guessed polls".
"""
import argparse
import calendar
import collections
import concurrent.futures
import ctypes
import functools
import hashlib
import json
import math
import os
import platform
import random
import struct
import sys
import threading
import time
import wave

import san_models
import xz2_card
from unicorn import UC_ARCH_ARM, UC_HOOK_BLOCK, UC_HOOK_CODE, UC_HOOK_INTR, UC_HOOK_MEM_UNMAPPED
from unicorn import UC_MODE_ARM, UC_PROT_ALL, Uc, UcError
from unicorn import arm_const as A

RAM = 0x10000000                       # 256 MB, seen at 0x0, 0x40000000 (uncached) and 0x60000000
INTC, LINES, FILL = 0xE1E00000, 0xF0040000, 0xF0030000       # interrupt controller, the older kind, rectangle filler
HELPER, HELPER_IRQ = 0xF008C000, 0                # serial line to the older cameras' second processor: +0 control, +4 out, +8 state, +C in
TIMERS, TICKS_MS = 0xE1E01000, 12000   # six timers, 0x10 apart, 12 MHz: +0 control (bits 31:8 period, bit 1 ended), +4 count, +8 run
LOOPS = 335                                                 # what a steady clock gives when the firmware measures its delay loop
TICK_IRQ, VSYNC_IRQ, NO_IRQ = 4, 24, 0x1F
INPUTS, PINS = 0x80000000, 0xF0080000                    # buttons, clock, power; general-purpose pins
JPEG, CODEC, JPEG_IRQ = 0xF01B0000, 0xE0800000, 30
COPY, COPY_IRQ = 0xF0160000, 51
FIELD_IRQS = (25, 26, 112)                               # palette and overlay updates and movie playback, tied to the panel refresh
INPUT_CLOCK = 512                                        # Hz, 7-bit counter in 0x80000144 (51 counts = 0.1 s)
BUTTONS, SWITCHES = INPUTS + 0x310, INPUTS + 0x314       # both active low
PLUGS = ("usb", "hdmi", "av", "vf2", "vf3", "vf4")       # stay connected unless a time is given
MODE_LEVELS = (0xF2, 0xD8, 0xBF, 0xA5, 0x8B, 0x72, 0x59, 0x40, 0x27, 0x0D)       # mid-points of the dial's ladder
I2C, I2C_IRQ = 0xE1100000, 11                                      # as Samsung's S3C block: +0 control, +4 start/stop, +0xC data
CLOCK = INPUTS + 0x80                                    # date and time: +0 new value, +4 now, +0xC bits 0-1 set; seconds since 1970
STATS = 0xF0050000                                       # metering: grids of contrast and brightness, written to RAM
ENGINE, ENGINE_IRQ = 0xF0180000, 28                      # image processor: 8 channels, one hex digit each
RESIZER, RESIZER_IRQ = 0xF01A0000, 29
DEVELOP = 0xF0110000                                        # raw development
TIMING = 0xF0100000                                      # sensor timing generator
ZOOM_MOTOR, ZOOM_IRQ = 0xF0090000, 17                    # DC motor drive; position is counted from its encoder pulses
AUDIO, AUDIO_IRQ = 0xF0150000, 38                          # plays a ring of sound from RAM; DAC and amplifier at +0x1000
AUDIO_CLOCKS = {0x2D: 44100, 0x31: 48000, 0x41: 32000, 0x40: 31488}                 # clock divider in 0xF0000020 -> base rate
USB, USB_IRQS = 0xE1000000, (52, 55, 59)                  # Synopsys DesignWare core, device side
HDMI, HDMI_IRQ, DDC = 0xF0194000, 126, 0xF00B1A4C        # layout as Samsung's S5P transmitter; the TV's bit-banged I2C bus
TOUCH_IRQ = 18
RING, RING_IRQS = 0xF01502F0, (100, 101)                 # two-phase encoder, bits 0 and 16
SCALER = 0xF011A000                                      # two output sizes at +8 and +C, lines << 16 | columns
IMAGE, VIDEO = 0xF0180300, 0xF0190070                    # image-processor output; display's live-view buffers
DISPLAY, PALETTES, PALETTE_OF = 0xF0190000, 0xE0D00000, (8, 24)
OVERLAY = (0xF0190130, 0xF0190250)                       # display's two 8-bit overlays, bottom one first
SCREENS = (0xF00000, 0xF4B000, 0xF96000, 0xFE1000)       # 640x480, 8-bit palette index
IO = ((0x70000000, 0x20000000), (0xA0000000, 0x10000000), (0xC0000000, 0x20B00000),
      (0xE0C00000, 0x1F3FF000))


def from_ycbycr(raw, w, h, tables):
    """A 4:2:2 JPEG made with the given quantisation tables (row by row)."""
    import io
    from PIL import Image
    planes = [Image.frombytes("L", (w, h), raw[0::2])] + \
             [Image.frombytes("L", (w // 2, h), raw[i::4]).resize((w, h), Image.NEAREST) for i in (1, 3)]
    out = io.BytesIO()
    Image.merge("YCbCr", planes).save(out, "JPEG", qtables=[[v or 1 for v in t] for t in tables], subsampling="4:2:2")
    data, at, parts = out.getvalue(), 2, collections.defaultdict(bytes)
    while data[at + 1] != 0xDA:
        n = int.from_bytes(data[at + 2:at + 4], "big")
        parts[data[at + 1]] += data[at + 4:at + 2 + n]
        at += 2 + n
    # The hardware's header is 589 bytes, with one table segment of each kind: the firmware overwrites exactly that many.
    return b"\xff\xd8" + b"".join(b"\xff" + bytes((k,)) + struct.pack(">H", len(parts[k]) + 2) + parts[k]
                                   for k in (0xDB, 0xC4, 0xC0)) + data[at:]


def resize_ycbycr(raw, size, new):
    from PIL import Image
    (w, h), (nw, nh) = size, new
    y, cb, cr = (Image.frombytes("L", wh, raw[i::step]).resize(to, Image.BILINEAR) for wh, i, step, to in
                 (((w, h), 0, 2, (nw, nh)), ((w // 2, h), 1, 4, (nw // 2, nh)), ((w // 2, h), 3, 4, (nw // 2, nh))))
    out = bytearray(2 * nw * nh)
    out[0::2], out[1::4], out[3::4] = y.tobytes(), cb.tobytes(), cr.tobytes()
    return bytes(out)


@functools.lru_cache(2)                                     # playback decodes a photo twice in a row
def to_ycbycr(jpeg, w, h):
    from io import BytesIO
    from PIL import Image
    im = Image.open(BytesIO(jpeg))
    im.draft("YCbCr", None)
    y, cb, cr = im.convert("YCbCr").resize((w, h)).split()
    out = bytearray(2 * w * h)
    out[0::2] = y.tobytes()
    out[1::4] = cb.tobytes()[0::2]
    out[3::4] = cr.tobytes()[1::2]
    return bytes(out)


@functools.lru_cache(4)
def wide_photograph(path, off):
    return resize_ycbycr(photograph(path, 320, 480, off), (640, 480), (720, 480))


WORKERS = concurrent.futures.ThreadPoolExecutor(2)


class LiveUc:
    """Unicorn that keeps time by the PC's clock. A camera millisecond ends when the emulated processor has had TICK seconds
    to itself; time spent in this script (hardware accesses, pictures) does not count, so a slow PC gives a slow camera
    and not one that runs out of time.

    How a run ends: calling emu_stop from another thread, or inside an access, leaves the program counter at an older place,
    and everything since is done twice, hardware commands included. So Unicorn calls stop_switch at the start of every
    block of code, where the counter is right, and that stops the run once the switch is on."""
    TICK, SPEED = 0.001, None

    def __init__(self, *a):
        if LiveUc.SPEED is None:
            LiveUc.SPEED = 0
            LiveUc.SPEED = calibrate()
        self.uc = Uc(*a)
        self.switch = None                                  # made at the first run, as the processor type must be set before
        self.cost = [0.0, 0.0, 0.0, 0, 0]                   # seconds running, handling accesses, over time; accesses, runs
        self.due, self.left, self.seen, self.busy, self.going = float("inf"), self.TICK, 0.0, True, True
        self.lock = threading.Lock()

    def _gate(self, fn):
        clock, cost = time.perf_counter, self.cost

        def gated(*a):
            self.busy = True
            self.seen = t = clock()
            if t > self.due:
                self.switch(True)
            try:
                return fn(*a)
            finally:
                t = clock() - t
                self.due += t
                cost[1] += t
                cost[3] += 1
                self.busy = False
        return gated

    def __getattr__(self, name):
        return getattr(self.uc, name)

    def mmio_map(self, base, size, read, read_data, write, write_data):
        self.uc.mmio_map(base, size, self._gate(read), read_data, self._gate(write), write_data)

    def hook_add(self, kind, fn, *a):
        return self.uc.hook_add(kind, self._gate(fn) if kind == UC_HOOK_CODE else fn, *a)

    def used(self):
        """Processor time used in this millisecond, up to the access being handled."""
        return self.TICK - (self.left if self.due == float("inf") else max(0.0, self.due - self.seen))

    def new_tick(self):
        self.left = self.TICK

    def emu_start(self, *a):
        if self.switch is None:
            self.switch = stop_switch(self.uc)
        with self.lock:
            self.switch(False)
            t = time.perf_counter()
            self.due, self.busy = t + self.left, False
        try:
            self.uc.emu_start(*a)
        finally:
            with self.lock:
                end = time.perf_counter()
                self.cost[2] += max(0.0, end - self.due) if self.due else 0
                self.left, self.due, self.busy = max(1e-6, self.due - end), float("inf"), True
            self.cost[0] += end - t
            self.cost[4] += 1

    def watch(self):
        """In a second thread: ends the millisecond in stretches without any access."""
        while self.going:
            time.sleep(max(0.0002, min(0.002, self.due - time.perf_counter())))
            with self.lock:
                if not self.busy and time.perf_counter() > self.due:
                    self.switch(True)


def stop_switch(uc):
    """Makes Unicorn look at a switch at the start of every block, and returns the function that sets it."""
    from unicorn.unicorn_py3.unicorn import uclib
    pointer = ctypes.c_void_p
    add = ctypes.CDLL(uclib._name).uc_hook_add              # with a native function, which the Python wrapper does not offer

    def hook(at):
        handle = ctypes.c_size_t()
        if add(uc._uch, ctypes.byref(handle), ctypes.c_int(UC_HOOK_BLOCK), pointer(at), pointer(0), ctypes.c_uint64(1), ctypes.c_uint64(0)):
            raise RuntimeError("Unicorn refused the block hook")
        return handle.value

    stop, idle = (ctypes.cast(f, pointer).value for f in (uclib.uc_emu_stop, uclib.uc_arch_supported))
    if platform.machine().lower() in ("amd64", "x86_64") and sys.maxsize > 1 << 32:
        flag = ctypes.c_uint32(0)                           # if (flag) uc_emu_stop(uc);  as machine code, 28 bytes
        code = b"\x48\xb8" + struct.pack("<Q", ctypes.addressof(flag)) + b"\x83\x38\x00\x75\x01\xc3\x48\xb8" + struct.pack("<Q", stop) + b"\xff\xe0"
        if sys.platform == "win32":
            alloc = ctypes.windll.kernel32.VirtualAlloc
            alloc.restype, alloc.argtypes = pointer, (pointer, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32)
            at, page = alloc(None, 4096, 0x3000, 0x40), None
        else:
            import mmap
            page = mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)
            at = ctypes.addressof(ctypes.c_char.from_buffer(page))
        if at:
            ctypes.memmove(at, code, len(code))
            hook(at)

            def switch(on, page=page):
                flag.value = on
            return switch
    # Other processors: a function that does nothing, exchanged for uc_emu_stop inside Unicorn's hook record. With a single
    # hook Unicorn would build the address into the code, hence the second one.
    base = hook(idle)
    hook(idle)
    for off in range(0, 128, 8):
        record = ctypes.c_uint64.from_address(base + off)
        if record.value == idle:
            def switch(on):
                record.value = stop if on else idle
            return switch
    raise RuntimeError("Unicorn's hook record looks different from what this version knows")


def quick_pc(uc):
    """A function that reads the program counter. Asked for at most hardware accesses, so it goes past Unicorn's slow Python layer."""
    try:
        from unicorn.unicorn_py3.unicorn import uclib
        read, engine, value = uclib.uc_reg_read, uc._uch, ctypes.c_uint32()
        where = ctypes.byref(value)
    except (ImportError, AttributeError):
        return lambda: uc.reg_read(A.UC_ARM_REG_PC)

    def pc():
        read(engine, A.UC_ARM_REG_PC, where)
        return value.value
    return pc


REFERENCE, ENOUGH = 285, 0.0004                             # rounds per ms on the PC this was tuned on, and what the firmware needs there


def calibrate():
    """How fast this PC emulates, in rounds of a small loop per millisecond, and from that the length of LiveUc.TICK. On the
    tuning PC the firmware still started with half of ENOUGH. Too little shows as pages that never come or a black screen."""
    code = "0f12a0e3 015aa0e3 002091e5 6430a0e3 004095e5 034084e0 004085e5 013053e2 faffff1a 010080e2 f6ffffea"
    uc, rounds, clock = Uc(UC_ARCH_ARM, UC_MODE_ARM), 5000, time.perf_counter
    seen = [0, 0.0]                                         # accesses, and the time they took, which LiveUc does not count

    def read(*_):
        t = clock()
        seen[0] += 1
        if seen[0] % rounds == 0:
            uc.emu_stop()
        seen[1] += clock() - t
        return 0

    uc.ctl_set_cpu_model(A.UC_CPU_ARM_946)
    switch = stop_switch(uc)                                # kept, as the code it points to must stay
    uc.mem_map(0, 0x2000)
    uc.mem_write(0, bytes.fromhex(code))                    # reads a register, then goes 100 times through memory
    uc.mmio_map(0xF0000000, 0x1000, read, None, lambda *_: None, None)
    best = 0
    for n in range(12):                                     # the best of a few, as the PC may be busy with something else
        seen[1], t = 0.0, clock()
        uc.emu_start(8 if n else 0, 0xFFFFFFF0)
        best = max(best, rounds / 1000 / (clock() - t - seen[1]))
    switch(False)
    LiveUc.TICK = max(0.0003, min(0.01, ENOUGH * REFERENCE / max(1, best)))
    return best


class Unplaced(KeyError):
    pass


class OlderStabiliser:
    """Stand-in for the program of the older cameras' second core. It takes messages at 0xA0000004 (a type, data, the sum of both)
    when the main program writes +0, and answers at +0x104; low bits of +0x100: 7 idle, 0 answer ready. Here it agrees to everything."""
    SUM_AT = {0x81: 3, 0x83: 5, 0x86: 2, 0x8E: 3}           # where the sum is in the answers that carry data

    def __init__(self, m):
        self.m, self.log = m, []
        m.fixed[0xA0000200] = 1                             # something new
        m.reg[0xA0000100] = 0x80000007

    def write(self, v):
        if v & 7 == 7:                                      # the answer has been read
            self.m.reg[0xA0000100] = 0x80000007
        elif v >> 31 and not v & 0xFF0001:
            kind = self.m.reg.get(0xA0000004, 0) & 0xFF
            self.log.append((self.m.ms, kind))
            answer = bytearray(8)
            answer[0] = answer[self.SUM_AT.get(kind, 1)] = kind
            self.m.reg[0xA0000104], self.m.reg[0xA0000108] = struct.unpack("<2I", answer)
            self.m.reg[0xA0000100] = 0x80000000


class Helper:
    """The small second processor of the older cameras: keys, clock and battery, over a serial line. A message is a byte with its
    type and number, data, and 0xA5 at the end. Each side sends back what it just got, and the helper asks for every next byte
    with interrupt 0. Here it answers a request at once and holds its own news until the camera has taken the last answer."""
    LONG = 1, 1, 1, 1, 1, 1, 5, 1, 5, 5, 5, 5, 1, 2, 1, 5         # length of the helper's messages with their first byte, per type

    def __init__(self, m):
        self.m, self.got, self.out, self.last, self.sending, self.waiting = m, [], 0, 0, [], []
        self.log, self.waits, self.start_as = [], False, m.model["helper"]
        self.news, self.registers = [], {}                  # events the camera has not asked for yet
        self.asked = collections.Counter()

    def next(self):
        self.m.pending |= 1 << HELPER_IRQ

    def send(self, head, data=()):
        n = self.LONG[head >> 4]
        body = [head, *data, 0, 0, 0, 0][:n]
        self.waiting.append(body + [body[-1], 0xA5])
        self.start()

    def start(self):
        if self.m.pending >> HELPER_IRQ & 1:                # the camera has not even noticed the end of its own message
            self.m.jobs.append((self.m.ms + 1, self.start))
        elif self.waiting and not self.sending and not self.got:
            self.sending = self.waiting.pop(0)
            self.out = self.sending.pop(0)
            self.next()

    def byte(self, v):
        if self.sending:                                    # the camera sends back what it got
            self.out = self.sending.pop(0)
            return self.next()
        self.out, self.last = self.last, v
        self.got.append(v)
        self.next()
        if v in (0xA5, 0xFF) and len(self.got) > 2 and not self.got[-2]:
            got, self.got = self.got[:-2], []
            if v == 0xA5:
                self.asked[got[0]] += 1
                self.log.append((self.m.ms, bytes(got).hex()))
                self.m.jobs.append((self.m.ms + 1, lambda: self.answer(got[0], got[1:])))

    def tell(self, head, *data):
        """An event: something was pressed, turned, opened or plugged. It waits until the camera asks for the next one."""
        self.news.append((head, data))
        if self.waits:
            self.waits = False
            self.send(*self.news.pop(0))

    def answer(self, head, data):
        kind, n = head >> 4, head & 15
        if head == 0x74 and self.start_as is not None:      # what switched the camera on, told once
            self.send(0x10 | self.start_as)
            self.start_as = None
        elif head == 0x70:                                  # everything is done: cut the power
            self.m.off = self.m.off or self.m.ms
        elif head == 0x74:                                  # tell me when something happens
            self.waits = not self.news
            if self.news:
                self.send(*self.news.pop(0))
        elif head in (0x31, 0x35):                          # is a key waiting? 1 takes it, 5 leaves it
            key = next((e for e in self.news if e[0] == 0xD8), None)
            if key and n == 1:
                self.news.remove(key)
            self.send(0xF0 | n, key[1] if key else ())
        elif kind == 3 and n in (0, 15):                    # the time, in seconds since 1970
            self.send(0xF0 | n, int(self.m.clock + self.m.ms / 1000).to_bytes(4, "little"))
        elif kind == 0xB:
            self.m.clock = int.from_bytes(bytes(data[:4]), "little") - self.m.ms / 1000
            self.send(0xF0 | n)
        elif kind == 0xA and n in (6, 7) and len(data) > 3: # its own registers: change bits (and with one byte, or with another), read
            at = data[0] | data[1] << 8
            if n == 6:
                self.registers[at] = self.registers.get(at, 0) & data[2] | data[3]
            self.send(0xF0, (data[0], data[1], self.registers.get(at, 0), 0))
        else:                                               # also 33, what is held down now: 0x2000 shutter half-way, 0x1000 all the
            self.send(0xF0 | n)                             # way, 0x4000 and 0x8000 zoom. Not told: autofocus would never end yet


class XZ2:
    def __init__(self, image, period=20000, live=False, kernel=None, model=san_models.XZ2):
        self.model, self.places = model, model["places"]
        kernel = kernel or {k: a for k, a in self.places.items() if a is not None}
        uc = self.uc = (LiveUc if live else Uc)(UC_ARCH_ARM, UC_MODE_ARM)
        self.soon = False
        self.live = live                                    # about real-time speed, but no two runs are exactly the same
        uc.ctl_set_cpu_model(A.UC_CPU_ARM_946)
        self.at_pc = quick_pc(uc)
        self.ram = (ctypes.c_char * RAM)()
        self.host = ctypes.addressof(self.ram)
        for a in (0, *model["windows"]):
            uc.mem_map_ptr(a, RAM, UC_PROT_ALL, self.host)
        ctypes.memmove(self.host, image, len(image))
        uc.mem_map(0x90000000, 0x100000)          # second core's code window
        uc.mem_map(0xB0000000, 0x100000)          # data TCM, placed there by CP15 c9
        uc.mem_map(0xE0B00000, 0x100000)          # the sound codec's own memory, loaded with its program for every movie
        for base, size in IO + tuple((a, RAM) for a in (0x10000000, 0x20000000, 0x30000000) if a not in model["windows"]):
            uc.mmio_map(base, size, self._read, base, self._write, base)
        self.period, self.next, self.blocks = period, period, 0
        self.jpeg_irq = model.get("jpeg interrupt", JPEG_IRQ)
        self.reg, self.first, self.repeat, self.guessed = {}, {}, {}, collections.Counter()
        self.movie = None                                   # the H.264 encoder
        self.helper = Helper(self) if model["helper"] else None        # older cameras: second processor for keys and clock
        self.second, self.second_on = None, False              # the image stabiliser's processor
        self.colours = bytearray(1024), bytearray(1024)     # colour tables of the two overlays
        self.panel = bytearray(256)                         # registers of the touch controller
        self.chips = {model["clock"]["chip"]: lambda: self.backup}
        if model["touch"]:
            self.chips[8] = lambda: self.panel
        self.waits = self.ring_left = self.ring_at = 0
        self.loop = 0, 0                                    # register being read over and over, and how often
        self.ms, self.t0, self.laps = 0, [None] * 6, [0] * 6
        self.fixed = {0xF01502C0 + 4 * i: 0x08000800 for i in range(8)}      # 12-bit sensor ADC: mid-scale
        self.fixed[0xF01502D0] = 0x0C400A00                 # battery voltage: full; battery temperature: normal
        self.fixed.update({0x18000300: 0xFFFF, 0x18000204: 0xFFFF})         # second processor: idle
        self.fixed[0xE1E02420] = 1                          # clock chip: ready, then its acknowledge bytes
        self.fixed[0xE1E0241C] = lambda: 0x530053 | self.reg.get(0xE1E02418, 0) >> 8 & 0xFF00
        self.fixed[0xA0050030] = 0                          # focus motor driver: idle
        self.fixed[0xA0091008] = 0                          # pulse outputs: writing asks for a stop, bits clear when stopped
        self.fixed[RING] = lambda: self.reg.get(RING, 0)
        self.fixed[0xF011F130] = 1                          # picture block next to raw development: finished at once
        self.fixed[TIMING + 0x588] = lambda: self.wait(self.exposed)  # frames into a long exposure, 0 to the number of extra frames
        self.fixed[TIMING + 0x590] = self.fixed[TIMING + 0x594] = self.sensor_position
        self.fixed[ENGINE + 0x18] = lambda: self.wait(self.done[ENGINE])
        self.fixed[ENGINE + 0x8C] = lambda: (self.reg.get(ENGINE + 0x410, 0) & 0x1FFF) + 1         # lines written: all
        self.fixed[RESIZER + 0x28] = lambda: self.wait(self.done[RESIZER])
        put = lambda a, on, off=0: lambda: (self.reg.get(a, 0) | on) & ~off
        self.fixed.update({                                 # ready/busy flags: always ready, never busy
            0xE1100000: put(0xE1100000, 0x10, 0x200), 0xE1140000: put(0xE1140000, 0x10, 0x200),
            0xE1200018: 0x90, 0xE120002C: 0x10, 0xE1E02120: 1, 0xE1E02320: 1, 0xF0010000: put(0xF0010000, 8),
            0xE1A00024: put(0xE1A00024, 0x10000), 0xF00F0230: put(0xF00F0230, 0),
            ENGINE + 4: put(ENGINE + 4, 0), ENGINE + 0x400: put(ENGINE + 0x400, 0), STATS + 0x24: put(STATS + 0x24, 0),
            0xA0050004: put(0xA0050004, 4), 0xA0060004: put(0xA0060004, 4),     # focus and stabiliser drivers: idle
            0xA00E0420: 0,                                  # start bits, clear themselves
            0xF0095804: put(0xF0095804, 4),                 # pulse outputs of the older cameras: done
            0xF0100598: lambda: self.reg.get(0xF0100598, 0) & ~0x3FF0000 | self.line() << 16,
            0xF010059C: lambda: self.line() << 16,
            0xF01005A0: lambda: self.line() << 16 | (self.ms * 60 // 1000 & 1) << 28,       # a movie picture lasts two refreshes
            STATS + 0xF4: lambda: self.reg.get(STATS + 0xC0, 0), STATS + 0xFC: lambda: self.reg.get(STATS + 0xD0, 0)})
        self.fixed.update(model["ready"])
        self.older_stabiliser = OlderStabiliser(self) if model.get("older stabiliser") else None
        self.exposed, self.pictures, self.decoded, self.developed = 0, {}, None, None
        self.working = []                                   # (picture work in the background, what to do when it is done)
        self.done, self.jobs = {ENGINE: 0, RESIZER: 0}, []  # finished channels; (ms, block) still running
        self.frame_t0, self.frames = 0, 0                   # above: long exposures always read as on their last frame
        self.jpegs, self.copies, self.encoded, self.photos, self.scaled = [], 0, [], [], []
        self.i2c_byte, self.i2c_met = 0, collections.Counter()
        self.i2c, self.i2c_chip, self.i2c_at, self.backup = "idle", 0, 0, bytearray(256)        # chip at 0x30: remembers
        self.clock = 1356998400                             # date and time at power-on: 1 January 2013, always the same
        self.dial = 0                                       # rear-dial counts not yet read
        self.pins = [0xFFFFFFFF] * 16
        self.pins[5] &= ~(1 << 10)                          # high here means "never sleep"
        self.restless, self.dead, self.off = 0, False, None
        self.wired = None                                   # see int_lines()
        self.acknowledged, self.answered = 0, collections.Counter()           # for san_check.py: answered interrupts
        self.pending, self.irqs, self.idle, self.swi = 0, collections.Counter(), 0, 0
        self.tasks, self.started, self.fills, self.seen = {}, [], [], {}
        self.bad, self.why, self.stop_reason, self.pc = None, None, "time limit", model["start"]
        if live:
            threading.Thread(target=uc.watch, daemon=True).start()
            # Measured at start-up. A hiccup of the PC there made it 0 loops, and a delay of 0 loops takes 4 billion.
            uc.hook_add(UC_HOOK_CODE, lambda uc, *_: uc.reg_write(A.UC_ARM_REG_R0, LOOPS), None, *[kernel["store delay loops"]] * 2) if "store delay loops" in kernel else None
        else:
            uc.hook_add(UC_HOOK_BLOCK, self._block)
        uc.hook_add(UC_HOOK_INTR, self._exception)
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._unmapped)
        # The older kernels have no sleep instruction; their idle task is a branch to itself, which is as good a sign.
        self.idle_at = kernel["wait for interrupt"] + 4 if "wait for interrupt" in kernel else kernel.get("idle loop")
        if "idle loop" in kernel:
            uc.hook_add(UC_HOOK_CODE, self._wfi, None, *[kernel["idle loop"]] * 2)
        for name, fn in (("wait for interrupt", self._wfi), ("create task", self._cre), ("start task", self._sta)):
            if name in kernel:
                uc.hook_add(UC_HOOK_CODE, fn, None, kernel[name], kernel[name])

    def set_date(self, seconds, chip=None):
        """Before the start: what the clock chip reads. seconds since 1970, local time; chip: its earlier contents."""
        if chip is not None:
            self.backup = chip
        t = time.gmtime(seconds)
        clock = self.model["clock"]
        if "since" in clock:                                # a counter of seconds since a year
            self.clock = seconds - calendar.timegm((clock["since"], 1, 1, 0, 0, 0))
            for at, v in clock["valid"].items():            # running, never without power, "date was set": no need to ask for it
                self.backup[at] = v
            return
        for at, v in zip(clock["registers"], (t.tm_sec, t.tm_min, t.tm_hour, t.tm_mday - clock.get("from 0", 0),
                                                 t.tm_mon - clock.get("from 0", 0) << clock["month shift"], t.tm_year - 2000)):
            self.backup[at] = v
        self.clock = seconds

    # helpers
    def r(self, n):
        return self.uc.reg_read(A.UC_ARM_REG_R0 + n)

    def lr(self):
        return self.uc.reg_read(A.UC_ARM_REG_LR)

    def chip_write(self, chip, at, v):
        """A byte for a chip on the I2C bus."""
        if chip in self.chips:
            self.chips[chip]()[at] = v
            if chip == 8 and at == 10 and self.panel[:3] == b"\0\xFF\xA5":
                self.panel[:16] = bytes(16)                 # boot loader command A5 with its key: the touch program starts

    def word(self, a):
        return struct.unpack("<I", self.uc.mem_read(a, 4))[0]

    # interrupt controller
    def enabled(self):
        if self.model["lines"]:
            return sum(1 << n for i, n, _ in self.int_lines())
        return sum(self.reg.get(INTC + 0x24 + 4 * i, 0) << 32 * i for i in range(4))

    def active(self):
        """Number of the interrupt that is served next."""
        if self.model["lines"]:
            waiting = self.pending and [(level, i, n) for i, n, level in self.int_lines() if self.pending >> n & 1]
            return min(waiting)[2] if waiting else NO_IRQ
        p = self.pending & self.enabled()
        return next((i for i in range(128) if p >> i & 1), NO_IRQ)

    def int_lines(self):
        """The older cameras' interrupt controller has 32 lines, and the firmware chooses which of the 119 sources is on which.
        +0 line to serve (0x3F none), +4 waiting lines, write 0 to a bit = acknowledge, +0xC enabled lines, +0x10 a byte of priority
        for each line, 0 first, +0x30 a byte for each line with the number of its source. The numbers are the same as later."""
        if self.wired is None:
            on = self.reg.get(LINES + 0xC, 0)
            at = lambda a, i: self.reg.get(LINES + a + (i & ~3), 0) >> 8 * (i & 3) & 0xFF
            self.wired = [(i, at(0x30, i), at(0x10, i)) for i in range(32) if on >> i & 1]
        return self.wired

    def now(self):
        """Time in 12 MHz counts: delivered ticks plus progress within the current one."""
        if self.live:
            part = min(1.0, self.uc.used() / self.uc.TICK)
        else:
            part = min(1.0, max(0.0, 1 - (self.next - self.blocks) / self.period))
        return int((self.ms + part) * TICKS_MS)

    def timer(self, n):
        """(count, whole periods completed) of timer n."""
        period = self.reg.get(TIMERS + 16 * n, 0) >> 8
        if self.t0[n] is None or not period:
            return 0, 0
        laps, count = divmod(self.now() - self.t0[n], period)
        return count, laps

    def line(self):
        """Panel line being drawn, 0 to 524, at an assumed 60 Hz."""
        return int(self.now() * 60 * 525 / 1000 / TICKS_MS) % 525

    @property
    def frame_lines(self):
        """In movie mode (bit 23) eight short vertical periods make one frame."""
        return ((self.reg.get(TIMING + 0x20, 0) >> 16 & 0x1FFF) + 1) * (8 if self.reg.get(TIMING, 0) >> 23 & 1 else 1)

    def frame_ticks(self):
        """Length of one sensor frame in 12 MHz ticks: (lines) x (clocks per line) at an assumed 72 MHz."""
        lines = self.frame_lines
        clocks = (self.reg.get(TIMING + 4, 0) & 0x3FFF) + 1
        t = lines * clocks // 6
        return t if t > 2 * TICKS_MS else 33 * TICKS_MS

    def wait(self, value):
        """The value of a register that cannot change before the next millisecond, but that the firmware may read over and over
        while it waits for the end of an exposure or of a picture's next lines. In live mode such a millisecond is cut short."""
        self.waits += 1
        if self.live and self.waits > 20:
            self.uc.due = 0
        return value

    def sensor_position(self):
        """Line (upper half) and clock within the line (lower half) being read out."""
        lines, clocks = self.frame_lines, (self.reg.get(TIMING + 4, 0) & 0x3FFF) + 1
        at = min(max(0, self.now() - self.frame_t0) / self.frame_ticks(), 0.99999) * lines
        return int(at) << 16 | int(at % 1 * clocks)

    def place(self, name):
        """Where something is in this camera's firmware. A place that san_port.py did not find is refused, not guessed."""
        at = self.places.get(name)
        if at is None:
            raise Unplaced(f"'{name}' is not known in the {self.model['name']}'s firmware")
        return at

    def hook(self, name, fn):
        """Call fn where the firmware has this place. A camera without it goes without; report() lists those."""
        at = self.places.get(name)
        if at is not None:
            self.uc.hook_add(UC_HOOK_CODE, fn, None, at, at)

    def chip(self, a):
        """The XZ-2's address of a register."""
        moved = self.model["moved"]
        if a >> 12 in moved:
            return moved[a >> 12] << 12 | a & 0xFFF
        return moved[a >> 16] << 16 | a & 0xFFFF if a >> 16 in moved else a

    # memory-mapped I/O
    def _read(self, uc, off, size, base):
        a, mask = self.chip(base + off), (1 << 8 * size) - 1
        if a not in self.first:
            self.first[a] = "r", self.at_pc()
        if a == INTC:
            n = self.active()
            self.answered[n] += 1
            return n
        if self.model["lines"] and a in (LINES, LINES + 4):
            if a == LINES:
                n = self.active()
                self.answered[n] += 1
                return next((i for i, m, _ in self.int_lines() if m == n), 0x3F) | self.reg.get(a, 0) & ~0x3F
            return sum(1 << i for i, n, _ in self.int_lines() if self.pending >> n & 1)
        if self.model["older i2c"] and a in (I2C + 4, I2C + 8, I2C + 0x18, I2C + 0x20):
            return self.i2c_older(a - I2C) & mask
        if a in self.fixed:
            v = self.fixed[a]
            return (v() if callable(v) else v) & mask
        if self.helper and a == HELPER + 8:                 # bit 0 byte is out, bit 1 busy
            return self.reg.get(HELPER, 0) == 0xC
        if self.helper and a == HELPER + 12:
            return self.helper.out
        if a == FILL + 0xE0:
            return 1
        if TIMERS <= a < TIMERS + 0x60 and not a & 3:
            n, field = (a - TIMERS) >> 4, a & 15
            if field == 4:
                return self.timer(n)[0]
            if field == 0:
                return self.reg.get(a, 0) & ~2 | (2 if self.timer(n)[1] > self.laps[n] else 0)
            return self.reg.get(a, 0)
        if a == COPY + 0xF0:                                # copy engine: never busy
            return 0
        if a & ~0xF00 == PINS + 0x90:                       # general-purpose pins: unconnected ones read high
            return self.pins[a >> 8 & 15] & mask
        if a == PINS + 0x594 and self.model["lines"]:       # port 5 has more than 32
            return self.pins[8] & mask
        if a == INPUTS + 0x144:
            t = self.ms * INPUT_CLOCK // 1000
            return (t % 128 << 16 | min(t, 0xFF)) & mask
        if a == I2C + 0xC and self.i2c == "read":
            at = self.i2c_at
            if not (self.i2c_chip == self.model["clock"]["chip"] and self.model["clock"].get("stays")):
                self.i2c_at = (at + 1) % 256                # some chips give the same register again and again
            return self.chips[self.i2c_chip]()[at] if self.i2c_chip in self.chips else 0
        if a == CLOCK + 4:
            return int(self.clock + self.ms / 1000) & mask
        if INPUTS <= a < INPUTS + 0x400:                    # buttons, clock and power inputs: hold still
            return self.reg.get(a, 0xFFFFFFFF if a & 0xFFF in (0x310, 0x314) else 0) & mask
        if a in self.reg:                                   # what the firmware wrote is what it reads
            at, n = self.loop
            self.loop = (at, n + 1) if a == at else (at, n - 100) if n > 100 else (a, 0)
            if n < 50000 or a != at:                        # unless it does nothing else any more
                return self.reg[a] & mask
            self.guessed[self.at_pc(), a] += 1
            return (~self.reg[a], self.reg[a])[n // 8 % 2] & mask
        if a >> 12 == 0xF0118:                              # raw development: read before changing single bits, never waited for
            return 0
        key = self.at_pc(), a                               # not understood: if the firmware seems to wait for it, try values
        n, last = self.repeat.get(key, (0, 0))
        n = n + 1 if self.ms - last < 5 else 1              # reading it once per frame is not waiting
        self.repeat[key] = n, self.ms
        if n <= 64:
            return 0
        self.guessed[key] += 1
        return (0xFFFFFFFF, 0, n, 0)[(n // 8) % 4] & mask

    def _write(self, uc, off, size, v, base):
        a = self.chip(base + off)
        if a not in self.first:
            self.first[a] = "w", self.at_pc()
        if a == self.loop[0]:                               # it is being used, not waited for
            self.loop = a, 0
        if a >> 8 == LINES >> 8 and self.model["lines"]:
            self.wired = None
            if a == LINES + 4:
                for i, n, _ in self.int_lines():
                    if not v >> i & 1:
                        self.acknowledged |= 1 << n
                        self.pending &= ~(1 << n)
        elif INTC + 4 <= a < INTC + 0x14 and size == 4:     # write 0 to a bit = acknowledge
            self.acknowledged |= (~v & 0xFFFFFFFF) << 8 * (a - INTC - 4)
            self.pending &= ~((~v & 0xFFFFFFFF) << 8 * (a - INTC - 4))
        elif self.model["older i2c"] and a >> 8 == I2C >> 8:
            self.i2c_older(a - I2C, v)
        elif TIMERS <= a < TIMERS + 0x60 and not a & 3:
            n, field = (a - TIMERS) >> 4, a & 15
            if field == 8:
                self.t0[n], self.laps[n] = (self.now(), 0) if v & 1 else (None, 0)
            elif field == 0 and v & 1:                      # bit 0: run (the older ones' way for short waits)
                self.t0[n], self.laps[n] = self.now(), 0
            elif field == 0 and not v & 2:
                self.laps[n] = self.timer(n)[1]
        elif a == 0xA0000000 and self.older_stabiliser:
            self.older_stabiliser.write(v)
        elif a == HELPER and self.helper:                   # 7 receive, 0xC send what is in +4, 4 rest
            if v == 0xC:
                self.helper.byte(self.reg.get(HELPER + 4, 0) & 0xFF)
        elif a == CODEC + 4 and v == 1:                     # start: mode bit 3 set = decode
            self._jpeg() if self.reg.get(CODEC, 0) & 8 else self._encode()
        elif a == COPY + 0x4000 and v & 1 and self.model["chip"] == "EV7":          # a second copy engine: blocks of words, and a rest
            src, dst, size, last = (self.reg.get(COPY + 0x4000 + i, 0) for i in (8, 0xC, 0x10, 0x14))
            n, src, dst = ((size >> 16) * ((size & 0xFFFF) + 1) + last + 1) * 4, src * 4 % RAM, dst * 4 % RAM
            if max(src, dst) + n <= RAM:
                ctypes.memmove(self.host + dst, self.host + src, n)
                self.copies += 1
            self.pending |= 1 << 32
        elif a == COPY + 4 and v == 1 and self.reg.get(COPY) in (0xE, 0xF):
            src, dst = (self.reg.get(COPY + i, 0) * 4 % RAM for i in (0x10, 0x14))
            n = self.reg.get(COPY + 0xE0, 0) * 4
            if max(src, dst) + n <= RAM:
                ctypes.memmove(self.host + dst, self.host + src, n)
                self.copies += 1
            self.pending |= 1 << COPY_IRQ
        elif a & ~0x3FF == PALETTES:                # 256 colours: alpha, Y, signed Cb, signed Cr; +8 of the display picks the overlay
            for i, shift in enumerate(PALETTE_OF):
                if self.reg.get(DISPLAY + 8, 0) >> shift & 0xF or self.model["older display"]:
                    struct.pack_into("<I", self.colours[i], a & 0x3FC, v)
        elif a in (ENGINE + 0xE0, RESIZER + 0xE0) and self.model.get("older images"):
            v &= self.reg.get(a, 0)
        elif self.model.get("older images") and (v & 0xFFFF and a in (RESIZER + 0xD0, RESIZER + 0xD4, RESIZER + 0xD8)
                                                 or a == ENGINE + 0x60 and v
                                                 or a == JPEG + 0x10 and v and self.reg.get(JPEG + 0x14)):
            self.jobs.append((self.ms + 1, self.older_scale))       # started, or the decoder told to do the next lines
        elif a == ENGINE + 0x18:                    # writing 0 to a bit clears it
            self.done[ENGINE] &= v
        elif a == RESIZER + 0x28:
            self.done[RESIZER] &= v
        elif ENGINE <= a < ENGINE + 0x10 and v:
            self.reg[a] = v
            self.ev7_channels()
            self.jobs.append((self.ms + 2, ENGINE))
        elif a == ENGINE + 0x20 and v or a == JPEG + 0x10 and v and self.reg.get(JPEG + 0x14):
            # software trigger, or the decoder told to go on: the resizer takes the next band of lines
            if self.live:                                   # hundreds of bands per picture: do not wait for the next millisecond
                self.jobs += [(self.ms, ENGINE), (self.ms, RESIZER)]
                self.soon = True
                self.uc.switch(True)
            else:
                self.jobs += [(self.ms + 1, ENGINE), (self.ms + 1, RESIZER)]
        elif RESIZER <= a < RESIZER + 0x10 and v:
            self.reg[a] = v
            self.ev7_channels()
            self.band()
            self.done[RESIZER] = 0
            self.jobs.append((self.ms + 2, RESIZER))
        elif a == I2C + 4 and v & 0x20:             # start: the byte waiting in +0xC is the address
            self.i2c_chip, self.i2c = self.reg.get(I2C + 0xC, 0) & 0xFE, "register" if v & 0x40 else "read"
        elif a == I2C + 4 and v & 0xF0 in (0x80, 0xC0):
            self.i2c = "idle"
        elif a == I2C + 0xC and self.i2c == "register":
            self.i2c, self.i2c_at = "write", v & 0xFF
        elif a == I2C + 0xC and self.i2c == "write":
            self.chip_write(self.i2c_chip, self.i2c_at, v & 0xFF)
            self.i2c_at = (self.i2c_at + 1) % 256
        elif a == CLOCK + 0xC and v & 3 == 3:       # set the clock to the value in +0
            self.clock = self.reg.get(CLOCK, 0) - self.ms / 1000
        elif a == INPUTS + 0x140:                   # clock block: low byte starts a counter, next byte stops it
            run = self.reg.get(INPUTS + 0x324, 0)
            self.reg[INPUTS + 0x324] = (run | (v & 0xFF) << 16) & ~((v >> 8 & 0xFF) << 16)
        elif a == INPUTS + 0x1C0:                   # rear-dial counter: bit 0 = take a reading, then recentre
            v = v & 0xFF00FFFE | (0x7F + self.dial & 0xFF) << 16
            self.dial = 0
        elif a == INPUTS + 0x400 and v == 0x10 and self.model.get("sleep"):
            self.fall_asleep()
        elif a == INPUTS + 0x400 and v == 0x10 and self.model["lines"]:       # the power controller of the older cameras: off
            self.dead, self.off = True, self.off or self.ms
            self._halt("off")
        elif INPUTS + 0x300 <= a <= INPUTS + 0x30C:         # event latches: writing a 1 clears the bit
            v = self.reg.get(a, 0) & ~v
        elif a == FILL + 0x70 and v == 0 and self.reg.get(a) == 1:
            dim = self.reg.get(FILL + 0x78, 0)
            n = 4 * ((dim >> 16) + 1) * ((dim & 0xFFFF) + 1)
            dst, pat = self.reg.get(FILL + 0x74, 0) * 4 % RAM, self.reg.get(FILL + 0x80, 0)
            self.fills.append((dst, n, pat))
            if dst + n <= RAM:
                ctypes.memmove(self.host + dst, struct.pack("<I", pat) * (n // 4), n)
        self.reg[a] = v

    def i2c_older(self, a, v=None):
        """The older cameras' I2C block, laid out like the one in NEC's V850: +4 data, +8 control (1 stop, 2 start, 4 acknowledge,
        0x20 take the next byte), +0x18 status (4: the other side acknowledged), +0x20 flags. Interrupt after every byte and stop."""
        if v is None:
            return {4: self.i2c_byte, 8: self.reg.get(I2C + 8, 0) & ~0x23, 0x18: 4, 0x20: self.reg.get(I2C + 0x20, 0) & ~0x80}[a]
        if a == 8 and v & 1:
            self.i2c = "idle"
        elif a == 8 and v & 2:
            self.i2c = "address"
        if a == 8 and v & 0x20 and self.i2c == "read":
            self.i2c_byte = self.chips[self.i2c_chip]()[self.i2c_at] if self.i2c_chip in self.chips else 0
            self.i2c_at = (self.i2c_at + (not self.model["clock"].get("stays"))) % 256
        elif a == 4 and self.i2c == "address":
            self.i2c_chip, self.i2c = v & 0xFE, "read" if v & 1 else "register"
            self.i2c_met[self.i2c_chip] += 1
        elif a == 4 and self.i2c == "register":
            self.i2c, self.i2c_at = "write", v & 0xFF
        elif a == 4 and self.i2c == "write":
            self.chip_write(self.i2c_chip, self.i2c_at, v & 0xFF)
            self.i2c_at = (self.i2c_at + 1) % 256
        if a == 4 or a == 8 and v & 0x20:
            self.pending |= 1 << I2C_IRQ

    def ev7_channels(self):
        """EV7 has no registers that say which channels may interrupt. The start bits name the channels just as well."""
        if self.model["chip"] == "EV7":
            starts = [self.reg.get(ENGINE + 4 * i, 0) >> 16 * j & 0xFFFF for i in range(4) for j in (0, 1)]    # 1 now, 4 every frame, 0x20 after another channel
            self.reg[ENGINE + 0x10] = sum(bool(on) << 4 * n for n, on in enumerate(starts))
            self.reg[RESIZER + 0x20] = sum(bool(self.reg.get(RESIZER + 4 * i, 0)) << 4 * i for i in range(4))

    def finish(self, block):
        """The image processor or resizer has completed what it was started on."""
        if block == ENGINE:
            self._scale()
            mask = self.reg.get(ENGINE + 0x10, 0)
            self.done[ENGINE] |= mask | (mask & 0x1100) << 1 or 0x11113311       # no interrupt enabled: the firmware polls instead
            irq = ENGINE_IRQ
        else:
            mask, irq = self.reg.get(RESIZER + 0x20, 0), RESIZER_IRQ
            self.done[RESIZER] = 0x333                  # per channel: finished reading, finished writing
        if mask:
            self.pending |= 1 << irq

    def _scale(self):
        """The resizer reading a finished picture and the image processor writing it out at another size.
        The hardware works in bands and columns; here the whole picture is written on the first one."""
        mask = self.reg.get(ENGINE + 0x10, 0)
        for k in range(4):
            if self.reg.get(RESIZER + 0x20, 0) >> 4 * k & 1:
                src = self.reg.get(RESIZER + 0x140 + 0x200 * (k + 1), 0) * 4 % RAM
                pic = self.near(src)
                if self.cut_out(RESIZER + 0x200 * (k + 1), src, pic):
                    return
                if pic:
                    break
        else:
            return
        for n in range(8):
            if mask >> 4 * n & 1:
                b = ENGINE + 0x100 * (n + 1)
                dst, h, pitch = self.reg.get(b + 0x80, 0) * 4 % RAM, self.reg.get(b + 0x10, 0) & 0x1FFF, self.reg.get(b + 0x14, 0) * 4
                if not dst or not h or not pitch or dst + h * pitch > RAM + pitch:
                    continue
                later = self.reg.get(RESIZER + 0x200 * (k + 1) + 0x50, 0) > 0x100       # starts in the middle of the lines
                if later or any(0 <= dst - to < pitch for to in pic["to"]):             # a later column of the same picture
                    continue
                pic["to"].append(dst)
                size = min(pitch // 2, round(h * pic["size"][0] / pic["size"][1] / 16) * 16), h
                full = self.reg.get(SCALER + 8, 0)
                if pic["size"] == (640, 480) and full >> 16 == h and (full & 0xFFFF) * 2 == pitch:
                    size = pitch // 2, h                    # drawings for a 4:3 screen, stretched to the 720 columns it is fed with
                if size[0] < 16:                            # not a picture
                    continue
                out = resize_ycbycr(pic["pixels"], pic["size"], size)
                for y in range(h):
                    ctypes.memmove(self.host + dst + y * pitch, out[y * size[0] * 2:(y + 1) * size[0] * 2], size[0] * 2)
                self.picture(dst, size, out)

    def cut_out(self, R, src, pic):
        """Playback zoom and the previews of Trim and Aspect: a piece of a picture in RAM, enlarged or reduced by the scaler's two
        factors (0x2000 = 1). It can halve the columns while reading, and reduce once more from the first size to the third."""
        reg = self.reg.get
        fx, fy = (reg(SCALER + i, 0) / 0x2000 for i in (0x100, 0x104))
        at = min((a for a, p in self.pictures.items() if a <= src < a + p["size"][0] * p["size"][1] * 2
                  and p["size"][0] * 2 == reg(R + 0x14, 0) * 4), default=None)              # the lowest: right tiles are listed too
        if at is None or not (0.05 < fx < 8 and 0.05 < fy < 8):
            return False
        (w, h), pitch, mask = self.pictures[at]["size"], reg(R + 0x14, 0) * 4, reg(ENGINE + 0x10, 0)
        halved, wide = 2 if reg(R + 0xC, 0) & 0x700000 else 1, reg(SCALER + 8, 0) & 0xFFFF
        if halved == 2:
            last = reg(SCALER + 0x1F0, 0)
            if reg(SCALER + 0xF8, 0) >> 9 & 1 and last & 0xFFFF and last >> 16:
                fx, fy, wide = fx * wide / (last & 0xFFFF), fy * (reg(SCALER + 8, 0) >> 16) / (last >> 16), last & 0xFFFF
            if src - at < 16 * pitch and (src - at) % pitch < 32 and reg(R, 0) * 2 > w - 32:        # the whole picture, see _scale
                return False
            fx *= 2
        for n in range(8):
            b = ENGINE + 0x100 * (n + 1)
            dst, oh, step = reg(b + 0x80, 0) * 4 % RAM, reg(b + 0x10, 0) & 0x1FFF, reg(b + 0x14, 0) * 4
            if mask >> 4 * n & 1 and dst and oh > 15 and step > 31 and dst + oh * step <= RAM and pitch == w * 2 and (oh * fy < h * 0.9 or halved == 2):
                import numpy as np
                from xz2_image import resize
                y, x = divmod(src - at, pitch)
                x = x // 4 * 2 + max(0, reg(R + 0x50, 0) - 1) * halved
                ow = min(step // 2, wide) // 2 * 2
                box = min(x, w - ow * fx), min(y, h - oh * fy)
                if min(box) < -2 or at + h * pitch > RAM:
                    return False
                box = max(0, box[0]), max(0, box[1])
                x0, y0 = int(box[0]) // 2 * 2, int(box[1])
                data = np.frombuffer(self.ram, np.uint8)[at:at + h * pitch].reshape(h, pitch)[y0:y0 + int(oh * fy) + 2, x0 * 2:(x0 + int(ow * fx) + 4) * 2].copy()
                out = resize(data, ow, oh, (box[0] - x0, box[1] - y0, box[0] - x0 + ow * fx, box[1] - y0 + oh * fy))
                np.lib.stride_tricks.as_strided(np.frombuffer(self.ram, np.uint8)[dst:], (oh, ow * 2), (step, 1))[:] = out
                self.scaled.append((self.ms, hex(dst), (ow, oh)))
                return True
        return False

    def older_scale(self):
        """The same in the older layout: +0xD0.. start the channels, each with its addresses at 0x200 of the resizer and 0x100 of
        the image processor, and the done bits are read at +0xE0."""
        for a, bits in ((RESIZER, 0x333), (ENGINE, 0x11333)):
            self.reg[a + 0xE0] = self.reg.get(a + 0xE0, 0) | bits
        for k in range(3):
            pic = self.reg.get(RESIZER + 0xD0 + 4 * k, 0) & 0xFFFF and self.near(self.reg.get(RESIZER + 0x200 * k + 8, 0) * 4 % RAM)
            for n in range(8) if pic else ():
                if self.reg.get(ENGINE + 0xD0 + n // 2 * 4, 0) >> n % 2 * 16 & 0xFFFF:
                    b = ENGINE + 0x100 * n
                    dst, h, pitch = self.reg.get(b + 0x78, 0) * 4 % RAM, self.reg.get(b + 0x6C, 0), self.reg.get(b + 0x74, 0) * 4
                    if dst and h and pitch and dst + h * pitch <= RAM and dst not in pic["to"]:
                        pic["to"].append(dst)
                        self.picture(dst, (pitch // 2, h), resize_ycbycr(pic["pixels"], pic["size"], (pitch // 2, h)))
                        ctypes.memmove(self.host + dst, self.pictures[dst]["pixels"], h * pitch)

    def near(self, src):
        """The known picture at an address; filters start reading a few lines early."""
        at = min(self.pictures, key=lambda at: abs(src - at), default=None)
        return None if at is None or abs(src - at) > 16 * self.pictures[at]["size"][0] else self.pictures[at]

    def picture(self, at, size, pixels):
        """Remember a whole picture in RAM, so that the resizer can read it."""
        self.pictures[at] = {"size": size, "pixels": pixels, "to": []}
        self.scaled.append((self.ms, hex(at), size))

    def band(self):
        """The resizer is told to start: override to follow what it does with a photo being developed."""

    def background(self, work, then, workers=WORKERS):
        """Picture work that takes this PC longer than the camera. In live mode the camera goes on meanwhile."""
        if self.live:
            self.working.append((workers.submit(work), then))
        else:
            then(work())

    def movie_thumbnail(self):
        pass

    def lines(self, at, w, h, pitch):
        return b"".join(ctypes.string_at(self.host + at + y * pitch, w) for y in range(h)) if w != pitch else ctypes.string_at(self.host + at, w * h)

    def _encode(self):
        """Hardware JPEG encoder: Y Cb Y Cr pixels in, a complete file out, its length in three byte registers."""
        src, dst = (self.reg.get(JPEG + 4 * i, 0) * 4 % RAM for i in (0, 1))
        w, h, pitch = (self.reg.get(JPEG + i, 0) for i in (0x20, 0x24, 0x40))
        tables = [[b for i in range(16) for b in struct.pack("<I", self.reg.get(CODEC + t + 4 * i, 0))] for t in (0x100, 0x140)]
        note = {"ms": self.ms, "src": hex(src), "dst": hex(dst), "size": f"{w}x{h}", "bytes": 0}
        self.encoded.append(note)

        def work():
            try:
                return from_ycbycr(raw, w, h, tables)
            except Exception as e:
                note["why"] = str(e)
                return b""

        def then(data):
            ctypes.memmove(self.host + dst, data, len(data))
            note["bytes"] = len(data)
            if h > 8 and data:                              # 8-line strips are only size estimates
                self.on_encoded(data, w, h)
            for i, shift in enumerate((16, 8, 0)):
                self.reg[CODEC + 0x2C + 4 * i] = len(data) >> shift & 0xFF
            self.reg[JPEG + 0xA0], self.reg[JPEG + 0xB0] = 1, 0
            self.pending |= 1 << self.jpeg_irq

        raw = self.lines(src, w * 2, h, pitch * 4)
        if (w, h) == (160, 120):
            raw = self.movie_thumbnail() or raw
        self.reg[JPEG + 0xA0], self.reg[JPEG + 0xB0] = 0, 1  # busy
        self.pending &= ~(1 << self.jpeg_irq)
        if h > 8:
            self.background(work, then)
        else:
            then(work())

    def on_encoded(self, data, w, h):
        self.photos.append((w, h, data))

    def _jpeg(self):
        """Hardware JPEG decoder: read the file from RAM, write Y Cb Y Cr pixels, raise the interrupt."""
        dst, src = (self.reg.get(JPEG + 4 * i, 0) * 4 % RAM for i in (0, 1))
        w, h, pitch = (self.reg.get(JPEG + i, 0) for i in (0x20, 0x24, 0x40))
        note = {"ms": self.ms, "src": hex(src), "dst": hex(dst), "size": f"{w}x{h}", "ok": False}
        self.developed = None                               # the resizer works for playback from here on
        self.jpegs.append(note)
        data = ctypes.string_at(self.host + src, min(RAM - src, 6 << 20))

        def work():
            try:
                return to_ycbycr(data, w, h)
            except Exception as e:
                note["why"] = str(e)

        def then(line):
            if line:
                self.on_jpeg(data[:data.find(b"\xff\xd9") + 2])
                self.picture(dst, (w, h), line)
                self.decoded = self.ms
                # If the resizer is set to read there, only a few lines are in memory at a time, in a ring; the rest would overwrite other things
                ring = self.reg.get(RESIZER + 0x540, 0) == self.reg.get(JPEG, 0) or self.model.get("older images") and self.reg.get(JPEG + 0x14)
                if not ring and dst + h * pitch * 4 <= RAM:
                    for y in range(h):
                        ctypes.memmove(self.host + dst + y * pitch * 4, line[y * w * 2:(y + 1) * w * 2], w * 2)
                note["ok"] = True
            self.reg[JPEG + 0xB0] = 0
            self.pending |= 1 << self.jpeg_irq

        self.reg[JPEG + 0xB0] = 1
        self.pending &= ~(1 << self.jpeg_irq)
        self.background(work, then)

    def fall_asleep(self):
        """Override to keep what outlives the main power."""

    def every_ms(self):
        """Override to model hardware that runs on its own clock."""

    def on_jpeg(self, data):
        """Override to keep the pictures the firmware decodes."""

    # hooks
    def _halt(self, why):
        self.why = why
        self.uc.emu_stop()

    def _block(self, uc, a, size, _):
        self.blocks += 1
        self.seen.setdefault(a, self.blocks)
        if self.blocks >= self.next:
            self.next = self.blocks + self.period
            self._halt("tick")

    def _wfi(self, *_):
        self.idle += 1
        self._halt("wfi")

    def _exception(self, uc, n, _):
        self._halt(("exception", n))

    def _unmapped(self, uc, kind, a, size, v, _):
        self.bad = (a, uc.reg_read(A.UC_ARM_REG_PC))
        return False

    def _cre(self, *_):
        entry, pri, stack = struct.unpack("<8xIHxxI", self.uc.mem_read(self.r(1), 20))
        self.tasks[self.r(0)] = {"entry": entry, "priority": pri, "stack": stack, "created_from": self.lr()}

    def _sta(self, *_):
        self.started.append({"task": self.r(0), "from": self.lr(), "at_block": self.blocks})

    def _enter(self, mode, vector, ret):
        c = self.uc.reg_read(A.UC_ARM_REG_CPSR)
        self.uc.reg_write(A.UC_ARM_REG_CPSR, (c & ~0x3F) | 0x80 | mode)
        self.uc.reg_write(A.UC_ARM_REG_SPSR, c)
        self.uc.reg_write(A.UC_ARM_REG_LR, ret)
        if self.model["vectors"]:                           # the older ones: the ROM's vectors jump through a table in RAM
            return self.word(self.model["vectors"] + {0x08: 4, 0x18: 0x14}[vector])
        return vector

    def finish_jobs(self):
        for j in [j for j in self.jobs if j[0] <= self.ms]:
            self.jobs.remove(j)
            j[1]() if callable(j[1]) else self.finish(j[1])

    def interrupt(self, pc):
        n = self.active()
        if self.why == "wfi" and n != NO_IRQ and self.places.get("after idle"):
            # this idle loop sleeps with interrupts off; the state from before is in r5, and it lets them in again just after
            cpsr = self.uc.reg_read(A.UC_ARM_REG_CPSR)
            self.uc.reg_write(A.UC_ARM_REG_CPSR, cpsr & ~0xC0 | self.r(5) & 0xC0)
            pc = self.places["after idle"]
        if n == NO_IRQ or self.uc.reg_read(A.UC_ARM_REG_CPSR) & 0x80:
            return pc
        self.irqs[n] += 1
        return self._enter(0x12, 0x18, pc + 4)

    def run(self, seconds, max_blocks=0, until_ms=float("inf")):
        if self.dead:                                       # switched off: time passes, nothing happens
            self.ms = int(until_ms) if until_ms < 1 << 40 else self.ms + int(seconds * 1000)
            return
        t, uc, pc = time.time(), self.uc, self.pc
        while time.time() - t < seconds and self.ms < until_ms and not (max_blocks and self.blocks >= max_blocks):
            self.why = None
            try:
                uc.emu_start(pc, 0xFFFFFFF0)
            except UcError as e:
                pc = uc.reg_read(A.UC_ARM_REG_PC)
                op = self.word(pc) if any(a <= pc < a + RAM for a in (0, *self.model["windows"])) else 0
                if op & 0xFFFF0FFF == 0xEE100F50:           # TCM size register: 4 KB + 4 KB assumed
                    uc.reg_write(A.UC_ARM_REG_R0 + (op >> 12 & 15), 3 << 18 | 3 << 6)
                    pc += 4
                    continue
                if op & 0xFFFF0FFF == 0xEE090F11:           # TCM placement: already mapped above
                    pc += 4
                    continue
                if pc in range(0xE0000000, 0xF0000000):     # the older ones end in code of the power controller, not in the update file
                    self.dead, self.off = True, self.ms
                    return
                self.stop_reason = f"{e} at 0x{pc:08X}" + (f", address 0x{self.bad[0]:08X}" if self.bad else "")
                break
            pc = uc.reg_read(A.UC_ARM_REG_PC)
            if self.dead:
                return
            if self.why == ("exception", 2):
                self.swi += 1
                pc = self._enter(0x13, 0x08, pc)
            elif self.why in ("tick", "wfi", "flash") or self.live and self.why is None:
                if self.why == "wfi":
                    pc = self.idle_at
                    if self.active() != NO_IRQ and self.restless < 100:      # no sleep while an interrupt is waiting
                        self.restless += 1
                        pc = self.interrupt(pc)
                        continue
                self.restless = 0                           # (after 100 in one millisecond it is one that nobody clears)
                if self.soon:                               # not the end of the millisecond, only an interrupt
                    self.soon = False
                    self.finish_jobs()
                    pc = self.interrupt(pc)
                    continue
                if self.live:
                    uc.new_tick()
                self.pending |= 1 << TICK_IRQ
                self.ms += 1
                self.waits = 0
                while self.working and self.working[0][0].done():
                    work, then = self.working.pop(0)
                    then(work.result())
                for n in range(1, 6):
                    if self.timer(n)[1] > self.laps[n]:
                        self.pending |= 1 << TICK_IRQ + n
                if self.ms * 60 // 1000 != (self.ms - 1) * 60 // 1000:      # panel refresh, 60 Hz assumed
                    self.pending |= 1 << VSYNC_IRQ
                    for n in FIELD_IRQS:
                        self.pending |= 1 << n
                self.next = self.blocks + self.period
                if self.ms * INPUT_CLOCK // 128000 != (self.ms - 1) * INPUT_CLOCK // 128000:
                    self.reg[INPUTS + 0x304] = self.reg.get(INPUTS + 0x304, 0) | 1      # input clock wrapped
                self.finish_jobs()
                self.every_ms()
                pc = self.interrupt(pc)
            else:
                self.stop_reason = f"stopped at 0x{pc:08X}: {self.why}"
                break
        self.pc = pc

    def report(self):
        blocks = collections.Counter(a >> 16 for a in self.first)
        on = self.enabled()
        handlers = {i: {"handler": hex(h), "enabled": bool(on >> i & 1)}
                    for i in range(128) if (h := self.places["interrupt table"] and self.word(self.places["interrupt table"] + 8 * i))}
        return {
            "stop": self.stop_reason, "blocks_run": self.blocks, "distinct_blocks": len(self.seen),
            "timer_interrupts": self.irqs[TICK_IRQ], "times_idle": self.idle,
            "tasks_created": len(self.tasks), "tasks_started": [s["task"] for s in self.started],
            "tasks": {k: {**v, "entry": hex(v["entry"]), "created_from": hex(v["created_from"])}
                      for k, v in sorted(self.tasks.items())},
            "irq_handlers": handlers,
            "fills": [{"ram": hex(0x60000000 + d), "bytes": n, "pattern": hex(p)} for d, n, p in self.fills],
            "mmio_registers": len(self.first),
            "mmio_blocks": {f"0x{k:04X}0000": n for k, n in sorted(blocks.items())},
            "guessed_polls": [{"pc": hex(p), "register": hex(a), "times": n}
                              for (p, a), n in self.guessed.most_common(40)],
        }


def blank_flash(model, records):
    """{partition: contents} of a new camera."""
    parts = {p: bytearray(b"\xff") * (n * 512) for p, n in Camera.SECTORS.items()}
    part, sectors = model["internal"]                       # a chip of its own in some cameras
    parts.setdefault(part, bytearray(b"\xff") * (sectors * 512))
    for (part, at), data in zip(model["resources"], records):
        parts[part][at * 512:at * 512 + len(data)] = data
    parts[0x68][0x1F800:0x1F808] = struct.pack("<4sI", b"NAND", 1)
    for p in model.get("zeros", ()):                        # not erased but zero, or it waits for its maker's computer
        parts[p][:] = bytes(len(parts[p]))
    for part, at, data in model.get("made", ()):
        parts[part][at:at + len(data)] = data
    return parts


class FlashJob:
    """One flash call that takes the chip's time. Pieces of work in the firmware's order (0x1CB5C): blocks that are written in part are read,
    erased and written whole; of the others all are erased first, then written page by page. A partition kept in copies is written to
    a block that is not in use, whose last page makes it the valid one (0x456C0): it changes at the very end."""
    PAGE, BLOCK = 2048, 131072

    def __init__(self, chip, begin, data, lo, new, copies, size):
        self.data, self.lo, self.new, self.at, self.steps, self.done = data, lo, new, begin, [], 0
        page, block = self.PAGE, self.BLOCK
        if new is None:
            self.add(chip["read"] * ((lo + size + page - 1) // page - lo // page))
            return
        if copies:
            self.add(chip["erase"] + 64 * chip["program"] + chip["read"] * 64, "all")
            return
        first, last = lo // block, (lo + size - 1) // block
        whole = [b for b in range(first, last + 1) if lo <= b * block and (b + 1) * block <= lo + size]
        edges = [b for b in range(first, last + 1) if b not in whole]
        for b in [b for b in edges if b < (whole or [last + 1])[0]]:
            self.rewrite(chip, b)
        for b in whole:
            self.add(chip["erase"], "erase", b * block, block)
        for b in whole:
            self.pages(chip, b)
        for b in [b for b in edges if whole and b > whole[-1]]:
            self.rewrite(chip, b)

    def add(self, ms, *what):
        self.at += ms
        self.steps.append((self.at, ms, *what))

    def pages(self, chip, b, kept=None):
        for p in range(b * self.BLOCK, (b + 1) * self.BLOCK, self.PAGE):
            self.add(chip["program"], "program", p, kept)

    def rewrite(self, chip, b):
        at = b * self.BLOCK
        kept = bytearray(self.data[at:at + self.BLOCK])
        a, z = max(at, self.lo), min(at + len(kept), self.lo + len(self.new))
        kept[a - at:z - at] = self.new[a - self.lo:z - self.lo]
        self.add(64 * chip["read"])
        self.add(chip["erase"], "erase", at, self.BLOCK)
        self.pages(chip, b, (at, kept))

    def page(self, p, kept):
        return bytes(kept[1][p - kept[0]:p - kept[0] + self.PAGE]) if kept else bytes(self.new[p - self.lo:p - self.lo + self.PAGE])

    def go_on(self, ms):
        """Do what the chip has finished by now. True when all is done."""
        while self.done < len(self.steps) and self.steps[self.done][0] <= ms:
            _, _, *what = self.steps[self.done]
            self.done += 1
            if what[:1] == ["erase"]:
                n = len(self.data[what[1]:what[1] + what[2]])
                self.data[what[1]:what[1] + n] = b"\xff" * n
            elif what[:1] == ["program"]:
                data = self.page(what[1], what[2])
                self.data[what[1]:what[1] + len(data)] = data
            elif what:
                self.data[self.lo:self.lo + len(self.new)] = self.new
        return self.done == len(self.steps)

    def cut(self, ms):
        """The power goes. Bits that were being cleared are partly still 1, bits that were being erased partly still 0. Which ones is
        up to chance on a real chip; here it is the same every time. Says what was going on."""
        if self.go_on(ms):
            return None
        _, _, *what = self.steps[self.done]
        noise = lambda at, n: random.Random(at).randbytes(n)
        mix = lambda a, b: (int.from_bytes(a, "little") | int.from_bytes(b, "little")).to_bytes(len(a), "little")
        if what[:1] == ["erase"]:
            old = bytes(self.data[what[1]:what[1] + what[2]])
            self.data[what[1]:what[1] + len(old)] = mix(old, noise(what[1], len(old)))
            return "erasing"
        if what[:1] == ["program"]:
            data = self.page(what[1], what[2])
            self.data[what[1]:what[1] + len(data)] = mix(data, noise(what[1], len(data)))
            return "writing"
        return "writing a copy" if what else "reading"


class Camera(XZ2):
    """XZ2 plus flash. Partition codes are the firmware's; sizes other than 0x67's 0x1C0 are assumed."""
    SECTORS = {0x64: 0x6000, 0x65: 0x100, 0x66: 0x8000, 0x67: 0x200, 0x68: 0x100, 0x69: 0x40000,
               0x6A: 0x100, 0x6B: 0x100, 0x6C: 0x100, 0x6D: 0x100}

    def __init__(self, image, nd1, nd2, parts=None, start_mode=None, chip_speed=False, **kw):
        super().__init__(image, **kw)
        if parts is None:
            parts = blank_flash(self.model, (nd1, nd2))
        self.parts, self.flash_log, self.start_mode = parts, [], start_mode
        self.READ, self.WRITE, self.SIZE, self.IOCTL = (self.places.get("flash " + n) for n in ("read", "write", "size", "query"))
        self.ROOM = self.places.get("flash room")
        self.flash_chip = chip_speed and self.model.get("flash chip") or None      # None: flash takes no time
        self.flash_jobs, self.chip_free = {}, 0.0        # calls going on, by the stack pointer of their task
        self.cut, self.cut_at = [], None                    # cut_at(partition, sector, count): how far into this write the power goes, 0 to 1, or None
        for part, count, at in self.model["preloaded"]:
            self.uc.mem_write(at, bytes(parts[part][:count * 512]))
        for name in ("read", "write", "size", "room", "query", *map(str, range(1, 9))):      # open, close, sync...
            self.hook("flash " + name, self._flash)
        if start_mode is not None:
            self.uc.hook_add(UC_HOOK_CODE, self._start, None, *[self.place("first message")] * 2)

    def _start(self, uc, a, size, _):
        if self.start_mode is not None:                     # first message to the main task only
            uc.mem_write(self.r(0) + 2, bytes((1, self.start_mode)))
            self.start_mode = None

    def _flash(self, uc, at, size, _):
        dev, part, start, count = (self.r(i) for i in range(4))
        if self.model["flash"] == "devices":                # every partition is a device: shift the arguments
            if dev not in range(0x63, 0x6E):
                return
            dev, part, start, buf, count = 0x62, dev, part, start, count
        elif dev not in (0x62, 0x63):
            return
        else:
            buf = self.word(uc.reg_read(A.UC_ARM_REG_SP))
        ok = 1
        if self.flash_chip and at in (self.READ, self.WRITE) and not self._chip_works(uc, at, part, start, count, buf):
            return                                          # not finished: the same call again in the next millisecond
        if at in (self.READ, self.WRITE):
            data = self.parts.get(part)
            lo, hi = start * 512, (start + count) * 512
            ok = int(data is not None and hi <= len(data))
            if ok and at == self.READ:
                uc.mem_write(buf, bytes(data[lo:hi]))
            elif ok and not self.flash_chip:
                data[lo:hi] = uc.mem_read(buf, hi - lo)
            self.flash_log.append({"ms": self.ms, "op": "read" if at == self.READ else "write", "ok": bool(ok),
                                   "partition": hex(part), "sector": hex(start), "count": count})
        elif at in (self.SIZE, self.ROOM):
            uc.mem_write(start, struct.pack("<I", self.SECTORS.get(part, 0)))
        elif at == self.IOCTL and start == 0x2000:         # blocks, pages in a block, sectors in a page, bytes in a sector
            uc.mem_write(buf, struct.pack("<4I", self.SECTORS.get(part, 0) // 256, 64, 4, 512))
        elif at == self.IOCTL and part in (0x2001, 0x2003):  # sectors in a block; address of the preloaded copy
            uc.mem_write(start, struct.pack("<I", (256 if self.ROOM else 512) if part == 0x2001 else self.model["preloaded"][0][2]))
        uc.reg_write(A.UC_ARM_REG_R0, ok)
        uc.reg_write(A.UC_ARM_REG_PC, self.lr())


    def _chip_works(self, uc, at, part, start, count, buf):
        """True when a call is finished. The firmware waits for the chip in a loop, so the task keeps the processor; interrupts and tasks
        of higher priority go on. Less than a millisecond is carried over to the next call."""
        key, call = uc.reg_read(A.UC_ARM_REG_SP), (at, part, start, count)
        if self.flash_jobs.get(key, (None,))[0] != call:
            data, lo = self.parts.get(part), start * 512
            if data is None or lo + count * 512 > len(data) or not count:
                return True
            new = None if at == self.READ else bytes(uc.mem_read(buf, count * 512))
            job = FlashJob(self.flash_chip, max(self.ms, self.chip_free), data, lo, new, part in self.flash_chip["copies"], count * 512)
            self.chip_free = job.at
            self.flash_jobs[key] = call, job
            share = self.cut_at(part, start, count) if new is not None and self.cut_at else None
            if share is not None:
                return self.cut_power(self.ms + (job.at - self.ms) * share)
        job = self.flash_jobs[key][1]
        if job.at < self.ms + 1:                            # ends within this millisecond
            job.go_on(job.at)
            del self.flash_jobs[key]
            return True
        job.go_on(self.ms)
        uc.reg_write(A.UC_ARM_REG_PC, at)
        self._halt("flash")
        return False

    def cut_power(self, ms=None):
        """The battery is gone, now or at a moment within the flash call that has just begun. What the chip was doing stays half done."""
        self.cut = [(hex(call[1]), hex(call[2]), what) for call, job in self.flash_jobs.values() if (what := job.cut(self.ms if ms is None else ms))]
        self.flash_jobs, self.dead, self.off = {}, True, self.off or self.ms
        self.uc.emu_stop()
        return False


LOCKED = -14                                                # answer of the card calls: write-protected


class Store:
    """A block device at the firmware's lowest read/write calls: r0 sector, r1 count, r2 buffer. 1 = success.
    With "device first": r0 device, r1 sector, r2 buffer, r3 count, and the size comes with the disk's imagined shape."""
    def __init__(self, m, name, data, sectors):
        self.m, self.name, self.data, self.sectors, self.log = m, name, data, sectors, []
        self.first = m.model.get("device first", False)

    def insert(self, disk):
        """Another card, or None for an empty slot."""
        self.data, self.sectors = disk, len(disk) // 512 if disk is not None else 0

    def _span(self):
        lo, n = (self.m.r(1), self.m.r(3)) if self.first else (self.m.r(0), self.m.r(1))
        self.log.append((self.m.ms, lo, n))
        return slice(lo * 512, (lo + n) * 512) if lo + n <= self.sectors else None

    def read(self):
        span = self._span()
        if span:
            self.m.uc.mem_write(self.m.r(2), bytes(self.data[span]))
        return 1 if span else -10

    def write(self):
        if getattr(self.data, "locked", False):
            return LOCKED
        span = self._span()
        if span:
            self.data[span] = bytes(self.m.uc.mem_read(self.m.r(2), span.stop - span.start))
        return 1 if span else -10

    def fill(self):
        """One sector's worth of data, repeated."""
        if getattr(self.data, "locked", False):
            return LOCKED
        span = self._span()
        if span:
            self.data[span] = bytes(self.m.uc.mem_read(self.m.r(2), 512)) * ((span.stop - span.start) // 512)
        return 1 if span else -10

    def shape(self):
        """Cylinders, heads, sectors, all sectors, bytes in one."""
        return struct.pack("<6I", self.sectors // (16 * 63), 16, 63, self.sectors, 512, 0)

    def size(self):
        self.m.uc.mem_write(self.m.r(int(self.first)), self.shape() if self.first else struct.pack("<I", self.sectors))
        return 1

    def query(self):
        op, at = (self.m.r(1), self.m.r(2)) if self.first else (self.m.r(0), self.m.r(1))
        if self.first and op == 0:
            self.m.uc.mem_write(at, self.shape())
            return 1
        if self.first and op == 2 and self.data is not None:
            self.m.uc.mem_write(at, xz2_card.order(self.data))
            return 1
        # 0x101 what it is: 0x100 SD, 0x101 SDHC, 0x111 SDXC (0x200 would be MMC)
        value = {0x100: bytes(8), 0x101: struct.pack("<I", getattr(self.data, "kind", 0x100)), 0x103: b"\x00XZXZ2LAB" + bytes(7),
                 0x10F: struct.pack("<I", 8192)}.get(op, bytes(4))      # identity, erase unit
        self.m.uc.mem_write(at, value)
        return 1


class UsbCore:
    """Device side of the USB controller, and the cable to a virtual computer. The firmware takes interrupts for bus
    reset, speed and arriving packets, and polls the endpoints for everything else; all data moves by DMA."""
    IN, OUT = USB + 0x900, USB + 0xB00                      # endpoint n at +0x20*n: control, +8 flags, +0x10 size, +0x14 address

    def __init__(self, m):
        self.m, self.reg, self.log, self.disk = m, m.reg, [], None
        self.reg[USB + 0x10] = 1 << 31                      # bus idle
        self.state, self.since, self.arrived, self.wanted, self.reply = "unplugged", 0, [], None, None

    def flag(self, bits):
        self.reg[USB + 0x14] = self.reg.get(USB + 0x14, 0) | bits

    def write(self, off, v):
        """Side effects of a register write; returns what the register then holds."""
        old = self.reg.get(USB + off, 0)
        if off == 0x10:                                     # resets and FIFO flushes finish at once
            return v & ~0x3F | 1 << 31
        if off == 0x14 or off >= 0x900 and off & 0x1F == 8:                 # flags: write 1 to clear
            return old & ~v
        if off == 0x804:                                    # "refuse everything" switches and their acknowledgements
            for bit, ack in ((7, 0x40), (9, 0x80)):
                if v >> bit & 1:
                    self.flag(ack)
                if v >> bit + 1 & 1:
                    self.reg[USB + 0x14] = self.reg.get(USB + 0x14, 0) & ~ack
            return v & ~0x780
        if 0x900 <= off < 0xD00 and off & 0x1F == 0:
            v = v | 1 << 17 if v >> 27 & 1 else v & ~(1 << 17) if v >> 26 & 1 else v
            if v >> 30 & 1:                                 # endpoint disabled
                self.reg[USB + off + 8] = self.reg.get(USB + off + 8, 0) | 2
                v &= ~(1 << 31)
            self.reg[USB + off] = v & ~(0x1F << 26) | v & 1 << 31
            self.move()
            return self.reg[USB + off]
        return v

    def announce(self):
        """Describe the packet at the head of the receive queue."""
        if self.arrived:
            ep, setup, data = self.arrived[0]
            self.reg[USB + 0x1C] = self.reg[USB + 0x20] = ep | len(data) << 4 | (6 if setup else 2) << 17
            self.reg[self.OUT + 32 * ep + 8] = self.reg.get(self.OUT + 32 * ep + 8, 0) | 0x10
            self.flag(0x10)
        else:
            self.reg[USB + 0x14] = self.reg.get(USB + 0x14, 0) & ~0x10

    def move(self):
        """Carry whatever both sides are ready for."""
        reg = self.reg
        while self.arrived:
            ep, setup, data = self.arrived[0]
            c = self.OUT + 32 * ep
            if not reg.get(c, 0) >> 31:
                break
            size, to = reg.get(c + 0x10, 0), reg.get(c + 0x14, 0) % RAM
            ctypes.memmove(self.m.host + to, data, min(len(data), RAM - to))
            left = max(0, (size & 0x7FFFF) - len(data))
            reg[c + 0x10], reg[c + 0x14] = size & ~0x7FFFF | left, reg.get(c + 0x14, 0) + len(data)
            done = setup or not left or len(data) < (512 if ep else 64)
            reg[c + 8] = reg.get(c + 8, 0) & ~0x10 | (8 if setup else done)
            if done:
                reg[c] = reg[c] & ~(1 << 31) | 1 << 17
            self.arrived.pop(0)
            self.announce()
        if self.wanted:
            ep, n, got = self.wanted
            c = self.IN + 32 * ep
            if reg.get(c, 0) >> 21 & 1:                     # stalled
                self.answer(None)
            elif reg.get(c, 0) >> 31:
                size = reg.get(c + 0x10, 0) & 0x7FFFF
                got += ctypes.string_at(self.m.host + reg.get(c + 0x14, 0) % RAM, size)
                reg[c + 0x10], reg[c], reg[c + 8] = 0, reg[c] & ~(1 << 31), reg.get(c + 8, 0) | 1
                if len(got) >= n or size % (512 if ep else 64) or not size:
                    self.answer(bytes(got))
            else:
                reg[c + 8] = reg.get(c + 8, 0) | 0x10

    def answer(self, data):
        self.wanted, self.reply, self.state = None, data, "ready"

    def tick(self):
        reg, now = self.reg, self.m.ms
        listening = reg.get(USB + 8, 0) & 1 and not reg.get(USB + 0x804, 0) & 2
        if reg.get(SWITCHES, 0xFFFFFFFF) & 2 or not listening:
            self.state, self.since, self.arrived, self.wanted = "unplugged", now, [], None
            return
        waited = now - self.since
        if self.state == "unplugged" and waited > 50:
            self.state, self.since = "reset", now
            self.flag(1 << 12)
        elif self.state == "reset" and waited > 10 and not reg.get(USB + 0x14, 0) >> 12 & 1:
            reg[USB + 0x808] = 0                            # high speed
            self.flag(1 << 13)
            self.state, self.since, self.script, self.reply = "pause", now + 20, self.computer(), None
        elif self.state == "pause" and now >= self.since:
            self.state = "ready"
        elif self.state == "busy" and waited > 3000:
            self.say("no answer, giving up")
            self.state, self.arrived, self.wanted = "done", [], None
        if self.state == "ready" and not self.arrived:
            try:
                kind, ep, what = self.script.send(self.reply)
            except StopIteration:
                self.state = "done"
            else:
                self.state, self.since, self.reply = "busy", now, None
                if kind == "in":
                    self.wanted = [ep, what, bytearray()]
                elif kind == "pause":
                    self.state, self.since = "pause", now + what
                else:
                    size = 512 if ep else 64
                    self.arrived = [(ep, kind == "setup", bytes(what[i:i + size])) for i in range(0, max(1, len(what)), size)]
                    self.state = "ready"
        self.announce()
        self.move()
        if reg.get(USB + 0x14, 0) & reg.get(USB + 0x18, 0):
            for n in USB_IRQS:
                self.m.pending |= 1 << n

    # the computer: a script that yields one transfer at a time and is sent its result
    def say(self, text):
        self.log.append((self.m.ms, text))

    def control(self, kind, request, value=0, index=0, length=0):
        yield "setup", 0, struct.pack("<BBHHH", kind, request, value, index, length)
        if not length:
            return (yield "in", 0, 0)
        data = yield "in", 0, length
        yield "out", 0, b""
        return data

    def scsi(self, command, length=0):
        """One bulk-only mass-storage command. Returns (data, status)."""
        yield "out", 1, struct.pack("<4sIIBBB16s", b"USBC", 1, length, 0x80 if length else 0, 0, len(command), bytes(command))
        data = (yield "in", 2, length) if length else b""
        status = None if data is None else (yield "in", 2, 13)
        if status is None:                                  # stalled: clear it and ask again
            yield from self.control(2, 1, 0, 0x82)
            status = yield "in", 2, 13
        return data, status[12] if status else 0xFF

    def computer(self):
        """Do what a computer does with a new disk, then copy its files."""
        device = yield from self.control(0x80, 6, 0x100, 0, 18)
        yield from self.control(0, 5, 7)                    # its address
        yield "pause", 0, 10
        config = yield from self.control(0x80, 6, 0x200, 0, 255)
        names = []
        for i in device[14:17]:
            text = (yield from self.control(0x80, 6, 0x300 | i, 0x409, 255)) if i else b""
            names.append((text or b"")[2:].decode("utf-16le", "replace"))
        vendor, product = struct.unpack_from("<HH", device, 8)
        self.say(f"found {' '.join(names)}, ID {vendor:04X}:{product:04X}, interface class {config[14]:02X}/{config[15]:02X}/{config[16]:02X}")
        yield from self.control(0, 9, 1)
        if config[14] != 8:
            return self.say("not a disk: this computer only knows mass storage")
        yield from self.control(0xA1, 0xFE, 0, 0, 1)
        name, _ = yield from self.scsi([0x12, 0, 0, 0, 36, 0], 36)
        for _ in range(20):
            if (yield from self.scsi([0] * 6))[1] == 0:
                break
            yield from self.scsi([3, 0, 0, 0, 18, 0], 18)
            yield "pause", 0, 200
        else:
            return self.say("disk never became ready")
        last, block = struct.unpack(">II", (yield from self.scsi([0x25] + [0] * 9, 8))[0])
        self.disk = disk = xz2_card.Disk(last + 1)
        disk.partial = True                                 # says what has not been read yet
        self.say(f"disk {name[8:32].decode('latin-1').strip()}, {len(disk) >> 20:,} MB")

        def fetch(at, count):
            for a in range(at, at + count, 64):
                n = min(64, at + count - a)
                data, status = yield from self.scsi([0x28, 0, *struct.pack(">IBH", a, 0, n), 0], n * 512)
                if status or len(data or b"") != n * 512:
                    self.say(f"read error at sector {a}")
                    return False
                disk[a * 512:(a + n) * 512] = data
            return True

        while True:
            try:
                files = card_files(disk)
                break
            except xz2_card.Missing as part:
                at, n = part.args
                if not (yield from fetch(at // 512, n // 512)):
                    return
        disk.partial = False
        self.say(f"copied {len(files)} file{'s' * (len(files) != 1)}, {sum(map(len, files.values())):,} bytes")


class Television:
    """Hot-plug signal and EDID memory of a 1080i HDMI television."""
    def __init__(self, m):
        self.m, self.on, self.clock, self.data, self.out, self.at, self.state = m, 0, 1, 1, 1, 0, "idle"
        self.bits, self.ack, self.after = [], False, "idle"
        self.memory = self.edid()
        m.fixed[HDMI + 0xC] = lambda: self.on
        m.fixed[DDC] = lambda: self.wires()

    def wires(self):
        v = self.m.reg.get(DDC, 0)
        return v & ~0x300 | (v >> 4 & 1) << 8 | (v >> 5 & self.out & 1) << 9

    def plug(self, on):
        self.on = int(on)
        self.m.reg[HDMI + 4] = self.m.reg.get(HDMI + 4, 0) | (8 if on else 4)
        self.m.pending |= 1 << HDMI_IRQ

    def mode(self):
        """What the transmitter has been told to send."""
        r = lambda at: self.m.reg.get(HDMI + 0x1000 + at, 0)
        if not r(0) & 1:
            return "nothing sent"
        return (f"{r(0xC8) | r(0xCC) << 8} x {r(0xC0) | r(0xC4) << 8} total{' interlaced' if r(0xE8) & 1 else ''}, "
                f"video ID code {r(0x32C)}, audio N {r(0x1A0) | r(0x1A4) << 8 | r(0x1A8) << 16}")

    def wire(self, clock, data):
        """An I2C memory at address 0x50, one line change at a time."""
        if not self.on:
            self.out, self.state = 1, "idle"
        elif self.clock and clock and data != self.data:    # start or stop
            self.state, self.bits, self.ack, self.out = "idle" if data else "address", [], False, 1
        elif clock and not self.clock and self.state != "idle" and not self.ack:
            self.bits.append(data)
        elif self.clock and not clock and self.state != "idle":
            if self.state == "read" and len(self.bits) in range(1, 9):
                self.out = 1 if len(self.bits) == 8 else self.memory[self.at] >> 7 - len(self.bits) & 1
            elif self.state == "read" and len(self.bits) == 9:
                self.at = (self.at + 1) % 256
                self.load() if not self.bits[8] else self.rest()
            elif self.ack:
                self.ack, self.bits, self.out, self.state = False, [], 1, self.after
                if self.state == "read":
                    self.load()
            elif len(self.bits) == 8:
                v = int("".join(map(str, self.bits)), 2)
                if self.state == "address":
                    self.after = ("read" if v & 1 else "offset") if v >> 1 == 0x50 else "idle"
                else:
                    self.at = v
                self.ack, self.out = True, int(self.after == "idle")
        self.clock, self.data = clock, data

    def load(self):
        self.bits, self.out = [], self.memory[self.at] >> 7

    def rest(self):
        self.state, self.out = "idle", 1

    @staticmethod
    def edid():
        text = lambda kind, t: b"\0\0\0" + bytes((kind, 0)) + (t + b"\n").ljust(13)
        a = bytes.fromhex("00ffffffffffff004c41010001000000011601038059320a0a"          # maker, size
                          "ee91a3544c99260f5054210800") + b"\1" * 16 + \
            bytes.fromhex("011d8018711c1620582c25007ff22100009e"                        # 1920x1080i 60
                          "011d007251d01e206e2855007ff22100001e") + text(0xFC, b"LAB TV") + \
            bytes.fromhex("000000fd00173d0f440f000a202020202020") + b"\1"
        b = bytes((2, 3, 24, 0x71)) + bytes.fromhex("458584100301" "23090707" "83010000" "65030c001000")
        b = b.ljust(127, b"\0")
        return b"".join(half + bytes((-sum(half) % 256,)) for half in (a, b))


class I2cPort:
    """An I2C controller of EV7, 0xE1100000 and 0xE1100400: +0 bit 4 not acknowledged, bit 7 busy; +4 bit 0 byte done, 4 start,
    5 start again, 3 acknowledge what is read; +0x10 data. Clearing bit 0 sends the byte in +0x10, writing 0x52 or 0x5A
    fetches one. All bytes pass at once. Chips are found by address, the same on both ports; nobody else answers."""

    def __init__(self, m, base):
        self.m, self.base, self.chip, self.at, self.next, self.nack, self.data = m, base, 0, 0, "idle", 0, 0
        self.asked = collections.Counter()
        m.fixed[base] = lambda: self.nack << 4
        m.fixed[base + 4] = lambda: m.reg.get(base + 4, 0) | 1
        m.fixed[base + 0x10] = lambda: self.data

    def write(self, a, v):
        chips, out = self.m.chips, self.m.reg.get(self.base + 0x10, 0) & 0xFF
        if a != 4:
            return
        if v & 0x20 or v & 0x10 and self.next == "idle":    # start: the address goes out
            self.asked[out] += 1
            self.chip = out & 0xFE
            self.nack, self.next = int(self.chip not in chips), "read" if out & 1 else "register"
            self.m.reg[self.base + 4] = v & ~0x20 | 0x10
        elif self.next == "read" and v & 0x7F in (0x52, 0x5A):
            self.nack = int(not v & 8)                      # the last byte is not acknowledged
            self.data, self.at = chips[self.chip]()[self.at] if self.chip in chips else 0xFF, (self.at + 1) % 256
        elif not v & 0x10:
            self.next = "idle"
        elif not v & 1 and self.next == "register":
            self.next, self.at = "write", out
        elif not v & 1 and self.next == "write":
            self.m.chip_write(self.chip, self.at, out)
            self.at = (self.at + 1) % 256


class ShiftMotors:
    """The two step motors at 0xE23A4050 (EV7), with a light sensor each: probably the image stabiliser, which finds its
    middle at every power-on. The firmware steps a motor until its sensor changes, clears the step counter there and
    then works with counted steps.
    +0 control, per axis (the second 4 bits higher): 16 go to the target, 17 step, 18 step backwards; +0x1C and +0x20 counters;
    +0x2C steps to take, one half-word per axis; +0x30 targets; +0x40 busy bits, never seen set here: a move ends at once;
    +0x48 clears a counter (bits 0 and 8). ASSUMED: where the motors rest at power-on, and the light the sensors see on either side."""
    REST, LIGHT, DARK = (-240, -160), 0xC00, 0x300

    def __init__(self, m, base):
        self.m, self.base, self.at, self.zero, self.moves = m, base, list(self.REST), list(self.REST), 0
        m.fixed[base + 0x1C] = lambda: self.at[0] - self.zero[0] & 0xFFFF
        m.fixed[base + 0x20] = lambda: self.at[1] - self.zero[1] & 0xFFFF
        m.fixed[base + 0x40] = lambda: 0

    def light(self):
        return sum((self.LIGHT if p >= 0 else self.DARK) << 16 * i for i, p in enumerate(self.at))

    def write(self, a, v, before):
        reg = self.m.reg.get
        for i in 0, 1:
            if a == 0x48 and v >> 8 * i & 1:
                self.zero[i] = self.at[i]
            elif a == 0:
                new, half = (v & ~before) >> 16 + 4 * i, 16 * i
                if new & 1:
                    target = (reg(self.base + 0x30, 0) >> half & 0xFFFF ^ 0x8000) - 0x8000
                    self.at[i], self.moves = self.zero[i] + target, self.moves + 1
                elif new & 2:
                    steps = reg(self.base + 0x2C, 0) >> half & 0xFFFF
                    self.at[i], self.moves = self.at[i] + (-steps if v >> 18 + 4 * i & 1 else steps), self.moves + 1


class Viewfinder:
    """An electronic viewfinder on the accessory port: a control chip of its own per model, and an HDMI-type
    transmitter at 0x72 that the camera sets up for the model's resolution (Analog Devices ADV75xx registers)."""
    MODELS = {"vf2": (0x88, 0xC0, 0x09, 0xC0, 8), "vf3": (0x12, 0x10, 0x42, 0x10, 0x40), "vf4": (0x68, 0x15, 0x03, 0x16, 4)}

    def __init__(self, m):
        self.m, self.model, self.down, self.chips, self.log = m, None, False, collections.defaultdict(dict), []
        self.READ, self.WRITE = (m.places[f"viewfinder {n}"] for n in ("read", "write"))  # r0 device, r1 register, r2 buffer, r3 count; 0 = acknowledged
        for at in (self.READ, self.WRITE) if self.READ else ():
            m.uc.hook_add(UC_HOOK_CODE, self._call, None, at, at)

    def plug(self, model, on):
        self.model = model if on else None
        self.chips.clear()
        self.m.pins[2] = self.m.pins[2] & ~(1 << 13) if on else self.m.pins[2] | 1 << 13

    def button(self, on):
        self.down = on

    def _call(self, uc, at, size, _):
        if not self.model:                                  # nothing fitted: the real bus code runs and gets no answer
            return
        dev, reg, buf, n = (self.m.r(i) & (0xFFFFFFFF if i == 2 else 0xFF) for i in range(4))
        own, id_at, id_is, key_at, key = self.MODELS[self.model]
        chip, answer = self.chips[dev], int(dev in (0x88, 0x12, 0x68) and dev != own)
        if at == self.WRITE:
            chip.update(zip(range(reg, reg + n), uc.mem_read(buf, n)))
        elif not answer:
            if dev == own:                                  # identity and button are inputs, whatever was written there
                chip[id_at] = id_is
                chip[key_at] = chip.get(key_at, 0) & ~key | (0 if self.down else key)
            uc.mem_write(buf, bytes(chip.get(reg + i, 0) for i in range(n)))
        self.log.append((self.m.ms, "write" if at == self.WRITE else "read", dev, reg, n))
        uc.reg_write(A.UC_ARM_REG_R0, answer)
        uc.reg_write(A.UC_ARM_REG_PC, self.m.lr())

    def mode(self):
        r = self.chips[0x72].get
        w, h = (r(0x37, 0) & 31) << 7 | r(0x38, 0) >> 1, r(0x39, 0) << 4 | r(0x3A, 0) >> 4
        return f"{self.model.upper().replace('VF', 'VF-')}, " + (f"picture sent at {w} x {h}" if w else "not switched on")


class LabCamera(Camera):
    """Camera plus the stand-ins described at the top of this file."""
    def __init__(self, *a, lens=True, card=None, sensor=True, woken=None, **k):
        super().__init__(*a, **k)
        self.standins, self.frames, self.sensor, self.keys = collections.Counter(), 0, sensor, []
        self.frame_ms, self.wheel = 0, 0
        self.raw_at = self.raw_first = self.tile = self.developed = self.last_band = None      # the photo being developed
        self.raw_column, self.bases, self.small, self.binned = 0, {}, (None, None), None
        self.exposures, self.sensor_regs = [], {}
        self.metered, self.shot, self.taken, self.planned = self.LEVEL, 0, 0, None          # light in live view; sixths of a stop the next and the last photo are off
        zoom = self.model["zoom"]
        self.zoom_at, self.focus_at, self.focus_seen = zoom["parked"], 60, 0    # as after a normal power-off
        self.ZOOM_STOPS, self.ZOOM_VANE, self.ZOOM_SPEED = zoom["stops"], zoom["vane"], zoom["speed"]
        self.drive, self.zoom_irq = None, zoom.get("interrupt", ZOOM_IRQ)
        self.hook("zoom drive", self._zoom_drive)
        self._replace(self.places.get("power chip read"), "power chip", self._power_chip_read)
        self._replace(self.places.get("power chip write"), "power chip", self._power_chip_write)
        # settings for the image sensor, sent bit by bit: thousands of accesses, and nobody listens
        self._replace(self.places.get("sensor serial"), "sensor serial", lambda: 0)
        for name in ("lens start", "lens start 2", "lens park", "lens park 2"):         # cameras whose lens is not modelled yet: it is always fine
            self._replace(self.places.get(name), "lens", lambda: 0)
        if lens:
            self.hook("focus sensor", self._focus_sensor)
        self.card, self.lens = card, lens
        self.sounds, self.playing, self.played = [], False, 0.0
        self.off = None                                     # when the main task began its power-off sequence
        self.hook("power off", lambda *_: setattr(self, "off", self.off or self.ms))
        self.usb, self.tv, self.finder = UsbCore(self), Television(self), Viewfinder(self)
        self.i2c_ports = [I2cPort(self, I2C + i) for i in (0, 0x400)] if self.model["chip"] == "EV7" else []
        self.shift = ShiftMotors(self, self.model["shift motors"]) if "shift motors" in self.model else None
        if self.shift:
            self.fixed[self.model["shift sensors"]] = self.shift.light
        if self.model.get("older images"):                  # counters of the sensor's and the display's line
            both = lambda: self.line() | self.line() << 16
            self.fixed.update({0xF010058C: self.sensor_position, 0xF0100584: both, 0xF0100588: both})
        self.no_movies = False                              # the movie button was pressed, but PyAV is not installed
        self.left = None                                    # what is left after the main power went off, see fall_asleep()
        if woken:
            self.wake_up(*woken)
        self.mode(2)                                        # dial at P
        part, sectors = self.model["internal"]
        self.parts.setdefault(part, bytearray(b"\xff") * (sectors * 512))      # saved by an earlier version
        self.internal = Store(self, "internal memory", self.parts[part], sectors)
        if self.internal.data[510:512] != b"\x55\xaa":
            blank_fat(sectors, 0x37, 32, 4, b"FAT12   ", 4, self.internal.data)          # as the firmware formats it
        for name in ("1", "2", "read", "write", "fill", "3", "4", "5", "6", "size", "query"):
            self._replace(self.places.get("internal " + name), "internal memory", getattr(self.internal, name, None) or (lambda: 1))
        self.fixed[0xF00A3004] = lambda: int(self.card is None)             # card-detect switch
        slot = self.slot = Store(self, "card", card, len(card) // 512 if card is not None else 0)
        self.card_log = slot.log
        for name in ("1", "read", "write", "fill", "2", "size", "3", "query", "again"):
            do = {"3": self.card_lock}.get(name) or getattr(slot, name, None) or (lambda: 1)
            self._replace(self.places.get("card " + name), "card", do)
            self._replace(self.places.get("xD card " + name), "card", do)
        is_xd = lambda: getattr(self.card, "kind", 0) == xz2_card.XD                   # the rest: "device first" only
        self._replace(self.places.get("card present"), "card", lambda: int(self.card is not None and not is_xd()))
        self._replace(self.places.get("xD card present"), "card", lambda: int(is_xd()))
        self._replace(self.places.get("card speed"), "card", lambda: 0)
        self._replace(self.places.get("card adapter"), "card", lambda: int(self.card is not None and not is_xd()))
        if self.places.get("factory update"):
            # A camera whose settings were never touched by the factory looks for an update on a locked card, and stops with "FIRM UP ERR"
            def sold(uc, at, size, _):
                if getattr(self.card, "locked", False):
                    uc.reg_write(A.UC_ARM_REG_R0, 0)
                    uc.reg_write(A.UC_ARM_REG_PC, self.lr())
            self.hook("factory update", sold)

    def insert_card(self, card):
        """Put in another card while the camera is on, or take it out (None)."""
        self.card = card
        self.slot.insert(card)

    def card_lock(self):
        """The little switch on the side of an SD card."""
        return LOCKED if getattr(self.card, "locked", False) else 1

    def _replace(self, at, name, fn):
        if at is None:
            return
        def hook(uc, a, size, _):
            self.standins[name] += 1
            uc.reg_write(A.UC_ARM_REG_R0, fn() & 0xFFFFFFFF)
            uc.reg_write(A.UC_ARM_REG_PC, self.lr())
        self.uc.hook_add(UC_HOOK_CODE, hook, None, at, at)

    def at(self, ms, fn, *args):
        self.keys.append((ms, fn, args))

    def fall_asleep(self):
        """The firmware cuts the main power, the last thing it does. Asleep or off is the same but for what switches it on
        again: buttons at +0x188 (when off only playback), switches at +0x28C from bit 8 on, and by bit 5 of that a timer (+0x11C,
        upper half, assumed to count in 2 s). The lens stays out in sleep; +0x210 seems to tell the next start so."""
        reg = lambda off: self.reg.get(INPUTS + off, 0)
        self.off = self.off or self.ms
        self.left = {"asleep": reg(0x188) & ~0x400 != 0, "buttons": reg(0x188), "switches": reg(0x28C), "seconds": (reg(0x11C) >> 16) * 2, "lens": (self.zoom_at, self.focus_at),
                     "registers": {INPUTS + off: reg(off) for off in (0x210, 0x320)}}

    def wakes(self, name):
        """Whether a control switches the sleeping or switched-off camera on."""
        where, bit = self.model["controls"].get(name, (0, 0))
        mask = self.left and {BUTTONS: self.left["buttons"], SWITCHES: self.left["switches"] >> 8}.get(where)
        return bool(mask and mask >> bit & 1)

    def wake_up(self, left, how):
        """Before the start: what the last one left behind (or None), and the control that is held now, or "timer". The firmware finds it
        in the power controller's latches: buttons at +0x308; switches at +0x30C from bit 8 on, with the timer in bit 5."""
        if left:
            self.reg.update(left["registers"])
            self.zoom_at, self.focus_at = left["lens"]
        if how == "timer":
            self.reg[INPUTS + 0x30C] = 1 << 5
        elif how in self.model["controls"]:
            where, bit = self.model["controls"][how]
            self.reg[INPUTS + (0x308 if where == BUTTONS else 0x30C)] = 1 << bit + 8 * (where != BUTTONS)
            self.hold(how)

    def hold(self, name, on=True):
        """Press or release a control by name; plug or unplug a cable."""
        if name == "hdmi":
            return self.tv.plug(on)
        if name[:2] == "vf":
            return self.finder.button(on) if name == "vf-button" else self.finder.plug(name, on)
        if name not in self.model["controls"]:
            return                                          # this camera has no such control, or it is not known yet
        if name == "movie":
            from xz2_movie import available
            self.no_movies = not available()
            if self.no_movies:
                return                                      # the firmware would wait for pictures that never come
        where, bit = self.model["controls"][name]
        if where == san_models.KEY:                         # a camera with a helper: messages; released is 0x40 less
            self.helper.tell(0xD8, bit if on else bit - 0x40)
        elif where == san_models.NEWS:
            head = bit[not on]
            if head:
                self.helper.tell(0x1A if name in ("play", "half") and self.var("screen") == 1 else head)       # back to recording
        elif where < 16:
            self.pins[where] = self.pins[where] & ~(1 << bit) if on else self.pins[where] | 1 << bit
        else:
            v = self.reg.get(where, 0xFFFFFFFF)
            self.reg[where] = v & ~(1 << bit) if on else v | 1 << bit

    def press(self, name, at_ms, hold_ms=None):
        self.at(at_ms, self.hold, name, True)
        if hold_ms or name not in PLUGS:
            self.at(at_ms + (hold_ms or 120), self.hold, name, False)

    def _read(self, uc, off, size, base):
        a = self.chip(base + off)
        if a >> 12 == USB >> 12:
            return self.reg.get(a, 0)
        return super()._read(uc, off, size, base)

    def _write(self, uc, off, size, v, base):
        a = self.chip(base + off)
        if a >> 12 == USB >> 12:
            if a not in self.first:
                self.first[a] = "w", self.at_pc()
            self.reg[a] = self.usb.write(a & 0xFFF, v)
        elif a == HDMI + 4:                                 # interrupt flags: write 1 to clear
            self.reg[a] = self.reg.get(a, 0) & ~v
        elif self.i2c_ports and a & ~0x4FF == I2C:
            self.reg[a] = v
            self.i2c_ports[a >> 10 & 1].write(a & 0xFF, v)
        elif self.shift and self.shift.base <= a < self.shift.base + 0x50:
            before = self.reg.get(a, 0)
            super()._write(uc, off, size, v, base)
            self.shift.write(a - self.shift.base, v, before)
        else:
            super()._write(uc, off, size, v, base)
            if a == 0xF0000814:                             # bit 2: the second processor runs
                self.second, self.second_on = None, bool(v & 4)
            elif a >> 16 == 0xF00C:
                if self.movie is None:
                    from xz2_movie import Encoder
                    self.movie = Encoder(self)
                self.movie.write(a & 0xFFFF, v)
            elif a == self.SENSOR_BUS + 0x18:
                n = self.reg.get(self.SENSOR_BUS + 0xC, 0) >> 8 & 0xFF
                sent = struct.pack("<I", v) if n > 8 else struct.pack("<II", self.reg.get(self.SENSOR_BUS + 0x14, 0), v)[:5]
                if sent[0] == 0x81:
                    at = sent[1] << 8 | sent[2]
                    self.sensor_regs.update({at + i: b for i, b in enumerate(sent[3:])})
            elif a == DDC:
                self.tv.wire(v >> 4 & 1, v >> 5 & 1)

    def touch(self, x=None, y=None):
        """A finger on the screen at x 0-639, y 0-479 (again, for a new place, while it moves), or none.
        The controller is a Cypress TrueTouch, registers as in Linux's cyttsp driver: 2 touches, 3-6 position.
        It sits upside down in the camera, with 13 and 15 points of margin."""
        on = x is not None
        if on:
            self.panel[3:7] = struct.pack(">HH", 652 - max(0, min(639, int(x))), 494 - max(0, min(479, int(y))))
        self.panel[2] = int(on)
        self.panel[8] = 0x10 if on else 0
        self.pending |= 1 << TOUCH_IRQ

    def mode(self, position):
        """Mode dial, 0 to 9: a resistor ladder on analogue channel 0."""
        self.fixed[0xF01502C4] = self.fixed[0xF01502C4] & ~0xFFF | MODE_LEVELS[position] << 4

    def turn(self, steps):
        """Rear dial, two counts per click."""
        self.dial += 2 * steps
        self.reg[INPUTS + 0x304] = self.reg.get(INPUTS + 0x304, 0) | 1 << 22

    def ring(self, steps):
        """Front ring, four encoder edges per click. Queued: each waits until the firmware has handled the last one,
        or they would be miscounted."""
        self.ring_left += steps

    def _ring_edge(self, up):
        v = self.reg.get(RING, 0)
        a, b = v & 1, v >> 16 & 1
        phase = int((a == b) == up)                         # which of the two signals changes next
        v ^= (1 << 16, 1)[phase ^ 1]
        self.reg[RING] = v
        self.pending |= 1 << RING_IRQS[phase]

    def every_ms(self):
        for k in [k for k in self.keys if k[0] <= self.ms]:
            self.keys.remove(k)
            k[1](*k[2])
        if any(self.pending >> n & 1 for n in RING_IRQS):
            self.ring_at = self.ms + 2
        elif self.ring_left and self.ms >= self.ring_at:
            up = self.ring_left > 0
            self.ring_at = self.ms + 2
            self.ring_left -= 1 if up else -1
            self._ring_edge(up)
        if self.lens:
            self._barrel()
        if self.live and self.sensor and self.ms % 4 == 0:
            plan = self.PICTURE, self.var("exposure"), self.var("exposure", 4), self.var("iris position"), self.balance()
            if plan != self.planned:                        # the exposure is set: have the picture ready before the shutter closes
                self.planned, self.shot = plan, self.shot_off()
                self.prepare()
        if self.panel[2] and self.ms % 20 == 0:             # reports as long as something touches it
            self.pending |= 1 << TOUCH_IRQ
        self._audio()
        self.usb.tick()
        if self.second_on:
            if self.second is None:
                from xz2_stabiliser import Stabiliser
                self.second = Stabiliser(self)
            self.second.every_ms(self.ms)
        if not self.sensor:
            return
        self.frame_ms += 1
        if self.now() - self.frame_t0 >= self.frame_ticks():
            self.frame_t0, self.frame_ms, self.frames = self.now(), 0, self.frames + 1
            self.standins["sensor"] += 1
            extra = self.reg.get(TIMING + 0x48, 0) >> 16 & 0x7FF
            self.exposed = self.exposed + 1 if self.exposed < extra else 0
            self.reg[0xF0100598] = self.reg.get(0xF0100598, 0) & ~(1 << 28) | (self.frames & 1) << 28
            self._metering()
            self._picture()
        if self.frame_ms == 0:
            if self.movie:
                self.movie.frame()
            self.pending |= sum(1 << n for n in self.model["frame interrupts"])                 # frame start; time to send the sensor its new gain
            if self.model.get("older images") and any(self.reg.get(ENGINE + a, 0) for a in (0, 0xD0, 0xD4, 0x108, 0x208, 0x308, 0x408, 0x508)):
                self.reg[ENGINE + 0xE0] = 0x11333               # what was armed is not known in detail: all channels have a new picture
                self.pending |= 1 << ENGINE_IRQ
        if self.frame_ms in (2, 3) and self.engine_on():                # live view: once per frame
            self.finish((ENGINE, RESIZER)[self.frame_ms - 2])

    def _audio(self):
        """The audio engine plays 32-bit words, one stereo frame or two mono samples each, once or as a ring, and
        interrupts once per block. What goes to the speaker is kept in self.sounds as [start ms, rate, channels,
        samples]; the microphone hears a 440 Hz tone. After the end of a one-time sound it is assumed to go on interrupting,
        silently: the firmware counts eight blocks and then stops it."""
        if not self.reg.get(AUDIO + 0x40, 0) & 1:
            self.playing = False
            return
        start, end, block = (self.reg.get(AUDIO + i, 0) for i in (0x4C, 0x50, 0x54))        # all in words
        mode, size = self.reg.get(AUDIO + 0x28, 0), end - start
        if size <= 0 or not block or (start % (RAM // 4) + size) * 4 > RAM:
            return
        mono, recording, loop = mode >> 31, mode & 1, self.reg.get(AUDIO + 0x24, 0) & 0x1000
        if not self.playing:
            base = AUDIO_CLOCKS.get(self.reg.get(0xF0000020, 0) >> 8 & 0xFF, 48000)
            self.rate, self.played, self.playing = base >> (self.reg.get(0xF0151058, 0) & 3), 0.0, True
            if not recording:
                self.sounds.append([self.ms, self.rate, 2 - mono, bytearray()])
        a, self.played = int(self.played), self.played + self.rate / (1000 << mono)
        for i in range(a, int(self.played) if loop else min(size, int(self.played))):
            at = self.host + (start + i % size) * 4 % RAM
            if recording:
                v = int(8000 * math.sin(2 * math.pi * 440 * i / self.rate))
                ctypes.memmove(at, struct.pack("<2h", v, v), 4)
            else:
                if not self.sounds:
                    self.sounds.append([self.ms, self.rate, 2 - mono, bytearray()])
                self.sounds[-1][3] += ctypes.string_at(at, 4)
        self.reg[AUDIO + 0xC4] = start + (int(self.played) % size if loop else min(size, int(self.played)))
        if int(self.played) // block != a // block:
            self.reg[AUDIO + 0x80] = self.reg.get(AUDIO + 0x80, 0) | 1 << 20
            self.pending |= 1 << AUDIO_IRQ

    FOCUS_HOME = 0                                          # focus sensor covered at or below this position

    def _barrel(self):
        """The lens itself. A DC motor on two half-bridges moves the zoom between its end stops, giving one encoder
        pulse per count; a vane covers the zoom sensor over part of the travel, and another the focus sensor."""
        # a stopped pulse timer holds its output high, which is how the firmware asks for full drive
        side = self.drive or [self.reg.get(ZOOM_MOTOR + i, 0) >> 8 & 0xFF if self.reg.get(ZOOM_MOTOR + i + 4, 0) & 1 else 0xFF for i in (0, 0x10)]
        self.wheel = max(-1, min(1, self.wheel + (side[0] - side[1]) / 255 * self.ZOOM_SPEED)) if side[0] != side[1] else 0     # equal = brake
        if abs(self.wheel) >= 1 and not self.pending >> self.zoom_irq & 1:  # never lose a pulse still being served
            step = 1 if self.wheel > 0 else -1
            self.wheel -= step
            if self.ZOOM_STOPS[0] <= self.zoom_at + step <= self.ZOOM_STOPS[1]:
                self.zoom_at += step
                self.pending |= 1 << self.zoom_irq
        covered = self.ZOOM_VANE[0] <= self.zoom_at <= self.ZOOM_VANE[1]
        self.fixed[0xF01502CC] = 0x0C000800 if covered else 0x01000800

    def _zoom_drive(self, *_):
        """Some cameras have a motor chip that takes serial commands. Its driver is told r0: 0 stop, 1 or 2 direction, r1: percent."""
        way, power = self.r(0), min(100, self.r(1)) * 255 // 100
        self.drive = [power if way == 1 else 0, power if way == 2 else 0]

    def _power_chip_read(self):
        """Register r0 of the power supply and clock chip of the older cameras, to the byte at r1. They talk to it bit by bit
        over four pins, so this is done where the firmware asks for a register."""
        at, clock = self.r(0) & 0xFF, self.model["clock"]["registers"]
        value = int(self.clock + self.ms / 1000).to_bytes(8, "little")[at - clock[0]] if at in clock else self.backup[at]
        self.uc.mem_write(self.r(1), bytes((value,)))
        return 0

    def _power_chip_write(self):
        at, value, clock = self.r(0) & 0xFF, self.r(1) & 0xFF, self.model["clock"]
        self.backup[at] = value
        if at == clock["set"][0] and value & clock["set"][1]:                 # the clock starts with what was written to it
            self.clock = int.from_bytes(bytes(self.backup[i] for i in clock["registers"]), "little") - self.ms / 1000
        return 0

    def _focus_sensor(self, *_):
        """Called as the firmware reads the sensor. The stepper has no feedback, so its steps are taken from the
        firmware's own count; where it re-labels a position (a jump), the lens has not moved."""
        at = self.var("focus position")
        if abs(at - self.focus_seen) < 60:
            self.focus_at += at - self.focus_seen
        self.focus_seen = at
        port, bit, *high = self.model["focus pin"]          # a third item: high when covered
        self.pins[port] = self.pins[port] | 1 << bit if (self.focus_at <= self.FOCUS_HOME) == bool(high) else self.pins[port] & ~(1 << bit)

    PICTURE = None                                          # an image file to photograph instead of the test chart
    SCENE = 1500.0                                          # brightness reading per millisecond of exposure
    FOCUS_AT, SHARP = 1050, 40                              # stepper position of the subject; peak width

    SENSOR_BUS = 0xE1E02300                                 # serial port of the image sensor: chip 0x81, 16-bit register, values
    F_NUMBERS = 19, 20, 23, 25, 29, 32, 36, 40, 45, 51, 57, 64, 72, 81       # x 10, at steps 0, 4, 6, 8 ... 28 (table 0x9D678C)

    def var(self, name, offset=0):
        """A 32-bit variable of the firmware; 0 if it is not known where this camera has it."""
        at = self.places.get(name)
        return struct.unpack_from("<i", self.ram, (at + offset) % RAM)[0] if at else 0

    def aperture(self):
        """Light that gets through the iris and the ND filter; 1 = open. The iris is a stepper motor, 0xA0060000, without a sensor."""
        step = max(0, min(28, self.var("iris position") - 100))
        i = 0 if step < 2 else max(1, step // 2 - 1)
        return (19 / self.F_NUMBERS[i]) ** 2 * (0.125 if self.var("grey filter") else 1)          # ND: 3 stops, from the camera's manual

    SENSOR_DELAY = 1                                        # frames
    LEVEL = 10000                                           # what a well exposed scene gives, found by letting the firmware choose

    def sixths(self, light, near):
        """How far that is from a good exposure, in sixths of a stop; small errors count as none."""
        n = max(-60, min(24, round(6 * math.log2(max(light, 1e-3) / self.LEVEL))))
        return n if abs(n) > near else 0

    def shot_off(self):
        """The same for the photo being taken."""
        time, gain = self.var("exposure") / 1000, self.var("exposure", 4) / 100
        return self.sixths(self.SCENE * time * gain * self.aperture(), 1) if time > 0 and gain > 0 else 0

    def balance(self):
        """How red and blue are weighted in development, against what suits the scene. 0xF0113494 and 0xF0113498 have it for four kinds of
        pixels, 0x100 = 1. Automatic white balance does not see the scene's colour here; so what it settles on counts as right."""
        if not self.places.get("white balance"):
            return 1.0, 1.0
        gains, right = (self.reg.get(DEVELOP + 0x3494, 0) & 0xFFFF, self.reg.get(DEVELOP + 0x3498, 0) >> 16), (484, 408)
        if self.uc.mem_read(self.place("white balance"), 1)[0] == 0:
            right = self.var("white balance found") & 0xFFFF, self.var("white balance found", 8) & 0xFFFF
        return tuple(round(v / r * 32) / 32 if 0x40 < v < 0x1000 and 0x40 < r < 0x1000 else 1.0 for v, r in zip(gains, right))

    def sensor_gain(self):
        """Register 9, 11 bits, as in Sony's sensors; 208 is the least the camera uses, ISO 100."""
        return 1840 / (2048 - max(208, min(2040, self.sensor_regs.get(9, 208) | self.sensor_regs.get(10, 0) << 8)))

    def _metering(self):
        """An evenly lit flat subject at one distance: contrast peaks when the focus motor gets there."""
        lines, shutter = self.frame_lines, self.reg.get(TIMING + 0x48, 0)
        frames = (shutter >> 16 & 0x7FF) + 1 - (shutter & 0x1FFF) / lines
        self.exposures.append(max(0, frames) * self.frame_ticks() / TICKS_MS)          # a new shutter time counts from the next frame on
        time = self.exposures.pop(0) if len(self.exposures) > self.SENSOR_DELAY else self.exposures[0]
        light = self.SCENE * time * self.aperture() * self.sensor_gain()
        self.metered, light = light, min(0xFFFF, light)
        away = (self.var("focus position") - self.FOCUS_AT) / self.SHARP
        for at, v in ((0xC0, 0x100 + 0xF00 / (1 + away * away)), (0xD0, light)):
            dst, n = self.reg.get(STATS + at, 0) * 4 % RAM, (self.reg.get(STATS + at + 4, 0) & 0xFFFF) * 4
            if dst and 0 < n <= 0x4000 and dst + n <= RAM:
                ctypes.memmove(self.host + dst, struct.pack("<H", int(v)) * (n // 2), n)

    def movie_picture(self, w, h):
        """A function giving what the lens sees now as Y Cb Y Cr lines."""
        path, off, n = self.PICTURE, self.sixths(self.metered, 2), self.frames * 4 % (w // 2 - 8)
        return lambda: image().np.frombuffer(photograph(path, w // 2, h, off) if path else chart(w // 2, h, n, off), "u1").reshape(h, w * 2)

    def movie_thumbnail(self):
        """The small picture stored in a movie file. The firmware reduces it from a frame of the image processor that is not modelled."""
        if self.movie and not self.movie.reg(0x2C0) & 8:
            bar = b"\0\x80" * (160 * 15)
            return bar + self.movie_picture(160, 90)().tobytes() + bar

    def engine_on(self):
        """Some channel of the image processor is started."""
        return any(self.reg.get(ENGINE + i) for i in (0, 4, 8, 12))

    def _picture(self):
        """What the lens sees: PICTURE, or colour bars, a grey ramp and a moving marker. It goes into the buffers the image processor was given."""
        if self.model.get("older images"):
            dst, pitch, reg = self.reg.get(DISPLAY + 0x20, 0), self.reg.get(ENGINE + 0x74, 0) * 4, self.reg.get
            if reg(ENGINE + 0xD0, 0) & 0x8000 and dst and dst in (reg(ENGINE + 0x78), reg(ENGINE + 0x7C)) and pitch == reg(DISPLAY + 0x30, 0) * 4 == 1440:
                off = self.sixths(self.metered, 2)          # for a 4:3 screen, stretched to the 720 columns it is fed with
                frame = wide_photograph(self.PICTURE, off) if self.PICTURE else chart(360, 480, self.frames * 4, off)
                ctypes.memmove(self.host + dst * 4 % RAM, frame, len(frame))
            return
        h, pitch = self.reg.get(IMAGE + 0x10, 0), self.reg.get(IMAGE + 0x14, 0) * 4
        bufs = [self.reg.get(IMAGE + 0x80 + 4 * i, 0) for i in range(4)]
        if not self.engine_on() or self.reg.get(VIDEO, 0) not in bufs:      # processor off, or not on display
            return
        if not (0 < h <= 1080 and 0 < pitch <= 8192):
            return
        frame = photograph(self.PICTURE, pitch // 4, h, self.sixths(self.metered, 2)) if self.PICTURE else chart(pitch // 4, h, self.frames * 4, self.sixths(self.metered, 2))
        if self.decoded is not None and self.ms > self.decoded + 300:       # live view again: the photo is no longer read
            self.pictures, self.decoded = {}, None
        dst = self.reg[VIDEO] * 4 % RAM
        if dst and dst + len(frame) <= RAM:
            ctypes.memmove(self.host + dst, frame, len(frame))

    # taking a photo
    def prepare(self):
        """Have the raw frame of the present scene ready before the shutter is pressed."""
        if self.live and self.sensor:
            WORKERS.submit(image().developed_frame, *scene(self.PICTURE), self.shot, self.balance())

    def _scale(self):
        if self.reg.get(ENGINE + 0x10, 0) == 1:             # the image processor stores the sensor's raw frame
            b = ENGINE + 0x100
            at, h, pitch = self.reg.get(b + 0x80, 0) * 4 % RAM, self.reg.get(b + 0x10, 0) & 0x1FFF, self.reg.get(b + 0x14, 0) * 4
            self.pictures, self.last_band, self.raw_at, self.tile = {}, None, None, None
            if self.sensor and (h, pitch) == (image().RAW_H, RAW_LINE) and at + h * pitch <= RAM:
                self.taken = self.shot_off()
                raw = image().sensor_frame(*scene(self.PICTURE), self.taken)
                ctypes.memmove(self.host + at, raw.ctypes.data, raw.nbytes)
            elif pitch == BINNED_LINE:
                self.taken = self.shot_off()
            return
        super()._scale()

    def raw_tile(self, at):
        """The resizer starts to read raw data. The first tile is in the top corner: column 0, or that of the right half if it has a margin
        on the left. The halves are 2208 columns wide, or 2336 for one art filter; two filters let the right one start 8 columns later."""
        import numpy as np
        if self.raw_at is not None and 0 <= at - self.raw_at < RAW_LINE * image().RAW_H and at != self.raw_first:
            self.raw_column = (at - self.raw_at) % RAW_LINE
            return
        self.binned = None
        width, margin = self.reg.get(RESIZER + 0x200, 0), self.reg.get(RESIZER + 0x250, 0)
        self.raw_column = (image().RAW_W - width + 8 * (margin == 3)) * 3 // 2 if margin > 1 else 0
        self.raw_at, self.raw_first = at - self.raw_column, at
        self.bases, self.last_band = {}, None
        raw, own = np.frombuffer(self.ram, np.uint8)[self.raw_at:self.raw_at + RAW_LINE * image().RAW_H], (*scene(self.PICTURE), self.taken)
        if np.array_equal(raw[::4093], image().sensor_frame(*own).reshape(-1)[::4093]):
            self.developed = WORKERS.submit(image().developed_frame, *own, self.balance())
        else:                                               # not from the sensor just now: a RAW file being edited
            self.developed = WORKERS.submit(image().develop, raw.copy().reshape(-1, RAW_LINE), image().BALANCE * (self.balance()[0], 1, self.balance()[1]))

    def band(self):
        """One step of the resizer, told apart by its settings. Raw data is developed in overlapping tiles by way of a ring
        buffer; here the whole frame is developed at once and each step gets its part of that. The rest (crop for the other
        picture formats, review screen, thumbnail) works on memory, as the camera does. Up to two sizes come out at a time."""
        import numpy as np
        R, reg = RESIZER + 0x400, self.reg.get
        mask, first = reg(ENGINE + 0x10, 0), reg(RESIZER + 0x340, 0) * 4 % RAM
        if reg(RESIZER + 0x20, 0) & 1 and mask & 0x1000 and reg(RESIZER + 0x344, 0) - reg(RESIZER + 0x340, 0) == RAW_LINE // 4:
            self.raw_tile(first) if self.tile != first or not reg(RESIZER + 0x20, 0) & 0x10 else None
            self.tile = first
        if self.sensor and reg(RESIZER + 0x20, 0) & 1 and mask & 0x1000 and reg(RESIZER + 0x344, 0) - reg(RESIZER + 0x340, 0) == BINNED_LINE // 4:
            # High-speed bursts: the sensor adds up 3 x 3 pixels, which gives 1328 x 994. No raw data is kept, so none is put into memory.
            if self.binned != first:                        # a new pass over one of the frames
                self.binned, self.bases, self.last_band, self.raw_column = first, {}, None, 0
                self.developed = WORKERS.submit(image().developed_frame, *scene(self.PICTURE), self.taken or 0, self.balance())
        elif self.binned:
            self.binned = "read"                            # its last strips are still to come
        if self.developed is None or not reg(RESIZER + 0x20, 0) & 0x10:
            return
        if self.pictures and self.near(reg(R + 0x140, 0) * 4 % RAM):       # playback: see _scale
            return
        src, pitch = reg(R + 0x140, 0) * 4 % RAM, reg(R + 0x14, 0) * 4
        sizes = [(v & 0xFFFF, v >> 16) for v in (reg(SCALER + 8, 0), reg(SCALER + 0xC, 0))]
        if reg(SCALER + 0xF8, 0) >> 9 & 1:                  # a third one, made from the first
            sizes.append((reg(SCALER + 0x1F0, 0) & 0xFFFF, reg(SCALER + 0x1F0, 0) >> 16))
        out, ring = [], [reg(R + i, 0) * 4 % RAM for i in (0x34, 0x38)]
        for n in range(2, 8):
            if mask >> 4 * n & 1:
                b = ENGINE + 0x100 * (n + 1)
                at, h, step = reg(b + 0x80, 0) * 4 % RAM, reg(b + 0x10, 0) & 0x1FFF, reg(b + 0x14, 0) * 4
                fits = [v for v in sizes if 0 < v[0] * 2 <= step]
                if at and h and step and fits and not ring[0] <= at < ring[1]:                  # the ring buffer itself is not filled
                    out.append((at, min(fits, key=lambda v: abs(v[1] - h))[0] // 2 * 2, h, step))
        this = src, pitch, tuple(out), tuple(sizes)
        if this == self.last_band or not out:
            return
        self.last_band = this
        ram = np.frombuffer(self.ram, np.uint8)

        def put(at, w, h, step, data):
            h = min(h, data.shape[0], (RAM - at) // step)
            np.lib.stride_tricks.as_strided(ram[at:], (h, w * 2), (step, 1))[:] = data[:h]

        if ring[0] <= src < ring[1]:            # from the ring buffer: a tile of the developed picture
            full = self.developed.result()
            W, H = image().W, image().H
            left = self.raw_column * 2 // 3 + 132 if self.raw_column else 0          # the developed part starts there
            for at, w, h, step in out:
                fw, fh = step // 2, round(step / 2 * H / W)
                if self.binned:                             # stretched to the screen's 720 columns, for one
                    fh = round(985 * 0x2000 / reg(SCALER + (0x104 if sizes[0][0] == w else 0x10C), 0x2000))
                base = self.bases.get(step)
                if base is None or not 0 <= at - base < step * fh:
                    base = self.bases[step] = at if self.binned else round((at - left * fw / W * 2) / 0x100) * 0x100       # first tile, first line
                y, x = divmod(at - base, step)
                whole = self.sized(full, fw, fh)
                w = min(w, fw - x // 2)
                put(at, w, h, step, whole[y:y + h, x // 4 * 4:x // 4 * 4 + w * 2])
            return
        self.raw_at = self.tile = None                      # all tiles are done
        if not reg(SCALER - 0xA000 + 0x34, 0) & 0x1111:     # the scaler is not in use: a noise filter, back into the same place
            return
        w, h = reg(R, 0) * (2 if reg(R + 0xC, 0) & 0x700000 else 1), reg(R + 0x10, 0) + 1       # columns, perhaps halved on reading
        skip = max(0, reg(R + 0x50, 0) - 1)                 # columns before the first one wanted
        if not 0 < w * 2 <= pitch or src + h * pitch > RAM:
            return
        data = np.lib.stride_tricks.as_strided(ram[src:], (h, w * 2), (pitch, 1))
        if len(out) == 1 and abs(out[0][0] - src) <= 8 * pitch and out[0][3] == pitch:
            return                                          # another filter
        data = data.copy()
        for at, ow, oh, step in out:
            f = (w - skip) / ow
            f = 1 if abs(f - 1) < 0.01 else f
            put(at, ow, oh, step, image().resize(data, ow, min(oh, int(h / f)), (skip, 0, min(w, skip + ow * f), min(h, oh * f))))
            self.scaled.append((self.ms, hex(at), (ow, oh)))

    def sized(self, full, w, h):
        if full.shape == (h, w * 2):
            return full
        if self.small[0] != (id(full), w, h):
            self.small = (id(full), w, h), image().resize(full, w, h)
        return self.small[1]


RAW_LINE, BINNED_LINE = 5976, 1992                          # bytes


def image():
    import xz2_image
    return xz2_image


@functools.lru_cache(4)
def scene(path):
    """A scene for the sensor: its name, and a function giving it as an image."""
    def picture():
        from PIL import Image, ImageOps
        if path:
            with Image.open(path) as im:
                return ImageOps.exif_transpose(im).convert("RGB")
        w, h = 1992, 1494
        d = chart(w // 2, h, None)
        y, cb, cr = (Image.frombytes("L", wh, d[i::step]).resize((w, h)) for wh, i, step in (((w, h), 0, 2), ((w // 2, h), 1, 4), ((w // 2, h), 3, 4)))
        return Image.merge("YCbCr", (y, cb, cr)).convert("RGB")
    return path, picture


@functools.lru_cache(4)
def fitted(path, w, h):
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        return ImageOps.fit(ImageOps.exif_transpose(im).convert("RGB"), (w, h), Image.BICUBIC)


@functools.lru_cache(8)
def photograph(path, n, h, sixths=0):
    """The middle of an image file, filling n pairs of Y Cb Y Cr pixels by h lines, that many sixths of a stop too bright."""
    y, cb, cr = image().brighter(fitted(path, n * 2, h), sixths).convert("YCbCr").split()
    out = bytearray(n * 4 * h)
    out[0::2], out[1::4], out[3::4] = y.tobytes(), cb.tobytes()[0::2], cr.tobytes()[0::2]
    return bytes(out)


@functools.lru_cache(8)
def bars(n, sixths=0):
    """A line of colour bars and a line of the grey ramp."""
    colours = (b"\xb4\x80\xb4\x80", b"\xa2\x2c\xa2\x8e", b"\x83\x9c\x83\x2c", b"\x70\x48\x70\x3a",
            b"\x54\xb8\x54\xc6", b"\x41\x64\x41\xd4", b"\x23\xd4\x23\x72")
    top = b"".join(colours[i * 7 // n] for i in range(n))
    low = b"".join(bytes((y := 16 + i * 219 // n, 128, y, 128)) for i in range(n))
    if sixths:
        from PIL import Image
        y, cb, cr = (Image.frombytes("L", (n, 2), (top + low)[i::4]) for i in (0, 1, 3))
        y, cb, cr = image().brighter(Image.merge("YCbCr", (y, cb, cr)).convert("RGB"), sixths).convert("YCbCr").split()
        both = b"".join(bytes((a, b, a, c)) for a, b, c in zip(y.tobytes(), cb.tobytes(), cr.tobytes()))
        top, low = both[:n * 4], both[n * 4:]
    return top, low


def chart(n, h, shift, sixths=0):
    """Colour bars, a grey ramp and a marker: n pairs of Y Cb Y Cr pixels wide."""
    top, low = bars(n, sixths)
    if shift is None:                                       # without the marker
        return top * (h * 2 // 3) + low * (h - h * 2 // 3)
    x, mark = shift % (n - 8) * 4, b"\xeb\x80\xeb\x80" * 8
    rows, cut = [t[:x] + mark + t[x + 32:] for t in (top, low)], h * 2 // 3
    return rows[0] * cut + rows[1] * (h - cut)




def blank_fat(sectors, start, per_cluster, fat_sectors, kind, code, data=None):
    """A freshly formatted FAT12 or FAT16 volume behind a partition table, as one bytearray (or written into one)."""
    if data is None:
        data = bytearray(sectors * 512)
    else:
        data[:sectors * 512] = bytes(sectors * 512)
    n, small = sectors - start, sectors - start < 0x10000
    data[446:462] = struct.pack("<B3sB3sII", 0, b"\2\3\0", code, b"\xfe\xff\xff", start, n)
    boot = start * 512
    data[boot:boot + 62] = struct.pack("<3s8sHBHBHHBHHHIIBBBI11s8s", b"\xeb\x3c\x90", b"XZ2LAB  ", 512, per_cluster, 1, 2, 512,
                                       n if small else 0, 0xF8, fat_sectors, 63, 255, start, 0 if small else n,
                                       0x80, 0, 0x29, 0x20122012, b"XZ2LAB     ", kind)
    data[510:512] = data[boot + 510:boot + 512] = b"\x55\xaa"
    for copy in (0, 1):
        at = boot + (1 + fat_sectors * copy) * 512
        data[at:at + 4] = b"\xf8\xff\xff\xff" if kind == b"FAT16   " else b"\xf8\xff\xff\0"
    return data


def blank_card(name="sd-256m"):
    """A new card: 256 MB, FAT16, or another one from xz2_card.py."""
    return xz2_card.new(name)


card_files = xz2_card.files                                 # {path: bytes} of everything on a card


def palette(m=None, overlay=0):
    """256 (r, g, b, a), as the firmware has loaded them into the display. Before that, arbitrary colours."""
    if m and m.model["older display"] and any(m.colours[0]):
        return older_palette(m, overlay)
    if not m or not any(m.colours[overlay]):
        return [(40 + i * 47 % 200, 40 + i * 83 % 200, 40 + i * 29 % 200, 255 if i else 0) for i in range(256)]
    out = []
    for alpha, y, cb, cr in struct.iter_unpack("BBbb", m.colours[overlay]):
        rgb = y + 1.402 * cr, y - 0.344 * cb - 0.714 * cr, y + 1.772 * cb
        out.append(tuple(min(255, max(0, round(c))) for c in rgb) + (alpha,))
    return out


def older_palette(m, overlay):
    """The older display has one table of Y, signed Cb, signed Cr for both overlays, a bit per colour and overlay for "solid"
    (+0x600, +0x620), and for the others a share of 0 to 15 in +0x200."""
    out, at = [], lambda a: m.reg.get(DISPLAY + a, 0)
    for i, (y, cb, cr) in enumerate(struct.iter_unpack("Bbbx", m.colours[0])):
        rgb = y + 1.402 * cr, y - 0.344 * cb - 0.714 * cr, y + 1.772 * cb
        solid = at(0x600 + 0x20 * overlay + i // 32 * 4) >> i % 32 & 1
        out.append(tuple(min(255, max(0, round(c))) for c in rgb) + (255 if solid else (at(0x200 + i // 8 * 4) >> i % 8 * 4 & 15) * 17,))
    return out


def small_palette(m):
    """The 16 colours of an overlay with 4 bits per pixel, straight from the display's registers; number 0 is transparent."""
    raw = b"".join(struct.pack("<I", m.reg.get(DISPLAY + 0x200 + i, 0)) for i in range(0, 0x30, 4))
    signed = lambda v: v - 256 if v > 127 else v
    out = []
    for i in range(16):
        y, cb, cr = raw[i], signed(raw[16 + i]), signed(raw[32 + i])
        rgb = y + 1.402 * cr, y - 0.344 * cb - 0.714 * cr, y + 1.772 * cb
        out.append(tuple(min(255, max(0, round(c))) for c in rgb) + (255 if i else 0,))
    return out + [(0, 0, 0, 0)] * 240


NIBBLES = [bytes((i & 15, i >> 4)) for i in range(256)]


def older_snapshot(m):
    """The same for the display of the older cameras: picture at +0x20, overlays of 240 lines at +0xA0 and +0xD0, with 8 bits per
    pixel or, in cameras before the SP-600UZ, 4."""
    reg, size = lambda a: m.reg.get(DISPLAY + a, 0), m.model["panel"]
    box = 0, 0, *size
    if getattr(m, "off", None):
        return size, (0, 0), b"", [], [], box
    src, pitch, view, layers = reg(0x20) * 4 % RAM, reg(0x30) * 4, b"", []
    wide = min(720, pitch // 2)
    if src and 640 <= pitch <= 8192:
        view = m.lines(src, wide * 2, 480, pitch)
    for n, at in ((1, 0xD0), (0, 0xA0)):                    # the bottom one first
        start = reg(at) * 4 % RAM
        if reg(at) and 80 <= reg(at + 0x10) <= 512:
            w = min(360, reg(at + 0x10) * 4)                # half the 720 columns of the picture; lines are 368 long in memory
            layers.append((palette(m, n), (w, 240, m.lines(start, w, 240, reg(at + 0x10) * 4))))
        elif reg(at) and 40 <= reg(at + 0x10) < 80:         # two pixels in a byte, the left one in the low half
            layers.append((small_palette(m), (368, 240, b"".join(NIBBLES[b] for b in m.lines(start, 184, 240, reg(at + 0x10) * 4)))))
    return size, (wide, 480), view, [d for _, d in layers], [c for c, _ in layers], box


def snapshot(m):
    """Copies of everything the output in use shows, for render(). Cheap enough to take many times a second."""
    if m.model["older display"]:
        return older_snapshot(m)
    W, H = m.model["panel"]
    h, pitch, size = 480, m.reg.get(VIDEO + 0x10, 0) * 4, (W, H)
    if m.reg.get(VIDEO, 0) in [m.reg.get(IMAGE + 0x80 + 4 * i, 0) for i in range(4)]:
        h = min(1080, m.reg.get(IMAGE + 0x10, 0) or 480)    # live view; its height depends on the output in use
    if pitch == 1920 * 2:
        h, size = 1080, (1280, 720)
    box = 0, 0, *size
    if m.reg.get(VIDEO + 0xF0, 0) == 0x12027F:              # the camera's own screen: 640 x 480 positions from (18, 8) on
        (x, w), (y, n) = ((m.reg.get(VIDEO + i, 0) >> 16, m.reg.get(VIDEO + i, 0) & 0xFFFF) for i in (0x30, 0x34))
        box = max(0, round((x - 18) * W / 640)), max(0, y - 8), min(W, round((x - 17 + w) * W / 640)), min(H, y - 9 + n)
    if min(box[2] - box[0], box[3] - box[1]) <= 0:
        box = 0, 0, *size
    # how many of the columns are shown: positions on the screen x horizontal step (0x400 = 1)
    wide = round(((m.reg.get(VIDEO + 0x30, 0) & 0xFFFF) + 1) * (m.reg.get(VIDEO + 0x38, 0) & 0xFFFF) / 0x400)
    wide = wide // 2 * 2 if 160 <= wide < pitch // 2 else pitch // 2
    src, view, layers = m.reg.get(VIDEO, 0) * 4 % RAM, b"", []
    if getattr(m, "off", None):
        return size, (0, 0), b"", [], [], box
    if src and 0 < pitch <= 8192:
        view = m.lines(src, wide * 2, h, pitch)
    for reg in OVERLAY:
        at = m.reg.get(reg, 0) * 4 % RAM
        if at:
            step, w, n = m.reg.get(reg + 0x10, 0) * 4, (m.reg.get(reg + 0x30, 0) & 0xFFFF) + 1, m.reg.get(reg + 0x34, 0) & 0xFFFF
            if not (step in range(160, 2049) and 160 <= w <= step and 120 <= n <= 1080):
                step, w, n = 640, 640, 480
            layers.append((w, n, m.lines(at, w, n, step)))
    return size, (wide, h), view, layers, [palette(m, i) for i in range(len(layers))], box


def render(shot):
    """What the output in use shows, as a picture: the camera's picture in its window, with both overlays stretched across everything.
    720x480 for the XZ-2's 3:2 panel, 640x480 for a 4:3 one; a television's 1920x1080 is reduced to 1280x720."""
    from PIL import Image
    size, (w, h), raw, layers, colours, box = shot
    view = Image.new("RGB", size)
    window = box[2] - box[0], box[3] - box[1]
    if raw and raw.count(0) != len(raw) and min(window) > 0:                  # memory not written yet would come out green
        planes = [Image.frombytes("L", wh, data) for wh, data in
                  (((w, h), raw[0::2]), ((w // 2, h), raw[1::4]), ((w // 2, h), raw[3::4]))]
        view.paste(Image.merge("YCbCr", [p.resize(window) for p in planes]).convert("RGB"), box[:2])
    for (w, h, data), table in zip(layers, colours):
        flat, alpha = [c for q in table for c in q[:3]], [q[3] for q in table]
        layer = Image.frombytes("P", (w, h), data)
        layer.putpalette(flat)
        view.paste(layer.convert("RGB").resize(size), (0, 0), layer.point(alpha, "L").resize(size))
    return view


def save_view(m, path):
    render(snapshot(m)).save(path)


def save_bmp(path, pixels, colours, width=640, height=480):
    """One 8-bit screen buffer."""
    pal = b"".join(bytes((b, g, r, 0)) for r, g, b, _ in colours)
    rows = b"".join(pixels[y * width:(y + 1) * width] for y in range(height - 1, -1, -1))
    head = struct.pack("<2sIHHI", b"BM", 1078 + len(rows), 0, 0, 1078)
    head += struct.pack("<IiiHHIIiiII", 40, width, height, 1, 8, 0, len(rows), 2835, 2835, 256, 0)
    with open(path, "wb") as f:
        f.write(head + pal + rows)


def set_up(camera, run=lambda m, ms: m.run(3600, until_ms=m.ms + ms), close=lambda m: None):
    """What a new owner does, as in the camera's table: switch on, choose English, set the date and home city. Then what the
    factory did with an XZ-2: Menu > Reset. Without it some settings are bare zeros (movies at 60 pictures a second and without sound,
    picture mode Vivid). camera() gives a camera that starts with what the one before left in its memories. True if it worked."""
    def off():
        m.press("power", m.ms + 1, 150)
        while not m.off and m.ms < 30000 and m.stop_reason == "time limit":
            run(m, 100)
        run(m, 2500)
        close(m)

    m = camera()
    for i, day in enumerate(m.model["set-up"]):
        if i:
            off()
            m = camera()
        for step in day.split():
            key, _, wait = step.partition(":")
            if key.isdigit():
                run(m, int(key))
            else:
                m.press(key, m.ms + 10)
                run(m, int(wait or 550))
    done = m.places["movie size"] is None or m.word(m.places["movie size"] & ~3) >> 8 * (m.places["movie size"] & 3) & 0xFF == 1
    off()
    clock = m.model["clock"]
    m.backup[clock["kept"][0]] |= clock["kept"][1]          # assumed: the chip's own "power was never lost" bit
    return done and bool(m.backup[clock["set"][0]] & clock["set"][1])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--seconds", type=float, default=60, help="real time to run (default 60)")
    ap.add_argument("--camera-ms", type=int, help="stop at this camera time instead, e.g. 4000")
    ap.add_argument("--period", type=int, default=20000, help="code blocks between timer ticks")
    ap.add_argument("--out", help="folder for report.json, mmio.csv, coverage.txt and screens")
    ap.add_argument("--ram", action="store_true", help="with --out, also save all 256 MB of RAM")
    ap.add_argument("--nd1", help="01_ND1 record from san_probe.py --split")
    ap.add_argument("--nd2", help="02_ND2 record")
    ap.add_argument("--start-mode", type=int, choices=range(15), metavar="0-14",
                    help="override the power-on reason passed to the main task (experimental)")
    ap.add_argument("--live", action="store_true", help="much faster, but no two runs are exactly the same")
    ap.add_argument("--no-card", action="store_true", help="empty card slot")
    ap.add_argument("--card", metavar="CARD", help="a new card, see xz2_card.py for the names, with -blank for one that is not formatted; "
                         "or an image file of a card. It is not changed, --out saves the files")
    ap.add_argument("--locked", action="store_true", help="the card's lock switch is on")
    ap.add_argument("--light", type=float, default=1500, help="scene brightness: 30 dark room, 1500 indoors (default), 40000 sun")
    ap.add_argument("--picture", metavar="FILE", help="photograph this image instead of the test chart, e.g. emu/scenes/bird.png")
    ap.add_argument("--jammed-lens", action="store_true", help="the zoom motor does not turn")
    ap.add_argument("--real-sensor", action="store_true", help="leave out the sensor stand-in")
    names = [*dict.fromkeys(n for c in san_models.MODELS for n in c["controls"]), "hdmi", "vf2", "vf3", "vf4", "vf-button"]
    ap.add_argument("--press", action="append", default=[], metavar="CONTROL@MS[+HOLD]", help="use a control at a camera time in ms, e.g. menu@3000, half@2000+4500 (repeatable). "
                         "Names: " + ", ".join(names) + "; also mode:0-9, dial:N, ring:N")
    a = ap.parse_args()
    presses = []
    for p in a.press:
        name, _, ms = p.partition("@")
        ms, _, held = ms.partition("+")
        kind, _, n = name.partition(":")
        n = int(n) if n.lstrip("-").isdigit() else None
        if not ms.isdigit() or held and not held.isdigit() or not (name in names or kind in ("dial", "ring") and n or kind == "mode" and n in range(10)):
            ap.error(f"--press {p}: expected CONTROL@MS or CONTROL@MS+HOLD, with one of {', '.join(names)}, mode:0-9, dial:N or ring:N")
        presses.append((kind, n, int(ms), int(held or 0)))
    if a.picture and not os.path.isfile(a.picture):
        ap.error(f"--picture {a.picture}: no such file")
    if a.card and a.card.removesuffix("-blank") not in xz2_card.CARDS and not os.path.isfile(a.card):
        ap.error(f"--card {a.card}: expected an image file or one of {', '.join(xz2_card.CARDS)}")
    if bool(a.nd1) != bool(a.nd2):
        ap.error("give both --nd1 and --nd2, or neither")
    with open(a.image, "rb") as f:
        image = f.read()
    model, nd = san_models.BY_PROGRAM.get(hashlib.sha256(image).hexdigest()), []
    if not model:                                           # an update file as downloaded
        import san_probe
        try:
            model, image, *nd = san_probe.load_update(a.image)
        except ValueError as e:
            sys.exit(str(e))
    elif a.nd1:
        for path, magic in ((a.nd1, b"321E"), (a.nd2, b"021E")):
            with open(path, "rb") as f:
                nd.append(f.read())
            if nd[-1][:4] != magic:
                sys.exit(f"{path} does not start with {magic.decode()}. Re-split with the current san_probe.py.")
    if presses and not nd:
        ap.error("--press needs --nd1 and --nd2")
    if nd:
        LabCamera.SCENE, LabCamera.PICTURE = a.light, a.picture
        first = LabCamera(image, *nd, period=a.period, card=blank_card(), live=a.live, model=model)
        until = time.time() + max(120, a.seconds)
        while first.ms < 8000 and time.time() < until and first.stop_reason == "time limit":     # settings are saved by then
            first.run(60, first.blocks + 1_000_000, until_ms=8000)
        print(f"first power-on     {first.ms} ms, {sum(x['op'] == 'write' for x in first.flash_log)} flash writes")
        card = None if a.no_card else blank_card() if not a.card else xz2_card.Disk.load(a.card) if os.path.isfile(a.card) else blank_card(a.card)
        if card:
            if a.card and not os.path.isfile(a.card) and a.card.removesuffix("-blank") not in model["cards"]:
                ap.error(f"the {model['name']} takes no {xz2_card.CARDS[a.card.removesuffix('-blank')][0]}. It takes {', '.join(model['cards'])}")
            card.locked = a.locked
        m = LabCamera(image, *nd, parts=first.parts, start_mode=a.start_mode, period=a.period,
                      card=card, live=a.live, lens=not a.jammed_lens, sensor=not a.real_sensor, model=model)
        for kind, n, ms, held in presses:
            if n is None:
                m.press(kind, ms, held)
            else:
                m.at(ms, getattr(m, {"dial": "turn"}.get(kind, kind)), n)
    else:
        m = XZ2(image, a.period, a.live, model=model)
    end = time.time() + a.seconds
    while not a.camera_ms and time.time() < end or a.camera_ms and m.ms < a.camera_ms:
        m.run(max(0.1, end - time.time()) if not a.camera_ms else 60, m.blocks + 40_000, a.camera_ms or float("inf"))
        if m.stop_reason != "time limit":
            break
    rep = m.report()
    rep["camera_ms"], rep["jpegs"], rep["flash_log"] = m.ms, m.jpegs, getattr(m, "flash_log", [])
    for k in ("stop", "blocks_run", "distinct_blocks", "timer_interrupts", "times_idle", "tasks_created",
              "tasks_started", "mmio_registers"):
        print(f"{k:18s} {rep[k]}")
    print(f"{'irq handlers':18s} {len(rep['irq_handlers'])}")
    print(f"{'camera time':18s} {m.ms} ms")
    print(f"{'stand-ins used':18s} {dict(getattr(m, 'standins', {}))}")
    print(f"{'jpegs':18s} {len(m.jpegs)} decoded, {len(m.encoded)} encoded")
    print(f"{'guessed polls':18s} {len(m.guessed)} places")
    if nd:
        if m.no_movies:
            print(f"{'movies':18s} not possible: python -m pip install -r requirements-movies.txt")
        if m.off:
            print(f"{'fell asleep' if m.left and m.left['asleep'] else 'switched off':18s} {m.off} ms")
        for ms, text in m.usb.log:
            print(f"{'USB':18s} {ms} ms  {text}")
        if m.tv.on:
            print(f"{'HDMI':18s} {m.tv.mode()}")
        if m.finder.model:
            print(f"{'viewfinder':18s} {m.finder.mode()}")
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, "report.json"), "w") as f:
            json.dump(rep, f, indent=1)
        with open(os.path.join(a.out, "mmio.csv"), "w") as f:
            f.write("register,first_access,first_pc,last_written\n")
            for r, (k, p) in sorted(m.first.items()):
                last = f"0x{m.reg[r]:X}" if r in m.reg else ""
                f.write(f"0x{r:08X},{k},0x{p:08X},{last}\n")
        with open(os.path.join(a.out, "coverage.txt"), "w") as f:
            f.writelines(f"0x{x:08X}\n" for x in sorted(m.seen))
        for s in SCREENS:
            px = ctypes.string_at(m.host + s, 640 * 480)
            if len(set(px)) > 1:
                fn = os.path.join(a.out, f"screen_{0x60000000 + s:08X}.bmp")
                save_bmp(fn, px, palette(m))
                print(f"{'drawn screen':18s} {fn}")
        if nd:
            try:
                fn = os.path.join(a.out, "view.png")
                save_view(m, fn)
                print(f"{'camera view':18s} {fn}")
            except ImportError:
                print("camera view        needs pillow: py -m pip install pillow")
        disks = {"card": m.card, "internal": m.internal.data, "usb": m.usb.disk} if nd else {}
        for folder, disk in disks.items():
            for name, data in (card_files(disk) if disk else {}).items():
                fn = os.path.join(a.out, folder, *name.split("/"))
                os.makedirs(os.path.dirname(fn), exist_ok=True)
                with open(fn, "wb") as f:
                    f.write(data)
                print(f"{'copied over USB' if folder == 'usb' else 'saved by camera':18s} {fn}  ({len(data):,} bytes)")
        for ms, rate, channels, data in getattr(m, "sounds", []):
            fn = os.path.join(a.out, "sound", f"{ms:06d}ms.wav")
            os.makedirs(os.path.dirname(fn), exist_ok=True)
            with wave.open(fn, "wb") as f:
                f.setnchannels(channels)
                f.setsampwidth(2)
                f.setframerate(rate)
                f.writeframes(bytes(data))
            print(f"{'sound played':18s} {fn}  ({len(data) / 2 / channels / rate:.2f} s, {rate} Hz, {('mono', 'stereo')[channels - 1]})")
        if a.ram:
            with open(os.path.join(a.out, "ram.bin"), "wb") as f:
                f.write(memoryview(m.ram))
    return m


if __name__ == "__main__":
    main()
