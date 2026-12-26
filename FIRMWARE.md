# Firmware files

No firmware is in this repository, and please don't post any in issues or pull requests: no update files, unpacked parts, sounds, fonts or icons.
[om-firmware-index](https://github.com/Knix6593/om-firmware-index) lists Olympus' update files. `.gitignore` leaves out `*.bin` and `*.BIN`.

The emulator refuses any other version, because its addresses are specific to one.

| Camera | File | In the emulator | SHA-256 |
|---|---|---|---|
| XZ-2 | `SAN_E_531_1300_0000_0000.bin` | yes, the reference | see below |
| mju 7000 | `SAN_E_392_1100_0000_0000.BIN` | yes | `c8e0c4850e50a8b6193ceece30ab08f4c4f0e4b702f09a81d2a1626b25aa050d` |
| SP-600UZ | `SAN_E_432_1101_0000_0000.BIN` | yes | `4aa8154ec913b208bd10b73c4394d9d6d34c69373c4ff0d6b5db8ff53be7c327` |
| SZ-12 | `SAN_E_541_1100_0000_0000.bin` | yes | `5f8f52537fe9b6addaf92e247c8cc1f0f03a766d42cb4bc86d559b824704cc5a` |
| XZ-10 | `SAN_E_546_1101_0000_0000.bin` | yes | `69b93056d5c7e08b1a9699385f0337abe5df8f9417158fe52a42692994193fca` |
| SP-310 | `SAN_E_269_1400_0002_0000.BIN` | no | `9103c1bd0de37ba955086e8a02f067995b551a30f5b4342821f1e24b6c27a271` |
| SP-550UZ | `SAN_E_321_1100_0000_0000.BIN` | no | `716fb9cf1a59c6e9269f361e8a32fc7c063975b247132fbc2144ad452eb94f14` |
| mju 1060 | `SAN_E_371_1200_0000_0000.BIN` | no | `b2df7e08361692046ab613b0cf5bbce5a22f105212c976c18610967be570b68f` |
| FE-370 | `SAN_E_372_1200_0000_0000.BIN` | no | `6b77572665a554aae3d468fc29c41ce74327f08273dcb219896cc0a02493977d` |
| C-3020Z | `c3020.bin` | no | `a1e88bd23c017bab85c7acc63f8a20b05f87cc3ff627486ef6fefc21d9e280f8` |
| C-4000Z | `c4000.bin` | no | `a90d49e5d9471760e4b30eed6191f20d08e5fb801ae3b1f59bb9ad38a2fa1ec1` |
| C-5060WZ | `c5060.bin` | no | `207cc78654d43014b28cf4e59a403a0d87434b4390cbf9662eb857c325241fd9` |

The last ones are only used by `tools/`. The two SPARC cameras, C-3020Z and C-4000Z, cannot be emulated here.

For the XZ-2 these are the parts that `py emu/san_probe.py SAN_E_531_1300_0000_0000.bin --split split` writes out:

| File | SHA-256 |
|---|---|
| `00_MAIN_00000000.bin` | `1552da3c0bb3d829a23f7c17426673e86fcaf33bee0cc714db9a1b6fac38479d` |
| `01_ND1_00B95DBC.bin` | `d543d0d7c0587a719638148cccaca526b48eab8be1dbeffe427f7f2884d65727` |
| `02_ND2_02516A1C.bin` | `990b317de79b8566dbf7b89353c3228816372bfc2ca3e1e6de11f1591f0b1918` |

How the files are scrambled and split: [docs/xz2-firmware-container.md](docs/xz2-firmware-container.md).
