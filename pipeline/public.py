"""The public version's data: approved pages only, with their public text.

`archive public` builds it into `public/` in the site's folder, laid out like the family's
(pipeline/site.py), so the site can open either and never mix them:

    <site>/public/site.sqlite
    <site>/public/images/B3-S17-P1.jpg

A page is in it only if its verdict is public *now* (pipeline/vetting.py). Its text comes
straight from the transcription through the redactor (pipeline/redact.py), and its scan is
copied only where the redactor says it may be shown.

`check` then reads what was built as a stranger would, and lists anything that shouldn't be
there. It looks for names and contact details in its own way, not with the redactor's
patterns, so that a fault in one isn't repeated in the other. Nothing is published while it
has a complaint.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from pipeline import bundles as bundles_file
from pipeline import public_overview, vetting
from pipeline.config import Paths
from pipeline.ids import PageId, bundle_number, is_sample
from pipeline.initials import InitialsError, People, is_kin, load_found
from pipeline.person import Person
from pipeline.person import load as load_person
from pipeline.publish import PHOTO
from pipeline.redact import DESCRIBED_KINDS, Redactor
from pipeline.site import (DB_NAME, EMBED_CACHE, Embed, SiteError, SitePage, SiteReport,
                           web_image, write_index)
from pipeline.transcription import LABEL_JOIN, split

META = {"person", "maker", "overview", "context"}  # all the public index may say besides its pages


@dataclass
class PublicReport(SiteReport):
    not_ready: dict[str, str] = field(default_factory=dict)  # approved, but with no public text yet
    unvetted: int = 0
    redacted: int = 0
    scans: int = 0
    untitled: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)  # texts not approved as they are now


def _real_bundles(paths: Paths) -> list[str]:
    return sorted((b for b in bundles_file.load(paths.bundles_file) if not is_sample(b)),
                  key=bundle_number)


def _verdicts(paths: Paths, bundles: Iterable[str], person: Person) -> dict[str, str | None]:
    """Each page's verdict as things stand, in box order."""
    system = vetting.instructions(paths.rules_file, person)
    decisions = vetting.load_decisions(paths.decisions_file)
    found = {}
    for bundle in bundles:
        results = vetting.load_results(paths.vetting, bundle)
        for page in vetting.load_pages(paths, [bundle]):
            found[page.id] = vetting.verdict(page, results.get(page.id), system, decisions.get(page.id))
    return found


def _read(paths: Paths, pid: str) -> tuple[dict, str]:
    return split((paths.transcriptions / pid.split("-")[0] / f"{pid}.md").read_text())


def load_maker(path: Path) -> dict | None:
    """Who made the site, for its footer: `made_by` in publish.yaml, with a name and a url."""
    found = ((yaml.safe_load(path.read_text()) or {}) if path.exists() else {}).get("made_by")
    if found is None:
        return None
    if not isinstance(found, dict) or not found.get("name") \
            or not str(found.get("url") or "").startswith("https://"):
        raise SiteError(f"made_by in {path.name} needs a name, and a url that starts with https://")
    return {"name": str(found["name"]), "url": str(found["url"])}


