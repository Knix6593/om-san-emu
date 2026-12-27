#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""What differs between the cameras the emulator can run. Everything else in xz2_boot.py is shared.

The XZ-2 is the reference: each place in its firmware that the emulator needs has a name here. For another camera
san_port.py looks for the same places by comparing code and prints a table like the ones below. This follows the way om-emu
(https://github.com/flatpanda/om-emu, MIT licence) carries its addresses from one camera to the others: a place that cannot
be found safely is None, and the emulator refuses to use it rather than guess. Lines marked "by hand" were not found by
the tool, or it was unsure.

  start    where the program runs; places are absolute, so they include it
  records  names of the resource records in the update file
  flash    how its lowest flash calls look: "partitions" (device, partition, sector, count, buffer) or "devices", where
           each partition is a device of its own (partition, sector, count, buffer)
  flash chip   milliseconds for a page of 2 KB to be read or written, bus included, and for a block of 64 pages to be erased: typical
           values for OneNAND, not measured on a camera. copies: partitions whose new contents go to another block first
  resources   (partition, sector) in flash of each resource record of the update file
  places   addresses in the firmware
  zeros    partitions that are zero in a new camera, not erased
  internal    (partition, sectors) that are the internal memory: 0x32 for a place of its own, whose size is made up, or the start of
           partition 0x69 (entry 8 of its flash map). On the XZ-2 an update writes the program there, so it cannot be that
  preloaded   (partition, sectors, address): what the boot loader, which is not in the update file, leaves in RAM
  older i2c   True: the I2C block is another one, see XZ2.i2c_older()
  older display   True: other places in the display's registers, see older_snapshot()
  cards    the memory cards it takes, names from xz2_card.py
  windows  where RAM appears besides 0
  moved    register blocks at another address than on the XZ-2, 64 KB or 4 KB: first digits here -> there
  lines    True: the older interrupt controller, see XZ2.int_lines() in xz2_boot.py
  controls    what the camera has, under names that mean the same on all of them (san_controls.py): (register or pin port, bit)
  has      more of it: rear dial, front ring, sockets; modes: names on the mode dial, positions 1, 2, ...
  labels   other names for controls, where the camera's are different
  set-up   what a new owner does, one text per switching on: keys, ":" ms to wait after it (550), and waiting times
  ready    registers that must read as something for the start to go on
  sleep    True: it can sleep and be woken, see LabCamera.fall_asleep(). Tried out on the XZ-2 only

Cameras of 2009 and before have some of these as well:
  helper   what their second processor, which has the keys, clock and battery, says switched the camera on; see class Helper
  vectors  a table in RAM through which exceptions go
  device first     True: the lowest storage calls take (device, sector, buffer, count), and there are calls that ask for a card
  older images     True: the image processor and resizer are laid out differently, see older_scale()
  older stabiliser True: the image stabiliser is reached through a mailbox, see class OlderStabiliser
  jpeg interrupt   its number, where it is not 30
  made     (partition, first byte, contents) in flash that come from neither the update file nor the camera, but from its maker
"""

import xz2_card

BUTTONS, SWITCHES = 0x80000310, 0x80000314                 # after "moved"; pressed = 0
KEY, NEWS = "key", "news"                                  # for the helper: a key's code, or messages for pressed and released


def camera(base, own):
    """A camera like another one, but with its own places: none are taken over."""
    return {**base, "labels": {}, "sleep": False, **own, "places": {**dict.fromkeys(base["places"]), **own["places"]}}


DATE = "up right up right up right up right up "           # year, month, day, hour, minute: the first value each
RESET = "menu:2500 ok:700 down:700 ok:900 ok:900 up:700 ok:2500 menu:1000"         # Menu > Reset, as the factory did

XZ2 = {
    "name": "XZ-2", "update": "SAN_E_531_1300", "chip": "EV6",
    "sha256": "1552da3c0bb3d829a23f7c17426673e86fcaf33bee0cc714db9a1b6fac38479d",          # v1.3, main record
    "start": 0, "vectors": 0, "helper": False, "records": ("ND1", "ND2"), "flash": "partitions", "resources": ((0x69, 0xA000), (0x69, 0x18600)), "internal": (0x32, 0xA000),
    "flash chip": {"read": 0.08, "program": 0.3, "erase": 2.0, "copies": (0x68, 0x6C)},
    "preloaded": ((0x68, 0x100, 0x6FFBF000), (0x6C, 0x100, 0x6FFDF000), (0x67, 0x1C0, 0x6FF7F000)),
    "places": {
        # kernel
        "create task": 0x3CF0, "start task": 0x3FA0, "wait for interrupt": 0xBEC,
        "store delay loops": 0x1520,                    # how many delay loops fit in 16 us, measured at start-up
        "idle loop": None,                              # an idle task that branches to itself instead of sleeping
        "after idle": None,                             # where the idle loop lets interrupts in again, if it sleeps without
        "interrupt table": 0x6FDFF004,                  # 128 x {handler, flags}
        # flash, one level above the chip
        "flash read": 0xB5FC, "flash write": 0xB64C, "flash size": 0xB724, "flash query": 0xB794,
        "flash 1": 0xB2B8, "flash 2": 0xB30C, "flash 3": 0xB350, "flash 4": 0xB504, "flash 5": 0xB54C, "flash 6": 0xB5A4,
        "flash 7": 0xB69C, "flash 8": 0xB764, "flash room": 0xB6E4,
        # internal memory and card, lowest level
        "internal 1": 0xBAF4, "internal 2": 0xBB4C, "internal read": 0xBBA4, "internal write": 0xBC04, "internal 3": 0xBC64,
        "internal 4": 0xBC9C, "internal 5": 0xBCF4, "internal 6": 0xBD3C, "internal size": 0xBD84,
        "card 1": 0xB89C, "card read": 0xB8CC, "card write": 0xB914, "card fill": 0xB95C, "card 2": 0xB9A4,
        "card size": 0xB9E4, "card 3": 0xBA1C, "card query": 0xBA74,
        "factory update": 0x35FDEC,                     # looks for FIRMWARE.BIN on a locked card
        # the rest
        "first message": 0x4C7E40, "power off": 0x621A7C, "focus sensor": 0xEC340,
        "viewfinder read": 0x72A8F0, "viewfinder write": 0x72A920,
        "focus position": 0x6FE08148, "iris position": 0x6FE08060, "grey filter": 0x6FE080FC,
        "exposure": 0x6FE0AA30,                         # of the frame being taken: microseconds, then gain x 100
        "movie size": 0x6FE1E545,
        "white balance": 0x6FE1D473,                    # as chosen: 0 automatic, 1 sun, 2 bulb, 4 clouds, 8 shade, 12 fluorescent
        "white balance found": 0x6FE0ABC4,              # for the photo, before bracketing: red, at +8 blue; 0x100 = 1
    },
    "windows": (0x40000000, 0x60000000), "moved": {}, "lines": False, "older i2c": False, "older display": False, "ready": {},
    "controls": {                                       # name: (register or pin port, bit)
        "ok": (BUTTONS, 0), "down": (BUTTONS, 1), "left": (BUTTONS, 5), "menu": (BUTTONS, 6), "play": (BUTTONS, 10),
        "up": (BUTTONS, 11), "info": (BUTTONS, 15), "right": (BUTTONS, 16), "movie": (BUTTONS, 20),
        "tele": (BUTTONS, 21), "wide": (BUTTONS, 22),
        "usb": (SWITCHES, 1), "power": (SWITCHES, 2), "shutter": (SWITCHES, 3), "half": (SWITCHES, 4),
        "fn1": (SWITCHES, 8), "fn2": (SWITCHES, 7), "lever": (SWITCHES, 14),
        "av": (2, 14), "flash-up": (2, 0), "bit9": (SWITCHES, 9)},
    "panel": (720, 480), "touch": True,
    # The chip that keeps the time: I2C address, registers for second to year, (register, bit) for "date was set" and "never without power"
    "clock": {"chip": 0x30, "registers": range(0xB, 0x11), "month shift": 3, "set": (0xA, 2), "kept": (0xA, 1)},
    "cards": xz2_card.SDXC,
    "set-up": ("8000", "2600 ok " + DATE + "ok ok 3500 " + RESET),
    "labels": {}, "modes": ("iAUTO", "P", "A", "S", "M", "C1", "C2", "SCN", "ART"), "has": ("dial", "ring", "accessory port", "hdmi", "av"),
    # Encoder counts of the lens's end stops and of the vane in the light sensor, where it rests when off, pulses per
    # millisecond at full drive. The upper stop and the speed are guesses.
    "zoom": {"stops": (390, 1800), "vane": (947, 1053), "parked": 427, "speed": 1.0},
    "focus pin": (2, 10), "frame interrupts": (23, 64), "sleep": True,
}

XZ10 = {
    "name": "XZ-10", "update": "SAN_E_546_1101", "chip": "EV7",
    "cards": xz2_card.SDXC,
    "sha256": "85741023db671ea175596c8650da52791eacfafd59e614ae03e46789f4edba3e",          # v1.1, main record, unpacked
    "start": 0, "vectors": 0, "helper": False, "records": ("ND1", "ND2"), "flash": "partitions", "resources": ((0x69, 0xA000), (0x69, 0x18E00)), "internal": (0x69, 0xA000),
    "preloaded": ((0x68, 0x100, 0x6FFBF000), (0x6C, 0x100, 0x6FFDF000), (0x67, 0x1C0, 0x6FF7F000)),
    "places": {
        "create task": 0x2F0C, "start task": 0x31C0, "wait for interrupt": 0xD68, "store delay loops": 0x17C0,
        "idle loop": None,
        "after idle": 0xFAC,                            # by hand: behind the call of 0xC3C in the idle loop at 0xF90
        "interrupt table": None,
        "flash read": 0x42B574, "flash write": 0x42B5C4,
        "flash size": 0x42B69C,                         # by hand: same order and distances as the routines around it
        "flash query": 0x42B70C,
        "flash 1": 0x42B208, "flash 2": 0x42B25C, "flash 3": 0x42B2A0, "flash 4": 0x42B454, "flash 5": 0x42B4C4, "flash 6": 0x42B51C,
        "flash 7": 0x42B614, "flash 8": 0x42B6DC,
        "internal 1": 0x42BA6C, "internal 2": 0x42BAC4, "internal read": 0x42BB1C, "internal write": 0x42BB80, "internal 3": 0x42BBE4,
        "internal 4": 0x42BC1C, "internal 5": 0x42BC74, "internal 6": 0x42BCBC, "internal size": 0x42BD04,
        "card 1": 0x42B814, "card read": 0x42B844, "card write": 0x42B88C, "card fill": 0x42B8D4, "card 2": 0x42B91C,
        "card size": 0x42B95C, "card 3": 0x42B994, "card query": 0x42B9EC,
        "first message": 0x14B308, "power off": 0x2ADA10, "focus sensor": 0x398BE0,
        "viewfinder read": None, "viewfinder write": None,
        "focus position": 0x60F1B878, "iris position": 0x60F1B790, "grey filter": 0x60F1B82C,
        "exposure": None, "movie size": None,
    },
    "windows": (0x20000000, 0x40000000, 0x60000000),
    "lines": False, "older i2c": False, "older display": False, "moved": {0xE200: 0x8000, 0xE230: 0xA003, 0xE235: 0xA005, 0xE236: 0xA006, 0xE100: 0x7100},      # 0xE100: not USB here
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
    "panel": (720, 480), "touch": True,
    # The chip that keeps the time: I2C address, registers for second to year, (register, bit) for "date was set" and "never without power"
    "clock": {"chip": 0x30, "registers": range(0xB, 0x11), "month shift": 3, "set": (0xA, 2), "kept": (0xA, 1)},
    "set-up": ("8000", "6500 ok:2500 " + DATE + "ok:2500 ok:2500 3500 " + RESET),
    "labels": {}, "modes": (), "has": (),               # its mode dial and control ring are not known yet
    "zoom": {"stops": (390, 1800), "vane": (947, 1053), "parked": 427, "speed": 1.0},
    "focus pin": (4, 12), "frame interrupts": (23, 64, 121),        # 121: a guess, live view waits for it
}

# 2012. The device layer of the SP-600UZ on a newer chip. Its lens start is skipped: in real time it often ends in "Zoom Error".
SZ12 = camera(XZ2, {
    "name": "SZ-12", "update": "SAN_E_541_1100", "chip": "EV5",
    "sha256": "0ac272842d8af399b8c5108812246717655a1aaf67264882a8e46ae01e8f15ec",
    "start": 0x0, "records": ("NDATA", "NDAT2"), "flash": "devices", "resources": ((0x69, 0x5C00), (0x69, 0x12D00)),
    "internal": (0x69, 0x5C00),
    "preloaded": ((0x68, 0x60, 0x57FF0000), (0x67, 0xF0, 0x57FD2000)),
    "windows": (0x40000000, 0x50000000, 0x60000000), "panel": (640, 480), "touch": False,
    # Its clock is in a power chip at I2C address 0x60. Days and months count from 0, and a register is read again and again.
    "clock": {"chip": 0x60, "registers": range(0x21, 0x27), "month shift": 0, "stays": True, "from 0": 1,
              "set": (0x2C, 8), "kept": (0x2C, 4)},
    "zoom": {"stops": (390, 1800), "vane": (947, 1053), "parked": 1790, "speed": 6.0}, "frame interrupts": (20, 21, 23, 64),
    "ready": {0xF01502C0: 0x08000C00},                  # battery: full
    "zeros": (0x6C,), "set-up": ("5500 " + DATE + "ok:1500 ok:2500 down:900 ok:3000 1500",),
    "modes": (), "has": (),
    "places": {
        "create task": 0x7438, "start task": 0x76EC, "store delay loops": 0x6CE0, "idle loop": 0x3E0,
        "interrupt table": 0x57EA0004, "flash read": 0x96054, "flash write": 0x960A4, "flash query": 0x96178,
        "flash 1": 0x9601C, "flash 2": 0x960F4, "flash 3": 0x96144, "internal 1": 0x96408, "internal 2": 0x96460,
        "internal read": 0x964B8, "internal write": 0x96518, "internal 3": 0x96578, "internal size": 0x965D0,
        "card 1": 0x96208, "card read": 0x96238, "card write": 0x9626C, "card fill": 0x962B8, "card 2": 0x96304,
        "card size": 0x9634C, "card 3": 0x96374, "card query": 0x963B0,  "lens start": 0x199C58, "lens start 2": 0x1998E8,
        "lens park": 0x19989C, "lens park 2": 0x3B92E0, "focus position": 0x57EA7460,
        "grey filter": 0x57EA73B8,
    },
    "controls": {
        "ok": (BUTTONS, 0), "play": (BUTTONS, 1), "menu": (BUTTONS, 2), "right": (BUTTONS, 5), "movie": (BUTTONS, 6),
        "up": (BUTTONS, 7), "info": (BUTTONS, 10), "left": (BUTTONS, 11), "down": (BUTTONS, 12),
        "usb": (SWITCHES, 1), "power": (SWITCHES, 2), "shutter": (SWITCHES, 3), "half": (SWITCHES, 4),
        "wide": (SWITCHES, 13), "tele": (SWITCHES, 14),
    },
})

# 2010, and an older chip: other interrupt controller, I2C block and display. Its lens is not modelled yet, only declared fine.
# The update file has no "EXTRDAT" (the camera's built-in manual), which it complains about for a moment after the start.
SP600UZ = camera(XZ2, {
    "cards": xz2_card.SDHC, "card at start": True,         # it does not notice another card while it is on
    "name": "SP-600UZ", "update": "SAN_E_432_1101", "chip": "EV4",
    "sha256": "f3c58c296cf8de811e77d3bd7c020d72ebf52d3786b5b8bea811de6ed4a62327",
    "start": 0x40000000, "records": ("NDATA", "NDAT2"), "flash": "devices", "resources": ((0x69, 0x4800), (0x69, 0x11C00)),
    "internal": (0x32, 0x20000),
    "preloaded": ((0x68, 0x80, 0x43FF0000), (0x67, 0xF0, 0x43FD2000)),
    "windows": (0x40000000, 0x60000000), "panel": (640, 480), "touch": False,
    "lines": True, "older i2c": True, "older display": True, "moved": {0xF0084: 0xE1E01},
    # The clock counts seconds in a power chip that is read bit by bit. "valid": running, never without power, date was set
    "clock": {"chip": 0, "since": 1990, "registers": range(0x41, 0x45), "set": (0x45, 1), "kept": (0x45, 0),
              "valid": {0x45: 1, 0x46: 0, 0x51: 1}},
    "zoom": {"stops": (390, 1800), "vane": (947, 1053), "parked": 1790, "speed": 6.0, "interrupt": 16},
    "focus pin": (8, 3, 1), "frame interrupts": (20, 21, 23, 64),
    # analogue inputs, the battery's full; USB block not busy
    "ready": {0xF01502A0: 0x08000800, 0xF01502A4: 0x08000800, 0xF01502A8: 0x08000800, 0xF01502AC: 0x08000800, 0xF01502B0: 0x08000C00,
              0xE1001010: 0x10},
    "set-up": ("4200 menu:700 up:700 ok:2200 left:700 down:700 down:700 down:700 down:700 right:700 down:700 down:700 ok:3300 "
               "down:1000 ok:1600 menu:1200 menu:1000",),     # it does not ask for a language: Setup > language > English
    "modes": (), "has": (), "labels": {"info": "?"},
    "places": {
        "create task": 0x40001120, "start task": 0x400013D4, "idle loop": 0x402BAC3C, "flash read": 0x4034D4BC,
        "flash write": 0x4034D518, "flash query": 0x4034D5A8, "flash 1": 0x4034D484, "internal 1": 0x40351230,
        "internal 2": 0x40351384, "internal read": 0x403512B8, "internal write": 0x403512EC,
        "internal size": 0x403513CC, "card 1": 0x40351030, "card read": 0x40351060, "card write": 0x40351094,
        "card fill": 0x403510E0, "card 2": 0x4035112C, "card size": 0x40351174, "card 3": 0x4035119C,
        "card query": 0x403511D8, "focus sensor": 0x403619D8, "focus position": 0x43F3273C,
        "grey filter": 0x43F32898, "sensor serial": 0x40302450, "power chip read": 0x4057E5B4,
        "power chip write": 0x4057E3B0, "lens start": 0x4049D0AC, "lens start 2": 0x4049D06C, "lens park": 0x404FD02C, "lens park 2": 0x404FD250,
        "zoom drive": 0x40373BB8, "internal fill": 0x40351338,
    },
    "controls": {
        "ok": (BUTTONS, 0), "left": (BUTTONS, 1), "down": (BUTTONS, 2), "menu": (BUTTONS, 3), "right": (BUTTONS, 5),
        "up": (BUTTONS, 6), "play": (BUTTONS, 7), "info": (BUTTONS, 8), "movie": (BUTTONS, 10),
        "tele": (BUTTONS, 11), "wide": (BUTTONS, 12), "usb": (SWITCHES, 1), "power": (SWITCHES, 2),
        "shutter": (SWITCHES, 3), "half": (SWITCHES, 4),
    },
})

# 2009, the oldest so far. A second processor has the keys, clock and battery and sends messages about them. Its lens start is
# skipped, and its stabiliser only declared fine. The numbers of the messages are in the main task's tables, 0x40253EB0 on.
MJU7000 = camera(XZ2, {
    "card at start": True, "cards": xz2_card.XD_AND_MICROSD,                     # microSD through an adapter (MASD-1) in the xD slot
    "name": "mju 7000", "update": "SAN_E_392_1100", "chip": "EV3",
    "sha256": "37b5d1ef1f325dd1caacd8667b6cec5f1d55d8906b1138775f0fe427b15cf155",
    "start": 0x40000000, "vectors": 0x43FFFFE4, "helper": 0xA, "records": ("NDATA", "NDAT2"), "flash": "devices", "device first": True,
    "resources": ((0x69, 0x4000), (0x69, 0xDC00)), "internal": (0x32, 0x20000),
    "preloaded": ((0x68, 0x80, 0x43FF0000), (0x67, 0x100, 0x43FD0000)),
    "windows": (0x40000000, 0x60000000), "panel": (640, 480), "touch": False,
    "lines": True, "older i2c": True, "older display": True, "older images": True, "older stabiliser": True, "jpeg interrupt": 32,
    "moved": {0xF0084: 0xE1E01},
    "clock": {"chip": 0, "since": 1970, "registers": (), "set": (0x45, 1), "kept": (0x45, 0), "valid": {0x45: 1}},      # the helper's
    "zoom": {"stops": (390, 1800), "vane": (947, 1053), "parked": 1790, "speed": 6.0}, "frame interrupts": (20, 21, 23, 64),
    "ready": {0xF0115B10: 0, 0xE1A10024: 0x10000},
    # which languages it has and in what order (0x14: 2, English first), and which font is in the resource records
    "zeros": (0x67,), "made": ((0x67, 0x14, b"\2"), (0x69, 0x16600 * 512, b"MODEL_CODE=SG357  FONT_VERSION=Version 1.000  LANG=ENG\r\n".ljust(512, b"\0"))),
    "set-up": ("5500 menu:2500 right:900 ok:1500 down:900 ok:2000 up:900 ok:2500 menu:1800",),
    "modes": (), "has": (), "labels": {"info": "DISP"},
    "places": {
        "create task": 0x40000BA4, "start task": 0x40000E58, "idle loop": 0x40005500,
        "card present": 0x4004E1EC, "card 1": 0x4004DF64, "card 2": 0x4004DFC0, "card read": 0x4004E00C, "card write": 0x4004E040,
        "card fill": 0x4004E080, "card speed": 0x4004E0C0, "card query": 0x4004E148, "card 3": 0x4004E17C, "xD card present": 0x4004DF34,
        "xD card 1": 0x4004DC64, "xD card 2": 0x4004DD3C, "xD card read": 0x4004DDA8, "xD card write": 0x4004DDE4, "xD card again": 0x4004DD68,
        "card adapter": 0x40059AF4,                     # is that an xD card, or the adapter with a microSD?
        "xD card fill": 0x4004DE24, "xD card size": 0x4004DE74, "xD card query": 0x4004DE9C, "xD card 3": 0x4004DECC,
        "internal 1": 0x4004E284, "internal 2": 0x4004E2BC, "internal read": 0x4004E2F8, "internal write": 0x4004E330,
        "internal size": 0x4004E368, "flash read": 0x4004E3F0, "flash write": 0x4004E4AC,
        "lens start": 0x4013BF8C, "lens start 2": 0x4013BF4C, "lens park": 0x4017C358, "lens park 2": 0x4017C57C,
        "screen": 0x43F836CC,                           # 11 = recording, 1 = playback
    },
    "controls": {
        "up": (KEY, 0x45), "down": (KEY, 0x46), "left": (KEY, 0x47), "right": (KEY, 0x48), "ok": (KEY, 0x49), "menu": (KEY, 0x4A),
        "half": (NEWS, (0x10, None)), "shutter": (NEWS, (None, None)), "tele": (NEWS, (0x71, 0x75)), "wide": (NEWS, (0x72, 0x76)),
        "play": (NEWS, (0x19, None)), "power": (NEWS, (0x14, None)), "info": (KEY, 0x53),
    },
})

MODELS = XZ2, XZ10, SZ12, SP600UZ, MJU7000
BY_PROGRAM = {m["sha256"]: m for m in MODELS}
