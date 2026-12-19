"""The Drive copy: web copies, transcriptions, and one combined PDF.

`archive drive` writes the family's copy into a local folder that Google Drive
for desktop keeps in sync, laid out as in "Data layout":

    <folder>/B3 - <label>/B3-S17-P1.jpg   (web copy, upright)
    <folder>/B3 - <label>/B3-S17-P1.md    (the transcription file as it is)
    <folder>/<name> - All Writings.pdf   (every page's text, searchable)

The folder is mirrored, not appended to: running it again rewrites only what
changed, renames a bundle's folder when its label changes, and takes away
anything no longer wanted (a page newly withheld, a bundle left out). Only
files it would itself write are ever removed; anything else in the folder is
left alone.

A withheld page (`withheld: true` in its frontmatter) is left out entirely:
no web copy, no `.md`, nothing in the PDF. Its master stays with the scans.
"""

from __future__ import annotations

import datetime as dt
import io
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from fpdf import FPDF

from pipeline import bundles as bundles_file
from pipeline.config import Paths
from pipeline.ids import PageId, bundle_number, is_sample
from pipeline.images import fit, load, rotate_clockwise
from pipeline.person import Person
from pipeline.person import load as load_person
from pipeline.transcription import OTHER_RE, is_readable, split

WEB_LONG_EDGE = 2000  # enough to read his hand on a laptop; ~300 KB a page
WEB_QUALITY = 80
SIZE_LIMIT = 10 * 1024**3  # the plan's ceiling for the Drive copy

FOLDER_RE = re.compile(r"^(?P<bundle>[BX][1-9]\d*)(?: - .*)?$")
PAGE_FILE_RE = re.compile(r"^[BX][1-9]\d*-S[1-9]\d*-P[12]\.(?:jpg|md)$")
UNSAFE_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


class DriveError(Exception):
    pass


@dataclass
class DriveReport:
    bundles: list[str] = field(default_factory=list)
    images_written: list[str] = field(default_factory=list)
    texts_written: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)  # paths relative to the folder
    renamed: list[tuple[str, str]] = field(default_factory=list)
    withheld: list[str] = field(default_factory=list)
    untranscribed: list[str] = field(default_factory=list)  # master but no transcription
    no_master: list[str] = field(default_factory=list)  # transcription but no master
    pages: int = 0
    pdf_name: str = ""
    pdf_written: bool = False
    total_bytes: int = 0

    @property
    def too_big(self) -> bool:
        return self.total_bytes > SIZE_LIMIT


@dataclass
class _Page:
    id: str
    frontmatter: dict
    text: str


def display_name(details: dict) -> str | None:
    """What a bundle is called in the copy: its title, else its label."""
    return details.get("title") or details.get("label")


def folder_name(bundle: str, label: str | None) -> str:
    """`B3 - <label>`, or just `B3` with no label; safe as a file name anywhere."""
    if not label:
        return bundle
    safe = " ".join(UNSAFE_RE.sub(" ", str(label)).split())[:80].rstrip(" .")
    return f"{bundle} - {safe}" if safe else bundle


def build(paths: Paths, out: Path, bundles: list[str] | None = None) -> DriveReport:
    """Make `out` the Drive copy of `bundles` (default: every real bundle)."""
    known = bundles_file.load(paths.bundles_file)
    if bundles:
        unknown = [b for b in bundles if b not in known]
        if unknown:
            raise DriveError(f"no such bundles in {paths.bundles_file.name}: {', '.join(unknown)}")
        chosen = list(dict.fromkeys(bundles))
    else:
        chosen = [b for b in known if not is_sample(b)]
    chosen.sort(key=lambda b: (0 if b.startswith("B") else 1, bundle_number(b)))

    out.mkdir(parents=True, exist_ok=True)
    person = load_person(paths.person_file)
    report = DriveReport(bundles=chosen, pdf_name=f"{person.name} - All Writings.pdf")
    existing: dict[str, list[Path]] = {}
    for d in sorted(out.iterdir()):
        m = FOLDER_RE.match(d.name)
        if d.is_dir() and m:
            existing.setdefault(m["bundle"], []).append(d)

    # Bundles no longer wanted: take away their pages, and the folder if that empties it.
    for b, dirs in existing.items():
        if b not in chosen:
            for d in dirs:
                _clear(d, set(), out, report)

    sections: list[tuple[str, str | None, list[_Page]]] = []
    for b in chosen:
        label = display_name(known[b] or {})
        folder = out / folder_name(b, label)
        for old in existing.get(b, []):
            if old == folder:
                continue
            if folder.exists():
                _clear(old, set(), out, report)
            else:
                old.rename(folder)
                report.renamed.append((old.name, folder.name))
        folder.mkdir(exist_ok=True)
        sections.append((b, label, _bundle(paths, b, folder, out, report)))

    pdf = render_pdf(sections, person)
    pdf_path = out / report.pdf_name
    if not pdf_path.exists() or pdf_path.read_bytes() != pdf:
        _write(pdf_path, pdf)
        report.pdf_written = True

    report.total_bytes = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    return report


