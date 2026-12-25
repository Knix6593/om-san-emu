# XZ-2 v1.3 architecture map

The hardware as the main program sees it (SAN_E531, model code SG655, Sanyo EV6XA). Everything here was read from the
firmware's own code and then exercised in `xz2_boot.py`, unless marked "assumed" or "unconfirmed". Addresses are for
v1.3 only. Memory map, flash and kernel: [Boot, flash and kernel](xz2-boot-flash-kernel.md).

## Controls
Two switch registers, active low. An event (id, pressed) goes through 0x29162C to the main task (5).

| Register | Bit | Control | Press code |
|---|---|---|---|
| 0x80000310 | 0 | OK | 50 |
| | 1 | down | 52 |
| | 5 | left | 51 |
| | 6 | MENU | 53 |
| | 10 | playback | 58 |
| | 11 | up | 55 |
| | 15 | INFO | 57 |
| | 16 | right | 54 |
| | 20 | movie | 56 |
| | 21 | zoom tele | 59 |
| | 22 | zoom wide | 5A |
| | 2, 7 | scanned, no event code: not fitted | - |
| 0x80000314 | 1 | USB cable | 54/94 |
| | 2 | power | 4F |
| | 3 | shutter, full | 42 |
| | 4 | shutter, half | 41 |
| | 7 | Fn2 (opens the stabiliser strip by default) | 5C |
| | 8 | Fn1 (digital tele-converter by default) | 5D |
| | 9 | unidentified (0x18010); only an event, nothing visible happens | - |
| | 14 | front lever (manual focus by default) | 5E |

Release code = press code - 0x40.

- **Mode dial:** resistor ladder on ADC channel 0 (0xF01502C4 low half). value >> 4 against E5 CC B2 98 7F 66 4D 34 1A.
  Positions: 1 iAUTO, 2 P, 3 A, 4 S, 5 M, 6 C1, 7 C2, 8 SCN, 9 ART; 0 unused. Settles after about 0.3 s. Event 02018001.
- **Rear dial:** up/down counter 0x800001C0 byte 2, centred on 0x7F, two counts per click. Event 02018002.
- **Front ring:** two-phase encoder 0xF01502F0 bits 0 and 16, interrupts 100 and 101. Event 0201800B. Four pulses are one click; each must be served before the next, or the count (byte 0x2EE of the block at 0x6FE097A4) goes wrong.
- **Pins** (port.bit), active low: 2.0 flash raised; 2.10 focus home sensor; 2.11 a second lens sensor (unconfirmed);
  2.13 accessory on the accessory port; 2.14 analogue AV cable. Pin 5.10 low = may sleep.
- **Input clock:** 0x80000144 bits 22:16, 7-bit, about 512 Hz.

## Taking a photo
1. The shutter wakes task 18 (0x62257C). Image-processor channel 0 stores the raw frame: 12-bit packed, 3984 x 2986, at
   0x63C80800.
2. It is developed in tiles into YCbCr 4:2:2, 3968 x 2976 at 0x625FA800, with a 1920 x 1440 preview at 0x61030000.
3. After in-place filter passes, the resizer makes a 640 x 480 review screen (0x6F54A050) and a 160 x 120 thumbnail
   (0x6F403800).
4. The JPEG encoder first runs on 21 eight-line strips to estimate size, then on preview, main picture and thumbnail.
5. The firmware writes its own headers over the encoder's 589-byte header, adds EXIF and saves
   DCIM/100OLYMP/P1010001.JPG.

In playback the decoder writes a ring of lines and the resizer follows in bands (JPEG +0x10 pulse and image processor
+0x20 = next band) to 1984 x 1488, then 640 x 480 placed 40 pixels in on a 720 x 480 frame.

## Imaging blocks
- **0xF0100000 sensor timing.** +4 low 14 bits clocks per line - 1; +0x20 high 13 bits lines - 1; +0x48 exposure start
  line (low 13) and extra whole frames (bits 26:16); +0x588 frame within a long exposure; +0x590/+0x594 line and clock;
  +0x598/+0x59C panel line and field. 72 MHz assumed, which gives 30 fps live view and 120 fps autofocus. Mode variable
  0x6FE36B9C.
- **0xF0050000 metering.** +0xC0 (address / 4) contrast grid for autofocus, +0xD0 brightness grid for exposure; size in
  words in the low half of the next register; +0x24 grid shape. Read only on exposure frame 1 when +0x588 is counting.
- **0xF0180000 image processor.** Eight channels, one hex digit each. +0..+C start, +0x10 interrupt enable, +0x18 done
  (write 0 clears), +0x20 software trigger. Channel n at +0x100 * (n + 1): +0x10 height, +0x14 pitch in words, +0x80
  address / 4. Interrupt 28 (0xA8134).
