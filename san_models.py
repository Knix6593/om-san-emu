#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""What differs between the cameras the emulator can run. Everything else in xz2_boot.py is shared.

The XZ-2 is the reference: each place in its firmware that the emulator needs has a name here. For another camera
san_port.py looks for the same places by comparing code and prints a table like the ones below. This follows the way om-emu
(https://github.com/flatpanda/om-emu, MIT licence) carries its addresses from one camera to the others: a place that cannot
be found safely is None, and the emulator refuses to use it rather than guess. Lines marked "by hand" were not found by
the tool, or it was unsure.

  nd2 sector  where its second resource record is in flash (the first is at 0xA000)
  places   addresses in the firmware
  windows  where RAM appears besides 0
  moved    64 KB register blocks at another address than on the XZ-2: here -> there
  ready    registers that must read as something for the start to go on
"""

BUTTONS, SWITCHES = 0x80000310, 0x80000314                 # after "moved"; pressed = 0

XZ2 = {
    "name": "XZ-2", "update": "SAN_E_531_1300", "chip": "EV6",
    "sha256": "1552da3c0bb3d829a23f7c17426673e86fcaf33bee0cc714db9a1b6fac38479d",          # v1.3, main record
    "nd2 sector": 0x18600,
    "places": {
        # kernel
        "create task": 0x3CF0, "start task": 0x3FA0, "wait for interrupt": 0xBEC,
        "store delay loops": 0x1520,                    # how many delay loops fit in 16 us, measured at start-up
        "after idle": None,                             # where the idle loop lets interrupts in again, if it sleeps without
        "interrupt table": 0x6FDFF004,                  # 128 x {handler, flags}
        # flash, one level above the chip
        "flash read": 0xB5FC, "flash write": 0xB64C, "flash size": 0xB724, "flash query": 0xB794,
        "flash 1": 0xB2B8, "flash 2": 0xB30C, "flash 3": 0xB350, "flash 4": 0xB504, "flash 5": 0xB54C, "flash 6": 0xB5A4,
        "flash 7": 0xB69C, "flash 8": 0xB764,
        "flash copy": 0x6FFBF000, "factory copy": 0x6FF7F000,       # copies the boot loader leaves in RAM
        # internal memory and card, lowest level
        "internal 1": 0xBAF4, "internal 2": 0xBB4C, "internal read": 0xBBA4, "internal write": 0xBC04, "internal 3": 0xBC64,
        "internal 4": 0xBC9C, "internal 5": 0xBCF4, "internal 6": 0xBD3C, "internal size": 0xBD84,
        "card 1": 0xB89C, "card read": 0xB8CC, "card write": 0xB914, "card fill": 0xB95C, "card 2": 0xB9A4,
        "card size": 0xB9E4, "card 3": 0xBA1C, "card query": 0xBA74,
        # the rest
        "first message": 0x4C7E40, "power off": 0x621A7C, "focus sensor": 0xEC340,
        "viewfinder read": 0x72A8F0, "viewfinder write": 0x72A920,
        "palettes": 0x6FE0A898,                         # RAM addresses of the current 256-colour tables
        "focus position": 0x6FE08148, "iris position": 0x6FE08060, "grey filter": 0x6FE080FC,
        "exposure": 0x6FE0AAC4,                         # of the photo: microseconds, then gain x 100
        "movie size": 0x6FE1E545,
    },
    "windows": (0x40000000, 0x60000000), "moved": {}, "ready": {},
    "controls": {                                       # name: (register or pin port, bit)
        "ok": (BUTTONS, 0), "down": (BUTTONS, 1), "left": (BUTTONS, 5), "menu": (BUTTONS, 6), "play": (BUTTONS, 10),
        "up": (BUTTONS, 11), "info": (BUTTONS, 15), "right": (BUTTONS, 16), "movie": (BUTTONS, 20),
        "tele": (BUTTONS, 21), "wide": (BUTTONS, 22),
        "usb": (SWITCHES, 1), "power": (SWITCHES, 2), "shutter": (SWITCHES, 3), "half": (SWITCHES, 4),
        "fn1": (SWITCHES, 8), "fn2": (SWITCHES, 7), "lever": (SWITCHES, 14),
        "av": (2, 14), "flash-up": (2, 0), "bit9": (SWITCHES, 9)},
    "set-up waits": (2600, 550),
    "focus pin": (2, 10), "frame interrupts": (23, 64),
}

XZ10 = {
    "name": "XZ-10", "update": "SAN_E_546_1101", "chip": "EV7",
    "sha256": "85741023db671ea175596c8650da52791eacfafd59e614ae03e46789f4edba3e",          # v1.1, main record, unpacked
    "nd2 sector": 0x18E00,
    "places": {
        "create task": 0x2F0C, "start task": 0x31C0, "wait for interrupt": 0xD68, "store delay loops": 0x17C0,
        "after idle": 0xFAC,                            # by hand: behind the call of 0xC3C in the idle loop at 0xF90
        "interrupt table": None,
        "flash read": 0x42B574, "flash write": 0x42B5C4,
        "flash size": 0x42B69C,                         # by hand: same order and distances as the routines around it
        "flash query": 0x42B70C,
        "flash 1": 0x42B208, "flash 2": 0x42B25C, "flash 3": 0x42B2A0, "flash 4": 0x42B454, "flash 5": 0x42B4C4, "flash 6": 0x42B51C,
        "flash 7": 0x42B614, "flash 8": 0x42B6DC,
        "flash copy": 0x6FFBF000, "factory copy": 0x6FF7F000,       # by hand: sections .camdef and .camadj of its section table
        "internal 1": 0x42BA6C, "internal 2": 0x42BAC4, "internal read": 0x42BB1C, "internal write": 0x42BB80, "internal 3": 0x42BBE4,
        "internal 4": 0x42BC1C, "internal 5": 0x42BC74, "internal 6": 0x42BCBC, "internal size": 0x42BD04,
        "card 1": 0x42B814, "card read": 0x42B844, "card write": 0x42B88C, "card fill": 0x42B8D4, "card 2": 0x42B91C,
        "card size": 0x42B95C, "card 3": 0x42B994, "card query": 0x42B9EC,
        "first message": 0x14B308, "power off": 0x2ADA10, "focus sensor": 0x398BE0,
        "viewfinder read": None, "viewfinder write": None,
        "palettes": 0x60F1ECA8,                         # by hand: loaded at 0x4C2610, as at 0x157650 on the XZ-2
        "focus position": 0x60F1B878, "iris position": 0x60F1B790, "grey filter": 0x60F1B82C,
        "exposure": None, "movie size": None,
    },
    "windows": (0x20000000, 0x40000000, 0x60000000),
    "moved": {0xE200: 0x8000, 0xE230: 0xA003, 0xE235: 0xA005, 0xE236: 0xA006, 0xE100: 0x7100},      # 0xE100: not USB here
    # 0xE1E02520 a serial port; 0xE23A drivers of the lens and stabiliser motors; 0x7100 a reset bit that clears itself
    "ready": {0xE1E02520: 1, 0xE23A3004: 0, 0xE23A4090: 0, 0xE23A0010: 1 << 17, 0xE23A1018: 0, 0x71000000: 0},
    "shift motors": 0xE23A4050, "shift sensors": 0xA0030424,
    # From the key codes, which are the XZ-2's (0x201005x; table at 0x46D1B4). The buttons are a matrix with 6 instead of 5
    # columns. Switches 14 and 26 give two codes that the XZ-2 does not have, 0x2010065 and 0x2010066.
    "controls": {
        "ok": (BUTTONS, 0), "down": (BUTTONS, 1), "left": (BUTTONS, 6), "menu": (BUTTONS, 7), "play": (BUTTONS, 12),
        "up": (BUTTONS, 13), "info": (BUTTONS, 18), "right": (BUTTONS, 19), "tele": (BUTTONS, 25), "wide": (BUTTONS, 26),
        "usb": (SWITCHES, 1), "power": (SWITCHES, 2), "shutter": (SWITCHES, 3), "half": (SWITCHES, 4),
        "fn1": (SWITCHES, 7), "movie": (SWITCHES, 9)},
    "set-up waits": (6500, 2500),                       # ms until it takes keys at its first start, and after OK
    "focus pin": (4, 12), "frame interrupts": (23, 64, 121),        # 121: a guess, live view waits for it
}

MODELS = XZ2, XZ10
BY_PROGRAM = {m["sha256"]: m for m in MODELS}
