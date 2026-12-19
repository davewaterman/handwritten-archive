from __future__ import annotations

import random
from pathlib import Path

from PIL import Image, ImageDraw

from pipeline.blank import is_blank, is_placeholder, marks, placeholder_card


def save(img: Image.Image, path: Path) -> Path:
    img.save(path, format="JPEG", quality=90)
    return path


def paper(size=(850, 1100), tint=(236, 228, 210), noise=6, seed=1) -> Image.Image:
    """Yellowed paper with grain, the way an old blank back scans."""
    rng = random.Random(seed)
    img = Image.new("RGB", size, tint)
    px = img.load()
    for x in range(size[0]):
        for y in range(size[1]):
            d = rng.randint(-noise, noise)
            px[x, y] = tuple(max(0, min(255, c + d)) for c in tint)
    return img


def test_grainy_yellowed_paper_is_blank(tmp_path: Path) -> None:
    assert is_blank(save(paper(), tmp_path / "b.jpg"))


def test_dust_specks_dont_count(tmp_path: Path) -> None:
    img = paper()
    draw = ImageDraw.Draw(img)
    rng = random.Random(2)
    for _ in range(40):
        x, y = rng.randrange(850), rng.randrange(1100)
        draw.point((x, y), fill=(40, 40, 40))
    assert is_blank(save(img, tmp_path / "b.jpg"))


def test_a_single_pencilled_word_is_kept(tmp_path: Path) -> None:
    img = paper()
    ImageDraw.Draw(img).line((400, 500, 470, 505), fill=(150, 150, 150), width=3)
    assert not is_blank(save(img, tmp_path / "b.jpg"))


def test_faint_show_through_is_kept(tmp_path: Path) -> None:
    # Like X1-S5: lines of writing only ~25 levels darker than the paper.
    img = paper()
    draw = ImageDraw.Draw(img)
    for y in range(150, 950, 40):
        draw.line((100, y, 750, y + 3), fill=(208, 200, 184), width=4)
    m = marks(save(img, tmp_path / "b.jpg"))
    assert not m.blank


def test_margin_shadow_is_ignored(tmp_path: Path) -> None:
    img = paper()
    ImageDraw.Draw(img).rectangle((0, 0, 20, 1100), fill=(60, 60, 60))
    assert is_blank(save(img, tmp_path / "b.jpg"))


def test_placeholder_card_is_recognised(tmp_path: Path) -> None:
    card = save(placeholder_card().convert("RGB"), tmp_path / "card.jpg")
    assert is_placeholder(card)
    assert not is_placeholder(save(paper(), tmp_path / "blank.jpg"))


def test_dense_writing_is_not_a_placeholder(tmp_path: Path) -> None:
    img = paper()
    draw = ImageDraw.Draw(img)
    for y in range(100, 1000, 12):
        draw.line((80, y, 770, y), fill=(20, 20, 20), width=5)
    assert not is_placeholder(save(img, tmp_path / "w.jpg"))
