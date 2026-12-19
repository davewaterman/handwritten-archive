"""`ingest`: turn a finished bundle's raw captures into named masters.

See docs/how-it-works.md, "Who assigns IDs". `ingest`:

1. gives the bundle the next bundle number;
2. orders the captures by time and numbers the sheets from duplex pairs
   (front, back, front, back…);
3. reserves a sheet number wherever a placeholder card was scanned. The
   photos are the photo pile: they fill those slots in order, two per
   sheet, front then back. Slots left open are filled later by
   `ingest --photos B<n>`;
4. drops blank backs, moves everything into `scans/B<n>/` with its final name,
   and records the bundle in `data/bundles.yaml`.

Nothing is deleted. Placeholder-card scans and dropped blank backs go to
`scans/B<n>/dropped/`, so a back wrongly judged blank can be put back by
renaming it. Every move is listed in the bundle's `original-names.tsv`.

Bundle folders already in `scans/` that the bundles list doesn't know about
(the X samples) are recorded as they are, never renamed or renumbered. Once a
sheet has its ID, `ingest` never changes it: IDs are permanent.
"""

from __future__ import annotations

import datetime as dt
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from PIL import ExifTags, Image

from pipeline import blank
from pipeline import bundles as bundles_file
from pipeline.config import Paths
from pipeline.ids import PageId, bundle_number, is_bundle_id, is_sample

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}
# ScanSnap output is recognised by its JPEG comment ("ScanSnap Home #iX2500";
# the iX2500 writes no EXIF) or, failing that, its EXIF maker/model/software.
# Anything else is a photo (Google PhotoScan or any camera), ordered by its EXIF
# capture time.
SCANNER_MARKERS = ("scansnap", "pfu", "fujitsu", "ricoh")
# ScanSnap Home's file names: the batch's start time, then `_001`, `_002`… for
# every page after the first (2026-12-03-22-56-44.jpg, …-44_001.jpg).
SCAN_NAME = re.compile(r"^(\d{4})-(\d{2})-(\d{2})-(\d{2})-(\d{2})-(\d{2})(?:_(\d+))?$")
DROPPED = "dropped"


class IngestError(Exception):
    pass


@dataclass(frozen=True)
class Capture:
    path: Path
    taken: dt.datetime
    source: str  # "scanner" | "photo"
    seq: int = 0  # place within a ScanSnap batch, which shares one timestamp

    @property
    def order(self) -> tuple:
        return (self.taken, self.seq, self.path.name)


@dataclass
class IngestReport:
    adopted: list[str] = field(default_factory=list)
    created: str | None = None
    bundle: str | None = None  # the bundle created, or filled with --photos
    sheets: int = 0
    pages: int = 0
    placeholders: list[int] = field(default_factory=list)  # sheets reserved this run
    filled: list[int] = field(default_factory=list)  # sheets filled from the photo pile
    still_open: list[int] = field(default_factory=list)  # reserved sheets with no photos yet
    blank_backs: list[str] = field(default_factory=list)  # page IDs dropped as blank
    left_in_inbox: list[Path] = field(default_factory=list)


def read_capture(path: Path) -> Capture:
    with Image.open(path) as img:
        exif = img.getexif()
        ifd = exif.get_ifd(ExifTags.IFD.Exif)
        comment = img.info.get("comment", b"")
    if isinstance(comment, bytes):
        comment = comment.decode("latin-1")
    if any(m in comment.lower() for m in SCANNER_MARKERS):
        # ScanSnap Home writes no EXIF, only this comment. Its file name holds
        # the batch's start time and the page's place in the batch.
        m = SCAN_NAME.match(path.stem)
        if m:
            taken = dt.datetime(*map(int, m.group(1, 2, 3, 4, 5, 6)))
            return Capture(path, taken, "scanner", seq=int(m.group(7) or 0))
        return Capture(path, dt.datetime.fromtimestamp(path.stat().st_mtime), "scanner")
    taken_raw = ifd.get(ExifTags.Base.DateTimeOriginal) or exif.get(ExifTags.Base.DateTime)
    taken = None
    if isinstance(taken_raw, str):
        try:
            taken = dt.datetime.strptime(taken_raw.strip(), "%Y:%m:%d %H:%M:%S")
        except ValueError:
            taken = None
    if taken is None:
        taken = dt.datetime.fromtimestamp(path.stat().st_mtime)
    ident = " ".join(
        str(exif.get(tag, ""))
        for tag in (ExifTags.Base.Make, ExifTags.Base.Model, ExifTags.Base.Software)
    ).lower()
    source = "scanner" if any(m in ident for m in SCANNER_MARKERS) else "photo"
    return Capture(path=path, taken=taken, source=source)


