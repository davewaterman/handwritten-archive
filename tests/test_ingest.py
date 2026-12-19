from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from pipeline import bundles
from pipeline.config import Paths
from pipeline.ingest import IngestError, ingest
from tests.conftest import make_capture

from pipeline.cli import main

T0 = dt.datetime(2026, 12, 6, 10, 0, 0)
TODAY = dt.date(2026, 12, 6)


def at(seconds: int) -> dt.datetime:
    return T0 + dt.timedelta(seconds=seconds)


def files(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def fill_inbox(paths: Paths, scanner_pages: int, start: int = 0) -> None:
    """Scanner pages with file names that don't match capture order."""
    for i in range(scanner_pages):
        # Names count down while capture times count up.
        make_capture(
            paths.inbox / f"scan_{scanner_pages - i:04d}.jpg", at(start + 10 + i)
        )


def test_duplex_pairs_become_front_and_back_in_capture_order(paths: Paths) -> None:
    fill_inbox(paths, scanner_pages=4)
    report = ingest(paths, today=TODAY)

    assert report.created == "B1"
    folder = paths.scans / "B1"
    assert files(folder) == [
        "B1-S1-P1.jpg", "B1-S1-P2.jpg", "B1-S2-P1.jpg", "B1-S2-P2.jpg",
        "original-names.tsv",
    ]
    # First capture (scan_0004) is the front of sheet 1, the next its back.
    names = dict(
        line.split("\t") for line in (folder / "original-names.tsv").read_text().splitlines()
    )
    assert names["B1-S1-P1.jpg"] == "scan_0004.jpg"
    assert names["B1-S1-P2.jpg"] == "scan_0003.jpg"
    assert names["B1-S2-P1.jpg"] == "scan_0002.jpg"
    assert names["B1-S2-P2.jpg"] == "scan_0001.jpg"
    assert list(paths.inbox.iterdir()) == []


def test_no_photo_is_taken_as_a_label(paths: Paths) -> None:
    # Bundles have no labels: the first photo is the photo pile's first front.
    scan_sheets(paths, ["sheet", "placeholder"])
    make_capture(paths.inbox / "IMG_1.jpg", at(0), source="photo")
    with pytest.raises(IngestError, match="odd number"):
        ingest(paths, today=TODAY)


def test_numbering_starts_at_1_and_is_not_zero_padded(paths: Paths) -> None:
    fill_inbox(paths, scanner_pages=24)  # 12 sheets
    ingest(paths, today=TODAY)
    names = files(paths.scans / "B1")
    assert "B1-S1-P1.jpg" in names
    assert "B1-S10-P2.jpg" in names
    assert "B1-S12-P2.jpg" in names
    assert not any("S0" in n for n in names)
    entry = bundles.load(paths.bundles_file)["B1"]
    assert entry["sheets"] == 12
    assert entry["pages"] == 24


def test_bundle_numbers_are_not_zero_padded(paths: Paths) -> None:
    for n in range(1, 10):
        (paths.scans / f"B{n}").mkdir()
    fill_inbox(paths, scanner_pages=2)
    report = ingest(paths, today=TODAY)
    assert report.created == "B10"
    assert (paths.scans / "B10" / "B10-S1-P1.jpg").exists()


def test_samples_dont_take_real_bundle_numbers(paths: Paths) -> None:
    sample = paths.scans / "X1"
    make_capture(sample / "X1-S1-P1.jpg", at(0), source="photo")
    fill_inbox(paths, scanner_pages=2)
    report = ingest(paths, today=TODAY)
    assert report.adopted == ["X1"]
    assert report.created == "B1"


def test_next_bundle_gets_the_next_number(paths: Paths) -> None:
    fill_inbox(paths, scanner_pages=2)
    ingest(paths, today=TODAY)
    fill_inbox(paths, scanner_pages=2, start=1000)
    report = ingest(paths, today=TODAY)
    assert report.created == "B2"
    assert set(bundles.load(paths.bundles_file)) == {"B1", "B2"}


def test_rerun_never_renumbers(paths: Paths) -> None:
    fill_inbox(paths, scanner_pages=4)
    ingest(paths, today=TODAY)
    before = files(paths.scans / "B1")
    recorded = paths.bundles_file.read_text()

    report = ingest(paths, today=dt.date(2027, 1, 1))

    assert report.created is None and report.adopted == []
    assert files(paths.scans / "B1") == before
    assert paths.bundles_file.read_text() == recorded


def test_existing_sample_bundle_is_recorded_as_is(paths: Paths) -> None:
    sample = paths.scans / "X1"
    for s in range(1, 32):
        make_capture(sample / f"X1-S{s}-P1.jpg", at(s), source="photo")
    (sample / "README.md").write_text("samples")
    (sample / "original-names.tsv").write_text("X1-S1-P1.jpg\t817937846.jpg\n")
    before = files(sample)

    report = ingest(paths, today=TODAY)

    assert report.adopted == ["X1"]
    assert report.created is None
    assert files(sample) == before
    entry = bundles.load(paths.bundles_file)["X1"]
    assert entry == {
        "label": None,
        "sheets": 31,
        "pages": 31,
        "ingested": "2026-12-06",
        "notes": None,
        "sample": True,
    }
    # And again: nothing changes.
    recorded = paths.bundles_file.read_text()
    assert ingest(paths, today=dt.date(2027, 1, 1)).adopted == []
    assert paths.bundles_file.read_text() == recorded
    assert files(sample) == before


def test_hand_edits_to_the_bundles_list_survive(paths: Paths) -> None:
    fill_inbox(paths, scanner_pages=2)
    ingest(paths, today=TODAY)
    data = bundles.load(paths.bundles_file)
    data["B1"]["label"] = "Letters 2006"
    bundles.save(paths.bundles_file, data)

    fill_inbox(paths, scanner_pages=2, start=1000)
    ingest(paths, today=TODAY)
    assert bundles.load(paths.bundles_file)["B1"]["label"] == "Letters 2006"


def test_odd_number_of_scanner_pages_is_refused(paths: Paths) -> None:
    fill_inbox(paths, scanner_pages=3)
    with pytest.raises(IngestError, match="odd"):
        ingest(paths, today=TODAY)
    assert len(list(paths.inbox.iterdir())) == 3
    assert not (paths.scans / "B1").exists()
    assert not paths.bundles_file.exists()


def test_empty_inbox_does_nothing(paths: Paths) -> None:
    report = ingest(paths, today=TODAY)
    assert report.created is None and report.adopted == []
    assert not paths.bundles_file.exists()


# --- Real ScanSnap Home file names ----------------------------------------


def scansnap_batch(paths: Paths, started: dt.datetime, pages: int) -> list[str]:
    """One feeder batch as ScanSnap Home names it: every page carries the
    batch's start time, the first bare and the rest `_001`, `_002`…
    The mtimes are scrambled, as after a copy, so only the names give the order."""
    stamp = started.strftime("%Y-%m-%d-%H-%M-%S")
    names = [f"{stamp}.jpg"] + [f"{stamp}_{i:03d}.jpg" for i in range(1, pages)]
    for i, name in enumerate(names):
        make_capture(paths.inbox / name, at(1000 - i))
    return names


def test_scansnap_names_give_the_order_across_batches(paths: Paths) -> None:
    first = scansnap_batch(paths, at(60), pages=12)  # bare name, then _001 … _011
    second = scansnap_batch(paths, at(300), pages=4)
    report = ingest(paths, today=TODAY)

    assert report.sheets == 8
    names = tsv(paths.scans / "B1")
    in_order = first + second
    for n in range(8):
        assert names[f"B1-S{n + 1}-P1.jpg"] == in_order[2 * n]
        assert names[f"B1-S{n + 1}-P2.jpg"] == in_order[2 * n + 1]


def test_scansnap_pages_are_recognised_without_exif(paths: Paths) -> None:
    scansnap_batch(paths, at(60), pages=2)
    report = ingest(paths, today=TODAY)
    assert report.created == "B1" and report.sheets == 1


# --- Placeholder cards and the photo pile ---------------------------------


def scan_sheets(paths: Paths, kinds: list[str], start: int = 10) -> None:
    """Scanner pairs in capture order. Each kind is "sheet" (written both sides),
    "blank-back", "placeholder", or "placeholder-flipped" (card fed upside down)."""
    t = start
    for n, kind in enumerate(kinds):
        front, back = {
            "sheet": ("writing", "writing"),
            "blank-back": ("writing", "blank"),
            "placeholder": ("placeholder", "blank"),
            "placeholder-flipped": ("blank", "placeholder"),
        }[kind]
        make_capture(paths.inbox / f"scan_{n}a.jpg", at(t), content=front)
        make_capture(paths.inbox / f"scan_{n}b.jpg", at(t + 1), content=back)
        t += 2


def photograph(paths: Paths, sheets: int, start: int = 500, blank_backs: bool = False) -> None:
    """Photo-pile photos, front then back for each sheet."""
    for n in range(sheets):
        make_capture(paths.inbox / f"IMG_{start + 2 * n}.jpg", at(start + 2 * n), source="photo")
        make_capture(
            paths.inbox / f"IMG_{start + 2 * n + 1}.jpg", at(start + 2 * n + 1), source="photo",
            content="blank" if blank_backs else "writing",
        )


def tsv(folder: Path) -> dict[str, str]:
    return dict(line.split("\t") for line in (folder / "original-names.tsv").read_text().splitlines())


def test_placeholder_card_reserves_its_sheet_number(paths: Paths) -> None:
    scan_sheets(paths, ["sheet", "placeholder", "sheet", "placeholder-flipped", "sheet"])
    report = ingest(paths, today=TODAY)

    folder = paths.scans / "B1"
    assert report.placeholders == [2, 4]
    assert report.still_open == [2, 4]
    pages = [n for n in files(folder) if n.startswith("B1-S")]
    assert pages == [
        "B1-S1-P1.jpg", "B1-S1-P2.jpg", "B1-S3-P1.jpg", "B1-S3-P2.jpg",
        "B1-S5-P1.jpg", "B1-S5-P2.jpg",
    ]
    # The card scans are kept aside, not given page IDs.
    assert files(folder / "dropped") == [
        "B1-S2-placeholder-1.jpg", "B1-S2-placeholder-2.jpg",
        "B1-S4-placeholder-1.jpg", "B1-S4-placeholder-2.jpg",
    ]
    entry = bundles.load(paths.bundles_file)["B1"]
    assert entry["sheets"] == 5  # reserved sheets count: they are in the box
    assert entry["pages"] == 6
    assert entry["placeholders"] == [2, 4]
    assert list(paths.inbox.iterdir()) == []


def test_photo_pile_with_the_bundle_fills_slots_front_then_back(paths: Paths) -> None:
    scan_sheets(paths, ["sheet", "placeholder", "sheet", "placeholder"])
    photograph(paths, sheets=2)
    report = ingest(paths, today=TODAY)

    folder = paths.scans / "B1"
    assert report.filled == [2, 4] and report.still_open == []
    names = tsv(folder)
    assert names["B1-S2-P1.jpg"] == "IMG_500.jpg"
    assert names["B1-S2-P2.jpg"] == "IMG_501.jpg"
    assert names["B1-S4-P1.jpg"] == "IMG_502.jpg"
    assert names["B1-S4-P2.jpg"] == "IMG_503.jpg"
    assert bundles.load(paths.bundles_file)["B1"]["pages"] == 8


def test_late_photos_fill_open_slots(paths: Paths) -> None:
    scan_sheets(paths, ["sheet", "placeholder", "placeholder", "sheet"])
    photograph(paths, sheets=1)  # only the first pile sheet so far
    first = ingest(paths, today=TODAY)
    assert first.filled == [2] and first.still_open == [3]
    before = {n: (paths.scans / "B1" / n).read_bytes() for n in files(paths.scans / "B1") if n.endswith(".jpg")}

    photograph(paths, sheets=1, start=900)
    report = ingest(paths, today=TODAY, photos_for="B1")

    folder = paths.scans / "B1"
    assert report.created is None and report.bundle == "B1"
    assert report.filled == [3] and report.still_open == []
    assert tsv(folder)["B1-S3-P1.jpg"] == "IMG_900.jpg"
    assert tsv(folder)["B1-S3-P2.jpg"] == "IMG_901.jpg"
    # Nothing already named changed.
    for n, data in before.items():
        assert (folder / n).read_bytes() == data
    entry = bundles.load(paths.bundles_file)["B1"]
    assert entry["sheets"] == 4 and entry["pages"] == 8
    assert "B2" not in bundles.load(paths.bundles_file)


def test_late_photos_for_the_wrong_count_are_refused(paths: Paths) -> None:
    scan_sheets(paths, ["sheet", "placeholder"])
    ingest(paths, today=TODAY)
    photograph(paths, sheets=2)
    with pytest.raises(IngestError, match="only 1 placeholder slot open"):
        ingest(paths, today=TODAY, photos_for="B1")
    assert len(list(paths.inbox.iterdir())) == 4


def test_late_photos_needs_only_photos(paths: Paths) -> None:
    scan_sheets(paths, ["sheet", "placeholder"])
    ingest(paths, today=TODAY)
    photograph(paths, sheets=1)
    scan_sheets(paths, ["sheet"], start=2000)
    with pytest.raises(IngestError, match="scanner pages"):
        ingest(paths, today=TODAY, photos_for="B1")
    assert len(list(paths.inbox.iterdir())) == 4


def test_photos_alone_point_to_late_photos(paths: Paths) -> None:
    photograph(paths, sheets=1)
    with pytest.raises(IngestError, match="--photos"):
        ingest(paths, today=TODAY)


def test_odd_number_of_photo_pile_photos_is_refused(paths: Paths) -> None:
    scan_sheets(paths, ["sheet", "placeholder"])
    make_capture(paths.inbox / "IMG_500.jpg", at(500), source="photo")
    with pytest.raises(IngestError, match="odd number"):
        ingest(paths, today=TODAY)
    assert not (paths.scans / "B1").exists()
    assert len(list(paths.inbox.iterdir())) == 5


def test_photo_pile_without_placeholder_cards_is_refused(paths: Paths) -> None:
    scan_sheets(paths, ["sheet"])
    photograph(paths, sheets=1)
    with pytest.raises(IngestError, match="no placeholder slots"):
        ingest(paths, today=TODAY)
    assert not (paths.scans / "B1").exists()
    assert len(list(paths.inbox.iterdir())) == 4


# --- Blank backs ------------------------------------------------------------


def test_blank_backs_are_dropped_without_changing_other_ids(paths: Paths) -> None:
    scan_sheets(paths, ["sheet", "blank-back", "sheet"])
    report = ingest(paths, today=TODAY)

    folder = paths.scans / "B1"
    assert report.blank_backs == ["B1-S2-P2"]
    pages = [n for n in files(folder) if n.startswith("B1-S")]
    assert pages == [
        "B1-S1-P1.jpg", "B1-S1-P2.jpg", "B1-S2-P1.jpg", "B1-S3-P1.jpg", "B1-S3-P2.jpg",
    ]
    assert files(folder / "dropped") == ["B1-S2-P2.blank.jpg"]
    assert tsv(folder)["dropped/B1-S2-P2.blank.jpg"] == "scan_1b.jpg"
    entry = bundles.load(paths.bundles_file)["B1"]
    assert entry["sheets"] == 3 and entry["pages"] == 5


def test_blank_backs_of_photo_pile_sheets_are_dropped(paths: Paths) -> None:
    scan_sheets(paths, ["sheet", "placeholder"])
    photograph(paths, sheets=1, blank_backs=True)
    report = ingest(paths, today=TODAY)
    assert report.blank_backs == ["B1-S2-P2"]
    assert (paths.scans / "B1" / "B1-S2-P1.jpg").exists()
    assert not (paths.scans / "B1" / "B1-S2-P2.jpg").exists()


def test_cli_ingest_and_late_photos(paths: Paths, monkeypatch, capsys) -> None:
    monkeypatch.setattr(Paths, "from_env", classmethod(lambda cls: paths))
    scan_sheets(paths, ["blank-back", "placeholder"])
    assert main(["ingest"]) == 0
    out = capsys.readouterr().out
    assert "Placeholder cards reserved sheets S2." in out
    assert "archive ingest --photos B1" in out
    assert "Dropped 1 blank backs" in out

    photograph(paths, sheets=1)
    assert main(["ingest", "--photos", "B1"]) == 0
    assert "Filled from the photo pile: sheets S2." in capsys.readouterr().out
