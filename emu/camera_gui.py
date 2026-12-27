#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""camera_gui.py - an emulated camera as a window with working controls. Also what om-san-emu.exe runs.

    py -m pip install -r requirements.txt
    py emu/camera_gui.py [update file, e.g. SAN_E_531_1300_0000_0000.bin] [--patch changes.json]

Without a file name it asks for one: the original update file of a camera listed in san_models.py (or, for the XZ-2, 00_MAIN
from "san_probe.py --split" with 01_ND1 and 02_ND2 beside it). It draws the controls that camera has. Settings, internal
memory and card of each camera are kept in the .om-san-emu folder in your home folder. Nothing is written to the firmware files or to any device.
"""
import calendar
import collections
import hashlib
import itertools
import json
import multiprocessing as mp
import os
import platform
import queue
import random
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import wave
import zipfile

import san_controls
import san_models
import xz2_boot as x
import san_update
import xz2_card
import xz2_sound

VERSION = "0.15"
SOURCE = "https://github.com/Knix6593/om-san-emu"
HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))     # inside the .exe, or the main folder
HOME = os.path.join(os.path.expanduser("~"), ".om-san-emu")
CONFIG, ERRORS, REPORT = (os.path.join(HOME, n) for n in ("config.json", "errors.txt", "speed.txt"))
SCENES = {"Colour bars": None, "Bird": os.path.join(HERE, "emu", "scenes", "bird.png")}


# ---- firmware and saved state -----------------------------------------------------------------------------------

def state_file(model, patched=""):
    """Each camera has its own: xz2.zip, sp-600uz.zip... A changed firmware gets a copy, so that it cannot spoil the settings and card."""
    return os.path.join(HOME, {"XZ-2": "xz2"}.get(model["name"], model["name"].lower()) + ("-patched" if patched else "") + ".zip")


def own_data(model, parts, records):
    """(name, bytes-like part of flash, from, to) for everything but the firmware's own resource records."""
    for p, data in parts.items():
        at = 0
        for a, b in sorted((sector * 512, sector * 512 + len(r)) for (part, sector), r in zip(model["resources"], records) if part == p):
            if a > at:
                yield f"flash_{p:02X}_{at:X}", data, at, a
            at = b
        if at < len(data):
            yield f"flash_{p:02X}_{at:X}", data, at, len(data)


