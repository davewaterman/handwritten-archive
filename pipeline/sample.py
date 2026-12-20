"""`archive sample`: the site, running on an invented archive (sample/).

It needs no private data, no API key and no download: the scans are drawn from the
transcriptions, the index is built in a temporary folder, and the site opens on this
machine only. With `ANTHROPIC_API_KEY` set the guide works too, using the real
embedding model.
"""

from __future__ import annotations

import hashlib
import random
import re
import shutil
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from pipeline import public, vetting
from pipeline.config import REPO_ROOT, Paths
from pipeline.initials import BundleFound, make_page
from pipeline.person import load as load_person
from pipeline.site import EMBED_DIMS, SiteReport, build
from pipeline.transcription import split

SAMPLE = REPO_ROOT / "sample"
HANDWRITING = SAMPLE / "fonts" / "ReenieBeanie.ttf"

SIZE = (1275, 1650)  # a letter sheet at 150 dpi
LEFT, TOP, LINE = 170, 150, 74
PAPER, RULE, INK, FAINT = "#f6f1e3", "#cfd8e3", "#26304f", "#8b8fa3"

TOKEN_RE = re.compile(r"(~~.+?~~|\[[^\]]*\?\]|\[illegible\])")
MARGIN_RE = re.compile(r"\[margin:\s*([^\]]*)\]")
STEP_RE = re.compile(r"\[diagram:\s*([^\]]*)\]")


class StandInEmbedder:
    """Vectors with no meaning. Only the guide compares them, and it's off without a key."""

    def embed(self, texts: list[str]) -> list[np.ndarray]:
        return [np.random.default_rng(int(hashlib.sha256(t.encode()).hexdigest()[:8], 16))
                .standard_normal(EMBED_DIMS).astype(np.float32) for t in texts]


# ---- drawing a page ----

def hand(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(HANDWRITING), size)


