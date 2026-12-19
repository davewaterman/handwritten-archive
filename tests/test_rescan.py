from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from PIL import Image

from pipeline import bundles
from pipeline.cli import main
from pipeline.config import Paths
from pipeline.ingest import IngestError, ingest, rescan
from tests.conftest import make_capture

T0 = dt.datetime(2026, 12, 6, 10, 0, 0)
TODAY = dt.date(2026, 12, 6)
LATER = dt.date(2026, 12, 14)
NEW = "#ffff00"  # rescans are on yellow paper here, so they can be told apart


def at(seconds: int) -> dt.datetime:
    return T0 + dt.timedelta(seconds=seconds)


def ingested(paths: Paths, backs: list[str] | None = None, placeholder_at: int | None = None) -> Path:
    """B1 with three sheets; `backs` is "writing" or "blank" per sheet."""
    backs = backs or ["writing"] * 3
    for n, back in enumerate(backs):
        front = "placeholder" if n + 1 == placeholder_at else "writing"
        make_capture(paths.inbox / f"scan_{n}a.jpg", at(10 + 2 * n), content=front)
        make_capture(paths.inbox / f"scan_{n}b.jpg", at(11 + 2 * n), content=back)
    ingest(paths, today=TODAY)
    return paths.scans / "B1"


def rescanned(paths: Paths, backs: list[str], source: str = "scanner") -> None:
    """New captures in the inbox, front then back for each sheet."""
    for n, back in enumerate(backs):
        make_capture(paths.inbox / f"new_{n}a.jpg", at(900 + 2 * n), source=source, color=NEW)
        make_capture(paths.inbox / f"new_{n}b.jpg", at(901 + 2 * n), source=source,
                     color=NEW, content=back)


def is_new(path: Path) -> bool:
    with Image.open(path) as img:
        r, g, b = img.convert("RGB").getpixel((2, 2))
    return b < 100 and r > 200


def tsv(folder: Path) -> dict[str, str]:
    return dict(line.split("\t") for line in (folder / "original-names.tsv").read_text().splitlines())


def test_rescan_replaces_the_image_under_the_same_page_id(paths: Paths) -> None:
    folder = ingested(paths)
    rescanned(paths, ["writing"])
    report = rescan(paths, ["B1-S2"], today=LATER)

    assert report.replaced == ["B1-S2-P1", "B1-S2-P2"]
    assert is_new(folder / "B1-S2-P1.jpg") and is_new(folder / "B1-S2-P2.jpg")
    assert not is_new(folder / "B1-S1-P1.jpg") and not is_new(folder / "B1-S3-P1.jpg")
    # The old masters are kept, dated, and every move is logged.
    assert sorted(p.name for p in (folder / "replaced").iterdir()) == [
        "B1-S2-P1.2026-12-14.jpg", "B1-S2-P2.2026-12-14.jpg",
    ]
    assert not any(is_new(p) for p in (folder / "replaced").iterdir())
    names = tsv(folder)
    assert names["replaced/B1-S2-P1.2026-12-14.jpg"] == "B1-S2-P1.jpg"
    assert names["B1-S2-P1.jpg"] == "new_0a.jpg"
    assert list(paths.inbox.iterdir()) == []
    assert bundles.load(paths.bundles_file)["B1"]["pages"] == 6


def test_several_sheets_are_matched_in_the_order_named(paths: Paths) -> None:
    folder = ingested(paths)
    rescanned(paths, ["writing", "writing"])
    rescan(paths, ["B1-S3", "B1-S1"], today=LATER)
    names = tsv(folder)
    assert names["B1-S3-P1.jpg"] == "new_0a.jpg"
    assert names["B1-S1-P1.jpg"] == "new_1a.jpg"
    assert not is_new(folder / "B1-S2-P1.jpg")


def test_a_page_id_names_its_sheet(paths: Paths) -> None:
    folder = ingested(paths)
    rescanned(paths, ["writing"])
    rescan(paths, ["B1-S2-P2"], today=LATER)
    assert is_new(folder / "B1-S2-P1.jpg") and is_new(folder / "B1-S2-P2.jpg")


def test_rescanning_twice_keeps_both_old_masters(paths: Paths) -> None:
    folder = ingested(paths)
    for _ in range(2):
        rescanned(paths, ["writing"])
        rescan(paths, ["B1-S2"], today=LATER)
    assert sorted(p.name for p in (folder / "replaced").iterdir()) == [
        "B1-S2-P1.2026-12-14.2.jpg", "B1-S2-P1.2026-12-14.jpg",
        "B1-S2-P2.2026-12-14.2.jpg", "B1-S2-P2.2026-12-14.jpg",
    ]