def save_state(model, records, parts, card, backup, patched=""):
    """Settings, internal memory, card, and the chip that a backup battery keeps alive."""
    os.makedirs(HOME, exist_ok=True)
    path = state_file(model, patched)
    with zipfile.ZipFile(path + ".new", "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        for name, data, a, b in own_data(model, parts, records):
            z.writestr(name, bytes(data[a:b]))
        for (part, sector), r in zip(model["resources"], records):         # updated from a card, or an update was interrupted
            now = bytes(parts[part][sector * 512:sector * 512 + len(r)])
            if now != bytes(r):
                z.writestr(f"record_{part:02X}_{sector:X}", now)
        z.writestr("card", card.pack())
        z.writestr("backup", bytes(backup))
        z.writestr("patches", patched)
    os.replace(path + ".new", path)


def load_state(model, records, patched=""):
    """(parts, card, backup), or None if there is nothing usable yet."""
    if patched:                                             # with other changes than last time, start from the original's again
        try:
            with zipfile.ZipFile(state_file(model, patched)) as z:
                patched = patched if z.read("patches").decode() == patched else ""
        except (OSError, KeyError, zipfile.BadZipFile):
            patched = ""
    try:
        with zipfile.ZipFile(state_file(model, patched)) as z:
            parts, card, backup = x.blank_flash(model, records), xz2_card.Disk.unpack(z.read("card")), bytearray(z.read("backup"))
            stored = {n: tuple(int(v, 16) for v in n.split("_")[1:]) for n in z.namelist() if n.startswith("flash_")}
            for name, (p, at) in stored.items():
                data = z.read(name)
                parts[p][at:at + len(data)] = data
            for (part, sector), r in zip(model["resources"], records):        # an older version stored a little more or less around them
                name = f"record_{part:02X}_{sector:X}"
                parts[part][sector * 512:sector * 512 + len(r)] = z.read(name) if name in z.namelist() else r
        return parts, card, backup
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None


def note_error(text):
    """A program without a console has nowhere else to say it."""
    try:
        os.makedirs(HOME, exist_ok=True)
        with open(ERRORS, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  version {VERSION}, {sys.platform}\n{text.strip()}\n\n")
    except OSError:
        pass


# ---- the camera, in a process of its own ------------------------------------------------------------------------

class WrongFile(Exception):
    pass


class Post:
    """Sends messages to the window from a thread, so that the camera never waits for the window to read them. Of the
    pictures only the newest is kept."""
    def __init__(self, pipe):
        self.pipe, self.messages, self.frame, self.wake, self.broken = pipe, queue.SimpleQueue(), None, threading.Event(), False
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def send(self, *what):
        if self.broken:
            raise BrokenPipeError
        if what[0] == "frame":
            self.frame = what
        else:
            self.messages.put(what)
        self.wake.set()

    def run(self):
        try:
            while True:
                self.wake.wait()
                self.wake.clear()
                while not self.messages.empty():
                    what = self.messages.get()
                    if what is None:
                        return
                    if what[0] == "state":
                        self.frame = None                   # belongs to the time before
                    self.pipe.send(what)
                frame, self.frame = self.frame, None
                if frame:
                    self.pipe.send(frame)
        except (OSError, ValueError):
            self.broken = True

    def finish(self):
        self.messages.put(None)
        self.wake.set()
        self.thread.join(10)


class Runner:
    """Runs the emulator, takes commands from the window, and sends it pictures, sounds and messages."""
    FRAME = 0.08                                            # seconds between pictures, at least

    def __init__(self, pipe, path, post, patches=()):
        self.pipe, self.m, self.plugged, self.has_card, self.mode = pipe, None, {}, True, 2
        self.light, self.focus, self.picture, self.down, self.quit = 1500.0, 1050, None, {}, False
        self.chip_speed, self.cutting, self.passing = True, False, 0            # flash as slow as a real chip; lose the power in a flash write
        self.trouble, self.streaming, self.heard, self.last, self.sent, self.usb_said, self.speed = None, False, 0, None, 0.0, 0, (time.perf_counter(), 0)
        self.post, self.last_one, self.slept = post, None, 0.0      # the camera that was switched off last, and when
        self.clicked, self.locked = (None, 0), False
        self.rows, self.asleep, self.did = collections.deque(maxlen=180), 0.0, []
        self.tell("state", "loading")
        try:
            import san_patch
            self.path = path
            self.model, (self.image, *self.nd), changes, said = san_patch.load(path, patches)
        except ValueError as e:
            raise WrongFile(str(e)) from None
        self.tell("camera", self.model["name"])
        self.patched = hashlib.sha256(repr([(p["in"], p["at"], p["new"]) for p in changes]).encode()).hexdigest()[:16] if patches else ""
        for text in said:
            self.tell("patched", text)
        waiting, clock = [], self.model["clock"]
        done = lambda: self.backup[clock["set"][0]] & clock["set"][1]
        self.parts, self.card, self.backup = load_state(self.model, self.nd, self.patched) or (None, x.blank_card(), bytearray(256))
        if not done():                                      # a setup that was never finished: do it again, but keep the card
            self.parts, self.backup = None, bytearray(256)
        if self.parts is None:
            self.tell("state", "first")
            self.setup = 0
            for left in 3, 2, 1, 0:                         # a busy PC can make the camera miss a key
                self.first_start()
                if done() and (self.was_reset or not left): # date set and settings filled in
                    break
                self.parts, self.backup = None, bytearray(256)
            self.backup[clock["kept"][0]] |= clock["kept"][1]                 # assumed to be the chip's "power was never lost" bit
            waiting = []
            while self.pipe.poll():                         # buttons tried meanwhile were not meant for this
                waiting.append(self.pipe.recv())
        self.power_on()
        self.tell("pc", x.LiveUc.SPEED / x.REFERENCE)
        for what, *a in waiting:
            if what not in ("button", "shutter", "turn", "ring", "battery", "touch"):
                self.command(what, *a)

    def camera(self, woken=None):
        image = self.image
        try:
            image = self.parts and san_update.installed(self.model, self.parts, len(image)) or image
        except ValueError as e:
            self.tell("log", f"{e} The emulator starts the one from the file instead")
        m = self.m = x.LabCamera(image, *self.nd, parts=self.parts, card=self.card, live=True, model=self.model, woken=woken, chip_speed=self.chip_speed)
        m.cut_at = self.cut_at
        self.parts = m.parts
        m.set_date(calendar.timegm(time.localtime()), self.backup)
        self.last, self.usb_said, self.start, self.speed = None, 0, time.perf_counter(), (time.perf_counter(), 0)
        return m

    def first_start(self):
        def run(m, ms):
            end, before = m.ms + ms, m.ms
            while m.ms < end:
                m.run(5, until_ms=min(end, m.ms + 200))
                self.setup, before = self.setup + m.ms - before, m.ms
                self.tell("setup", min(99, self.setup * 100 // long))

        def close(m):
            m.uc.going = False

        long = sum(int(step.partition(":")[2] or (step if step.isdigit() else 550)) for day in self.model["set-up"] for step in day.split()) + 5000
        self.m = None
        self.was_reset = x.set_up(self.camera, run, close)

    def tell(self, *what):
        self.post.send(*what)

    def power_on(self, how="power"):
        """how: the control that switches it on, or "timer" when it has slept too long; the firmware then switches it off for good."""
        if how != "timer":
            self.tell("state", "on")
        left = self.last_one.left if self.last_one and self.last_one.left and self.last_one.left["asleep"] else None
        m = self.camera((left, how) if left or how != "power" else None)
        # playback must be held for a second, or the firmware switches off again; from sleep a click is made long enough
        self.last_one, self.down[how] = None, 1400 if left and how == "play" else 0
        if not self.has_card:
            m.insert_card(None)
        m.mode(self.mode)
        for name, on in self.plugged.items():
            if on and name in ("flash-up", "lever"):
                m.hold(name)
            elif on:
                m.at(2500, m.hold, name, True)              # cables: once the camera has started
        self.scene()

    def power_off(self):
        m, self.m = self.m, None
        m.uc.going = False
        asleep = bool(m.left and m.left["asleep"])
        self.last_one, self.slept = m, time.perf_counter()
        if not asleep:
            self.tell("state", "saving")
        save_state(self.model, self.nd, self.parts, self.card, self.backup, self.patched)
        self.tell("state", "asleep" if asleep else "off")

    def cut_at(self, part, start, count):
        """Asked by the emulator at every flash write: how far into it the power goes, or None."""
        if not self.cutting:
            return None
        self.passing -= 1
        if self.passing >= 0:
            return None
        self.cutting = False
        return random.random()

    def no_power(self):
        """The battery was taken out, or went by itself in the middle of a flash write."""
        for part, sector, doing in self.m.cut:
            self.tell("log", f"Power lost while the flash was {doing}, partition {part}, sector {sector}")
        if not self.m.cut:
            self.tell("log", "Power lost; the flash was not busy")
        self.m.left = None
        self.power_off()

    def wakes(self, name):
        return self.last_one.wakes(name) if self.last_one and self.last_one.left else name == "power"

    def scene(self):
        self.m.SCENE, self.m.FOCUS_AT, self.m.PICTURE = self.light, self.focus, self.picture
        self.m.prepare()

    def command(self, what, *a):
        m = self.m
        if what in ("button", "shutter", "mode", "plug", "turn", "ring", "picture") and a[-1] is not False:
            self.did.append(":".join(str(v) for v in (what, *a) if v is not True))
        if what == "report":
            self.report()
        elif what == "quit":
            self.quit = True
            if m and not m.off:
                m.press("power", m.ms + 1, 150)
        elif what == "button":
            name, on = a
            if m is None:
                if on and self.wakes(name):
                    self.clicked = name, time.perf_counter()
                    self.power_on(name)
            elif on:
                self.down[name] = m.ms
                m.hold(name)
            elif name == self.clicked[0]:                   # it switched the camera on: held as long as on the PC, starting it included
                held = (time.perf_counter() - self.clicked[1]) * 1000
                m.at(max(m.ms, self.down.get(name, 0) + 130, round(held)), m.hold, name, False)
                self.clicked = None, 0
            else:                                           # quick clicks must still be long enough to be noticed
                m.at(max(m.ms, self.down.get(name, 0) + 130), m.hold, name, False)
        elif what == "shutter":                             # one press: focus first, then all the way down
            if not m and a[0] and self.wakes("half"):       # it wakes the camera and does no more
                self.power_on("half")
                self.m.at(200, self.m.hold, "half", False)
            elif m and a[0]:
                self.down["shutter"] = m.ms
                m.hold("half")
                m.at(m.ms + 700, m.hold, "shutter", True)
            elif m:
                end = max(m.ms, self.down.get("shutter", 0) + 1000)
                m.at(end, m.hold, "shutter", False)
                m.at(end + 50, m.hold, "half", False)
        elif what == "plug":
            name, on = a
            self.plugged[name] = on
            if m:
                m.hold(name, on)
        elif what == "card":
            self.has_card = a[0]
            if m and self.model.get("card at start"):
                self.swap()
            elif m:
                m.insert_card(self.card if a[0] else None)
        elif what == "new card":                            # name, or the path of an image file
            try:
                self.card = xz2_card.Disk.load(a[0]) if os.path.isfile(a[0]) else xz2_card.new(a[0])
            except (OSError, KeyError) as e:
                return self.tell("log", f"This card cannot be used: {e}")
            self.card.locked = self.locked
            self.swap()
        elif what == "lock":
            self.locked = self.card.locked = a[0]
            self.swap()
        elif what == "update card":                         # patch files
            if m and not m.off:
                return self.tell("log", "Switch the camera off first")
            try:
                xz2_card.put(self.card, "FIRMWARE", "FIRMWARE.BIN", san_update.build(self.path, a[0]))
            except (OSError, ValueError) as e:
                return self.tell("log", f"No update was put on the card: {e}")
            save_state(self.model, self.nd, self.parts, self.card, self.backup, self.patched)
            self.tell("log", "The update is on the card. Switch on, press playback, then left (YES) and OK")
        elif what == "save card":
            self.card.save(a[0])
            self.tell("log", f"card saved as {a[0]}")
        elif what == "mode":
            self.mode = a[0]
            if m:
                m.mode(a[0])
        elif what in ("turn", "ring"):
            if m:
                getattr(m, what)(a[0])
        elif what == "touch":                               # a quick tap must still be long enough to be noticed
            if m and a:
                self.down.setdefault("touch", m.ms)
                m.touch(*a)
            elif m:
                m.at(max(m.ms, self.down.pop("touch", 0) + 100), m.touch)
        elif what == "light":
            self.light = a[0]
            if m:
                self.scene()
        elif what == "picture":
            self.picture = SCENES[a[0]]
            if m:
                self.scene()
        elif what == "distance":
            self.focus = a[0]
            if m:
                self.scene()
        elif what == "export":
            files = {f"card/{k}": v for k, v in x.card_files(self.card).items()}
            files.update({f"internal/{k}": v for k, v in x.card_files(self.parts[self.model["internal"][0]]).items()})
            for name, data in files.items():
                to = os.path.join(a[0], *name.split("/"))
                os.makedirs(os.path.dirname(to), exist_ok=True)
                with open(to, "wb") as f:
                    f.write(data)
            self.tell("exported", a[0], len(files))
        elif what == "battery":
            if m:
                m.cut_power()
                self.no_power()
        elif what == "chip speed":
            self.chip_speed = a[0]
            if m:
                m.flash_chip = a[0] and self.model.get("flash chip") or None
                m.flash_jobs.clear()
        elif what == "cut":                                 # patience: how many more writes to let pass
            self.passing = random.randrange(a[0]) if a[0] else 0
            self.cutting = True
            self.tell("log", "The power will go during " + (f"one of the next {a[0]} flash writes" if a[0] else "the next flash write"))
        elif what == "reset":
            self.quit = "reset"

    def swap(self):
        """Take the card out and put it in again, or another one."""
        if self.m and self.model.get("card at start"):
            self.tell("log", f"The {self.model['name']} looks for a card only when it starts: switch it on again")
            self.power_off()
        elif self.m and self.has_card:
            m = self.m
            m.insert_card(None)
            m.at(m.ms + 1200, lambda: m.insert_card(self.card if self.has_card else None))

    def show(self):
        if time.perf_counter() - self.sent > self.FRAME:
            self.sent, shot = time.perf_counter(), x.snapshot(self.m)
            if shot != self.last:
                self.last = shot
                self.tell("frame", shot)

    def news(self):
        """Whatever the window should hear about."""
        m, now = self.m, time.perf_counter()
        while m.sounds:                                     # a sound goes out when it is complete, a long one in pieces
            size, (_, rate, channels, data) = len(m.sounds[0][3]), m.sounds[0]
            if len(m.sounds) == 1 and m.playing and size > rate * channels * (0.2 if self.streaming else 0.8):
                self.streaming, self.heard = True, 0
                self.tell("stream", rate, channels, bytes(data))
                data.clear()
            if len(m.sounds) == 1 and m.playing and self.streaming:
                break
            if len(m.sounds) == 1 and m.playing and (size != self.heard or not size):
                self.heard = size                           # still growing
                break
            _, rate, channels, data = m.sounds.pop(0)
            self.heard = 0
            if self.streaming:
                self.streaming = False
                self.tell("stream", rate, channels, bytes(data))
                self.tell("stream", 0, 0, b"")
            elif data:
                self.tell("sound", rate, channels, bytes(data))
        trouble = m.no_movies and "this copy was made without FFmpeg, so the movie button does nothing. The README says how to add it" or m.movie and (m.movie.error or m.movie.lost and "this PC is too slow for some of the movie's pictures; they were left out")
        if trouble and trouble != self.trouble:
            self.tell("log", f"Movie: {trouble}")
        self.trouble = trouble
        for ms, text in m.usb.log[self.usb_said:]:
            self.tell("log", f"USB: {text}")
        self.usb_said = len(m.usb.log)
        self.show()
        if now - self.speed[0] > 1:
            real = now - self.speed[0]
            self.tell("speed", (m.ms - self.speed[1]) / 1000 / real)
            run, handling, over, accesses, _ = m.uc.cost
            self.rows.append((time.strftime("%H:%M:%S"), (m.ms - self.speed[1]) / 10 / real, (run - handling - over) / real * 100,
                              handling / real * 100, over / real * 100, self.asleep / real * 100,
                              (real - run - self.asleep) / real * 100, accesses / max(1, m.ms - self.speed[1]), " ".join(self.did)))
            m.uc.cost[:], self.asleep, self.did = [0.0, 0.0, 0.0, 0, 0], 0.0, []
            self.speed = (now, m.ms)
            m.photos.clear()
            for log in (m.scaled, m.jpegs, m.encoded, m.fills, m.flash_log, m.internal.log, m.finder.log, m.started):
                del log[:-50]

    def report(self):
        """The last three minutes, second by second: where the time went."""
        os.makedirs(HOME, exist_ok=True)
        with open(REPORT, "w", encoding="utf-8") as f:
            f.write(f"om-san-emu {VERSION}, {platform.platform()}, {platform.processor()}, {os.cpu_count()} threads, Python {platform.python_version()}\n"
                    f"emulates {x.LiveUc.SPEED:.0f} rounds per ms ({x.REFERENCE} on the tuning PC), {x.LiveUc.TICK * 1000:.2f} ms per camera ms\n\n"
                    "camera: speed, 100 = real. Of each second, in percent: firmware = running it, hardware = answering its accesses,\n"
                    "over = milliseconds that ended late, idle = waiting for real time, rest = everything else in the emulator.\n\n"
                    "time      camera firmware hardware  over  idle  rest accesses/ms  used\n")
            for at, *n, did in self.rows:
                f.write(f"{at} {n[0]:7.0f} {n[1]:8.0f} {n[2]:8.0f} {n[3]:5.0f} {n[4]:5.0f} {n[5]:5.0f} {n[6]:11.0f}  {did}\n")
        self.tell("log", "Speed report saved")

    def loop(self):
        while True:
            while self.pipe.poll(0 if self.m else 0.2):
                self.command(*self.pipe.recv())
            m = self.m
            if m is None:
                if self.quit:
                    return
                left = self.last_one.left if self.last_one else None
                if left and left["asleep"] and time.perf_counter() - self.slept > left["seconds"]:
                    self.power_on("timer")
                continue
            m.run(2, until_ms=m.ms + 10)
            if m.stop_reason != "time limit":
                note_error(f"emulation stopped at {m.ms} ms: {m.stop_reason}")
                self.tell("state", "crashed", m.stop_reason)
                m.uc.going, self.m = False, None
                continue
            self.news()
            if m.dead and m.cut:                            # in the middle of a flash write
                self.no_power()
            elif m.off and m.ms > m.off + 2500:             # lens parked, everything written
                self.power_off()
            elif self.quit == "reset":
                m.uc.going = False
                return
            ahead = m.ms / 1000 - (time.perf_counter() - self.start)
            if ahead > 0.02:
                t = time.perf_counter()
                time.sleep(ahead - 0.01)
                self.asleep += time.perf_counter() - t
            elif ahead < -0.5:
                self.start = time.perf_counter() - m.ms / 1000              # too slow to keep up: do not rush later


def camera_process(pipe, path, patches=()):
    post = Post(pipe)
    try:
        Runner(pipe, path, post, patches).loop()
        post.send("state", "gone")
    except (EOFError, BrokenPipeError, KeyboardInterrupt):
        pass
    except WrongFile as e:
        post.send("state", "refused", str(e))
    except Exception:
        note_error(traceback.format_exc())
        post.send("state", "crashed", traceback.format_exc())
    finally:
        post.finish()


# ---- sound ------------------------------------------------------------------------------------------------------

def play(rate, channels, data, folder, count=itertools.count()):
    path = os.path.join(folder, f"sound{next(count) % 16}.wav")             # one that is still playing cannot be rewritten
    try:
        with wave.open(path, "wb") as f:
            f.setnchannels(channels)
            f.setsampwidth(2)
            f.setframerate(rate)
            f.writeframes(data)
        if sys.platform == "win32":
            import winsound
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        else:
            subprocess.Popen(["afplay" if sys.platform == "darwin" else "aplay", path],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, RuntimeError):
        pass                                                # no sound output: carry on silently


# ---- the window -------------------------------------------------------------------------------------------------

BODY, DECK, EDGE, KEY, KEY_ON, INK, DIM, BLUE, BACK = \
    "#26272a", "#303136", "#17181a", "#35363b", "#5b8dd6", "#e8e8ea", "#9a9ba1", "#7fb0f0", "#1b1c1f"

class Window:
    def __init__(self, tk, path, patches=()):
        import tkinter as T
        from tkinter import ttk
        self.T, self.ttk, self.tk, self.path, self.patches = T, ttk, tk, path, list(patches)
        self.k = k = max(0.55, min(1.0, (tk.winfo_screenheight() - 150) / 730, (tk.winfo_screenwidth() - 290) / 1090))
        self.speaker, self.model, self.side = None, san_models.XZ2, None
        self.folder, self.shots, self.pressed = tempfile.TemporaryDirectory(ignore_cleanup_errors=True), queue.Queue(1), {}
        self.mode, self.toggles, self.state, self.photo = 2, {}, "loading", None
        self.releases, self.closing, self.muted, self.pc = {}, False, T.BooleanVar(value=False), 0
        tk.report_callback_exception = lambda *e: note_error("".join(traceback.format_exception(*e)))
        try:
            self.icon = T.PhotoImage(file=os.path.join(HERE, "packaging", "icon.png"))
            tk.iconphoto(True, self.icon)
        except T.TclError:
            pass
        self.menu()
        from tkinter import font
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
            font.nametofont(name).configure(size=-max(9, round(13 * k)))
        tk.configure(bg=BACK)
        tk.resizable(False, False)
        self.hint = T.Label(tk, anchor="w", bg=BACK, fg=DIM, font="TkDefaultFont", padx=12, pady=round(6 * k))
        self.hint.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.c = None
        self.build(san_models.XZ2)
        for key in {k for _, _, ks in san_controls.CONTROLS.values() for k in ks}:
            tk.bind(f"<KeyPress-{key}>", lambda e, k=key: self.key(k, True))
            tk.bind(f"<KeyRelease-{key}>", lambda e, k=key: self.key(k, False))
        tk.bind("<bracketleft>", lambda e: self.send("turn", -1))
        tk.bind("<bracketright>", lambda e: self.send("turn", 1))
        tk.protocol("WM_DELETE_WINDOW", self.close)
        threading.Thread(target=self.render, daemon=True).start()
        self.start()
        self.poll()

    def build(self, model):
        """Draw a camera with the controls that this one has."""
        for old in (self.c, self.side):
            if old:
                old.destroy()
        self.model, self.pressed, self.toggles, self.mode, self.fitted, k = model, {}, {}, 2, None, self.k
        self.keys = san_controls.keys(model)
        self.cards.delete(0, "end")
        for name in model["cards"]:
            what, _, _, system, _, _ = xz2_card.CARDS[name]
            self.cards.add_command(label=f"New {what}, {system}", command=lambda name=name: self.new_card(name))
        self.cards.add_separator()
        self.cards.add_command(label="New card without a file system...", command=lambda: self.new_card(self.model["cards"][-1] + "-blank"))
        self.cards.add_command(label="Insert a card image...", command=self.open_card)
        self.cards.add_command(label="Save this card as an image...", command=self.save_card)
        if model["places"].get("flash room"):
            self.cards.add_separator()
            self.cards.add_command(label="Put the original update on this card", command=lambda: self.send("update card", []))
            self.cards.add_command(label="Put an update with changes on this card...", command=self.changed_update)
        self.tk.title(f"om-san-emu: {model['name']}" + (" (changed firmware)" if self.patches else ""))
        self.c = self.T.Canvas(self.tk, width=1090 * k, height=712 * k, bg=BACK, highlightthickness=0)
        self.c.grid(row=0, column=0, padx=(8, 0), pady=(8, 0))
        self.draw()
        self.panel()

    def has(self, name):
        return san_controls.has(self.model, name)

    def menu(self):
        T, bar = self.T, self.T.Menu(self.tk)
        for title, items in (
                ("File", (("Open firmware...", self.other_firmware), ("Try a changed firmware...", self.try_patch),
                          ("Back to the original firmware", self.no_patch), None, ("Save photos to a folder...", self.export),
                          ("Show settings folder", lambda: show_folder(HOME)), None, ("Exit", self.close))),
                ("Camera", (("Power", lambda: (self.touch("power", True), self.tk.after(150, self.touch, "power", False))),
                            ("Take out the battery", lambda: self.send("battery")),
                            ("Cut the power in the next flash write", lambda: self.send("cut", 0)),
                            ("Cut the power in one of the next 100 flash writes", lambda: self.send("cut", 100)), None,
                            ("Factory reset and empty card...", self.reset))),
                ("Card", ()),
                ("Help", (("Keyboard and mouse", self.help), ("Save speed report", self.report), ("About", self.about)))):
            m = T.Menu(bar, tearoff=0)
            for item in items:
                m.add_command(label=item[0], command=item[1]) if item else m.add_separator()
            bar.add_cascade(label=title, menu=m)
            if title == "Card":                             # its items depend on the camera, see build()
                self.cards = m
        self.tk.config(menu=bar)

    def help(self):
        from tkinter import messagebox
        messagebox.showinfo("Keyboard and mouse", "The same on every camera; what this one does not have does nothing.\n\n"
                            "Arrow keys, Enter = OK, Esc = MENU\nP = playback (held for a second it switches the XZ-2 on), I = INFO or help, R = movie, 1 = Fn1, 2 = Fn2\n"
                            "Space = shutter, F = focus only\n+ and - = zoom, [ and ] = rear dial\n\n"
                            "Shutter: click to focus and shoot, right-click and hold to focus only.\n"
                            "Screen: the mouse is your finger, tap or swipe as on the real one.\n"
                            "Dials: turn them with the mouse wheel.\n\nIf the camera gets stuck, take out the battery.")

    def report(self):
        self.send("report")
        self.tk.after(1000, show_folder, HOME)

    def about(self):
        from tkinter import messagebox
        messagebox.showinfo("About om-san-emu", f"om-san-emu {VERSION}\nEmulator for Sanyo-built Olympus cameras:\n{', '.join(c['name'] for c in san_models.MODELS)}\n\n"
                            "Unofficial; not connected with Olympus, OM Digital Solutions or Sanyo. It contains no camera firmware. "
                            "A good run here does not make a firmware file safe to flash.\n\n"
                            f"Free software under the GNU GPL, version 2, without any warranty. Source code and licence:\n{SOURCE}\n\n"
                            "Uses the Unicorn CPU emulator (GPL-2.0), Python and Pillow.\n\n"
                            + (f"This PC emulates at {self.pc:.0%} of the speed of the PC it was made on." if self.pc else ""))

    def other_firmware(self):
        path = ask_firmware(self.tk)
        if path:
            self.path, self.patches = os.path.abspath(path), []
            self.send("reset")                              # leaves without saving; a new one starts when it has gone
            if not self.process.is_alive():
                self.start()

    def new_card(self, name):
        from tkinter import messagebox
        if messagebox.askokcancel("New card", "The card in the camera and its photos will be thrown away. Continue?", parent=self.tk):
            self.send("new card", name)

    def open_card(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.tk, title="The image of a whole card", filetypes=(("Card image", "*.img *.dd *.bin"), ("All files", "*.*")))
        if path:
            self.new_card(os.path.abspath(path))

    def changed_update(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.tk, title="The changes", filetypes=(("Patch file", "*.json"), ("All files", "*.*")))
        if path:
            self.send("update card", [os.path.abspath(path)])

    def save_card(self):
        from tkinter import filedialog
        path = filedialog.asksaveasfilename(parent=self.tk, title="Save the card", defaultextension=".img", filetypes=(("Card image", "*.img"),))
        if path:
            self.send("save card", os.path.abspath(path))

    def try_patch(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.tk, title="A patch file, or a changed update file",
                                          filetypes=(("Patch or update file", "*.json *.bin *.BIN"), ("All files", "*.*")))
        if path:
            self.restart([os.path.abspath(path)])

    def no_patch(self):
        if self.patches:
            self.restart([])

    def restart(self, patches):
        self.patches = patches
        self.tk.title(f"om-san-emu: {self.model['name']}" + (" (changed firmware)" if patches else ""))
        if not self.process.is_alive():
            return self.start()
        self.hint.config(text="Switching the camera off and saving...")
        self.send("quit")                                   # a new one starts when it has gone
        self.tk.after(8000, lambda p=self.process: p is self.process and p.is_alive() and self.send("reset"))     # does it still switch off?

    # -- talking to the camera
    def start(self):
        self.pipe, child = mp.Pipe()
        self.process = mp.Process(target=camera_process, args=(child, self.path, self.patches), daemon=True)
        self.process.start()
        child.close()

    def send(self, *what):
        try:
            self.pipe.send(what)
        except (OSError, ValueError):
            pass

    def poll(self):
        try:
            while self.pipe.poll():
                self.heard(*self.pipe.recv())
        except (EOFError, OSError):
            pass                                            # the camera's process has ended
        if self.state == "gone" and self.closing:
            return self.tk.destroy()
        self.tk.after(20, self.poll)

    def heard(self, what, *a):
        if what == "frame":
            self.say_on_screen("")
            try:
                self.shots.put_nowait(a[0])
            except queue.Full:                              # drawing is behind: show the newer one
                try:
                    self.shots.get_nowait()
                except queue.Empty:
                    pass
                self.shots.put(a[0])
        elif what == "sound":
            if not self.muted.get():
                play(*a, self.folder.name)
        elif what == "stream":
            self.stream(*a)
        elif what == "speed":
            self.speed.config(text=f"Speed: {a[0]:.0%} of a real camera")
        elif what == "camera":
            if a[0] != self.model["name"]:
                self.build(next(c for c in san_models.MODELS if c["name"] == a[0]))
        elif what == "pc":
            self.pc = a[0]
        elif what == "setup":
            self.say_on_screen(f"Setting up the camera for the first time...\n{a[0]}%")
        elif what in ("log", "patched"):
            self.note(a[0])
        elif what == "exported":
            self.note(f"{a[1]} file{'s' * (a[1] != 1)} saved in {a[0]}")
        elif what == "state":
            self.changed(*a)

    def changed(self, state, detail=""):
        self.state = state
        text = {"loading": "Reading the firmware...", "first": "Setting up the camera for the first time...",
                "saving": "Saving...", "off": "Switched off\nClick the power button", "asleep": "Asleep\nPress any button", "on": "Starting..."}.get(state)
        if state in ("saving", "off", "asleep"):
            self.c.itemconfig(self.picture, image="")
            self.photo = None
            self.speed.config(text="")
        if text:
            self.say_on_screen(text)
        if state == "first":
            self.hint.config(text="First start: the camera sets itself up, switching off and on a few times. This takes about 30 seconds, longer on a slow PC.")
        elif state == "on":
            self.hint.config(text="Ready. Point at a control to see what it does.")
        if state == "refused":
            from tkinter import messagebox
            messagebox.showerror("Cannot use this file", detail)
            if self.patches:                                # the patch did not fit: go on without
                return self.restart([])
            self.path = ask_firmware(self.tk)
            if not self.path:
                return self.tk.destroy()
            self.start()
        elif state == "crashed":
            self.say_on_screen("The emulator stopped\nClick the power button to restart")
            self.note(detail.strip().splitlines()[-1])
        elif state == "gone":
            if not self.closing:                            # after "factory reset"
                self.start()

    def stream(self, rate, channels, data):
        """A movie's sound, while it is playing."""
        if rate and not self.muted.get():
            self.speaker = self.speaker or xz2_sound.Stream(rate, channels)
            self.speaker.write(data)
        elif self.speaker:
            self.speaker.close()
            self.speaker = None

    def note(self, text):
        self.log.config(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.config(state="disabled")

    def close(self):
        if self.closing or self.state != "on":
            return self.tk.destroy()
        self.closing = True
        self.hint.config(text="Switching the camera off and saving...")
        self.send("quit")
        self.tk.after(15000, self.tk.destroy)

    # -- the screen
    def say_on_screen(self, text):
        self.c.itemconfig(self.message, text=text)

    def render(self):
        """In a thread: turns screen contents into pictures of the right size."""
        while True:
            shot = self.shots.get()
            view, (w, h) = x.render(shot), self.screen
            if view.width * h != view.height * w:           # a television is wider than the camera's screen
                from PIL import Image
                fit = Image.new("RGB", (w, h))
                part = view.resize((w, w * view.height // view.width))
                fit.paste(part, (0, (h - part.height) // 2))
                view = fit
            elif view.size != (w, h):
                view = view.resize((w, h))
            self.tk.after(0, self.show, view)

    def show(self, view):
        from PIL import ImageTk
        if self.state in ("on", "first"):
            self.photo = ImageTk.PhotoImage(view)
            self.c.itemconfig(self.picture, image=self.photo)

    # -- drawing the camera
    def box(self, x0, y0, x1, y1, r, **o):
        k = self.k
        p = [v * k for v in (x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
                             x0, y1, x0, y1 - r, x0, y0 + r, x0, y0)]
        return self.c.create_polygon(p, smooth=True, **o)

    def disc(self, cx, cy, r, **o):
        k = self.k
        return self.c.create_oval((cx - r) * k, (cy - r) * k, (cx + r) * k, (cy + r) * k, **o)

    def word(self, cx, cy, text, size=11, fill=INK, **o):
        return self.c.create_text(cx * self.k, cy * self.k, text=text, fill=fill,
                                  font=("TkDefaultFont", -max(8, round(size * 1.35 * self.k)), "bold"), **o)

    def line(self, *p, **o):
        return self.c.create_line([v * self.k for v in p], fill=o.pop("fill", INK), width=max(1, 2 * self.k), **o)

    def control(self, name, shape, marks=(), wheel=None, press=None):
        """Make a shape and its marks one control."""
        tag = f"control-{name}"
        for item in (shape, *marks):
            self.c.addtag_withtag(tag, item)
        self.pressed[name] = shape, self.c.itemcget(shape, "fill")
        press = press or (lambda on, e: self.touch(name, on))
        self.c.tag_bind(tag, "<ButtonPress-1>", lambda e: press(True, e))
        self.c.tag_bind(tag, "<ButtonRelease-1>", lambda e: press(False, e))
        self.c.tag_bind(tag, "<Enter>", lambda e: (self.c.config(cursor="hand2"), self.hint.config(text=san_controls.hint(name))))
        self.c.tag_bind(tag, "<Leave>", lambda e: self.c.config(cursor=""))
        if wheel:
            self.wheels[tag] = wheel
        return tag

    def wheel(self, d):
        for tag in self.c.gettags("current"):
            if tag in self.wheels:
                self.wheels[tag](d)

    def draw(self):
        c, k = self.c, self.k
        self.wheels = {}
        c.bind("<MouseWheel>", lambda e: self.wheel(-1 if e.delta < 0 else 1))      # Windows, macOS
        c.bind("<Button-4>", lambda e: self.wheel(1))                               # Linux
        c.bind("<Button-5>", lambda e: self.wheel(-1))
        # top plate, seen from above
        self.box(20, 14, 1070, 146, 26, fill=DECK, outline=EDGE, width=2)
        self.word(545, 32, "TOP", 8, DIM)
        if self.has("flash-up"):
            self.flash = self.box(60, 62, 150, 98, 14, fill=KEY, outline=EDGE, width=2)
            self.flash_knob = self.box(64, 66, 102, 94, 10, fill="#77787e", outline="")
            self.control("flash-up", self.flash, (self.flash_knob, self.word(182, 80, "\u2191 UP", 11)), press=self.raise_flash)
        if self.has("accessory port"):
            self.box(330, 52, 560, 112, 10, fill=EDGE, outline="")
            self.shoe = self.word(445, 82, "accessory port", 9, DIM)
        power = self.disc(660, 82, 22, fill=KEY, outline=EDGE, width=2)
        self.control("power", power, (c.create_arc(650 * k, 73 * k, 670 * k, 93 * k, start=125, extent=290, style="arc",
                                                   outline=INK, width=max(1, 2 * k)), self.line(660, 69, 660, 82)))
        self.disc(775, 82, 50, fill=EDGE, outline="")
        o = dict(fill=KEY, outline=EDGE, width=2)
        box = [v * k for v in (727, 34, 823, 130)]
        for name, start, at in ("wide", 95, 738), ("tele", -85, 812):
            if self.has(name):
                self.control(name, c.create_arc(box, start=start, extent=170, **o), (self.word(at, 82, san_controls.label(self.model, name), 12),))
        shutter = self.disc(775, 82, 27, fill="#b9bac0", outline=EDGE, width=2)
        tag = self.control("shutter", shutter)
        for event, on in (("<ButtonPress-3>", True), ("<ButtonRelease-3>", False)):
            c.tag_bind(tag, event, lambda e, on=on: self.touch("half", on))
        if self.has("movie"):
            movie = self.disc(868, 82, 21, fill="#8e2a2a", outline=EDGE, width=2)
            self.control("movie", movie, (self.disc(868, 82, 11, fill="#e05252", outline=""),))
        import math
        self.mode_words = []
        if self.has("mode"):
            dial = self.disc(985, 82, 58, fill=KEY, outline=EDGE, width=2)
            for i, m in enumerate(self.model["modes"], 1):
                a = math.radians((i - 5) * 36 - 90)
                self.mode_words.append(self.word(985 + 41 * math.cos(a), 82 + 41 * math.sin(a), m, 7.5, DIM))
            self.mode_now = self.word(985, 82, "P", 15)
            self.control("mode", dial, (*self.mode_words, self.mode_now), wheel=lambda d: self.turn_mode(self.mode + d),
                         press=lambda on, e: None)
            for i, w in enumerate(self.mode_words, 1):
                c.tag_bind(w, "<ButtonPress-1>", lambda e, i=i: self.turn_mode(i))
            self.turn_mode(2, quiet=True)
        # back
        self.box(20, 156, 1070, 706, 30, fill=BODY, outline=EDGE, width=2)
        self.box(38, 176, 802, 700, 14, fill="#0c0c0e", outline="#3b3c41", width=2)
        wide, high = self.model["panel"]
        self.screen, self.corner = (round(wide * k), round(high * k)), ((420 - wide / 2) * k, 196 * k)
        c.create_rectangle(*self.corner, self.corner[0] + wide * k, self.corner[1] + high * k, fill="black", outline="")
        self.picture = c.create_image(*self.corner, anchor="nw")
        self.finger = 0
        c.tag_bind(self.picture, "<ButtonPress-1>", lambda e: self.touch_screen(e, True))
        c.tag_bind(self.picture, "<B1-Motion>", lambda e: self.touch_screen(e, True))
        c.tag_bind(self.picture, "<ButtonRelease-1>", lambda e: self.touch_screen(e, False))
        self.message = self.word(420, 436, "", 13, DIM, justify="center")
        self.box(840, 176, 1050, 290, 18, fill="#1f2022", outline="")
        r = 33
        put = lambda name, cx, cy, size=10: self.has(name) and self.control(
            name, self.disc(cx, cy, r, fill=KEY, outline=EDGE, width=2), (self.word(cx, cy, san_controls.label(self.model, name), size),))
        self.control("play", self.disc(880, 336, r, fill=KEY, outline=EDGE, width=2),
                     (c.create_polygon([v * k for v in (871, 325, 871, 347, 891, 336)], fill=BLUE),
                      c.create_rectangle(864 * k, 320 * k, 897 * k, 352 * k, outline=BLUE, width=max(1, 1.5 * k))))
        put("fn1", 1010, 336, 12)
        cx, cy = 945, 480
        dial = self.disc(cx, cy, 98, fill="#1e1f21", outline="#4a4b51", width=2)
        ticks = [self.line(cx + 90 * math.cos(t), cy + 90 * math.sin(t), cx + 97 * math.cos(t), cy + 97 * math.sin(t), fill="#55565c")
                 for t in (math.radians(d) for d in range(0, 360, 10))]
        if self.has("dial"):
            self.control("dial", dial, ticks, wheel=lambda d: self.send("turn", d),
                         press=lambda on, e: on and self.send("turn", 1 if e.x > cx * k else -1))
        else:
            for item in (dial, *ticks):
                c.delete(item)
        self.disc(cx, cy, 82, fill=EDGE, outline="")
        box = [v * k for v in (cx - 78, cy - 78, cx + 78, cy + 78)]
        # the XZ-2 has its functions printed on them; on others they differ, so there are arrows
        if self.model is san_models.XZ2:
            marks = {
                "up": (45, [self.word(cx, cy - 55, "+/\u2212", 13)]),
                "left": (135, [self.word(cx - 55, cy, "[\u00b7\u00b7\u00b7]", 12)]),
                "down": (225, [self.disc(cx, cy + 55, 9, outline=INK, width=max(1, 2 * k)), self.line(cx, cy + 55, cx, cy + 49),
                               self.line(cx, cy + 55, cx + 5, cy + 55)]),
                "right": (315, [c.create_polygon([v * k for v in (cx + 57, cy - 13, cx + 48, cy + 2, cx + 55, cy + 2, cx + 51, cy + 14,
                                                                   cx + 63, cy - 3, cx + 56, cy - 3, cx + 61, cy - 13)], fill=INK)])}
        else:
            tri = lambda *p: [c.create_polygon([v * k for v in p], fill=INK)]
            marks = {"up": (45, tri(cx, cy - 64, cx - 11, cy - 47, cx + 11, cy - 47)), "left": (135, tri(cx - 64, cy, cx - 47, cy - 11, cx - 47, cy + 11)),
                     "down": (225, tri(cx, cy + 64, cx - 11, cy + 47, cx + 11, cy + 47)), "right": (315, tri(cx + 64, cy, cx + 47, cy - 11, cx + 47, cy + 11))}
        for name, (start, items) in marks.items():
            arc = c.create_arc(box, start=start, extent=90, fill=KEY, outline=EDGE, width=2)
            for item in items:
                c.tag_raise(item)
            self.control(name, arc, items)
        self.control("ok", self.disc(cx, cy, 31, fill="#44454b", outline=EDGE, width=2), (self.word(cx, cy, "OK", 14),))
        put("menu", 880, 628)
        put("info", 1010, 628, 10 if len(san_controls.label(self.model, "info")) > 2 else 15)

    # -- the panel beside it
    def panel(self):
        T, ttk, k = self.T, self.ttk, self.k
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".", background=BACK, foreground=INK, fieldbackground=KEY, bordercolor="#3b3c41", troughcolor=EDGE,
                        lightcolor=BACK, darkcolor=BACK, arrowcolor=INK, insertcolor=INK)
        style.configure("TLabelframe", background=BACK, bordercolor="#3b3c41")
        style.configure("TLabelframe.Label", background=BACK, foreground=BLUE)
        style.configure("TButton", background=KEY, padding=round(4 * k))
        self.tk.option_add("*TCombobox*Listbox.background", KEY)
        self.tk.option_add("*TCombobox*Listbox.foreground", INK)
        style.map("TButton", background=[("active", "#46474d")])
        style.map("TCheckbutton", background=[("active", BACK)], indicatorcolor=[("selected", KEY_ON), ("!selected", KEY)])
        style.map("TCombobox", fieldbackground=[("readonly", KEY)], foreground=[("readonly", INK)])
        side = self.side = ttk.Frame(self.tk)
        side.grid(row=0, column=1, sticky="ns", padx=10, pady=(8, 0))

        def group(title):
            f = ttk.LabelFrame(side, text=title, padding=round(6 * k))
            f.pack(fill="x", pady=(0, round(7 * k)))
            return f

        def check(parent, text, command, on=False):
            v = T.BooleanVar(value=on)
            b = ttk.Checkbutton(parent, text=text, variable=v, command=lambda: command(v.get()), takefocus=0)
            b.pack(anchor="w")
            return v

        def hold(parent, text, name):
            b = ttk.Button(parent, text=text, takefocus=0)
            b.pack(side="left", expand=True, fill="x", padx=2, pady=2)
            b.bind("<ButtonPress-1>", lambda e: self.touch(name, True))
            b.bind("<ButtonRelease-1>", lambda e: self.touch(name, False))
            return b

        front = [n for n in ("ring", "fn2", "lever") if self.has(n)]
        if front:
            f = group("Front of the camera")
        if "ring" in front:
            row = ttk.Frame(f)
            row.pack(fill="x")
            ttk.Button(row, text="\u25c0", width=3, takefocus=0, command=lambda: self.send("ring", 4)).pack(side="left", padx=2)
            ring = ttk.Label(row, text="lens ring", anchor="center")
            ring.pack(side="left", expand=True, fill="x")
            ttk.Button(row, text="\u25b6", width=3, takefocus=0, command=lambda: self.send("ring", -4)).pack(side="left", padx=2)
            for event, d in (("<Button-4>", 4), ("<Button-5>", -4)):
                ring.bind(event, lambda e, d=d: self.send("ring", d))
            ring.bind("<MouseWheel>", lambda e: self.send("ring", 4 if e.delta > 0 else -4))
        row = ttk.Frame(f) if front else None
        if front:
            row.pack(fill="x")
        if "fn2" in front:
            hold(row, "Fn2", "fn2")
        if "lever" in front:
            v = T.BooleanVar()
            ttk.Checkbutton(row, text="lever", variable=v, command=lambda: self.send("plug", "lever", v.get()), takefocus=0).pack(side="left", padx=4)

        f = group("Connections")
        self.cables = {n: check(f, t, lambda on, n=n: self.send("plug", n, on)) for n, t in
                       (("usb", "USB to a computer"), ("hdmi", "HDMI television"), ("av", "AV cable")) if self.has(n)}
        if self.has("accessory port"):
            row = ttk.Frame(f)
            row.pack(fill="x", pady=(4, 0))
            ttk.Label(row, text="Viewfinder").pack(side="left")
            self.finder = ttk.Combobox(row, values=("none", "VF-2", "VF-3", "VF-4"), width=6, state="readonly", takefocus=0)
            self.finder.set("none")
            self.finder.pack(side="right")
            self.finder.bind("<<ComboboxSelected>>", self.fit_finder)
            row = ttk.Frame(f)
            row.pack(fill="x")
            hold(row, "Viewfinder button", "vf-button")
        check(f, "Memory card", lambda on: self.send("card", on), True)
        check(f, "Card's lock switch", lambda on: self.send("lock", on))
        if self.model.get("flash chip"):
            check(f, "Flash as slow as a real chip", lambda on: self.send("chip speed", on), True)

        f = group("In front of the lens")
        row = ttk.Frame(f)
        row.pack(fill="x", pady=(0, 4))
        ttk.Label(row, text="Picture").pack(side="left")
        self.scene = ttk.Combobox(row, values=list(SCENES), width=11, state="readonly", takefocus=0)
        self.scene.set("Colour bars")
        self.scene.pack(side="right")
        self.scene.bind("<<ComboboxSelected>>", lambda e: (self.scene.selection_clear(), self.tk.focus_set(), self.send("picture", self.scene.get())))
        for text, a, b, at, command in (("Brightness", 1.3, 4.7, 3.18, lambda v: self.send("light", 10 ** float(v))),
                                        ("Subject position", 970, 1150, 1050, lambda v: self.send("distance", round(float(v))))):
            ttk.Label(f, text=text).pack(anchor="w")
            ttk.Scale(f, from_=a, to=b, value=at, command=command, takefocus=0).pack(fill="x")

        f = group("Files and settings")
        ttk.Button(f, text="Take out the battery", takefocus=0, command=lambda: self.send("battery")).pack(fill="x", pady=2)
        ttk.Button(f, text="Save photos to a folder...", takefocus=0, command=self.export).pack(fill="x", pady=2)
        ttk.Button(f, text="Factory reset and empty card...", takefocus=0, command=self.reset).pack(fill="x", pady=2)
        ttk.Checkbutton(f, text="Mute", variable=self.muted, takefocus=0).pack(anchor="w")
        self.speed = ttk.Label(side, foreground=DIM)
        self.speed.pack(anchor="w")
        self.log = T.Text(side, width=30, height=3, wrap="word", bg=EDGE, fg=DIM, relief="flat", highlightthickness=0, padx=6, pady=4, state="disabled",
                          font="TkDefaultFont", takefocus=0)
        self.log.pack(fill="both", expand=True)

    # -- using it
    def touch(self, name, on):
        """Press or release a control, and show it."""
        if name == "power" and on and self.state != "gone" and not self.process.is_alive():
            return self.start()                             # after a crash
        if name in self.pressed:
            shape, colour = self.pressed[name]
            self.c.itemconfig(shape, fill=KEY_ON if on else colour)
        self.send("shutter", on) if name == "shutter" else self.send("button", name, on)

    def touch_screen(self, e, on):
        """The mouse as a finger on the camera's screen, at most 40 reports a second."""
        if not self.has("touch"):
            return
        if not on:
            self.finger = 0
            return self.send("touch")
        if time.perf_counter() - self.finger > 0.025:
            self.finger = time.perf_counter()
            self.send("touch", (e.x - self.corner[0]) * 640 / self.screen[0], (e.y - self.corner[1]) * 480 / self.screen[1])

    def key(self, key, on):
        """Keyboards repeat a held key as release-press pairs, so a release counts only if no press follows."""
        name = self.keys.get(key)
        if not name:
            return
        if on:
            if name in self.releases:
                self.tk.after_cancel(self.releases.pop(name))
            elif not self.toggles.get(name):
                self.toggles[name] = True
                self.touch(name, True)
        elif self.toggles.get(name) and name not in self.releases:
            def done():
                self.releases.pop(name, None)
                self.toggles[name] = False
                self.touch(name, False)
            self.releases[name] = self.tk.after(40, done)

    def raise_flash(self, on, _):
        if on:
            up = self.toggles["flash-up"] = not self.toggles.get("flash-up")
            self.c.move(self.flash_knob, (44 if up else -44) * self.k, 0)
            self.send("plug", "flash-up", up)

    def turn_mode(self, i, quiet=False):
        self.mode = (i - 1) % len(self.model["modes"]) + 1
        self.c.itemconfig(self.mode_now, text=self.model["modes"][self.mode - 1])
        for n, w in enumerate(self.mode_words, 1):
            self.c.itemconfig(w, fill=BLUE if n == self.mode else DIM)
        if not quiet:
            self.send("mode", self.mode)

    def fit_finder(self, _=None):
        old, new = getattr(self, "fitted", None), self.finder.get().lower().replace("-", "")
        new = None if new == "none" else new
        if old:
            self.send("plug", old, False)
        if new:
            self.send("plug", new, True)
        self.fitted = new
        self.c.itemconfig(self.shoe, text=self.finder.get() if new else "accessory port", fill=INK if new else DIM)
        self.finder.selection_clear()

    def export(self):
        from tkinter import filedialog
        folder = filedialog.askdirectory(title="Save the camera's files in...")
        if folder:
            self.send("export", folder)

    def reset(self):
        from tkinter import messagebox
        if messagebox.askokcancel("Factory reset", "This erases the emulated camera's settings, its internal memory and the "
                                  "photos on its card. Photos you have already saved are not touched.", icon="warning"):
            file = state_file(self.model, "yes" if self.patches else "")
            if os.path.exists(file):
                os.remove(file)
            self.send("reset")
            for v in self.cables.values():
                v.set(False)


def show_folder(path):
    os.makedirs(path, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])


def ask_firmware(tk):
    from tkinter import filedialog
    return filedialog.askopenfilename(parent=tk, title="Choose the update file of a camera: " + ", ".join(f"{c['name']} ({c['update']})" for c in san_models.MODELS),
                                      filetypes=[("Firmware", "*.bin *.BIN"), ("All files", "*")])


def test_child(pipe):
    """The real emulator with a tiny program in place of the firmware: count, and read a hardware register each time."""
    try:
        pipe.send("the second process started")
        u = x.Uc(x.UC_ARCH_ARM, x.UC_MODE_ARM)
        pipe.send("CPU emulator created")
        u.mem_map(0, 0x1000)
        u.mem_write(0, bytes.fromhex("2a00a0e3" "010080e2"))                    # mov r0, #42; add r0, r0, #1
        u.emu_start(0, 8)
        pipe.send(f"first instructions done, 43 expected: {u.reg_read(x.A.UC_ARM_REG_R0)}")
        # mov r1, #0xF0000000; loop: ldr r2, [r1]; add r0, r0, #1; b loop
        m = x.LabCamera(bytes.fromhex("0f12a0e3" "002091e5" "010080e2" "fcffffea").ljust(0x10000, b"\0"), b"", b"",
                        card=x.blank_card(), live=True)
        pipe.send("camera memory and hardware set up")
        m.run(20, until_ms=200)
        m.uc.going = False
        pipe.send(f"speed {x.LiveUc.SPEED:.0f} rounds per ms ({x.REFERENCE} on the tuning PC), {x.LiveUc.TICK * 1000:.2f} ms per camera ms")
        pipe.send(f"ran {m.ms} ms, {m.r(0)} rounds, {m.stop_reason}")
        import xz2_image, xz2_movie, xz2_stabiliser      # not needed at the start: are they in the package?
        frame = xz2_image.develop(xz2_image.sensor_frame(*x.scene(None)))
        pipe.send(f"raw picture developed: {frame.shape[1] // 2} x {frame.shape[0]}; {xz2_stabiliser.__name__} found")
        if xz2_movie.available():
            size, picture = xz2_movie.test()
            pipe.send(f"movie picture encoded to {size} bytes and decoded to {picture}")
        else:
            pipe.send("without movies: FFmpeg is not included")
        sound = xz2_sound.Stream(48000, 2)
        sound.write(bytes(960))
        sound.close()
        sound.thread.join(5)
        pipe.send(f"sound output: {sound.error or 'works'}")
        pipe.send(m.ms >= 200 and m.r(0) > 1000)
    except Exception:
        pipe.send(traceback.format_exc())
        pipe.send(False)


def self_test(tk):
    """For checking a build without firmware: window, pictures, second process and CPU emulator. Exit code 0 = good.
    What went on is added to errors.txt if it is not good."""
    from PIL import Image
    Window.start = lambda self: (setattr(self, "pipe", mp.Pipe()[0]), setattr(self, "process", mp.current_process()))
    w = Window(tk, "")
    w.state = "on"
    w.show(Image.new("RGB", w.screen, "gray"))
    tk.update()
    for model in san_models.MODELS[::-1]:
        w.build(model)
        tk.update()
    mine, theirs = mp.Pipe()
    child = mp.Process(target=test_child, args=(theirs,))
    child.start()
    theirs.close()
    said = ["self-test: the window works"]
    try:
        while not isinstance(said[-1], bool):
            said.append(mine.recv() if mine.poll(60) else False)
    except (EOFError, OSError) as e:
        said += [repr(e), False]
    child.join(10)
    said = "\n".join(map(str, said)), said[-1]
    os.makedirs(HOME, exist_ok=True)
    with open(os.path.join(HOME, "self-test.txt"), "w", encoding="utf-8") as f:
        f.write(said[0] + "\n")
    if not said[-1]:
        note_error(said[0] + f"\nexit code of the second process: {child.exitcode}")
    sys.exit(0 if said[-1] else 1)


def main():
    import tkinter
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        return print(__doc__)
    tk = tkinter.Tk()
    if sys.argv[1:] == ["--self-test"]:
        return self_test(tk)
    try:
        with open(CONFIG) as f:
            path = json.load(f).get("firmware", "")
    except (OSError, ValueError):
        path = ""
    patches = []
    while "--patch" in sys.argv[1:-1]:
        i = sys.argv.index("--patch")
        patches.append(os.path.abspath(sys.argv[i + 1]))
        del sys.argv[i:i + 2]
    if len(sys.argv) > 1:
        path = sys.argv[1]
    if not os.path.isfile(path):
        tk.withdraw()
        from tkinter import messagebox
        messagebox.showinfo("om-san-emu", "Choose the firmware update file of your camera:\n\n"
                            + "\n".join(f"{c['name']}:  {c['update']}_0000_0000.bin" for c in san_models.MODELS) +
                            "\n\nThe firmware is not included. You only need to do this once; File > Open firmware changes the camera.")
        path = ask_firmware(tk)
        if not path:
            return
        tk.deiconify()
    w = Window(tk, os.path.abspath(path), patches)
    tk.mainloop()
    if w.path:
        os.makedirs(HOME, exist_ok=True)
        with open(CONFIG, "w") as f:
            json.dump({"firmware": w.path}, f)
    if w.process.is_alive():
        w.process.terminate()


if __name__ == "__main__":
    mp.freeze_support()
    try:
        main()
    except Exception:
        note_error(traceback.format_exc())
        raise
