# SPDX-License-Identifier: GPL-2.0-only
"""The controls of all cameras under common names, whatever a camera calls them or wherever it has them.

A camera's table in san_models.py lists the ones it has, with the register and bit of each: a pocket camera has little more than
the first group, the XZ-2 nearly everything. Window, keyboard and command line use only these names, so that a new camera
needs a table and nothing else. The numbers behind them come from the firmware's own key codes: the direction keys, OK and
MENU have the same codes on every camera so far, others were tried out.
"""

# name: (what it says on the button, what it does, keys)
CONTROLS = {
    # every camera
    "up": ("\u25b2", "Up", ("Up",)), "down": ("\u25bc", "Down", ("Down",)),
    "left": ("\u25c0", "Left", ("Left",)), "right": ("\u25b6", "Right", ("Right",)),
    "ok": ("OK", "OK", ("Return",)), "menu": ("MENU", "Menu, and back", ("Escape",)),
    "play": ("\u25b7", "Playback", ("p",)), "power": ("", "Power: click to switch on or off", ()),
    "shutter": ("", "Shutter: click to focus and shoot; right-click and hold to focus only", ("space",)),
    "half": ("", "Shutter half-way: focus only", ("f",)),
    "tele": ("T", "Zoom in: hold", ("plus", "equal")), "wide": ("W", "Zoom out: hold", ("minus",)),
    # most
    "info": ("INFO", "Information on the screen, or help", ("i",)), "movie": ("", "Movie: click to start and to stop recording", ("r",)),
    "fn1": ("Fn1", "Function button 1", ("1",)), "fn2": ("Fn2", "Function button 2", ("2",)),
    # few
    "flash-up": ("\u2191 UP", "Flash switch: click to raise or lower the flash", ()),
    "lever": ("", "Lever at the lens", ()), "usb": ("", "USB cable", ()), "av": ("", "AV cable", ()),
    "bit9": ("", "An input whose use is not known", ()),
    # not buttons: a camera names these under "has" and "modes"
    "dial": ("", "Rear dial: turn it with the mouse wheel, or click its left or right edge  [ and ]", ()),
    "ring": ("", "Ring around the lens", ()), "mode": ("", "Mode dial: mouse wheel, or click a mode", ()),
}


def label(model, name):
    return model["labels"].get(name) or CONTROLS[name][0]


def hint(name):
    _, does, keys = CONTROLS[name]
    shown = {"Return": "Enter", "Escape": "Esc", "plus": "+", "minus": "-", "space": "Space", "Up": "arrow keys", "Down": "arrow keys",
             "Left": "arrow keys", "Right": "arrow keys"}
    return does + (f"  [{shown.get(keys[0], keys[0].upper())}]" if keys else "")


def keys(model):
    """{key on the PC's keyboard: control} for what this camera has."""
    return {k: n for n, (_, _, ks) in CONTROLS.items() if n in model["controls"] for k in ks}


def has(model, name):
    """Whether a camera has a button, or a dial, ring, socket or touch screen."""
    return name in model["controls"] or name in model["has"] or name == "mode" and bool(model["modes"]) or name == "touch" and model["touch"]
