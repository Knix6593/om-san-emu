#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""san_patch.py - changes to a firmware, for trying them in the emulator. The update file itself is never written.

    py emu/san_patch.py UPDATE.bin CHANGED.bin -o my.json    what differs between the original and a changed update file, as a patch file
    py emu/san_patch.py UPDATE.bin my.json                   does this patch file fit?

san_debug.py, san_check.py and camera_gui.py take either kind, a patch file or a changed update file, with --patch. A patch file:

    {"name": "Hello", "camera": "XZ-2", "update": "SAN_E_531_1300",
     "patches": [{"at": "0x9BE8D0", "old": "4d656e75", "new": "48696875", "note": "first menu title"}]}

"at" is the address in the running camera; with "in": "ND1" (menus, fonts) or "ND2" it is the place in that resource record instead.
"old" must be what is there, or nothing is applied. A changed update file must have the same layout as the original: its program is
compared byte by byte. Patch files hold a few bytes of the original firmware, so keep those you pass on small.

That something runs here does not mean it is safe on a camera: a real one has parts that this emulator only imitates.
"""
import argparse
import bisect
import json
import re
import sys

import san_probe

GAP = 8                                                     # equal bytes between two changes that still make them one


class Misfit(ValueError):
    pass


def differences(old, new, base=0, where="main"):
    """The patches that turn old into new, which must be as long."""
    if len(old) != len(new):
        raise Misfit(f"{where} is {len(new):,} bytes long and the original {len(old):,}. Only changes in place can be tried.")
    out, step = [], 4096
    for block in range(0, len(old), step):
        if old[block:block + step] == new[block:block + step]:
            continue
        for i in range(block, min(block + step, len(old))):
            if old[i] != new[i]:
                if out and i - out[-1][1] <= GAP:
                    out[-1][1] = i + 1
                else:
                    out.append([i, i + 1])
    return [{"in": where, "at": base + a, "old": bytes(old[a:b]), "new": bytes(new[a:b]), "note": ""} for a, b in out]


def changed_update(path, model, main, records):
    """(patches, warnings) of a changed update file."""
    with open(path, "rb") as f:
        data = f.read()
    image, found, warnings = san_probe.unscramble(data, san_probe.SAN, True), {}, []
    for _, kind, _, fields, at, n in san_probe.records(image):
        if kind in found or kind not in ("MAIN", *model["records"]):
            continue                                        # the resource records contain files with such headers, too
        found[kind] = image[at:at + n]
        if fields.get("SUM", "").isdigit() and int(fields["SUM"]) != sum(image[at:at + n]):
            warnings.append(f"The checksum of {kind} is wrong. The emulator does not mind, a camera would.")
    new = san_probe.expand(found["MAIN"]) if "MAIN" in found else data if len(data) == len(main) else None
    if new is None:
        raise Misfit("This is neither a patch file nor an update file of this kind.")
    if len(new) == len(main) and sum(a == b for a, b in zip(new[::4099], main[::4099])) < len(main) // 4099 * 0.8:
        raise Misfit("Most of this program is different. It looks like another version or camera, whose addresses are not known.")
    out = differences(main, new, model["start"])
    for name, old in zip(model["records"], records):
        if name in found:
            out += differences(old, found[name], 0, name)
    return out, warnings


def read(path, model, main, records):
    """(name, patches, warnings) from a patch file or a changed update file, checked against the original."""
    with open(path, "rb") as f:
        head = f.read(64).lstrip()
    if head[:1] != b"{":
        patches, warnings = changed_update(path, model, main, records)
        return path, patches, warnings
    with open(path, encoding="utf-8") as f:
        try:
            told = json.load(f)
            patches = [{"in": p.get("in", "main"), "at": int(str(p["at"]), 0), "old": bytes.fromhex(p["old"]), "new": bytes.fromhex(p["new"]),
                        "note": p.get("note", "")} for p in told["patches"]]
        except (KeyError, TypeError, ValueError) as e:
            raise Misfit(f"{path} is not a valid patch file: {type(e).__name__} {e}") from None
    if told.get("camera", model["name"]) != model["name"]:
        raise Misfit(f"This patch is for the {told['camera']}, not the {model['name']}.")
    if not model["update"].startswith(told.get("update", model["update"])):
        raise Misfit(f"This patch is for {told['update']}, not {model['update']}.")
    apply(model, main, records, patches)
    return told.get("name", path), patches, []


def apply(model, main, records, patches):
    """[main, record, record] with the patches in it. All of them are checked before any is applied."""
    parts = {"main": main, **dict(zip(model["records"], records))}
    taken = []
    for p in patches:
        name, at, n = p["in"], p["at"] - (model["start"] if p["in"] == "main" else 0), len(p["old"])
        say = f"Patch at 0x{p['at']:X}" + (f" in {name}" if name != "main" else "")
        if name not in parts:
            raise Misfit(f"{say}: there is no such record. This camera has {', '.join(parts)}.")
        if not n or n != len(p["new"]):
            raise Misfit(f"{say}: old and new must have the same length, and not be empty.")
        if at < 0 or at + n > len(parts[name]):
            raise Misfit(f"{say}: outside the program.")
        there = bytes(parts[name][at:at + n])
        if there != p["old"]:
            raise Misfit(f"{say}: expected {p['old'][:16].hex()}, but {there[:16].hex()} is there.")
        if any(name == o and at < b and a < at + n for o, a, b in taken):
            raise Misfit(f"{say}: overlaps another patch.")
        taken.append((name, at, at + n))
    out = {k: bytearray(v) if any(p["in"] == k for p in patches) else v for k, v in parts.items()}
    for (name, a, b), p in zip(taken, patches):
        out[name][a:b] = p["new"]
    return [bytes(v) for v in out.values()]


def pack_sums(model, records, patches):
    """The firmware adds up the bytes of the menu language it loads, and shows "NO FONT" for every text if the sum is wrong. This
    returns the patches that correct the sums of changed languages, unless a patch does so itself.
    A language is a sector whose last word is the sum of everything else, then sectors that begin with MODEL_CODE=."""
    out = []
    for name, data in zip(model["records"], records):
        mine = [p for p in patches if p["in"] == name]
        packs = [m.start() - 512 for m in re.finditer(b"MODEL_CODE=", data) if m.start() % 512 == 0] if mine else []
        for i in {bisect.bisect_right(packs, p["at"]) - 1 for p in mine} - {-1}:
            at, end = packs[i], packs[i] + 512
            old = data[at + 508:at + 512]
            want, total = int.from_bytes(old, "little"), sum(data[at:at + 508])
            while total < want and end < len(data):
                total += sum(data[end:end + 512])
                end += 512
            here = [p for p in mine if at <= p["at"] < end]
            if total != want or not here or any(p["at"] <= at + 511 and p["at"] + len(p["new"]) > at + 508 for p in here):
                continue
            new = (want + sum(sum(p["new"]) - sum(p["old"]) for p in here)).to_bytes(4, "little")
            if new != old:
                out.append({"in": name, "at": at + 508, "old": old, "new": new, "note": "checksum of this menu language, added by san_patch.py"})
    return out


def load(path, files):
    """(camera, [main, record, record] with all patches, the patches, what to tell the user) for an update file and patch files."""
    model, main, *records = san_probe.load_update(path)
    patches, said = [], []
    for f in files or ():
        name, more, warnings = read(f, model, main, records)
        patches += more
        said += [f"{name}: {len(more)} changes, {sum(len(p['new']) for p in more):,} bytes", *warnings]
    sums = pack_sums(model, records, patches)
    if sums:
        said.append(f"checksum corrected for {len(sums)} menu language{'s' * (len(sums) > 1)}")
    return model, apply(model, main, records, patches + sums), patches + sums, said


def into_flash(model, parts, records):
    """A camera's memories with other resource records, as after an update."""
    for (part, at), data in zip(model["resources"], records):
        parts[part][at * 512:at * 512 + len(data)] = data