- **0xF01A0000 resizer.** +0..+C start, +0x20 enable, +0x28 status with two bits per channel (reading done, writing
  done). Channel k source at +0x340 + 0x200 * k. Interrupt 29 (0xA7DE0).
- **JPEG.** DMA side 0xF01B0000: +0/+4 address / 4 (destination and source when decoding, the other way round when
  encoding), +0x10 "go on" pulse, +0x14 linked to resizer, +0x20/24 size, +0x40 pitch, +0xA0 = 1 done, +0xB0 bit 0 busy,
  interrupt 30. Core 0xE0800000: +0 mode (bit 3 decode, 1 = 4:2:2), +4 command (1 start, 0x80 reset), +0x1C-28 size as
  bytes, +0x2C/30/34 output length, +0x40 error, +0x100/+0x140 quantisation tables, +0x200/+0x300 Huffman tables.
  Resembles the Renesas SuperH JPU (unconfirmed).

## Lens
- Start-up 0x104C78: focus home 0x101EB4, zoom home 0x103F2C, then extend to wide 0x101FA4.
- **Zoom:** DC motor on two half-bridges, 0xF0090000 and +0x10: duty in bits 15:8, enable at +4. A stopped timer holds
  its output high, which is full drive on that side; both sides equal = brake or coast. Driver 0xFED70(mode, duty): 2
  towards tele, 1 towards retracted, 3 brake, 0 coast. Each encoder pulse is interrupt 17 (0x1066F0), counted in
  0x6FE08154; direction 0x6FE08150 (0 = towards tele); zoom index 0x6FE0814C (0-36).
- **Zoom position sensor:** a vane read on ADC channel 1 (0xF01502CC high half > 0x200), covered between counts 947 and
  1053 (default calibration, 0x131854). Parked 427, wide about 967-1000, tele about 1770. The driver refuses to move at
  or below 364 and at or above 1786.
- Motor speed and the far mechanical stop (1800) are guesses.
- 0xEC3B4(?, index) reads the sensors: 0 focus home (pin 2.10), 1 zoom vane, 3 pin 2.11 (no caller found).
- **Focus:** homes to position 527. Stepper through 0xA0050000 (wave table at +0x800; idle = bit 2 of +4 set and bit 0 of
  +0x30 clear). Position 0x6FE08148, target 0x6FE08078, moving flag 0x6FE08064. 0xA0060000 is the same block for another
  motor (stabiliser or aperture, unconfirmed).
- **Autofocus:** contrast sweep, 0x1C4C80, in the emulator from 1160 down to 957 and back to the peak.
- Pulse motors: 0xF0089000, 0x10 apart, interrupts 1, 2, 16-19.

## Card and internal memory
- One block layer for all: device 0x0B card slot, 0x32 internal memory, 0x63 flash. Return value 1 = good.
- Card: init 0xB89C, read 0xB8CC, write 0xB914, fill 0xB95C, erase 0xB9A4, size 0xB9E4, write protect 0xBA1C, info
  0xBA74. Card-detect switch 0xF00A3004 bit 0 (1 = empty). Mount 0x3A612C: 1 good, 0 unformatted, negative = faults.
- FAT12/16/32 and exFAT strings are present; only a FAT16 card has been tested.
- Internal memory: init 0xBAF4, read 0xBBA4, write 0xBC04, sync 0xBC64, open 0xBC9C, close 0xBCF4, size 0xBD84. 20 MB in
  flash partition 0x69. The camera formats it as partition type 4 at sector 0x37, FAT12, 32 sectors per cluster, 512
  root entries.

## Sound
- Engine 0xF0150000: start +0x4C, end +0x50, block +0x54, all in 32-bit words (address / 4); run = bit 0 of +0x40;
  position +0xC4; block done = bit 20 of +0x80, interrupt 38 (0x34AFE8). +0x24 bit 12 = loop. +0x28 bit 31 = mono (two
  samples per word), bit 0 = record. DAC and amplifier: 0xF0151000.
- Sample rate: bits 15:8 of 0xF0000020 pick the base (0x2D 44,100, 0x31 48,000, 0x41 32,000, 0x40 31,488); the low two
  bits of 0xF0151058 halve it up to twice.
- Requests: 0x386FBC(id), table in 0x386C64. MENU, arrows and OK ask for ids that have no sound.

| Sample at | Id | Use |
|---|---|---|
| 0xA4E410 | 0x06 | shutter |
| 0xA536EC | 0x36 | focus confirmed |
| 0xA554F4 | 0x11, 0x12, 0x2D, 0x2F, 0x31, 0x33, 0x34, 0x35, 0x38 | beep; five times for a lens fault |
| 0xA5D318 | 0x0B | |
| 0xA4B3A8 | 0x0C | |
| 0xA5F400 | 0x42 | |
| 0xA678D4 | 0x45 | |
| 0xA6FDA8 | 0x2C | 8 kHz |

