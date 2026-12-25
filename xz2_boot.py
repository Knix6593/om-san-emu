#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""xz2_boot.py - runs the Olympus XZ-2 v1.3 main program (00_MAIN_00000000.bin) in Unicorn.

    py -m pip install unicorn pillow
    py xz2_boot.py 00_MAIN_00000000.bin --nd1 01_ND1_00B95DBC.bin --nd2 02_ND2_02516A1C.bin --camera-ms 4000 --out boot_out

With both flash records it reaches the shooting screen. A blank virtual camera is powered on once so the
firmware writes its own factory defaults, then booted again for real. Without them it ends at "NO NAND".

Take a photo (hold half-press for autofocus, then full press), then play it back. The mode dial starts at P:

    ... --camera-ms 11000 --press half@2000+2500 --press shutter@4200+300 --press play@7500 --out shot

Files the firmware saves are copied to shot/card/ (or shot/internal/ with --no-card), every sound it plays to
shot/sound/. view.png is what the screen in use shows at the end. Cables are plugged in like buttons, and stay in
unless a time is given:

    --press usb@8000        a virtual computer finds the camera and copies its files to shot/usb/
    --press hdmi@8000       a 1080i television on the HDMI socket: the camera changes to playback
    --press av@8000         the analogue video cable
    --press vf4@3000        a viewfinder on the accessory port (vf2, vf3 or vf4); vf-button switches to it and back

This is a lab, not a camera, and a good run here says nothing about whether a file is safe to flash.
Nothing is written to the firmware files or to any device.

MODELLED from the firmware's own drivers: interrupt controller, six timers, memory-fill and copy engines, JPEG
encoder and decoder (need pillow), resizer and image-processor completion, sensor timing generator, buttons, mode
dial, rear dial, front ring, zoom motor with encoder, end stops and vane, focus home sensor, audio engine, USB device
controller, HDMI hot-plug and EDID bus, input clock, general-purpose pins, second-processor mailbox, clock-chip link,
display pointers and palette, flash partitions and internal memory (at the firmware's read/write calls, not the
OneNAND chip itself), CP15 TCM registers, IRQ/SWI entry, wait-for-interrupt.

STAND-INS, which invent what the camera sees:
  sensor  frame timing, an even scene of --light brightness that is sharpest at one focus position, and a drawn test chart in
          place of live view and of the developed photo                  --real-sensor -> live view never starts
  card    a blank 256 MB FAT16 card at the firmware's block read/write calls; the file system is the firmware's own
                                                                         --no-card     -> internal memory
  microphone  a 440 Hz tone
  television, computer, viewfinder   see above; the viewfinder answers at the firmware's I2C read/write calls
  The zoom motor's speed and far end stop are guesses.                   --jammed-lens -> "Zoom Error"

NOT MODELLED: movie encoding (REC shows, nothing is saved), raw development, HDMI copy protection, printing, writing
to the camera over USB, remote cable, wireless flash.