def test_a_back_now_blank_is_dropped(paths: Paths) -> None:
    folder = ingested(paths)
    rescanned(paths, ["blank"])
    report = rescan(paths, ["B1-S2"], today=LATER)
    assert report.replaced == ["B1-S2-P1"]
    assert report.removed == ["B1-S2-P2"]
    assert not (folder / "B1-S2-P2.jpg").exists()
    assert (folder / "replaced" / "B1-S2-P2.2026-12-14.jpg").exists()
    assert (folder / "dropped" / "B1-S2-P2.blank.2026-12-14.jpg").exists()
    assert bundles.load(paths.bundles_file)["B1"]["pages"] == 5


def test_a_back_dropped_as_blank_returns_when_the_rescan_has_marks(paths: Paths) -> None:
    folder = ingested(paths, backs=["writing", "blank", "writing"])
    assert not (folder / "B1-S2-P2.jpg").exists()
    rescanned(paths, ["writing"])
    report = rescan(paths, ["B1-S2"], today=LATER)
    assert report.replaced == ["B1-S2-P1"]
    assert report.added == ["B1-S2-P2"]
    assert is_new(folder / "B1-S2-P2.jpg")
    assert bundles.load(paths.bundles_file)["B1"]["pages"] == 6


def test_photos_can_replace_a_sheet(paths: Paths) -> None:
    folder = ingested(paths)
    rescanned(paths, ["writing"], source="photo")
    rescan(paths, ["B1-S1"], today=LATER)
    assert is_new(folder / "B1-S1-P1.jpg")


def test_transcribed_pages_are_reported(paths: Paths) -> None:
    ingested(paths)
    md = paths.transcriptions / "B1" / "B1-S2-P1.md"
    md.parent.mkdir(parents=True)
    md.write_text("---\nid: B1-S2-P1\n---\nold text\n")
    rescanned(paths, ["writing"])
    report = rescan(paths, ["B1-S2"], today=LATER)
    assert report.transcribed == ["B1-S2-P1"]
    assert md.read_text().endswith("old text\n")  # never touched


@pytest.mark.parametrize("captures, why", [(1, "needs 2"), (3, "needs 2")])
def test_wrong_number_of_images_is_refused(paths: Paths, captures: int, why: str) -> None:
    folder = ingested(paths)
    for n in range(captures):
        make_capture(paths.inbox / f"new_{n}.jpg", at(900 + n), color=NEW)
    with pytest.raises(IngestError, match=why):
        rescan(paths, ["B1-S2"], today=LATER)
    assert not is_new(folder / "B1-S2-P1.jpg")
    assert len(list(paths.inbox.iterdir())) == captures


def test_scanner_and_photos_mixed_is_refused(paths: Paths) -> None:
    ingested(paths)
    make_capture(paths.inbox / "new_a.jpg", at(900), color=NEW)
    make_capture(paths.inbox / "IMG_1.jpg", at(901), source="photo", color=NEW)
    with pytest.raises(IngestError, match="together"):
        rescan(paths, ["B1-S2"], today=LATER)


def test_unknown_sheet_is_refused(paths: Paths) -> None:
    ingested(paths)
    rescanned(paths, ["writing"])
    with pytest.raises(IngestError, match="no sheet S9"):
        rescan(paths, ["B1-S9"], today=LATER)
    with pytest.raises(IngestError, match="no bundle B7"):
        rescan(paths, ["B7-S1"], today=LATER)
    with pytest.raises(IngestError, match="not a sheet"):
        rescan(paths, ["sheet two"], today=LATER)


def test_open_photo_pile_slot_points_to_ingest_photos(paths: Paths) -> None:
    ingested(paths, placeholder_at=2)
    rescanned(paths, ["writing"])
    with pytest.raises(IngestError, match="ingest --photos B1"):
        rescan(paths, ["B1-S2"], today=LATER)


def test_placeholder_card_in_the_rescan_is_refused(paths: Paths) -> None:
    ingested(paths)
    make_capture(paths.inbox / "new_a.jpg", at(900), content="placeholder")
    make_capture(paths.inbox / "new_b.jpg", at(901), content="blank")
    with pytest.raises(IngestError, match="placeholder card"):
        rescan(paths, ["B1-S2"], today=LATER)


def test_rescan_command_reports_and_runs_the_check(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(Paths, "from_env", classmethod(lambda cls: paths))
    ingested(paths)
    rescanned(paths, ["writing"])
    assert main(["rescan", "B1-S2"]) == 0
    out = capsys.readouterr().out
    assert "Replaced B1-S2-P1, B1-S2-P2" in out
    assert "B1: no blank, skewed or missing pages." in out


def test_ingest_runs_the_scan_check(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(Paths, "from_env", classmethod(lambda cls: paths))
    make_capture(paths.inbox / "scan_a.jpg", at(10), content="blank")
    make_capture(paths.inbox / "scan_b.jpg", at(11), content="blank")
    assert main(["ingest"]) == 0
    out = capsys.readouterr().out
    assert "Blank:\n  B1-S1-P1: front is blank (back is blank too)" in out
    assert "`archive rescan B1-S1`" in out
