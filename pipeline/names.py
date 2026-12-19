"""How well the pages back up each name in the context file.

`archive context --names` lists every name in the context file's People
section with the number of pages it appears on (incidental pages aside) and
how many of those read it uncertainly (`[Name?]`). A wrong spelling in the
context file pulls unclear handwriting toward it, so the names worth the
curator's attention are the ones the pages barely support:

- not on any page as spelled (the draft may have tidied a spelling);
- on one page only, in a list (little help, easy to drop);
- read uncertainly on some pages (the spelling may be wrong).

Names on a line marked "(checked)" are never flagged: the curator knows them.

Counting is plain text matching, free and repeatable as the corpus grows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from pipeline.context import CHECKED_MARK_RE
from pipeline.transcription import read_frontmatter

BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")


@dataclass(frozen=True)
class Name:
    name: str
    listed_only: bool  # from a comma-separated list line, not its own entry
    checked: bool = False  # on a line marked "(checked)"


@dataclass(frozen=True)
class Tally:
    name: Name
    pages: int
    uncertain: int

    @property
    def flag(self) -> str | None:
        if self.name.checked:
            return None
        if self.pages == 0:
            return "not on any page as spelled"
        if self.uncertain:
            return f"read uncertainly on {self.uncertain} of {self.pages} page(s)"
        if self.pages == 1 and self.name.listed_only:
            return "one page only, in a list"
        return None


def people_section(context: str) -> list[str]:
    lines, inside = [], False
    for line in context.splitlines():
        if line.startswith("## "):
            inside = line.strip().lower() == "## people"
            continue
        if inside and line.lstrip().startswith("- "):
            lines.append(line.lstrip()[2:])
    return lines


def _clean(name: str) -> str:
    name = re.sub(r"\(.*?\)", "", name)
    name = re.sub(r"\[|\?\]|\]", "", name)
    return name.strip(" .,;:\"'")


def names_in(context: str) -> list[Name]:
    names: list[Name] = []
    for line in people_section(context):
        checked = bool(CHECKED_MARK_RE.search(line))
        bold = BOLD_RE.findall(line)
        if bold:
            for b in bold:
                names += [Name(_clean(n), False, checked) for n in b.split("/") if _clean(n)]
        elif ":" in line:
            items = re.sub(r"\(.*?\)", "", line.split(":", 1)[1])
            for item in re.split(r",|/|\band\b", items):
                if _clean(item):
                    names.append(Name(_clean(item), True, checked))
    seen, unique = set(), []
    for n in names:
        if len(n.name) > 1 and n.name.lower() not in seen:  # an initial matches anything
            seen.add(n.name.lower())
            unique.append(n)
    return unique


def _page_texts(transcriptions: Path) -> list[str]:
    texts = []
    for path in sorted(transcriptions.glob("*/*.md")):
        if read_frontmatter(path).get("incidental"):
            continue
        texts.append(path.read_text().split("\n---\n", 1)[-1])
    return texts


def tally(names: list[Name], transcriptions: Path) -> list[Tally]:
    texts = _page_texts(transcriptions)
    out = []
    for n in names:
        words = r"\s+".join(re.escape(w) for w in n.name.split())
        anywhere = re.compile(rf"\b{words}\b", re.IGNORECASE)
        doubtful = re.compile(rf"\[[^\[\]]*\b{words}\b[^\[\]]*\?\]", re.IGNORECASE)
        pages = sum(1 for t in texts if anywhere.search(t))
        uncertain = sum(1 for t in texts if doubtful.search(t))
        out.append(Tally(n, pages, uncertain))
    return out


def report(tallies: list[Tally]) -> str:
    flagged = [t for t in tallies if t.flag]
    fine = [t for t in tallies if not t.flag]
    lines = [f"Worth a look ({len(flagged)}):"]
    lines += [f"  {t.name.name}: {t.flag}" for t in flagged] or ["  none"]
    lines.append(f"Backed up by the pages ({len(fine)}):")
    lines += [f"  {t.name.name}: {t.pages} page(s)" for t in fine] or ["  none"]
    return "\n".join(lines)
