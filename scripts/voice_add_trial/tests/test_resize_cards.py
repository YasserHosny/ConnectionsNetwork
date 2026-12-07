"""The dev-only photo resizer. Pillow is not a project dependency: these run only where it is."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest

from scripts.voice_add_trial import resize_cards
from scripts.voice_add_trial.cases import MAX_IMAGE_BYTES

Image = pytest.importorskip("PIL.Image", reason="Pillow is not installed (run with --with pillow)")


def noisy(width: int, height: int) -> Image.Image:
    return Image.frombytes("RGB", (width, height), os.urandom(width * height * 3))


def jpeg_bytes(image: Image.Image, **kwargs: object) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", **kwargs)
    return buffer.getvalue()


def test_a_big_photo_is_resized_in_place_under_the_limit(tmp_path: Path) -> None:
    path = tmp_path / "big.jpg"
    path.write_bytes(jpeg_bytes(noisy(3000, 2000), quality=95))
    assert path.stat().st_size > MAX_IMAGE_BYTES
    assert resize_cards.process(tmp_path) == 0
    assert path.stat().st_size <= MAX_IMAGE_BYTES
    with Image.open(path) as out:
        assert max(out.size) <= 1600 and out.format == "JPEG"


def test_a_png_with_transparency_becomes_a_jpeg_next_to_it_on_white(tmp_path: Path) -> None:
    png = tmp_path / "scan.png"
    Image.new("RGBA", (100, 80), (0, 0, 0, 0)).save(png)
    assert resize_cards.process(tmp_path) == 0
    assert png.exists()
    with Image.open(tmp_path / "scan.jpg") as out:
        assert out.format == "JPEG" and out.getpixel((50, 40))[0] > 250


def test_the_exif_orientation_is_applied(tmp_path: Path) -> None:
    image = Image.new("RGB", (400, 200), (200, 10, 10))
    exif = image.getexif()
    exif[0x0112] = 6  # rotate 270 to display: the upright picture is 200 wide, 400 tall
    path = tmp_path / "turned.jpg"
    path.write_bytes(jpeg_bytes(image, exif=exif))
    resize_cards.process(tmp_path)
    with Image.open(path) as out:
        assert out.size == (200, 400)


def test_a_small_upright_jpeg_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "ok.jpg"
    data = jpeg_bytes(noisy(300, 200))
    path.write_bytes(data)
    resize_cards.process(tmp_path)
    assert path.read_bytes() == data


def test_an_existing_jpg_is_not_overwritten_by_a_converted_png(tmp_path: Path) -> None:
    (tmp_path / "a.jpg").write_bytes(b"keep")
    Image.new("RGB", (50, 50)).save(tmp_path / "a.png")
    resize_cards.process(tmp_path)
    assert (tmp_path / "a.jpg").read_bytes() == b"keep"


def test_it_prints_names_and_sizes_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "x.jpg").write_bytes(jpeg_bytes(noisy(2400, 1600), quality=95))
    resize_cards.process(tmp_path)
    assert capsys.readouterr().out.startswith("x.jpg: ")


def test_a_file_that_is_not_a_picture_is_reported_and_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "broken.png").write_bytes(b"not a picture")
    assert resize_cards.main([str(tmp_path)]) == 1
    assert "broken.png" in capsys.readouterr().err
