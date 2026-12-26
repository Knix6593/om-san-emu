# Contributing

Findings are as welcome as code: an address, a register's meaning, a measurement from a real camera, a correction.

## Rules

- **No firmware,** nor anything taken out of it: files, unpacked parts, sounds, fonts, icons. Addresses, register names, hashes and
  short descriptions are fine.
- **Say how you know it:** read in the code (with address and firmware version), seen in the emulator, measured on a camera, or guessed.
- **Don't guess in the code.** If a place in a firmware is not certain, its entry is `None`, and the emulator refuses to use it.
- Nothing here should encourage anyone to flash a changed file.

## Reporting a finding

Open an issue with the camera, its firmware version, the address or steps, and what you saw. Photos of a real camera's screen, menus or
error messages help too.

## Adding a camera

1. Unpack the update file: `py emu/san_probe.py UPDATE.bin --split split`
2. See which camera it is closest to: `py tools/san_generations.py XZ2.bin UPDATE.bin --blocks`
3. Let `py tools/san_port.py XZ2.bin UPDATE.bin --via CLOSER.bin` look for the places the emulator needs. It prints a table.
4. Put the table into `emu/san_models.py`, next to that of the closest camera, and settle the `None`s that matter by reading the code.
5. Start it: `py emu/xz2_boot.py UPDATE.bin --live --camera-ms 9000 --out out`. `out/view.png` is its screen.
6. Use `emu/san_debug.py` where it stops. Write down what differs in `docs/cameras/`.

[The family notes](docs/sanyo-family.md) say which cameras are close to each other.

## Changing the emulator

Run `py emu/san_check.py` with the update files you have before a pull request, at least with the XZ-2's. If a result changes on purpose,
record it with `--record "why"` and explain it in the pull request.
