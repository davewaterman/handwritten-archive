"""The overview: who he was and what he wrote about, for the homepage.

`archive overview` works in three steps, each kept in `data/overview/`:

1. **Map.** Each bundle's indexed pages go to the model, which names its
   themes and the people in it, each with the page IDs that show them.
   Saved as `map/<bundle>.json` with a fingerprint of the pages, so only a
   bundle whose pages changed is read again. A bundle too long for one call
   is read in parts and the parts merged.
2. **Propose.** The bundles' themes are grouped into about 6–8 topic
   sections, ranked by how many pages they cover, and written to
   `topics.yaml` with `approved: false`. The curator renames, merges or drops them
   there and sets `approved: true`. Nothing more is written until he does.
3. **Write.** The intro, a card for each approved topic, and the family
   paragraph, into `data/overview.md`. Every factual sentence ends with the
   page IDs behind it, in square brackets, for checking; `strip_ids`
   takes them out for the site.

Hand edits to `data/overview.md` are kept section by section, as bundle titles
are: `overview/last-written.md` holds what was last written here, and a
section that no longer matches it was edited by hand and is left alone. To have an
edited section written again, delete it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import anthropic
import yaml
from pydantic import BaseModel, Field

from pipeline import usage
from pipeline.context import without_marks
from pipeline.ids import BUNDLE_RE, PAGE_RE, bundle_name, bundle_number, is_sample
from pipeline.person import Person
from pipeline.transcription import is_indexed, split

MAP_MODEL = "claude-sonnet-5-5"
PROPOSE_MODEL = "claude-sonnet-5-5"
WRITE_MODEL = "claude-opus-5-5"
MAP_VERSION = 1  # bump to have every bundle read again
PART_CHARS = 300_000  # of transcription text per map call (~80k tokens)
MOST_IN = 3  # bundles named under each topic card

IDS_RE = re.compile(r"\s*\[(?:[BX]\d+-S\d+-P[12])(?:\s*,\s*[BX]\d+-S\d+-P[12])*\]")
ID_RE = re.compile(r"[BX]\d+-S\d+-P[12]")

TONE = """\
Tone: warm, honest and discreet. His family will read this. Hard subjects \
(addiction, mental health, illness, grief, money trouble) are \
named plainly but described, not judged. Nothing about living people's private \
matters: no quotes from or about them, no specifics of their troubles. Third \
person, past tense: "{name} wrote…". Plain words, no flourishes."""

MAP_PROMPT = """\
These are transcriptions of pages from one bundle of loose papers kept by \
{name} {surname} ({years_lived}): journals, lists, letters, emails and notes. His \
family is putting them online and writing an overview of what he wrote about. \
{part}
Background on {name} and the people in his life:
<context>
{context}
</context>

Report:
- summary: two or three sentences on what this bundle is, mostly.
- themes: what the pages are about, as 3 to 10 themes, biggest first. Name each \
in 1 to 4 plain words ("Looking for work", "Time in the service", \
"Prayer and meditation"). For each, a one-sentence summary and the IDs of \
every page that is mostly about it. A page can count for two themes, but most \
count for one. Skip themes with only one page.
- people: each person named on two or more pages, by the name used in the \
background where they appear there, with the IDs of the pages they appear on. \
Not {name} himself.
- key_pages: up to five page IDs that best show what the bundle is about.

Use only page IDs that appear below. Pages marked author="other" were written by \
someone else; their subjects still count.

<pages>
{pages}
</pages>"""

PROPOSE_PROMPT = """\
{name} {surname}'s family has put his writings online: {pages} pages in \
{bundles} bundles. The homepage will have about 6 to 8 topic sections that \
introduce what he wrote about, each leading into the bundles and into an \
assistant that answers questions about him.

Below are the themes found in each bundle, each with an ID and the number of \
pages it covers. Group them into 6 to 8 topic sections. Every theme with five \
or more pages should be in a section; smaller ones can be left out. A theme \
goes in one section only. Name each section in 1 to 4 plain words, as a reader \
would look for it, and say in one sentence what it covers.
{start}
<themes>
{themes}
</themes>"""

START_PART = """
His family has suggested these sections. Start from them: keep their names \
where the themes fit, and add or split sections only where a large group of \
themes fits none of them.
{names}
"""

