#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""san_check.py - does the emulator still do what it did, and does it do anything odd?

    py san_check.py UPDATE.bin ... [--only NAME ...] [--jobs N]        any of the cameras; 40 minutes for all
    py san_check.py UPDATE.bin ... --record "reason"        accept the present results as the new reference

Two kinds of runs:
  exact   Not in real time, so every run is the same to the last instruction. The results are compared with golden.json, layer
          by layer: screens, files, flash writes, tasks, interrupts, the registers used in every 4 KB block and their order, and
          registers that had to be answered with made-up values. A difference names the layer and the first item in it.
  live    As in the window. No two runs are the same, so these check what must be true: the photo shows the scene, the movie
          decodes completely, has the right length and plays at the right pace, the camera keeps up with real time.

After every run, whatever it was for, the anomaly checks look for a stopped or crashed processor, access to memory that does
not exist, interrupts nobody takes, endless polling, new made-up answers, stuck picture work and errors of the movie encoder.

golden.json holds only hashes, counts and register addresses, nothing of the firmware. A reference is not proof that something
is right, only that it is as before. (The idea of recorded layers is om-emu's.)
"""
import argparse
import concurrent.futures as cf
import hashlib
import io
import json
import multiprocessing
import os
import pickle
import sys
import tempfile
import time
import traceback

import san_probe
import xz2_boot as x
import xz2_movie

HERE = os.path.dirname(os.path.abspath(__file__))
GOLDEN = os.path.join(HERE, "golden.json")
BIRD = os.path.join(HERE, "images", "bird.png")
sha = lambda b: hashlib.sha256(b).hexdigest()[:16]

# name: (camera, camera ms, actions). An action is (ms, what, value[, held for ms])
EXACT = {
    "xz2-start": ("XZ-2", 4000, []),
    "xz2-photo": ("XZ-2", 10000, [(2500, "press", "half", 2500), (3500, "press", "shutter", 300), (7500, "press", "play")]),
    "xz2-menu": ("XZ-2", 7000, [(3000, "press", "menu"), (4000, "press", "ok"), (4500, "press", "down"), (5000, "press", "ok"),
                                (5600, "press", "menu"), (6100, "press", "menu")]),
    "xz2-modes": ("XZ-2", 7000, [(2500, "mode", 1), (3200, "mode", 3), (3600, "ring", 3), (4200, "mode", 5), (5000, "mode", 8), (6000, "mode", 9)]),
    "xz2-touch": ("XZ-2", 7500, [(2500, "touch", (320, 240)), (2600, "touch", ()), (6000, "touch", (30, 60)), (6100, "touch", ())]),
    "xz2-movie": ("XZ-2", 7500, [(2500, "press", "movie"), (5000, "press", "movie")]),
    "sz12-start": ("SZ-12", 5500, []),
    "sz12-menu": ("SZ-12", 10500, [(5000, "press", "menu"), (6000, "press", "down"), (6700, "press", "ok"), (7700, "press", "menu"),
                                   (8400, "press", "menu"), (9200, "press", "play")]),
    "sp600-start": ("SP-600UZ", 5000, []),
    "sp600-menu": ("SP-600UZ", 10000, [(3500, "press", "menu"), (4200, "press", "up"), (4900, "press", "ok"), (7000, "press", "down"),
                                       (7700, "press", "ok"), (8500, "press", "menu")]),
    "mju7000-start": ("mju 7000", 3500, []),
    "mju7000-menu": ("mju 7000", 11000, [(3000, "press", "menu"), (4500, "press", "right"), (5200, "press", "ok"), (6200, "press", "menu"),
                                         (7200, "press", "left"), (7900, "press", "ok"), (8700, "press", "play"), (9800, "press", "menu")]),
    "xz10-start": ("XZ-10", 7000, []),
    "xz10-menu": ("XZ-10", 14000, [(6500, "press", "menu"), (8500, "press", "down"), (9500, "press", "ok"), (10500, "press", "menu"), (12000, "press", "menu")]),
}


def anomalies(m, known=()):
    """What must never happen, as a list of sentences. known: (place, register) polls that are in the reference."""
    out = []
    if m.stop_reason != "time limit":
        out.append(f"the processor stopped: {m.stop_reason}")
    if m.bad:
        out.append(f"access to memory that does not exist: 0x{m.bad[0]:08X} from 0x{m.bad[1]:08X}")
    waiting = m.pending & m.enabled()
    m.acknowledged = 0
    m.run(20, until_ms=m.ms + 120)
    stuck = [n for n in range(128) if waiting & m.pending & m.enabled() & ~m.acknowledged & 1 << n]
    if stuck:
        out.append(f"interrupts that nobody takes: {stuck}")
    for (at, a), n in m.guessed.items():
        if known is not None and [hex(at), hex(a)] not in known and n > 8:
            out.append(f"made-up answers for 0x{a:08X}, read {n} times at 0x{at:X}")
    if len(m.working) > 4:
        out.append(f"{len(m.working)} pieces of picture work are waiting")
    movie = getattr(m, "movie", None)
    if movie and movie.error:
        out.append(f"movie encoder: {movie.error}")
    return out


DATE = 1356998400                                           # 1 January 2013: exact runs always start then


def new_camera(model, data, kept, live=False):
    """kept: the memories that outlive the camera's power, {"parts": .., "backup": ..}; they are changed."""
    m = x.LabCamera(*data, parts=kept["parts"], card=x.blank_card(), live=live, model=model)
    kept["parts"] = m.parts
    m.set_date(DATE, kept["backup"])
    return m


def load(path):
    with open(path, "rb") as f:
        return pickle.load(f)


def first_start(model, data, path):
    """The camera's first days: set up by its owner, factory settings, switched off. Exact, so always the same."""
    kept = {"parts": None, "backup": bytearray(256)}
    if not x.set_up(lambda: new_camera(model, data, kept)):
        raise RuntimeError(f"the set-up of the {model['name']} went wrong")
    kept["parts"] = {k: bytearray(v) for k, v in kept["parts"].items()}
    with open(path, "wb") as f:
        pickle.dump(kept, f)


def exact(name, model, data, start):
    """One exact run, as {layer: list}."""
    _, length, actions = EXACT[name]
    m = new_camera(model, data, load(start))
    for ms, what, value, *held in actions:
        if what == "press":
            m.press(value, ms, *held)
        else:
            m.at(ms, getattr(m, what), *(value if isinstance(value, tuple) else (value,)))
    screens, shot = [], None
    for ms in range(500, length + 1, 500):
        m.run(3600, until_ms=ms)
        shot = x.snapshot(m)
        size, area, view, layers, colours, box = shot
        planes, sizes = [data for _, _, data in layers], [(w, h) for w, h, _ in layers]
        screens.append([ms, *map(sha, (view, *planes, repr((size, area, sizes, colours, box)).encode()))])
    blocks = {}
    for a, (how, _) in m.first.items():
        blocks.setdefault(a >> 12, []).append((a, how))
    layers = {
        "screens": screens,
        "files": [[n, len(d), sha(d)] for n, d in x.card_files(m.card).items()],
        "flash": [[f["op"], f["partition"], f["sector"], f["count"], f["ok"]] for f in m.flash_log],
        "sounds": [[s[0], s[1], s[2], len(s[3]), sha(bytes(s[3]))] for s in m.sounds],
        "tasks": [[k, hex(v["entry"]), v["priority"]] for k, v in sorted(m.tasks.items())] + [["started", s["task"]] for s in m.started],
        "interrupts": [[n, c] for n, c in sorted(m.answered.items())],
        "registers": [[f"{b:X}000", len(v), sha(repr(v).encode())] for b, v in sorted(blocks.items())],
        "made up": sorted([hex(at), hex(a)] for at, a in m.guessed),
    }
    odd = anomalies(m, None)
    return layers, odd, x.render(shot)


def compare(old, new):
    """What differs, one sentence per layer."""
    out = []
    for layer in new:
        a, b = old.get(layer, []), new[layer]
        if a == b:
            continue
        at = next((i for i, (p, q) in enumerate(zip(a, b)) if p != q), min(len(a), len(b)))
        was, now = (v[at] if at < len(v) else "nothing" for v in (a, b))
        out.append(f"{layer}: {len(a)} -> {len(b)} items, first difference at {at}: {was} -> {now}")
    return out


def job(args):
    name, model, data, start, folder = args
    t = time.time()
    try:
        layers, odd, picture = exact(name, model, data, start)
        picture.save(os.path.join(folder, name + ".png"))
        return name, layers, odd, time.time() - t
    except Exception:
        return name, None, [traceback.format_exc()], time.time() - t


# ---- live runs ----------------------------------------------------------------------------------------------------

class Live:
    """A camera as the window has it, at the speed of a real one or as fast as this PC can."""
    def __init__(self, model, data, start):
        self.data = data
        self.m = new_camera(model, data, load(start), live=True)
        self.wait(6000)

    def wait(self, ms, paced=False):
        m, t, a = self.m, time.time(), self.m.ms
        while m.ms < a + ms and m.stop_reason == "time limit":
            m.run(30, until_ms=min(a + ms, m.ms + (10 if paced else ms)))
            ahead = (m.ms - a) / 1000 - (time.time() - t)
            if paced and ahead > 0:
                time.sleep(ahead)
        return (m.ms - a) / (time.time() - t) / 1000

    def press(self, name, ms=130, then=600):
        self.m.press(name, self.m.ms + 1, ms)
        self.wait(then)

    def files(self):
        return list(x.card_files(self.m.card).items())

    def set_movie(self, value):
        self.m.uc.uc.mem_write(self.m.place("movie size"), bytes((value,)))

    def close(self):
        self.m.uc.going = False


def must(condition, text):
    if not condition:
        raise AssertionError(text)


def live_photo(c):
    """Three photos of two scenes: each file must decode completely and show its scene."""
    import numpy as np
    from PIL import Image
    import xz2_image
    worst = 0
    for i, scene in enumerate((BIRD, None, BIRD)):
        c.m.PICTURE = scene
        c.m.prepare()
        c.wait(1200)
        before = len(c.files())
        c.m.press("half", c.m.ms + 1, 1500)
        c.m.press("shutter", c.m.ms + 800, 300)
        c.wait(6000)
        must(len(c.files()) == before + 1, f"photo {i + 1}: {len(c.files()) - before} files instead of 1")
        image = Image.open(io.BytesIO(c.files()[-1][1]))
        image.load()
        must(image.size == (3968, 2976), f"photo {i + 1} is {image.size}")
        frame = xz2_image.developed_frame(*x.scene(scene), c.m.taken)
        planes = xz2_image.planes(frame)
        want = Image.merge("YCbCr", [p.resize((160, 120)) for p in planes])
        off = np.abs(np.asarray(image.convert("YCbCr").resize((160, 120)), int) - np.asarray(want, int)).mean()
        must(off < 4, f"photo {i + 1} does not show its scene (off by {off:.1f})")
        worst = max(worst, off)
    return f"3 photos, off by {worst:.1f} of 255 at most"


def live_movie(c):
    """Full HD, twice, then played back."""
    import av
    c.m.PICTURE = BIRD
    c.set_movie(1)
    for seconds in (5, 3):
        c.press("movie", then=seconds * 1000 + 1300)
        c.press("movie", then=5000)
    must(len(c.files()) == 2, f"{len(c.files())} files instead of 2")
    said = []
    for name, data in c.files():
        with av.open(io.BytesIO(data)) as f:
            video, sound = f.streams.video[0], f.streams.audio[0]
            must((video.width, video.height) == (1920, 1080), f"{name} is {video.width} x {video.height}")
            rate = float(video.average_rate)
            must(abs(rate - 29.97) < 0.02, f"{name} has {rate:.2f} pictures a second")
            pictures = sum(1 for _ in f.decode(video=0))
            frames, long = video.frames, float(sound.duration * sound.time_base)
        must(pictures == frames, f"{name}: {pictures} of {frames} pictures decode")
        must(abs(pictures / 29.97 - long) < 0.1, f"{name}: picture {pictures / 29.97:.2f} s, sound {long:.2f} s")
        said.append(f"{long:.1f} s")
    lost = c.m.movie.lost
    c.press("play", then=3000)
    c.press("ok", then=900)
    c.press("ok", then=700)
    before, t = c.m.movie.count, c.m.ms
    c.wait(1500, paced=True)
    pace = (c.m.movie.count - before) / (c.m.ms - t) * 1000
    must(28.5 < pace < 31.5, f"playback runs at {pace:.1f} pictures a second")
    return f"{' and '.join(said)}, {lost} pictures lost, playback {pace:.1f} a second"


def live_exposure(c):
    """Darker and brighter light must not change the picture much: the firmware's own exposure control has to follow."""
    seen = []
    for light in (300, 1500, 9000):
        c.m.SCENE = light
        c.wait(4000)
        seen.append(c.m.metered / c.m.LEVEL)
    must(all(0.5 <= v <= 2 for v in seen), "live view is off by " + ", ".join(f"{v:.2f}" for v in seen) + " times")
    return "light x 1, 5, 30: live view at " + ", ".join(f"{v:.2f}" for v in seen)


def live_speed(c):
    c.wait(500)
    speed = c.wait(4000)
    c.press("menu", then=300)
    keys = min(c.wait(300) for _ in range(5) if not c.press(("down", "up")[_ % 2], then=60))
    must(speed > 0.95, f"live view runs at {speed:.0%} of a real camera")
    return f"live view {speed:.0%}, under quick key presses {keys:.0%} at the slowest"


def live_sleep(c):
    """A minute without a key: it must fall asleep with its lens out, wake up with MENU, and switch off by itself after a longer sleep."""
    model, kept, at = c.m.model, {"parts": c.m.parts, "backup": c.m.backup}, c.m.zoom_at

    def until_off(m, ms):
        while m.ms < ms and not m.left and m.stop_reason == "time limit":
            m.run(30, until_ms=m.ms + 100)
        m.uc.going = m.left is None
        return m.left

    left = until_off(c.m, 75000)
    must(left and left["asleep"], "it did not fall asleep")
    must(abs(c.m.zoom_at - at) < 50, "the lens moved")
    slept, said = c.m.off, {}
    for how in ("timer", "menu"):
        m = c.m = x.LabCamera(*c.data, parts={k: bytearray(v) for k, v in kept["parts"].items()}, card=x.blank_card(), live=True,
                              model=model, woken=(left, how))
        m.set_date(DATE, bytearray(kept["backup"]))
        if how == "menu":
            m.at(150, m.hold, how, False)
        said[how] = until_off(m, 4000), m.zoom_at
    must(said["timer"][0] and not said["timer"][0]["asleep"] and said["timer"][1] < 600, "the sleep timer did not switch it off with the lens in")
    must(said["menu"][0] is None and abs(said["menu"][1] - at) < 50, "MENU did not wake it")
    must(max(v for _, v in x.render(x.snapshot(c.m)).getextrema()) > 100, "the screen is black after waking")
    return f"asleep after {slept / 1000:.0f} s, woken by MENU; after {left['seconds']} s of sleep it switches off"


def live_job(args):
    name, model, data, start, known = args
    c, text = None, ""
    try:
        c = Live(model, data, start)
        text = LIVE[name](c)
        return name, text, anomalies(c.m, known)
    except AssertionError as e:
        return name, text, [str(e)]
    except Exception:
        return name, text, [traceback.format_exc()]
    finally:
        if c:
            c.close()


def separate(jobs):
    """Every run in a process of its own: an emulated camera takes nearly 1 GB, and Python does not give it back."""
    return cf.ProcessPoolExecutor(jobs, mp_context=multiprocessing.get_context("spawn"), max_tasks_per_child=1)


LIVE = {"photo": live_photo, "movie": live_movie, "exposure": live_exposure, "speed": live_speed, "sleep": live_sleep}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("firmware", nargs="+")
    ap.add_argument("--only", nargs="+", choices=[*EXACT, *LIVE], metavar="NAME", help="some of: " + ", ".join([*EXACT, *LIVE]))
    ap.add_argument("--jobs", type=int, default=max(1, min(4, (os.cpu_count() or 2) - 1)), help="runs at a time; each needs about 1 GB of memory")
    ap.add_argument("--record", metavar="REASON", help="write golden.json; the reason is kept in it")
    ap.add_argument("--pictures", metavar="FOLDER", help="keep the last screen of every exact run here")
    a = ap.parse_args()
    golden = {"runs": {}, "history": []}
    if os.path.exists(GOLDEN):
        with open(GOLDEN, encoding="utf-8") as f:
            golden = json.load(f)
    movies = xz2_movie.available()
    firmware, bad, t0 = {}, 0, time.time()
    for path in a.firmware:
        try:
            model, *data = san_probe.load_update(path)
        except (OSError, ValueError) as e:
            sys.exit(f"{path}: {e}")
        firmware[model["name"]] = model, data
    with tempfile.TemporaryDirectory() as folder, separate(a.jobs) as pool, separate(1) as alone:
        pictures = a.pictures or folder
        os.makedirs(pictures, exist_ok=True)
        starts = {n: os.path.join(folder, n) for n in firmware}
        print("setting up new cameras, which can take 20 minutes with an XZ-10 and a few without", flush=True)
        setups = {pool.submit(first_start, model, data, starts[n]): n for n, (model, data) in firmware.items()}
        for f in cf.as_completed(setups):
            f.result()
            print(f"  {setups[f]} ready after {time.time() - t0:.0f} s", flush=True)
        print(f"first power-on done, {time.time() - t0:.0f} s", flush=True)
        wanted = [n for n in EXACT if EXACT[n][0] in firmware and (not a.only or n in a.only) and (movies or n != "xz2-movie")]
        todo = [(n, *firmware[EXACT[n][0]], starts[EXACT[n][0]], pictures) for n in wanted]
        if not movies:
            print("movies are not checked: pip install -r requirements-movies.txt", flush=True)
        new = {}
        for f in cf.as_completed([pool.submit(job, t) for t in todo]):
            name, layers, odd, took = f.result()
            if layers:
                new[name] = layers
                old = golden["runs"].get(name)
                if not a.record:
                    odd += compare(old, layers) if old else ["not in golden.json yet: use --record"]
            bad += bool(odd)
            print(f"{'BAD ' if odd else 'good'} {name} ({took:.0f} s)", *("\n       " + o for o in odd), flush=True)
        if "XZ-2" in firmware and not a.record:
            known = [p for run in golden["runs"].values() for p in run["made up"]]
            for name in LIVE:
                if (not a.only or name in a.only) and (movies or name != "movie"):          # one at a time, with the PC to itself
                    name, text, odd = alone.submit(live_job, (name, *firmware["XZ-2"], starts["XZ-2"], known)).result()
                    bad += bool(odd)
                    print(f"{'BAD ' if odd else 'good'} live {name}: {text}", *("\n       " + o for o in odd), flush=True)
    if a.record and not bad:
        changed = sorted(n for n in new if golden["runs"].get(n) != new[n])
        golden["runs"].update(new)
        golden["history"].append({"date": time.strftime("%Y-%m-%d"), "reason": a.record, "changed": changed})
        with open(GOLDEN, "w", encoding="utf-8", newline="\n") as f:
            f.write('{\n "history": ' + json.dumps(golden["history"]) + ',\n "runs": {\n' + ",\n".join(
                f'  "{n}": {{\n' + ",\n".join(f'   "{k}": {json.dumps(v, separators=(",", ":"))}' for k, v in r.items()) + "\n  }"
                for n, r in sorted(golden["runs"].items())) + "\n }\n}\n")
        print(f"golden.json written; changed: {', '.join(changed) or 'nothing'}")
    print(f"\n{'All good' if not bad else f'{bad} BAD'}, {time.time() - t0:.0f} s")
    return min(bad, 1)


if __name__ == "__main__":
    sys.exit(main())
