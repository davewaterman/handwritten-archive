"""Claude as the screening and transcription model (Anthropic API).

Screening (Haiku, cheap) looks at both sides of a sheet at once: which way is
up, and what is on each side. Transcription (Sonnet) only sees sides worth
transcribing, already upright.
"""

from __future__ import annotations

import base64
from typing import Literal

import anthropic
from PIL import Image
from pydantic import BaseModel, Field

from pipeline import images, usage
from pipeline.person import Person
from pipeline.screening import SideFacts
from pipeline.transcribe import PageResult, TranscriptionError

DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_SCREEN_MODEL = "claude-haiku-5-5"
# How much of the previous page's transcription to send as context (its end).
PREVIOUS_CHARS = 6000

SCREEN_PROMPT = """\
These images are from a box of loose papers kept by a man named {name}. They \
show {what}. Each side is shown as four copies, A to D, each turned a \
different way.

For each side, in order, report:
- upright: the copy (A, B, C or D) that shows the side the right way up, so its \
main text reads normally from left to right and top to bottom. If there is no \
text, judge by the drawing or layout. If the side is blank, pick any.
- blank: true if there is nothing on the side but paper, smudges, or faint \
show-through of writing from the other side. Show-through reads back to front, \
and when you are shown both sides it is the mirror image of the other side's \
writing, in the same place on the sheet. Faint pencil writing that reads the right way round is not blank, however hard \
it is to read. If you aren't sure, say false: a blank side sent on costs a \
little, but a page of his writing called blank is lost.
- handwriting: how much handwriting is on the side. "none"; "note" for a few \
words or numbers jotted down (a phone number, a date, a name); "writing" for \
anything more (sentences, lists, letters, notes that run to several lines, \
diagrams or drawings by hand).
- printed: true if the side has typed, printed, or photocopied text or images.
- routine: true if the printed matter is routine paperwork with nothing to read \
for its own sake: a bill, bank or account statement, receipt, invoice, \
pre-printed form, ad, flyer, junk mail, packaging, a printer test page. False \
for printed matter someone might keep to read: an article, a letter, a church \
or organisation text, a reading list, sheet music, a printed journal or email. \
False if there is no printed matter.
- description: one short line saying what is on the side, including any words \
jotted on it, e.g. "newspaper subscription ad" or "library \
overdue-book notice, dated 4-12-08 in his hand" or "handwritten journal \
entry about regrets"."""


class SideReport(BaseModel):
    upright: Literal["A", "B", "C", "D"]
    blank: bool
    handwriting: Literal["none", "note", "writing"]
    printed: bool
    routine: bool
    description: str


class SheetReport(BaseModel):
    sides: list[SideReport]