WRITE_PROMPT = """\
{name} {surname}'s family has put his writings online, and the homepage opens \
with an overview of him and of what he wrote. Write it from the notes below, \
which come from reading every page.

{tone}

Write:
- intro: 2 or 3 paragraphs, about 200 words in all. Who {name} was, what is \
in the box (journals, letters, lists, notes, emails, from {years}), and what \
he kept coming back to. Don't list the topic sections: they follow.
- cards: one for each topic below, in the order given, by its exact name. \
Each is 60 to 90 words on what he wrote about it, with 2 or 3 questions a \
relative might ask the assistant about it ("What did {name} write about \
building the boat?"). Questions are short and open, and name no living person \
but family.
- family: one paragraph, about 80 words, on the family and friends he wrote \
about most, by first name. Close family in the background are relatives; \
friends are named only in passing.

After every sentence that states a fact from the notes, put the page IDs \
behind it in square brackets, like [B3-S2-P1, B7-S40-P2]: one to three IDs, \
taken from the notes. Every sentence of the intro, cards and family paragraph \
needs them, except a sentence that only joins others. Never invent an ID. \
Questions carry no IDs.
{guidance}
<background>
{context}
</background>

<topics>
{topics}
</topics>

<people>
{people}
</people>"""

GUIDANCE_PART = """
The family member putting the site together asks for this. Follow it \
where the notes support it:
<family_request>
{guidance}
</family_request>
"""


class OverviewError(Exception):
    pass


# ---- the model's answers ----

class MapTheme(BaseModel):
    name: str
    summary: str
    pages: list[str]


class MapPerson(BaseModel):
    name: str
    pages: list[str]


class BundleMap(BaseModel):
    summary: str
    themes: list[MapTheme]
    people: list[MapPerson]
    key_pages: list[str] = Field(default_factory=list)


class ProposedTopic(BaseModel):
    name: str
    about: str
    themes: list[str]


class Proposal(BaseModel):
    topics: list[ProposedTopic]


class Card(BaseModel):
    topic: str
    text: str
    questions: list[str]


class Draft(BaseModel):
    intro: list[str]
    cards: list[Card]
    family: str


# ---- where things go ----

@dataclass
class Files:
    data: Path  # the data folder
    prefix: str = ""  # "public-" for the public version's

    @property
    def dir(self) -> Path:
        return self.data / f"{self.prefix}overview"

    @property
    def maps(self) -> Path:
        return self.dir / "map"

    @property
    def topics(self) -> Path:
        return self.dir / "topics.yaml"

    @property
    def last_written(self) -> Path:
        return self.dir / "last-written.md"

    @property
    def overview(self) -> Path:
        return self.data / f"{self.prefix}overview.md"


# ---- reading the pages ----

@dataclass
class Page:
    id: str
    date: str | None
    author: str
    text: str


def bundle_ids(transcriptions: Path) -> list[str]:
    """The real bundles (not samples), in box order."""
    found = [d.name for d in transcriptions.iterdir() if d.is_dir() and BUNDLE_RE.match(d.name)]
    return sorted((b for b in found if not is_sample(b)), key=bundle_number)


def pages(transcriptions: Path, bundle: str) -> list[Page]:
    """The bundle's indexed pages: what search and the guide see."""
    out = []
    for f in sorted((transcriptions / bundle).glob("*.md"), key=_page_order):
        fm, body = split(f.read_text())
        if not is_indexed(fm):
            continue
        out.append(Page(str(fm.get("id")), fm.get("date_estimate"), str(fm.get("author", "unknown")),
                        body.strip()))
    return out


def _page_order(f: Path) -> tuple[int, int]:
    m = PAGE_RE.match(f.stem)
    return (int(m["sheet"]), int(m["page"])) if m else (0, 0)


def parts(bundle_pages: list[Page], limit: int = PART_CHARS) -> list[list[Page]]:
    """The pages split into runs of at most `limit` characters (a long page gets a run of its own)."""
    out: list[list[Page]] = [[]]
    size = 0
    for p in bundle_pages:
        if out[-1] and size + len(p.text) > limit:
            out.append([])
            size = 0
        out[-1].append(p)
        size += len(p.text)
    return [run for run in out if run]


def fingerprint(bundle_pages: list[Page]) -> str:
    """Changes when the bundle's pages do. A change to context.md alone doesn't
    read every bundle again: bump MAP_VERSION for that."""
    h = hashlib.sha256(f"v{MAP_VERSION}".encode())
    for p in bundle_pages:
        h.update(f"\0{p.id}\0{p.date}\0{p.author}\0{p.text}".encode())
    return h.hexdigest()[:16]


# ---- step 1: map ----