def bundle_pages(folder: Path) -> list[PageId]:
    """Page IDs present in a bundle folder, in sheet/page order."""
    bundle = folder.name
    found = []
    for p in folder.iterdir():
        pid = PageId.try_parse(p.stem)
        if pid and pid.bundle == bundle and p.suffix.lower() in IMAGE_SUFFIXES:
            found.append(pid)
    return sorted(found)


def page_image(folder: Path, pid: PageId) -> Path:
    for suffix in (".jpg", ".jpeg", ".png", ".JPG", ".JPEG", ".PNG"):
        p = folder / f"{pid}{suffix}"
        if p.exists():
            return p
    raise FileNotFoundError(f"no image for {pid} in {folder}")


def open_slots(folder: Path, placeholders: list[int]) -> list[int]:
    """Reserved sheets that have no front yet. Fronts are never dropped."""
    have = {p.sheet for p in bundle_pages(folder) if p.page == 1}
    return [s for s in placeholders if s not in have]


def _record(
    folder: Path,
    today: dt.date,
    sheets: int | None = None,
    placeholders: list[int] | None = None,
) -> dict:
    pages = bundle_pages(folder)
    entry = {
        "label": None,  # optional description, typed by hand
        "sheets": sheets if sheets is not None else len({p.sheet for p in pages}),
        "pages": len(pages),
        "ingested": today.isoformat(),
        "notes": None,
    }
    if placeholders:
        entry["placeholders"] = placeholders
    if is_sample(folder.name):
        entry["sample"] = True
    return entry


def _inbox_images(paths: Paths, report: IngestReport) -> list[Path]:
    inbox = sorted(
        p for p in paths.inbox.iterdir()
        if p.is_file() and not p.name.startswith(".")
    ) if paths.inbox.exists() else []
    images = [p for p in inbox if p.suffix.lower() in IMAGE_SUFFIXES]
    report.left_in_inbox.extend(p for p in inbox if p not in images)
    return images


def _adopt_existing(paths: Paths, registry: dict, today: dt.date, report: IngestReport) -> None:
    """Record bundle folders that exist but aren't in the list yet, as they are."""
    existing = sorted(
        (d for d in paths.scans.iterdir() if d.is_dir() and is_bundle_id(d.name)),
        key=lambda d: (d.name[0], bundle_number(d.name)),
    ) if paths.scans.exists() else []
    for folder in existing:
        if folder.name in registry:
            continue
        registry[folder.name] = _record(folder, today)
        report.adopted.append(folder.name)


def ingest(paths: Paths, today: dt.date | None = None, photos_for: str | None = None) -> IngestReport:
    """Ingest the inbox as the next bundle, or with `photos_for`, as that bundle's
    late photo-pile photos."""
    today = today or dt.date.today()
    report = IngestReport()
    registry = bundles_file.load(paths.bundles_file)
    _adopt_existing(paths, registry, today, report)
    images = _inbox_images(paths, report)

    if photos_for:
        _ingest_late_photos(paths, registry, photos_for, images, report)
    elif images:
        _ingest_new_bundle(paths, registry, images, today, report)

    if report.adopted or report.bundle:
        bundles_file.save(paths.bundles_file, registry)
    return report


class _Plan:
    """Files to move into one bundle folder, decided before anything moves."""

    def __init__(self, bundle: str) -> None:
        self.bundle = bundle
        self.moves: list[tuple[Path, str]] = []  # (source, name relative to the folder)

    def page(self, pid: PageId, src: Path) -> None:
        self.moves.append((src, f"{pid}{src.suffix.lower()}"))

    def drop(self, name: str, src: Path) -> None:
        self.moves.append((src, f"{DROPPED}/{name}{src.suffix.lower()}"))

    def sheet(self, sheet: int, front: Path, back: Path, report: IngestReport) -> None:
        """Front always kept; back kept unless it is clearly blank."""
        self.page(PageId(self.bundle, sheet, 1), front)
        back_id = PageId(self.bundle, sheet, 2)
        if blank.is_blank(back):
            self.drop(f"{back_id}.blank", back)
            report.blank_backs.append(str(back_id))
        else:
            self.page(back_id, back)

    def carry_out(self, folder: Path) -> None:
        # A target may exist if an earlier move in the plan takes it away (a
        # rescan moves the old master aside before the new one takes its name).
        leaving = {src.resolve() for src, _ in self.moves if src.exists()}
        for _, name in self.moves:
            target = folder / name
            if target.exists() and target.resolve() not in leaving:
                    raise IngestError(f"{target} already exists. Nothing was moved.")
        folder.mkdir(parents=True, exist_ok=True)
        lines = []
        for src, name in self.moves:
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(src, folder / name)
            lines.append(f"{name}\t{src.relative_to(folder) if src.is_relative_to(folder) else src.name}")
        with (folder / "original-names.tsv").open("a") as f:
            f.write("".join(line + "\n" for line in lines))


