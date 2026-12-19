"""Blank backs and placeholder cards: two cheap pixel checks used by `ingest`.

**Blank backs.** A back is dropped only when it is clearly blank: almost no
pixel is noticeably darker than the paper. Faint show-through from the front,
a pencilled word, or a stain all count as marks, so the back is kept as a `P2`
and screening decides at transcription. A wrongly kept blank costs one cheap
screening call; a wrongly dropped back would lose something he wrote, so the
check leans hard towards keeping.

**Placeholder cards.** The card (`archive card`) is a sheet with a large solid
black panel. Nothing in the box looks like that across the middle of a page,
so a side whose centre is almost all black is a placeholder.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

# Work at about 100 dpi: enough to keep a pencil stroke, small enough to be quick.
WORK_LONG_EDGE = 1100
# Scanner edges and photo borders throw shadows; ignore this much of each side.
MARGIN = 0.05
# A pixel is a mark if it is this many grey levels (of 255) darker than the paper.
# Measured on the samples: X1-S5 (blank, with show-through) has 1.2% of its
# pixels 20 levels darker than the paper but only 0.003% at 30, so 30 would drop
# it. Paper grain and scanner noise stay well inside 20 after the median filter.
MARK_DEPTH = 20
# A back is blank when marks cover less than this fraction of it: about 50
# pixels at the working size, a little under one short pencilled word.
MAX_MARK_FRACTION = 0.00005

# Placeholder card: the middle of the side must be at least this dark and full.
CARD_CENTRE = 0.25  # inspect the middle half of each dimension
CARD_DARK_LEVEL = 90
CARD_MIN_DARK_FRACTION = 0.85


@dataclass(frozen=True)
class Marks:
    paper: int  # paper brightness, 0–255
    fraction: float  # share of pixels darker than the paper by MARK_DEPTH

    @property
    def blank(self) -> bool:
        return self.fraction < MAX_MARK_FRACTION


def _grey(path: Path) -> Image.Image:
    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img).convert("L")
    w, h = img.size
    scale = min(1.0, WORK_LONG_EDGE / max(w, h))
    if scale < 1.0:
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.BOX)
    return img


def _crop(img: Image.Image, inset: float) -> Image.Image:
    w, h = img.size
    dx, dy = int(w * inset), int(h * inset)
    return img.crop((dx, dy, w - dx, h - dy)) if w > 2 * dx and h > 2 * dy else img


def marks(path: Path) -> Marks:
    # A 3×3 median removes scanner noise and dust specks but keeps 2 px strokes.
    img = _crop(_grey(path), MARGIN).filter(ImageFilter.MedianFilter(3))
    hist = img.histogram()
    total = sum(hist)
    # Paper is the brightness that half the pixels reach or exceed: on a blank
    # or lightly written page that is the paper, whatever its tint.
    seen, paper = 0, 255
    for level in range(255, -1, -1):
        seen += hist[level]
        if seen >= total / 2:
            paper = level
            break
    cutoff = paper - MARK_DEPTH
    dark = sum(hist[: max(0, cutoff)])
    return Marks(paper=paper, fraction=dark / total if total else 0.0)


def is_blank(path: Path) -> bool:
    return marks(path).blank


def is_placeholder(path: Path) -> bool:
    img = _crop(_grey(path), CARD_CENTRE)
    hist = img.histogram()
    total = sum(hist)
    return total > 0 and sum(hist[:CARD_DARK_LEVEL]) / total >= CARD_MIN_DARK_FRACTION


def placeholder_card(size: tuple[int, int] = (2550, 3300)) -> Image.Image:
    """A letter-size page at 300 dpi: a black panel with the instructions knocked out."""
    w, h = size
    img = Image.new("L", size, 255)
    draw = ImageDraw.Draw(img)
    pad = int(w * 0.08)
    draw.rectangle((pad, pad, w - pad, h - pad), fill=0)
    try:
        font = ImageFont.load_default(size=int(w * 0.07))
        small = ImageFont.load_default(size=int(w * 0.03))
    except TypeError:  # pragma: no cover - very old Pillow
        font = small = ImageFont.load_default()
    lines = [
        ("PLACEHOLDER", font),
        ("A sheet from this bundle is on the photo pile.", small),
        ("Feed this card in its place. Remove it afterwards.", small),
    ]
    y = h // 2 - int(w * 0.12)
    for text, f in lines:
        tw = draw.textlength(text, font=f)
        draw.text(((w - tw) / 2, y), text, fill=255, font=f)
        y += int(w * 0.11) if f is font else int(w * 0.05)
    return img