def _about(person: Person) -> dict[str, str]:
    """What the prompts say about whose writings these are."""
    return {"name": person.name, "surname": person.surname, "years_lived": person.years}


def _ask(client, model: str, prompt: str, output, step: str, label: str, usage_file: Path,
         max_tokens: int):
    try:
        response = client.messages.parse(
            model=model,
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": prompt}],
            output_format=output,
        )
    except anthropic.APIError as e:
        raise OverviewError(f"{step} request failed for {label}: {e}") from e
    call = usage.Call.from_response(step, response)
    usage.append(usage_file, label, [call])
    if response.stop_reason in ("refusal", "max_tokens"):
        raise OverviewError(f"{step} stopped early for {label} ({response.stop_reason})")
    return response.parsed_output, call


def map_bundle(
    bundle: str,
    bundle_pages: list[Page],
    context: str,
    usage_file: Path,
    person: Person,
    client,
    model: str = MAP_MODEL,
) -> tuple[dict, float]:
    """Read one bundle: its summary, themes and people, with only real page IDs kept."""
    runs = parts(bundle_pages)
    known = {p.id for p in bundle_pages}
    summaries, themes, people, key_pages = [], {}, {}, []
    cost = 0.0
    for n, run in enumerate(runs, 1):
        part = (f"This is part {n} of {len(runs)} of the bundle; the other parts are read "
                "separately.\n" if len(runs) > 1 else "")
        text = "\n\n".join(f'<page id="{p.id}" date="{p.date or "undated"}" author="{p.author}">\n'
                           f"{p.text}\n</page>" for p in run)
        found, call = _ask(client, model, MAP_PROMPT.format(**_about(person), part=part, context=context,
                                                           pages=text),
                           BundleMap, "overview-map", bundle, usage_file, max_tokens=16000)
        cost += call.cost or 0
        summaries.append(found.summary.strip())
        for t in found.themes:
            _merge(themes, t.name, t.pages, known, summary=t.summary.strip())
        for p in found.people:
            _merge(people, p.name, p.pages, known)
        key_pages += [p for p in found.key_pages if p in known]
    return {
        "bundle": bundle,
        "pages": len(bundle_pages),
        "summary": " ".join(summaries),
        "themes": sorted(themes.values(), key=lambda t: -len(t["pages"])),
        "people": sorted(people.values(), key=lambda t: -len(t["pages"])),
        "key_pages": key_pages[:5],
    }, cost


def _merge(into: dict, name: str, ids: list[str], known: set[str], summary: str | None = None) -> None:
    key = " ".join(name.lower().split())
    entry = into.setdefault(key, {"name": name.strip(), "pages": []})
    if summary and "summary" not in entry:
        entry["summary"] = summary
    entry["pages"] = sorted({*entry["pages"], *(i for i in ids if i in known)}, key=_id_order)
    if not entry["pages"]:
        del into[key]


def _id_order(page_id: str) -> tuple[int, int, int]:
    m = PAGE_RE.match(page_id)
    return (bundle_number(m["bundle"]), int(m["sheet"]), int(m["page"])) if m else (0, 0, 0)


def run_map(
    transcriptions: Path,
    files: Files,
    context: str,
    usage_file: Path,
    person: Person,
    client=None,
    say=print,
) -> dict[str, dict]:
    """Every bundle's map, reading again only bundles whose pages changed."""
    files.maps.mkdir(parents=True, exist_ok=True)
    maps = {}
    for bundle in bundle_ids(transcriptions):
        bundle_pages = pages(transcriptions, bundle)
        if not bundle_pages:
            continue
        path = files.maps / f"{bundle}.json"
        mark = fingerprint(bundle_pages)
        if path.exists():
            saved = json.loads(path.read_text())
            if saved.get("fingerprint") == mark:
                maps[bundle] = saved
                continue
        client = client or anthropic.Anthropic()
        found, cost = map_bundle(bundle, bundle_pages, context, usage_file, person, client)
        found["fingerprint"] = mark
        path.write_text(json.dumps(found, indent=1, ensure_ascii=False) + "\n")
        say(f"{bundle}: read {len(bundle_pages)} pages, {len(found['themes'])} themes (${cost:.2f}).")
        maps[bundle] = found
    for stale in files.maps.glob("*.json"):
        if stale.stem not in maps:
            stale.unlink()
    return maps


# ---- step 2: propose ----

def theme_index(maps: dict[str, dict]) -> dict[str, dict]:
    """Every bundle's themes under an ID like `B3.2` (bundle, then rank in it)."""
    return {f"{b}.{n}": {**t, "bundle": b}
            for b, m in maps.items() for n, t in enumerate(m["themes"], 1)}


