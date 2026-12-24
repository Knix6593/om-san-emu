# om-san-emu

Emulator for Olympus cameras that are designed/produced by Sanyo (maker_code: `SAN`, firmware files named `SAN_E_…`).
Modelled around the **Olympus XZ-2, firmware 1.3**, as the base architecture. It runs the camera's own main program on a
PC, from reset, with the hardware around it modelled in Python.

> **Unofficial, and a lab rather than a camera.** Not affiliated with Olympus, OM Digital Solutions or Sanyo, and not
> related to flatpanda's om-emu. Nothing here writes to a camera. A good run in the emulator says **nothing** about
> whether a modified file is safe to flash.

![USB, HDMI, AV, viewfinder, internal memory and jammed lens](images/connections.png)

*The picture is a drawn test chart, because there is no image sensor. The menus, icons, file handling and exposure
numbers come from the firmware.*

## What works

| Area | State |
|---|---|
| Start-up | Cold boot to the shooting screen, including the real lens start-up |
| Controls | Every button, dial, ring and switch is mapped |
| Shooting | Metering, autofocus, zoom, taking a photo, saving a JPEG with EXIF, playback |
| Storage | SD card and internal memory, using the firmware's own file system code |
| Sound | Beeps, shutter and slideshow music as WAV files; voice memo recording |
| USB | Appears as a mass-storage disk to a virtual computer, which copies the photos |
| Video out | HDMI (1080i tested) and analogue AV |
| Accessory port | VF-2, VF-3 and VF-4 viewfinders |

**Not done:** movie recording, raw development, MTP, printing, writing to the camera over USB, HDMI copy protection,
accessories other than viewfinders.

## You need your own firmware

This repository contains no Olympus code, sounds or fonts, and please don't post any in issues or pull requests.

1. Get the XZ-2 version 1.3 update file, `SAN_E_531_1300_0000_0000.bin`.
2. Install Python 3 and the two packages:
   ```
   py -m pip install -r requirements.txt
   ```
3. Split the update into its records:
   ```
   py san_probe.py SAN_E_531_1300_0000_0000.bin --split split
   ```

On Linux and macOS, type `python3` instead of `py`. The emulator needs these three files, and refuses a different main
program because every address in it is specific to v1.3:

| File | SHA-256 |
|---|---|
| `00_MAIN_00000000.bin` | `1552da3c0bb3d829a23f7c17426673e86fcaf33bee0cc714db9a1b6fac38479d` |
| `01_ND1_00B95DBC.bin` | `d543d0d7c0587a719638148cccaca526b48eab8be1dbeffe427f7f2884d65727` |
| `02_ND2_02516A1C.bin` | `990b317de79b8566dbf7b89353c3228816372bfc2ca3e1e6de11f1591f0b1918` |

## Take a photo and play it back

```
py xz2_boot.py split/00_MAIN_00000000.bin --nd1 split/01_ND1_00B95DBC.bin --nd2 split/02_ND2_02516A1C.bin --camera-ms 11000 --press half@2000+2500 --press shutter@4200+300 --press play@7500 --out shot
```

It takes a minute or two. Then look at `shot/view.png` (the screen), `shot/card/` (the photo) and `shot/sound/`.

![Live view, focus, review, playback, histogram and index](images/photo_and_playback.png)

`--press NAME@START+HOLD` uses a control, with times in camera milliseconds. Cables work the same way, and stay
connected unless you give a hold time:

| Option | What it does |
|---|---|
| `--press menu@3000` | any button; `--help` lists them all |
| `--press mode:8@2500` | mode dial, 0 to 9 |
| `--press usb@8000` | virtual computer; copies go to `shot/usb/` |
| `--press hdmi@8000` | 1080i television |
| `--press av@8000` | analogue video cable |
| `--press vf4@3000 --press vf-button@4000+150` | viewfinder (`vf2`, `vf3`, `vf4`) and its button |
| `--no-card` | use internal memory; photos go to `shot/internal/` |
| `--light 40000` | scene brightness |
| `--jammed-lens` | see the camera's own error handling |

## Documentation

- [Architecture map](docs/xz2-architecture.md): registers, interrupts and firmware functions, by subsystem
- [Boot, flash and kernel](docs/xz2-boot-flash-kernel.md): memory map, flash layout, RTOS, display
- [Firmware container](docs/xz2-firmware-container.md): how the update file is scrambled and split, and the Sanyo family

## How far to trust it

Addresses and register meanings were read from the firmware and then exercised in the emulator. None of it has been
checked against real hardware. Guesses are marked as such, in the notes and at the top of `xz2_boot.py`. A few
registers are still answered with invented values when the firmware polls them.

This work was done with AI assistance: Claude, by Anthropic, wrote the code and much of the analysis.

## Plans

1. Movie encoder, and the second processor's role
2. A window laid out like the camera, with clickable controls
3. A common layer for other Sanyo-built Olympus models, such as the SP-550UZ

## Credits

- [olympus-sp550uz-re](https://github.com/Pixel-Meister/olympus-sp550uz-re) by Pixel-Meister: the SP-550UZ container,
  scramble and hardware map that this started from
- [nikon-coolpix-research](https://github.com/daqwankoenig/nikon-coolpix-research) by daqwankoenig: the Nikon P500,
  a close relative
- [om-firmware-index](https://github.com/Knix6593/om-firmware-index): the list of update files
- [Unicorn Engine](https://www.unicorn-engine.org/): the CPU emulator

## Licence

Code and documentation: [GPL-2.0](LICENSE). Olympus and other product names belong to their owners. The screenshots
show the camera's own interface, for illustration, and are not covered by this licence.
