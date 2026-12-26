# So... What's This?

om-san-emu is an Emulator for Olympus cameras that are designed/produced by Sanyo (maker_code: `SAN`, firmware files named `SAN_E_…`).
Modeled around the **Olympus XZ-2, firmware 1.3**, as the base architecture. It runs the camera's own main program on a
PC, from reset, with the hardware around it modelled in Python.

This emulator is made as part of a research effort on non MN103 Olympus/OM System Cameras. After discovering that the XZ-2 was not
using MN103, rather an ARM-based CPU, there is a new research gap to be explored in the current OM firmware research space. After much
deliberation, I decided to create this emulator in hopes of exploring the custom firmware possibilities of the XZ-2 and encouraging
other people to expand research for the small subset of Sanyo-designed Olympus Cameras.


![The camera window](docs/img/gui.png)

*The XZ-2 in the window. The picture is a test chart, because there is no image sensor. Menus, icons, file handling and
exposure numbers come from the firmware.*

The Emulator primarily targets Olympus cameras with the Sanyo EV series of processors, with 7 generations of it being covered in
this emulator (EV1-EV7). A handful of Sanyo SX Series equipped cameras were also brought in as comparisons, but only one, the SX8,
can be feasibly intergrated to this emulator.

Note: This project bears no relation to [om-emu](https://github.com/flatpanda/om-emu). No code was used from it, or rather, code
can't be used from it due to the difference in architecture.

## Current state of the Emulator

Only the XZ-2 has most of its functions emulated. The others cameras can boot and have interactable menus, but take no photos yet.

| Camera | Chip | Update file | Status |
|---|---|---|---|
| **XZ-2** | EV6 | `SAN_E_531`, 1.3 | photos (JPEG and RAW), movies, playback, lens, touch screen, cards, USB, HDMI, sound, sleep |
| XZ-10 | EV7 | `SAN_E_546`, 1.1 | start, menus, live view |
| SZ-12 | EV5 | `SAN_E_541`, 1.1 | start, menus, live view (too bright) |
| SP-600UZ | EV4 | `SAN_E_432`, 1.1 | start, menus; live view is black |
| mju 7000 | EV3 | `SAN_E_392`, 1.1 | start, menus, live view |
| mju 1060, FE-370, SP-550UZ | EV3, EV2, EV1 | `SAN_E_371`, `372`, `321` | not in the program yet; first trials start their tasks |
| SP-310, C-5060WZ | SX8, SX7 | `SAN_E_269`, `c5060` | compared, not tried |

The [user guide](emu/README.md#what-works-on-the-xz-2) has the full list for the XZ-2, the
[family notes](docs/sanyo-family.md) the evidence for each camera, and the [roadmap](docs/ROADMAP.md) what is missing.

## Quick start

You need Python 3 and your own [update file](FIRMWARE.md). There is no ready-made program to download; you build your own, which takes a few minutes:

- **Windows:** double-click `build.bat`
- **Linux, macOS:** `./build.sh`

It asks whether to include movies, because that needs FFmpeg, which is not part of this project. The result is one file in `dist` that runs
without Python and without the internet.

To run it from source instead (type `python3` instead of `py` on Linux and macOS):

```
py -m pip install -r requirements.txt
py emu/camera_gui.py SAN_E_531_1300_0000_0000.bin
```

[FIRMWARE.md](FIRMWARE.md) lists the update files with their checksums. The first start takes a while, because the camera
goes through its first-time setup. [emu/README.md](emu/README.md) covers the window, the command line, cards, movies, patches and the debugger.

## Tests

```
py emu/san_check.py SAN_E_531_1300_0000_0000.bin [more update files]
```

It needs the firmware. Each camera's run is compared with `emu/golden.json`; the XZ-2 also takes photos and movies in real time.
See [the guide](emu/README.md#checking-changes).

## Repository layout

| Path | What it holds |
|---|---|
| `emu/` | the emulator: the window, the hardware model, one address table per camera, the debugger, patches and the regression check |
| `tools/` | programs that compare the firmware of two or more cameras: `san_survey.py` for a first look, `san_port.py` to find addresses, `san_generations.py` for what chips have in common |
| `docs/` | what is known about the firmware and hardware, with an [index](docs/README.md) |
| `build.bat`, `build.sh`, `packaging/` | build your own program: starters, the build script and its recipe |
| `FIRMWARE.md` | the update files, where they fit and their checksums |

## Documentation

- [emu/README.md](emu/README.md): user guide
- [docs/README.md](docs/README.md): index of the firmware and hardware notes, and how to read them
- [docs/ROADMAP.md](docs/ROADMAP.md): open questions and plans
- [CONTRIBUTING.md](CONTRIBUTING.md): how to add a camera or a finding

## Status and disclaimer

This is a research project. Nothing in it writes to a camera, and none of it has been checked against a real one. **A good run
in the emulator says nothing about whether a modified file is safe to flash**; that can ruin a camera.

The work was done with AI assistance: Claude, by Anthropic, wrote the code and much of the analysis.

Not affiliated with Olympus, OM Digital Solutions or Sanyo. The names belong to their owners. The firmware does too, and is not
part of this repository.

## Credits

- [om-emu](https://github.com/flatpanda/om-emu) by flatpanda (MIT): the idea of named places with one address table per camera, and of
  recorded reference results. No code was taken
- [olympus-sp550uz-re](https://github.com/Pixel-Meister/olympus-sp550uz-re) by Pixel-Meister: the SP-550UZ container,
  scramble and hardware map that this started from
- [nikon-coolpix-research](https://github.com/daqwankoenig/nikon-coolpix-research) by daqwankoenig: the Nikon P500,
  a close relative
- [om-firmware-index](https://github.com/Knix6593/om-firmware-index): the list of update files
- [Unicorn Engine](https://www.unicorn-engine.org/): the CPU emulator
- [PyAV](https://github.com/PyAV-Org/PyAV), with [FFmpeg](https://ffmpeg.org/) and [x264](https://www.videolan.org/developers/x264.html): H.264 for movies, if you install them

## Licence

Code and documentation: [GPL-2.0](LICENSE). The screenshots show the camera's own interface, for illustration, and are not covered by it.
A program built with FFmpeg must not be passed on; [the guide](emu/README.md#movies-need-ffmpeg-which-is-not-included) says why.