def _check_pile(pile: list[Capture], open_count: int) -> None:
    if len(pile) % 2:
        raise IngestError(
            f"The inbox has {len(pile)} photo-pile photos, an odd number, so they can't be "
            "front/back pairs. Each photo-pile sheet needs a front and a back photo, "
            "even when the back is blank. Nothing was moved."
        )
    if len(pile) // 2 > open_count:
        where = (
            f"only {open_count} placeholder slot{'s' if open_count != 1 else ''} open"
            if open_count else "no placeholder slots to fill"
        )
        raise IngestError(
            f"The inbox has photos for {len(pile) // 2} photo-pile sheets but there "
            f"{'is' if open_count == 1 else 'are'} {where}. Was a placeholder card left "
            "out of the scan? Nothing was moved."
        )


def _ingest_new_bundle(
    paths: Paths,
    registry: dict,
    images: list[Path],
    today: dt.date,
    report: IngestReport,
) -> None:
    captures = sorted((read_capture(p) for p in images), key=lambda c: c.order)
    scans = [c for c in captures if c.source == "scanner"]
    photos = [c for c in captures if c.source == "photo"]

    if not scans:
        raise IngestError(
            "The inbox has photos but no scanner pages. If they are a bundle's "
            "photo pile, run `archive ingest --photos B<n>`. Nothing was moved."
        )
    if len(scans) % 2:
        raise IngestError(
            f"The inbox has {len(scans)} scanner pages, an odd number, so they can't be "
            "front/back pairs. Check the scan profile is duplex. Nothing was moved."
        )

    used = [bundle_number(b) for b in registry if b.startswith("B")]
    used += [
        bundle_number(d.name) for d in paths.scans.iterdir()
        if d.is_dir() and is_bundle_id(d.name) and d.name.startswith("B")
    ] if paths.scans.exists() else []
    bundle = f"B{max(used, default=0) + 1}"
    folder = paths.scans / bundle
    if folder.exists():
        raise IngestError(f"{folder} already exists. Nothing was moved.")

    plan = _Plan(bundle)
    placeholders: list[int] = []
    pairs = [(scans[i], scans[i + 1]) for i in range(0, len(scans), 2)]
    for n, (front, back) in enumerate(pairs, start=1):
        # The card may go through either way up, so either side can show it.
        if blank.is_placeholder(front.path) or blank.is_placeholder(back.path):
            placeholders.append(n)
            plan.drop(f"{bundle}-S{n}-placeholder-1", front.path)
            plan.drop(f"{bundle}-S{n}-placeholder-2", back.path)
        else:
            plan.sheet(n, front.path, back.path, report)

    # Bundles have no labels to photograph: every photo is the photo pile.
    pile = photos
    _check_pile(pile, len(placeholders))
    for slot, i in zip(placeholders, range(0, len(pile), 2)):
        plan.sheet(slot, pile[i].path, pile[i + 1].path, report)
        report.filled.append(slot)

    plan.carry_out(folder)
    registry[bundle] = _record(folder, today, len(pairs), placeholders)
    report.created = report.bundle = bundle
    report.placeholders = placeholders
    report.still_open = open_slots(folder, placeholders)
    report.sheets = registry[bundle]["sheets"]
    report.pages = registry[bundle]["pages"]


def _ingest_late_photos(
    paths: Paths,
    registry: dict,
    bundle: str,
    images: list[Path],
    report: IngestReport,
) -> None:
    if bundle not in registry:
        raise IngestError(f"There is no bundle {bundle} in {paths.bundles_file.name}.")
    folder = paths.scans / bundle
    if not images:
        raise IngestError("The inbox has no photos. Nothing was moved.")
    captures = sorted((read_capture(p) for p in images), key=lambda c: c.order)
    if any(c.source == "scanner" for c in captures):
        raise IngestError(
            "The inbox has scanner pages as well as photos. `--photos` takes only "
            "photo-pile photos; ingest the next bundle separately. Nothing was moved."
        )
    entry = registry[bundle]
    slots = open_slots(folder, entry.get("placeholders") or [])
    _check_pile(captures, len(slots))

    plan = _Plan(bundle)
    for slot, i in zip(slots, range(0, len(captures), 2)):
        plan.sheet(slot, captures[i].path, captures[i + 1].path, report)
        report.filled.append(slot)
    plan.carry_out(folder)

    entry["pages"] = len(bundle_pages(folder))
    report.bundle = bundle
    report.still_open = open_slots(folder, entry.get("placeholders") or [])
    report.sheets = entry["sheets"]
    report.pages = entry["pages"]


REPLACED = "replaced"