GUESSED: sensor-ADC readings (battery full, everything else mid-scale), TCM size, 60 Hz panel, 72 MHz sensor clock,
tick rate (one per --period code blocks, not real time), and every other register, which reads back the last value
written. A register polled over 64 times from one place (4096 if the firmware wrote it) gets made-up changing
values; those are the "guessed polls".
"""
import argparse
import collections
import ctypes
import functools
import hashlib
import json
import math
import os
import struct
import sys
import threading
import time
import wave

from unicorn import UC_ARCH_ARM, UC_HOOK_BLOCK, UC_HOOK_CODE, UC_HOOK_INTR, UC_HOOK_MEM_UNMAPPED
from unicorn import UC_MODE_ARM, UC_PROT_ALL, Uc, UcError
from unicorn import arm_const as A

SHA256 = "1552da3c0bb3d829a23f7c17426673e86fcaf33bee0cc714db9a1b6fac38479d"   # v1.3 main record
RAM = 0x10000000                       # 256 MB, seen at 0x0, 0x40000000 (uncached) and 0x60000000
INTC, FILL = 0xE1E00000, 0xF0030000
TIMERS, TICKS_MS = 0xE1E01000, 12000   # six timers, 0x10 apart, 12 MHz: +0 control (bits 31:8 period, bit 1 ended), +4 count, +8 run
IRQ_TABLE = 0x6FDFF004                 # 128 x {handler, flags}
CRE_TSK, STA_TSK, WFI, GET_TIME, DELAY = 0x3CF0, 0x3FA0, 0xBEC, 0x6F44, 0x4CF0
TICK_IRQ, VSYNC_IRQ, NO_IRQ = 4, 24, 0x1F
INPUTS, PINS = 0x80000000, 0xF0080000                    # buttons, clock, power; general-purpose pins
JPEG, CODEC, JPEG_IRQ = 0xF01B0000, 0xE0800000, 30
COPY, COPY_IRQ = 0xF0160000, 51
FIELD_IRQS = (25, 26)                                    # palette and overlay updates, tied to the panel refresh
INPUT_CLOCK = 512                                        # Hz, 7-bit counter in 0x80000144 (51 counts = 0.1 s)
BUTTONS, SWITCHES = INPUTS + 0x310, INPUTS + 0x314       # both active low
CONTROLS = {                                             # name: (register or pin port, bit)
    "ok": (BUTTONS, 0), "down": (BUTTONS, 1), "left": (BUTTONS, 5), "menu": (BUTTONS, 6), "play": (BUTTONS, 10),
    "up": (BUTTONS, 11), "info": (BUTTONS, 15), "right": (BUTTONS, 16), "movie": (BUTTONS, 20),
    "tele": (BUTTONS, 21), "wide": (BUTTONS, 22),
    "usb": (SWITCHES, 1), "power": (SWITCHES, 2), "shutter": (SWITCHES, 3), "half": (SWITCHES, 4),
    "fn1": (SWITCHES, 8), "fn2": (SWITCHES, 7), "lever": (SWITCHES, 14),
    "av": (2, 14), "flash-up": (2, 0), "bit9": (SWITCHES, 9)}
PLUGS = ("usb", "hdmi", "av", "vf2", "vf3", "vf4")       # stay connected unless a time is given
MODE_LEVELS = (0xF2, 0xD8, 0xBF, 0xA5, 0x8B, 0x72, 0x59, 0x40, 0x27, 0x0D)       # mid-points of the dial's ladder
I2C = 0xE1100000                                         # as Samsung's S3C block: +0 control, +4 start/stop, +0xC data
CLOCK = INPUTS + 0x80                                    # date and time: +0 new value, +4 now, +0xC bits 0-1 set; seconds since 1970
STATS = 0xF0050000                                       # metering: grids of contrast and brightness, written to RAM
ENGINE, ENGINE_IRQ = 0xF0180000, 28                      # image processor: 8 channels, one hex digit each
RESIZER, RESIZER_IRQ = 0xF01A0000, 29
TIMING = 0xF0100000                                      # sensor timing generator
ZOOM_MOTOR, ZOOM_IRQ = 0xF0090000, 17                    # DC motor drive; position is counted from its encoder pulses
AUDIO, AUDIO_IRQ = 0xF0150000, 38                          # plays a ring of sound from RAM; DAC and amplifier at +0x1000
AUDIO_CLOCKS = {0x2D: 44100, 0x31: 48000, 0x41: 32000, 0x40: 31488}                 # clock divider in 0xF0000020 -> base rate
USB, USB_IRQS = 0xE1000000, (52, 55, 59)                  # Synopsys DesignWare core, device side
HDMI, HDMI_IRQ, DDC = 0xF0194000, 126, 0xF00B1A4C        # layout as Samsung's S5P transmitter; the TV's bit-banged I2C bus
RING, RING_IRQS = 0xF01502F0, (100, 101)                 # two-phase encoder, bits 0 and 16
PALETTES = 0x6FE0A898                                    # RAM addresses of the current 256-colour tables
IMAGE, VIDEO = 0xF0180300, 0xF0190070                    # image-processor output; display's live-view buffers
OVERLAY = (0xF0190130, 0xF0190250)                       # display's two 8-bit overlays, bottom one first
SCREENS = (0xF00000, 0xF4B000, 0xF96000, 0xFE1000)       # 640x480, 8-bit palette index
IO = ((0x10000000, 0x30000000), (0x70000000, 0x20000000), (0xA0000000, 0x10000000), (0xC0000000, 0x3FFFF000))


def from_ycbycr(raw, w, h, tables):
    """A 4:2:2 JPEG made with the given quantisation tables (zigzag order, as in the file)."""
    import io
    from PIL import Image
    planes = [Image.frombytes("L", (w, h), raw[0::2])] + \
             [Image.frombytes("L", (w // 2, h), raw[i::4]).resize((w, h), Image.NEAREST) for i in (1, 3)]
    out = io.BytesIO()
    natural = [[t[ZIGZAG.index(i)] or 1 for i in range(64)] for t in tables]
    Image.merge("YCbCr", planes).save(out, "JPEG", qtables=natural, subsampling="4:2:2")
    data, at, parts = out.getvalue(), 2, collections.defaultdict(bytes)
    while data[at + 1] != 0xDA:
        n = int.from_bytes(data[at + 2:at + 4], "big")
        parts[data[at + 1]] += data[at + 4:at + 2 + n]
        at += 2 + n
    # The hardware's header is 589 bytes, with one table segment of each kind: the firmware overwrites exactly that many.
    return b"\xff\xd8" + b"".join(b"\xff" + bytes((k,)) + struct.pack(">H", len(parts[k]) + 2) + parts[k]
                                   for k in (0xDB, 0xC4, 0xC0)) + data[at:]


ZIGZAG = sorted(range(64), key=lambda i: (i // 8 + i % 8, i // 8 if (i // 8 + i % 8) % 2 else i % 8))


def resize_ycbycr(raw, size, new):
    from PIL import Image
    (w, h), (nw, nh) = size, new
    y, cb, cr = (Image.frombytes("L", wh, raw[i::step]).resize(to, Image.BILINEAR) for wh, i, step, to in
                 (((w, h), 0, 2, (nw, nh)), ((w // 2, h), 1, 4, (nw // 2, nh)), ((w // 2, h), 3, 4, (nw // 2, nh))))
    out = bytearray(2 * nw * nh)
    out[0::2], out[1::4], out[3::4] = y.tobytes(), cb.tobytes(), cr.tobytes()
    return bytes(out)


def to_ycbycr(jpeg, w, h):
    from io import BytesIO
    from PIL import Image
    y, cb, cr = Image.open(BytesIO(jpeg)).convert("YCbCr").resize((w, h)).split()
    out = bytearray(2 * w * h)
    out[0::2] = y.tobytes()
    out[1::4] = cb.tobytes()[0::2]
    out[3::4] = cr.tobytes()[1::2]
    return bytes(out)


class LiveUc:
    """Unicorn that keeps time by the PC's clock. A camera millisecond ends when the emulated processor has had TICK seconds
    to itself; time spent in this script (hardware accesses, pictures) does not count, so a slow PC gives a slow camera
    and not one that runs out of time. When a millisecond is up, the next hardware access or hook ends the run instead of
    doing its work; Unicorn then repeats that instruction when the run goes on. In stretches without any, a second thread ends
    the run. It must not do so while an access is being handled, which would then be carried out twice: busy tells it."""
    TICK, QUIET, SPEED = 0.001, 0.0003, None

    def __init__(self, *a):
        if LiveUc.SPEED is None:
            LiveUc.SPEED = 0
            LiveUc.SPEED = calibrate()
        self.uc = Uc(*a)
        self.cost = [0.0, 0.0, 0.0, 0, 0]                   # seconds running, handling accesses, over time; accesses, runs
        self.due, self.left, self.seen, self.busy, self.going = float("inf"), self.TICK, 0.0, True, True

    def _gate(self, fn, late):
        clock, cost = time.perf_counter, self.cost

        def gated(*a):
            self.busy = True                                # before looking at the clock, or the watchdog could slip in between
            t = clock()
            if t > self.due:
                self.due = float("inf")
                self.left = 0
                self.uc.emu_stop()
                return late
            self.seen = t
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
        self.uc.mmio_map(base, size, self._gate(read, 0), read_data, self._gate(write, None), write_data)

    def hook_add(self, kind, fn, *a):
        return self.uc.hook_add(kind, self._gate(fn, None) if kind == UC_HOOK_CODE else fn, *a)

    def used(self):
        """Processor time used in this millisecond, up to the access being handled."""
        return self.TICK - (self.left if self.due == float("inf") else max(0.0, self.due - self.seen))

    def new_tick(self):
        self.left = self.TICK

    def emu_start(self, *a):
        t = time.perf_counter()
        self.due, self.busy = t + self.left, False
        try:
            self.uc.emu_start(*a)
        finally:
            self.busy, end = True, time.perf_counter()
            if self.left:
                self.left = max(1e-6, self.due - end)
                self.cost[2] += max(0.0, end - self.due)
            self.due = float("inf")
            self.cost[0] += end - t
            self.cost[4] += 1

    def watch(self):
        while self.going:
            time.sleep(0.0005)
            if not self.busy and time.perf_counter() > self.due + self.QUIET:
                self.uc.emu_stop()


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
    uc.mem_map(0, 0x2000)
    uc.mem_write(0, bytes.fromhex(code))                    # reads a register, then goes 100 times through memory
    uc.mmio_map(0xF0000000, 0x1000, read, None, lambda *_: None, None)
    best = 0
    for n in range(12):                                     # the best of a few, as the PC may be busy with something else
        seen[1], t = 0.0, clock()
        uc.emu_start(8 if n else 0, 0xFFFFFFF0)
        best = max(best, rounds / 1000 / (clock() - t - seen[1]))
    LiveUc.TICK = max(0.0003, min(0.01, ENOUGH * REFERENCE / max(1, best)))
    return best


class XZ2:
    def __init__(self, image, period=20000, live=False):
        uc = self.uc = (LiveUc if live else Uc)(UC_ARCH_ARM, UC_MODE_ARM)
        self.live = live                                    # about real-time speed, but no two runs are exactly the same
        uc.ctl_set_cpu_model(A.UC_CPU_ARM_946)
        self.at_pc = quick_pc(uc)
        self.ram = (ctypes.c_char * RAM)()
        self.host = ctypes.addressof(self.ram)
        for a in (0, 0x40000000, 0x60000000):
            uc.mem_map_ptr(a, RAM, UC_PROT_ALL, self.host)
        ctypes.memmove(self.host, image, len(image))
        uc.mem_map(0x90000000, 0x100000)          # second core's code window
        uc.mem_map(0xB0000000, 0x100000)          # data TCM, placed there by CP15 c9
        for base, size in IO:
            uc.mmio_map(base, size, self._read, base, self._write, base)
        self.period, self.next, self.blocks = period, period, 0
        self.reg, self.first, self.repeat, self.guessed = {}, {}, {}, collections.Counter()
        self.shot = False                                   # shape of the picture being saved, once known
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
            0xF0100598: lambda: self.reg.get(0xF0100598, 0) & ~0x3FF0000 | self.line() << 16,
            0xF010059C: lambda: self.line() << 16,
            STATS + 0xF4: lambda: self.reg.get(STATS + 0xC0, 0), STATS + 0xFC: lambda: self.reg.get(STATS + 0xD0, 0)})
        self.exposed, self.pictures, self.decoded = 0, {}, None
        self.done, self.jobs = {ENGINE: 0, RESIZER: 0}, []  # finished channels; (ms, block) still running
        self.frame_t0, self.frames = 0, 0                   # above: long exposures always read as on their last frame
        self.jpegs, self.copies, self.encoded, self.photos, self.scaled = [], 0, [], [], []
        self.i2c, self.i2c_chip, self.i2c_at, self.backup = "idle", 0, 0, bytearray(256)        # chip at 0x30: remembers
        self.clock = 1356998400                             # date and time at power-on: 1 January 2013, always the same
        self.dial = 0                                       # rear-dial counts not yet read
        self.pins = [0xFFFFFFFF] * 16
        self.pins[5] &= ~(1 << 10)                          # high here means "never sleep"
        self.pending, self.irqs, self.idle, self.swi = 0, collections.Counter(), 0, 0
        self.tasks, self.started, self.fills, self.seen = {}, [], [], {}
        self.bad, self.why, self.stop_reason, self.pc = None, None, "time limit", 0
        if live:
            threading.Thread(target=uc.watch, daemon=True).start()
            for at in (GET_TIME, DELAY):                    # waiting loops call these: places to stop
                uc.hook_add(UC_HOOK_CODE, lambda *_: None, None, at, at)
        else:
            uc.hook_add(UC_HOOK_BLOCK, self._block)
        uc.hook_add(UC_HOOK_INTR, self._exception)
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._unmapped)
        for at, fn in ((WFI, self._wfi), (CRE_TSK, self._cre), (STA_TSK, self._sta)):
            uc.hook_add(UC_HOOK_CODE, fn, None, at, at)

    def set_date(self, seconds, chip=None):
        """Before the start: what the clock chip reads. seconds since 1970, local time; chip: its earlier contents."""
        if chip is not None:
            self.backup = chip
        t = time.gmtime(seconds)
        self.backup[0xB:0x11] = bytes((t.tm_sec, t.tm_min, t.tm_hour, t.tm_mday, t.tm_mon << 3, t.tm_year - 2000))
        self.clock = seconds

    # helpers
    def r(self, n):
        return self.uc.reg_read(A.UC_ARM_REG_R0 + n)

    def lr(self):
        return self.uc.reg_read(A.UC_ARM_REG_LR)

    def word(self, a):
        return struct.unpack("<I", self.uc.mem_read(a, 4))[0]

    # interrupt controller
    def enabled(self):
        return sum(self.reg.get(INTC + 0x24 + 4 * i, 0) << 32 * i for i in range(4))

    def active(self):
        p = self.pending & self.enabled()
        return next((i for i in range(128) if p >> i & 1), NO_IRQ)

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

    def frame_ticks(self):
        """Length of one sensor frame in 12 MHz ticks: (lines) x (clocks per line) at an assumed 72 MHz."""
        lines = (self.reg.get(TIMING + 0x20, 0) >> 16 & 0x1FFF) + 1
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
        lines = (self.reg.get(TIMING + 0x20, 0) >> 16 & 0x1FFF) + 1
        clocks = (self.reg.get(TIMING + 4, 0) & 0x3FFF) + 1
        at = min(max(0, self.now() - self.frame_t0) / self.frame_ticks(), 0.99999) * lines
        return int(at) << 16 | int(at % 1 * clocks)

    # memory-mapped I/O
    def _read(self, uc, off, size, base):
        a, mask = base + off, (1 << 8 * size) - 1
        if a not in self.first:
            self.first[a] = "r", self.at_pc()
        if a == INTC:
            return self.active()
        if a in self.fixed:
            v = self.fixed[a]
            return (v() if callable(v) else v) & mask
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
        if a == INPUTS + 0x144:
            t = self.ms * INPUT_CLOCK // 1000
            return (t % 128 << 16 | min(t, 0xFF)) & mask
        if a == I2C + 0xC and self.i2c == "read":
            self.i2c_at = (self.i2c_at + 1) % 256
            return self.backup[self.i2c_at - 1] if self.i2c_chip == 0x30 else 0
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
        key = self.at_pc(), a                               # not understood: if the firmware seems to wait for it, try values
        n, last = self.repeat.get(key, (0, 0))
        n = n + 1 if self.ms - last < 5 else 1              # reading it once per frame is not waiting
        self.repeat[key] = n, self.ms
        if n <= 64:
            return 0
        self.guessed[key] += 1
        return (0xFFFFFFFF, 0, n, 0)[(n // 8) % 4] & mask

    def _write(self, uc, off, size, v, base):
        a = base + off
        if a not in self.first:
            self.first[a] = "w", self.at_pc()
        if INTC + 4 <= a < INTC + 0x14 and size == 4:       # write 0 to a bit = acknowledge
            self.pending &= ~((~v & 0xFFFFFFFF) << 8 * (a - INTC - 4))
        elif TIMERS <= a < TIMERS + 0x60 and not a & 3:
            n, field = (a - TIMERS) >> 4, a & 15
            if field == 8:
                self.t0[n], self.laps[n] = (self.now(), 0) if v & 1 else (None, 0)
            elif field == 0 and not v & 2:
                self.laps[n] = self.timer(n)[1]
        elif a == CODEC + 4 and v == 1:                     # start: mode bit 3 set = decode
            self._jpeg() if self.reg.get(CODEC, 0) & 8 else self._encode()
        elif a == COPY + 4 and v == 1 and self.reg.get(COPY) in (0xE, 0xF):
            src, dst = (self.reg.get(COPY + i, 0) * 4 % RAM for i in (0x10, 0x14))
            n = self.reg.get(COPY + 0xE0, 0) * 4
            if max(src, dst) + n <= RAM:
                ctypes.memmove(self.host + dst, self.host + src, n)
                self.copies += 1
            self.pending |= 1 << COPY_IRQ
        elif a == ENGINE + 0x18:                    # writing 0 to a bit clears it
            self.done[ENGINE] &= v
        elif a == RESIZER + 0x28:
            self.done[RESIZER] &= v
        elif ENGINE <= a < ENGINE + 0x10 and v:
            self.jobs.append((self.ms + 2, ENGINE))
        elif a == ENGINE + 0x20 and v or a == JPEG + 0x10 and v and self.reg.get(JPEG + 0x14):
            # software trigger, or the decoder told to go on: the resizer takes the next band of lines
            self.jobs += [(self.ms + 1, ENGINE), (self.ms + 1, RESIZER)]
        elif RESIZER <= a < RESIZER + 0x10 and v:
            self.done[RESIZER] = 0
            self.jobs.append((self.ms + 2, RESIZER))
        elif a == I2C + 4 and v & 0x20:             # start: the byte waiting in +0xC is the address
            self.i2c_chip, self.i2c = self.reg.get(I2C + 0xC, 0) & 0xFE, "register" if v & 0x40 else "read"
        elif a == I2C + 4 and v & 0xF0 in (0x80, 0xC0):
            self.i2c = "idle"
        elif a == I2C + 0xC and self.i2c == "register":
            self.i2c, self.i2c_at = "write", v & 0xFF
        elif a == I2C + 0xC and self.i2c == "write":
            if self.i2c_chip == 0x30:
                self.backup[self.i2c_at] = v & 0xFF
            self.i2c_at = (self.i2c_at + 1) % 256
        elif a == CLOCK + 0xC and v & 3 == 3:       # set the clock to the value in +0
            self.clock = self.reg.get(CLOCK, 0) - self.ms / 1000
        elif a == INPUTS + 0x140:                   # clock block: low byte starts a counter, next byte stops it
            run = self.reg.get(INPUTS + 0x324, 0)
            self.reg[INPUTS + 0x324] = (run | (v & 0xFF) << 16) & ~((v >> 8 & 0xFF) << 16)
        elif a == INPUTS + 0x1C0:                   # rear-dial counter: bit 0 = take a reading, then recentre
            v = v & 0xFF00FFFE | (0x7F + self.dial & 0xFF) << 16
            self.dial = 0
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
                if any(0 <= dst - to < pitch for to in pic["to"]):              # a later column of the same picture
                    continue
                pic["to"].append(dst)
                size = min(pitch // 2, round(h * pic["size"][0] / pic["size"][1] / 16) * 16), h
                if size[0] < 16:                            # not a picture
                    continue
                out = resize_ycbycr(pic["pixels"], pic["size"], size)
                for y in range(h):
                    ctypes.memmove(self.host + dst + y * pitch, out[y * size[0] * 2:(y + 1) * size[0] * 2], size[0] * 2)
                self.picture(dst, size, out)

    def near(self, src):
        """The known picture at an address; filters start reading a few lines early."""
        at = min(self.pictures, key=lambda at: abs(src - at), default=None)
        return None if at is None or abs(src - at) > 16 * self.pictures[at]["size"][0] else self.pictures[at]

    def picture(self, at, size, pixels):
        """Remember a whole picture in RAM, so that the resizer can read it."""
        self.pictures[at] = {"size": size, "pixels": pixels, "to": []}
        self.scaled.append((self.ms, hex(at), size))

    def _encode(self):
        """Hardware JPEG encoder: Y Cb Y Cr pixels in, a complete file out, its length in three byte registers."""
        src, dst = (self.reg.get(JPEG + 4 * i, 0) * 4 % RAM for i in (0, 1))
        w, h, pitch = (self.reg.get(JPEG + i, 0) for i in (0x20, 0x24, 0x40))
        tables = [[b for i in range(16) for b in struct.pack(">I", self.reg.get(CODEC + t + 4 * i, 0))] for t in (0x100, 0x140)]
        note, data = {"ms": self.ms, "src": hex(src), "dst": hex(dst), "size": f"{w}x{h}", "bytes": 0}, b""
        self.encoded.append(note)
        try:
            data = from_ycbycr(b"".join(ctypes.string_at(self.host + src + y * pitch * 4, w * 2) for y in range(h)), w, h, tables)
            ctypes.memmove(self.host + dst, data, len(data))
            note["bytes"] = len(data)
            if h > 8:                                       # 8-line strips are only size estimates
                self.on_encoded(data, w, h)
        except Exception as e:
            note["why"] = str(e)
        for i, shift in enumerate((16, 8, 0)):
            self.reg[CODEC + 0x2C + 4 * i] = len(data) >> shift & 0xFF
        self.reg[JPEG + 0xA0], self.reg[JPEG + 0xB0] = 1, 0
        self.pending |= 1 << JPEG_IRQ

    def on_encoded(self, data, w, h):
        self.photos.append((w, h, data))

    def _jpeg(self):
        """Hardware JPEG decoder: read the file from RAM, write Y Cb Y Cr pixels, raise the interrupt."""
        dst, src = (self.reg.get(JPEG + 4 * i, 0) * 4 % RAM for i in (0, 1))
        w, h, pitch = (self.reg.get(JPEG + i, 0) for i in (0x20, 0x24, 0x40))
        note = {"ms": self.ms, "src": hex(src), "dst": hex(dst), "size": f"{w}x{h}", "ok": False}
        self.jpegs.append(note)
        try:
            data = ctypes.string_at(self.host + src, min(RAM - src, 4 << 20))
            self.on_jpeg(data[:data.find(b"\xff\xd9") + 2])
            line = to_ycbycr(data, w, h)
            self.picture(dst, (w, h), line)
            self.decoded = self.ms
            if dst + h * pitch * 4 <= RAM:                  # otherwise a ring of lines, read by the resizer as it goes
                for y in range(h):
                    ctypes.memmove(self.host + dst + y * pitch * 4, line[y * w * 2:(y + 1) * w * 2], w * 2)
            note["ok"] = True
        except Exception as e:
            note["why"] = str(e)
        self.pending |= 1 << JPEG_IRQ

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
        return vector

    def run(self, seconds, max_blocks=0, until_ms=float("inf")):
        t, uc, pc = time.time(), self.uc, self.pc
        while time.time() - t < seconds and self.ms < until_ms and not (max_blocks and self.blocks >= max_blocks):
            self.why = None
            try:
                uc.emu_start(pc, 0xFFFFFFF0)
            except UcError as e:
                pc = uc.reg_read(A.UC_ARM_REG_PC)
                op = self.word(pc) if pc < RAM else 0
                if op & 0xFFFF0FFF == 0xEE100F50:           # TCM size register: 4 KB + 4 KB assumed
                    uc.reg_write(A.UC_ARM_REG_R0 + (op >> 12 & 15), 3 << 18 | 3 << 6)
                    pc += 4
                    continue
                if op & 0xFFFF0FFF == 0xEE090F11:           # TCM placement: already mapped above
                    pc += 4
                    continue
                self.stop_reason = f"{e} at 0x{pc:08X}" + (f", address 0x{self.bad[0]:08X}" if self.bad else "")
                break
            pc = uc.reg_read(A.UC_ARM_REG_PC)
            if self.why == ("exception", 2):
                self.swi += 1
                pc = self._enter(0x13, 0x08, pc)
            elif self.live and self.why is None and uc.left > uc.TICK / 10:
                continue                                    # a late stop meant for the run before
            elif self.why in ("tick", "wfi") or self.live and self.why is None:
                if self.live:
                    uc.new_tick()
                if self.why == "wfi":
                    pc = WFI + 4
                self.pending |= 1 << TICK_IRQ
                self.ms += 1
                self.waits = 0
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
                for j in [j for j in self.jobs if j[0] <= self.ms]:
                    self.jobs.remove(j)
                    self.finish(j[1])
                self.every_ms()
                n = self.active()
                if n != NO_IRQ and not uc.reg_read(A.UC_ARM_REG_CPSR) & 0x80:
                    self.irqs[n] += 1
                    pc = self._enter(0x12, 0x18, pc + 4)
            else:
                self.stop_reason = f"stopped at 0x{pc:08X}: {self.why}"
                break
        self.pc = pc

    def report(self):
        blocks = collections.Counter(a >> 16 for a in self.first)
        on = self.enabled()
        handlers = {i: {"handler": hex(h), "enabled": bool(on >> i & 1)}
                    for i in range(128) if (h := self.word(IRQ_TABLE + 8 * i))}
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


class Camera(XZ2):
    """XZ2 plus flash. Partition codes are the firmware's; sizes other than 0x67's 0x1C0 are assumed."""
    SECTORS = {0x64: 0x6000, 0x65: 0x100, 0x66: 0x8000, 0x67: 0x200, 0x68: 0x100, 0x69: 0x40000,
               0x6A: 0x100, 0x6B: 0x100, 0x6C: 0x100, 0x6D: 0x100}
    ND1_AT, ND2_AT = 0xA000, 0x18600                        # sectors in partition 0x69, from table 0xB955F8
    READ, WRITE, SIZE, IOCTL = 0xB5FC, 0xB64C, 0xB724, 0xB794
    OTHER = (0xB2B8, 0xB30C, 0xB350, 0xB504, 0xB54C, 0xB5A4, 0xB69C, 0xB764)    # open, close, sync...
    CAL, FACTORY = 0x6FFBF000, 0x6FF7F000                   # copies the boot loader leaves in RAM

    def __init__(self, image, nd1, nd2, parts=None, start_mode=None, **kw):
        super().__init__(image, **kw)
        if parts is None:
            parts = {p: bytearray(b"\xff") * (n * 512) for p, n in self.SECTORS.items()}
            for at, data in ((self.ND1_AT, nd1), (self.ND2_AT, nd2)):
                parts[0x69][at * 512:at * 512 + len(data)] = data
            parts[0x68][0x1F800:0x1F808] = struct.pack("<4sI", b"NAND", 1)
        self.parts, self.flash_log, self.start_mode = parts, [], start_mode
        self.uc.mem_write(self.CAL, bytes(parts[0x68]))
        self.uc.mem_write(self.CAL + 0x20000, bytes(parts[0x6C]))
        self.uc.mem_write(self.FACTORY, bytes(parts[0x67][:0x1C0 * 512]))
        for at in (self.READ, self.WRITE, self.SIZE, self.IOCTL) + self.OTHER:
            self.uc.hook_add(UC_HOOK_CODE, self._flash, None, at, at)
        if start_mode is not None:
            self.uc.hook_add(UC_HOOK_CODE, self._start, None, 0x4C7E40, 0x4C7E40)

    def _start(self, uc, a, size, _):
        if self.start_mode is not None:                     # first message to the main task only
            uc.mem_write(self.r(0) + 2, bytes((1, self.start_mode)))
            self.start_mode = None

    def _flash(self, uc, at, size, _):
        dev, part, start, count = (self.r(i) for i in range(4))
        if dev not in (0x62, 0x63):
            return
        ok = 1
        if at in (self.READ, self.WRITE):
            buf, data = self.word(uc.reg_read(A.UC_ARM_REG_SP)), self.parts.get(part)
            lo, hi = start * 512, (start + count) * 512
            ok = int(data is not None and hi <= len(data))
            if ok and at == self.READ:
                uc.mem_write(buf, bytes(data[lo:hi]))
            elif ok:
                data[lo:hi] = uc.mem_read(buf, hi - lo)
            self.flash_log.append({"ms": self.ms, "op": "read" if at == self.READ else "write", "ok": bool(ok),
                                   "partition": hex(part), "sector": hex(start), "count": count})
        elif at == self.SIZE:
            uc.mem_write(start, struct.pack("<I", self.SECTORS.get(part, 0)))
        elif at == self.IOCTL and part in (0x2001, 0x2003):  # sector size; address of the preloaded copy
            uc.mem_write(start, struct.pack("<I", 512 if part == 0x2001 else self.CAL))
        uc.reg_write(A.UC_ARM_REG_R0, ok)
        uc.reg_write(A.UC_ARM_REG_PC, self.lr())


class Store:
    """A block device at the firmware's lowest read/write calls: r0 sector, r1 count, r2 buffer. 1 = success."""
    def __init__(self, m, name, data, sectors):
        self.m, self.name, self.data, self.sectors, self.log = m, name, data, sectors, []

    def _span(self):
        lo, n = self.m.r(0), self.m.r(1)
        self.log.append((self.m.ms, lo, n))
        return slice(lo * 512, (lo + n) * 512) if lo + n <= self.sectors else None

    def read(self):
        span = self._span()
        if span:
            self.m.uc.mem_write(self.m.r(2), bytes(self.data[span]))
        return 1 if span else -10

    def write(self):
        span = self._span()
        if span:
            self.data[span] = bytes(self.m.uc.mem_read(self.m.r(2), span.stop - span.start))
        return 1 if span else -10

    def fill(self):
        """One sector's worth of data, repeated."""
        span = self._span()
        if span:
            self.data[span] = bytes(self.m.uc.mem_read(self.m.r(2), 512)) * self.m.r(1)
        return 1 if span else -10

    def size(self):
        self.m.uc.mem_write(self.m.r(0), struct.pack("<I", self.sectors))
        return 1

    def info(self):
        op, at = self.m.r(0), self.m.r(1)
        value = {0x100: bytes(8), 0x101: struct.pack("<I", 0x100), 0x103: b"\x00XZXZ2LAB" + bytes(7),
                 0x10F: struct.pack("<I", 8192)}.get(op, bytes(4))      # identity, plain SD type, erase unit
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
        self.disk = disk = bytearray((last + 1) * block)
        self.say(f"disk {name[8:32].decode('latin-1').strip()}, {len(disk) >> 20} MB")

        def fetch(at, count):
            for a in range(at, at + count, 64):
                n = min(64, at + count - a)
                data, status = yield from self.scsi([0x28, 0, *struct.pack(">IBH", a, 0, n), 0], n * 512)
                if status or len(data or b"") != n * 512:
                    return self.say(f"read error at sector {a}")
                disk[a * 512:(a + n) * 512] = data

        yield from fetch(0, 1)
        start = struct.unpack_from("<I", disk, 454)[0]
        yield from fetch(start, 1)
        boot = start * 512
        if disk[boot + 54:boot + 58] != b"FAT1":
            return self.say("no FAT12 or FAT16 volume on it")
        per, reserved, fats, entries = struct.unpack_from("<BHBH", disk, boot + 13)
        size = struct.unpack_from("<H", disk, boot + 22)[0]
        head = reserved + fats * size + entries // 16
        yield from fetch(start, head)
        table = disk[boot + reserved * 512:boot + (reserved + size) * 512]
        used = len(table.rstrip(b"\0")) * 2 // (4 if disk[boot + 58:boot + 59] == b"6" else 3) + 1         # clusters
        yield from fetch(start + head, used * per)
        files = card_files(disk)
        self.say(f"copied {len(files)} file{'s' * (len(files) != 1)}, {sum(map(len, files.values())):,} bytes")