def topic_pages(theme_ids: list[str], themes: dict[str, dict]) -> list[str]:
    found = {p for t in theme_ids if t in themes for p in themes[t]["pages"]}
    return sorted(found, key=_id_order)


def most_in(page_ids: list[str], n: int = MOST_IN) -> list[str]:
    """The bundles with the most of these pages, ties in box order."""
    counts = Counter(i.split("-")[0] for i in page_ids)
    ranked = sorted(counts, key=lambda b: (-counts[b], bundle_number(b)))
    return ranked[:n]


TOPICS_HEADER = """\
# Topic sections for the homepage, biggest first, proposed by `archive overview`.
# Rename, merge (join the themes lists), reorder or drop them, then set
# `approved: true` and run `archive overview` again to write data/overview.md.
# `pages` and `most_in` are worked out again from `themes` when it runs.
"""


def propose(
    maps: dict[str, dict],
    files: Files,
    usage_file: Path,
    person: Person,
    start: list[str] | None = None,
    client=None,
    model: str = PROPOSE_MODEL,
) -> tuple[list[dict], float]:
    themes = theme_index(maps)
    lines = "\n".join(f"- {tid} | {t['name']} | {len(t['pages'])} pages | {t.get('summary', '')}"
                      for tid, t in themes.items())
    start_part = START_PART.format(names="\n".join(f"- {s}" for s in start)) if start else ""
    total = sum(m["pages"] for m in maps.values())
    found, call = _ask(
        client or anthropic.Anthropic(), model,
        PROPOSE_PROMPT.format(**_about(person), pages=total, bundles=len(maps),
                              start=start_part, themes=lines),
        Proposal, "overview-propose", "overview", usage_file, max_tokens=16000,
    )
    topics = []
    taken: set[str] = set()
    for t in found.topics:
        ids = []
        for i in t.themes:
            if i in themes and i not in taken:
                ids.append(i)
                taken.add(i)
        if ids:
            topics.append({"name": t.name.strip(), "about": t.about.strip(), "themes": ids})
    topics = sorted(with_counts(topics, themes), key=lambda t: -t["pages"])
    save_topics(files, topics, approved=False)
    return topics, call.cost or 0


def with_counts(topics: list[dict], themes: dict[str, dict]) -> list[dict]:
    """Topics with `pages` and `most_in` worked out from their themes, in the order given."""
    out = []
    for t in topics:
        ids = topic_pages(t.get("themes") or [], themes)
        out.append({"name": t["name"], "about": t.get("about", ""), "pages": len(ids),
                    "most_in": most_in(ids), "themes": list(t.get("themes") or [])})
    return out


def save_topics(files: Files, topics: list[dict], approved: bool, guidance: str = "") -> None:
    files.dir.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump({"approved": approved, "guidance": guidance, "topics": topics},
                          sort_keys=False,
                          allow_unicode=True, width=100)
    files.topics.write_text(TOPICS_HEADER + body)


@dataclass
class Topics:
    approved: bool
    topics: list[dict]
    guidance: str = ""  # the curator's notes for the writing


def load_topics(files: Files) -> Topics | None:
    if not files.topics.exists():
        return None
    data = yaml.safe_load(files.topics.read_text()) or {}
    topics = [t for t in data.get("topics") or [] if t and t.get("name")]
    return Topics(bool(data.get("approved")), topics, str(data.get("guidance") or "").strip())


# ---- step 3: write ----

CHECKED_RE = re.compile(r"^- (.*)\(checked(?: by [^)]*)?\)", re.MULTILINE)
BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")


def family(context: str) -> list[str]:
    """The family checked in context.md, in its order: each bold name on a checked line."""
    names = []
    for line in CHECKED_RE.findall(context):
        for name in BOLD_RE.findall(line):
            name = name.split("/")[-1].strip()  # "Ruthie / Ruth Calder": the full name
            if name not in names:
                names.append(name)
    return names


def people_notes(maps: dict[str, dict], limit: int = 25) -> str:
    """The people named most across the bundles, with a few of their pages."""
    pages_of: dict[str, set[str]] = {}
    shown: dict[str, str] = {}
    for m in maps.values():
        for p in m["people"]:
            key = " ".join(p["name"].lower().split())
            shown.setdefault(key, p["name"])
            pages_of.setdefault(key, set()).update(p["pages"])
    ranked = sorted(pages_of, key=lambda k: -len(pages_of[k]))[:limit]
    return "\n".join(
        f"- {shown[k]}: {len(pages_of[k])} pages, e.g. {', '.join(sorted(pages_of[k], key=_id_order)[:6])}"
        for k in ranked
    )


