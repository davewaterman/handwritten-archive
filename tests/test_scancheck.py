from __future__ import annotations

import random
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from pipeline import bundles
from pipeline.cli import main
from pipeline.config import Paths
from pipeline.scancheck import check_masters, report, skew

SCAN = b"ScanSnap Home #iX2500"


def written(size=(850, 1100), seed=1) -> Image.Image:
    """A page of handwriting: rows of word-length strokes on white paper."""
    rng = random.Random(seed)
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    w, h = size
    for y in range(int(h * 0.1), int(h * 0.9), 36):
        x = int(w * 0.1)
        while x < w * 0.85:
            word = rng.randint(30, 90)
            drift = rng.randint(-2, 2)
            draw.line((x, y, x + word, y + drift), fill=(30, 30, 60), width=4)
            x += word + rng.randint(12, 24)
    return img


def tilted(img: Image.Image, degrees: float, backing: str) -> Image.Image:
    """A sheet that went through at an angle, cropped to its bounding box the
    way ScanSnap Home crops when it doesn't deskew."""
    return img.rotate(degrees, expand=True, resample=Image.BICUBIC, fillcolor=backing)


def save(img: Image.Image, path: Path, scan: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(path, format="JPEG", quality=90, **({"comment": SCAN} if scan else {}))
    return path


def kinds(flags) -> dict[str, str]:
    return {f.page: f.kind for f in flags}


# Skew


def test_straight_page_is_not_skewed() -> None:
    assert not skew(written()).skewed


@pytest.mark.parametrize("degrees", [2, 4, -3])
def test_tilted_paper_edge_against_dark_backing_is_skewed(degrees: float) -> None:
    s = skew(tilted(written(), degrees, backing=(25, 25, 25)))
    assert s.source == "edge"
    assert s.skewed
    assert abs(s.degrees) == pytest.approx(abs(degrees), abs=0.3)


def test_a_slight_edge_tilt_is_left_alone() -> None:
    assert not skew(tilted(written(), 0.8, backing=(25, 25, 25))).skewed


def test_straight_page_in_a_larger_dark_frame_is_not_skewed() -> None:
    # B1-S37: a small sheet scanned in a letter-size frame shows backing on
    # two sides, but its edges run straight.
    frame = Image.new("RGB", (1000, 1250), (25, 25, 25))
    frame.paste(written(), (0, 120))
    assert not skew(frame).skewed


def test_tilted_writing_with_no_backing_showing_is_skewed() -> None:
    s = skew(tilted(written(), 7, backing="white"))
    assert s.source == "text"
    assert s.skewed


def test_writing_drifting_a_few_degrees_is_not_skewed() -> None:
    # His lines run uphill by up to 3.5° on straight scans.
    assert not skew(tilted(written(), 3, backing="white")).skewed


def test_a_sideways_page_is_not_skewed() -> None:
    # Pages are often fed sideways; transcription straightens them.
    assert not skew(written().rotate(90, expand=True)).skewed


def test_a_black_print_area_touching_the_edge_is_not_skewed() -> None:
    # The Inquirer ads in B1 have solid black panels running off the page.
    img = written()
    ImageDraw.Draw(img).rectangle((0, 300, 200, 700), fill="black")
    assert not skew(img).skewed


# Bundle check


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    f = tmp_path / "scans" / "B1"
    for sheet in (1, 2, 3):
        save(written(seed=sheet), f / f"B1-S{sheet}-P1.jpg")
        save(written(seed=sheet + 10), f / f"B1-S{sheet}-P2.jpg")
    return f


def test_good_bundle_has_no_flags(folder: Path) -> None:
    flags = check_masters(folder, 3, [])
    assert flags == []
    assert report("B1", flags) == "B1: no blank, skewed or missing pages."


def test_blank_front_is_flagged(folder: Path) -> None:
    save(Image.new("RGB", (850, 1100), "white"), folder / "B1-S2-P1.jpg")
    assert kinds(check_masters(folder, 3, [])) == {"B1-S2-P1": "blank"}


def test_blank_backs_are_not_flagged(folder: Path) -> None:
    # Ingest drops clearly blank backs; faint ones stay on purpose for screening.
    save(Image.new("RGB", (850, 1100), "white"), folder / "B1-S2-P2.jpg")
    assert check_masters(folder, 3, []) == []


def test_skewed_page_is_flagged(folder: Path) -> None:
    save(tilted(written(), 3, backing=(25, 25, 25)), folder / "B1-S3-P2.jpg")
    flags = check_masters(folder, 3, [])
    assert kinds(flags) == {"B1-S3-P2": "skewed"}
    assert "3.0°" in flags[0].reason


def test_sheet_with_no_front_is_missing(folder: Path) -> None:
    (folder / "B1-S2-P1.jpg").unlink()
    (folder / "B1-S2-P2.jpg").unlink()
    flags = check_masters(folder, 3, [])
    assert kinds(flags) == {"B1-S2": "missing"}
    assert "no front" in flags[0].reason


def test_last_sheets_missing_are_found_from_the_sheet_count(folder: Path) -> None:
    assert kinds(check_masters(folder, 4, [])) == {"B1-S4": "missing"}


def test_open_photo_pile_slot_is_missing(folder: Path) -> None:
    flags = check_masters(folder, 4, [4])
    assert kinds(flags) == {"B1-S4": "missing"}
    assert "ingest --photos B1" in flags[0].reason


def test_damaged_image_is_missing(folder: Path) -> None:
    data = (folder / "B1-S1-P2.jpg").read_bytes()
    (folder / "B1-S1-P2.jpg").write_bytes(data[:200])
    assert kinds(check_masters(folder, 3, [])) == {"B1-S1-P2": "missing"}


def test_side_cut_off_by_a_jam_is_missing(folder: Path) -> None:
    save(written().crop((0, 0, 850, 700)), folder / "B1-S2-P2.jpg")
    flags = check_masters(folder, 3, [])
    assert kinds(flags) == {"B1-S2-P2": "missing"}
    assert "cut off" in flags[0].reason


def test_photos_of_different_sizes_are_not_cut_off(folder: Path) -> None:
    # Photo-pile photos are framed by hand, so their sizes don't line up.
    save(written(), folder / "B1-S2-P1.jpg", scan=False)
    save(written().crop((0, 0, 850, 700)), folder / "B1-S2-P2.jpg", scan=False)
    assert check_masters(folder, 3, []) == []


def test_report_groups_flags_and_names_the_sheets_to_rescan(folder: Path) -> None:
    save(Image.new("RGB", (850, 1100), "white"), folder / "B1-S1-P1.jpg")
    save(tilted(written(), 3, backing=(25, 25, 25)), folder / "B1-S3-P2.jpg")
    text = report("B1", check_masters(folder, 4, [4]))
    assert text.splitlines()[0] == "B1: 3 pages to look at."
    assert "Blank:\n  B1-S1-P1: front is blank" in text
    assert "Skewed:\n  B1-S3-P2: tilted 3.0°" in text
    assert "Missing:\n  B1-S4: waiting for photo-pile photos" in text
    assert "`archive rescan B1-S1 B1-S3`" in text


# Command


def register(paths: Paths, sheets: int = 3) -> None:
    bundles.save(paths.bundles_file, {"B1": {"label": None, "sheets": sheets, "pages": 2 * sheets}})


def test_check_command_reports_and_fails_on_flags(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(Paths, "from_env", classmethod(lambda cls: paths))
    folder = paths.scans / "B1"
    for sheet in (1, 2):
        save(written(seed=sheet), folder / f"B1-S{sheet}-P1.jpg")
        save(written(seed=sheet + 10), folder / f"B1-S{sheet}-P2.jpg")
    register(paths, sheets=2)
    assert main(["check", "B1"]) == 0
    assert "no blank, skewed or missing pages" in capsys.readouterr().out

    register(paths, sheets=3)
    assert main(["check", "B1"]) == 1
    assert "B1-S3: no front image" in capsys.readouterr().out


def test_check_command_needs_a_known_bundle(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(Paths, "from_env", classmethod(lambda cls: paths))
    assert main(["check", "B9"]) == 1
    assert "no bundle B9" in capsys.readouterr().err
