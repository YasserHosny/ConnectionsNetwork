"""A JPEG's size from its header, to price a card photo before it is sent.

The same estimate the gateway makes (`assistant_gateway.images`, which the trial's environment
cannot import): the provider counts an image as about width x height / 750 tokens, after scaling
it down to fit a longest side of 1568 px. Only the header is read; nothing is decoded.
"""

from __future__ import annotations

import math

JPEG_MEDIA_TYPE = "image/jpeg"
MAX_LONG_SIDE = 1568
PIXELS_PER_TOKEN = 750

# Start-of-frame markers, which hold the size: C0-CF except DHT (C4), JPG (C8), DAC (CC).
_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
# Markers with no length after them: TEM, RST0-7, SOI, EOI.
_STANDALONE = frozenset({0x01, *range(0xD0, 0xDA)})
_SOS = 0xDA


class NotAJpeg(ValueError):
    """The bytes are not a JPEG with a readable size."""


def jpeg_size(data: bytes) -> tuple[int, int]:
    """(width, height) from the frame header of a JPEG. Raises `NotAJpeg`."""
    if not data.startswith(b"\xff\xd8\xff"):
        raise NotAJpeg("not a JPEG")
    i = 2
    while True:
        if i >= len(data) or data[i] != 0xFF:
            raise NotAJpeg("no frame header")
        while i < len(data) and data[i] == 0xFF:  # fill bytes, then the marker code
            i += 1
        if i >= len(data):
            raise NotAJpeg("no frame header")
        marker = data[i]
        i += 1
        if marker in _STANDALONE:
            continue
        if marker == _SOS:
            raise NotAJpeg("no frame header before the scan")
        if i + 2 > len(data):
            raise NotAJpeg("truncated")
        length = int.from_bytes(data[i : i + 2], "big")
        if length < 2:
            raise NotAJpeg("bad segment length")
        if marker in _SOF:
            if i + 7 > len(data) or length < 7:
                raise NotAJpeg("truncated")
            height = int.from_bytes(data[i + 3 : i + 5], "big")
            width = int.from_bytes(data[i + 5 : i + 7], "big")
            if width < 1 or height < 1:
                raise NotAJpeg("empty image")
            return width, height
        i += length


def image_tokens(width: int, height: int) -> int:
    """The provider's token count for an image, after it scales to fit `MAX_LONG_SIDE`."""
    long_side = max(width, height)
    if long_side > MAX_LONG_SIDE:
        width = -(-width * MAX_LONG_SIDE // long_side)
        height = -(-height * MAX_LONG_SIDE // long_side)
    return math.ceil(width * height / PIXELS_PER_TOKEN)
