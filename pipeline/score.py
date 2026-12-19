"""Score a model's transcriptions against hand-corrected references.

A reference is an ordinary transcription file corrected by hand:
the right words, real crossings-out as ~~text~~, and [illegible] only where he
can't read it either. References live in `data/references/<bundle>/`.

Pages are compared word by word, ignoring case, punctuation, line breaks and
bracket forms (`[margin: …]`, `[handwritten: …]`, `[other: …]`). For each page:

- **wrong**: reference words the model got wrong or left out, plus words it
  added. A word-level edit distance, so a page's wrong / words is its error rate.
- **unmarked**: the wrong words the model didn't mark `[word?]` or
  `[illegible]`. The family only checks marked words, so these are never caught.
- **overmarked**: words the model marked as uncertain but read correctly.
  Harmless, but each one costs the family a look.
- **false strikes / missed strikes**: words the model crossed out that aren't
  crossed out, and words crossed out on the page that the model wrote plain.
  Counted only on words both sides agree on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from difflib import SequenceMatcher
from pathlib import Path


@dataclass(frozen=True)
class Word:
    text: str  # lowercased, punctuation stripped
    uncertain: bool = False
    struck: bool = False


@dataclass
class Score:
    words: int = 0  # in the reference
    wrong: int = 0
    unmarked: int = 0
    overmarked: int = 0
    false_strikes: int = 0
    missed_strikes: int = 0

    def __add__(self, other: Score) -> Score:
        return Score(**{f.name: getattr(self, f.name) + getattr(other, f.name)
                        for f in fields(self)})


# Bracket forms that wrap the page's own words: keep the words, drop the label.
WRAPPER_RE = re.compile(r"\[(?:margin|handwritten|other):\s*")
CLOSE_OTHER_RE = re.compile(r"\[/other\]")
TOKEN_RE = re.compile(r"~~|\[illegible\]|\[[^\[\]]*?\?\]|[^\s~\[\]]+")
PUNCT_RE = re.compile(r"[^\w']+")


def body(text: str) -> str:
    """The page text, without its frontmatter."""
    if text.startswith("---\n"):
        return text[text.index("\n---\n", 4) + 5:]
    return text


def words(text: str) -> list[Word]:
    text = CLOSE_OTHER_RE.sub(" ", WRAPPER_RE.sub(" ", body(text)))
    return [w for line in text.splitlines() for w in line_words(line)]


def line_words(line: str) -> list[Word]:
    # A crossing-out ends with its line: an unpaired ~~ is ignored, so it
    # can't strike the rest of the page.
    if line.count("~~") % 2:
        i = line.rindex("~~")
        line = line[:i] + line[i + 2:]
    out: list[Word] = []
    struck = False
    for tok in TOKEN_RE.findall(line):
        if tok == "~~":
            struck = not struck
        elif tok == "[illegible]":
            out.append(Word("", uncertain=True, struck=struck))
        elif tok.startswith("[") and tok.endswith("?]"):
            for w in tok[1:-2].split():
                if norm := PUNCT_RE.sub("", w.lower()):
                    out.append(Word(norm, uncertain=True, struck=struck))
        elif norm := PUNCT_RE.sub("", tok.lower()):
            out.append(Word(norm, struck=struck))
    return out


def score(reference: str, candidate: str) -> Score:
    ref, cand = words(reference), words(candidate)
    s = Score(words=len(ref))
    ops = SequenceMatcher(None, [w.text for w in ref], [w.text for w in cand],
                          autojunk=False).get_opcodes()
    for op, i1, i2, j1, j2 in ops:
        if op == "equal":
            for r, c in zip(ref[i1:i2], cand[j1:j2]):
                # An [illegible] matched to an [illegible] is not a correct reading.
                if c.uncertain and r.text:
                    s.overmarked += 1
                s.false_strikes += c.struck and not r.struck
                s.missed_strikes += r.struck and not c.struck
            continue
        errors = max(i2 - i1, j2 - j1)
        marked = sum(w.uncertain for w in cand[j1:j2])
        s.wrong += errors
        s.unmarked += max(0, errors - marked)
    return s


@dataclass
class PageScore:
    page: str
    score: Score


def score_dirs(references: Path, candidates: Path) -> list[PageScore]:
    """Score every reference page that the candidate directory also has."""
    out = []
    for ref in sorted(references.rglob("*.md")):
        cand = candidates / ref.relative_to(references)
        if cand.exists():
            out.append(PageScore(ref.stem, score(ref.read_text(), cand.read_text())))
    return out


def page_costs(usage_file: Path, model: str) -> dict[str, float]:
    """What each page cost to transcribe with `model` (straightening included,
    screening not: Haiku screens the sheet whichever model transcribes it).
    A page transcribed more than once keeps its latest cost."""
    costs: dict[str, float] = {}
    runs: dict[str, str] = {}  # page -> timestamp of its latest transcription
    rows = [line.split("\t") for line in usage_file.read_text().splitlines()[1:]]
    for time, page, step, m, *_, cost in rows:
        if m == model and step == "transcription":
            runs[page] = max(runs.get(page, ""), time)
    for time, page, step, m, *_, cost in rows:
        if m == model and step in ("orientation", "transcription") and runs.get(page, "~") <= time:
            # orientation is logged just before its transcription, same second
            costs[page] = costs.get(page, 0.0) + float(cost or 0)
    return costs
