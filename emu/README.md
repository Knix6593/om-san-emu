# emu: user guide

The emulator is a set of Python files without a package around them. Run everything from the repository's main folder. On Linux and macOS, type `python3`
instead of `py`.

| File | What it is |
|---|---|
| `camera_gui.py` | the window |
| `xz2_boot.py` | the machine: processor, interrupts, devices; also the command line |
| `san_models.py`, `san_controls.py` | one table per camera: addresses, moved registers, buttons. **A new camera starts here** |
| `xz2_card.py`, `xz2_image.py`, `xz2_movie.py`, `xz2_sound.py`, `xz2_stabiliser.py` | cards, photos, movies, sound, the second processor |
| `san_probe.py` | unpacks update files |
| `san_patch.py`, `san_debug.py` | changed firmware, debugger |
| `san_update.py` | the camera's own update from an SD card |
| `san_check.py`, `golden.json` | regression check and its reference |

The names that start with `xz2_` are from when there was only one camera. They serve all of them.

## What works on the XZ-2

| Area | State |
|---|---|
| Window | A camera you can click, at about real-time speed on a normal PC |
| Start-up | Cold boot to the shooting screen, including the real lens start-up |
| Controls | Every button, dial, ring and switch is mapped, and the touch screen works |
| Shooting | Metering, autofocus, zoom, taking a photo, saving JPEG and RAW (ORF), playback with zoom, RAW Data Edit |
| Drive modes | Sequential and high-speed bursts, self-timer, brackets for exposure, white balance, ISO, flash and art filters, all picture formats |
| JPEG Edit | Trim, Aspect and Resize. Shadow Adj and Redeye Fix save a copy that looks the same; e-Portrait finds no face |
| White balance | Presets and brackets colour the photos; live view stays neutral |
| Second processor | Runs its own stabiliser program and talks to the main one; the picture itself does not shake |
| Storage | SD (FAT16), SDHC (FAT32) and SDXC (exFAT) cards from 256 MB to 128 GB and internal memory, using the firmware's own file system code. Cards can be changed while it is on, formatted by the camera, or locked |
| Sound | Beeps, shutter and slideshow music as WAV files; voice memo recording |
| USB | Appears as a mass-storage disk to a virtual computer, which copies the photos |
| Video out | HDMI (1080i tested) and analogue AV |
| Movies | Full HD and HD at 30 pictures a second with sound: recording to MOV files, playback with pause, wind and rewind. Needs [an extra package](#movies-need-ffmpeg-which-is-not-included) |
| Exposure | Shutter time, aperture, sensitivity and the grey filter make photos, movies and live view lighter or darker |
| Accessory port | VF-2, VF-3 and VF-4 viewfinders |
| Power | Falls asleep after a minute, any button wakes it, off after 5 minutes of sleep; holding playback switches it on without the lens |

**Not done:** the Wi-Fi SD cards FlashAir and Eye-Fi, the look of picture modes and art filters, the brightness steps of
the ISO bracket, the light of the flash, noise and depth of field, digital stabilisation of movies, face detection, MTP, printing,
writing to the camera over USB, HDMI copy protection, accessories other than viewfinders.

## Building the program

Everybody builds their own; there is none to download. You need Python 3, on Windows from [python.org](https://www.python.org/downloads/), and once the internet.

| System | Start |
|---|---|
| Windows | double-click `build.bat` |
| Linux, macOS | `./build.sh` |

It asks whether to include movies; `--movies` or `--plain` answers beforehand. Everything it downloads goes into `.venv` in the same folder, so your own Python
stays as it is. The script tries the program before it says "Done". The result is `dist/om-san-emu` (`.exe` on Windows): one file without installation that
needs neither Python nor the internet. Copy it wherever you like. After an update of the source, build again.

- **Debian, Ubuntu:** first `sudo apt install python3-tk python3-venv`
- **macOS:** not tried yet.
- **Windows** may warn about a program that is not signed (More info > Run anyway), and some virus scanners distrust programs packed this way.
- If the program stops working, look in `errors.txt` in the settings folder (File menu).

### Movies need FFmpeg, which is not included

The camera has a chip for H.264; here [PyAV](https://github.com/PyAV-Org/PyAV) with FFmpeg and x264 stands in for it. None of that is in this repository.
Without it everything else works and the movie button does nothing. To add it:

- **In your program:** answer y when the build asks. **Keep such a program to yourself:** FFmpeg is built there under version 3 of the GPL, while this project and
  Unicorn are under version 2 only. Building it for yourself, or running from source, is not affected.
- **When running from source:** `py -m pip install -r requirements-movies.txt`

## Running from source

```
py -m pip install -r requirements.txt
```

Python must include tkinter for the window. The Windows and macOS installers from python.org do; on Linux, install `python3-tk`.
The window and the command line both take the update file as it is. Any other program is refused, because the addresses are
specific to a version.

## The camera window

```
py emu/camera_gui.py
```

or start the program you built. Choose the update file when it asks. The first start takes about 30 seconds, because the
camera goes through its own first-time setup: language, date and home city, then Menu > Reset on some models. After that it starts in a few seconds.
The window shows only the controls that the camera has. Each camera keeps its own settings, memory and card.

- **Click** the buttons, or use the keyboard: arrows, Enter = OK, Esc = MENU, P = playback, I = INFO, Space = shutter,
  F = focus only, + and - = zoom, [ and ] = rear dial, 1 and 2 = Fn1 and Fn2. The status line names whatever the mouse is over.
- **Shutter:** a click focuses and shoots. Right-click and hold only focuses.
- **Touch screen:** click the camera's screen to tap it, and drag to swipe.
- **Dials:** turn them with the mouse wheel. On the mode dial you can also click a mode.
- **Sleep:** after a minute without a key the camera sleeps with its lens out. Any button wakes it; after 5 minutes it switches off. When off, hold P for a
  second to look at pictures without the lens coming out.
- **Movies** (if included): click the red button to start and to stop. In playback, OK plays and pauses, left and right wind.
- **Card menu:** a new card of any size the camera takes, one without a file system that the camera must format, or an image of a whole card. The card
  in the camera can be saved as an image, which other programs open too. See [Cards](#cards).
- **Panel on the right:** front controls, cables, viewfinder, card, what is in front of the lens (colour bars or a bird, light, distance), and saving your photos.
- **If it gets stuck,** take out the battery and switch it on again.

On a slow PC the camera runs slower than the real one instead of failing; the speed is shown at the lower right.
**Help > Save speed report** writes `speed.txt`, which shows second by second where the time went.

Settings, internal memory and card are kept in `.om-san-emu` in your home folder. The clock follows your PC. Sounds play
when they are complete, so slideshow music is only heard after it stops.

## From the command line

Useful for experiments that must repeat exactly, and for logs.

```
py emu/xz2_boot.py SAN_E_531_1300_0000_0000.bin --camera-ms 11000 --press half@2000+2500 --press shutter@4200+300 --press play@7500 --out shot
```

It takes a minute or two; add `--live` to make it several times faster, at the price of no two runs being exactly the
same. Then look at `shot/view.png` (the screen), `shot/card/` (the photo) and `shot/sound/`.

![Live view, focus, review, playback, histogram and index](../docs/img/photo_and_playback.png)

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
| `--card sdxc-64g` | another card, or an image file; add `--locked` for the lock switch |
| `--light 40000` | scene brightness |
| `--picture emu/scenes/bird.png` | photograph this image instead of the test chart |
| `--jammed-lens` | see the camera's own error handling |

![USB, HDMI, AV, viewfinder, internal memory and jammed lens](../docs/img/connections.png)

## Updating the camera from a card

**In the emulator only.** The XZ-2 updates itself here with its own routine, from `FIRMWARE/FIRMWARE.BIN` on an SD card:

1. Switch the camera off.
2. **Card > Put the original update on this card**, or **Put an update with changes on this card...** and choose a patch file. It is made from your own update file.
3. Switch on and press playback (P). The camera shows `FIRMWARE VERSION  YES/NO`.
4. Left arrow for YES, then OK. It shows `EXCHANGING`, then the version, and switches itself off.
5. Switch on. The camera now runs what is in its flash, also the next time you start the emulator. Settings are kept.

To go back, do the same with the original update, or use **Factory reset**. `py emu/san_update.py UPDATE.bin card.img --patch my.json` makes a card image instead.

**Never use such a file or card in a real camera.** The camera would take it, and no way back is known if it does not start afterwards.
[What the routine checks and writes](../docs/xz2-boot-flash-kernel.md#updating-from-a-card)

## Cards

| Camera | Takes |
|---|---|
| XZ-2, XZ-10, SZ-12 | SD, SDHC, SDXC |
| SP-600UZ | SD, SDHC. The camera looks for a card only when it starts |
| mju 7000 | xD, and microSD or microSDHC in the adapter that came with it. Also only when it starts |

SD up to 2 GB has FAT16, SDHC FAT32 and SDXC exFAT. xD cards never grew beyond 2 GB, so they have FAT12 or FAT16. A new card takes hardly any room on your PC, whatever
its size: only what is on it is kept.

```
py emu/xz2_card.py                                   the cards there are
py emu/xz2_card.py sdhc-32g card.img                 an empty one as an image file
py emu/xz2_card.py --extract photos card.img         the files on one, also on an image of a real card
```

The cameras format blank cards themselves, except the SP-600UZ, which stays at "BUSY".

## The other cameras

| Camera | Update file | State |
|---|---|---|
| **XZ-2** | `SAN_E_531`, 1.3 | Most functions work, see the next table |
| XZ-10 | `SAN_E_546`, 1.1 | *Work in progress.* Start, setup, menus and live view work. No photos or movies |
| SZ-12 | `SAN_E_541`, 1.1 | *Work in progress.* Start, setup, menus and live view work, but the picture is too bright. The camera gets stuck after the shutter button; no zoom |
| SP-600UZ | `SAN_E_432`, 1.1 | *Work in progress.* Start, setup and menus work. Live view stays black. The camera gets stuck after the shutter button; no zoom |
| mju 7000 | `SAN_E_392`, 1.1 | *Work in progress.* Start, setup, menus, live view and power off work. The shutter button does nothing yet; no zoom |

All of them open in the window like the XZ-2, and use the same names for `--press` on the command line:

```
py emu/xz2_boot.py SAN_E_541_1100_0000_0000.bin --live --camera-ms 9000 --press menu@6000 --out sz12
```

The XZ-2 has the sixth generation of Sanyo's chip (EV6), the XZ-10 the seventh, the SZ-12 the fifth, the SP-600UZ the fourth and the
mju 7000 (2009, sold in America as Stylus 7000) the third. On these last three the lens is not modelled: its start-up is skipped. The [notes on the family](../docs/sanyo-family.md) say what differs.

![The XZ-10's live view and menu](../docs/img/xz10.png)
![The SZ-12's live view and menu](../docs/img/sz12.png)
![The SP-600UZ's shooting screen, without a picture, and menu](../docs/img/sp600uz.png)
![The mju 7000's live view and menu](../docs/img/mju7000.png)

## Trying a changed firmware

A change can be a small patch file or a whole changed update file. Either is applied in memory only; your update file stays as it is.

```
py emu/san_patch.py SAN_E_531_1300_0000_0000.bin CHANGED.bin -o my.json     what differs, as a patch file
py emu/camera_gui.py SAN_E_531_1300_0000_0000.bin --patch my.json           use the camera with it
py emu/san_check.py SAN_E_531_1300_0000_0000.bin --patch my.json            does everything still work?
```

In the window it is **File > Try a changed firmware**. It gets its own copy of settings and card, so it cannot spoil yours.
Every byte to be replaced must be as the patch says, or nothing is applied. `san_check.py` also says if a run never reached a change, because then it was not tested.
`san_patch.py` describes the patch file. It warns about a wrong checksum in an update file, and corrects the one of a changed menu language, without which every text reads "NO FONT".

**A good run is no permission to flash.** The emulator imitates parts of the camera and guesses others.

## Looking inside

`san_debug.py` has breakpoints, single steps, traces, watched memory and registers, and can call routines of the firmware:

```
py emu/san_debug.py SAN_E_531_1300_0000_0000.bin wait:3000 press:menu wait:800 shot:menu.png
py emu/san_debug.py SAN_E_531_1300_0000_0000.bin "break:power off" press:power wait:3000 stack
```

Without commands it asks for them; `help` lists them all. A session is the same every time, with or without breakpoints. A script fails with an error
code if an `expect:` is not met. For instructions in plain text: `py -m pip install capstone`.

## Checking changes

`san_check.py` runs every camera through start and menus, and the XZ-2 also through photo, movie, touch and mode changes. These runs are identical every
time, so screens, files, flash writes and register use are compared with `golden.json`. Then it checks in real time that photos show
their scene, movies decode completely and play at the right pace, bursts, brackets and JPEG Edit do what they should, cards of all kinds work and are formatted properly,
the camera falls asleep and wakes, and it keeps up. After every run it looks for signs of
trouble, such as interrupts nobody answers. It takes about 50 minutes for all five, half of it for the XZ-10's first-time setup; give it the files you have.

```
py emu/san_check.py SAN_E_531_1300_0000_0000.bin SAN_E_546_1101_0000_0000.bin SAN_E_541_1100_0000_0000.bin SAN_E_432_1101_0000_0000.bin SAN_E_392_1100_0000_0000.bin
```

## How far to trust it

Addresses and register meanings were read from the firmware and then exercised in the emulator. None of it has been
checked against real hardware. Guesses are marked as such, in the notes and at the top of `xz2_boot.py`. A few
registers are still answered with invented values when the firmware polls them.
