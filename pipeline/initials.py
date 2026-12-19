"""Who is named in the writings, and the initials that stand for them in public.

`archive initials` works in two steps, both kept with the private data:

1. **Find.** Every page goes to two models, which list the people named on it and the
   contact details, each exactly as written. Whatever either finds is kept: on a trial
   bundle each missed about one name in twenty that the other saw. Saved as `names-found/<bundle>.json` with
   a fingerprint of each page, so a rerun only reads new or changed pages.
2. **Draft.** The names are grouped into people in `initials.yaml`, which the curator
   corrects. What is already in it is never changed, only added to.

    people:
    - name: Edith Ashby
      initials: EA             # null: not known. Her first letter is used until it's filled in
      also: [Edith, Edie]      # every other way she is written
      only_on:                 # a name that is also a word, or someone else's name, counts
        Edie: [B2-S1-P1]       # as hers on these pages only
    public:                    # public figures, who keep their names
    - Johnny Cash

`pipeline/redact.py` uses both to make each page's public text.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import anthropic
import yaml
from pydantic import BaseModel, ValidationError

from pipeline import usage
from pipeline.ids import PageId, bundle_number, is_bundle_id, is_sample
from pipeline.person import Person
from pipeline.transcription import is_readable, split

FIND_MODELS = ("claude-sonnet-5-5", "claude-haiku-5-5")  # the first one's reading of who is who wins
DRAFT_MODEL = "claude-sonnet-5-5"
PART_CHARS = 30_000  # of page text per call: short enough that no name is skimmed over
AT_ONCE = 12
MAX_TOKENS = 64_000
DRAFT_AT_ONCE = 350  # names grouped in one call

FIND_PROMPT = """\
These are pages from the writings of {name} {surname} ({years}). His family is \
making a public version in which every private person's name becomes initials and \
contact details are removed. List everything that has to be found. A name you miss \
is published, so read every line, including email headers, signatures, lists, \
crossed-out words (~~like this~~), notes in brackets, and each page's tags and date.

Background on {name} and the people in his life:
<context>
{context}
</context>

names: every person named, including one named only by a first name, nickname, \
surname or title and surname ("Dr. Lee"), and a family named by its surname.
- text: the name exactly as written on the page, with its spelling and capitals, and \
without a possessive 's. If a page writes someone in two ways, give both. Leave out \
the marks of a doubtful reading: [Edith?] is Edith.
- who: the person's fullest name, if this page or the background makes it clear; \
otherwise the name as written. Add a few words only to tell apart two people of the \
same name.
- public: true only for someone known to the public at large (an author, musician, \
politician, broadcaster), a historical or religious figure, or a fictional character. \
When unsure, false.
- pages: the IDs of the pages it is written on in that form.
Leave out {name} {surname} himself, under any form of his name. Leave out places, \
organisations and products named after people.

details: every email address, phone number and street address (a house number and \
street, a PO box, a named building with a unit number), including {name}'s own and \
those of businesses. Towns, states and bare street names don't count.
- text: exactly as written, from its first character to its last.
- kind: email, phone or address.
- page: the page ID.

<pages>
{pages}
</pages>"""

DRAFT_PROMPT = """\
Below are the names found in the writings of {name} {surname} ({years}), each with a \
number, how it was written, who the reader took it to be, and how many pages it is \
on. Group them into people, so that each person can be given one set of initials.

Background on {name} and the people in his life:
<context>
{context}
</context>
{listed}
For each person:
- name: their fullest name as the list or the background gives it, without titles \
like Dr. or Mrs. For a family named only by a surname, the surname.
- items: the numbers of every entry that means them: nicknames, misspellings, \
first name alone, married and birth names.
- public: true only for someone known to the public at large, a historical or \
religious figure, or a fictional character. When unsure, false.

Put every number in exactly one person. Join two entries only when they are clearly \
the same person; a first name alone goes with a fuller name only if the reader or the \
background says so, or if that person is plainly the only one of that name.