class Television:
    """Hot-plug signal and EDID memory of a 1080i HDMI television."""
    def __init__(self, m):
        self.m, self.on, self.clock, self.data, self.out, self.at, self.state = m, 0, 1, 1, 1, 0, "idle"
        self.bits, self.ack, self.after = [], False, "idle"
        self.memory = self.edid()
        m.fixed[HDMI + 0xC] = lambda: self.on
        m.fixed[DDC] = lambda: self.lines()

    def lines(self):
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


class Viewfinder:
    """An electronic viewfinder on the accessory port: a control chip of its own per model, and an HDMI-type
    transmitter at 0x72 that the camera sets up for the model's resolution (Analog Devices ADV75xx registers)."""
    READ, WRITE = 0x72A8F0, 0x72A920                        # r0 device, r1 register, r2 buffer, r3 count; 0 = acknowledged
    MODELS = {"vf2": (0x88, 0xC0, 0x09, 0xC0, 8), "vf3": (0x12, 0x10, 0x42, 0x10, 0x40), "vf4": (0x68, 0x15, 0x03, 0x16, 4)}

    def __init__(self, m):
        self.m, self.model, self.down, self.chips, self.log = m, None, False, collections.defaultdict(dict), []
        for at in (self.READ, self.WRITE):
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
    def __init__(self, *a, lens=True, card=None, sensor=True, **k):
        super().__init__(*a, **k)
        self.standins, self.frames, self.sensor, self.keys = collections.Counter(), 0, sensor, []
        self.frame_ms, self.exposure, self.wheel = 0, False, 0
        self.zoom_at, self.focus_at, self.focus_seen = 427, 60, 0               # parked, as after a normal power-off
        if lens:
            self.uc.hook_add(UC_HOOK_CODE, self._focus_sensor, None, 0xEC340, 0xEC340)
        self.card, self.lens = card, lens
        self.sounds, self.playing, self.played = [], False, 0.0
        self.off = None                                     # when the main task began its power-off sequence
        self.uc.hook_add(UC_HOOK_CODE, lambda *_: setattr(self, "off", self.off or self.ms), None, 0x621A7C, 0x621A7C)
        self.usb, self.tv, self.finder = UsbCore(self), Television(self), Viewfinder(self)
        self.mode(2)                                        # dial at P
        self.internal = Store(self, "internal memory", self.parts[0x69], INTERNAL)
        if self.internal.data[510:512] != b"\x55\xaa":
            blank_fat(INTERNAL, 0x37, 32, 4, b"FAT12   ", 4, self.internal.data)          # as the firmware formats it
        for at, fn in ((0xBAF4, None), (0xBB4C, None), (0xBBA4, "read"), (0xBC04, "write"), (0xBC64, None),
                       (0xBC9C, None), (0xBCF4, None), (0xBD3C, None), (0xBD84, "size")):
            self._replace(at, "internal memory", getattr(self.internal, fn) if fn else lambda: 1)
        self.fixed[0xF00A3004] = lambda: int(self.card is None)             # card-detect switch
        if card is not None:
            slot = Store(self, "card", card, len(card) // 512)
            self.card_log = slot.log
            for at, fn in ((0xB89C, lambda: 1), (0xB8CC, slot.read), (0xB914, slot.write), (0xB95C, slot.fill),
                           (0xB9A4, lambda: 1), (0xB9E4, slot.size), (0xBA1C, lambda: 1), (0xBA74, slot.info)):
                self._replace(at, "card", fn)

    def _replace(self, at, name, fn):
        def hook(uc, a, size, _):
            self.standins[name] += 1
            uc.reg_write(A.UC_ARM_REG_R0, fn() & 0xFFFFFFFF)
            uc.reg_write(A.UC_ARM_REG_PC, self.lr())
        self.uc.hook_add(UC_HOOK_CODE, hook, None, at, at)

    def at(self, ms, fn, *args):
        self.keys.append((ms, fn, args))

    def hold(self, name, on=True):
        """Press or release a control by name; plug or unplug a cable."""
        if name == "hdmi":
            return self.tv.plug(on)
        if name[:2] == "vf":
            return self.finder.button(on) if name == "vf-button" else self.finder.plug(name, on)
        where, bit = CONTROLS[name]
        if where < 16:
            self.pins[where] = self.pins[where] & ~(1 << bit) if on else self.pins[where] | 1 << bit
        else:
            v = self.reg.get(where, 0xFFFFFFFF)
            self.reg[where] = v & ~(1 << bit) if on else v | 1 << bit

    def press(self, name, at_ms, hold_ms=None):
        self.at(at_ms, self.hold, name, True)
        if hold_ms or name not in PLUGS:
            self.at(at_ms + (hold_ms or 120), self.hold, name, False)

    def _read(self, uc, off, size, base):
        if base + off >> 12 == USB >> 12:
            return self.reg.get(base + off, 0)
        return super()._read(uc, off, size, base)

    def _write(self, uc, off, size, v, base):
        a = base + off
        if a >> 12 == USB >> 12:
            if a not in self.first:
                self.first[a] = "w", self.at_pc()
            self.reg[a] = self.usb.write(a & 0xFFF, v)
        elif a == HDMI + 4:                                 # interrupt flags: write 1 to clear
            self.reg[a] = self.reg.get(a, 0) & ~v
        else:
            super()._write(uc, off, size, v, base)
            if a == DDC:
                self.tv.wire(v >> 4 & 1, v >> 5 & 1)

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
        self._audio()
        self.usb.tick()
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
            self.pending |= 1 << 23                         # frame start
        if self.frame_ms in (2, 3) and self.reg.get(ENGINE):                # live view: once per frame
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
                self.sounds[-1][3] += ctypes.string_at(at, 4)
        self.reg[AUDIO + 0xC4] = start + (int(self.played) % size if loop else min(size, int(self.played)))
        if int(self.played) // block != a // block:
            self.reg[AUDIO + 0x80] = self.reg.get(AUDIO + 0x80, 0) | 1 << 20
            self.pending |= 1 << AUDIO_IRQ

    ZOOM_STOPS, ZOOM_VANE = (390, 1800), (947, 1053)        # encoder counts; the upper stop is a guess
    FOCUS_HOME = 0                                          # focus sensor covered at or below this position

    def _barrel(self):
        """The lens itself. A DC motor on two half-bridges moves the zoom between its end stops, giving one encoder
        pulse per count; a vane covers the zoom sensor over part of the travel, and another the focus sensor."""
        # a stopped pulse timer holds its output high, which is how the firmware asks for full drive
        side = [self.reg.get(ZOOM_MOTOR + i, 0) >> 8 & 0xFF if self.reg.get(ZOOM_MOTOR + i + 4, 0) & 1 else 0xFF for i in (0, 0x10)]
        self.wheel = max(-1, min(1, self.wheel + (side[0] - side[1]) / 255 * self.ZOOM_SPEED)) if side[0] != side[1] else 0     # equal = brake
        if abs(self.wheel) >= 1 and not self.pending >> ZOOM_IRQ & 1:       # never lose a pulse still being served
            step = 1 if self.wheel > 0 else -1
            self.wheel -= step
            if self.ZOOM_STOPS[0] <= self.zoom_at + step <= self.ZOOM_STOPS[1]:
                self.zoom_at += step
                self.pending |= 1 << ZOOM_IRQ
        covered = self.ZOOM_VANE[0] <= self.zoom_at <= self.ZOOM_VANE[1]
        self.fixed[0xF01502CC] = 0x0C000800 if covered else 0x01000800

    def _focus_sensor(self, *_):
        """Called as the firmware reads the sensor. The stepper has no feedback, so its steps are taken from the
        firmware's own count; where it re-labels a position (a jump), the lens has not moved."""
        at = struct.unpack("<i", self.uc.mem_read(self.FOCUS, 4))[0]
        if abs(at - self.focus_seen) < 60:
            self.focus_at += at - self.focus_seen
        self.focus_seen = at
        self.pins[2] = self.pins[2] & ~0x400 if self.focus_at <= self.FOCUS_HOME else self.pins[2] | 0x400

    ZOOM_SPEED = 1.0                                        # encoder pulses per millisecond at full drive, a guess
    PICTURE = None                                          # an image file to photograph instead of the test chart
    SCENE = 1500.0                                          # brightness reading per millisecond of exposure
    FOCUS_AT, FOCUS, SHARP = 1050, 0x6FE08148, 40           # stepper position of the subject; where the firmware counts it; peak width

    def _metering(self):
        """An evenly lit flat subject at one distance: contrast peaks when the focus motor gets there."""
        lines, shutter = (self.reg.get(TIMING + 0x20, 0) >> 16 & 0x1FFF) + 1, self.reg.get(TIMING + 0x48, 0)
        frames = (shutter >> 16 & 0x7FF) + 1 - (shutter & 0x1FFF) / lines
        light = min(0xFFFF, self.SCENE * max(0, frames) * self.frame_ticks() / TICKS_MS)
        away = (struct.unpack("<i", self.uc.mem_read(self.FOCUS, 4))[0] - self.FOCUS_AT) / self.SHARP
        for at, v in ((0xC0, 0x100 + 0xF00 / (1 + away * away)), (0xD0, light)):
            dst, n = self.reg.get(STATS + at, 0) * 4 % RAM, (self.reg.get(STATS + at + 4, 0) & 0xFFFF) * 4
            if dst and 0 < n <= 0x4000 and dst + n <= RAM:
                ctypes.memmove(self.host + dst, struct.pack("<H", int(v)) * (n // 2), n)

    def _picture(self):
        """What the lens sees: PICTURE, or colour bars, a grey ramp and a moving marker. It goes into the buffers the image processor was given."""
        h, pitch = self.reg.get(IMAGE + 0x10, 0), self.reg.get(IMAGE + 0x14, 0) * 4
        bufs = [self.reg.get(IMAGE + 0x80 + 4 * i, 0) for i in range(4)]
        if not self.reg.get(0xF0180000) or self.reg.get(VIDEO, 0) not in bufs:      # processor off, or not on display
            return
        if not (0 < h <= 1080 and 0 < pitch <= 8192):
            return
        frame = photograph(self.PICTURE, pitch // 4, h) if self.PICTURE else chart(pitch // 4, h, self.frames * 4)
        if self.decoded is not None and self.ms > self.decoded + 300:       # live view again: the photo is no longer read
            self.pictures, self.decoded = {}, None
        dst = self.reg[VIDEO] * 4 % RAM
        if dst and dst + len(frame) <= RAM:
            ctypes.memmove(self.host + dst, frame, len(frame))

    def _encode(self):
        """The firmware crops the developed 4:3 picture for the other formats, which _scale does not follow (the review screen
        after such a shot is scrambled). What it saves is put right here: the first large picture gives the shape."""
        src, w, h, pitch = (self.reg.get(JPEG + i, 0) for i in (0, 0x20, 0x24, 0x40))
        at, step = src * 4 % RAM, pitch * 4
        if self.shot and h == 8 and w in (2976, 3936):      # 1:1 and 3:2: strips from which the compression is chosen
            line = photograph(self.PICTURE, w // 2, w)[w * w:w * w + w * 2] if self.PICTURE else chart(w // 2, 8, 0)[:w * 2]
            for y in range(h):
                ctypes.memmove(self.host + at + y * step, line, w * 2)
        if self.shot and h > 8 and w >= 64 and at + h * step <= RAM:
            shape = self.shot = w / h if h > 480 else self.shot
            if isinstance(shape, float) and abs(shape - 4 / 3) > 0.02:
                iw, ih = (w, h) if h > 480 else (w, round(w / shape / 2) * 2) if shape > w / h else (round(h * shape / 4) * 4, h)
                out = photograph(self.PICTURE, iw // 2, ih) if self.PICTURE else chart(iw // 2, ih, 0)
                x0, y0 = (w - iw) // 4 * 4, (h - ih) // 2
                for y in range(h):
                    line = b"\x10\x80" * w
                    if y0 <= y < y0 + ih:
                        line = line[:x0] + out[(y - y0) * iw * 2:(y - y0 + 1) * iw * 2] + line[x0 + iw * 2:]
                    ctypes.memmove(self.host + at + y * step, line, w * 2)
        super()._encode()

    def _scale(self):
        """There is no raw data to develop, so a full-size test chart appears where the developed picture belongs.
        Everything after that point (preview, review screen, thumbnail, files) is made from it."""
        if self.reg.get(ENGINE + 0x10, 0) == 1:             # the sensor's raw frame has been stored
            self.pictures, self.exposure, self.shot = {}, self.sensor, self.sensor
        elif self.exposure and self.reg.get(RESIZER + 0x20, 0) == 0x10:
            at, h, w = self.reg.get(RESIZER + 0x540, 0) * 4 % RAM, self.reg.get(RESIZER + 0x410, 0), self.reg.get(RESIZER + 0x414, 0) * 2
            h = (h - 5) // 16 * 16
            if self.pictures:                               # the preview: same shape as the full picture
                pw, ph = next(iter(self.pictures.values()))["size"]
                h = w * ph // pw
            if not self.near(at) and w >= 320 and h >= 240 and at + w * h * 2 <= RAM:
                out = photograph(self.PICTURE, w // 2, h) if self.PICTURE else chart(w // 2, h, 0)
                ctypes.memmove(self.host + at, out, len(out))
                self.picture(at, (w, h), out)
                self.decoded = self.ms + 700                # time for the review screen and thumbnail to be made
        super()._scale()


@functools.lru_cache(4)
def photograph(path, n, h):
    """The middle of an image file, filling n pairs of Y Cb Y Cr pixels by h lines."""
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        y, cb, cr = ImageOps.fit(ImageOps.exif_transpose(im).convert("RGB"), (n * 2, h), Image.BICUBIC).convert("YCbCr").split()
    out = bytearray(n * 4 * h)
    out[0::2], out[1::4], out[3::4] = y.tobytes(), cb.tobytes()[0::2], cr.tobytes()[0::2]
    return bytes(out)


def chart(n, h, shift):
    """Colour bars, a grey ramp and a marker: n pairs of Y Cb Y Cr pixels wide."""
    bars = (b"\xb4\x80\xb4\x80", b"\xa2\x2c\xa2\x8e", b"\x83\x9c\x83\x2c", b"\x70\x48\x70\x3a",
            b"\x54\xb8\x54\xc6", b"\x41\x64\x41\xd4", b"\x23\xd4\x23\x72")
    top = b"".join(bars[i * 7 // n] for i in range(n))
    low = b"".join(bytes((y := 16 + i * 219 // n, 128, y, 128)) for i in range(n))
    x, mark = shift % (n - 8) * 4, b"\xeb\x80\xeb\x80" * 8
    rows, cut = [t[:x] + mark + t[x + 32:] for t in (top, low)], h * 2 // 3
    return rows[0] * cut + rows[1] * (h - cut)


INTERNAL = 0xA000                                           # sectors, 20 MB: flash map entry 8, the user area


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


def blank_card():
    """256 MB, FAT16."""
    return blank_fat(0x80000, 0x80, 16, 128, b"FAT16   ", 6)


def card_files(disk):
    """{path: bytes} of everything on a FAT12 or FAT16 volume."""
    boot = struct.unpack_from("<I", disk, 454)[0] * 512
    if disk[510:512] != b"\x55\xaa" or disk[boot + 54:boot + 58] != b"FAT1":
        return {}
    per, reserved, fats, entries = struct.unpack_from("<BHBH", disk, boot + 13)
    wide, cluster, fat = disk[boot + 58:boot + 59] == b"6", per * 512, boot + reserved * 512
    root = fat + fats * struct.unpack_from("<H", disk, boot + 22)[0] * 512
    data = root + entries * 32

    def chain(c):
        out = []
        while 2 <= c < (0xFFF0 if wide else 0xFF0) and len(out) < 0x10000:
            out.append(bytes(disk[data + (c - 2) * cluster:data + (c - 1) * cluster]))
            if wide:
                c = struct.unpack_from("<H", disk, fat + 2 * c)[0]
            else:
                c = struct.unpack_from("<H", disk, fat + c * 3 // 2)[0] >> 4 * (c & 1) & 0xFFF
        return b"".join(out)

    def walk(table, prefix):
        for i in range(0, len(table), 32):
            e = table[i:i + 32]
            if e[0] == 0:
                break
            if e[0] in (0xE5, 0x2E) or e[11] & 8:
                continue
            name = e[:8].decode("latin-1").rstrip() + ("." + e[8:11].decode("latin-1") if e[8:11].strip() else "")
            first, size = struct.unpack_from("<HI", e, 26)
            if e[11] & 0x10:
                yield from walk(chain(first), prefix + name.strip() + "/")
            else:
                yield prefix + name.strip(), chain(first)[:size]

    return dict(walk(bytes(disk[root:data]), ""))


def palette(m=None):
    """256 (r, g, b, a). From the firmware's own table once it has loaded one: alpha, Y, signed Cb, signed Cr.
    Before that, arbitrary colours."""
    at = m and m.word(PALETTES)
    if not at:
        return [(40 + i * 47 % 200, 40 + i * 83 % 200, 40 + i * 29 % 200, 255 if i else 0) for i in range(256)]
    out = []
    for alpha, y, cb, cr in struct.iter_unpack("BBbb", m.uc.mem_read(at, 1024)):
        rgb = y + 1.402 * cr, y - 0.344 * cb - 0.714 * cr, y + 1.772 * cb
        out.append(tuple(min(255, max(0, round(c))) for c in rgb) + (alpha,))
    return out


def snapshot(m):
    """Copies of everything the output in use shows, for render(). Cheap enough to take many times a second."""
    h, pitch, size = 480, m.reg.get(VIDEO + 0x10, 0) * 4, (720, 480)
    if m.reg.get(VIDEO, 0) in [m.reg.get(IMAGE + 0x80 + 4 * i, 0) for i in range(4)]:
        h = min(1080, m.reg.get(IMAGE + 0x10, 0) or 480)    # live view; its height depends on the output in use
    if pitch == 1920 * 2:
        h, size = 1080, (1280, 720)
    src, view, layers = m.reg.get(VIDEO, 0) * 4 % RAM, b"", []
    if getattr(m, "off", None):
        return size, (0, 0), b"", [], []
    if src and 0 < pitch <= 8192:
        view = ctypes.string_at(m.host + src, pitch * h)
    for reg in OVERLAY:
        at = m.reg.get(reg, 0) * 4 % RAM
        if at:
            layers.append(ctypes.string_at(m.host + at, 640 * 480))
    return size, (pitch // 2, h), view, layers, palette(m)


def render(shot):
    """What the output in use shows, as a picture: the camera's picture with both 640x480 overlays stretched across it.
    720x480 for the 3:2 panel; a television's 1920x1080 is reduced to 1280x720."""
    from PIL import Image
    size, (w, h), raw, layers, colours = shot
    view = Image.new("RGB", size)
    if raw and raw.count(0) != len(raw):                    # memory not written yet would come out green
        planes = [Image.frombytes("L", wh, data) for wh, data in
                  (((w, h), raw[0::2]), ((w // 2, h), raw[1::4]), ((w // 2, h), raw[3::4]))]
        view = Image.merge("YCbCr", [p.resize(size) for p in planes]).convert("RGB")
    flat, alpha = [c for q in colours for c in q[:3]], [q[3] for q in colours]
    for data in layers:
        layer = Image.frombytes("P", (640, 480), data)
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
    ap.add_argument("--light", type=float, default=1500, help="scene brightness: 30 dark room, 1500 indoors (default), 40000 sun")
    ap.add_argument("--picture", metavar="FILE", help="photograph this image instead of the test chart, e.g. images/bird.png")
    ap.add_argument("--jammed-lens", action="store_true", help="the zoom motor does not turn")
    ap.add_argument("--real-sensor", action="store_true", help="leave out the sensor stand-in")
    names = [*CONTROLS, *(p for p in PLUGS if p not in CONTROLS), "vf-button"]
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
    if presses and not a.nd1:
        ap.error("--press needs --nd1 and --nd2")
    if a.picture and not os.path.isfile(a.picture):
        ap.error(f"--picture {a.picture}: no such file")
    if bool(a.nd1) != bool(a.nd2):
        ap.error("give both --nd1 and --nd2, or neither")
    with open(a.image, "rb") as f:
        image = f.read()
    if hashlib.sha256(image).hexdigest() != SHA256:
        sys.exit("This is not the XZ-2 v1.3 main record; the kernel addresses in this script would be wrong.")
    if a.nd1:
        nd = []
        for path, magic in ((a.nd1, b"321E"), (a.nd2, b"021E")):
            with open(path, "rb") as f:
                nd.append(f.read())
            if nd[-1][:4] != magic:
                sys.exit(f"{path} does not start with {magic.decode()}. Re-split with the current san_probe.py.")
        LabCamera.SCENE, LabCamera.PICTURE = a.light, a.picture
        first = LabCamera(image, *nd, period=a.period, card=blank_card(), live=a.live)
        until = time.time() + max(120, a.seconds)
        while first.ms < 8000 and time.time() < until and first.stop_reason == "time limit":     # settings are saved by then
            first.run(60, first.blocks + 1_000_000, until_ms=8000)
        print(f"first power-on     {first.ms} ms, {sum(x['op'] == 'write' for x in first.flash_log)} flash writes")
        m = LabCamera(image, *nd, parts=first.parts, start_mode=a.start_mode, period=a.period,
                      card=None if a.no_card else blank_card(), live=a.live, lens=not a.jammed_lens, sensor=not a.real_sensor)
        for kind, n, ms, held in presses:
            if n is None:
                m.press(kind, ms, held)
            else:
                m.at(ms, getattr(m, {"dial": "turn"}.get(kind, kind)), n)
    else:
        m = XZ2(image, a.period, a.live)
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
    if a.nd1:
        if m.off:
            print(f"{'switched off':18s} {m.off} ms")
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
        if a.nd1:
            try:
                fn = os.path.join(a.out, "view.png")
                save_view(m, fn)
                print(f"{'camera view':18s} {fn}")
            except ImportError:
                print("camera view        needs pillow: py -m pip install pillow")
        disks = {"card": m.card, "internal": m.internal.data, "usb": m.usb.disk} if a.nd1 else {}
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