@dataclass
class RescanReport:
    replaced: list[str] = field(default_factory=list)  # page IDs with a new master
    added: list[str] = field(default_factory=list)  # backs that were blank before, kept now
    removed: list[str] = field(default_factory=list)  # backs now judged blank, dropped
    transcribed: list[str] = field(default_factory=list)  # replaced pages that have a transcription
    left_in_inbox: list[Path] = field(default_factory=list)


def parse_sheet(text: str) -> tuple[str, int]:
    """`B3-S17` (or a page ID, `B3-S17-P2`) → ("B3", 17)."""
    pid = PageId.try_parse(text) or PageId.try_parse(f"{text}-P1")
    if pid is None:
        raise IngestError(f"{text!r} is not a sheet, e.g. B3-S17.")
    return pid.bundle, pid.sheet


def _aside(folder: Path, sub: str, stem: str, suffix: str, today: dt.date) -> str:
    """A free name under `sub/` for a file set aside today, never overwriting."""
    base = f"{sub}/{stem}.{today.isoformat()}"
    name, n = f"{base}{suffix}", 2
    while (folder / name).exists():
        name, n = f"{base}.{n}{suffix}", n + 1
    return name


def rescan(paths: Paths, sheets: list[str], today: dt.date | None = None) -> RescanReport:
    """Replace the masters of `sheets` with the inbox's new captures.

    The inbox holds a front and a back for each sheet, in the order the sheets
    are named: a duplex scan, or two photos. Each sheet keeps its page
    IDs. The old masters go to `scans/B<n>/replaced/`, dated, so nothing is
    lost; a new back that is blank is dropped as at ingest.
    """
    today = today or dt.date.today()
    report = RescanReport()
    if not sheets:
        raise IngestError("Name the sheets to rescan, e.g. `archive rescan B3-S17`.")
    targets = [parse_sheet(s) for s in sheets]
    if len(set(targets)) != len(targets):
        raise IngestError("A sheet is named twice. Nothing was moved.")
    registry = bundles_file.load(paths.bundles_file)
    for bundle, sheet in targets:
        entry = registry.get(bundle)
        if entry is None:
            raise IngestError(f"There is no bundle {bundle} in {paths.bundles_file.name}.")
        have = {p.sheet for p in bundle_pages(paths.scans / bundle) if p.page == 1}
        if sheet not in have:
            if sheet in (entry.get("placeholders") or []):
                raise IngestError(
                    f"{bundle}-S{sheet} is a photo-pile slot with no photos yet: fill it "
                    f"with `archive ingest --photos {bundle}`. Nothing was moved."
                )
            raise IngestError(f"{bundle} has no sheet S{sheet}. Nothing was moved.")

    images = _inbox_images(paths, report)  # type: ignore[arg-type]
    captures = sorted((read_capture(p) for p in images), key=lambda c: c.order)
    if len({c.source for c in captures}) > 1:
        raise IngestError(
            "The inbox has scanner pages and photos together, so their order "
            "can't be trusted. Rescan with one or the other. Nothing was moved."
        )
    if len(captures) != 2 * len(targets):
        raise IngestError(
            f"The inbox has {len(captures)} images; {len(targets)} sheet"
            f"{'s need' if len(targets) != 1 else ' needs'} {2 * len(targets)} "
            "(a front and a back each, even when the back is blank). Nothing was moved."
        )
    for c in captures:
        if blank.is_placeholder(c.path):
            raise IngestError(
                f"{c.path.name} is a placeholder card. Rescan the sheet itself. Nothing was moved."
            )

    plans: dict[str, _Plan] = {}
    for (bundle, sheet), i in zip(targets, range(0, len(captures), 2)):
        folder = paths.scans / bundle
        plan = plans.setdefault(bundle, _Plan(bundle))
        front, back = captures[i].path, captures[i + 1].path
        for side, new in ((1, front), (2, back)):
            pid = PageId(bundle, sheet, side)
            old = next(
                (folder / f"{pid}{s}" for s in (".jpg", ".jpeg", ".png", ".JPG", ".JPEG", ".PNG")
                 if (folder / f"{pid}{s}").exists()),
                None,
            )
            keep = side == 1 or not blank.is_blank(new)
            if old is not None:
                plan.moves.append((old, _aside(folder, REPLACED, str(pid), old.suffix.lower(), today)))
            if keep:
                plan.page(pid, new)
                (report.replaced if old is not None else report.added).append(str(pid))
            else:
                plan.moves.append(
                    (new, _aside(folder, DROPPED, f"{pid}.blank", new.suffix.lower(), today))
                )
                if old is not None:
                    report.removed.append(str(pid))
            if old is not None and (paths.transcriptions / bundle / f"{pid}.md").exists():
                report.transcribed.append(str(pid))

    for bundle, plan in plans.items():
        plan.carry_out(paths.scans / bundle)
        registry[bundle]["pages"] = len(bundle_pages(paths.scans / bundle))
    bundles_file.save(paths.bundles_file, registry)
    return report
