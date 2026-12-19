"""A page's public text: private people as initials, contact details removed.

`archive redact` writes every page's public text to `redacted/` in the files folder, laid
out like the transcriptions. That folder is rebuilt from the writings and `initials.yaml`,
so it is never edited, and it holds every page: whether a page may be public is decided
elsewhere. Each page's frontmatter records:

- `redacted`: something was replaced or removed;
- `show_scan`: the scan may be shown. False for a redacted page, and for one that is
  described and not transcribed, since its scan may name people its text doesn't.

No model is involved, so the result is the same each time. A page with no current reading
for names, or with a name that isn't on the list, gets no public text.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from pipeline import bundles as bundles_file
from pipeline.config import Paths
from pipeline.drive import display_name
from pipeline.initials import BundleFound, InitialsError, People, is_kin, load_found, make_page, one_line, pages, spread
from pipeline.person import Person
from pipeline.person import load as load_person
from pipeline.transcription import split

REMOVED = {"email": "[email removed]", "phone": "[phone removed]", "address": "[address removed]"}
DESCRIBED_KINDS = ("diagram", "drawing", "scratch")

# A word's edge; an underscore is one, since he divides entries with them.
START, END = r"(?<![^\W_])", r"(?![^\W_])"

# The end of a doubtful reading that began inside the name: "Edith [Ashby?]".
CLOSING = r"(?:\?\])?"

_PART = r"(?:\[[^\[\]\s]*\]|[\w.+%-])+"  # a part of it may be a doubtful reading: [jdoe?]@aol.com
EMAIL_RE = re.compile(rf"{_PART}\s?@\s?(?:\[[^\[\]\s]*\]|[\w-])+(?:\.[\w-]+)*"
                      # Printed emails run on: "jdoe@aol.comHide".
                      r"\.(?:com|net|org|edu|gov|mil|[A-Za-z]{2,6}\b)")
PHONE_RE = re.compile(
    r"(?<![\w$.,-])(?:\+?1[ .-])?"
    r"(?:(?:\(\d{3}\)\s?|\d{3}\s?[ .\-/–]\s?)\d{3}\s?[ .\-–]?\s?\d{4}|\d{3}\s?[.\-–]\s?\d{4})(?![\w-])")
ADDRESS_RE = re.compile(
    r"(?<![\w$.-])(?:\d{1,5}[A-Za-z]?\s+(?:[NSEW]{1,2}\.?\s+|North\s+|South\s+|East\s+|West\s+)?"
    r"(?:(?:[A-Z][\w'’]*|\d+(?:st|nd|rd|th))\s+){1,3}"
    r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Court|Ct|Circle|Cir|Place|Pl|"
    r"Terrace|Parkway|Pkwy|Highway|Hwy|Pike|Trail|Way)\b\.?"
    r"(?:,?\s+(?:(?:Apt|Apartment|Unit|Suite|Ste)\b\.?\s*#?|#)\s*\w+)?"
    r"|P\.?\s?O\.?\s+Box\s+\d+)")


def _with_marks(matched: str, shown: str) -> str:
    """What replaces `matched`, keeping a mark that began before it or ends after it:
    "[Edith?] Ashby" was matched from "Edith", so its bracket still has to be closed."""
    opened = matched.count("[") - matched.count("]")
    if opened:
        shown = "[" + shown if opened > 0 else shown + "?]"
    if matched.count("~~") % 2:
        shown = shown + "~~" if re.search(r"\S~~", matched) else "~~" + shown
    return shown


@dataclass(frozen=True)
class PublicPage:
    frontmatter: dict
    text: str

    @property
    def redacted(self) -> bool:
        return self.frontmatter["redacted"]


class Redactor:
    def __init__(self, people: People, found: dict[str, BundleFound], subject: Person):
        self.known = people.known()
        self.found = found
        # Written form → what stands for it. A public figure's stands for itself, so that
        # a private name inside it isn't replaced.
        self._anywhere = {one_line(n): one_line(n) for n in people.public}
        self._on_page: dict[str, dict[str, str]] = {}
        for p in reversed(people.people):  # a name two people share goes to the first listed
            for name in p.names:
                if name in p.only_on:
                    for pid in p.only_on[name]:
                        self._on_page.setdefault(pid, {})[one_line(name)] = p.shown
                else:
                    self._anywhere[one_line(name)] = p.shown
        # The subject keeps his name, and a surname alone is as likely his as a relative's.
        for name in (subject.name, subject.surname, f"{subject.name} {subject.surname}", subject.full_name):
            self._anywhere[one_line(name)] = one_line(name)
        names = {*self._anywhere, *(n for here in self._on_page.values() for n in here)}
        forms = sorted(names | {n.upper() for n in names}, key=len, reverse=True)
        body = "|".join(spread(n) for n in forms)
        self._names = re.compile(f"{START}(?:{body}){END}{CLOSING}") if forms else None
        self._names_any_case = re.compile(f"{START}(?:{body}){END}{CLOSING}", re.IGNORECASE) if forms else None
        self._details: dict[str, dict[str, str]] = {}
        self._everywhere: dict[str, str] = {}
        for d in (d for b in found.values() for d in b.details):
            self._details.setdefault(d["page"], {})[one_line(d["text"])] = d["kind"]
            # An address found on one page is removed from every page it is on.
            if len(d["text"]) >= 8 and re.search(r"[\d@]", d["text"]):
                self._everywhere[one_line(d["text"])] = d["kind"]
        # The name before the @ is an address too, if it has a private name in it: "edithashby".
        private = {w.casefold() for p in people.people for n in p.names
                   for w in re.findall(r"[^\W\d_]{5,}", n)}
        for text, kind in list(self._everywhere.items()):
            user = text.split("@")[0].strip()
            if kind == "email" and "@" in text and " " not in user and user.casefold() not in private \
                    and len(user) >= 8 and any(n in user.casefold() for n in private):
                self._everywhere[user] = kind
        self._everywhere_re = self._detail_re(self._everywhere)

    @staticmethod
    def _detail_re(texts) -> re.Pattern | None:
        longest = sorted(texts, key=len, reverse=True)
        return re.compile("|".join(f"{START}{spread(t)}{END}" if t[0].isalnum() and t[-1].isalnum()
                                   else spread(t) for t in longest)) if longest else None

    def ready(self, pid: str, fm: dict, text: str) -> str | None:
        """Why the page can't be given public text yet, or None."""
        found = self.found.get(pid.split("-")[0])
        page = make_page(pid, fm, text)
        if found is None or found.pages.get(pid) != page.fingerprint:
            return "not read for names since it last changed"
        missing = sorted({n["text"] for n in found.names
                          if n["page"] == pid and n["text"].casefold() not in self.known
                          and not is_kin(n["text"])})
        return f"not on the list: {', '.join(missing)}" if missing else None

    def redact(self, text: str, pid: str | None = None, any_case: bool = False) -> str:
        """`text` with names as initials and contact details removed. With a page ID, names
        that count on that page only are replaced too."""
        out = self._remove_details(text, pid)
        if self._names is None:
            return out
        tables = (self._on_page.get(pid or "", {}), self._anywhere)
        if any_case:
            tables = tuple({n.casefold(): s for n, s in t.items()} for t in tables)

        pattern = self._names_any_case if any_case else self._names

        def look_up(written: str) -> str | None:
            words = one_line(written)
            for table in tables:
                if any_case:
                    shown = table.get(words.casefold())
                else:  # as written, or the whole name in capitals
                    shown = table.get(words) or (words.isupper() and self._capitals(table).get(words))
                if shown:
                    return written if shown.casefold() == words.casefold() else _with_marks(written, shown)
            return None

        def initials(m: re.Match) -> str:
            whole = m[0]
            if (shown := look_up(whole)) is not None:
                return shown
            # The longest form isn't anyone's on this page, but a shorter one inside it may
            # be: "Ed." is someone elsewhere, and "Ed" is someone here.
            for end in range(len(whole) - 1, 0, -1):
                if re.match(r"[^\W_]{2}", whole[end - 1 : end + 1]):
                    continue  # not a word's end
                if (shown := look_up(whole[:end])) is not None:
                    return shown + pattern.sub(initials, whole[end:])
            first = re.match(r"[^\W_]+|.", whole, re.DOTALL).end()
            return whole[:first] + pattern.sub(initials, whole[first:])

        return pattern.sub(initials, out)

    def _capitals(self, table: dict[str, str]) -> dict[str, str]:
        if table is not self._anywhere:
            return {n.upper(): s for n, s in table.items()}
        if not hasattr(self, "_anywhere_capitals"):
            self._anywhere_capitals = self._capitals(dict(table))
        return self._anywhere_capitals

    def _remove_details(self, text: str, pid: str | None) -> str:
        here = self._details.get(pid or "", {})
        out = EMAIL_RE.sub(REMOVED["email"], text)
        for pattern, kinds in ((self._detail_re(here), here), (self._everywhere_re, self._everywhere)):
            if pattern:
                out = pattern.sub(lambda m: _with_marks(
                    m[0], REMOVED[kinds.get(one_line(m[0]), "address")]), out)
        out = ADDRESS_RE.sub(REMOVED["address"], out)
        return PHONE_RE.sub(REMOVED["phone"], out)

    def page(self, pid: str, fm: dict, text: str) -> PublicPage:
        new = dict(fm)
        new["tags"] = [self.redact(str(t), pid, any_case=True) for t in fm.get("tags") or []]
        for key in ("date_estimate", "page_number"):
            if fm.get(key) is not None:
                new[key] = self.redact(str(fm[key]), pid)
        body = self.redact(text, pid)
        redacted = (body != text or new["tags"] != [str(t) for t in fm.get("tags") or []]
                    or any(new.get(k) != str(fm[k]) for k in ("date_estimate", "page_number")
                           if fm.get(k) is not None))
        described = bool(fm.get("incidental")) or fm.get("kind") in DESCRIBED_KINDS
        new["redacted"] = redacted
        new["show_scan"] = not redacted and not described
        return PublicPage(new, body)


