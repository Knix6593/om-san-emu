# XZ-2 v1.3: boot, flash and kernel

Addresses are for v1.3 only. Hardware by subsystem: [Architecture map](xz2-architecture.md).

## Memory map

| Address | What | Evidence |
|---|---|---|
| 0x00000000 | program, linked here; 256 MB | reset vector, MPU |
| 0x40000000 | the same RAM, not cached | works when aliased |
| 0x60000000 | the same RAM, cached | stacks 0x6FF79000-0x6FF7E000, variables 0x6FDFF000-0x6FEA4320 |
| 0x10000000 | OneNAND-compatible flash, registers 0x1001E000-0x1001FE00 | register layout, reset command 0xF3 |
| 0x18000000 | mailbox to second processor (0x18000300) | loader |
| 0x80000000 | buttons, switches, clock counters, power | 0x292D48 |
| 0x90000000 | second processor's code RAM, 24 KB at most | loader 0x64FBBC |
| 0xA0050000, 0xA0060000 | stepper motor drivers | |
| 0xA00D0000, 0xA00E0000 | unidentified | |
| 0xB0000000 | data TCM (CP15 c9) | 0x12B0 |
| 0xE1000000 | USB controller | |
| 0xE1100000 | I2C controller, laid out like Samsung's S3C block | 0x1E7A8 |
| 0xE1140000 | polled ready/busy pair, probably a second one | 0x20274 |
| 0xE1E00000 | interrupt controller (at 0xF0040000 on the SP-550UZ) | handler 0x7DC |
| 0xE1E01000 | six timers, 0x10 apart | 0x2C64 |
| 0xF0030070-E0 | memory fill | 0x25364 |
| 0xF0190000 | display | |

The reset code is at 0x640 and 0xFB8.

## Kernel
- uITRON-like. Create task 0x3CF0 (r0 = id, r1 -> {.., +8 entry, +C priority, +10 stack}), start task 0x3FA0, delay
  0x4CF0, tick 0x6D94, idle loop 0xD18, wait for interrupt 0xBE8.
- Interrupt 4 is the 1 ms tick. Handler table 0x6FDFF004, 128 entries of 8 bytes. Timer 5 is a 1 s clock.
- Timers: control bits 31:8 period, bit 1 ended; +4 count; +8 run; 12 MHz. Timer n raises interrupt 4 + n. Timer 2 is
  used at 0x1474 to calibrate the microsecond delay loop.
- Main task 5 starts at 0x35BE8C (priority 18), receives a message and runs 0x4C75A0 -> 0x4C6A20 (start-up mode).

## Second processor
13,856 bytes of ARM code at image offset 0x9E1D24, with its own vector table, linked at 0. Copied to 0x90000000 by
0x64FBBC, released by bit 2 of 0xF0000814 (0x64FC00), signals the main processor by interrupt 93 (0x64FC74). Its
interrupt controller is at 0xE1E00200. It runs the image stabiliser: its code reads two gyro channels over the serial
link at 0xE1E02400 (commands 0x78000000 and 0x7C000000, reply marked 0x53), filters them and feeds the block at
0xA00E8200. The emulator reports it as idle (0xFFFF at 0x18000300 and
0x18000204).

## Flash
- OneNAND-compatible, maker ID 0x98 (Toshiba), device 0x2x (512 blocks) or 0x3x (1,024 blocks), 64 pages per block.
  Low-level driver 0x3EB44-0x3FF50, bad-block table magic `REPL`, string `TSBPARTI` at 0xB059F8. Format through ioctl
  0x2082/0x2084 (0x1D65C -> 0x1BBF8). The emulator serves partitions at the calls below; the chip is not modelled.
- Calls (device 0x63): read 0xB5FC, write 0xB64C (r1 partition, r2 sector, r3 count, [sp] buffer), size 0xB724, ioctl
  0xB794 (0x2001 sector size, 0x2003 address of preloaded calibration).
- The map is a table at 0xB955F8 of {id, partition, start, count}:

| Id | Partition | Start sector | Content |
|---|---|---|---|
| 0-3 | 0x68 | | settings and calibration |
| 4 | 0x67 | | factory data (0x1C0 sectors) |
| 7 | 0x6C | | |
| 8 | 0x69 | 0 | internal memory, 0xA000 sectors |
| 9 | 0x69 | 0xA000 | ND1 |
| 0xB | 0x69 | 0x18600 | ND2 |
| | 0x69 | 0x22E00 | user settings (menu, exposure, functions); losing them gives ISO 8000 and -3.0 EV |

  Partition 0x65 holds boot info (`0IPI`) and 0x66 the main program; the latter is inferred from the updater.
