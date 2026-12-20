"""Keyword search over indexed pages, with filters on bundle, tag and year.

It reads only `page_search` and `indexed_pages` (pipeline/site.py), so an incidental,
scratch or withheld page can never be a result. The guide builds on it.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field

from markupsafe import Markup, escape

from pipeline.transcription import LABEL_JOIN
from web import render

PER_PAGE = 30
# Marks the snippet's matches before escaping; characters no transcription holds.
_OPEN, _CLOSE = "\x02", "\x03"
_TERM_RE = re.compile(r'"([^"]+)"|(\S+)')


@dataclass
class Filters:
    bundle: str | None = None
    tag: str | None = None
    year_from: int | None = None
    year_to: int | None = None

    def any(self) -> bool:
        return any(v is not None for v in (self.bundle, self.tag, self.year_from, self.year_to))


@dataclass
class Results:
    total: int = 0
    hits: list[dict] = field(default_factory=list)


def fts_query(q: str) -> str | None:
    """The words someone typed as an FTS5 query: every word must be there, a "quoted
    phrase" as written. Each is quoted, so FTS5's own syntax can't be typed by mistake."""
    terms = []
    for phrase, word in _TERM_RE.findall(q):
        words = " ".join(re.findall(r"\w+", phrase or word))
        if words:
            terms.append('"' + words + '"')
    return " ".join(terms) or None


def search(db: sqlite3.Connection, q: str, filters: Filters, offset: int = 0,
           limit: int | None = None) -> Results:
    """Matching indexed pages, best match first; with no words, every page the filters
    allow, in box order."""
    limit = PER_PAGE if limit is None else limit
    where, values = [], []
    if filters.bundle:
        where.append("p.bundle = ?")
        values.append(filters.bundle)
    if filters.tag:
        where.append("EXISTS (SELECT 1 FROM json_each(p.tags) t WHERE lower(t.value) = lower(?))")
        values.append(filters.tag)
    # A page is in range if the years its date allows overlap the range asked for.
    # Undated pages are left out once a year is asked for.
    if filters.year_from is not None:
        where.append("p.year_from IS NOT NULL OR p.year_to IS NOT NULL")
        where.append("coalesce(p.year_to, 9999) >= ?")
        values.append(filters.year_from)
    if filters.year_to is not None:
        where.append("p.year_from IS NOT NULL OR p.year_to IS NOT NULL")
        where.append("coalesce(p.year_from, 0) <= ?")
        values.append(filters.year_to)
    match = fts_query(q)
    if match:
        base = "FROM page_search s JOIN indexed_pages p ON p.id = s.id WHERE page_search MATCH ?"
        values = [match, *values]
        order = "ORDER BY bm25(page_search, 0, 1.0, 2.0), p.position"
        snippet = f"snippet(page_search, 1, '{_OPEN}', '{_CLOSE}', '…', 28)"
    elif filters.any():
        base = "FROM indexed_pages p WHERE 1"
        order = "ORDER BY p.position"
        snippet = "NULL"
    else:
        return Results()
    cond = "".join(f" AND ({w})" for w in where)
    try:
        total = db.execute(f"SELECT COUNT(*) {base}{cond}", values).fetchone()[0]
        rows = db.execute(
            f"SELECT p.id, p.bundle, p.date_estimate, p.tags, p.text, p.author, "
            f"{snippet} AS snippet {base}{cond} {order} LIMIT ? OFFSET ?",
            [*values, limit, offset],
        ).fetchall()
    except sqlite3.OperationalError:
        return Results()
    hits = []
    for r in rows:
        r = dict(r)
        hits.append({
            "id": r["id"], "bundle": r["bundle"], "date": r["date_estimate"],
            "tags": json.loads(r["tags"]), "author": r["author"],
            "snippet": highlight(r["snippet"]) if r["snippet"] else render.first_words(r["text"], 220),
        })
    return Results(total, hits)


def highlight(snippet: str) -> Markup:
    """A snippet as HTML: escaped, with its matches in <mark>."""
    html = str(escape(" ".join(snippet.replace(LABEL_JOIN, " ").split())))
    return Markup(html.replace(_OPEN, "<mark>").replace(_CLOSE, "</mark>"))


def bundles(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return db.execute("SELECT id, title FROM bundles ORDER BY position").fetchall()


def tags(db: sqlite3.Connection) -> list[str]:
    """Tags of indexed pages, most used first."""
    return [r[0] for r in db.execute(
        "SELECT lower(t.value) AS tag FROM indexed_pages p, json_each(p.tags) t "
        "GROUP BY tag ORDER BY COUNT(*) DESC, tag"
    )]
