"""The site's data: a SQLite index and the web copies.

`archive site` rebuilds it from the transcriptions, into a folder laid out as the
site reads it:

    <folder>/site.sqlite
    <folder>/images/B3-S17-P1.jpg
    <folder>/photo.webp      the homepage photo, put there by hand (not in git)

`pages` holds every page the family can read. The `indexed_pages` view is the only
thing search and the guide may read: it leaves out incidental and scratch pages, and
`page_search`, the keyword index, and `passages`, the guide's embedded pieces, hold
only those. A withheld page is in none of them, and has no web copy.

Embeddings are kept between builds in `<folder>/../site-embeddings.sqlite`, keyed by
the passage's text, so only new or changed passages are embedded again.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from pipeline import bundles as bundles_file
from pipeline.config import Paths
from pipeline.drive import display_name, web_copy
from pipeline.ids import PageId, bundle_number, is_sample
from pipeline.person import load as load_person
from pipeline.transcription import LABEL_JOIN, is_indexed, is_readable, split

DB_NAME = "site.sqlite"
EMBED_CACHE = "site-embeddings.sqlite"
EMBED_MODEL = "BAAI/bge-small-en-v1.5"  # the site embeds questions with the same model
EMBED_DIMS = 384
PASSAGE_WORDS = 150

# Turns passages into vectors, one per text. The real one is bge-small via fastembed.
Embed = Callable[[list[str]], list]

SCHEMA = """
CREATE TABLE bundles (id TEXT PRIMARY KEY, position INTEGER NOT NULL, title TEXT);
CREATE TABLE pages (
    id TEXT PRIMARY KEY,
    bundle TEXT NOT NULL REFERENCES bundles(id),
    sheet INTEGER NOT NULL,
    side INTEGER NOT NULL,
    position INTEGER NOT NULL,   -- box order, across all bundles
    author TEXT, kind TEXT, incidental INTEGER NOT NULL,
    date_estimate TEXT, page_number TEXT, tags TEXT NOT NULL,  -- JSON list
    year_from INTEGER, year_to INTEGER,  -- the years date_estimate allows, NULL if open
    text TEXT NOT NULL,
    image INTEGER NOT NULL,      -- mtime of the web copy, 0 if there is none
    indexed INTEGER NOT NULL
);
CREATE INDEX pages_by_bundle ON pages (bundle, position);
CREATE VIEW indexed_pages AS SELECT * FROM pages WHERE indexed = 1;
-- Keyword search, over indexed pages only: their words without our markup.
CREATE VIRTUAL TABLE page_search USING fts5(
    id UNINDEXED, text, tags, tokenize = 'porter unicode61'
);
-- The guide's passages: indexed pages cut into pieces, each with its embedding
-- (float32, normalised, EMBED_DIMS long).
CREATE TABLE passages (
    id INTEGER PRIMARY KEY, page TEXT NOT NULL, n INTEGER NOT NULL,
    text TEXT NOT NULL, vector BLOB NOT NULL
);
CREATE INDEX passages_by_page ON passages (page);
-- `person`: data/person.yaml, JSON (pipeline.person.Person).
-- `context`: data/context.md, background on his people and places for the guide.
-- `overview`: data/overview.md as the homepage shows it, JSON (pipeline.overview.homepage).
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class SiteError(Exception):
    pass


@dataclass(frozen=True)
class SitePage:
    """One page as the index will hold it."""

    pid: PageId
    frontmatter: dict
    text: str
    image: int  # mtime of its web copy, 0 if it has none


@dataclass
class SiteReport:
    bundles: int = 0
    pages: int = 0
    indexed: int = 0
    withheld: list[str] = field(default_factory=list)
    no_master: list[str] = field(default_factory=list)
    images_written: list[str] = field(default_factory=list)
    images_removed: list[str] = field(default_factory=list)
    total_bytes: int = 0
    passages: int = 0
    embedded: int = 0