def topic_notes(topics: list[dict], themes: dict[str, dict], maps: dict[str, dict]) -> str:
    out = []
    for t in topics:
        lines = [f'<topic name="{t["name"]}" pages="{t["pages"]}">', t.get("about", "")]
        for tid in t.get("themes") or []:
            th = themes.get(tid)
            if th:
                sample = ", ".join(th["pages"][:8])
                lines.append(f"- {th['bundle']} ({_years(maps, th['bundle'])}): {th['name']}: "
                             f"{th.get('summary', '')} [{sample}]")
        lines.append("</topic>")
        out.append("\n".join(lines))
    return "\n\n".join(out)


def _years(maps: dict[str, dict], bundle: str) -> str:
    return maps[bundle].get("years") or "undated"


def write(
    maps: dict[str, dict],
    topics: list[dict],
    context: str,
    years: str,
    usage_file: Path,
    person: Person,
    client=None,
    model: str = WRITE_MODEL,
    guidance: str = "",
) -> tuple[Draft, float]:
    themes = theme_index(maps)
    prompt = WRITE_PROMPT.format(
        **_about(person), tone=TONE.format(name=person.name), years=years,
        context=without_marks(context),
        guidance=GUIDANCE_PART.format(guidance=guidance) if guidance else "",
        topics=topic_notes(topics, themes, maps), people=people_notes(maps),
    )
    found, call = _ask(client or anthropic.Anthropic(), model, prompt, Draft, "overview-write",
                       "overview", usage_file, max_tokens=16000)
    return found, call.cost or 0


def render(draft: Draft, topics: list[dict], names: list[str]) -> str:
    """The overview as `data/overview.md`: one `##` section per part, so each can be kept apart."""
    cards = {c.topic.strip().lower(): c for c in draft.cards}
    out = ["# Overview", "", "## Intro", "", *_paragraphs(draft.intro)]
    for t in topics:
        card = cards.get(t["name"].strip().lower())
        out += [f"## {t['name']}", ""]
        if card is None:
            out += ["(Not written: the model left this topic out. Write it here, or run again.)", ""]
            continue
        out += [card.text.strip(), "", "Questions:"]
        out += [f"- {q.strip()}" for q in card.questions]
        out += ["", "Most in: " + ", ".join(bundle_name(b) for b in t["most_in"]), ""]
    out += ["## Family and friends", "", draft.family.strip(), ""]
    out += ["Names: " + ", ".join(names), ""]
    return "\n".join(out)


def _paragraphs(paras: list[str]) -> list[str]:
    out = []
    for p in paras:
        out += [p.strip(), ""]
    return out


# ---- keeping hand edits ----

def sections(text: str) -> list[tuple[str, str]]:
    """`(heading, body)` for each `## ` section, in order; the text before the first is skipped."""
    found = []
    for chunk in re.split(r"^(?=## )", text, flags=re.MULTILINE):
        if chunk.startswith("## "):
            heading, _, body = chunk.partition("\n")
            found.append((heading[3:].strip(), body.strip()))
    return found


def merge(new: str, current: str | None, last: str | None) -> tuple[str, list[str]]:
    """`new`, except sections edited by hand in `current` since `last` was written.

    Returns the text and the headings kept as edited. An edited section whose
    heading the new text no longer has is kept too, at the end.
    """
    if not current:
        return new, []
    before = dict(sections(last or ""))
    edited = {h: b for h, b in sections(current) if before.get(h) != b}
    out = ["# Overview", ""]
    kept = []
    new_sections = sections(new)
    for h, b in new_sections:
        if h in edited:
            b = edited[h]
            kept.append(h)
        out += [f"## {h}", "", b, ""]
    headings = {h for h, _ in new_sections}
    for h, b in edited.items():
        if h not in headings:
            out += [f"## {h}", "", b, ""]
            kept.append(h)
    return "\n".join(out), kept


# ---- checking and stripping page IDs ----

def strip_ids(text: str) -> str:
    """The text as the site shows it: without the `[B3-S2-P1, …]` citations."""
    return IDS_RE.sub("", text)


# ---- the homepage's copy ----

