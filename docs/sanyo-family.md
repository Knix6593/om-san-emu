# The Sanyo-built Olympus family

What the firmware of eleven other models says about them, and how the emulator is shared between cameras. All numbers come
from the update files; nothing was checked on real cameras.

## The files

| File | Camera | Year | Program | Chip | Processor | Cards | Container |
|---|---|---|---|---|---|---|---|
| `c3020.bin` | C-3100Z / C-3020Z | about 2002 | SX374 | SX3 | **SPARC**, big-endian | SmartMedia | not scrambled |
| `c4000.bin` | C-4100Z / C-4000Z | 2002 | SX575 | SX5 | **SPARC**, big-endian | SmartMedia | not scrambled |
| `c5060.bin` | C-5060WZ | 2003 | SX756 | SX7 | ARM, version 4 instructions only, no memory protection | xD, CompactFlash | not scrambled |
| `SAN_E_269` | SP-310 (sister of the SP-350) | 2005 | SX854 | SX8 | ARMv5TE | xD | scrambled |
| `SAN_E_321` | SP-550UZ | 2007 | SG155 | **EV1** (EV1MSS11) | ARMv5TE | xD | scrambled |
| `SAN_E_372` | FE-370 / X-880 / C-575 | 2008 | SG274 | **EV2** (EV2LA) | ARMv5TE | xD, microSD in an adapter | scrambled |
| `SAN_E_371` | mju 1060 / Stylus 1060 | 2008 | SG351 | **EV3** (EV3MA) | ARMv5TE | xD, microSD in an adapter | scrambled |
| `SAN_E_392` | mju 7000 / Stylus 7000 | 2009 | SG357 | **EV3** (EV3XA) | ARMv5TE | xD, microSD in an adapter | scrambled |
| `SAN_E_432` | SP-600UZ | 2010 | SG474 | **EV4** (EV4X1) | ARMv5TE | SD, SDHC | scrambled |
| `SAN_E_541` | SZ-12 | 2012 | SG576 | **EV5** (EV5XA) | ARMv5TE | SD, SDHC, SDXC | scrambled, five records |
| `SAN_E_531` | XZ-2, the reference | 2012 | SG655 | **EV6** (EV6XA) | ARMv5TE | SD, SDHC, SDXC | scrambled |
| `SAN_E_546` | XZ-10 | 2013 | SG754 | **EV7** | ARMv5TE | SD, SDHC, SDXC | scrambled, 256-byte record headers, program packed with LZSS |

The names in brackets are from a list of spare parts. The text of the XZ-2 and XZ-10 says "EV6X" and "EV7X" itself. The first digit of a program's code is the
generation in every case. Other cameras in that list: SZ-10, SZ-14, Nikon P500, L120 and L310 (EV5XA); SZ-16, Pentax WG-2 and X-5 (EV6XA).
ARMv5TE: eight memory-protection regions and the instructions CLZ and BLX, as in an ARM946E-S. An SP-550UZ gave exactly that processor's number.

The C-3020Z and C-4000Z are from before Sanyo changed to ARM. They share nothing with the rest and would need another
processor core as well as another set of devices, so they are out of reach for this emulator.

## The generations: what they have in common

`san_generations.py` compares all of them. How much of the camera on the left is also in the one above, in percent.

**Code**, without registers, addresses and the stack. About 5 means nothing in common:

| | C-5060 | SP-310 | SP-550 | FE-370 | 1060 | 7000 | SP-600 | SZ-12 | XZ-2 | XZ-10 |
|---|---|---|---|---|---|---|---|---|---|---|
| C-5060 (SX7) |  | 30 | 16 | 10 | 10 | 10 | 6 | 5 | 5 | 5 |
| SP-310 (SX8) | 25 |  | 32 | 18 | 19 | 17 | 11 | 8 | 8 | 7 |
| SP-550 (EV1) | 11 | 26 |  | 35 | 35 | 32 | 22 | 15 | 12 | 11 |
| FE-370 (EV2) | 6 | 13 | 31 |  | 79 | 64 | 32 | 22 | 16 | 15 |
| 1060 (EV3) | 5 | 10 | 24 | 60 |  | 75 | 26 | 17 | 13 | 12 |
| 7000 (EV3) | 4 | 9 | 20 | 45 | 70 |  | 33 | 21 | 16 | 14 |
| SP-600 (EV4) | 3 | 5 | 13 | 21 | 23 | 31 |  | 37 | 24 | 23 |
| SZ-12 (EV5) | 2 | 3 | 8 | 13 | 14 | 18 | 34 |  | 37 | 36 |
| XZ-2 (EV6) | 1 | 3 | 5 | 8 | 9 | 11 | 18 | 31 |  | 61 |
| XZ-10 (EV7) | 1 | 3 | 5 | 8 | 8 | 10 | 17 | 29 | 60 |  |

**Hardware registers** that the programs name:

