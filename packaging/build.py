#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""build.py - builds the emulator as one program file, for the system it runs on. build.bat and build.sh start it.

    py packaging/build.py               asks whether to include movies
    py packaging/build.py --movies      with movies: downloads PyAV with FFmpeg. Do not pass such a program on
    py packaging/build.py --plain       without

It needs Python 3 with tkinter and, for downloading the packages, the internet. Everything it installs goes into .venv in the main
folder, nothing into your own Python. The result is in dist, and has shown that it starts before this script says so.
"""
import argparse
import os
import subprocess
import sys
import venv

TOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WINDOWS = os.name == "nt"
VENV = os.path.join(TOP, ".venv")
PYTHON = os.path.join(VENV, "Scripts" if WINDOWS else "bin", "python" + (".exe" if WINDOWS else ""))
PROGRAM = os.path.join(TOP, "dist", "om-san-emu" + (".exe" if WINDOWS else ""))
RESULT = os.path.join(os.path.expanduser("~"), ".om-san-emu", "self-test.txt")


def stop(text):
    sys.exit("\nThe build did not finish: " + text)


def step(text, *command, **more):
    print(f"\n== {text}", flush=True)
    try:
        subprocess.run(command, cwd=TOP, check=True, **more)
    except (OSError, subprocess.SubprocessError) as e:
        stop(f"{text.lower()} failed. The lines above say why.\n{e}")


def ask():
    print("Movies need FFmpeg, which is not part of this project. It can be downloaded from pypi.org now (package \"av\", about 30 MB)\n"
          "and put into your program. Keep such a program to yourself: the licences may not allow passing it on.")
    while True:
        try:
            answer = input("Include movie recording and playback? [y/n] ").strip().lower()
        except EOFError:
            stop("nobody answered. Use --movies or --plain.")
        if answer[:1] in ("y", "n"):
            return answer[0] == "y"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    choice = ap.add_mutually_exclusive_group()
    choice.add_argument("--movies", action="store_true", help="include FFmpeg")
    choice.add_argument("--plain", action="store_true", help="without movies")
    a = ap.parse_args()
    try:
        import tkinter  # noqa: F401
    except ImportError:
        stop("this Python has no tkinter, which the window needs. On Debian and Ubuntu: sudo apt install python3-tk python3-venv")
    movies = a.movies or not a.plain and ask()

    if not os.path.exists(PYTHON):
        print("\n== Making a separate Python in .venv", flush=True)
        try:
            venv.create(VENV, with_pip=True, clear=os.path.exists(VENV))
        except (OSError, subprocess.SubprocessError) as e:
            stop(f"no separate Python could be made. On Debian and Ubuntu: sudo apt install python3-venv\n{e}")
    wanted = ["-r", "requirements.txt"] + (["-r", "requirements-movies.txt"] if movies else [])
    step("Downloading the packages", PYTHON, "-m", "pip", "install", "--upgrade", *wanted, "pyinstaller")
    step("Building", PYTHON, "-m", "PyInstaller", "--noconfirm", "--clean", os.path.join("packaging", "om-san-emu.spec"),
         env={**os.environ, "OM_SAN_EMU_MOVIES": str(int(movies))})

    if os.path.exists(RESULT):
        os.remove(RESULT)
    step("Trying the program", PROGRAM, "--self-test", timeout=180)
    with open(RESULT, encoding="utf-8") as f:
        said = f.read()
    print(said)
    if ("without movies" in said) == movies:
        stop("movies are " + ("missing." if movies else "included although you did not want them."))
    print(f"Done: {PROGRAM}\n" + ("It can record and play movies. Keep it to yourself." if movies else "It has no movies. Build again with --movies to add them.")
          + "\nIt runs without Python and without the internet. You need your own firmware file, see FIRMWARE.md.")


if __name__ == "__main__":
    main()
