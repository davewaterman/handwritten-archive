"""Transcription files: `data/transcriptions/<bundle>/<page ID>.md`.

YAML frontmatter plus the page text, as in docs/how-it-works.md ("Transcription file
example"). `author` says whose words are on the page: `subject`, `other`, or
`mixed` (other people's passages wrapped in `[other: who] … [/other]`).
`page_number` is the page's own printed or written numbering, if any.
`rotation` is the clockwise turn, in degrees, that makes the master upright, so
web copies can be straightened the same way.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

Kind = Literal["writing", "printed", "diagram", "drawing", "scratch"]
Author = Literal["subject", "other", "mixed"]
KINDS: tuple[str, ...] = ("writing", "printed", "diagram", "drawing", "scratch")

# `[word?]` guesses (but not `[margin: …?]`-style notes) and `[illegible]`.
UNCERTAIN_RE = re.compile(r"\[[^\[\]:]+\?\]|\[illegible\]")


def count_uncertain(text: str) -> int:
    return len(UNCERTAIN_RE.findall(text))


# At least this many [illegible], and no fewer than the words read, makes a page
# "mostly illegible". Seen on B5: faint show-through on a blank back, sent on as
# writing (screening keeps anything doubtful), came back as a column of
# [illegible] with a few words of the front's text.
MOSTLY_ILLEGIBLE_MIN = 5


def mostly_illegible(text: str) -> bool:
    illegible = text.count("[illegible]")
    words = len(text.replace("[illegible]", " ").split())
    return illegible >= MOSTLY_ILLEGIBLE_MIN and illegible >= words


# He runs a weekday into am/pm ("Satpm", "Thursam"); spelled out as "Sat PM".
# The one deliberate change to his wording, for clarity (docs/how-it-works.md).
DAY_AMPM_RE = re.compile(
    r"\b(Mon|Tues?|Wed|Thu|Thurs?|Fri|Sat|Sun)\.?\s?(am|pm)\b", re.IGNORECASE
)


# The model sometimes marks a guess in its own way instead of `[word?]`. These
# put its usual variants into the convention, so the marks are consistent and
# counted: "Kestrel [Kestrel?]" (reading repeated) and "Marlow[?]" or
# "Marlow [?]" (bare mark after the word) become "[Kestrel?]", "[Marlow?]".
# A bare "[?]" with no word before it becomes "[illegible]".
REPEATED_GUESS_RE = re.compile(r"(?<!\S)((?:[^\s\[\]]+ )*?[^\s\[\]]+) \[\1\?\]")
BARE_GUESS_AFTER_WORD_RE = re.compile(r"(?<!\S)([^\s\[\]]+) ?\[\?\]")
BARE_GUESS_RE = re.compile(r"\[\?\]")


def tidy(text: str) -> str:
    text = DAY_AMPM_RE.sub(lambda m: f"{m.group(1)} {m.group(2).upper()}", text)
    text = REPEATED_GUESS_RE.sub(r"[\1?]", text)
    text = BARE_GUESS_AFTER_WORD_RE.sub(r"[\1?]", text)
    return BARE_GUESS_RE.sub("[illegible]", text)


@dataclass
class Transcription:
    id: str
    bundle: str
    author: Author
    kind: Kind
    incidental: bool
    text: str
    model: str
    date_estimate: str | None = None
    tags: list[str] = field(default_factory=list)
    reviewed: bool = False  # true once someone has checked the uncertain words
    rotation: int = 0
    page_number: str | None = None

    def frontmatter(self) -> dict:
        return {
            "id": self.id,
            "bundle": self.bundle,
            "page_number": self.page_number,
            "date_estimate": tidy(self.date_estimate) if self.date_estimate else None,
            "author": self.author,
            "kind": self.kind,
            "incidental": self.incidental,
            "tags": self.tags,
            "uncertain_words": count_uncertain(tidy(self.text)),
            "model": self.model,
            "reviewed": self.reviewed,
            "rotation": self.rotation,
        }

    def render(self) -> str:
        fm = yaml.safe_dump(
            self.frontmatter(), sort_keys=False, allow_unicode=True, default_flow_style=None
        )
        return f"---\n{fm}---\n{tidy(self.text).rstrip()}\n"


def path_for(root: Path, page_id: str, bundle: str) -> Path:
    return root / bundle / f"{page_id}.md"


def read_frontmatter(path: Path) -> dict:
    text = path.read_text()
    if not text.startswith("---\n"):
        raise ValueError(f"{path} has no frontmatter")
    end = text.index("\n---\n", 4)
    return yaml.safe_load(text[4:end]) or {}


# Someone else's passage on a page: `[other: who] … [/other]`.
# Joins a label into one word in the search text (pipeline/site.py); FTS5 counts it as a letter.
LABEL_JOIN = "\ue000"

OTHER_RE = re.compile(r"\[other:\s*(?P<who>[^\]]*)\](?P<text>.*?)\[/other\]", re.DOTALL)


def split(md: str) -> tuple[dict, str]:
    """A transcription file's frontmatter and its text."""
    if not md.startswith("---\n"):
        return {}, md
    end = md.index("\n---\n", 4)
    return yaml.safe_load(md[4:end]) or {}, md[end + 5 :]


def is_readable(frontmatter: dict) -> bool:
    """Family can read every page but a withheld one."""
    return not frontmatter.get("withheld")


def is_indexed(frontmatter: dict) -> bool:
    """Search and the guide use readable pages that are neither incidental nor scratch."""
    return (
        is_readable(frontmatter)
        and not frontmatter.get("incidental")
        and frontmatter.get("kind") != "scratch"
    )
