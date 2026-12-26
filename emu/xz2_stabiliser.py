#!/usr/bin/env python3
"""The XZ-2's second processor: another ARM that runs the image stabiliser.

Its program (13,856 bytes, at 0x9E1D24 in 00_MAIN) is copied to 0x90000000, which it sees as address 0, and starts when the
main processor sets bit 2 of 0xF0000814. It then answers two flags for ever, one per axis: read the gyro sensor, look at what
the filter hardware makes of it, decide between holding, following a pan and giving up, set the filters again.

What is modelled: the processor with its own interrupt controller, the mailbox both use to talk, the gyro sensor (see gyro)
and the registers of the filter unit as plain memory. What is not: the filters themselves and the lens group they move, so
the program sees a camera at rest and the picture does not move.

In live mode it runs in a thread of its own, a batch of rounds at a time.
"""
import concurrent.futures
import ctypes
import struct

import unicorn.arm_const as A
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, UC_PROT_ALL, Uc

CODE, SIZE = 0x90000000, 0x6000                             # the memory it shares with the main processor
MAILBOX = 0x18000000                                        # 16 words, +0x200 kind of message, +0x300 state
RELEASE, MAIN_IRQ = 0xF0000814, 93                          # bit 2 = run; interrupt for the main processor
LOOP, ANSWER = 0x5B0, 0x568                                 # where a round starts and ends; where it waits for an answer to its first message
FLAGS, X, Y = 0xA00E07F8, 0x20, 0x80
GYRO_IN, GYRO_READY = 0xE1E0241C, 0xE1E02420                # serial port to the sensor
EVERY = 10                                                  # ms per batch; one round per axis and ms is a guess
# What the main processor tells it: flags, picture scale (focal length in pixels), mode, filter unit.
SHARED = (0xA00D0004, 0xA0030008, 0xA0091008, 0xA00E0050, 0xA00E0054, 0xA00E0058, 0xA00E005C, 0xA00E0458, 0xA00E8090, 0xA00E8190)
PAGES = (0xA0030000, 0xA0070000, 0xA0091000, 0xA00D0000, 0xA00E0000, 0xA00E4000, 0xA00E8000, 0xE1E00000, 0xE1E02000, MAILBOX)


class Stabiliser:
    def __init__(self, camera):
        self.camera, self.rounds, self.error, self.gyro = camera, 0, None, (0, 0)      # gyro: signed 16-bit readings of the two axes
        self.pages = {a: (ctypes.c_char * 0x1000)() for a in PAGES}
        self.memory = (ctypes.c_char * 0x8000)()
        code = bytearray(camera.uc.mem_read(CODE, SIZE))
        # Reading a filter register: ask for it, wait, take it from another place. Here the first read has the value already.
        self.ok = code[0x2AF4:0x2AFC] == struct.pack("<II", 0xE5900000, 0xE59F102C)
        code[0x2AF8:0x2AFC] = struct.pack("<I", 0xE12FFF1E)                            # bx lr
        ctypes.memmove(self.memory, bytes(code), SIZE)
        uc = self.uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        uc.ctl_set_cpu_model(A.UC_CPU_ARM_946)
        for a in (0, CODE):
            uc.mem_map_ptr(a, 0x8000, UC_PROT_ALL, ctypes.addressof(self.memory))
        for a, page in self.pages.items():
            uc.mem_map_ptr(a, 0x1000, UC_PROT_ALL, ctypes.addressof(page))
        self.poke(GYRO_READY, 1)
        self.left, self.pc, self.worker, self.job = 0, 0, None, None
        uc.hook_add(UC_HOOK_CODE, self._round, None, LOOP, LOOP)
        uc.hook_add(UC_HOOK_CODE, self._wait, None, ANSWER, ANSWER)
        if camera.live:
            self.worker = concurrent.futures.ThreadPoolExecutor(1)

    def peek(self, a):
        return struct.unpack_from("<I", self.pages[a & ~0xFFF], a & 0xFFF)[0]

    def poke(self, a, v):
        struct.pack_into("<I", self.pages[a & ~0xFFF], a & 0xFFF, v & 0xFFFFFFFF)

    def word(self, a):
        """A variable of its program."""
        return struct.unpack_from("<I", self.memory, a)[0]

    def _round(self, *_):
        if not self.left:
            self.uc.emu_stop()
            return
        self.left -= 1
        self.rounds += 1
        axis = self.left & 1
        self.poke(FLAGS, Y if axis else X)
        self.poke(GYRO_IN, (self.gyro[axis] + 0x8000 & 0xFFFF) << 8 | 0x53)             # 0x53: a good reading

    def _wait(self, *_):
        if self.waited:
            self.uc.emu_stop()
        self.waited = not self.waited

    def run(self, rounds):
        self.left, self.waited = rounds, False
        try:
            self.uc.emu_start(self.pc, 0xFFFFFFF0)
            self.pc = self.uc.reg_read(A.UC_ARM_REG_PC)
            if self.pc not in (LOOP, ANSWER):
                self.error = f"stopped at 0x{self.pc:X}"
        except Exception as e:
            self.error = f"{e} at 0x{self.uc.reg_read(A.UC_ARM_REG_PC):X}"

    def every_ms(self, ms):
        """Pass on what both processors wrote, and let this one go on."""
        if self.error or not self.ok or ms % EVERY or self.job and not self.job.done():
            return
        reg = self.camera.reg
        for a in SHARED:
            if a in reg:
                self.poke(a, reg[a])
        for a in (0xA0091014, 0xA0070014, 0xA0070018, 0xA007001C, 0xA0070020):
            reg[a] = self.peek(a)
        self.mail()
        if self.worker:
            self.job = self.worker.submit(self.run, 2 * EVERY)
        else:
            self.run(2 * EVERY)

    def mail(self):
        """The mailbox is one memory for both. Its state goes 0x8000 (being written), 0x4000 (sent), 0xFFFF (free)."""
        reg, state = self.camera.reg, self.peek(MAILBOX + 0x300)
        if state == 0x4000:
            for i in list(range(0, 0x40, 4)):
                reg[MAILBOX + i] = self.peek(MAILBOX + i)
            reg[MAILBOX + 0x200], reg[MAILBOX + 0x300] = 0x8000, 0x4000
            self.camera.pending |= 1 << MAIN_IRQ
            self.poke(MAILBOX + 0x204, 0xFFFF)
            self.poke(MAILBOX + 0x300, 0xFFFF)

    def close(self):
        if self.worker:
            self.worker.shutdown(wait=True)
