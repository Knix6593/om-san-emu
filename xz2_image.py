#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""xz2_image.py - pictures for xz2_boot.py: what the sensor of an XZ-2 delivers, and turning that into a photo.

The raw frame has the format of the camera's own ORF files, as LibRaw reads them: 3984 x 2986 pixels, 12 bits each, packed,
red-green over green-blue, black at 200, white at 4095; 8 columns and 10 lines more than the picture has to its left and top.
The colour development is an own, simple one, not the camera's."""
import functools

import numpy as np

RAW_W, RAW_H, MARGIN = 3984, 2986, (8, 10)
W, H = 3968, 2976                                           # the developed picture
BLACK, WHITE = 200, 4095
BALANCE = np.array((1.890625, 1, 1.59375), np.float32)       # what the firmware settles on here (it sees no colour): the scene is lit to suit
XYZ_TO_CAMERA = np.array(((.9777, -.3483, -.0925), (-.2886, 1.1297, .18), (-.0602, .1663, .5134)), np.float32)
SRGB_TO_XYZ = np.array(((.4124564, .3575761, .1804375), (.2126729, .7151522, .0721750), (.0193339, .1191920, .9503041)), np.float32)
TO_CAMERA = XYZ_TO_CAMERA @ SRGB_TO_XYZ
TO_CAMERA /= TO_CAMERA.sum(1, keepdims=True)                # white stays white once the balance is applied
FROM_CAMERA = np.linalg.inv(TO_CAMERA).astype(np.float32)
EXPOSED = 0.8                                               # where a white area of a well exposed scene ends up


def linear(v):
    v = np.asarray(v, np.float32)
    return np.where(v <= .04045, v / 12.92, ((v + .055) / 1.055) ** 2.4).astype(np.float32)


LINEAR = linear(np.arange(256) / 255)
_c = np.arange(4096, dtype=np.float32) / 4095
GAMMA = np.round(255 * np.where(_c <= .0031308, _c * 12.92, 1.055 * _c ** (1 / 2.4) - .055)).astype(np.uint8)


