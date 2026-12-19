"""Screening: decide what each side of a sheet needs before paying to transcribe it.

A cheap model looks at both sides of a sheet together and reports what it sees
on each side (`SideFacts`). `decide` then applies the rule, because whether a
printed side matters depends on the other side of the same sheet:

| This side                               | Other side                      | Decision   |
|-----------------------------------------|---------------------------------|------------|
| blank                                   | anything                        | blank      |
| real writing by him                     | anything                        | transcribe |
| routine paperwork (at most a note on it)| anything                        | incidental |
| a note by him                           | anything                        | transcribe |
| printed only                            | real writing by him             | incidental |
| printed only                            | blank, missing, printed, a note | transcribe |

Routine paperwork is printed matter with nothing to read for its own sake: a
bill, statement, receipt, invoice, form, ad, junk mail, packaging, a printer
test page. It gets a one-line description whatever is on the other side; a
date or "paid" jotted on it doesn't change that.

Other printed matter on a sheet with nothing of his (an article, a church
text, a letter, sheet music) was kept for its print, so the print is
transcribed. A short note (a phone number, a date) on the back of a printout
doesn't make the printout incidental: wrongly transcribing an ad costs a
couple of cents, wrongly skipping print loses it from search.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Handwriting = Literal["none", "note", "writing"]
Decision = Literal["blank", "transcribe", "incidental"]


@dataclass(frozen=True)
class SideFacts:
    rotation: int  # clockwise degrees that make this side upright
    blank: bool
    handwriting: Handwriting
    printed: bool
    description: str  # one line: what is on this side
    routine: bool = False  # printed paperwork with nothing to read for its own sake


def decide(side: SideFacts, other: SideFacts | None) -> Decision:
    """`other` is None when the sheet has no other side (a dropped blank back)."""
    if side.blank:
        return "blank"
    if side.handwriting == "writing":
        return "transcribe"
    if side.printed and side.routine:
        return "incidental"
    if side.handwriting == "note":
        return "transcribe"
    other_has_writing = (
        other is not None and not other.blank and other.handwriting == "writing"
    )
    if side.printed and other_has_writing:
        return "incidental"
    return "transcribe"
