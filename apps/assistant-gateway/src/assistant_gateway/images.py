"""Reading an image's size from its header, to price it before the provider call.

The gateway reserves the worst case before it calls the provider, so it needs each image's token
count first. The provider counts an image as about width x height / 750 tokens, after scaling it
down to fit a longest side of 1568 px. Only the header is read: nothing is decoded, and no image
library is needed.

Only JPEG, PNG and WebP are accepted, and the bytes must be the format the request names, so a
caller cannot get an image past the size reading under another label.
"""

from __future__ import annotations

import math

MEDIA_TYPES = ("image/jpeg", "image/png", "image/webp")

# The provider scales an image down to fit this longest side before it counts tokens.
MAX_LONG_SIDE = 1568
PIXELS_PER_TOKEN = 750

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# JPEG start-of-frame markers, which hold the size: C0-CF except DHT (C4), JPG (C8), DAC (CC).
_JPEG_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
# Markers with no length after them: TEM, RST0-7, SOI, EOI.
_JPEG_STANDALONE = frozenset({0x01, *range(0xD0, 0xDA)})
_JPEG_SOS = 0xDA


class UnsupportedImage(Exception):
    """The bytes are not a JPEG, PNG or WebP of the named type with a readable size."""


def image_size(data: bytes, media_type: str) -> tuple[int, int]:
    """(width, height) from the header of `data`, which must be `media_type`.

    Raises `UnsupportedImage`.
    """
    if media_type == "image/jpeg":
        width, height = _jpeg_size(data)
    elif media_type == "image/png":
        width, height = _png_size(data)
    elif media_type == "image/webp":
        width, height = _webp_size(data)
    else:
        raise UnsupportedImage("media type not accepted")
    if width < 1 or height < 1:
        raise UnsupportedImage("empty image")
    return width, height


def image_tokens(width: int, height: int) -> int:
    """The provider's token count for an image, after it scales to fit MAX_LONG_SIDE.

    A scaled side is rounded up, so the estimate never falls below the provider's.
    """
    long_side = max(width, height)
    if long_side > MAX_LONG_SIDE:
        width = -(-width * MAX_LONG_SIDE // long_side)
        height = -(-height * MAX_LONG_SIDE // long_side)
    return math.ceil(width * height / PIXELS_PER_TOKEN)


def _png_size(data: bytes) -> tuple[int, int]:
    # Signature, then the IHDR chunk first: length (4), type (4), width (4), height (4).
    if len(data) < 24 or not data.startswith(_PNG_SIGNATURE) or data[12:16] != b"IHDR":
        raise UnsupportedImage("not a PNG")
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def _jpeg_size(data: bytes) -> tuple[int, int]:
    if not data.startswith(b"\xff\xd8"):
        raise UnsupportedImage("not a JPEG")
    i = 2
    while True:
        # A marker is 0xFF (any number of fill 0xFFs), then its code.
        if i >= len(data) or data[i] != 0xFF:
            raise UnsupportedImage("no frame header")
        while i < len(data) and data[i] == 0xFF:
            i += 1
        if i >= len(data):
            raise UnsupportedImage("no frame header")
        marker = data[i]
        i += 1
        if marker in _JPEG_STANDALONE:
            continue
        if marker == _JPEG_SOS:
            raise UnsupportedImage("no frame header before the scan")  # the size comes first
        if i + 2 > len(data):
            raise UnsupportedImage("truncated")
        length = int.from_bytes(data[i : i + 2], "big")
        if length < 2:
            raise UnsupportedImage("bad segment length")
        if marker in _JPEG_SOF:
            # Length (2), precision (1), height (2), width (2).
            if i + 7 > len(data) or length < 7:
                raise UnsupportedImage("truncated")
            height = int.from_bytes(data[i + 3 : i + 5], "big")
            width = int.from_bytes(data[i + 5 : i + 7], "big")
            return width, height
        i += length


def _webp_size(data: bytes) -> tuple[int, int]:
    # RIFF header (12), then the first chunk's type (4) and size (4); its data starts at 20.
    if len(data) < 20 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise UnsupportedImage("not a WebP")
    chunk = data[12:16]
    if len(data) < {b"VP8 ": 30, b"VP8L": 25, b"VP8X": 30}.get(chunk, 0):
        raise UnsupportedImage("truncated")
    if chunk == b"VP8 ":
        # Frame tag (3), start code 9d 01 2a, then 14-bit width and height.
        if data[23:26] != b"\x9d\x01\x2a":
            raise UnsupportedImage("bad VP8 start code")
        width = int.from_bytes(data[26:28], "little") & 0x3FFF
        height = int.from_bytes(data[28:30], "little") & 0x3FFF
        return width, height
    if chunk == b"VP8L":
        # Signature 0x2f, then width-1 and height-1 in 14 bits each.
        if data[20] != 0x2F:
            raise UnsupportedImage("bad VP8L signature")
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8X":
        # Flags (1), reserved (3), then canvas width-1 and height-1 in 24 bits each.
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        return width, height
    raise UnsupportedImage("unknown WebP chunk")