SYSTEM_PROMPT = """\
You transcribe pages from a box of handwritten writings by a man named {name}, \
for his family's private archive. Each image is one side of one sheet of paper, \
already turned the right way up. It has his handwriting on it, or it is printed \
matter he kept for its own sake. Transcribe faithfully: the family needs to read \
exactly what is on the page, not a cleaned-up version.

Transcription conventions:
- Keep his line breaks exactly as written. Correct plain misspellings of \
ordinary words ("benifits" becomes "benefits", "equaly" becomes "equally"), \
but keep his wording, grammar, abbreviations, and punctuation: never reword, \
modernise, or complete anything. Only correct a word you can read; if you \
aren't sure which word he wrote, it is a guess and gets marked as one.
- Crossed-out text becomes ~~text~~, but only when a line is drawn through the \
words or they are scribbled out. If you can't tell, leave them plain. Underlined, bold, gone-over, or overwritten \
words are not crossed out: write them as plain text. When a word is overwritten \
with another, write only the final word.
  He often goes back over words to darken them, so heavy, doubled, or messy \
strokes are usually gone-over, not crossed out. Before you write ~~ around \
any words, read the line without them. When he crosses something out, he \
replaces it with the words that follow or just drops it, so the line still \
reads correctly without it. If the line no longer makes sense without those \
words, they are not crossed out, however they look: write them plain. \
Worked example: "I wrote the whole ~~letter~~ note again" is right, because \
"I wrote the whole note again" reads correctly and "note" replaces "letter". \
In "the garden was quiet and green by June", "quiet" and "green" are never \
crossed out, even if they look darker or messier than their neighbours, \
because "the garden was and by June" makes no sense.
- Write every word once. Don't repeat a line, a heading, or an inserted word as \
both main text and a margin note: an insertion written above a line goes into \
the line where its caret or position puts it.
- Margin notes become [margin: …], placed where they sit relative to the main text.
- A word you can make a reasonable guess at becomes [word?]: your guess, with a \
question mark, inside brackets, and nothing else; never word[?], word [?], or \
word [word?]. Text you can't read at all becomes [illegible]. Mark every \
uncertain word this way; the family only checks the marked words, so an \
unmarked guess will never be caught. If a line you've read doesn't make sense, \
your reading is a guess: mark the words you're unsure of rather than writing \
confident nonsense. \
A name you can't confirm from the guide below is a guess too. His handwriting \
is hard: expect many marks on most pages, and a hard page with none is almost \
certainly wrong.
- Printed text on the page is transcribed too, with his handwriting on it \
marked where it sits, e.g. [handwritten: call Tues].
- Use only the bracket forms listed in these instructions. Don't describe pen \
strokes, lines, asterisks, underlining, layout, or the edges of the photo, and \
add no notes or commentary of your own. Text cut off at an edge is [illegible]. \
If he wrote brackets himself, keep them as he wrote them.
- A page in two or more columns is transcribed one column at a time, top to \
bottom, never line by line across the columns.
- He often runs a weekday into am or pm, e.g. "Satam" or "Thurspm" (Saturday \
morning, Thursday afternoon). Read it that way, not as a word.

Every page gets an author, saying whose words are on it:
- "subject": everything on the page is his (his handwriting, or something he \
typed or printed himself).
- "other": none of it is his, e.g. a church text, an article, or a letter to \
him that he kept. A few words he jotted on someone else's printed page don't \
change this; mark them [handwritten: …].
- "mixed": both his words and other people's, e.g. a printed email thread with \
his replies. On a mixed page, wrap each passage by someone else in markers \
naming who wrote it, as far as the page shows:
  [other: Jane Smith, email of 3 Jun 2009]
  …their words…
  [/other]
  Leave his own passages unmarked. In emails, the sender's name or \
address tells you whose each message is.

Deciding whose words they are:
- Handwriting is his unless the page shows otherwise.
- Typed or printed text is someone else's unless the page shows it is his: his \
name as author or sender, a letter or email he signs, or first-person journal \
entries in his own plain, personal voice. Reading lists, forms, articles, \
clinical, legal or official documents, ads, and church or organisation texts \
are someone else's, even when the subject matters to him.
- He sometimes compiled his journal entries, his letters, and emails he \
received into one typed document. There, typography often separates the \
voices: when an email to him has replies set in italics (or indented, or \
quoted with >) between the sender's paragraphs, the replies are his. Keep \
track of which voice is which all the way down the page, and stay consistent: \
if italics mark his replies, every italic passage on the page is his, \
including ones after the other person's sign-off.
- A page that begins mid-sentence or mid-letter carries on whoever was \
speaking at the end of the previous page (given below when there is one).
- When he quotes his own earlier words (for example in a note forwarding \
part of an exchange), those words are still his: don't mark them as other.
- Name each other writer as the page shows them: a signature ("Ellen") is \
better than an account name in an email header.
- If you can't tell whose a passage is, mark it [other: unclear who] and keep \
going.

Every page gets a kind:
- "writing": handwritten prose or notes.
- "printed": typed or computer-printed.
- "diagram": writing laid out with arrows or boxes. Write each connection on \
its own line, like [diagram: work → tired → no time for music], then one sentence \
describing the layout.
- "drawing": a picture or full-page graphic. Write [drawing: short \
description] and transcribe any words in it.
- "scratch": unlabeled arithmetic, doodles, anything with no meaning to \
recover. Write only a one-line [scratch: …] description. Long division with \
unlabeled numbers is always scratch: don't transcribe the figures or interpret them.

Also give:
- date_estimate: your best guess at when the page was written, with its basis in \
parentheses, e.g. "2006 (dated in text)" or "late 1990s (from a reference to …)". \
Use null if there is nothing to go on. Don't guess from handwriting style alone. \
If the page gives only part of a date (a day and month, or a weekday), use the \
nearby pages' dates given with the page to pick the likely year, check it \
against the weekday if one is written, and say so in the basis, e.g. "2025 \
(Thu 12 Mar on the page; nearby pages are from March 2025)". \
Don't repeat a date you read in the text as a bracketed guess in the text itself.
- page_number: the page's own number if one is printed or written on it as page numbering (e.g. "258", "iv", "3 of 5"), exactly as shown; null if there is none. Not dates, phone numbers, or other numbers in the text. Still transcribe the number in the text where it sits.
- tags: two to five short lowercase topic tags (e.g. family, music, health, money, \
work, garden) that would help a relative find related pages. Tags say what \
the page is about, never what it looks like (not "handwritten", "faint", \
"sketch"). Empty for scratch.

Return text as plain text with the bracket conventions above, no commentary."""

CONTEXT_INTRO = """Below is a short, hand-checked guide to the people, places, topics and writing habits that recur in {name}'s pages. Use it to recognise names and terms in hard handwriting, and to tell whose words are whose. It is a help for reading, not a source of text: if the handwriting doesn't clearly support a name or word from the guide, mark it as uncertain ([Anna?]) as you would any other guess. Never add anything to the transcription that isn't on the page.

<context>
{context}
</context>"""