<names>
{names}
</names>"""

LISTED_PART = """
These people are on the list already. If an entry means one of them, use exactly \
this name:
<listed>
{names}
</listed>
"""


class InitialsError(Exception):
    pass


# ---- the model's answers ----

class FoundName(BaseModel):
    text: str
    who: str
    public: bool
    pages: list[str]


class FoundDetail(BaseModel):
    text: str
    kind: Literal["email", "phone", "address"]
    page: str


class Found(BaseModel):
    names: list[FoundName]
    details: list[FoundDetail]


class DraftPerson(BaseModel):
    name: str
    items: list[int]
    public: bool


class Draft(BaseModel):
    people: list[DraftPerson]


# ---- reading the pages ----

@dataclass
class Page:
    id: str
    date: str
    tags: list[str]
    text: str

    @property
    def fingerprint(self) -> str:
        whole = "\0".join([self.date, *self.tags, "", self.text])
        return hashlib.sha256(whole.encode()).hexdigest()[:16]

    @property
    def everything(self) -> str:
        return "\n".join([self.date, ", ".join(self.tags), self.text])


def make_page(pid: str, fm: dict, text: str) -> Page:
    return Page(pid, str(fm.get("date_estimate") or ""), [str(t) for t in fm.get("tags") or []],
                text.strip())


def bundles(transcriptions: Path) -> list[str]:
    """The real bundles, in box order."""
    return sorted((d.name for d in transcriptions.iterdir()
                   if d.is_dir() and is_bundle_id(d.name) and not is_sample(d.name)),
                  key=bundle_number)


def pages(transcriptions: Path, bundle: str) -> list[Page]:
    """Every page that isn't withheld: an incidental one has a description, which can name people."""
    files = [f for f in (transcriptions / bundle).glob("*.md") if PageId.try_parse(f.stem)]
    out = []
    for f in sorted(files, key=lambda f: PageId.parse(f.stem)):
        fm, text = split(f.read_text())
        if is_readable(fm):
            out.append(make_page(f.stem, fm, text))
    return out


def parts(some: list[Page], limit: int = PART_CHARS) -> list[list[Page]]:
    out: list[list[Page]] = []
    size = 0
    for p in some:
        if not out or size + len(p.everything) > limit:
            out.append([])
            size = 0
        out[-1].append(p)
        size += len(p.everything)
    return out


# ---- step 1: find ----

@dataclass
class BundleFound:
    """What was found in one bundle: `names-found/<bundle>.json`."""

    pages: dict[str, str] = field(default_factory=dict)  # page ID → its fingerprint when read
    names: list[dict] = field(default_factory=list)      # {text, who, public, page}
    details: list[dict] = field(default_factory=list)    # {text, kind, page}

    @classmethod
    def load(cls, path: Path) -> BundleFound:
        return cls(**json.loads(path.read_text())) if path.exists() else cls()

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(
            {"pages": self.pages, "names": self.names, "details": self.details},
            ensure_ascii=False, indent=1) + "\n")
        tmp.replace(path)

    def forget(self, ids: Iterable[str]) -> None:
        gone = set(ids)
        self.pages = {p: h for p, h in self.pages.items() if p not in gone}
        self.names = [n for n in self.names if n["page"] not in gone]
        self.details = [d for d in self.details if d["page"] not in gone]


def load_found(folder: Path) -> dict[str, BundleFound]:
    return {f.stem: BundleFound.load(f) for f in sorted(folder.glob("*.json"))}


# Between two words: a space or a line's end, and any of our marks there, as in
# "Edith [Ashby?]", "[Edith?] Ashby" and "~~Edith~~ Ashby".
BETWEEN = r"(?:\??\]|~~)?\s+(?:\[|~~)?"
MARKS_RE = re.compile(r"\[|\?\]|\]|~~")


def one_line(name: str) -> str:
    """A name as it is looked up: without line ends or our marks, and with plain apostrophes."""
    return " ".join(MARKS_RE.sub(" ", name).replace("’", "'").split())


def spread(name: str) -> str:
    """A pattern for a name or detail that may run over a line's end or have marks inside."""
    return BETWEEN.join(re.escape(w).replace("'", "['’]") for w in one_line(name).split())


def _ask(client, model: str, prompt: str, output, step: str, label: str, usage_file: Path):
    try:
        with client.messages.stream(
            model=model, max_tokens=MAX_TOKENS,
            messages=[{"role": "user", "content": prompt}], output_format=output,
        ) as stream:
            response = stream.get_final_message()
    except anthropic.APIError as e:
        raise InitialsError(f"{step} request failed for {label}: {e}") from e
    except ValidationError as e:  # cut off partway through its answer
        raise InitialsError(f"{step} gave a broken answer for {label}") from e
    call = usage.Call.from_response(step, response)
    usage.append(usage_file, label, [call])
    if response.stop_reason in ("refusal", "max_tokens") or response.parsed_output is None:
        raise InitialsError(f"{step} stopped early for {label} ({response.stop_reason})")
    return response.parsed_output, call.cost or 0.0


