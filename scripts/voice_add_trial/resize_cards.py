"""Make the card photos small enough for the gateway (dev-only; Pillow is not a project dependency).

A phone photo is 2-6 MB and the eval use case refuses an image over `max_image_bytes` (1 500 000).
Run it on the cards folder before the trial:

    uv run --project apps/api --with pillow python -m scripts.voice_add_trial.resize_cards \\
        scripts/voice_add_trial/cards

(`--with pillow-heif` as well to open HEIC photos.) For every .jpg, .jpeg, .png, .webp, .heic and
.heif file directly in the folder it writes a JPEG whose longest side is at most 1600 px, with the
EXIF orientation applied and a white background behind any transparency. Quality starts at 85 and
steps down to 75, 65 and 55; if the file is still over the limit the picture shrinks by x0.8 and
it starts again. A JPEG that is already small enough and upright is left alone; any other JPEG is
replaced in place; a file of another type becomes `<name>.jpg` next to it (the original stays, and
an existing `<name>.jpg` is never overwritten). Nothing outside the folder is touched, and it prints
only file names and sizes.
"""

from __future__ import annotations

import argparse
import io
import sys
from collections.abc import Sequence
from pathlib import Path

from scripts.voice_add_trial.cases import MAX_IMAGE_BYTES

MAX_LONG_SIDE = 1600
QUALITIES = (85, 75, 65, 55)
SHRINK = 0.8
MIN_LONG_SIDE = 200  # below this a card is unreadable: give up rather than loop
SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
WHITE = (255, 255, 255)


class CannotResize(Exception):
    """The picture cannot be opened, or cannot get under the limit."""


def _upright_rgb(image):  # noqa: ANN001, ANN202 - Pillow is imported lazily
    from PIL import Image, ImageOps

    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, WHITE)
        flat.paste(rgba, mask=rgba.getchannel("A"))
        return flat
    return image.convert("RGB")


def resize_image(data: bytes) -> bytes:
    """`data` (any picture Pillow opens) as a JPEG within the size and dimension limits."""
    from PIL import Image, UnidentifiedImageError

    try:
        image = _upright_rgb(Image.open(io.BytesIO(data)))
    except (UnidentifiedImageError, OSError) as e:
        raise CannotResize("cannot open it as a picture") from e
    scale = min(1.0, MAX_LONG_SIDE / max(image.size))
    while True:
        size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
        picture = image if size == image.size else image.resize(size, Image.Resampling.LANCZOS)
        for quality in QUALITIES:
            buffer = io.BytesIO()
            picture.save(buffer, "JPEG", quality=quality)
            if buffer.tell() <= MAX_IMAGE_BYTES:
                return buffer.getvalue()
        scale *= SHRINK
        if max(image.size) * scale < MIN_LONG_SIDE:  # only after a pass failed: a small one is fine
            raise CannotResize(f"still over {MAX_IMAGE_BYTES:,} bytes at {MIN_LONG_SIDE} px")


def _already_fine(data: bytes) -> bool:
    """A JPEG that is small enough, within 1600 px and upright needs no new encoding."""
    from PIL import Image

    if len(data) > MAX_IMAGE_BYTES:
        return False
    try:
        with Image.open(io.BytesIO(data)) as image:
            upright = image.getexif().get(0x0112, 1) == 1
            return image.format == "JPEG" and upright and max(image.size) <= MAX_LONG_SIDE
    except OSError:
        return False


def _replace(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def process(folder: Path) -> int:
    """Resize every picture directly in `folder`; the number that failed."""
    try:  # a HEIC opener is optional
        from pillow_heif import register_heif_opener

        register_heif_opener()
    except ImportError:
        pass
    failed = 0
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in SUFFIXES)
    for path in files:
        if path.is_symlink() or not path.is_file():
            continue
        is_jpeg = path.suffix.lower() in (".jpg", ".jpeg")
        target = path if is_jpeg else path.with_suffix(".jpg")
        if not is_jpeg and target.exists():
            print(f"{path.name}: skipped ({target.name} is already there)")
            continue
        data = path.read_bytes()
        try:
            if is_jpeg and _already_fine(data):
                print(f"{path.name}: {len(data):,} bytes, left as it is")
                continue
            resized = resize_image(data)
        except CannotResize as e:
            print(f"{path.name}: {e}", file=sys.stderr)
            failed += 1
            continue
        _replace(target, resized)
        print(f"{path.name}: {len(data):,} -> {target.name} {len(resized):,} bytes")
    return failed


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.voice_add_trial.resize_cards",
        description="Resize the card photos in a folder to JPEGs the gateway accepts.",
    )
    parser.add_argument("folder", type=Path, help="the cards folder (photos directly in it)")
    args = parser.parse_args(argv)
    if not args.folder.is_dir():
        print(f"{args.folder} is not a folder.", file=sys.stderr)
        return 2
    try:
        import PIL  # noqa: F401
    except ImportError:
        print(
            "Pillow is needed: run with `uv run --project apps/api --with pillow python -m ...`.",
            file=sys.stderr,
        )
        return 2
    return 1 if process(args.folder) else 0


if __name__ == "__main__":
    sys.exit(main())
