#!/bin/sh
# Builds dist/om-san-emu on this computer: ./build.sh, or with --movies or --plain so that it does not ask.
cd "$(dirname "$0")" && exec python3 packaging/build.py "$@"
