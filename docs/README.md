# Docs

What is known about the firmware and hardware of the Sanyo-built Olympus cameras.

| Document | What it covers |
|---|---|
| [sanyo-family.md](sanyo-family.md) | twelve cameras, chip generations EV1 to EV7, how much code and hardware they share, how one emulator serves several |
| [xz2-architecture.md](xz2-architecture.md) | XZ-2: registers, interrupts and firmware functions, by subsystem |
| [xz2-boot-flash-kernel.md](xz2-boot-flash-kernel.md) | XZ-2: memory map, flash layout, kernel, display |
| [xz2-firmware-container.md](xz2-firmware-container.md) | how an update file is scrambled and split; settings for Ghidra |
| [cameras/xz-10.md](cameras/xz-10.md) | what differs on the XZ-10 |
| [cameras/sz-12-and-sp-600uz.md](cameras/sz-12-and-sp-600uz.md) | what differs on the SZ-12 and SP-600UZ |
| [cameras/mju-7000.md](cameras/mju-7000.md) | what differs on the mju 7000: helper processor, xD cards |
| [ROADMAP.md](ROADMAP.md) | open questions and plans |

## Reading the addresses

- XZ-2, XZ-10 and SZ-12: the main program is linked at 0, so a code address is also the offset in the unpacked main program.
- SP-600UZ, mju 7000 and older: linked at 0x40000000. Subtract that for the offset.
- Addresses from 0x80000000 up are hardware registers. On the XZ-2, 0x40000000 and 0x60000000 are the same RAM.
- Every address belongs to the firmware version named in [FIRMWARE.md](../FIRMWARE.md), and to no other.

## How sure is it?

Most of it was read from the firmware's code and then exercised in the emulator. Where that is not so, the text says "assumed", "guessed",
"probably", "unconfirmed" or "untested". Nothing was checked on a real camera, so measurements from one are worth a lot.