- The shutter sound plays once, straight from the program; others go through a ring at 0x4FBE1800.
- Checked: beep, shutter and 681,504 samples of slideshow music match the stored data exactly, and a 440 Hz tone on the
  microphone is 440.0 Hz in the voice memo the camera saves (48 kHz, 8-bit).
- Assumed: after a one-time sound ends, the engine keeps interrupting; the firmware stops it after eight blocks.

## USB
- 0xE1000000 is a Synopsys DesignWare core in device mode with DMA, laid out as in Linux's `dwc2` driver. Interrupts 52,
  55 and 59 all lead to 0xB7918; event reader 0xB7A34; SETUP reader 0xB7D84. Interrupts are used for reset, speed, suspend
  and received packets only; endpoints are polled. Bulk endpoints 1 OUT and 2 IN.
- Cable = 0x80000314 bit 1. Enumerates as OLYMPUS XZ-2, 07B4:012E, one mass-storage interface (08/06/50). An MTP driver
  string is in the program; not exercised.
- Checked: a virtual computer reads the file system and copies the photo byte for byte.
- Unplugging switches the camera off, through the same code as the power button (0x621A7C).

## Video outputs
0x154200(mode) selects the output: 1 rear panel, 2 analogue AV, 4 VF-2, 5 VF-3, 6 VF-4, 9 HDMI 640x480, 0x0D HDMI 480p,
0x11 HDMI 1080i. HDMI modes are chosen in 0x363238 from the TV's list of formats (0x15BA30).

- **AV:** pin 2.14, task 66, flag 0x6FE1D467. Live view and shooting continue.
- **HDMI:** transmitter on the chip, laid out like Samsung's S5P block (Linux `regs-hdmi.h`). Control 0xF0194000 (+4
  flags: bit 3 plugged, 2 unplugged; +0xC hot-plug), core 0xF0195000 (AVI frame at +0x320), timing 0xF0198000. Interrupt
  126 wakes task 42. EDID is read over a bit-banged bus at 0xF00B1A4C: bit 4 clock, 5 data out, 9 data in. With a 1080i
  TV it sends 2200 x 1125 interlaced, video code 5, audio N 11648, and switches the camera to playback. Other formats and
  copy protection have not been tried.
- **Accessory port:** pin 2.13, task 74, bit-banged I2C on port 1. 0x72AA34 looks for a viewfinder:

| I2C address (8-bit) | Identity | Button (low = pressed) | Picture | Model |
|---|---|---|---|---|
| 0x88 | register C0 & 3 = 1 | C0 bit 3 | 800 x 600 | VF-2 |
| 0x12 | register 10 & F = 2 | 10 bit 6 | 640 x 480 | VF-3 |
| 0x68 | register 15 & 3F = 3 | 16 bit 2 | 1024 x 768 | VF-4 |

  Model names follow from the resolutions. 0x88 with C0 & 3 = 2 is also recognised, but no start-up followed. The button
  swaps panel and viewfinder, flag 0x6FE31DB6. The picture goes through a transmitter at 0x72 with Analog Devices
  ADV75xx-style registers. No other accessory was tested.

## Interrupts identified

| Number | Source |
|---|---|
| 1, 2, 16-19 | pulse motors; 17 also the zoom encoder |
| 3, 23 | sensor frame |
| 4-9 | timers |
| 24-26 | display |
| 28 / 29 / 30 | image processor / resizer / JPEG |
| 38 | audio |
| 51 | copy engine |
| 52, 55, 59 | USB |
| 93 | second processor |
| 99 | button edge |
| 100, 101 | front ring |
| 126 | HDMI |

## Not understood or not modelled
Movie encoder (REC shows, nothing is saved), raw development registers (0xF0110000), HDMI copy protection, MTP and
printing, USB writes, aperture position sensor, wireless flash, touch screen, the image stabiliser (it has a processor of
its own), switch bit 9. In the emulator REC does not stop once started. After
power-off the emulated lens stops at 473 instead of 427; not investigated.

## Waits found through slow spots (2026-12-25)
- 0xA0091008: starts and stops pulse outputs of the lens. The firmware writes the stop bits and waits until they read 0 (0x11C76C).
- 0xF011F130 bit 0: done, for the block at 0xF011F000 next to raw development (0x6706CC).
- 0xF0100588: with a long exposure, live view waits here for its last frame (0x1AC1F4).
- 0xF0100020 and 0xF0100004 give the frame time (0xC0E4C). A wrong value there makes live view choose exposures of many frames.
- For 16:9, 3:2 and 1:1 a full 4:3 picture is developed and then cropped in place. The emulator does not follow that yet: saved files are right, the review screen is not.