def build(paths: Paths, out: Path, embed: Embed | None = None) -> PublicReport:
    if not paths.scans.is_dir():
        raise SiteError(f"{paths.scans} isn't there. Is the drive mounted, and ARCHIVE_FILES right?")
    if not paths.initials_file.exists():
        raise InitialsError(f"no {paths.initials_file.name} yet: run `archive initials` first")
    person = load_person(paths.person_file)
    maker = load_maker(paths.publish_file)
    redactor = Redactor(People.load(paths.initials_file), load_found(paths.names_found), person)
    known = bundles_file.load(paths.bundles_file)
    images = out / "images"
    images.mkdir(parents=True, exist_ok=True)
    report = PublicReport()
    pages: list[SitePage] = []
    for pid, verdict in _verdicts(paths, _real_bundles(paths), person).items():
        report.unvetted += verdict is None
        if verdict != "public":
            continue
        fm, text = _read(paths, pid)
        if why := redactor.ready(pid, fm, text):
            report.not_ready[pid] = why
            continue
        public = redactor.page(pid, fm, text)
        head = public.frontmatter
        if head.get("date_estimate") is not None:
            # The reasons in brackets can describe other pages, held-back ones included.
            head["date_estimate"] = str(head["date_estimate"]).split("(", 1)[0].strip() or None
        report.redacted += public.redacted
        image = web_image(paths, PageId.parse(pid), int(fm.get("rotation") or 0), images, report) \
            if head["show_scan"] else 0
        report.scans += bool(image)
        pages.append(SitePage(PageId.parse(pid), head, public.text, image))
    # A bundle with nothing public isn't mentioned at all.
    shown = list(dict.fromkeys(p.pid.bundle for p in pages))
    titles = {b: redactor.title(known[b] or {}) for b in shown}
    report.untitled = [b for b, title in titles.items() if title is None]
    meta = {"person": person.to_json()}
    if maker:
        meta["maker"] = json.dumps(maker, ensure_ascii=False)
    texts, report.waiting = public_overview.approved(paths)
    meta |= texts
    photo = paths.site / PHOTO
    if photo.exists():
        shutil.copy2(photo, out / PHOTO)
    else:
        (out / PHOTO).unlink(missing_ok=True)
    write_index(out, meta, list(titles.items()), pages, paths.site.parent / EMBED_CACHE, embed, report)
    report.total_bytes = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    return report


# --- The check before publishing ---

_LABEL = re.compile(r"\bperson [A-Z]{1,2}\b|\b(?:email|phone|address) removed\b")
_EMAIL = re.compile(r"[\w.+%'-]+\s?@\s?[\w-]+(?:\.[\w-]+)*\.(?:\s?(?:com|net|org|edu|gov|mil)\b|[A-Za-z]{2})",
                    re.IGNORECASE)
_PHONE = re.compile(r"(?<![\d$.])(?:\(\d{3}\)|\d{3})[\s./–-]{0,3}\d{3}[\s.–-]{1,3}\d{4}(?!\d)"
                    r"|(?<![\d$.–-])\d{3}[.–-]\d{4}(?![\d–-])")


def _plain(text: str) -> str:
    """The words alone: without our marks, line breaks or labels, which could hide a name."""
    text = re.sub(r"~~|[\[\]]|\?(?=\])", "", text.replace(LABEL_JOIN, " "))
    return _LABEL.sub("•", " ".join(text.split()).replace("’", "'"))


class _Names:
    """Finds private names, each where it counts as someone's."""

    def __init__(self, people: People, person: Person):
        kept = [*people.public, person.name, person.surname, person.full_name,
                f"{person.name} {person.surname}"]
        private: list[str] = []
        self._on_page: dict[str, list[str]] = {}
        for p in people.people:
            for name in p.names:
                if is_kin(name):
                    continue
                if name in p.only_on:
                    for pid in p.only_on[name]:
                        self._on_page.setdefault(pid, []).append(name)
                else:
                    private.append(name)
        self._kept = {_plain(n).casefold() for n in kept}
        self._anywhere = self._pattern([*private, *kept])
        self._any_case = self._pattern([*private, *kept], re.IGNORECASE)
        self._public = kept

    @staticmethod
    def _pattern(names: list[str], flags: int = 0) -> re.Pattern:
        # Longest first, so that a public figure's whole name is seen before a private part of it.
        forms = {f for n in names if (p := _plain(n)) for f in (p, p.upper())}
        return re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(forms, key=len, reverse=True)))
                          + r")(?!\w)", flags)

    def find(self, text: str, pid: str | None = None, any_case: bool = False) -> set[str]:
        plain = _plain(text)
        found = set((self._any_case if any_case else self._anywhere).findall(plain))
        if here := self._on_page.get(pid or ""):
            found |= set(self._pattern([*here, *self._public]).findall(plain))
        return {n for n in found if n.casefold() not in self._kept}