def _bundle(paths: Paths, bundle: str, folder: Path, out: Path, report: DriveReport) -> list[_Page]:
    tdir = paths.transcriptions / bundle
    sdir = paths.scans / bundle
    texts = {p.stem: p for p in tdir.glob("*.md") if PageId.try_parse(p.stem)} if tdir.exists() else {}
    masters = {p.stem: p for p in sdir.glob("*.jpg") if PageId.try_parse(p.stem)} if sdir.exists() else {}
    report.untranscribed += sorted(set(masters) - set(texts), key=PageId.parse)

    pages: list[_Page] = []
    wanted: set[str] = set()
    for pid in sorted(texts, key=PageId.parse):
        md = texts[pid].read_text()
        fm, body = split(md)
        if not is_readable(fm):
            report.withheld.append(pid)
            continue
        md_out = folder / f"{pid}.md"
        if pid in masters:
            jpg_out = folder / f"{pid}.jpg"
            if _image_stale(masters[pid], jpg_out, md_out, fm):
                _write(jpg_out, web_copy(masters[pid], int(fm.get("rotation") or 0)))
                report.images_written.append(pid)
            wanted.add(jpg_out.name)
        else:
            report.no_master.append(pid)
        if not md_out.exists() or md_out.read_text() != md:
            _write(md_out, md.encode())
            report.texts_written.append(pid)
        wanted.add(md_out.name)
        pages.append(_Page(pid, fm, body))
    report.pages += len(pages)
    _clear(folder, wanted, out, report)
    return pages


def _image_stale(master: Path, jpg: Path, old_md: Path, fm: dict) -> bool:
    """Redo the web copy if it's missing, the master was replaced, or the rotation changed."""
    if not jpg.exists() or master.stat().st_mtime > jpg.stat().st_mtime:
        return True
    if not old_md.exists():
        return True
    old_rotation, _ = split(old_md.read_text())
    return int(old_rotation.get("rotation") or 0) != int(fm.get("rotation") or 0)


def web_copy(master: Path, rotation: int) -> bytes:
    img = fit(rotate_clockwise(load(master), rotation), WEB_LONG_EDGE, max_pixels=10**9)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=WEB_QUALITY, optimize=True, progressive=True)
    return buf.getvalue()


def _clear(folder: Path, keep: set[str], out: Path, report: DriveReport) -> None:
    """Remove page files in `folder` not in `keep`; the folder too if that empties it."""
    for f in sorted(folder.iterdir()):
        if f.is_file() and PAGE_FILE_RE.match(f.name) and f.name not in keep:
            f.unlink()
            report.removed.append(str(f.relative_to(out)))
    if not keep and not any(folder.iterdir()):
        folder.rmdir()


