"""Check a bundle's printed page numbers against box order.

Where two pages next to each other in box order both carry a page number,
the second should be one more than the first. Gaps, repeats and reversals are
reported to look at (a missed sheet, a stack fed upside down, a
front/back pairing gone wrong). Nothing is renumbered: page IDs follow box
order and are permanent.
"""

from __future__ import annotations

import re
from pathlib import Path

from pipeline.ids import PageId
from pipeline.transcription import read_frontmatter

# "258", "p. 258", "Page 258", "3 of 5" → the first run of digits.
NUMBER_RE = re.compile(r"\d+")


def parse(page_number: str | None) -> int | None:
    if not page_number:
        return None
    m = NUMBER_RE.search(str(page_number))
    return int(m.group()) if m else None


def check(numbered: list[tuple[str, str | None]]) -> list[str]:
    """`numbered` is (page ID, printed page number) in box order."""
    warnings = []
    for (a_id, a_raw), (b_id, b_raw) in zip(numbered, numbered[1:]):
        a, b = parse(a_raw), parse(b_raw)
        if a is None or b is None or b == a + 1:
            continue
        where = f"{a_id} (p. {a_raw}) → {b_id} (p. {b_raw})"
        if b == a:
            warnings.append(f"{where}: same page number twice. Duplicate scan?")
        elif b < a:
            warnings.append(f"{where}: numbers go backwards. Out of order, or fed upside down?")
        elif b == a + 2:
            warnings.append(f"{where}: p. {a + 1} missing?")
        else:
            warnings.append(f"{where}: pp. {a + 1}–{b - 1} missing?")
    return warnings


def check_bundle(transcriptions: Path, bundle: str) -> list[str]:
    folder = transcriptions / bundle
    if not folder.exists():
        return []
    pages = sorted(
        pid for f in folder.glob("*.md") if (pid := PageId.try_parse(f.stem))
    )
    numbered = [
        (str(pid), read_frontmatter(folder / f"{pid}.md").get("page_number"))
        for pid in pages
    ]
    return check(numbered)
