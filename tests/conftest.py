from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

import pytest
from PIL import ExifTags, Image, ImageDraw

from pipeline.config import Paths
from pipeline.person import Person

WALTER = Person("Walter", "Ashby", "Walter Ashby", "1931–2009")


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    files, data = tmp_path / "files", tmp_path / "data"
    (files / "inbox").mkdir(parents=True)
    (files / "scans").mkdir()
    data.mkdir()
    (data / "person.yaml").write_text("name: Walter\nsurname: Ashby\nyears: 1931–2009\n")
    return Paths(files_root=files, data=data)


def make_capture(
    path: Path,
    taken: dt.datetime,
    source: str = "scanner",
    size: tuple[int, int] = (200, 260),
    color: str = "white",
    content: str = "writing",
) -> Path:
    """A small JPEG with the metadata a ScanSnap or a camera app (PhotoScan, a phone) writes.

    `content` is "writing" (a few dark strokes), "blank" (bare paper), or
    "placeholder" (the printed placeholder card).
    """
    if content == "placeholder":
        from pipeline.blank import placeholder_card

        img = placeholder_card(size).convert("RGB")
    else:
        img = Image.new("RGB", size, color)
        if content == "writing":
            draw = ImageDraw.Draw(img)
            w, h = size
            for y in range(h // 4, h * 3 // 4, h // 8):
                draw.line((w // 5, y, w * 4 // 5, y + 5), fill="black", width=4)
    path.parent.mkdir(parents=True, exist_ok=True)
    if source == "scanner":
        # Real iX2500 output has no EXIF: just a JPEG comment naming the
        # software. Its only clock is the file name and the file's mtime.
        img.save(path, format="JPEG", comment=b"ScanSnap Home #iX2500")
        os.utime(path, (taken.timestamp(), taken.timestamp()))
    else:
        exif = Image.Exif()
        exif[ExifTags.Base.Make] = "Apple"
        exif[ExifTags.Base.Model] = "iPhone 17"
        exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = taken.strftime(
            "%Y:%m:%d %H:%M:%S"
        )
        img.save(path, format="JPEG", exif=exif)
    return path


class FakeEmbed:
    """Stands in for bge-small: a word-count vector over a fixed vocabulary, so related
    texts land near each other and tests run without the model."""

    VOCAB = ["river", "fishing", "father", "storm", "garden", "forgive", "love", "god",
             "music", "guitar", "tom", "camera", "video", "harbour", "boat", "morning"]

    def __call__(self, texts):
        return [self.vector(t) for t in texts]

    def vector(self, text):
        words = text.lower()
        v = [float(words.count(w)) for w in self.VOCAB]
        v += [0.0] * (384 - len(v))
        v[-1] = 0.01  # never all zeros
        return v


@pytest.fixture(autouse=True)
def fake_embeddings(monkeypatch):
    """The site build never loads the real model in tests."""
    import pipeline.site

    monkeypatch.setattr(pipeline.site, "_fastembed", lambda: FakeEmbed())


@pytest.fixture(autouse=True)
def no_real_keys(monkeypatch):
    """A real .env loaded by an earlier test must not turn on either guide or reach the API."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("PUBLIC_ANTHROPIC_API_KEY", raising=False)
