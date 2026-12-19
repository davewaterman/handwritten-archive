"""Image handling: straightening pages and preparing them for a model."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageOps

# Claude's vision limit on current models: 2576 px on the long edge, ~3.75 MP.
MAX_LONG_EDGE = 2576
MAX_PIXELS = 3_750_000
MAX_BYTES = 5 * 1024 * 1024

ROTATIONS = (0, 90, 180, 270)


def load(path: Path) -> Image.Image:
    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img)
        return img.convert("RGB")


def rotate_clockwise(img: Image.Image, degrees: int) -> Image.Image:
    if degrees not in ROTATIONS:
        raise ValueError(f"rotation must be one of {ROTATIONS}, got {degrees}")
    if degrees == 0:
        return img
    return img.rotate(-degrees, expand=True)


def fit(img: Image.Image, long_edge: int = MAX_LONG_EDGE, max_pixels: int = MAX_PIXELS) -> Image.Image:
    w, h = img.size
    scale = min(1.0, long_edge / max(w, h), (max_pixels / (w * h)) ** 0.5)
    if scale >= 1.0:
        return img
    return img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)


def to_jpeg(img: Image.Image, quality: int = 90) -> bytes:
    while True:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        data = buf.getvalue()
        if len(data) <= MAX_BYTES or quality <= 50:
            return data
        quality -= 10
