"""The public homepage's overview and the public guide's background, from public pages only.

`archive overview --public` works like the family's overview (pipeline/overview.py), with two
differences. It reads the built public index, so the model never sees a held-back page, a
private name, the family's background notes or their overview. And its topics start from the
names the curator approved for the family's homepage, so nothing stops to be approved halfway.

It writes two files in the data folder, both with the page IDs behind each sentence:

    public-overview.md     the introduction and the topics, with their questions
    public-context.md      background for the public guide

Neither is published until the curator has read it and run `archive overview --public
--approve`, which records the text it applies to: a later change needs approving again.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import anthropic
import yaml
from pydantic import BaseModel

from pipeline import overview
from pipeline.config import Paths
from pipeline.ids import bundle_number
from pipeline.overview import Card, Files, OverviewError, Page
from pipeline.person import Person
from pipeline.site import DB_NAME
from pipeline.title import years as years_of

WORKERS = 6

# Takes the place of the family's background notes when each bundle is read.
NOTE = """\
(None: what you write is for the public, from these pages alone. Private people's names have \
been replaced by labels like [person A]. The letters start again on every page, so [person A] \
on two pages is usually two different people. Never use a label, guess who one stands for, or \
report one under people: leave people empty. Say "a friend" or "his sister" where the page does.)"""

WRITE_PROMPT = """\
The papers of {name} {surname} ({years_lived}) are online as a public memorial, put there by \
his family, and the homepage opens with an overview of him and of what he wrote. Write it for \
strangers, from the notes below, which come from reading every public page. Some pages are kept \
private and you haven't seen them.

Tone: warm, honest and plain, third person, past tense: "{name} wrote…". Hard subjects such as \
trauma, addiction, depression and grief are named simply, not dwelt on or judged. No flourishes.

Rules:
- Use only what the notes say. Add nothing you may know or could work out.
- Name nobody but {name} and well-known public figures. Call others what they were to him: \
"his father", "a friend". Never write a label such as "person A".
- Say nothing of anyone else's illness, death by their own hand, money, break-ups, addiction, \
conflicts or whereabouts, even if a note hints at it. That {name} grieved for someone is fine.
- Nothing about suicide or sex, nor any address, phone number or email address.

Write:
- intro: 2 or 3 paragraphs, about 170 words in all. Who {name} was, what is in the box \
(journals, letters, lists, notes, emails, from {years}), and what he kept coming back to. \
Don't list the topic sections: they follow.
- cards: one for each topic below, in the order given, by its exact name. Each is 60 to 90 \
words on what he wrote about it, with 2 or 3 questions a visitor might ask an assistant that \
answers only from the public pages. Questions are short and open, can be answered from the \
pages cited, name no private person, and don't ask about anyone else's private life.
- background: up to 200 words of plain notes for that assistant, to help it understand the \
pages: the outline of {name}'s life, the places, organisations and programmes he mentions and \
what they were, and his habits of writing. One fact a line, each starting with "- ".

After every sentence or line that states a fact, put the page IDs behind it in square \
brackets, like [B3-S2-P1, B7-S40-P2]: one to three IDs, taken from the notes. Never invent an \
ID. Questions carry no IDs.

<topics>
{topics}
</topics>"""

LABEL_RE = re.compile(r"\bperson [A-Z]{1,2}\b")


class PublicDraft(BaseModel):
    intro: list[str]
    cards: list[Card]
    background: str


def files(paths: Paths) -> Files:
    return Files(paths.data, "public-")


def context_file(paths: Paths) -> Path:
    return paths.data / "public-context.md"


def _approval_file(paths: Paths) -> Path:
    return files(paths).dir / "approved.yaml"


# ---- approval ----

def _hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode()).hexdigest()[:16]


def _texts(paths: Paths) -> dict[str, str]:
    """The texts there are, by the name they have in the site's index."""
    found = {"overview": files(paths).overview, "context": context_file(paths)}
    return {key: f.read_text() for key, f in found.items() if f.exists()}


def approve(paths: Paths) -> list[str]:
    """Record that the curator has read the texts as they are now; which ones there were."""
    texts = _texts(paths)
    if not texts:
        raise OverviewError("there is nothing to approve yet: run `archive overview --public` first")
    _approval_file(paths).parent.mkdir(parents=True, exist_ok=True)
    _approval_file(paths).write_text(yaml.safe_dump({k: _hash(t) for k, t in texts.items()}))
    return list(texts)


def approved(paths: Paths) -> tuple[dict[str, str], list[str]]:
    """What the public index may say: each text approved as it stands, ready for the site, and
    the names of those still waiting."""
    file = _approval_file(paths)
    marks = (yaml.safe_load(file.read_text()) or {}) if file.exists() else {}
    ready, waiting = {}, []
    for key, text in _texts(paths).items():
        if marks.get(key) != _hash(text):
            waiting.append(key)
        else:
            ready[key] = json.dumps(overview.homepage(text), ensure_ascii=False) if key == "overview" \
                else overview.strip_ids(text).strip()
    return ready, waiting


def cited(paths: Paths) -> set[str]:
    """Every page the texts lean on. One held back since means a sentence to rewrite."""
    return {pid for text in _texts(paths).values() for pid in overview.ID_RE.findall(text)}


# ---- writing ----

