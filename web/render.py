"""A transcription's text as HTML: his words plain, everything else visibly set apart."""

from __future__ import annotations

import re

from markupsafe import Markup, escape

from pipeline.transcription import OTHER_RE

# Applied to text already escaped, so the only tags in the result are these.
STRUCK_RE = re.compile(r"~~(.+?)~~", re.DOTALL)
# Our descriptions. `[margin: …]` and `[handwritten: …]` hold his own words, so stay plain.
NOTE_RE = re.compile(
    r"\[(?:diagram|drawing|incidental|scratch)\b[^\[\]]*(?:\[[^\[\]]*\][^\[\]]*)*\]"
)
GUESS_RE = re.compile(r"\[[^\[\]:]+\?\]|\[illegible\]")


def _inline(text: str) -> str:
    html = str(escape(text))
    html = GUESS_RE.sub(lambda m: f'<span class="guess">{m[0]}</span>', html)
    html = NOTE_RE.sub(lambda m: f'<span class="note">{m[0]}</span>', html)
    return STRUCK_RE.sub(r"<del>\1</del>", html)


def _block(text: str) -> str:
    text = text.strip("\n")
    return f'<div class="text">{_inline(text)}</div>' if text.strip() else ""


def _other(who: str, text: str, name: str) -> str:
    # The transcriber wasn't always sure, and calling his own words someone else's is worse.
    unsure = who.lower().startswith(("unclear", "unknown"))
    label = f"{'Perhaps not' if unsure else 'Not'} {name}’s words"
    if who:
        label += f": {who}"
    return f'<blockquote class="other"><cite>{escape(label)}</cite>{_block(text)}</blockquote>'


def transcription(text: str, author: str | None, name: str) -> Markup:
    if author == "other" and not OTHER_RE.search(text):
        return Markup(_other("", text, name))
    out, pos = [], 0
    for m in OTHER_RE.finditer(text):
        out += [_block(text[pos : m.start()]), _other(m["who"].strip(), m["text"], name)]
        pos = m.end()
    out.append(_block(text[pos:]))
    return Markup("".join(out))


def first_words(text: str, limit: int = 110) -> str:
    """The start of a page, on one line, for a list of pages."""
    line = re.sub(r"\[/?other[^\]]*\]|~~.+?~~", " ", text, flags=re.DOTALL)
    line = " ".join(line.split())
    return line if len(line) <= limit else line[:limit].rsplit(" ", 1)[0] + "…"
