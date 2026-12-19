"""Bundle titles: a short name for each bundle, made from its transcriptions.

`title` in `data/bundles.yaml` reads like "2009–2011 · Family, journals,
choir". The years come from the pages' date estimates, worked out here; the
theme after them is one cheap model call over each page's tags and first lines.

It is kept apart from `label`, which is only what was written on the bundle
itself: the label is sent with every page as dating evidence, and a title made
from the transcriptions must not be fed back into them.

`title_auto` holds the last title made here. A title that still matches it is
remade when the bundle changes; one edited by hand is left alone. To have an
edited title made again, delete it.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import anthropic

from pipeline import bundles as bundles_file
from pipeline import usage
from pipeline.person import Person
from pipeline.transcription import read_frontmatter

TITLE_MODEL = "claude-haiku-5-5"
FIRST_CHARS = 200  # of each page's text, sent to the model
YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-2]\d)\b")

THEME_PROMPT = """\
Below is a summary of every page in one bundle of loose papers kept by \
{name} {surname}: each page's ID, date estimate, kind, tags, and first lines. \
His family is putting them online, and each bundle needs a short title.

Write the theme part of the title: what most pages in the bundle are about, \
in 2 to 6 words, as a comma-separated list of topics if there is more than \
one, for example "Job search, garden plans" or "Journals, family, \
music". No years or dates (they are added separately), no quotes, no full \
stop, nothing else.
{label}
Pages:
{pages}"""


class TitleError(Exception):
    pass


@dataclass
class Page:
    id: str
    date: str | None
    kind: str
    tags: list[str]
    start: str


def pages(transcriptions: Path, bundle: str) -> list[Page]:
    """The bundle's pages worth describing: not incidental, not withheld."""
    out = []
    for f in sorted((transcriptions / bundle).glob("*.md")):
        fm = read_frontmatter(f)
        if fm.get("incidental") or fm.get("withheld"):
            continue
        body = f.read_text().split("\n---\n", 1)[1]
        out.append(Page(
            id=str(fm.get("id")),
            date=fm.get("date_estimate"),
            kind=str(fm.get("kind")),
            tags=list(fm.get("tags") or []),
            start=" ".join(body.split())[:FIRST_CHARS],
        ))
    return out


def years(dates: list[str | None]) -> str | None:
    """The years the pages are dated to: `2006`, `2009–2011`, `2006, 2024–2025`.

    Each page counts for the first year in its date estimate. With ten or more
    dated pages, a year only one page gives is left out as a likely misreading.
    Separate stretches are listed apart (up to three), so a gap doesn't read as
    years of writing; beyond three, the span from first to last.
    """
    found = [int(m.group(1)) for d in dates if d and (m := YEAR_RE.search(str(d)))]
    if not found:
        return None
    counts = Counter(found)
    if len(found) >= 10:
        kept = [y for y, n in counts.items() if n >= 2]
        found = kept or found
    runs: list[list[int]] = []
    for y in sorted(set(found)):
        if runs and y == runs[-1][1] + 1:
            runs[-1][1] = y
        else:
            runs.append([y, y])
    if len(runs) > 3:
        runs = [[runs[0][0], runs[-1][1]]]
    return ", ".join(str(lo) if lo == hi else f"{lo}–{hi}" for lo, hi in runs)


def theme(
    bundle_pages: list[Page],
    label: str | None,
    usage_file: Path,
    bundle: str,
    person: Person,
    client: anthropic.Anthropic | None = None,
    model: str = TITLE_MODEL,
) -> tuple[str, usage.Call]:
    lines = "\n".join(
        f"- {p.id} | {p.date or 'no date'} | {p.kind} | {', '.join(p.tags) or 'no tags'} | {p.start}"
        for p in bundle_pages
    )
    label_part = f"\nThe bundle carried a note reading {label!r}.\n" if label else ""
    client = client or anthropic.Anthropic()
    try:
        response = client.messages.create(
            model=model,
            max_tokens=2000,  # room for the model to think first
            messages=[{"role": "user", "content": THEME_PROMPT.format(
                name=person.name, surname=person.surname, label=label_part, pages=lines)}],
        )
    except anthropic.APIError as e:
        raise TitleError(f"title request failed: {e}") from e
    call = usage.Call.from_response("title", response)
    usage.append(usage_file, bundle, [call])
    if response.stop_reason in ("refusal", "max_tokens"):
        raise TitleError(f"title stopped early ({response.stop_reason})")
    text = "".join(b.text for b in response.content if b.type == "text")
    text = " ".join(text.split()).strip(" \"'“”.")
    if not text:
        raise TitleError("the model gave no title")
    return text, call


def make(
    transcriptions: Path,
    bundle: str,
    label: str | None,
    usage_file: Path,
    person: Person,
    client: anthropic.Anthropic | None = None,
) -> tuple[str, float | None]:
    """The bundle's title and what it cost."""
    bundle_pages = pages(transcriptions, bundle)
    if not bundle_pages:
        raise TitleError(f"{bundle} has no transcribed pages to name it from")
    text, call = theme(bundle_pages, label, usage_file, bundle, person, client)
    span = years([p.date for p in bundle_pages])
    return (f"{span} · {text}" if span else text), call.cost


def edited(details: dict) -> bool:
    """True if someone has typed a title by hand, which is never replaced."""
    title = details.get("title")
    return bool(title) and title != details.get("title_auto")


def update(
    bundles_path: Path,
    transcriptions: Path,
    bundle: str,
    usage_file: Path,
    person: Person,
    client: anthropic.Anthropic | None = None,
) -> tuple[str | None, float | None]:
    """Make and save the bundle's title, unless it was edited by hand.

    Returns the new title (None if left alone) and its cost.
    """
    registry = bundles_file.load(bundles_path)
    if bundle not in registry:
        raise TitleError(f"{bundle} isn't in the bundles list")
    details = registry[bundle] or {}
    if edited(details):
        return None, None
    title, cost = make(transcriptions, bundle, details.get("label"), usage_file, person, client)
    # Read again: the model call took a moment, and only these two keys change.
    registry = bundles_file.load(bundles_path)
    registry[bundle] = {**(registry[bundle] or {}), "title": title, "title_auto": title}
    bundles_file.save(bundles_path, registry)
    return title, cost