| | C-5060 | SP-310 | SP-550 | FE-370 | 1060 | 7000 | SP-600 | SZ-12 | XZ-2 | XZ-10 |
|---|---|---|---|---|---|---|---|---|---|---|
| C-5060 (SX7) |  | 8 | 8 | 13 | 13 | 19 | 20 | 21 | 16 | 17 |
| SP-310 (SX8) | 4 |  | 76 | 70 | 66 | 34 | 28 | 21 | 20 | 21 |
| SP-550 (EV1) | 4 | 81 |  | 85 | 80 | 34 | 30 | 20 | 20 | 21 |
| FE-370 (EV2) | 5 | 53 | 61 |  | 93 | 49 | 34 | 21 | 22 | 22 |
| 1060 (EV3) | 4 | 41 | 48 | 77 |  | 56 | 37 | 23 | 24 | 25 |
| 7000 (EV3) | 5 | 19 | 18 | 36 | 49 |  | 70 | 52 | 46 | 48 |
| SP-600 (EV4) | 5 | 14 | 14 | 22 | 28 | 60 |  | 68 | 62 | 62 |
| SZ-12 (EV5) | 5 | 10 | 8 | 13 | 16 | 41 | 63 |  | 87 | 75 |
| XZ-2 (EV6) | 3 | 8 | 8 | 12 | 16 | 33 | 52 | 79 |  | 82 |
| XZ-10 (EV7) | 3 | 7 | 7 | 10 | 14 | 30 | 45 | 60 | 71 |  |

**What this says:**

- **Processor and system stayed the same from EV1 to EV7:** the same kind of ARM core, and the same real-time kernel, developed further. Its tables have the same record sizes in all of
  them (0x74 bytes for a task, 0x34 and 0x2C for other things), used equally often. From EV4 on a wrong number gives error -35 instead of -10. So a new generation means other devices
  around the same processor. The SP-310 (SX8) has the same processor and nearly EV1's hardware, but its kernel was not recognised this way.
- **The hardware has three families,** and the borders are not where the names are:
  1. SX8, EV1, EV2 and the small EV3 (mju 1060): 66 to 93 % of the older one's registers are in the newer one.
  2. The big EV3 (mju 7000) and EV4: 70 %. The two EV3 chips have only 49 to 56 % in common, less than the mju 7000 with the SP-600UZ.
  3. EV5, EV6 and EV7: 75 to 87 %.
- **EV5 brought the last big change of the system:** new interrupt controller (0xE1E00200 instead of 0xF0040000) and a new block at 0xF00F0000. EV4 already
  had the memory copier (0xF0160000), the second processor and the blocks 0xE0500000 and 0xF00C0000.
- **Code ages faster than hardware.** Neighbours share 31 to 79 % of the code, two generations apart 17 to 36 %, and between EV3 and EV7 8 to 14 %.
- **The XZ-2 and XZ-10 are nearly the same program:** 94 % of the text and 61 % of the code, although the chips differ. SZ-12 and XZ-2 share more hardware (87 %) but less
  code (37 %): another product line.
- **The compiler or its settings changed** between EV1 and EV2 and between EV3 and EV4: registers are used and saved in another way. (The XZ-10 names Green Hills' linker.) The XZ-2 also seems to
  be compiled differently from its neighbours: plain instructions are only 38 % alike with the XZ-10, without registers 61 %. That is why carrying addresses over
  (`san_port.py`) works worse than the common code would allow.
- **The FAT code is bought:** all have a copyright of Tokyo Electron Device beside it, 2003 on EV1, 2003-2004 on EV2 and EV3, 2005 on EV4, 2009-2010 with exFAT on EV5 to EV7.
  That is exactly where SDXC support begins.

| | EV1 | EV2, small EV3 | big EV3 | EV4 | EV5 | EV6 | EV7 |
|---|---|---|---|---|---|---|---|
| Program is at | 0x40000000 | 0x40000000 | 0x40000000 | 0x40000000 | 0 | 0 | 0 |
| Interrupts | 0xF0040000, 32 lines | same | same | same | 0xE1E00200, more than 120 lines | same | same |
| Keys, clock, battery | helper processor | helper processor | helper processor | on the chip, power chip | same, I2C clock | same | same, other addresses |
| Second ARM for the stabiliser | not seen | not seen | mailbox 0xA0000000 | its block 0xA00E0000 is used | same | yes, running | not seen, step motors |
| Display | old | old | old, 4-bit overlay | old, 240 lines | new | new | new |
| I2C | not looked at | not looked at | through the helper | NEC style | Samsung style | Samsung style | another one, two ports |
| Memory copier | none | none | none | 0xF0160000 | same | same | also two-dimensional |
| State in the emulator | tasks start | tasks start | menus, live view | menus | menus, live view | nearly all | menus, live view |

**For the emulator:** the order of least work is within a family. The EV5 and EV7 cameras gain most from what the XZ-2 has. A finished mju 1060 would carry the FE-370,
SP-550UZ and SP-310 most of the way. The mju 7000 and SP-600UZ help each other with photos.

### Plain instructions

The older comparison, which matters for finding addresses (`san_port.py --family`):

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

## Notes on each camera

- [XZ-10](cameras/xz-10.md)
- [SZ-12 and SP-600UZ](cameras/sz-12-and-sp-600uz.md)
- [mju 7000](cameras/mju-7000.md), with its helper processor and xD cards

## One set of controls

`san_controls.py` names the controls once for all cameras (`ok`, `menu`, `tele`, `movie` ...), with their label and key. The table of a
camera says where each one is wired; a camera without a control has no entry, and the window leaves it out.

## Next in the chain

First trials only, with tables that are not in the program yet. The mju 1060, FE-370 and SP-550UZ start their tasks with the older blocks and
have the same kind of helper, but show nothing so far.

- The SP-310 and C-5060WZ are linked at 0x10000.
