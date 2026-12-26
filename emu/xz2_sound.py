#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Sound that is still growing, such as a movie's, sent to the loudspeaker piece by piece (16-bit samples)."""
import queue
import subprocess
import sys
import threading
import time


class Stream:
    """Plays what it is given in a thread of its own, one piece after the other; close() lets it play to the end."""

    def __init__(self, rate, channels):
        self.format, self.pieces, self.error = (rate, channels), queue.Queue(), None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def write(self, data):
        self.pieces.put(data)

    def close(self):
        self.pieces.put(None)

    def run(self):
        try:
            (windows if sys.platform == "win32" else pipe)(iter(self.pieces.get, None), *self.format)
        except (OSError, ValueError) as e:                  # no sound output: carry on silently
            self.error = str(e)


def pipe(pieces, rate, channels):
    """Linux: aplay. macOS has no such command; there the movies stay silent."""
    p = subprocess.Popen(["aplay", "-q", "-t", "raw", "-f", "S16_LE", "-r", str(rate), "-c", str(channels), "-"],
                         stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with p.stdin:
        for data in pieces:
            p.stdin.write(data)
            p.stdin.flush()
    p.wait()


def windows(pieces, rate, channels):
    """The waveOut functions of winmm.dll."""
    import ctypes
    from ctypes import wintypes as w

    class Format(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("tag", w.WORD), ("channels", w.WORD), ("rate", w.DWORD), ("bytes", w.DWORD), ("frame", w.WORD),
                    ("bits", w.WORD), ("extra", w.WORD)]

    class Header(ctypes.Structure):
        _fields_ = [("data", ctypes.c_void_p), ("length", w.DWORD), ("recorded", w.DWORD), ("user", ctypes.c_size_t),
                    ("flags", w.DWORD), ("loops", w.DWORD), ("next", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]

    mm, handle, size = ctypes.WinDLL("winmm"), ctypes.c_void_p(), ctypes.sizeof(Header)
    mm.waveOutOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), w.UINT, ctypes.POINTER(Format), ctypes.c_size_t, ctypes.c_size_t, w.DWORD]
    for f in (mm.waveOutPrepareHeader, mm.waveOutWrite, mm.waveOutUnprepareHeader):
        f.argtypes = [ctypes.c_void_p, ctypes.POINTER(Header), w.UINT]
    mm.waveOutClose.argtypes = mm.waveOutReset.argtypes = [ctypes.c_void_p]
    code = mm.waveOutOpen(ctypes.byref(handle), 0xFFFFFFFF, ctypes.byref(
        Format(1, channels, rate, rate * channels * 2, channels * 2, 16, 0)), 0, 0, 0)
    if code:
        raise OSError(f"waveOutOpen: error {code}")
    waiting = []

    def tidy():
        while waiting and waiting[0][0].flags & 1:          # WHDR_DONE
            mm.waveOutUnprepareHeader(handle, ctypes.byref(waiting.pop(0)[0]), size)

    try:
        for data in pieces:
            tidy()
            buffer = ctypes.create_string_buffer(data, len(data))
            head = Header(ctypes.addressof(buffer), len(data))
            if mm.waveOutPrepareHeader(handle, ctypes.byref(head), size) or mm.waveOutWrite(handle, ctypes.byref(head), size):
                raise OSError("waveOutWrite failed")
            waiting.append((head, buffer))                  # must stay in memory until it has been played
        while waiting:
            time.sleep(0.05)
            tidy()
    finally:
        mm.waveOutReset(handle)
        mm.waveOutClose(handle)