def _write(path: Path, data: bytes) -> None:
    """Write whole or not at all, so Drive never uploads half a file."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


# --- The combined PDF ---------------------------------------------------------

# (regular, italic, bold) serif for the text, then a wide-coverage font for any
# character the serif lacks (arrows, accents in names). The pipeline runs on
# a Mac; the DejaVu paths are for Linux.
SERIF_CANDIDATES = [
    ("/System/Library/Fonts/Supplemental/Georgia.ttf",
     "/System/Library/Fonts/Supplemental/Georgia Italic.ttf",
     "/System/Library/Fonts/Supplemental/Georgia Bold.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"),
]
FALLBACK_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]
FIXED_DATE = dt.datetime(2026, 12, 25, tzinfo=dt.timezone.utc)  # same bytes for the same text
GREY = (110, 110, 110)

INTRO = (
    "Everything {name} wrote that was in the box, page by page, in the order it was "
    "found. Each page is named by its page ID: B3-S17-P2 is bundle 3, sheet 17, the back "
    "of the sheet. The picture of every page is in the bundle folders beside this file, "
    "under the same name, and is the thing to trust when the text below reads oddly: his "
    "handwriting is hard, and these transcriptions were made by a computer.\n\n"
    "Notes in square brackets are not his words. [word?] is a best guess, [illegible] "
    "could not be read, and [margin: ...] or [crossed out: ...] say where on the page "
    "something was. Passages written by someone else are set in grey italics under the "
    "name of whoever wrote them."
)


class _Pdf(FPDF):
    def footer(self) -> None:
        self.set_y(-12)
        self.set_font("Body", size=8)
        self.set_text_color(*GREY)
        self.cell(0, 6, str(self.page_no()), align="C")
        self.set_text_color(0, 0, 0)


def _fonts() -> tuple[tuple[str, str, str], str]:
    serif = next((c for c in SERIF_CANDIDATES if all(Path(p).exists() for p in c)), None)
    wide = next((p for p in FALLBACK_CANDIDATES if Path(p).exists()), None)
    if not serif or not wide:
        raise DriveError("no usable fonts found for the PDF (looked for Georgia and Arial Unicode)")
    return serif, wide


def render_pdf(sections: list[tuple[str, str | None, list[_Page]]], person: Person) -> bytes:
    (regular, italic, bold), wide = _fonts()
    pdf = _Pdf(format="Letter")
    pdf.set_creation_date(FIXED_DATE)
    pdf.set_title(f"{person.name} - All Writings")
    pdf.set_author(f"{person.name} {person.surname}")
    pdf.set_margins(22, 20, 22)
    pdf.set_auto_page_break(True, margin=20)
    pdf.add_font("Body", "", regular)
    pdf.add_font("Body", "I", italic)
    pdf.add_font("Body", "B", bold)
    pdf.add_font("Wide", "", wide)
    pdf.set_fallback_fonts(["Wide"], exact_match=False)

    pdf.add_page()
    pdf.set_y(70)
    pdf.set_font("Body", "B", 26)
    pdf.cell(0, 14, f"{person.name}'s Writings", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(10)
    pdf.set_font("Body", "", 11)
    pdf.multi_cell(0, 6, INTRO.format(name=person.name), align="L")

    for bundle, label, pages in sections:
        if not pages:
            continue
        title = f"{bundle} - {label}" if label else bundle
        pdf.add_page()
        pdf.start_section(title, level=0)
        pdf.set_font("Body", "B", 18)
        pdf.multi_cell(0, 10, title, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(4)
        for page in pages:
            _page(pdf, person.name, page)
    return bytes(pdf.output())


def _page(pdf: FPDF, name: str, page: _Page) -> None:
    if pdf.will_page_break(30):
        pdf.add_page()
    pdf.start_section(page.id, level=1)
    pdf.set_draw_color(*GREY)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
    pdf.ln(2)
    pdf.set_font("Body", "B", 12)
    pdf.cell(0, 7, page.id, new_x="LMARGIN", new_y="NEXT")

    fm = page.frontmatter
    details = []
    if fm.get("page_number"):
        details.append(f"his page {fm['page_number']}")
    if fm.get("date_estimate"):
        details.append(str(fm["date_estimate"]))
    if fm.get("author") == "other":
        details.append("written by someone else")
    if details:
        pdf.set_font("Body", "I", 9)
        pdf.set_text_color(*GREY)
        pdf.multi_cell(0, 5, " · ".join(details), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)
    pdf.ln(2)

    text = page.text.strip().replace("\t", "    ")
    if fm.get("author") == "other":
        _other(pdf, name, None, text)
    else:
        pos = 0
        for m in OTHER_RE.finditer(text):
            _plain(pdf, text[pos : m.start()])
            _other(pdf, name, m["who"].strip(), m["text"])
            pos = m.end()
        _plain(pdf, text[pos:])
    pdf.ln(6)


def _plain(pdf: FPDF, text: str) -> None:
    text = text.strip("\n")
    if not text.strip():
        return
    pdf.set_font("Body", "", 11)
    pdf.multi_cell(0, 5.5, text, align="L", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)


def _other(pdf: FPDF, name: str, who: str | None, text: str) -> None:
    """Someone else's words: indented, grey italics, under the writer's name."""
    text = text.strip("\n")
    indent = 8
    pdf.set_text_color(*GREY)
    if who:
        pdf.set_x(pdf.l_margin + indent)
        pdf.set_font("Body", "B", 9)
        pdf.multi_cell(pdf.epw - indent, 5, f"Not {name}'s words: {who}",
                       new_x="LMARGIN", new_y="NEXT")
    if text.strip():
        pdf.set_x(pdf.l_margin + indent)
        pdf.set_font("Body", "I", 10.5)
        pdf.multi_cell(pdf.epw - indent, 5.5, text, align="L", new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(0, 0, 0)
    pdf.ln(1)
