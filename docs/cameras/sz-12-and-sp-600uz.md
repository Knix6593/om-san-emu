# SZ-12 (EV5) and SP-600UZ (EV4): what differs from the XZ-2

What all of them share is in [the family notes](../sanyo-family.md), the reference is [the XZ-2](../xz2-architecture.md).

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
