"""`transcribe`: write one transcription per page of a bundle.

Works a sheet at a time. A cheap screening call looks at both sides together,
says which way up each side goes (the scan profile has auto-rotate off) and
what is on it, and `screening.decide` sorts each side into:

- blank: nothing written, no transcription;
- incidental: printed matter that is only here because of his writing on the
  other side, given the screening's one-line description;
- transcribe: sent upright to the transcription model.

The model is pluggable; Claude is the only one implemented so far.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import groupby
from typing import Protocol

from PIL import Image

from pipeline import bundles as bundles_file
from pipeline import images, usage
from pipeline.config import Paths
from pipeline.context import correct
from pipeline.ids import PageId
from pipeline.ingest import bundle_pages, page_image
from pipeline.screening import Decision, SideFacts, decide
from pipeline.sequence import check_bundle
from pipeline.transcription import Transcription, mostly_illegible, path_for, read_frontmatter, tidy


@dataclass
class PageResult:
    author: str  # subject | other | mixed
    kind: str
    text: str
    date_estimate: str | None
    tags: list[str]
    model: str
    page_number: str | None = None


class Model(Protocol):
    screen_model: str

    def screen(self, sides: list[Image.Image]) -> list[SideFacts]:
        """Facts about each side of one sheet, front first."""

    def transcribe(
        self,
        img: Image.Image,
        page_id: str,
        label: str | None,
        previous: str | None = None,
        nearby_dates: list[tuple[str, str]] | None = None,
    ) -> PageResult:
        """Transcribe an upright page. `previous` is the text of the page before it;
        `nearby_dates` are (page ID, date estimate) for transcribed pages around it."""


class TranscriptionError(Exception):
    pass


@dataclass
class TranscribeReport:
    written: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    rotated: list[tuple[str, int]] = field(default_factory=list)
    decisions: dict[str, Decision] = field(default_factory=dict)
    cost: float = 0.0
    unpriced_calls: int = 0
    sequence_warnings: list[str] = field(default_factory=list)
    illegible: list[str] = field(default_factory=list)  # mostly [illegible]: show-through?

    @property
    def blank(self) -> list[str]:
        return [p for p, d in self.decisions.items() if d == "blank"]

    @property
    def incidental(self) -> list[str]:
        return [p for p, d in self.decisions.items() if d == "incidental"]


def transcribe_bundle(
    paths: Paths,
    bundle: str,
    model: Model,
    only: list[str] | None = None,
    force: bool = False,
    log=print,
    spellings: dict[str, str] | None = None,
) -> TranscribeReport:
    registry = bundles_file.load(paths.bundles_file)
    if bundle not in registry:
        raise TranscriptionError(f"{bundle} isn't in the bundles list. Run `archive ingest` first.")
    label = registry[bundle].get("label")
    folder = paths.scans / bundle
    pages = bundle_pages(folder)
    wanted = {str(p) for p in pages}
    if only:
        wanted = {str(PageId.parse(p)) for p in only}
        missing = wanted - {str(p) for p in pages}
        if missing:
            raise TranscriptionError(f"no such pages in {bundle}: {', '.join(sorted(missing))}")

    report = TranscribeReport()
    for sheet, group in groupby(pages, key=lambda p: p.sheet):
        sides = list(group)
        todo = []
        for pid in sides:
            if str(pid) not in wanted:
                continue
            out = path_for(paths.transcriptions, str(pid), bundle)
            if out.exists() and (not force or _keep(read_frontmatter(out))):
                report.skipped.append(str(pid))
            else:
                todo.append(pid)
        if not todo:
            continue
        _do_sheet(paths, bundle, label, pages, sides, todo, model, report, log, spellings)
    report.sequence_warnings = check_bundle(paths.transcriptions, bundle)
    return report


def _keep(frontmatter: dict) -> bool:
    """Pages `--force` never redoes: reviewed ones, and withheld ones (redoing would unhide them)."""
    return frontmatter.get("reviewed") is True or frontmatter.get("withheld") is True


def _previous_text(paths: Paths, bundle: str, pages: list[PageId], pid: PageId) -> str | None:
    """Text of the nearest earlier page that has a transcription, for context."""
    for earlier in reversed(pages[: pages.index(pid)]):
        f = path_for(paths.transcriptions, str(earlier), bundle)
        if f.exists():
            return f.read_text().split("\n---\n", 1)[1].strip()
    return None


def _nearby_dates(
    paths: Paths, bundle: str, pages: list[PageId], pid: PageId, reach: int = 4
) -> list[tuple[str, str]]:
    """Date estimates of up to `reach` transcribed pages on each side of `pid`, in
    box order. Pages near each other in a bundle are usually from around the
    same time, which helps pin down a year the page itself leaves out."""
    i = pages.index(pid)
    found = []
    for neighbour in pages[max(0, i - reach): i] + pages[i + 1: i + 1 + reach]:
        f = path_for(paths.transcriptions, str(neighbour), bundle)
        if f.exists():
            date = read_frontmatter(f).get("date_estimate")
            if date:
                found.append((str(neighbour), str(date)))
    return found


def _do_sheet(paths, bundle, label, pages, sides, todo, model, report, log, spellings=None) -> None:
    sheet_id = f"{bundle}-S{sides[0].sheet}"
    folder = paths.scans / bundle
    imgs = [images.load(page_image(folder, pid)) for pid in sides]
    try:
        facts = model.screen(imgs)
    except TranscriptionError as e:
        for pid in todo:
            report.failed.append((str(pid), str(e)))
        log(f"{sheet_id}: screening failed: {e}")
        return
    finally:
        _record_usage(paths, sheet_id, model, report)

    for i, pid in enumerate(sides):
        if pid not in todo:
            continue
        side = facts[i]
        other = facts[1 - i] if len(facts) == 2 else None
        decision = decide(side, other)
        report.decisions[str(pid)] = decision
        if decision == "blank":
            log(f"{pid}: blank, not transcribed")
            continue

        if decision == "incidental":
            t = Transcription(
                id=str(pid), bundle=bundle, author="other", kind="printed", incidental=True,
                text=f"[incidental: {side.description}]", model=model.screen_model,
                rotation=side.rotation,
            )
            page_cost = None
        else:
            try:
                result = model.transcribe(
                    images.rotate_clockwise(imgs[i], side.rotation), str(pid), label,
                    _previous_text(paths, bundle, pages, pid),
                    _nearby_dates(paths, bundle, pages, pid),
                )
            except TranscriptionError as e:
                report.failed.append((str(pid), str(e)))
                log(f"{pid}: failed: {e}")
                continue
            finally:
                page_cost = _record_usage(paths, str(pid), model, report)
            t = Transcription(
                id=str(pid), bundle=bundle, author=result.author, kind=result.kind,
                incidental=False,
                text=correct(result.text, spellings or {}), model=result.model, date_estimate=result.date_estimate,
                tags=result.tags, rotation=side.rotation, page_number=result.page_number,
            )

        out = path_for(paths.transcriptions, str(pid), bundle)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(t.render())
        report.written.append(str(pid))
        if not t.incidental and mostly_illegible(tidy(t.text)):
            report.illegible.append(str(pid))
        if side.rotation:
            report.rotated.append((str(pid), side.rotation))
        log(f"{pid}: {t.kind}{' (incidental)' if t.incidental else ''}"
            f"{f', rotated {side.rotation}°' if side.rotation else ''}, "
            f"{t.frontmatter()['uncertain_words']} uncertain"
            f"{f', ${page_cost:.4f}' if page_cost is not None else ''}")


def _record_usage(paths: Paths, page: str, model: Model, report: TranscribeReport) -> float | None:
    """Log calls to data/usage.tsv under `page` (a page or sheet ID); return their cost."""
    drain = getattr(model, "drain_usage", None)
    calls = drain() if drain else []
    usage.append(paths.usage_file, page, calls)
    if not calls:
        return None
    costs = [c.cost for c in calls]
    report.unpriced_calls += sum(c is None for c in costs)
    page_cost = sum(c for c in costs if c is not None)
    report.cost += page_cost
    return page_cost