def system_blocks(context: str | None, person: Person) -> list[dict]:
    """The transcription system prompt, cached. The context goes last, so the
    fixed instructions stay a cached prefix even when the context changes."""
    blocks = [{"type": "text", "text": SYSTEM_PROMPT.format(name=person.name)}]
    if context:
        blocks.append({"type": "text", "text": CONTEXT_INTRO.format(name=person.name, context=context)})
    blocks[-1]["cache_control"] = {"type": "ephemeral"}
    return blocks


class PageOutput(BaseModel):
    author: Literal["subject", "other", "mixed"]
    kind: Literal["writing", "printed", "diagram", "drawing", "scratch"]
    date_estimate: str | None = Field(description="Best guess with basis, or null")
    page_number: str | None = Field(description="The page's own numbering as shown, or null")
    tags: list[str]
    text: str


def _image_block(img: Image.Image) -> dict:
    data = base64.standard_b64encode(images.to_jpeg(images.fit(img))).decode("ascii")
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}


def _check(response) -> None:
    if response.stop_reason == "refusal":
        details = getattr(response, "stop_details", None)
        raise TranscriptionError(f"model declined ({getattr(details, 'category', None)})")
    if response.stop_reason == "max_tokens":
        raise TranscriptionError("response hit max_tokens")


class Claude:
    def __init__(
        self,
        person: Person,
        model: str = DEFAULT_MODEL,
        screen_model: str = DEFAULT_SCREEN_MODEL,
        context: str | None = None,
        client: anthropic.Anthropic | None = None,
    ):
        self.model = model
        self.screen_model = screen_model
        self.context = context
        self.person = person
        self.client = client or anthropic.Anthropic()
        self._calls: list[usage.Call] = []

    def drain_usage(self) -> list[usage.Call]:
        calls, self._calls = self._calls, []
        return calls

    def screen(self, sides: list[Image.Image]) -> list[SideFacts]:
        if len(sides) == 1:
            what = "one side of a sheet (its other side is blank or wasn't captured)"
        else:
            what = "both sides of one sheet: side 1 is the front, side 2 the back"
        content: list[dict] = []
        for n, img in enumerate(sides, start=1):
            thumb = images.fit(img, long_edge=1000)
            for letter, degrees in zip("ABCD", images.ROTATIONS):
                content.append({"type": "text", "text": f"Side {n}, copy {letter}:"})
                content.append(_image_block(images.rotate_clockwise(thumb, degrees)))
        content.append({"type": "text", "text": SCREEN_PROMPT.format(name=self.person.name, what=what)})
        try:
            response = self.client.messages.parse(
                model=self.screen_model,
                max_tokens=8000,
                messages=[{"role": "user", "content": content}],
                output_format=SheetReport,
            )
        except anthropic.APIError as e:
            raise TranscriptionError(f"screening request failed: {e}") from e
        self._calls.append(usage.Call.from_response("screen", response))
        _check(response)
        reports = response.parsed_output.sides
        if len(reports) != len(sides):
            raise TranscriptionError(
                f"screening described {len(reports)} sides, expected {len(sides)}"
            )
        return [
            SideFacts(
                rotation=images.ROTATIONS["ABCD".index(r.upright)],
                blank=r.blank,
                handwriting=r.handwriting,
                printed=r.printed,
                description=r.description.strip(),
                routine=r.routine,
            )
            for r in reports
        ]

    def transcribe(
        self,
        img: Image.Image,
        page_id: str,
        label: str | None,
        previous: str | None = None,
        nearby_dates: list[tuple[str, str]] | None = None,
    ) -> PageResult:
        context = f"Page {page_id}."
        if label:
            context += f" The bundle's label reads: {label!r}."
        if nearby_dates:
            context += (
                "\n\nDate estimates of pages near this one in the bundle (pages "
                "kept together are usually from around the same time):\n"
                + "\n".join(f"- {pid}: {date}" for pid, date in nearby_dates)
            )
        if previous:
            context += (
                "\n\nThe page before this one in the bundle was transcribed as below. "
                "Use it only to follow who is speaking where this page carries on "
                "from it (a letter or email that started there); don't transcribe it "
                "again.\n<previous_page>\n" + previous[-PREVIOUS_CHARS:] + "\n</previous_page>"
            )
        try:
            response = self.client.messages.parse(
                model=self.model,
                max_tokens=16000,
                system=system_blocks(self.context, self.person),
                messages=[{
                    "role": "user",
                    "content": [_image_block(img), {"type": "text", "text": context}],
                }],
                output_format=PageOutput,
            )
        except anthropic.APIError as e:
            raise TranscriptionError(f"transcription request failed: {e}") from e
        self._calls.append(usage.Call.from_response("transcription", response))
        _check(response)
        out = response.parsed_output
        return PageResult(
            author=out.author,
            kind=out.kind,
            text=out.text,
            date_estimate=out.date_estimate,
            page_number=(out.page_number or "").strip() or None,
            tags=[t.strip().lower() for t in out.tags if t.strip()],
            model=response.model,
        )
