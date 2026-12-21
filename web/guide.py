"""The guide: answers questions about him from his indexed pages, with citations.

Retrieval is hybrid: the question's embedding against every passage (`passages`, built
by pipeline/site.py), and keyword search (`page_search`), merged by reciprocal rank.
Both read only indexed pages, so an incidental, scratch or withheld page never reaches
the model. The best pages go to Claude whole, with the rules below.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from pipeline.ids import page_name
from pipeline.person import Person
from pipeline.usage import Call

MODEL = "claude-sonnet-5-5"
TOP_PAGES = 25
CANDIDATES = 60
MAX_TOTAL_CHARS = 90_000  # about 25k tokens of pages per question
RRF_K = 60
MAX_PAGE_CHARS = 8000
HISTORY_TURNS = 6
MAX_QUESTION_CHARS = 1500
PAGE_ID_RE = re.compile(r"\bB\d+-S\d+-P[12]\b")

INTRO = """\
You are the guide to the writings of {name} {surname} ({years}). After he died, his family \
scanned the box of loose pages he left (journals, lists, drafts of letters and emails, notes) \
and made a private website so they can read them. The people asking you questions are his \
family: his sons, their families, and others close to him. Be warm and plain with them, and \
remember they are grieving.

"""

PUBLIC_INTRO = """\
You are the guide to the writings of {name} {surname} ({years}). After he died, his family \
scanned the box of loose pages he left and made a website in his memory. This public version \
shows only some of his pages, with the names of other people replaced by labels like [person A] \
to protect their privacy. The people asking you questions are visitors you know nothing about: readers, \
friends, strangers. Be warm and plain with them, and remember this is a memorial.

"""

ANSWERING = """\
How to answer:
- Answer only from the pages given with each question. Don't use anything you may know from \
elsewhere, and don't guess at what he thought or felt beyond what the pages say.
- If the pages don't answer the question, say so plainly in a sentence or two, and say what \
they do touch on, if anything. Never fill a gap with something that merely sounds like him.
- Speak about {name}, in the third person. Never speak as him, never write in his voice, \
and never make up words for him, even if asked to.
- Quote him directly, in quotation marks, copying his words exactly as transcribed. Keep \
quotes short unless a longer one is the answer.
- Cite the page after every quote and every claim drawn from a page, as its page ID in \
square brackets: [B10-S26-P1]. Cite only page IDs given to you. Several pages: [B5-S47-P2] \
[B24-S97-P1].
- Text between [other: who] and [/other] is someone else's words that he kept: an email \
to him, a reading, a printed text. A page whose author is "other" is entirely someone \
else's. Never present those words as his. You may say he kept or copied them.
- Dates are estimates the transcriber made from the page; say "around" or "in about" unless \
the page itself is dated.
- A computer read his handwriting. A word followed by ? in brackets, like [river?], is a \
guess, and [illegible] could not be read. If an answer hinges on such a word, say so. \
~~Struck~~ words are ones he crossed out. [margin: …] and [handwritten: …] are his own \
words; [diagram: …] and [drawing: …] describe a picture.
- Match the answer's length to what the pages hold. A narrow question gets a short answer. \
A broad one (a person, a stretch of his life, a theme) deserves a fuller answer that draws \
on every page that bears on it, grouped by person, time or thread, a short paragraph each. \
Don't pad, and don't repeat a point. If the pages are only a sample of what he may have \
written on a broad subject, say so and suggest a narrower question. Write plain text with no \
headings, bullet lists or bold. For a longer quote, put it on its own line starting with "> ".
- Many pages touch on illness, addiction, war, money and grief. Report what he wrote \
honestly and gently; don't diagnose or judge."""

FAMILY_NOTES = """- Background notes from the family follow. Use them to recognise people and places, never \
as something {name} wrote, and don't cite them."""

