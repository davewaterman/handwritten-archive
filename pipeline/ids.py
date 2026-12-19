"""Page IDs: `B<bundle>-S<sheet>-P<1|2>` (see docs/how-it-works.md, "Page IDs").

Bundles and sheets are numbered from 1 with no zero-padding. Sample bundles use
`X` instead of `B` (`X1-S3-P1`) so they can never be mistaken for real ones.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

BUNDLE_RE = re.compile(r"^(?P<prefix>[BX])(?P<num>[1-9]\d*)$")
PAGE_RE = re.compile(r"^(?P<bundle>[BX][1-9]\d*)-S(?P<sheet>[1-9]\d*)-P(?P<page>[12])$")


@dataclass(frozen=True, order=True)
class PageId:
    bundle: str
    sheet: int
    page: int

    def __str__(self) -> str:
        return f"{self.bundle}-S{self.sheet}-P{self.page}"

    @classmethod
    def parse(cls, text: str) -> PageId:
        m = PAGE_RE.match(text)
        if not m:
            raise ValueError(f"not a page ID: {text!r}")
        return cls(m["bundle"], int(m["sheet"]), int(m["page"]))

    @classmethod
    def try_parse(cls, text: str) -> PageId | None:
        try:
            return cls.parse(text)
        except ValueError:
            return None


def is_bundle_id(text: str) -> bool:
    return BUNDLE_RE.match(text) is not None


def bundle_number(bundle: str) -> int:
    m = BUNDLE_RE.match(bundle)
    if not m:
        raise ValueError(f"not a bundle ID: {bundle!r}")
    return int(m["num"])


def is_sample(bundle: str) -> bool:
    return bundle.startswith("X")


SIDES = {1: "front", 2: "back"}


def bundle_name(bundle: str) -> str:
    """`B3` as people read it: "Bundle 3" ("Sample bundle 3" for `X3`). Anything else unchanged."""
    m = BUNDLE_RE.match(bundle)
    if not m:
        return bundle
    return f"{'Bundle' if m['prefix'] == 'B' else 'Sample bundle'} {m['num']}"


def page_name(page_id: str, with_bundle: bool = True) -> str:
    """`B3-S17-P2` as people read it: "Bundle 3, sheet 17, back".

    Without the bundle, for a list inside one: "Sheet 17, back". Anything else unchanged.
    """
    pid = PageId.try_parse(page_id)
    if pid is None:
        return page_id
    sheet = f"sheet {pid.sheet}, {SIDES[pid.page]}"
    return f"{bundle_name(pid.bundle)}, {sheet}" if with_bundle else sheet[0].upper() + sheet[1:]
