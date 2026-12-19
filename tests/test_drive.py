from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
import yaml
from PIL import Image
from pypdf import PdfReader

from pipeline import cli, drive
from pipeline.config import Paths
from pipeline.drive import DriveError, build, folder_name


def page_md(pid: str, text: str, author: str = "subject", rotation: int = 0, **extra) -> str:
    fm = {"id": pid, "bundle": pid.split("-")[0], "page_number": None, "date_estimate": None,
          "author": author, "kind": "writing", "incidental": False, "tags": [],
          "uncertain_words": 0, "model": "fake-1", "reviewed": False, "rotation": rotation, **extra}
    return f"---\n{yaml.safe_dump(fm, sort_keys=False)}---\n{text}\n"


def add_page(paths: Paths, pid: str, text: str, size=(300, 400), **fm) -> None:
    bundle = pid.split("-")[0]
    master = paths.scans / bundle / f"{pid}.jpg"
    master.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, "white").save(master)
    md = paths.transcriptions / bundle / f"{pid}.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text(page_md(pid, text, **fm))


def set_bundles(paths: Paths, bundles: dict) -> None:
    paths.bundles_file.parent.mkdir(parents=True, exist_ok=True)
    paths.bundles_file.write_text(yaml.safe_dump(bundles))


@pytest.fixture
def archive(paths: Paths) -> Paths:
    set_bundles(paths, {
        "B1": {"label": "Letters to Tom", "sheets": 1},
        "B2": {"label": None, "sheets": 1},
        "X1": {"label": None, "sheets": 1, "sample": True},
    })
    add_page(paths, "B1-S1-P1", "Dear Tom, the tomatoes came in early")
    add_page(paths, "B1-S1-P2", "the back of the letter", rotation=90)
    add_page(paths, "B2-S1-P1",
             "Got this today:\n[other: Jane Smith, email of 3 Jun 2009]\nSee you Sunday\n[/other]\n"
             "Must answer her.", author="mixed")
    add_page(paths, "X1-S1-P1", "a sample page")
    return paths


def pdf_text(out: Path) -> str:
    return "\n".join(p.extract_text() for p in PdfReader(out / "Walter - All Writings.pdf").pages)


def files(out: Path) -> set[str]:
    return {str(f.relative_to(out)) for f in out.rglob("*") if f.is_file()}


def test_lays_out_the_plans_drive_copy(archive: Paths, tmp_path: Path) -> None:
    out = tmp_path / "Walter's Writings"
    report = build(archive, out)
    assert files(out) == {
        "B1 - Letters to Tom/B1-S1-P1.jpg", "B1 - Letters to Tom/B1-S1-P1.md",
        "B1 - Letters to Tom/B1-S1-P2.jpg", "B1 - Letters to Tom/B1-S1-P2.md",
        "B2/B2-S1-P1.jpg", "B2/B2-S1-P1.md",
        "Walter - All Writings.pdf",
    }  # samples are left out unless named
    assert report.bundles == ["B1", "B2"] and report.pages == 3
    src = archive.transcriptions / "B2" / "B2-S1-P1.md"
    assert (out / "B2" / "B2-S1-P1.md").read_text() == src.read_text()  # markers kept


def test_web_copies_are_upright_and_reduced(archive: Paths, tmp_path: Path) -> None:
    add_page(archive, "B2-S1-P2", "big page", size=(3000, 5000))
    build(archive, tmp_path / "out")
    with Image.open(tmp_path / "out" / "B1 - Letters to Tom" / "B1-S1-P2.jpg") as img:
        assert img.size == (400, 300)  # turned 90° as its rotation says
    with Image.open(tmp_path / "out" / "B2" / "B2-S1-P2.jpg") as img:
        assert max(img.size) == drive.WEB_LONG_EDGE


def test_pdf_is_searchable_and_marks_other_peoples_words(archive: Paths, tmp_path: Path) -> None:
    build(archive, tmp_path / "out")
    text = pdf_text(tmp_path / "out")
    assert "B1-S1-P1" in text and "tomatoes came in early" in text
    assert "Not Walter's words: Jane Smith, email of 3 Jun 2009" in text
    assert "See you Sunday" in text and "Must answer her." in text
    assert "[other:" not in text and "[/other]" not in text
    assert "a sample page" not in text
    outline = [o.title for o in PdfReader(tmp_path / "out" / "Walter - All Writings.pdf").outline if not isinstance(o, list)]
    assert outline == ["B1 - Letters to Tom", "B2"]