def read_index(path: Path) -> dict[str, list[Page]]:
    """The public index's pages that search can find, by bundle."""
    if not path.exists():
        raise OverviewError("build the public version first: `archive public`")
    db = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)
    try:
        rows = db.execute("SELECT bundle, id, date_estimate, author, text FROM indexed_pages "
                          "ORDER BY position").fetchall()
    finally:
        db.close()
    out: dict[str, list[Page]] = {}
    for bundle, pid, date, author, text in rows:
        out.setdefault(bundle, []).append(Page(pid, date, author or "unknown", text.strip()))
    return out


def read_bundles(bundles: dict[str, list[Page]], where: Files, usage_file: Path, person: Person,
                 client, say) -> tuple[dict[str, dict], bool]:
    """Each bundle's themes, read again only where its public pages changed, and whether any were."""
    where.maps.mkdir(parents=True, exist_ok=True)
    maps, todo = {}, []
    for b, its_pages in bundles.items():
        path = where.maps / f"{b}.json"
        saved = json.loads(path.read_text()) if path.exists() else {}
        if saved.get("fingerprint") == overview.fingerprint(its_pages):
            maps[b] = saved
        else:
            todo.append(b)
    stale = [f for f in where.maps.glob("*.json") if f.stem not in bundles]
    for f in stale:
        f.unlink()

    def read(b: str) -> tuple[str, float]:
        found, cost = overview.map_bundle(b, bundles[b], NOTE, usage_file, person, client)
        found["fingerprint"] = overview.fingerprint(bundles[b])
        found["people"] = []
        (where.maps / f"{b}.json").write_text(json.dumps(found, indent=1, ensure_ascii=False) + "\n")
        maps[b] = found
        return b, cost

    with ThreadPoolExecutor(WORKERS) as pool:
        for b, cost in pool.map(read, todo):
            say(f"{b}: read {len(bundles[b])} pages, {len(maps[b]['themes'])} themes (${cost:.2f}).")
    return {b: maps[b] for b in sorted(maps, key=bundle_number)}, bool(todo or stale)


def render(draft: PublicDraft, topics: list[dict]) -> str:
    """Like the family's, without the family section."""
    whole = overview.render(overview.Draft(intro=draft.intro, cards=draft.cards, family=""), topics, [])
    return whole.partition("## Family and friends")[0].rstrip() + "\n"


def problems(paths: Paths, known: set[str]) -> list[str]:
    """What the curator should look at before approving."""
    out = []
    for key, text in _texts(paths).items():
        if key == "overview":
            found = overview.check(text, known)
            out += [f"no page IDs: {u}" for u in found.uncited]
        out += [f"{key} cites {pid}, which isn't a public page"
                for pid in sorted(set(overview.ID_RE.findall(text)) - known)]
        out += [f"{key} uses a label: {label}" for label in sorted(set(LABEL_RE.findall(text)))]
    return out


def run(paths: Paths, person: Person, client=None, say=print) -> int:
    where = files(paths)
    bundles = read_index(paths.public_site / DB_NAME)
    if not bundles:
        raise OverviewError("the public version has no pages to read")
    client = client or anthropic.Anthropic()
    maps, changed = read_bundles(bundles, where, paths.usage_file, person, client, say)
    for b, m in maps.items():
        m["years"] = years_of([p.date for p in bundles[b]])

    saved = overview.load_topics(where)
    if saved is None or changed:
        # Theme IDs move when a bundle is read again, so the themes are sorted into topics anew.
        family = overview.load_topics(Files(paths.data))
        names = [t["name"] for t in (saved or family or overview.Topics(False, [])).topics]
        topics, cost = overview.propose(maps, where, paths.usage_file, person, names or None, client)
        order = {n.casefold(): i for i, n in enumerate(names)}
        topics.sort(key=lambda t: order.get(t["name"].casefold(), len(order)))
        overview.save_topics(where, topics, approved=True)
        say(f"Sorted the themes into {len(topics)} topics (${cost:.2f}).")
    else:
        topics = overview.with_counts(saved.topics, overview.theme_index(maps))

    dates = [p.date for its_pages in bundles.values() for p in its_pages]
    prompt = WRITE_PROMPT.format(**overview._about(person), years=years_of(dates) or "many years",
                                 topics=overview.topic_notes(topics, overview.theme_index(maps), maps))
    draft, call = overview._ask(client, overview.WRITE_MODEL, prompt, PublicDraft,
                                "public-overview-write", "overview", paths.usage_file, max_tokens=16000)
    _write(where.overview, where.last_written, render(draft, topics), say)
    _write(context_file(paths), where.dir / "last-context.md", f"## Background\n\n{draft.background.strip()}\n", say)
    say(f"Wrote both texts (${call.cost or 0:.2f}).")
    for line in problems(paths, {p.id for its_pages in bundles.values() for p in its_pages}):
        say(f"  {line}")
    say("Read them, correct them, then run `archive overview --public --approve`.")
    return 0


def _write(path: Path, last: Path, new: str, say) -> None:
    """Keeping the sections the curator edited."""
    text, kept = overview.merge(new, path.read_text() if path.exists() else None,
                                last.read_text() if last.exists() else None)
    path.write_text(text)
    last.write_text(new)
    if kept:
        say(f"Kept as you edited them in {path.name}: {', '.join(kept)}")
