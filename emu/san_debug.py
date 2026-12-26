#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""san_debug.py - run a camera step by step: breakpoints, traces, watched memory, calls into the firmware.

    py emu/san_debug.py UPDATE.bin                                   asks for commands
    py emu/san_debug.py UPDATE.bin wait:3000 press:menu wait:800 shot:menu.png
    py emu/san_debug.py UPDATE.bin --patch my.json trace:0x4C7E40 wait:3000 expect:0x9BE8D0=48696875

Commands, on the command line, from a file (--script FILE) or typed in. Numbers can be 0x hexadecimal; times are camera milliseconds.
ADDR can also be a name from san_models.py in quotes, such as "power off".

  let time pass     wait:MS                 goes on; a breakpoint ends it early
                    until:ADDR[:MS]         until this place is reached; it is an error if that takes longer than MS (default 10000)
                    step[:N]                N instructions, printed
  use the camera    press:NAME[:MS]         hold a control for MS (default 120), see san_controls.py for the names
                    hold:NAME release:NAME mode:N dial:N ring:N touch:X,Y touch (= let go)
  stop              break:ADDR[:N]          stop there, or at the Nth time     clear[:ADDR]    remove one, or all
  record            trace:ADDR              note every time this place is reached: time, r0 to r3, where it was called from
                    watch:ADDR[:LEN[:rw]]   note accesses to memory or hardware registers (r, w or rw; default 4 bytes, w)
                    log[:N]                 the last N notes (default 40)      quiet      print notes only on log
  look              regs                    registers, flags and where it is   stack[:N]  likely return addresses
                    read:ADDR[:LEN]         memory (default 64 bytes)          list:ADDR[:N]   instructions (needs capstone)
                    find:HEX                where these bytes are in memory    tasks      the firmware's tasks
  change            write:ADDR:HEX  set:rN:VALUE
                    call:ADDR[:A,B,C,D]     call a routine with up to four numbers, and print what it returns. Memory is put back if it never does
  check             expect:ADDR=HEX         memory must be so, or the script fails
  save              shot:FILE.png  files:FOLDER (card)  dump:ADDR:LEN:FILE