def test_withheld_pages_are_left_out_entirely(archive: Paths, tmp_path: Path) -> None:
    out = tmp_path / "out"
    build(archive, out)
    md = archive.transcriptions / "B1" / "B1-S1-P1.md"
    md.write_text(page_md("B1-S1-P1", "account number 1234", withheld=True))
    report = build(archive, out)
    assert report.withheld == ["B1-S1-P1"]
    assert not any("B1-S1-P1" in f for f in files(out))
    assert "account number" not in pdf_text(out) and "B1-S1-P1" not in pdf_text(out)
    assert (archive.scans / "B1" / "B1-S1-P1.jpg").exists()  # master stays


def test_running_again_changes_only_what_changed(archive: Paths, tmp_path: Path) -> None:
    out = tmp_path / "out"
    build(archive, out)
    pdf_before = (out / "Walter - All Writings.pdf").read_bytes()
    again = build(archive, out)
    assert (again.images_written, again.texts_written, again.removed, again.pdf_written) == (
        [], [], [], False)
    assert (out / "Walter - All Writings.pdf").read_bytes() == pdf_before

    md = archive.transcriptions / "B1" / "B1-S1-P1.md"
    md.write_text(page_md("B1-S1-P1", "Dear Tom, the tomatoes came in late", rotation=180))
    report = build(archive, out)
    assert report.texts_written == ["B1-S1-P1"]
    assert report.images_written == ["B1-S1-P1"]  # rotation changed
    assert report.pdf_written and "came in late" in pdf_text(out)

    # A rescan replaces the master: its web copy is redone.
    master = archive.scans / "B2" / "B2-S1-P1.jpg"
    later = (out / "B2" / "B2-S1-P1.jpg").stat().st_mtime + 10
    os.utime(master, (later, later))
    assert build(archive, out).images_written == ["B2-S1-P1"]


def test_label_change_renames_the_folder_and_leaves_other_files(archive: Paths, tmp_path: Path) -> None:
    out = tmp_path / "out"
    build(archive, out)
    (out / "B1 - Letters to Tom" / "notes from Aunt Bea.txt").write_text("hi")
    (out / "Family photos").mkdir()
    set_bundles(archive, {"B1": {"label": "Letters: Tom / Bea"}, "B2": {"label": None}})
    report = build(archive, out)
    assert report.renamed == [("B1 - Letters to Tom", "B1 - Letters Tom Bea")]
    assert report.images_written == []
    assert (out / "B1 - Letters Tom Bea" / "notes from Aunt Bea.txt").exists()
    assert (out / "Family photos").is_dir()


def test_named_bundles_make_a_copy_of_just_those(archive: Paths, tmp_path: Path) -> None:
    out = tmp_path / "out"
    build(archive, out)
    report = build(archive, out, ["X1"])
    assert files(out) == {"X1/X1-S1-P1.jpg", "X1/X1-S1-P1.md", "Walter - All Writings.pdf"}
    assert len(report.removed) == 6
    with pytest.raises(DriveError, match="B9"):
        build(archive, out, ["B9"])


def test_pages_without_a_transcription_are_reported(archive: Paths, tmp_path: Path) -> None:
    Image.new("RGB", (30, 40)).save(archive.scans / "B2" / "B2-S1-P2.jpg")
    report = build(archive, tmp_path / "out")
    assert report.untranscribed == ["B2-S1-P2"]
    assert not (tmp_path / "out" / "B2" / "B2-S1-P2.jpg").exists()


def test_folder_names_are_safe() -> None:
    assert folder_name("B3", None) == "B3"
    assert folder_name("B3", "Taxes 2009: receipts?") == "B3 - Taxes 2009 receipts"
    assert folder_name("B3", " / ") == "B3"


def test_cli_needs_a_folder_and_stops_over_the_size_limit(
    archive: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(cli.Paths, "from_env", classmethod(lambda cls: archive))
    monkeypatch.delenv("ARCHIVE_DRIVE_DIR", raising=False)
    monkeypatch.setattr(cli, "load_dotenv", lambda *a, **k: None)
    assert cli.main(["drive"]) == 1
    assert "--to" in capsys.readouterr().err

    assert cli.main(["drive", "--to", str(tmp_path / "out")]) == 0
    assert "3 pages" in capsys.readouterr().out

    monkeypatch.setattr(drive, "SIZE_LIMIT", 1000)
    assert cli.main(["drive", "--to", str(tmp_path / "out")]) == 1
    assert "over the" in capsys.readouterr().err