@dataclass
class RedactReport:
    pages: int = 0
    redacted: int = 0
    scans_off: int = 0
    not_ready: dict[str, str] = field(default_factory=dict)


def build(paths: Paths) -> RedactReport:
    """Rebuild `redacted/`: every page's public text, and the bundles' public titles."""
    if not paths.initials_file.exists():
        raise InitialsError(f"no {paths.initials_file.name} yet: run `archive initials` first")
    redactor = Redactor(People.load(paths.initials_file), load_found(paths.names_found),
                        load_person(paths.person_file))
    report = RedactReport()
    out = paths.redacted
    tmp = out.with_name(f".{out.name}.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    titles = {}
    for bundle, details in bundles_file.load(paths.bundles_file).items():
        folder = paths.transcriptions / bundle
        if bundle.startswith("X") or not folder.is_dir():
            continue
        title = display_name(details or {})
        titles[bundle] = {"title": redactor.redact(title, any_case=True) if title else None}
        (tmp / "transcriptions" / bundle).mkdir(parents=True)
        for p in pages(paths.transcriptions, bundle):
            fm, text = split((folder / f"{p.id}.md").read_text())
            why = redactor.ready(p.id, fm, text)
            if why:
                report.not_ready[p.id] = why
                continue
            public = redactor.page(p.id, fm, text)
            head = yaml.safe_dump(public.frontmatter, sort_keys=False, allow_unicode=True,
                                  default_flow_style=None)
            (tmp / "transcriptions" / bundle / f"{p.id}.md").write_text(f"---\n{head}---\n{public.text}")
            report.pages += 1
            report.redacted += public.redacted
            report.scans_off += not public.frontmatter["show_scan"]
    (tmp / "bundles.yaml").write_text(yaml.safe_dump(titles, sort_keys=False, allow_unicode=True))
    shutil.rmtree(out, ignore_errors=True)
    tmp.rename(out)
    return report