def find_in(some: list[Page], context: str, person: Person, usage_file: Path, client,
            models: tuple[str, ...] = FIND_MODELS) -> tuple[BundleFound, list[str], float]:
    """Read a few pages. Also returns what the model gave that isn't on its page as written."""
    text = "\n\n".join(
        f'<page id="{p.id}" date="{p.date}" tags="{", ".join(p.tags)}">\n{p.text}\n</page>' for p in some)
    prompt = FIND_PROMPT.format(name=person.name, surname=person.surname, years=person.years,
                                context=context, pages=text)
    by_id = {p.id: p for p in some}
    names: dict[tuple[str, str], dict] = {}
    details: dict[tuple[str, str], dict] = {}
    stray, cost = set(), 0.0

    def on(page_id: str, words: str) -> bool:
        page = by_id.get(page_id)
        return bool(page and words and re.search(spread(words), page.everything, re.IGNORECASE))

    for model in models:
        answer, spent = _ask(client, model, prompt, Found, "names-find", some[0].id, usage_file)
        cost += spent
        for n in answer.names:
            whole = one_line(n.text)
            for pid in n.pages:
                # Now and then a model runs two forms of a name together.
                for words in [whole] if on(pid, whole) else map(str.strip, whole.split(",")):
                    if on(pid, words):
                        names.setdefault((pid, words), {"text": words, "who": n.who.strip(),
                                                        "public": n.public, "page": pid})
                    else:
                        stray.add(f"{pid}: {words}")
        for d in answer.details:
            words = one_line(d.text)
            if on(d.page, words):
                details.setdefault((d.page, words), {"text": words, "kind": d.kind, "page": d.page})
            else:
                stray.add(f"{d.page}: {words}")
    found = BundleFound({p.id: p.fingerprint for p in some}, list(names.values()), list(details.values()))
    return found, sorted(stray), cost


def find(transcriptions: Path, folder: Path, context: str, person: Person, usage_file: Path,
         client, only: list[str] | None = None, say=print) -> None:
    """Read every page that is new or has changed since it was last read."""
    kept: dict[str, BundleFound] = {}
    jobs: list[tuple[str, list[Page]]] = []
    for bundle in only or bundles(transcriptions):
        now = pages(transcriptions, bundle)
        found = kept[bundle] = BundleFound.load(folder / f"{bundle}.json")
        prints = {p.id: p.fingerprint for p in now}
        stale = [pid for pid, h in found.pages.items() if prints.get(pid) != h]
        if stale:
            found.forget(stale)
            found.save(folder / f"{bundle}.json")
        jobs += [(bundle, part) for part in parts([p for p in now if p.id not in found.pages])]
    if not jobs:
        say("Every page has been read for names.")
        return
    total = sum(len(part) for _, part in jobs)
    say(f"Reading {total} pages for names, in {len(jobs)} parts…")
    cost, strays, failed = 0.0, [], []
    with ThreadPoolExecutor(AT_ONCE) as pool:
        running = {pool.submit(find_in, part, context, person, usage_file, client): (bundle, part)
                   for bundle, part in jobs}
        for done in as_completed(running):
            bundle, part = running[done]
            try:
                new, stray, spent = done.result()
            except InitialsError as e:
                failed.append(str(e))
                continue
            found = kept[bundle]
            found.pages.update(new.pages)
            found.names += new.names
            found.details += new.details
            found.names.sort(key=lambda n: (PageId.parse(n["page"]), n["text"]))
            found.details.sort(key=lambda d: (PageId.parse(d["page"]), d["text"]))
            found.save(folder / f"{bundle}.json")  # kept as it goes, so a stop loses nothing
            cost += spent
            strays += stray
    say(f"Read for ${cost:.2f}.")
    if strays:
        say(f"Not on the page as the model wrote them, so left out ({len(strays)}):")
        for s in sorted(strays):
            say(f"  {s}")
    if failed:
        raise InitialsError("; ".join(failed) + ". Run it again to read the rest.")


# ---- the list ----

@dataclass
class Listed:
    name: str
    initials: str | None = None
    also: list[str] = field(default_factory=list)
    only_on: dict[str, list[str]] = field(default_factory=dict)

    @property
    def shown(self) -> str:
        """What stands for them: their initials, or a first letter until those are known."""
        return self.initials or self.name[0].upper()

    @property
    def names(self) -> list[str]:
        return list(dict.fromkeys([self.name, *self.also]))