NAMES_RE = re.compile(r"^Names:\s*(.*)$", re.MULTILINE)
QUESTION_RE = re.compile(r"^- (.+)$", re.MULTILINE)
MOST_IN_RE = re.compile(r"^Most in:\s*(.*)$", re.MULTILINE)
BUNDLE_NAME_RE = re.compile(r"Bundle (\d+)")


def homepage(text: str) -> dict:
    """`data/overview.md` as the homepage shows it, without the page IDs.

    `{"intro": [paragraph, …], "topics": [{"title", "text", "questions", "bundles"}],
    "family": {"text", "names"}}`; a part the file doesn't have is left empty.
    """
    out: dict = {"intro": [], "topics": [], "family": {"text": "", "names": []}}
    for heading, body in sections(strip_ids(text)):
        paras = [p.strip() for p in body.split("\n\n") if p.strip()]
        prose = [p for p in paras if not p.startswith(("Questions:", "Most in:", "Names:", "(Not written"))]
        if heading.lower() == "intro":
            out["intro"] = prose
        elif heading.lower() == "family and friends":
            names = NAMES_RE.search(body)
            out["family"] = {
                "text": " ".join(prose),
                "names": [n.strip() for n in names[1].split(",") if n.strip()] if names else [],
            }
        elif prose:
            questions = next((p for p in paras if p.startswith("Questions:")), "")
            most = MOST_IN_RE.search(body)
            out["topics"].append({
                "title": heading, "text": " ".join(prose),
                "questions": [q.strip() for q in QUESTION_RE.findall(questions)],
                "bundles": [f"B{n}" for n in BUNDLE_NAME_RE.findall(most[1])] if most else [],
            })
    return out


@dataclass
class Check:
    unknown: list[str] = field(default_factory=list)  # cited IDs that are no indexed page
    uncited: list[str] = field(default_factory=list)  # prose paragraphs with no IDs


def check(text: str, known: set[str]) -> Check:
    result = Check()
    for h, body in sections(text):
        for para in body.split("\n\n"):
            para = para.strip()
            if not para or para.startswith(("Questions:", "- ", "Most in:", "Names:", "(Not written")):
                continue
            if not IDS_RE.search(para):
                result.uncited.append(f"{h}: {para[:60]}…")
            result.unknown += [i for i in ID_RE.findall(para) if i not in known]
    return result


# ---- the command ----

def years_span(transcriptions: Path, maps: dict[str, dict]) -> str:
    from pipeline.title import years

    dates = [p.date for b in maps for p in pages(transcriptions, b)]
    return years(dates) or "many years"


def run(
    transcriptions: Path,
    data: Path,
    context: str,
    usage_file: Path,
    person: Person,
    propose_again: bool = False,
    start: list[str] | None = None,
    client=None,
    say=print,
) -> int:
    """`archive overview`. Returns the exit code."""
    files = Files(data)
    maps = run_map(transcriptions, files, context, usage_file, person, client, say)
    if not maps:
        raise OverviewError("no transcribed bundles to read")
    from pipeline.title import years as years_of

    for b, m in maps.items():
        m["years"] = years_of([p.date for p in pages(transcriptions, b)])

    saved = load_topics(files)
    if propose_again or saved is None:
        topics, cost = propose(maps, files, usage_file, person, start, client)
        say(f"Proposed {len(topics)} topic sections (${cost:.2f}):")
        for t in topics:
            say(f"  {t['name']}: {t['pages']} pages, most in {', '.join(t['most_in'])}")
        say(f"Rename, merge or drop them in {files.topics}, set approved: true, and run it again.")
        return 0
    if not saved.approved:
        say(f"Waiting for the topics in {files.topics}: set approved: true when they're right.")
        return 0

    themes = theme_index(maps)
    topics = with_counts(saved.topics, themes)
    draft, cost = write(maps, topics, context, years_span(transcriptions, maps), usage_file, person,
                        client, guidance=saved.guidance)
    new = render(draft, topics, family(context))
    current = files.overview.read_text() if files.overview.exists() else None
    last = files.last_written.read_text() if files.last_written.exists() else None
    text, kept = merge(new, current, last)
    files.overview.write_text(text)
    files.last_written.write_text(new)
    say(f"Wrote {files.overview} (${cost:.2f}).")
    if kept:
        say("Kept as you edited them: " + ", ".join(kept))
    known = {p.id for b in maps for p in pages(transcriptions, b)}
    found = check(text, known)
    for u in found.unknown:
        say(f"  Cites a page that isn't indexed: {u}")
    for u in found.uncited:
        say(f"  No page IDs: {u}")
    return 0
