# The Sanyo-built Olympus family

What the firmware of eleven other models says about them, and how the emulator is shared between cameras. All numbers come
from the update files; nothing was checked on real cameras.

## The files

| File | Camera | Chip in the text | Processor | Container |
|---|---|---|---|---|
| `c3020.bin` | C-3100Z / C-3020Z | SX374 | **SPARC**, big-endian | not scrambled |
| `c4000.bin` | C-4100Z / C-4000Z | SX575 | **SPARC**, big-endian | not scrambled |
| `c5060.bin` | C-5060WZ | SX756 | ARM, no memory protection set up | not scrambled |
| `SAN_E_269` | SP-310 (sister of the SP-350) | SX854 | ARM | scrambled |
| `SAN_E_321` | SP-550UZ | SG155 | ARM | scrambled |
| `SAN_E_372` | FE-370 / X-880 / C-575 | SG274 | ARM | scrambled |
| `SAN_E_371` | mju 1060 / Stylus 1060 | SG351 | ARM | scrambled |
| `SAN_E_392` | mju 7000 / Stylus 7000 | SG357 | ARM | scrambled |
| `SAN_E_432` | SP-600UZ | SG474 | ARM | scrambled |
| `SAN_E_541` | SZ-12 | SG576 | ARM | scrambled, five records |
| `SAN_E_546` | XZ-10 | SG754 ("EV7") | ARM | scrambled, 256-byte record headers, program packed with LZSS |
| `SAN_E_531` | XZ-2, the reference ("EV6") | | ARM | scrambled |

The C-3020Z and C-4000Z are from before Sanyo changed to ARM. They share nothing with the rest and would need another
processor core as well as another set of devices, so they are out of reach for this emulator.

## Shared code

How much of the code of the camera on the left is also in the one above, in percent (`san_port.py --family`):

| | C-5060 | SP-310 | SP-550 | FE-370 | 1060 | 7000 | SP-600 | SZ-12 | XZ-2 | XZ-10 |
|---|---|---|---|---|---|---|---|---|---|---|
| C-5060WZ | | 38 | 21 | 7 | 7 | 7 | 5 | 4 | 2 | 4 |
| SP-310 | 30 | | 43 | 14 | 15 | 14 | 8 | 6 | 3 | 5 |
| SP-550UZ | 13 | 33 | | 27 | 28 | 26 | 15 | 11 | 5 | 9 |
| FE-370 | 4 | 9 | 24 | | 89 | 74 | 33 | 24 | 11 | 18 |
| mju 1060 | 3 | 7 | 18 | 66 | | 81 | 27 | 19 | 9 | 14 |
| mju 7000 | 2 | 6 | 16 | 51 | 76 | | 32 | 22 | 11 | 15 |
| SP-600UZ | 2 | 3 | 9 | 22 | 24 | 30 | | 49 | 22 | 33 |
| SZ-12 | 1 | 2 | 6 | 15 | 16 | 19 | 46 | | 28 | 45 |
| XZ-2 | 1 | 1 | 2 | 6 | 6 | 8 | 17 | 23 | | 37 |
| XZ-10 | 1 | 2 | 4 | 9 | 9 | 11 | 25 | 36 | 36 | |

So the same code does turn up at other addresses, but mostly between neighbours. An address is best carried along the chain,
one generation at a time: XZ-2, XZ-10, SZ-12, SP-600UZ, mju 7000, mju 1060 or FE-370, SP-550UZ, SP-310, C-5060WZ.

## How one emulator serves several cameras