@dataclass
class People:
    """`initials.yaml`."""

    people: list[Listed] = field(default_factory=list)
    public: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> People:
        if not path.exists():
            return cls()
        raw = yaml.safe_load(path.read_text()) or {}
        people = []
        for p in raw.get("people") or []:
            if not isinstance(p, dict) or not p.get("name"):
                raise InitialsError(f"{path.name}: an entry has no name: {p!r}")
            # YAML reads an unquoted NO or ON as a yes/no value.
            if isinstance(p.get("initials"), bool):
                raise InitialsError(f"{path.name}: put quotes round the initials of {p['name']}")
            people.append(Listed(
                str(p["name"]), str(p["initials"]) if p.get("initials") else None,
                [str(a) for a in p.get("also") or []],
                {str(k): [str(i) for i in v] for k, v in (p.get("only_on") or {}).items()}))
        return cls(people, [str(n) for n in raw.get("public") or []])

    def known(self) -> set[str]:
        return {n.casefold() for p in self.people for n in p.names} | {n.casefold() for n in self.public}


HEADER = """\
# The initials that stand for each private person in the public version.
# Written by `archive initials`; edit it freely, since a rerun only adds to it.
# initials: null means they aren't known: the first letter is used until you fill them in.
# People with the most pages come first.
"""


def save(people: People, path: Path) -> None:
    entries = []
    for p in people.people:
        e: dict = {"name": p.name, "initials": p.initials}
        if p.also:
            e["also"] = p.also
        if p.only_on:
            e["only_on"] = p.only_on
        entries.append(e)
    body = yaml.safe_dump({"people": entries, "public": people.public}, sort_keys=False,
                          allow_unicode=True, width=100)
    path.write_text(HEADER + body)


# What he calls family isn't a name, and gives nobody away.
KIN = {"dad", "daddy", "father", "pop", "papa", "mom", "mommy", "mum", "mama", "mother", "grandma",
       "grandmother", "grandpa", "grandfather", "brother", "sister", "bro", "sis", "son", "daughter"}


def is_kin(name: str) -> bool:
    return name.strip(". ").casefold() in KIN


TITLES = {"dr", "mr", "mrs", "ms", "miss", "rev", "reverend", "fr", "father", "sr", "sister",
          "brother", "uncle", "aunt", "prof", "jr", "ii", "iii"}


def _untitled(name: str) -> str:
    return " ".join(w for w in name.split() if w.strip(".").lower() not in TITLES) or name


def initials_of(name: str) -> str | None:
    """JD for Jane Doe. None unless a first name and a surname are both there."""
    words = [w for w in re.findall(r"[^\W\d_][\w.'’-]*", re.sub(r"\(.*?\)", "", name))
             if w.strip(".").lower() not in TITLES]
    if len(words) < 2 or len(words[-1].strip(".")) < 2:
        return None
    return (words[0][0] + words[-1][0]).upper()


# ---- step 2: draft ----

def draft(found: dict[str, BundleFound], listed: People, transcriptions: Path, context: str,
          person: Person, usage_file: Path, client, model: str = DRAFT_MODEL) -> tuple[int, int, float]:
    """Add the names that aren't listed yet. Returns people added, public figures added, cost."""
    known = listed.known()
    where: dict[tuple[str, str], list[str]] = {}
    votes: Counter = Counter()
    for b in found.values():
        for n in b.names:
            if n["text"].casefold() not in known and not is_kin(n["text"]):
                key = (n["text"], n["who"])
                where.setdefault(key, []).append(n["page"])
                votes[key] += 1 if n["public"] else -1
    if not where:
        return 0, 0, 0.0
    # Every form of a name together, so that the people in one call are the ones easily confused.
    items = sorted(where, key=lambda k: (_untitled(k[1]).casefold(), k[0].casefold()))
    groups: list[tuple[str, bool, list[tuple[str, str]]]] = []
    cost = 0.0
    for start in range(0, len(items), DRAFT_AT_ONCE):
        some = items[start : start + DRAFT_AT_ONCE]
        names = "\n".join(
            f"{i}. {text} | {who} | {len(where[text, who])} page(s)"
            + (" | public figure?" if votes[text, who] > 0 else "")
            for i, (text, who) in enumerate(some, 1))
        so_far = dict.fromkeys([p.name for p in listed.people] + [name for name, public, _ in groups if not public])
        prompt = DRAFT_PROMPT.format(
            name=person.name, surname=person.surname, years=person.years, context=context, names=names,
            listed=LISTED_PART.format(names="\n".join(so_far)) if so_far else "")
        answer, spent = _ask(client, model, prompt, Draft, "initials-draft", "initials", usage_file)
        cost += spent
        left = dict.fromkeys(range(1, len(some) + 1))
        for p in answer.people:
            mine = [i for i in dict.fromkeys(p.items) if i in left]
            if mine and p.name.strip():
                groups.append((p.name.strip(), p.public, [some[i - 1] for i in mine]))
                for i in mine:
                    del left[i]
        # An entry the model skipped is a person of its own, and private: never lost.
        groups += [(some[i - 1][0], False, [some[i - 1]]) for i in left]

    before = (len(listed.people), len(listed.public))
    _add(listed, groups, where, _plain_words(transcriptions, found),
         _mostly_not_names({t for t, _ in where}, transcriptions, found))
    return len(listed.people) - before[0], len(listed.public) - before[1], cost