def check(paths: Paths, out: Path) -> list[str]:
    """What is wrong with the built public data, one line each. Empty if it may be published."""
    if not (out / DB_NAME).exists():
        return ["nothing is built yet"]
    person = load_person(paths.person_file)
    names = _Names(People.load(paths.initials_file), person)
    allowed = {pid for pid, v in _verdicts(paths, _real_bundles(paths), person).items() if v == "public"}
    wrong: list[str] = []

    def words(where: str, text: str | None, pid: str | None = None, any_case: bool = False) -> None:
        if not text:
            return
        if found := names.find(text, pid, any_case):
            wrong.append(f"{where}: has the private name {', '.join(sorted(found))}")
        plain = _plain(text)
        if _EMAIL.search(plain):
            wrong.append(f"{where}: has an email address")
        if _PHONE.search(plain):
            wrong.append(f"{where}: has a phone number")

    db = sqlite3.connect(f"{(out / DB_NAME).absolute().as_uri()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
        wrong += [f"the index has {key}, which isn't for the public" for key in sorted(set(meta) - META)]
        words("the subject's details", meta.get("person"))
        texts, _ = public_overview.approved(paths)
        for key in ("overview", "context"):
            if key in meta:
                words(f"the {key}", meta[key])
                if meta[key] != texts.get(key):
                    wrong.append(f"the {key}: isn't the text you approved")
                if public_overview.LABEL_RE.search(meta[key]):
                    wrong.append(f"the {key}: uses a label")
        with_scan = set()
        shown = set()
        for p in db.execute("SELECT * FROM pages"):
            pid = p["id"]
            shown.add(pid)
            if pid not in allowed:
                wrong.append(f"{pid}: isn't approved")
                continue
            words(pid, p["text"], pid)
            for value in (p["date_estimate"], p["page_number"]):
                words(pid, value, pid)
            for tag in json.loads(p["tags"]):
                words(f"{pid}'s tags", tag, pid, any_case=True)
            if p["image"]:
                with_scan.add(f"{pid}.jpg")
                fm, original = _read(paths, pid)
                if p["text"].strip() != original.strip() or fm.get("kind") in DESCRIBED_KINDS \
                        or fm.get("incidental"):
                    wrong.append(f"{pid}: has a scan that shows more than its text")
        if "overview" in meta or "context" in meta:
            wrong += [f"{pid}: is cited in the overview or background, but isn't a public page"
                      for pid in sorted(public_overview.cited(paths) - shown)]
        for table, column in (("page_search", "id"), ("passages", "page")):
            for row in db.execute(f"SELECT {column} AS pid, text FROM {table}"):
                if row["pid"] not in shown:
                    wrong.append(f"{row['pid']}: is in {table} but isn't a page")
                words(f"{row['pid']} in {table}", row["text"], row["pid"])
        for row in db.execute("SELECT id, tags FROM page_search"):
            words(f"{row['id']}'s tags in page_search", row["tags"], row["id"], any_case=True)
        for b in db.execute("SELECT id, title, (SELECT COUNT(*) FROM pages WHERE bundle = b.id) AS n "
                            "FROM bundles b"):
            words(f"{b['id']}'s title", b["title"], any_case=True)
            if not b["n"]:
                wrong.append(f"{b['id']}: is listed with no public page")
    finally:
        db.close()
    files = {f.name for f in (out / "images").iterdir()} if (out / "images").is_dir() else set()
    wrong += [f"images/{name}: is there but no page shows it" for name in sorted(files - with_scan)]
    wrong += [f"images/{name}: is missing" for name in sorted(with_scan - files)]
    return wrong