def pack12(pixels):
    """12-bit pixels, two in three bytes, high bits first; the bytes of each 32-bit word are the other way round."""
    h, w = pixels.shape
    a, b = pixels[:, 0::2], pixels[:, 1::2]
    out = np.empty((h, w // 2 * 3), np.uint8)
    out[:, 0::3], out[:, 1::3], out[:, 2::3] = a >> 4, (a & 15) << 4 | b >> 8, b & 0xFF
    return out.view(np.uint32).byteswap().view(np.uint8)


def unpack12(rows):
    rows = np.ascontiguousarray(rows).view(np.uint32).byteswap().view(np.uint8).astype(np.uint16)
    out = np.empty((rows.shape[0], rows.shape[1] // 3 * 2), np.uint16)
    out[:, 0::2] = rows[:, 0::3] << 4 | rows[:, 1::3] >> 4
    out[:, 1::2] = (rows[:, 1::3] & 15) << 8 | rows[:, 2::3]
    return out


def expose(rgb, gain=1.0):
    """The raw frame, 16 bits per pixel, that the sensor would give for an sRGB picture (numpy, lines x columns x 3)."""
    h, w = rgb.shape[:2]
    raw = np.empty((h, w), np.uint16)
    for y, x, c in ((0, 0, 0), (0, 1, 1), (1, 0, 1), (1, 1, 2)):
        v = sum(LINEAR[rgb[y::2, x::2, k]] * TO_CAMERA[c, k] for k in range(3))
        raw[y::2, x::2] = np.clip(v * (EXPOSED * gain * (WHITE - BLACK) / BALANCE[c]) + BLACK, 0, WHITE)
    return raw


def develop(packed, balance=BALANCE):
    """Y Cb Y Cr picture of W x H from packed raw lines. Colour at half the resolution, which is all 4:2:2 can use anyway."""
    from PIL import Image
    raw = unpack12(packed)[MARGIN[1] // 2 * 2:, MARGIN[0]:][:H, :W].astype(np.float32) - BLACK
    k = 1 / (EXPOSED * (WHITE - BLACK))
    cam = [raw[0::2, 0::2] * (k * balance[0]), (raw[0::2, 1::2] + raw[1::2, 0::2]) * (k * balance[1] / 2), raw[1::2, 1::2] * (k * balance[2])]
    rgb = []
    for row in FROM_CAMERA:
        v = cam[0] * row[0] + cam[1] * row[1] + cam[2] * row[2]
        rgb.append(Image.fromarray(GAMMA[np.clip(v * 4095, 0, 4095).astype(np.uint16)]))
    return interleave(Image.merge("RGB", rgb).convert("YCbCr"), W, H)


def interleave(ycbcr, w, h):
    """Y Cb Y Cr lines, w x h, from a YCbCr image of any size."""
    from PIL import Image
    y, cb, cr = ycbcr.split()
    out = np.empty((h, w * 2), np.uint8)
    out[:, 0::2] = np.asarray(y if y.size == (w, h) else y.resize((w, h), Image.BICUBIC))
    for i, p in ((1, cb), (3, cr)):
        out[:, i::4] = np.asarray(p if p.size == (w // 2, h) else p.resize((w // 2, h), Image.BILINEAR))
    return out


def planes(pixels):
    """Y, Cb and Cr of Y Cb Y Cr lines as three images, the last two half as wide."""
    from PIL import Image
    return [Image.fromarray(np.ascontiguousarray(p)) for p in (pixels[:, 0::2], pixels[:, 1::4], pixels[:, 3::4])]


def resize(pixels, w, h, box=None):
    """Scale Y Cb Y Cr lines to w x h (w even); box = (left, top, right, bottom) in source pixels."""
    from PIL import Image
    x0, y0, x1, y1 = box or (0, 0, pixels.shape[1] // 2, pixels.shape[0])
    if (x1 - x0, y1 - y0) == (w, h) and x0 % 2 == 0:
        return pixels[int(y0):int(y0) + h, int(x0) * 2:int(x0 + w) * 2]
    out, n = np.empty((h, w * 2), np.uint8), pixels.shape[1] // 4 * 4
    for (i, step), p in zip(((0, 2), (1, 4), (3, 4)), planes(pixels[:, :n])):
        k = step // 2                                       # chroma has half the columns
        b = (x0 / k, y0, min(x1 / k, p.width), min(y1, p.height))
        shrink = max(1.0, (y1 - y0) / h)
        q = p.resize((w // k, h), Image.BILINEAR, b, reducing_gap=1.5 if shrink > 2 else None)
        out[:, i::step] = np.asarray(q)
    return out


def gain(sixths):
    """How much more light a number of sixths of a stop is."""
    return 2 ** (sixths / 6)


@functools.lru_cache(2)
def correct_frame(name, picture):
    """The raw frame for a scene, well exposed; picture() gives it as an image, name tells scenes apart."""
    from PIL import Image, ImageOps
    fit = ImageOps.fit(picture(), (RAW_W, RAW_H), Image.BICUBIC)
    return expose(np.asarray(fit.convert("RGB")))


@functools.lru_cache(2)
def sensor_frame(name, picture, sixths=0):
    """The same, packed, and that many sixths of a stop too bright or too dark."""
    raw = correct_frame(name, picture)
    if sixths:
        v = np.arange(WHITE + 1, dtype=np.float32) - BLACK
        raw = np.clip(v * gain(sixths) + BLACK + .5, 0, WHITE).astype(np.uint16)[raw]
    return pack12(raw)


@functools.lru_cache(3)
def developed_frame(name, picture, sixths=0, balance=(1.0, 1.0)):
    """balance: more or less red and blue than suits the scene."""
    return develop(sensor_frame(name, picture, sixths), BALANCE * (balance[0], 1, balance[1]))


def brighter(image, sixths):
    """An RGB image as it looks with that much more light."""
    if not sixths:
        return image
    curve = GAMMA[np.clip(LINEAR * (gain(sixths) * 4095), 0, 4095).astype(np.uint16)]
    return image.point(curve.tolist() * 3)