class Audit:
    """Was the changed code run, and the changed data read? A patch that nothing touches has not been tested."""
    def __init__(self, m, patches):
        from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ
        self.patches = [p for p in patches if p["in"] == "main"]
        self.ran, self.read = [0] * len(self.patches), [0] * len(self.patches)
        for i, p in enumerate(self.patches):
            for base in {0, *m.model["windows"]}:
                a = base + p["at"] - m.model["start"]
                m.uc.hook_add(UC_HOOK_CODE, lambda *_, i=i: self.count(self.ran, i), None, a, a + len(p["new"]) - 1)
                m.uc.hook_add(UC_HOOK_MEM_READ, lambda *_, i=i: self.count(self.read, i), None, a, a + len(p["new"]) - 1)

    @staticmethod
    def count(what, i):
        what[i] += 1

    def lines(self):
        for p, ran, read in zip(self.patches, self.ran, self.read):
            what = f"run {ran} times" if ran else f"read {read} times" if read else "NOT USED in this run"
            yield f"0x{p['at']:X} ({len(p['new'])} bytes{', ' + p['note'] if p['note'] else ''}): {what}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("update", help="the original update file")
    ap.add_argument("changed", help="a changed update file, or a patch file to check")
    ap.add_argument("-o", metavar="FILE", help="write the patch file here")
    a = ap.parse_args()
    try:
        model, _, patches, said = load(a.update, [a.changed])
    except (OSError, ValueError) as e:
        sys.exit(str(e))
    print(*said, sep="\n")
    for p in patches[:40]:
        print(f"  {p['in']:4s} 0x{p['at']:08X}  {len(p['new']):6,} bytes  {p['old'][:8].hex()} -> {p['new'][:8].hex()}  {p['note']}")
    if len(patches) > 40:
        print(f"  and {len(patches) - 40} more")
    if a.o:
        with open(a.o, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"name": a.changed, "camera": model["name"], "update": model["update"],
                       "patches": [{**({"in": p["in"]} if p["in"] != "main" else {}), "at": hex(p["at"]), "old": p["old"].hex(), "new": p["new"].hex(),
                                    "note": p["note"]} for p in patches]}, f, indent=1)
        print(f"written: {a.o}")


if __name__ == "__main__":
    main()