def build(paths: Paths, out: Path, embed: Embed | None = None) -> SiteReport:
    if not paths.scans.is_dir():
        raise SiteError(f"{paths.scans} isn't there. Is the drive mounted, and ARCHIVE_FILES right?")
    images = out / "images"
    images.mkdir(parents=True, exist_ok=True)
    report = SiteReport()
    person = load_person(paths.person_file)
    known = bundles_file.load(paths.bundles_file)
    chosen = sorted((b for b in known if not is_sample(b)), key=bundle_number)

    meta = {"person": person.to_json()}
    if paths.context_file.exists():
        from pipeline.context import without_marks

        meta["context"] = without_marks(paths.context_file.read_text())
    if paths.overview_file.exists():
        from pipeline.overview import homepage

        meta["overview"] = json.dumps(homepage(paths.overview_file.read_text()))
    pages: list[SitePage] = []
    for bundle in chosen:
        files = [p for p in (paths.transcriptions / bundle).glob("*.md") if PageId.try_parse(p.stem)]
        for path in sorted(files, key=lambda p: PageId.parse(p.stem)):
            fm, text = split(path.read_text())
            pid = PageId.parse(path.stem)
            if not is_readable(fm):
                report.withheld.append(str(pid))
                continue
            image = web_image(paths, pid, int(fm.get("rotation") or 0), images, report)
            pages.append(SitePage(pid, fm, text, image))
    write_index(out, meta, [(b, display_name(known[b] or {})) for b in chosen], pages,
                paths.site.parent / EMBED_CACHE, embed, report)
    public = paths.public_site
    report.total_bytes = sum(f.stat().st_size for f in out.rglob("*")
                             if f.is_file() and public not in f.parents)
    return report


def write_index(out: Path, meta: dict[str, str], bundles: list[tuple[str, str | None]],
                pages: list[SitePage], cache: Path, embed: Embed | None, report: SiteReport) -> None:
    """Write the index in one go, then remove the web copies no page in it has.

    `bundles` are (ID, title), and `pages` the pages in box order."""
    tmp = out / f".{DB_NAME}.tmp"
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript(SCHEMA)
    db.executemany("INSERT INTO meta VALUES (?, ?)", meta.items())
    db.executemany("INSERT INTO bundles VALUES (?, ?, ?)",
                   [(b, n, title) for n, (b, title) in enumerate(bundles)])
    report.bundles = len(bundles)
    pieces: list[tuple[str, int, str]] = []
    for position, p in enumerate(pages, 1):
        pid, fm = p.pid, p.frontmatter
        indexed = is_indexed(fm)
        report.pages += 1
        report.indexed += indexed
        tags = [str(t) for t in fm.get("tags") or []]
        date = _str(fm.get("date_estimate"))
        db.execute(
            "INSERT INTO pages VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(pid), pid.bundle, pid.sheet, pid.page, position, fm.get("author"), fm.get("kind"),
             int(bool(fm.get("incidental"))), date,
             _str(fm.get("page_number")), json.dumps(tags), *years(date), p.text.strip("\n"),
             p.image, int(indexed)),
        )
        if indexed:
            words = search_text(p.text)
            db.execute("INSERT INTO page_search VALUES (?, ?, ?)",
                       (str(pid), join_labels(words), " ".join(tags)))
            pieces += [(str(pid), n, piece) for n, piece in enumerate(passages(words))]
    vectors = _vectors([p for _, _, p in pieces], cache, embed, report)
    db.executemany(
        "INSERT INTO passages (page, n, text, vector) VALUES (?, ?, ?, ?)",
        [(pid, n, p, v) for (pid, n, p), v in zip(pieces, vectors)],
    )
    report.passages = len(pieces)
    db.commit()
    db.close()
    os.replace(tmp, out / DB_NAME)

    wanted = {f"{p.pid}.jpg" for p in pages if p.image}
    for f in sorted((out / "images").iterdir()):
        if f.is_file() and f.name not in wanted:
            f.unlink()
            if f.suffix == ".jpg":
                report.images_removed.append(f.stem)


# Our markup, dropped from the search text: other people's passages are marked by
# labels, and a word in brackets is one of ours ("handwritten", "margin").
_MARKER_RE = re.compile(r"\[/?other\b[^\]]*\]|\[(?:handwritten(?: margin)?|margin|insert|typed|printed|circled|diagram|drawing):\s*|~~")
# What the public text has in place of a name or a contact detail (pipeline/redact.py).
_LABEL_RE = re.compile(r"\[(person) ([A-Z]+\??)\]|\[(email|phone|address) (removed)\]")
_YEAR_RE = re.compile(r"\b(19[0-9]{2}|20[0-9]{2})(s?)\b")


def search_text(text: str) -> str:
    """A page's words for keyword search, without our markers."""
    return _MARKER_RE.sub(" ", text)


def join_labels(text: str) -> str:
    """The search text with each label as one word, so that a search for "person" finds
    the word and not every page with a label on it. web/search.py puts the space back."""
    return _LABEL_RE.sub(lambda m: "[" + LABEL_JOIN.join(filter(None, m.groups())) + "]", text)