- The boot loader, which is not in the update file, must leave partitions 0x68 + 0x6C at 0x6FFBF000 (with a `NAND`
  header at +0x1F800) and 0x67 at 0x6FF7F000. Without that the firmware computes a null pointer and overwrites itself.
- Settings block = start of 0x68, 0x338 bytes: +0 checksum (sum of 16-bit halves from +4), +4 0xFFFFFFF0, +8 version 3,
  +0x2C language. Factory defaults are written by 0x620C18 on first power-on, which needs about 8 s of camera time.

## ND1 and ND2
- Sector 0 is a directory: 4-byte magic, u16 data start (sector + 0x20), u16 total sectors, then (size, start) pairs
  counted in 512-byte sectors. ND1 has 6 entries. Data starts at 0x1400.
- ND1 sectors 1-9 are further directories in the same form. Sector 3 lists 39 language packs, each with a header
  `MODEL_CODE=SG655 FONT_VERSION=Version 1.000 LANG=xxx`. Language numbers: ENG 1, JPN 2, FRA 3, DEU 4, IND 0x26, PTB 0x27.
- **Checksum of a language:** a pack is a sector whose last word (+0x1FC) is the byte sum of the rest of the pack, then the text above. If it is
  wrong, every text reads "NO FONT". True for all 39 packs of the XZ-2, XZ-10, SZ-12, SP-600UZ and mju 7000; `san_patch.py` corrects it.
  A second sum over all of ND1, checked by 0x3A7B90, seems to be used only by a service function.
- ND2 holds five RIFF/WAVE tracks from 0x1400.

## Display
- Two overlays of 640 x 480 with an 8-bit palette index, stretched over a 3:2 panel: 0xF0190130 (bottom) and 0xF0190250
  (top), address / 4. Drawing buffers at 0x60F00000, 0x60F4B000, 0x60F96000, 0x60FE1000.
- Live view: 0xF0190070-7C, address / 4, pitch in words at +0x80. 720 x 480, Y Cb Y Cr.
- Palette: pointers at 0x6FE0A898, 256 entries of alpha, Y, signed Cb, signed Cr. Uploaded by 0x15770C on interrupt 25/26.
- Copy engine 0xF0160000: +0 mode (0xE forward, 0xF backward), +4 start, +10 source/4, +14 destination/4, +E0 words,
  +F0 busy, interrupt 51. Copies the drawn overlay to the shown one.
- Vertical sync is interrupt 24 (0x34AEB0), modelled at an assumed 60 Hz.

## Buttons, power and sensors
- Commands go through 0x28F97C to a table at 0xA41BEC, 24 bytes per entry, index = group * 16 + command, handler at +0xC.
  3/1 and 3/2 switch state, 3/A battery, F/4 event acknowledged. State block 0x6FCB8000 (pointer at 0x6FE097A4).
- Sensor ADC: 0xF01502C0-0xF01502D0, two 12-bit channels per register, read by 0x11D7E8. Channel 9 (0xF01502D0 high half)
  is the battery, compared as value >> 4 with AB A6 A3 A0 8B 88 81. Channel 8 is battery temperature.
- 0xE1E02400: serial link to the gyro sensor (an earlier note called it the clock chip).

## Clock and backup
- Time in the main chip: 0x80000080 new value, +4 now, +0xC bits 0-1 = take the new value. Seconds since 1970, local time.
- A chip at I2C address 0x30 (8-bit) keeps time and flags on the backup battery. Registers 0x0B-0x10: second, minute,
  hour, day, month * 8, year - 2000. The camera reads them at power-on (0x2BC4C0) and writes them at power-off.
- Register 0x0A: bit 1 = date has been set; bit 3 = year is after 2060; bit 0 = assumed to mean "power was never
  lost". With bit 0 clear the camera forgets the date and asks for it again.
- First-time setup is language, date, home city, and comes up at every start until it is finished.

## Modelled and guessed
The header of `xz2_boot.py` lists both. Memory sizes of the TCM and the ratio of tick rate to code speed are guesses.
Registers that are not modelled read back the last value written, and stuck polls get invented values: 13 places in a
run that takes and plays back a photo. "Reached" therefore does not mean "behaves as on the camera".