The camera is set up once, which takes some minutes, and the result is kept in the settings folder. Every session starts from there and
changes nothing in it. Without --live a session is exactly the same every time, with or without breakpoints and traces.
"""
import argparse
import collections
import os
import shlex
import struct
import sys

from unicorn import (UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_WRITE, UcError)
from unicorn import arm_const as A

import san_check
import san_patch
import xz2_boot as x

HOME = os.path.join(os.path.expanduser("~"), ".om-san-emu")
FLAGS = ((31, "N"), (30, "Z"), (29, "C"), (28, "V"), (7, "I"), (6, "F"), (5, "T"))
MODES = {0x10: "user", 0x11: "fiq", 0x12: "irq", 0x13: "supervisor", 0x17: "abort", 0x1B: "undefined", 0x1F: "system"}
BACK = 0xFFFFFFF0                                           # a called routine returns here


class Wrong(Exception):
    """Something to tell the user; ends a script with an error."""


class Debugger:
    def __init__(self, m, say=print):
        self.m, self.uc, self.say = m, m.uc, say
        self.places = {a: n for n, a in m.places.items() if a}
        self.breaks, self.hooks = {}, {}                    # address: [times left, hook]; what: hooks
        self.pass_by, self.wanted, self.note_all, self.stopped = None, None, True, None
        self.notes = collections.deque(maxlen=20000)
        self.size = len(m.ram)

    # places and numbers
    def number(self, text):
        text = text.strip()
        if text in self.m.places:
            return self.m.place(text)
        try:
            return int(text, 0)
        except ValueError:
            raise Wrong(f"{text!r} is neither a number nor a known name") from None

    def label(self, a):
        name = self.places.get(a)
        return f"0x{a:08X}" + (f" ({name})" if name else "")

    def aliases(self, a):
        """RAM shows up at several addresses. All of them, for a hook."""
        off = self.offset(a)
        return [a] if off is None else sorted({base + off for base in (0, *self.m.model["windows"])})

    def offset(self, a):
        """The place in RAM, or None if it is something else."""
        for base in (0, *self.m.model["windows"]):
            if base <= a < base + self.size:
                return a - base
        return None

    def memory(self, a, n):
        try:
            return bytes(self.uc.mem_read(a, n))
        except UcError:
            raise Wrong(f"there is no memory at 0x{a:08X}") from None

    def put(self, a, data):
        off = self.offset(a)
        try:
            self.uc.mem_write(a, data)
            if off is not None:                             # forget translations of the old code
                for b in self.aliases(a):
                    self.uc.ctl_remove_cache(b, b + len(data))
        except UcError:
            raise Wrong(f"0x{a:08X} cannot be written") from None

    # going on
    def pause(self, why):
        """From a hook: stop here, before this instruction. False if the emulator is already stopping for something of its own."""
        if self.m.why is not None:
            return False
        self.stopped = why
        self.m._halt("debugger")
        return True

    def run(self, ms):
        """Let ms pass. The reason if something stopped it before that."""
        m = self.m
        if m.stop_reason not in ("time limit", "debugger"):
            raise Wrong(f"the processor has stopped: {m.stop_reason}")
        if m.dead:
            raise Wrong("the camera is switched off")
        self.stopped, m.stop_reason = None, "time limit"
        m.run(1e9, until_ms=m.ms + ms)
        if self.stopped:
            m.stop_reason = "time limit"
            m.blocks -= 1                                   # going on counts the rest of this block once more, which would shift the time
            self.pass_by = m.pc
            return self.stopped
        if m.dead:
            return f"the camera {'fell asleep' if m.left and m.left['asleep'] else 'switched off'} at {m.ms} ms"
        if m.stop_reason != "time limit":
            raise Wrong(f"the processor stopped: {m.stop_reason}")
        return None

    def hook_break(self, uc, a, size, key):
        if self.pass_by == a:
            self.pass_by = None
            return
        b = self.breaks.get(key)
        if b and self.m.why is None:
            b[0] -= 1
            if b[0] <= 0:
                b[0] = 1
                self.pause(f"breakpoint {self.label(key)}")

    def do_break(self, at, times="1"):
        a = self.number(at)
        self.do_clear(at) if a in self.breaks else None
        self.breaks[a] = [self.number(times), [self.uc.hook_add(UC_HOOK_CODE, self.hook_break, a, b, b) for b in self.aliases(a)]]

    def do_clear(self, at=None):
        for a in [self.number(at)] if at else [*self.breaks]:
            if a not in self.breaks:
                raise Wrong(f"there is no breakpoint at 0x{a:X}")
            for h in self.breaks.pop(a)[1]:
                self.uc.hook_del(h)

    def do_wait(self, ms):
        why = self.run(self.number(ms))
        self.say(f"{self.m.ms} ms" + (f"  {why}" if why else ""))
        if why and why.startswith("breakpoint"):
            self.do_regs()

    def do_until(self, at, ms="10000"):
        a = self.number(at)
        had = a in self.breaks
        if not had:
            self.do_break(at)
        try:
            end, why = self.m.ms + self.number(ms), None
            while self.m.ms < end:
                why = self.run(end - self.m.ms)
                if why:
                    break
        finally:
            if not had:
                self.do_clear(at)
        if why != f"breakpoint {self.label(a)}":
            raise Wrong(why or f"{self.label(a)} was not reached in {ms} ms")
        self.say(f"{self.m.ms} ms  reached {self.label(a)}")

    def do_step(self, n="1"):
        left, m = [self.number(n) + 1], self.m

        def one(uc, a, size, _):
            if m.why is not None:
                return
            left[0] -= 1
            if left[0] <= 0:
                self.pause("step")
            else:
                self.say("  " + self.instruction(a))
        h, self.pass_by = self.uc.hook_add(UC_HOOK_CODE, one), None
        try:
            why = self.run(1000)
        finally:
            self.uc.hook_del(h)
        self.pass_by = m.pc
        self.say(f"{m.ms} ms  next {self.instruction(m.pc)}" + (f"  {why}" if why != "step" else ""))

    # using the camera
    def known(self, name):
        if name not in self.m.model["controls"] and name not in ("hdmi", "vf2", "vf3", "vf4", "vf-button"):
            raise Wrong(f"this camera has no control {name!r}. It has " + ", ".join(self.m.model["controls"]))
        return name

    def do_press(self, name, ms="120"):
        self.m.press(self.known(name), self.m.ms + 1, self.number(ms))

    def do_hold(self, name):
        self.m.hold(self.known(name))

    def do_release(self, name):
        self.m.hold(self.known(name), False)

    def do_mode(self, n):
        self.m.mode(self.number(n))

    def do_dial(self, n):
        self.m.turn(self.number(n))

    def do_ring(self, n):
        self.m.ring(self.number(n))

    def do_touch(self, at=""):
        self.m.touch(*(self.number(v) for v in at.split(",") if v))

    # notes
    def note(self, text):
        self.notes.append(text)
        if self.note_all:
            self.say(text)

    def do_trace(self, at):
        a, r = self.number(at), self.m.r

        def seen(uc, *_):
            if self.m.why is None:
                self.note(f"{self.m.ms} ms  {self.label(a)}  r0-r3 {r(0):X} {r(1):X} {r(2):X} {r(3):X}  from 0x{self.m.lr():X}")
        self.hooks[at] = [self.uc.hook_add(UC_HOOK_CODE, seen, None, b, b) for b in self.aliases(a)]

    def do_watch(self, at, n="4", kind="w"):
        a, n = self.number(at), self.number(n)
        if not kind or set(kind) - set("rw"):
            raise Wrong("watch: r, w or rw")

        def seen(uc, what, where, size, v, _):
            if what == UC_MEM_WRITE:
                self.note(f"{self.m.ms} ms  0x{where:08X} <- {v & (1 << 8 * size) - 1:0{2 * size}X}  at 0x{self.m.at_pc():X}")
            else:
                off = self.offset(where)                    # reading a hardware register can change it
                v = int.from_bytes(self.memory(where, size), "little") if off is not None else None
                self.note(f"{self.m.ms} ms  0x{where:08X} -> {'read' if v is None else f'{v:0{2 * size}X}'}  at 0x{self.m.at_pc():X}")
        what = (UC_HOOK_MEM_READ if "r" in kind else 0) | (UC_HOOK_MEM_WRITE if "w" in kind else 0)
        self.hooks[at] = [self.uc.hook_add(what, seen, None, b, b + n - 1) for b in self.aliases(a)]

    def do_log(self, n="40"):
        for line in list(self.notes)[-self.number(n):]:
            self.say(line)

    def do_quiet(self):
        self.note_all = False

    # looking
    def instruction(self, a):
        thumb = self.uc.reg_read(A.UC_ARM_REG_CPSR) & 0x20
        try:
            import capstone
        except ImportError:
            return f"{self.label(a)}  {self.memory(a, 2 if thumb else 4)[::-1].hex()}"
        for i in capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB if thumb else capstone.CS_MODE_ARM).disasm(self.memory(a, 4), a):
            text = f"{i.mnemonic} {i.op_str}"
            to = self.places.get(int(i.op_str[1:], 0)) if i.op_str.startswith("#0x") else None
            return f"{self.label(a)}  {text}" + (f"  ; {to}" if to else "")
        return f"{self.label(a)}  not an instruction"

    def do_list(self, at, n="12"):
        a, step = self.number(at), 2 if self.uc.reg_read(A.UC_ARM_REG_CPSR) & 0x20 else 4
        for i in range(self.number(n)):
            self.say("  " + self.instruction(a + step * i))

    def registers(self):
        return [self.uc.reg_read(A.UC_ARM_REG_R0 + i) for i in range(13)] + [self.uc.reg_read(r) for r in (A.UC_ARM_REG_SP, A.UC_ARM_REG_LR)] + [self.m.pc]

    def do_regs(self):
        v, c = self.registers(), self.uc.reg_read(A.UC_ARM_REG_CPSR)
        for i in range(0, 16, 4):
            self.say("  " + "  ".join(f"{(f'r{j}' if j < 13 else ('sp', 'lr', 'pc')[j - 13]):>3} {v[j]:08X}" for j in range(i, i + 4)))
        self.say(f"  {''.join(n if c >> b & 1 else '-' for b, n in FLAGS)}  {MODES.get(c & 0x1F, hex(c & 0x1F))}  {self.instruction(self.m.pc)}")

    def do_stack(self, n="12"):
        """Words on the stack that point behind a call. Some are left over from earlier calls."""
        sp, end, shown = self.uc.reg_read(A.UC_ARM_REG_SP), self.m.model["start"] + self.m.program, 0
        self.say(f"  lr      0x{self.m.lr():08X}")
        for i in range(0, 1024, 4):
            v, = struct.unpack("<I", self.memory(sp + i, 4))
            if self.m.model["start"] + 4 <= v < end and v & 3 == 0 and self.memory(v - 4, 4)[3] & 0xF == 0xB:
                self.say(f"  sp+{i:03X}  0x{v:08X}  called {self.label(self.target(v - 4))}")
                shown += 1
                if shown >= self.number(n):
                    return

    def target(self, a):
        op, = struct.unpack("<I", self.memory(a, 4))
        return a + 8 + ((op & 0xFFFFFF ^ 0x800000) - 0x800000 << 2) & 0xFFFFFFFF

    def do_read(self, at, n="64"):
        a, n = self.number(at), self.number(n)
        if self.offset(a) is None:
            raise Wrong(f"0x{a:X} is no RAM. For hardware registers use watch; reading them would change them")
        data = self.memory(a, n)
        for i in range(0, n, 16):
            row = data[i:i + 16]
            self.say(f"  {a + i:08X}  {row.hex(' ', 4):36s} {''.join(chr(c) if 32 <= c < 127 else '.' for c in row)}")

    def do_find(self, what):
        what, ram, at, n = self.hexadecimal(what), self.memory(0, self.size), -1, 0
        while (at := ram.find(what, at + 1)) >= 0 and n < 40:
            self.say(f"  0x{at + self.m.model['start']:08X}")
            n += 1
        self.say(f"  {n if n < 40 else 'the first 40'} found")

    def do_tasks(self):
        started = {s["task"] for s in self.m.started}
        for k, t in sorted(self.m.tasks.items()):
            self.say(f"  {k:3d}  0x{t['entry']:08X}  priority {t['priority']:3d}  {'started' if k in started else ''}")

    # changing
    @staticmethod
    def hexadecimal(text):
        try:
            data = bytes.fromhex(text)
        except ValueError:
            data = b""
        if not data:
            raise Wrong(f"{text!r} are no hexadecimal bytes, such as 0a1b")
        return data

    def do_write(self, at, what):
        self.put(self.number(at), self.hexadecimal(what))

    def do_set(self, name, v):
        if name == "pc":
            self.m.pc, self.pass_by = self.number(v), None
            return
        names = {**{f"r{i}": A.UC_ARM_REG_R0 + i for i in range(13)}, "sp": A.UC_ARM_REG_SP, "lr": A.UC_ARM_REG_LR}
        if name not in names:
            raise Wrong(f"there is no register {name}")
        self.uc.reg_write(names[name], self.number(v) & 0xFFFFFFFF)

    def do_call(self, at, given=""):
        self.say(f"  returned 0x{self.call(self.number(at), *(self.number(v) for v in given.split(',') if v)):X}")

    def call(self, a, *given):
        """Run one routine where the camera is now, with interrupts off and time standing still."""
        m, uc = self.m, self.uc
        if len(given) > 4:
            raise Wrong("call: at most four numbers")
        if m.dead:
            raise Wrong("the camera is switched off")
        before, ram, pc = uc.context_save(), bytes(memoryview(m.ram)), m.pc
        kept = m.why, m.stop_reason, m.blocks, m.next, m.swi, self.pass_by
        uc.reg_write(A.UC_ARM_REG_CPSR, uc.reg_read(A.UC_ARM_REG_CPSR) & ~0x20 | 0xC0)
        uc.reg_write(A.UC_ARM_REG_LR, BACK)
        for i, v in enumerate(given):
            uc.reg_write(A.UC_ARM_REG_R0 + i, v & 0xFFFFFFFF)
        m.next, at, why = float("inf"), a, None
        try:
            for _ in range(200):
                m.why = None
                uc.emu_start(at, BACK, timeout=20_000_000)
                at = uc.reg_read(A.UC_ARM_REG_PC)
                if at == BACK:
                    break
                if m.why == ("exception", 2):
                    at = m._enter(0x13, 0x08, at)
                    continue
                why = "it waits for something else in the camera" if m.why == "wfi" else self.stopped if m.why == "debugger" else "it runs for too long"
                break
            else:
                why = "it makes too many system calls"
        except UcError as e:
            why = f"{e} at 0x{uc.reg_read(A.UC_ARM_REG_PC):X}"
        result = uc.reg_read(A.UC_ARM_REG_R0)
        uc.context_restore(before)
        m.why, m.stop_reason, m.blocks, m.next, m.swi, self.pass_by = kept
        m.pc = pc
        if why:
            uc.mem_write(0, ram)
            raise Wrong(f"{self.label(a)} did not return: {why}. Memory is as before the call")
        return result

    # checking and saving
    def do_expect(self, what):
        at, _, want = what.partition("=")
        want = self.hexadecimal(want)
        got = self.memory(self.number(at), len(want))
        if got != want:
            raise Wrong(f"expected {want.hex()} at {at}, but {got.hex()} is there")
        self.say(f"  {at} is {want.hex()}")

    def do_shot(self, path):
        x.save_view(self.m, path)
        self.say(f"  saved {path}")

    def do_files(self, folder):
        for name, data in x.card_files(self.m.card).items():
            path = os.path.join(folder, *name.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
            self.say(f"  saved {path}, {len(data):,} bytes")

    def do_dump(self, at, n, path):
        with open(path, "wb") as f:
            f.write(self.memory(self.number(at), self.number(n)))
        self.say(f"  saved {path}")

    def do_help(self):
        self.say(__doc__[__doc__.index("Commands"):])

    COLONS = {"shot": 0, "files": 0, "dump": 2, "expect": 0}         # how many ":" divide it; a file name may have its own

    def command(self, text):
        name, _, rest = text.strip().partition(":")
        do = getattr(self, "do_" + name.strip().lower(), None)
        if not do:
            raise Wrong(f"there is no command {name!r}; help lists them")
        try:
            do(*rest.split(":", self.COLONS.get(name, -1))) if rest else do()
        except TypeError as e:
            if "argument" not in str(e):
                raise
            raise Wrong(f"{name}: wrong number of values; help shows how it goes") from None


def kept_start(model, data):
    """The set-up camera that every session starts from. data: the original firmware, not a changed one."""
    path = os.path.join(HOME, f"debug-{model['name'].replace(' ', '-').lower()}-{model['sha256'][:8]}")
    if not os.path.exists(path):
        os.makedirs(HOME, exist_ok=True)
        print("setting up a new camera; this takes some minutes, but only this time", flush=True)
        san_check.first_start(model, data, path + ".new")
        os.replace(path + ".new", path)
    return path


def open_camera(update, patches=(), start=None, live=False):
    """(debugger, audit of the patches, what to tell the user). For scripts of your own as well."""
    model, data, changes, said = san_patch.load(update, patches)
    kept = san_check.load(start or kept_start(model, san_patch.load(update, ())[1]))
    san_patch.into_flash(model, kept["parts"], data[1:])
    m = san_check.new_camera(model, data, kept, live)
    m.program = len(data[0])
    return Debugger(m), san_patch.Audit(m, changes) if changes else None, said


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("update", help="the original update file")
    ap.add_argument("commands", nargs="*", metavar="COMMAND")
    ap.add_argument("--patch", action="append", default=[], metavar="FILE", help="a patch file or changed update file, see san_patch.py")
    ap.add_argument("--script", metavar="FILE", help="commands, one or more per line; # starts a comment")
    ap.add_argument("--start", metavar="FILE", help="another set-up camera than the one in the settings folder")
    ap.add_argument("--live", action="store_true", help="much faster, but no two runs are the same")
    ap.add_argument("--light", type=float, default=1500, help="scene brightness")
    ap.add_argument("--picture", metavar="FILE", help="what is in front of the lens")
    a = ap.parse_intermixed_args()
    x.LabCamera.SCENE, x.LabCamera.PICTURE = a.light, a.picture
    commands = list(a.commands)
    try:
        if a.script:
            with open(a.script, encoding="utf-8") as f:
                commands += [w for line in f for w in shlex.split(line, comments=True)]
        d, audit, said = open_camera(a.update, a.patch, a.start, a.live)
    except (OSError, ValueError) as e:
        sys.exit(str(e))
    print(*said, sep="\n", end="\n" if said else "")
    failed = 0
    if commands:
        for c in commands:
            print(f"> {c}", flush=True)
            try:
                d.command(c)
            except (Wrong, x.Unplaced, OSError) as e:
                print(f"FAILED: {e}")
                failed = 1
                break
    else:
        print(f"{d.m.model['name']}, switched on just now. help lists the commands, exit ends.")
        while True:
            try:
                line = input(f"{d.m.ms} ms> ").strip()
                if line in ("exit", "quit"):
                    break
                for c in shlex.split(line):
                    d.command(c)
            except EOFError:
                break
            except KeyboardInterrupt:
                print()
            except (Wrong, x.Unplaced, OSError, ValueError) as e:
                print(e)
    for line in audit.lines() if audit else ():
        print("patch", line)
    for line in san_check.anomalies(d.m, None) if commands and not failed and not d.m.dead else ():
        print("ODD:", line)
        failed = 1
    sys.stdout.flush()
    os._exit(failed)


if __name__ == "__main__":
    main()
