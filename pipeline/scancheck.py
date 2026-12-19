"""The scan check: after a scanning session, flag pages to rescan.

`archive check <bundle>` (also run at the end of `ingest`) looks at a bundle's
masters and reports three kinds of trouble:

**Blank.** A front that is blank. Fronts are never dropped by `ingest`, so a
blank one is either a blank sheet in the box or a sheet that didn't scan.
Blank *backs* are not flagged: `ingest` drops the clearly blank ones, and
faint ones stay as pages for screening on purpose (see `blank.py`).

**Skewed.** A page that went through tilted. Two signals:

- *The paper's edge.* Where the scanner's dark backing shows past the paper,
  the paper's edge runs at an angle to the image. This is a measurement of
  the sheet itself, so a small threshold is safe. ScanSnap Home deskews
  automatically when the page size is "Automatic detection", so with that
  profile this mostly catches sheets scanned in a fixed-size frame.
- *The lines of writing*, when no edge shows. His handwriting drifts uphill
  by up to 3.5° on B1's straight scans, so this signal needs a much larger
  angle before it means the sheet was tilted.

**Missing.** A sheet number with no front image (a master moved away or never
written), a placeholder slot still waiting for photo-pile photos, an image
that won't open, or a side much shorter than the other side of its sheet (the
scan was cut off by a jam or misfeed).

Gaps in printed page numbers are checked separately by `sequence.py`, from
the transcriptions, and reported alongside.

Nothing here changes a file. A flagged page is rescanned with
`archive rescan`, which keeps its page ID.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from pipeline import blank
from pipeline.ids import PageId

# Work at about 75 dpi for a letter page: enough for edges and lines of text.
WORK_LONG_EDGE = 800

# Paper edge: a pixel this dark (of 255) is scanner backing, not paper.
BACKING_LEVEL = 80
# Look this far in from each side for the paper's edge.
EDGE_SEARCH = 0.2
EDGE_SAMPLES = 60
# An edge needs this many samples showing backing before its angle counts.
EDGE_MIN_POINTS = 6
SKEW_EDGE_DEGREES = 1.5

# Lines of writing: try angles this far either way, in these steps.
TEXT_RANGE = 10.0
TEXT_STEP = 0.5
# On B1's straight scans the writing's own drift reached 3.5°.
SKEW_TEXT_DEGREES = 5.0
# The best angle must sharpen the lines this much over 0° to count.
TEXT_MIN_GAIN = 1.5
INK_DEPTH = 40

# Front and back of a scanned sheet come out within ~1.5% of each other in
# height (B1: at most 38 px of 2550). More than this and one side was cut off.
CUT_OFF_FRACTION = 0.05
SCANNER_COMMENT = "scansnap"


@dataclass(frozen=True)
class Flag:
    page: str  # page ID, or `B3-S7` for a whole sheet
    kind: str  # "blank" | "skewed" | "missing"
    reason: str

    def __str__(self) -> str:
        return f"{self.page}: {self.reason}"


@dataclass(frozen=True)
class Skew:
    degrees: float  # signed; 0 when nothing was measured
    source: str  # "edge" | "text" | "none"

    @property
    def skewed(self) -> bool:
        limit = SKEW_EDGE_DEGREES if self.source == "edge" else SKEW_TEXT_DEGREES
        return self.source != "none" and abs(self.degrees) >= limit


def _grey(img: Image.Image) -> Image.Image:
    img = ImageOps.exif_transpose(img).convert("L")
    w, h = img.size
    scale = min(1.0, WORK_LONG_EDGE / max(w, h))
    if scale < 1.0:
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.BOX)
    return img


def _edge_angle(img: Image.Image) -> float | None:
    """Angle of the paper's left edge, from how far the dark backing reaches in.

    Callers rotate the image to measure the other three edges. Theil–Sen (the
    median of pairwise slopes) keeps a black print area touching the edge from
    pulling the line, and anything reaching the search limit is left out.
    """
    w, h = img.size
    depth_limit = max(2, int(w * EDGE_SEARCH))
    px = img.load()
    points = []
    for i in range(EDGE_SAMPLES):
        y = int(h * (0.05 + 0.9 * i / (EDGE_SAMPLES - 1)))
        d = 0
        while d < depth_limit and px[d, y] < BACKING_LEVEL:
            d += 1
        if 0 < d < depth_limit:
            points.append((y, d))
    if len(points) < EDGE_MIN_POINTS:
        return None
    slopes = sorted(
        (d2 - d1) / (y2 - y1)
        for i, (y1, d1) in enumerate(points)
        for y2, d2 in points[i + 1:]
        if y2 != y1
    )
    return math.degrees(math.atan(slopes[len(slopes) // 2]))


def edge_skew(img: Image.Image) -> float | None:
    """The paper's tilt, unsigned, from whichever edges show backing, or None."""
    angles = []
    # Rotating by 90° steps brings each side to the left. Only the size of the
    # tilt matters for a rescan, so the direction is dropped.
    for turn in (0, 90, 180, 270):
        side = img if turn == 0 else img.rotate(turn, expand=True)
        a = _edge_angle(side)
        if a is not None:
            angles.append(abs(a))
    if not angles:
        return None
    angles.sort()
    return angles[len(angles) // 2]


def _sharpness(img: Image.Image) -> float:
    """How crisply ink falls into rows: big when lines of writing run level."""
    rows = img.resize((1, img.height), Image.BOX).tobytes()
    return sum((b - a) ** 2 for a, b in zip(rows, rows[1:]))


def text_skew(img: Image.Image) -> tuple[float, float]:
    """(angle, gain) of the lines of writing, tried level and sideways."""
    w, h = img.size
    inner = img.crop((int(w * 0.05), int(h * 0.05), int(w * 0.95), int(h * 0.95)))
    hist = inner.histogram()
    total = sum(hist)
    seen, paper = 0, 255
    for level in range(255, -1, -1):  # paper: the level a quarter of pixels reach
        seen += hist[level]
        if seen >= total / 4:
            paper = level
            break
    cutoff = paper - INK_DEPTH
    # Ink is white on black so rotation fills with "no ink". Very dark pixels
    # are backing, not ink.
    ink = inner.point(lambda v: 255 if BACKING_LEVEL <= v < cutoff else 0)
    best_angle, best, level = 0.0, 0.0, 0.0
    for base in (0, 90):
        turned = ink if base == 0 else ink.rotate(90, expand=True)
        level = max(level, _sharpness(turned))
        steps = int(TEXT_RANGE / TEXT_STEP)
        for k in range(-steps, steps + 1):
            a = k * TEXT_STEP
            s = _sharpness(turned.rotate(a, resample=Image.BILINEAR)) if a else _sharpness(turned)
            if s > best:
                best, best_angle = s, a
    return best_angle, (best / level if level else 0.0)


def skew(img: Image.Image) -> Skew:
    g = _grey(img)
    e = edge_skew(g)
    if e is not None:
        return Skew(round(e, 1), "edge")
    angle, gain = text_skew(g)
    if gain >= TEXT_MIN_GAIN:
        return Skew(angle, "text")
    return Skew(0.0, "none")


def _open(path: Path) -> Image.Image | None:
    try:
        img = Image.open(path)
        img.load()
        return img
    except (OSError, UnidentifiedImageError):
        return None


def _is_scan(img: Image.Image) -> bool:
    comment = img.info.get("comment", b"")
    if isinstance(comment, bytes):
        comment = comment.decode("latin-1")
    return SCANNER_COMMENT in comment.lower()


def check_masters(folder: Path, sheets: int, placeholders: list[int]) -> list[Flag]:
    """Flags for one bundle's masters, in sheet order.

    `sheets` and `placeholders` come from the bundle's entry in bundles.yaml.
    """
    from pipeline.ingest import bundle_pages, page_image

    bundle = folder.name
    pages = bundle_pages(folder) if folder.exists() else []
    have = {(p.sheet, p.page) for p in pages}
    flags: list[Flag] = []
    for sheet in range(1, max(sheets, max((p.sheet for p in pages), default=0)) + 1):
        sid = f"{bundle}-S{sheet}"
        if (sheet, 1) not in have:
            if sheet in placeholders:
                flags.append(Flag(sid, "missing", "waiting for photo-pile photos "
                                  f"(`archive ingest --photos {bundle}`)"))
            else:
                flags.append(Flag(sid, "missing", "no front image"))
            continue
        images = {}
        for side in (1, 2):
            if (sheet, side) not in have:
                continue
            pid = PageId(bundle, sheet, side)
            img = _open(page_image(folder, pid))
            if img is None:
                flags.append(Flag(str(pid), "missing", "image won't open (damaged file?)"))
                continue
            images[side] = img
            if side == 1:
                m = blank.marks(page_image(folder, pid))
                if m.blank:
                    back = "back is blank too" if (sheet, 2) not in have else "back has marks"
                    flags.append(Flag(str(pid), "blank", f"front is blank ({back}). "
                                      "Rescan if the sheet has writing on it"))
            s = skew(img)
            if s.skewed:
                what = "paper edge" if s.source == "edge" else "lines of writing"
                flags.append(Flag(str(pid), "skewed", f"tilted {abs(s.degrees):.1f}° ({what})"))
        if 1 in images and 2 in images and all(_is_scan(i) for i in images.values()):
            (w1, h1), (w2, h2) = images[1].size, images[2].size
            for side, mine, other in ((1, h1, h2), (2, h2, h1)):
                if mine < other * (1 - CUT_OFF_FRACTION):
                    flags.append(Flag(
                        str(PageId(bundle, sheet, side)), "missing",
                        f"{mine} px tall against {other} px for the other side: cut off?",
                    ))
        for img in images.values():
            img.close()
    return flags


def report(bundle: str, flags: list[Flag]) -> str:
    """The check's printout: one section per kind of flag, then the rescan hint."""
    if not flags:
        return f"{bundle}: no blank, skewed or missing pages."
    lines = [f"{bundle}: {len(flags)} page{'s' if len(flags) != 1 else ''} to look at."]
    for kind, title in (("blank", "Blank"), ("skewed", "Skewed"), ("missing", "Missing")):
        mine = [f for f in flags if f.kind == kind]
        if mine:
            lines.append(f"{title}:")
            lines.extend(f"  {f}" for f in mine)
    # Flags on a page are fixed by rescanning its sheet. Flags on a whole sheet
    # (no front, photo pile waiting) need the sheet found or photographed first.
    pages = sorted({pid for f in flags if (pid := PageId.try_parse(f.page))})
    sheets = list(dict.fromkeys(f"{p.bundle}-S{p.sheet}" for p in pages))
    if sheets:
        lines.append(
            "To rescan, put the sheets back through in this order, then run "
            f"`archive rescan {' '.join(sheets)}`."
        )
    return "\n".join(lines)