def passages(text: str, words: int = PASSAGE_WORDS) -> list[str]:
    """A page's text cut into pieces of about `words` words, at paragraph breaks where
    it can: what the guide's retrieval compares a question with."""
    paras = [" ".join(p.split()) for p in re.split(r"\n\s*\n", text)]
    out: list[str] = []
    current: list[str] = []
    for para in filter(None, paras):
        split = para.split()
        while len(split) > words:  # an overlong paragraph is cut where it must be
            if current:
                out.append(" ".join(current))
                current = []
            out.append(" ".join(split[:words]))
            split = split[words:]
        if current and len(current) + len(split) > words:
            out.append(" ".join(current))
            current = []
        current += split
    if current:
        out.append(" ".join(current))
    return out


def _vectors(texts: list[str], cache_path: Path, embed: Embed | None,
             report: SiteReport) -> list[bytes]:
    """Each text's embedding as float32 bytes, from the cache or newly made."""
    cache = sqlite3.connect(cache_path)
    cache.execute("CREATE TABLE IF NOT EXISTS vectors (model TEXT, hash TEXT, vector BLOB, "
                  "PRIMARY KEY (model, hash))")
    keys = [hashlib.sha256(t.encode()).hexdigest() for t in texts]
    known = dict(cache.execute("SELECT hash, vector FROM vectors WHERE model = ?", (EMBED_MODEL,)))
    todo = sorted({k: t for k, t in zip(keys, texts) if k not in known}.items())
    if todo:
        embed = embed or _fastembed()
        for start in range(0, len(todo), 256):
            batch = todo[start : start + 256]
            made = embed([t for _, t in batch])
            rows = [(EMBED_MODEL, k, _unit(v)) for (k, _), v in zip(batch, made)]
            cache.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?, ?)", rows)
            cache.commit()
            known.update((k, v) for _, k, v in rows)
        report.embedded = len(todo)
    cache.close()
    return [known[k] for k in keys]


def _unit(vector) -> bytes:
    v = np.asarray(vector, dtype=np.float32)
    if v.shape != (EMBED_DIMS,):
        raise SiteError(f"an embedding has shape {v.shape}, expected ({EMBED_DIMS},)")
    return (v / (np.linalg.norm(v) or 1.0)).tobytes()


def _fastembed() -> Embed:
    from fastembed import TextEmbedding

    model = TextEmbedding(EMBED_MODEL)
    return lambda texts: list(model.passage_embed(texts))


def years(date_estimate: str | None) -> tuple[int | None, int | None]:
    """The years a date estimate allows: "2009 (dated…)" is 2009, "2010s" 2010–2019,
    "after 2007" 2007 onward. Only the part before any reasons in brackets counts."""
    if not date_estimate:
        return None, None
    head = date_estimate.split("(", 1)[0]
    found = _YEAR_RE.findall(head) or _YEAR_RE.findall(date_estimate)[:1]
    if not found:
        return None, None
    lows = [int(y) for y, _ in found]
    highs = [int(y) + (9 if decade else 0) for y, decade in found]
    low, high = min(lows), max(highs)
    words = head.lower()
    if "after" in words or "or later" in words:
        return low, None
    if "before" in words:
        return None, high
    return low, high


def _str(value: object) -> str | None:
    return None if value is None else str(value)


def web_image(paths: Paths, pid: PageId, rotation: int, images: Path, report: SiteReport) -> int:
    """Make the page's web copy if it's missing or out of date. Its mtime, or 0 without a master.

    The rotation is kept in a marker beside it, so a corrected one redoes the copy.
    """
    master = paths.scans / pid.bundle / f"{pid}.jpg"
    if not master.exists():
        report.no_master.append(str(pid))
        return 0
    jpg = images / f"{pid}.jpg"
    turned = images.parent / "rotations" / str(pid)
    stale = (
        not jpg.exists()
        or master.stat().st_mtime > jpg.stat().st_mtime
        or not turned.exists()
        or turned.read_text() != str(rotation)
    )
    if stale:
        tmp = images / f".{pid}.tmp"
        tmp.write_bytes(web_copy(master, rotation))
        os.replace(tmp, jpg)
        turned.parent.mkdir(exist_ok=True)
        turned.write_text(str(rotation))
        report.images_written.append(str(pid))
    return int(jpg.stat().st_mtime)
