# XZ-2 firmware container

The XZ-2 update, `SAN_E_531_1300_0000_0000.bin` (v1.3), is scrambled but not encrypted. `san_probe.py` undoes the
scramble, lists the records, checks their sums and can split them.

## Scramble
Per 16-byte block, `out[i] = in[P[i]] ^ 0xFF`, with

    P = 2 0 3 1  5 7 4 6  11 10 9 8  14 12 13 15

This is the same as on the SP-550UZ, and the exact inverse of the order used on Olympus models with an MN103 processor.

## Records
Each record has a 0x60-byte ASCII header with LENGTH, model code, VER, DVR and SUM. SUM is the plain byte sum of the
payload. Model code SG655, VER=v655-79, DVR=79.

| Record | Header at | Payload at | Length | Content |
|---|---|---|---|---|
| main (no label) | 0x0 | 0x60 | 12,148,060 | ARM program |
| ND1 | 0xB95DBC | 0xB95E1C | 26,741,760 | resource directory, magic `E123` (menus, fonts, languages) |
| ND2 | 0x2516A1C | 0x2516A7C | 8,648,704 | resource directory, magic `E120` (slideshow music) |
| NPI | 0x2D5627C | 0x2D562DC | 12 | `0ILN` and two words |

All four sums match. The layout of ND1 and ND2 is in [Boot, flash and kernel](xz2-boot-flash-kernel.md).

## Main program
- ARM little-endian, 8-entry vector table, linked at address 0.
- Writes CP15 c6 regions 0-7, so the processor has an MPU, consistent with an ARM946E-S.
- 18 of the 24 register blocks known from the SP-550UZ are used at the same addresses. That does not mean the registers
  inside them are the same: the interrupt controller and memory fill, for example, differ.
- A second, smaller ARM program for another processor is embedded in it.

For Ghidra: Raw Binary, `ARM:LE:32:v5t`, base 0x00000000.

## Family

| | SP-550UZ (2007) | Nikon P500 (2011) | XZ-2 (2012) |
|---|---|---|---|
| Chip | Sanyo EV1 | Sanyo EV5XA | Sanyo EV6XA |
| Container | records with 0x60-byte headers | same scheme | same scheme |
| Scramble | permutation + invert | none | as SP-550UZ |
| Processor | ARM946E-S | ARM with MPU | ARM with MPU |
| Link base | 0x40000000 | 0 (our reading) | 0 |

- Chip names come from published photos of circuit boards, not from the firmware.
- Olympus calls the XZ-2's processor "TruePic VI". It is not the MN103 design found in the PEN models sold under that
  name, so no code can be moved between them.
- Olympus models whose update file starts with `SAN_` are the candidates for this emulator. Later ones include the
  XZ-10 (`SAN_E_546`) and TG-Tracker (`SAN_E590`). Apart from the XZ-2, the XZ-10, SZ-12 and SP-600UZ have been tried so far; see [the family notes](sanyo-family.md).
