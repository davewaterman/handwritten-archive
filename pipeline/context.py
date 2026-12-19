"""Context for transcription: `data/context.md`.

A short, hand-checked file of the people, places, topics and writing habits
that recur in his pages. It is sent (cached) with every transcription
call so the model recognises names and terms in hard handwriting.

`archive context --suggest` drafts an updated version from the transcriptions
so far into `data/context.suggested.md`. The curator reads it, corrects it, and
copies what's right into `data/context.md`. Nothing reaches `context.md` unchecked,
because a wrong name there would be read into unclear handwriting.
"""

from __future__ import annotations

import re
from pathlib import Path

import anthropic

from pipeline import usage
from pipeline.person import Person
from pipeline.transcription import read_frontmatter

SUGGEST_MODEL = "claude-sonnet-5-5"

SUGGEST_PROMPT = """\
Below are transcriptions of pages from a box of writings by {name} {surname}, \
being digitised for his family. A transcription model reads each new page, and \
a short context file helps it recognise the people, places and terms he writes \
about when his handwriting is hard to read.

Write that context file in Markdown, using exactly these sections:

# Context for transcription
(one or two sentences on who {name} was, as far as the pages show)

## People
One line each: **Name** (spelling variants or nicknames seen): who they are \
to him: son, daughter, sister, partner, friend, neighbour, \
doctor, and so on. Only the relationship, not events: not what he left them, \
what they said or what happened to them. Include family, friends, \
correspondents, and people he mentions more than in passing. People seen \
only in address or contact lists go in one comma-separated line at the end, \
names only.

## Places
One line each: the place and what it was to him (where he lived, a retreat), \
no events.

## Organisations and recurring topics
One line each: a church, an employer, a club, and so on, and his tie to them, no events.

## How he writes
Short bullets: how he writes dates, abbreviations he uses, how he signs off, \
anything else about his habits on the page that would help a transcriber.

Rules:
- Use only what the transcriptions show. Don't guess at relationships; write \
"relationship unclear" instead.
- Where a transcription marked a name as uncertain ([Elsie?]), say it is \
uncertain.
- Never cite page IDs: the file describes {name}, not particular pages.
- Keep it short: it is sent with every page. Aim for under 1,000 words.
- Text marked [other: …] or pages with author: other were written by someone \
else; people in them still count, but say so.
{existing}
Transcriptions:
{pages}"""


def load(path: Path) -> str | None:
    if not path.exists():
        return None
    text = path.read_text().strip()
    return text or None


def gather(transcriptions: Path) -> str:
    """Every non-incidental transcription, with its ID and author, oldest bundle first."""
    parts = []
    for f in sorted(transcriptions.glob("*/*.md")):
        fm = read_frontmatter(f)
        if fm.get("incidental"):
            continue
        body = f.read_text().split("\n---\n", 1)[1].strip()
        parts.append(f"<page id=\"{fm.get('id')}\" author=\"{fm.get('author', 'unknown')}\">\n{body}\n</page>")
    return "\n\n".join(parts)


def suggest(
    transcriptions: Path,
    existing: str | None,
    usage_file: Path,
    person: Person,
    client: anthropic.Anthropic | None = None,
    model: str = SUGGEST_MODEL,
) -> tuple[str, usage.Call]:
    pages = gather(transcriptions)
    if not pages:
        raise ValueError("no transcriptions to learn from yet")
    existing_part = (
        "\nThe current context file is below. Keep what is still right, correct what "
        "the pages contradict, and add what is new. Keep any lines marked "
        "(checked) unless the pages clearly contradict them.\n"
        f"<current_context>\n{existing}\n</current_context>\n"
        if existing else ""
    )
    client = client or anthropic.Anthropic()
    response = client.messages.create(
        model=model,
        max_tokens=16000,
        messages=[{
            "role": "user",
            "content": SUGGEST_PROMPT.format(name=person.name, surname=person.surname, existing=existing_part, pages=pages),
        }],
    )
    call = usage.Call.from_response("context", response)
    usage.append(usage_file, "context", [call])
    if response.stop_reason in ("refusal", "max_tokens"):
        raise RuntimeError(f"context suggestion stopped early ({response.stop_reason})")
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    return text + "\n", call


# "## Name spellings" in context.md: lines like "- Lindgen → Lindgren". The
# pipeline writes names with the family's spelling so search finds them, the one
# exception besides "Sat PM" to keeping his spelling (docs/how-it-works.md).
SPELLING_RE = re.compile(r"^-\s*(.+?)\s*(?:→|->)\s*(.+?)\s*$")


def spellings(context: str | None) -> dict[str, str]:
    out, inside = {}, False
    for line in (context or "").splitlines():
        if line.startswith("## "):
            inside = line.strip().lower() == "## name spellings"
            continue
        m = SPELLING_RE.match(line.strip()) if inside else None
        if m:
            out[m.group(1)] = m.group(2)
    return out


def correct(text: str, fixes: dict[str, str]) -> str:
    for wrong, right in fixes.items():
        text = re.sub(rf"\b{re.escape(wrong)}\b", right, text)
    return text


# The curator's mark on a line of context.md, "(checked)" or "(checked by Jo)". It tells the pipeline which
# names have been checked; it is never sent to a model that writes for readers.
CHECKED_MARK_RE = re.compile(r"\s*\(checked(?: by [^)]*)?\)", re.IGNORECASE)


def without_marks(context: str) -> str:
    """context.md as background for the guide or the overview: no review markers."""
    return CHECKED_MARK_RE.sub("", context)