The idea is that of [om-emu](https://github.com/flatpanda/om-emu): the emulator names a place in the firmware, and a table
gives its address for each camera.

- `xz2_boot.py` contains no firmware addresses. It asks for `place("flash read")`.
- `san_models.py` has one table per camera: about 50 places, moved register blocks, the button matrix, interrupts.
- `san_port.py` fills such a table by comparing two programs. It pairs runs of instructions that occur once in both, then what
  their calls lead to, then data by the instructions that load it. For the XZ-10 it finds 37 of 48 places. All agree with what
  was found by hand; the others were settled by hand, with the reason next to them, or are `None`.
- **A place that is `None` is refused, never guessed.** Using it raises an error that names it.
- An unknown program is refused as well: tables are chosen by the SHA-256 of the main program.

## XZ-10: what differs from the XZ-2

| Subject | XZ-2 (EV6) | XZ-10 (EV7) |
|---|---|---|
| Buttons | matrix of 5 columns, mask 0x718CE7 | 6 columns, mask 0x60C31C7; the movie button is a switch (bit 9). Key codes are the same |
| Moved blocks | 0x8000, 0xA003, 0xA005, 0xA006 | 0xE200, 0xE230, 0xE235, 0xE236, the registers inside unchanged |
| RAM seen at | 0x40000000, 0x60000000 | also 0x20000000 |
| I2C | 0xE1100000, Samsung S3C layout | another controller, two ports, 0xE1100000 and 0xE1100400 |
| Copying | 0xF0160000 | also a two-dimensional engine, 0xF0164000, interrupt 32 |
| Image processor, resizer | 0xF0180010 and 0xF01A0020 choose the channels that interrupt | these two are gone, all others are the same. Any start field that is not 0 arms its channel: 1 now, 4 every frame, 0x20 after another channel |
| Stabiliser | drivers at 0xA003 | step motors at 0xE23A4050. At power-on each is stepped until its light sensor (0xE2300424, one half-word each) changes |
| Focus home sensor | pin 2.10 | pin 4.12 |
| Idle loop | sleeps with interrupts on | sleeps with interrupts off and lets them in afterwards |
| Interrupts | 42 in use | 40 of these with the same number; new: 32, 44, 83, 121 |

**Works:** start with lens and stabiliser search, first-time setup (language, date, home city), live view with exposure values, menus,
buttons, clock, settings kept in flash.
**Does not work:** taking photos and movies (the raw picture leaves the sensor by a way that is not modelled), so also playback;
exposure does not follow the light. Untested: touch screen, sound, USB, HDMI.
**Guessed:** that the motors at 0xE23A4050 belong to the stabiliser, and where they rest; interrupt 121 once per frame.

## SZ-12 and SP-600UZ: what differs from the XZ-2

| Subject | SZ-12 | SP-600UZ |
|---|---|---|
| Program | at 0; interrupt table at 0x57EA0004 | at 0x40000000 |
| Interrupt controller | same | older: 0xF0040000, 32 lines, each with a priority and a source number; the source numbers are the same |
| Timers | same | 0xF0084000, registers inside unchanged |
| I2C | same | older block at 0xE1100000, laid out like the one in NEC's V850, interrupt 11 |
| Display | same | older: 240 lines, one colour table for both overlays |
| Clock | power chip at I2C 0x60; days and months count from 0 | power chip read bit by bit over pins; seconds since 1990 in 0x41 to 0x44, date-valid flag in 0x51 |
| Flash | through devices | through devices |
| Buttons | same matrix, other positions | same; zoom and movie are on it too |
| Battery and other analogue inputs | same | 0xF01502A0 to 0xF01502B0 |

By way of the XZ-10, 18 of the SZ-12's places were found automatically; the rest were found by hand or are `None`.

**Works on both:** start, first-time setup, English menus, clock, settings kept in flash, power off and on. The SZ-12 also has live view.
**Does not work on either:** taking a photo (the camera gets stuck after the shutter button), zoom. USB, HDMI and sound are untested.
**Skipped:** the lens start-up and parking (four functions return at once), and on the SP-600UZ the sensor's serial number.
**Wrong on the SZ-12:** the live picture is too bright; it comes up in super macro with ISO High. Movies are untested.
**Wrong on the SP-600UZ:** live view and playback stay black; movie time is 0:00, so the movie button says "CARD FULL"; for a moment after the start it
reports "EXTRDAT DATA NON EXIST", because the built-in manual is not in the update file.

One rule learned here holds for all cameras: when the resizer reads straight from the JPEG decoder (its source is the decoder's
destination), only a few lines are kept in the chip and nothing is written to memory.

## One set of controls

`san_controls.py` names the controls once for all cameras (`ok`, `menu`, `tele`, `movie` ...), with their label and key. The table of a
camera says where each one is wired; a camera without a control has no entry, and the window leaves it out.

## Next in the chain

First trials only, with tables that are not in the program yet. The mju 7000, mju 1060, FE-370 and SP-550UZ start their tasks with the SP-600UZ's older blocks,
but show nothing so far.

- Interrupts enter through a table of pointers at the top of memory: 0x43FFFFE4 (mju 7000, mju 1060) or 0x41FFFFE4 (FE-370, SP-550UZ).
- A second small processor has the keys, clock and battery. It is on a serial line at 0xF008C000 and asks for every byte with interrupt 0.
  A message is one byte with type and number, its data, 0 and 0xA5; both sides send back what they got. `Helper` in `xz2_boot.py` speaks this,
  but does not know most of the answers yet.
- The SP-310 and C-5060WZ are linked at 0x10000.
