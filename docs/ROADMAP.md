# Roadmap

## Plan

1. **Start and menus on the older cameras:** mju 1060, FE-370, SP-550UZ, SP-310, C-5060WZ. The mju 1060 first: the next three have
   nearly the same hardware.
2. **Each camera's own functions:** photos, movies, lens, live view.
3. **A firmware from outside this group,** to see how far the design carries.
4. **The look of picture modes and art filters.**

## Open questions

Good places to start. Those marked * need a real camera.

| Camera | Question |
|---|---|
| XZ-2 | Why do the three pictures of an ISO bracket come out equally bright? Exif has the right values |
| XZ-2 * | Does the camera switch itself off with a locked card that has photos on it? The emulated one does |
| XZ-2 * | What does the boot loader do when an update was interrupted, or the new program does not start? The [update routine](xz2-boot-flash-kernel.md#updating-from-a-card) is known now, the boot loader is not in the update file. A reason not to flash anything |
| XZ-2 | FlashAir and Eye-Fi cards: the menus are there, no such card is modelled |
| XZ-10 | How does the raw picture leave the sensor? Photos and movies wait for it |
| XZ-10 * | Do the motors at 0xE23A4050 belong to the stabiliser? |
| SZ-12 | Why is live view too bright, and why does the camera get stuck after the shutter button? |
| SP-600UZ | Why is live view black? Why does formatting a card stay at "BUSY"? |
| mju 7000 | Autofocus starts and never ends, so the shutter button is switched off |
| mju 1060, FE-370, SP-550UZ | Tasks start, but nothing is shown |
| SP-310, C-5060WZ | Linked at 0x10000. The C-5060WZ has other hardware, with few registers in common with any of the others |
| all * | Pairs of RAW and JPEG from a real camera, to learn what the picture modes do |
