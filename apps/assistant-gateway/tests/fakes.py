"""Test doubles for the provider boundary. Nothing here touches the network."""

from __future__ import annotations

from assistant_gateway.providers.llm import LlmResult
from assistant_gateway.providers.speech import SpeechResult


class FakeLlm:
    """An `LlmProvider` that returns `outcome`, or raises it when it is an exception.

    Every call's keyword arguments are recorded in `calls`.
    """

    def __init__(self, outcome: LlmResult | Exception) -> None:
        self.outcome = outcome
        self.calls: list[dict[str, object]] = []

    def complete(self, **kwargs: object) -> LlmResult:
        self.calls.append(kwargs)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class FakeSpeech:
    """A `SpeechProvider` that returns `outcome`, or raises it when it is an exception.

    Every call is recorded in `calls` as (audio, mime, language).
    """

    def __init__(self, outcome: SpeechResult | Exception, name: str = "openai") -> None:
        self.name = name
        self.outcome = outcome
        self.calls: list[tuple[bytes, str, str | None]] = []

    def transcribe(self, audio: bytes, mime: str, language: str | None) -> SpeechResult:
        self.calls.append((audio, mime, language))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


# Minimal image headers: just enough bytes for `images.image_size` to read the dimensions.
# Nothing decodes them, so no pixel data follows.


def jpeg_header(width: int, height: int) -> bytes:
    """SOI, a JFIF APP0 segment, then a baseline SOF0 segment holding the size."""
    app0 = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = (
        b"\xff\xc0\x00\x11\x08"
        + height.to_bytes(2, "big")
        + width.to_bytes(2, "big")
        + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    )
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


def png_header(width: int, height: int) -> bytes:
    """The PNG signature and the IHDR chunk (its CRC is not checked)."""
    ihdr = width.to_bytes(4, "big") + height.to_bytes(4, "big") + b"\x08\x02\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + len(ihdr).to_bytes(4, "big") + b"IHDR" + ihdr + b"\0\0\0\0"


def _riff(chunk: bytes, payload: bytes) -> bytes:
    body = b"WEBP" + chunk + len(payload).to_bytes(4, "little") + payload
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def webp_vp8(width: int, height: int) -> bytes:
    """Lossy WebP: a key frame's tag, start code, then 14-bit width and height."""
    payload = (
        b"\x9d\x01\x00\x9d\x01\x2a" + width.to_bytes(2, "little") + height.to_bytes(2, "little")
    )
    return _riff(b"VP8 ", payload)


def webp_vp8l(width: int, height: int) -> bytes:
    """Lossless WebP: the 0x2f signature, then width-1 and height-1 in 14 bits each."""
    bits = (width - 1) | ((height - 1) << 14)
    return _riff(b"VP8L", b"\x2f" + bits.to_bytes(4, "little"))


def webp_vp8x(width: int, height: int) -> bytes:
    """Extended WebP: flags, reserved, then canvas width-1 and height-1 in 24 bits each."""
    payload = b"\x00\x00\x00\x00" + (width - 1).to_bytes(3, "little")
    return _riff(b"VP8X", payload + (height - 1).to_bytes(3, "little"))