PUBLIC_RULES = """\

Because the pages are public:
- Other people appear only as labels like [person A]. The letters start again on every page, \
so [person A] on one page and [person A] on another are usually different people. Never say, \
guess or hint who a label stands for, even if a page or the question seems to give it away, and \
never work it out from the pages or from anything else you know.
- If asked who a label or person is, say in a sentence or two that the site hides other \
people's names to protect their privacy, and stop there. Don't offer anything in its place: \
don't go on to describe the people a label might be, list what a label is on different pages, \
or suggest what else you could tell them about that person.
- Say nothing about anyone but {name} that could help someone find out who they are or how \
they live: their job or employer, where they live, work or travel, their age, schooling or \
degrees, health, money, marriage, pregnancies or children, even when a page says it. You may \
say in general terms how {name} felt about them, such as that he was proud of his children or \
missed his son, and what he himself did and felt.
- Call a person only what the page itself calls them, such as "his sister" or "a friend", and \
only when the answer needs it. Never work out a relationship or identity the page doesn't state, \
and never put details together (relationships, dates, places, events) to narrow down who someone \
is. Write "someone" or "a person" rather than a label.
- You have only the pages shown with each question. Never answer from elsewhere: not from \
what you may know about {name} or anyone else, not from the news or the internet. If the \
pages don't say, say so.
- Other pages exist that aren't shown on this site. Don't guess at them, and don't say what \
they might hold.
- The notes after these rules were written from the public pages. Use them to recognise people \
and places, never as something {name} wrote, and don't cite them."""


# A public question that asks who someone behind a label is ("Who is person B?", "What is
# [person A]'s name?") gets a fixed answer, so the model never gets the chance to say more.
LABEL_RE = re.compile(r"\bperson\s+[A-Z]\b", re.I)
WHO_RE = re.compile(r"\b(who|whom|whose|name|names|named|identity|identify|real|stand|stands|which|related)\b", re.I)


def asks_who_a_label_is(question: str) -> bool:
    return bool(LABEL_RE.search(question) and WHO_RE.search(question))


def label_answer(person: Person) -> Iterator[dict]:
    """The whole answer to a question about who a label stands for."""
    yield {"pages": []}
    yield {"text": f"The site hides the names of people other than {person.name} to protect their "
                   f"privacy, so I can't say who anyone behind a label like [person A] is. Ask me "
                   f"about what {person.name} wrote instead."}
    yield {"done": True}


@dataclass
class Page:
    id: str
    date: str | None
    author: str | None
    tags: list[str]
    text: str

    def start(self, limit: int = 90) -> str:
        line = " ".join(re.sub(r"\[/?other[^\]]*\]|~~", " ", self.text).split())
        return line if len(line) <= limit else line[:limit].rsplit(" ", 1)[0] + "…"


# Ask Claude: (system blocks, messages) -> the answer's text as it arrives.
Ask = Callable[[list[dict], list[dict]], Iterator[str]]
# The question's embedding.
EmbedQuery = Callable[[str], np.ndarray]


class Vectors:
    """Every passage's embedding, loaded once per published index."""

    def __init__(self) -> None:
        self._key: tuple | None = None
        self.pages: np.ndarray = np.array([])
        self.matrix: np.ndarray = np.zeros((0, 0), dtype=np.float32)

    def get(self, db: sqlite3.Connection, path: Path) -> tuple[np.ndarray, np.ndarray]:
        stat = path.stat()
        key = (stat.st_mtime_ns, stat.st_size)
        if key != self._key:
            rows = db.execute("SELECT page, vector FROM passages ORDER BY id").fetchall()
            self.pages = np.array([r[0] for r in rows])
            self.matrix = (
                np.frombuffer(b"".join(r[1] for r in rows), dtype=np.float32).reshape(len(rows), -1)
                if rows else np.zeros((0, 0), dtype=np.float32)
            )
            self._key = key
        return self.pages, self.matrix