def _prose(text: str) -> str:
    """The text without email and web addresses, whose parts aren't words."""
    return re.sub(r"\S*[@/]\S*", " ", text)


def _plain_words(transcriptions: Path, found: dict[str, BundleFound]) -> set[str]:
    """Words the pages use in small letters: "will" and "grace" are words as well as names.
    A name he happened to write in small letters isn't one."""
    out: set[str] = set()
    for bundle in bundles(transcriptions):
        names = {(n["page"], n["text"].lower())
                 for n in (found[bundle].names if bundle in found else []) if n["text"].islower()}
        for p in pages(transcriptions, bundle):
            small = set(re.findall(r"(?<![^\W_])[a-z]{2,}(?![^\W_])", _prose(p.text)))
            out |= {w for w in small if (p.id, w) not in names}
    return out


def _mostly_not_names(forms: set[str], transcriptions: Path, found: dict[str, BundleFound]) -> set[str]:
    """One-word names that are on more pages, or as many, where nobody saw a person: the
    "Rosa" of Santa Rosa."""
    single = {f for f in forms if " " not in f}
    seen: Counter = Counter()
    unseen: Counter = Counter()
    for bundle in bundles(transcriptions):
        read: dict[str, set[str]] = {}
        for n in found[bundle].names if bundle in found else []:
            read.setdefault(n["page"], set()).update(re.findall(r"[^\W_]+", n["text"]))
        for p in pages(transcriptions, bundle):
            for word in set(re.findall(r"[^\W_]+", _prose(p.text))) & single:
                (seen if word in read.get(p.id, ()) else unseen)[word] += 1
    return {w for w in single if unseen[w] and unseen[w] >= seen[w]}


def _add(listed: People, groups, where: dict[tuple[str, str], list[str]], words: set[str],
         rare: set[str]) -> None:
    private = [g for g in groups if not g[1]]
    claimed: dict[str, dict[str, int]] = {}  # written form → person → pages
    for name, _, items in private:
        for text, who in items:
            by = claimed.setdefault(text, {})
            by[name] = by.get(name, 0) + len(where[text, who])
    by_name = {p.name.casefold(): p for p in listed.people}
    size: Counter = Counter()
    for name, _, items in private:
        entry = by_name.get(name.casefold())
        if entry is None:
            entry = by_name[name.casefold()] = Listed(name, initials_of(name))
            listed.people.append(entry)
        for text, who in items:
            at = where[text, who]
            size[entry.name] += len(at)
            if text != entry.name and text not in entry.also:
                entry.also.append(text)
            most = max(claimed[text], key=lambda n: claimed[text][n])
            short = len(re.findall(r"[^\W\d_]", text)) < 3  # "M" or "T." could be anyone
            if short or text.lower() in words or text in rare or (len(claimed[text]) > 1 and name != most):
                entry.only_on[text] = sorted({*entry.only_on.get(text, []), *at}, key=PageId.parse)
    listed.people.sort(key=lambda p: -size[p.name])  # stable: those already listed keep their order
    taken = {t.casefold() for t in claimed}
    for _, public, items in groups:
        if public:
            listed.public += [t for t, _ in items if t.casefold() not in taken]
    listed.public = sorted(dict.fromkeys(listed.public), key=str.casefold)


def unlisted(found: dict[str, BundleFound], people: People) -> Counter:
    known = people.known()
    return Counter(n["text"] for b in found.values() for n in b.names
                   if n["text"].casefold() not in known and not is_kin(n["text"]))