def wobbly(draw: ImageDraw.ImageDraw, points: list[tuple[float, float]], rng: random.Random,
           width: int = 4, fill: str = INK) -> None:
    """A line through `points`, as steady as a hand."""
    path = []
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        steps = max(2, int(((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5 // 25))
        path += [(x0 + (x1 - x0) * i / steps + rng.uniform(-2, 2),
                  y0 + (y1 - y0) * i / steps + rng.uniform(-2, 2)) for i in range(steps + 1)]
    draw.line(path, fill=fill, width=width, joint="curve")


def write_words(draw: ImageDraw.ImageDraw, text: str, rng: random.Random, y: float = TOP,
                font_size: int = 66) -> None:
    font = hand(font_size)
    for line in text.split("\n"):
        x = LEFT + rng.uniform(-6, 6)
        for part in filter(None, TOKEN_RE.split(line)):
            struck = part.startswith("~~")
            unreadable = part == "[illegible]"
            words = part.strip("~") if struck else "mmwmum" if unreadable else \
                re.sub(r"^\[(.*)\?\]$", r"\1", part)
            width = font.getlength(words)
            at = y + rng.uniform(-3, 3)
            if unreadable:
                wobbly(draw, [(x + i * width / 12, at + (30 if i % 2 else 52)) for i in range(13)], rng)
            else:
                draw.text((x, at), words, font=font, fill=FAINT if part.startswith("[") else INK)
            if struck:
                wobbly(draw, [(x - 4, at + 42), (x + width + 4, at + 36)], rng)
            x += width
        y += LINE


def draw_writing(img: Image.Image, text: str, rng: random.Random) -> None:
    draw = ImageDraw.Draw(img)
    for y in range(TOP + 62, SIZE[1] - 60, LINE):
        draw.line((0, y, SIZE[0], y), fill=RULE, width=2)
    write_words(draw, MARGIN_RE.sub("", text), rng)
    for note in MARGIN_RE.findall(text):
        strip = Image.new("RGBA", (700, 80))
        ImageDraw.Draw(strip).text((0, 0), note, font=hand(56), fill=INK)
        turned = strip.rotate(90, expand=True)
        img.paste(turned, (50, 500), turned)


def draw_printed(img: Image.Image, text: str, rng: random.Random) -> None:
    draw, y = ImageDraw.Draw(img), TOP
    font = ImageFont.load_default(34)
    for line in re.sub(r"\[other:\s*([^\]]*)\]", r"\1 wrote:", text).replace("[/other]", "").split("\n"):
        draw.text((LEFT, y), line, font=font, fill="#222222")
        y += 50


def draw_flyer(img: Image.Image, text: str, rng: random.Random) -> None:
    draw = ImageDraw.Draw(img)
    draw.rectangle((110, 130, SIZE[0] - 110, 520), fill="#b5472f")
    draw.text((SIZE[0] / 2, 325), "SPRING SALE", font=ImageFont.load_default(130), fill=PAPER, anchor="mm")
    for i, item in enumerate(("PAINT", "ROPE", "GARDEN TOOLS")):
        draw.text((SIZE[0] / 2, 720 + i * 190), item, font=ImageFont.load_default(90), fill="#333333",
                  anchor="mm")
    draw.text((SIZE[0] / 2, 1450), "this week only", font=ImageFont.load_default(44), fill="#333333",
              anchor="mm")


def draw_boat(img: Image.Image, text: str, rng: random.Random) -> None:
    draw = ImageDraw.Draw(img)
    wobbly(draw, [(200, 700), (330, 930), (930, 930), (1090, 660), (640, 730), (200, 700)], rng, 6)
    for x in (410, 640, 860):
        wobbly(draw, [(x - 45, 770), (x + 45, 770)], rng, 6)
    for x in (480, 760):
        wobbly(draw, [(x, 700), (x - 190, 1080), (x - 225, 1160), (x - 175, 1150), (x - 190, 1080)], rng, 5)
    wobbly(draw, [(120, 1010), (330, 990), (560, 1015), (830, 990), (1160, 1012)], rng, 3, FAINT)
    write_words(draw, "12 ft\n4 ft at the middle", rng, y=360)


def draw_diagram(img: Image.Image, text: str, rng: random.Random) -> None:
    draw, font = ImageDraw.Draw(img), hand(50)
    for row, chain in enumerate(STEP_RE.findall(text)):
        steps, y = [s.strip() for s in chain.split("→")], 420 + row * 420
        wide = (SIZE[0] - 160) / len(steps)
        for i, step in enumerate(steps):
            x0, x1 = 80 + i * wide, 80 + (i + 1) * wide - 55
            wobbly(draw, [(x0, y), (x1, y), (x1, y + 190), (x0, y + 190), (x0, y)], rng)
            words = step.split()
            lines = [" ".join(words[j : j + 2]) for j in range(0, len(words), 2)]
            for j, line in enumerate(lines):
                draw.text(((x0 + x1) / 2, y + 95 + (j - (len(lines) - 1) / 2) * 52), line, font=font,
                          fill=INK, anchor="mm")
            if i + 1 < len(steps):
                wobbly(draw, [(x1 + 6, y + 95), (x1 + 48, y + 95)], rng)
                wobbly(draw, [(x1 + 32, y + 80), (x1 + 48, y + 95), (x1 + 32, y + 110)], rng)


def draw_sums(img: Image.Image, text: str, rng: random.Random) -> None:
    draw = ImageDraw.Draw(img)
    write_words(draw, "  48\n  16\n+ 9\n  73\n\n  73 x 4\n  292", rng, y=300, font_size=90)
    wobbly(draw, [(170, 515), (330, 510)], rng)


DRAWN = {"B1-S1-P2": draw_boat, "B1-S2-P2": draw_flyer, "B1-S3-P1": draw_diagram, "B2-S3-P2": draw_sums}


def draw_scan(page_id: str, kind: str, text: str) -> Image.Image:
    """The page as if scanned: a little crooked on the scanner's grey. The same every time."""
    rng = random.Random(page_id)
    img = Image.new("RGB", SIZE, "#ffffff" if kind == "printed" else PAPER)
    draw = DRAWN.get(page_id) or (draw_printed if kind == "printed" else draw_writing)
    draw(img, text, rng)
    return img.rotate(rng.uniform(-0.7, 0.7), resample=Image.Resampling.BICUBIC, fillcolor="#d9d7d2")


# ---- building it ----

def build_sample(work: Path, embed=None) -> tuple[Path, SiteReport]:
    """Draw the scans and build the site's data in `work`; where the site reads it from."""
    paths = Paths(files_root=work, data=work / "data")
    shutil.copytree(SAMPLE, paths.data, ignore=shutil.ignore_patterns("fonts"))
    for f in sorted(paths.transcriptions.glob("*/*.md")):
        fm, text = split(f.read_text())
        out = paths.scans / fm["bundle"] / f"{fm['id']}.jpg"
        out.parent.mkdir(parents=True, exist_ok=True)
        draw_scan(fm["id"], fm["kind"], text.strip("\n")).save(out, quality=88)
    embed = embed or StandInEmbedder().embed
    report = build(paths, paths.site, embed)
    approve_all(paths)
    public.build(paths, paths.public_site, embed)
    if wrong := public.check(paths, paths.public_site):
        raise public.SiteError("; ".join(wrong))
    return paths.site, report


def approve_all(paths: Paths) -> None:
    """Stands in for the two steps that need an API key: every page is vetted as public, and
    read for names. `public-decisions.yaml` still holds one back, and `initials.yaml` still
    says whose names are replaced."""
    system = vetting.instructions(paths.rules_file, load_person(paths.person_file))
    for folder in paths.transcriptions.iterdir():
        found = {}
        for f in folder.glob("*.md"):
            found[f.stem] = make_page(f.stem, *split(f.read_text())).fingerprint
        BundleFound(pages=found).save(paths.names_found / f"{folder.name}.json")
        vetting.save_results(paths.vetting, folder.name, {
            p.id: {"reason": "", "check": "", "passages": [], "verdict": "public",
                   "page": p.fingerprint(), "rules": vetting.rules_fingerprint(system)}
            for p in vetting.load_pages(paths, [folder.name])})