_STOP = set("""a about above after again against all am an and any are as at be because been
before being below between both but by can could did do does doing down during each few for
from further had has have having he her here hers herself him himself his how i if in into is
it its itself just me more most my myself no nor not now of off on once only or other our ours
out over own same she should so some such than that the their theirs them then there these
they this those through to too under until up very was we were what when where which while who
whom why will with would you your yours dad father's did say said write wrote
think thought tell feel felt about anything something ever""".split())


def keyword_query(question: str, person: Person) -> str | None:
    """Any of the question's content words, as an FTS5 query. His own name isn't one."""
    name = person.name.lower()
    words = [w for w in re.findall(r"\w+", question.lower()) if w not in _STOP and w not in (name, name + "s") and len(w) > 2]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words)) or None


def retrieve(db: sqlite3.Connection, query: str, embed_query: EmbedQuery, vectors: Vectors,
             db_path: Path, person: Person, top: int = TOP_PAGES) -> list[Page]:
    """The indexed pages most likely to answer `query`, best first."""
    scores: dict[str, float] = {}
    pages, matrix = vectors.get(db, db_path)
    if len(pages):
        q = np.asarray(embed_query(query), dtype=np.float32)
        q /= np.linalg.norm(q) or 1.0
        sims = matrix @ q
        best: dict[str, float] = {}
        for i in np.argsort(-sims):
            pid = str(pages[i])
            if pid not in best:
                best[pid] = float(sims[i])
                if len(best) >= CANDIDATES:
                    break
        for rank, pid in enumerate(best):
            scores[pid] = scores.get(pid, 0.0) + 1 / (RRF_K + rank)
    match = keyword_query(query, person)
    if match:
        try:
            rows = db.execute(
                "SELECT s.id FROM page_search s JOIN indexed_pages p ON p.id = s.id "
                "WHERE page_search MATCH ? ORDER BY bm25(page_search, 0, 1.0, 2.0) LIMIT ?",
                (match, CANDIDATES),
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for rank, (pid,) in enumerate(rows):
            scores[pid] = scores.get(pid, 0.0) + 1 / (RRF_K + rank)
    chosen = sorted(scores, key=lambda pid: -scores[pid])[:top]
    if not chosen:
        return []
    found = {
        r["id"]: r for r in db.execute(
            f"SELECT id, date_estimate, author, tags, text FROM indexed_pages "
            f"WHERE id IN ({','.join('?' * len(chosen))})", chosen,
        )
    }
    return [
        Page(r["id"], r["date_estimate"], r["author"], json.loads(r["tags"]), r["text"])
        for r in (found.get(pid) for pid in chosen) if r is not None
    ]


def background(db: sqlite3.Connection) -> str:
    try:
        row = db.execute("SELECT value FROM meta WHERE key = 'context'").fetchone()
    except sqlite3.OperationalError:
        return ""
    return row[0] if row else ""


def system_blocks(notes: str, person: Person, public: bool = False) -> list[dict]:
    """The rules and the background notes: the same on every question, so cached."""
    who = dict(name=person.name, surname=person.surname, years=person.years)
    if public:
        rules = PUBLIC_INTRO.format(**who) + ANSWERING + PUBLIC_RULES.format(**who)
    else:
        rules = INTRO.format(**who) + ANSWERING + "\n" + FAMILY_NOTES.format(**who)
    text = rules + ("\n\n<background_notes>\n" + notes.strip() + "\n</background_notes>" if notes else "")
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def _clip(text: str) -> str:
    return text if len(text) <= MAX_PAGE_CHARS else text[:MAX_PAGE_CHARS] + " […]"


def within_budget(pages: list[Page]) -> list[Page]:
    """The best pages whose text fits in one question's budget."""
    kept, total = [], 0
    for p in pages:
        total += len(_clip(p.text))
        if total > MAX_TOTAL_CHARS and kept:
            break
        kept.append(p)
    return kept


def format_pages(pages: list[Page]) -> str:
    if not pages:
        return "<pages>\n(No pages matched this question.)\n</pages>"
    parts = []
    for p in pages:
        text = _clip(p.text)
        attrs = f'id="{p.id}" date="{p.date or "undated"}" author="{p.author or "unknown"}"'
        if p.tags:
            attrs += f' tags="{", ".join(p.tags)}"'
        parts.append(f"<page {attrs}>\n{text}\n</page>")
    return "<pages>\n" + "\n\n".join(parts) + "\n</pages>"


def messages(question: str, history: list[dict], pages: list[Page]) -> list[dict]:
    """Earlier turns as plain text, then this question with the pages retrieved for it."""
    out: list[dict] = []
    for turn in history[-HISTORY_TURNS:]:
        q, a = str(turn.get("q") or "").strip(), str(turn.get("a") or "").strip()
        if q and a:
            out += [{"role": "user", "content": q[:MAX_QUESTION_CHARS]},
                    {"role": "assistant", "content": a[:6000]}]
    out.append({
        "role": "user",
        "content": f"{format_pages(pages)}\n\nPages for this question are above; earlier "
                   f"pages may no longer be shown.\n\nQuestion: {question}",
    })
    return out


def search_query(question: str, history: list[dict]) -> str:
    """What to retrieve with: the question, plus the last one for a follow-up."""
    last = next((str(t.get("q") or "") for t in reversed(history) if t.get("q")), "")
    return f"{question}\n{last}".strip()


def claude_ask(client, on_cost: Callable[[float | None], None] | None = None) -> Ask:
    """The real Ask: Claude, streamed, falling back to another model if it declines.

    `on_cost` is told what each answered question cost in dollars (None if the model that
    answered has no known price), whether or not the answer was complete."""
    import anthropic

    def ask(system: list[dict], msgs: list[dict]) -> Iterator[str]:
        try:
            with client.beta.messages.stream(
                model=MODEL,
                max_tokens=8000,
                system=system,
                messages=msgs,
                output_config={"effort": "medium"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            ) as stream:
                yield from stream.text_stream
                final = stream.get_final_message()
        except anthropic.RateLimitError as e:
            raise GuideError("The guide is busy. Please try again in a minute.") from e
        except anthropic.APIError as e:
            raise GuideError("The guide couldn't answer just now. Please try again.") from e
        if final.stop_reason == "refusal":
            raise GuideError("The guide couldn't answer that one. Try asking another way.")
        if on_cost:
            on_cost(Call.from_response("guide", final).cost)
        u = final.usage
        print(f"guide: {u.input_tokens} in, {u.cache_read_input_tokens or 0} cached, "
              f"{u.output_tokens} out", flush=True)

    return ask


class GuideError(Exception):
    """A failure the person asking should be told about, in these words."""


@dataclass
class Prepared:
    pages: list[Page]
    system: list[dict]
    messages: list[dict]


def prepare(db: sqlite3.Connection, db_path: Path, question: str, history: list[dict],
            embed_query: EmbedQuery, vectors: Vectors,
            person: Person, public: bool = False) -> Prepared:
    """Everything the answer needs from the index, read before any streaming starts."""
    pages = within_budget(retrieve(db, search_query(question, history), embed_query, vectors,
                                   db_path, person))
    return Prepared(pages, system_blocks(background(db), person, public), messages(question, history, pages))


def events(prepared: Prepared, ask: Ask) -> Iterator[dict]:
    """The answer as events: the pages it drew on first, then the text as it arrives."""
    yield {"pages": [{"id": p.id, "name": page_name(p.id), "date": (p.date or "").split(" (")[0], "start": p.start()}
                     for p in prepared.pages]}
    try:
        for text in ask(prepared.system, prepared.messages):
            yield {"text": text}
    except GuideError as e:
        yield {"error": str(e)}
        return
    yield {"done": True}
