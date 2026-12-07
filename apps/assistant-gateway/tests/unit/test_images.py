"""Reading an image's size from its header, and the token estimate the reservation uses."""

from __future__ import annotations

import math
from collections.abc import Callable

import pytest
from fakes import jpeg_header, png_header, webp_vp8, webp_vp8l, webp_vp8x

from assistant_gateway.images import UnsupportedImage, image_size, image_tokens


@pytest.mark.parametrize(
    ("build", "media_type"),
    [
        (jpeg_header, "image/jpeg"),
        (png_header, "image/png"),
        (webp_vp8, "image/webp"),
        (webp_vp8l, "image/webp"),
        (webp_vp8x, "image/webp"),
    ],
    ids=["jpeg", "png", "webp_vp8", "webp_vp8l", "webp_vp8x"],
)
def test_reads_the_size_from_the_header(
    build: Callable[[int, int], bytes], media_type: str
) -> None:
    assert image_size(build(1600, 1000), media_type) == (1600, 1000)


def test_a_jpeg_size_is_found_after_other_segments() -> None:
    # An EXIF APP1 segment before the frame header, as phone cameras write.
    plain = jpeg_header(1600, 1000)
    exif = b"\xff\xe1\x00\x08Exif\x00\x00"
    assert image_size(plain[:2] + exif + plain[2:], "image/jpeg") == (1600, 1000)


@pytest.mark.parametrize(
    ("data", "media_type"),
    [
        (jpeg_header(1600, 1000)[:24], "image/jpeg"),  # cut inside the frame header
        (png_header(1600, 1000)[:20], "image/png"),
        (webp_vp8(1600, 1000)[:25], "image/webp"),
        (b"", "image/jpeg"),
        (b"GIF89a" + b"\x40\x06\xe8\x03" + b"\0" * 20, "image/gif"),
        (b"GIF89a" + b"\x40\x06\xe8\x03" + b"\0" * 20, "image/png"),
        (jpeg_header(1600, 1000), "image/png"),  # the bytes are a JPEG
        (png_header(1600, 1000), "image/webp"),
        (b"\xff\xd8\xff\xda\x00\x02" + b"\0" * 40, "image/jpeg"),  # scan data, no frame header
        (png_header(0, 1000), "image/png"),
    ],
    ids=[
        "truncated_jpeg",
        "truncated_png",
        "truncated_webp",
        "empty",
        "gif",
        "gif_labelled_png",
        "jpeg_labelled_png",
        "png_labelled_webp",
        "jpeg_without_sof",
        "zero_width",
    ],
)
def test_unreadable_or_mislabelled_images_are_unsupported(data: bytes, media_type: str) -> None:
    with pytest.raises(UnsupportedImage):
        image_size(data, media_type)


def test_tokens_of_an_image_over_the_provider_limit_are_counted_after_scaling() -> None:
    # Scaled to fit a longest side of 1568 px, as the provider does: 1568 x 980.
    assert image_tokens(1600, 1000) == math.ceil(1568 * 980 / 750)
    assert image_tokens(1000, 1600) == math.ceil(980 * 1568 / 750)


def test_tokens_of_an_image_within_the_limit() -> None:
    assert image_tokens(800, 500) == math.ceil(800 * 500 / 750)
    assert image_tokens(1568, 1568) == math.ceil(1568 * 1568 / 750)
