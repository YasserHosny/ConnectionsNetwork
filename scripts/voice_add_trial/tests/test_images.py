"""Reading a photo's size from its JPEG header, to price it (the gateway's own estimate)."""

from __future__ import annotations

import pytest

from scripts.voice_add_trial.images import NotAJpeg, image_tokens, jpeg_size
from scripts.voice_add_trial.tests.test_run import jpeg


def test_the_size_is_read_from_the_frame_header() -> None:
    assert jpeg_size(jpeg(1600, 1000)) == (1600, 1000)


def test_segments_before_the_frame_are_skipped() -> None:
    exif = b"\xff\xe1" + (2 + 6).to_bytes(2, "big") + b"Exif\x00\x00"
    plain = jpeg(640, 480)
    assert jpeg_size(plain[:3] + b"\xe0\x00\x04ab" + exif + b"\xff" + plain[3:]) == (640, 480)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x89PNG\r\n\x1a\n" + bytes(30),
        b"\xff\xd8\xff\xd9",  # no frame header
        b"\xff\xd8\xff\xda\x00\x02",  # the scan comes first
        b"\xff\xd8\xff\xc0\x00\x11\x08",  # cut off
        jpeg(0, 10),
    ],
)
def test_bytes_that_are_not_a_readable_jpeg_are_refused(data: bytes) -> None:
    with pytest.raises(NotAJpeg):
        jpeg_size(data)


@pytest.mark.parametrize(
    ("width", "height", "tokens"),
    [(800, 600, 640), (1568, 980, 2049), (3000, 2000, 2187)],
)
def test_tokens_follow_the_providers_rule_after_fitting_1568_px(
    width: int, height: int, tokens: int
) -> None:
    assert image_tokens(width, height) == tokens
