"""The curator's decision page: one page at a time, with a key for public or held back.

Run by `archive decide`, on the curator's own machine. It is a separate app from the site
(web/app.py) and is left out of the site's image (.dockerignore), because it shows pages
that nobody else may see.

It goes through every page whose vetting result is unsure, then a random sample of the ones
called public. Each decision is saved at once in `public-decisions.yaml`, which is all there
is to resume from. The sample is picked by a fingerprint of the rules and the page ID, so it
is the same after a restart, and a new one once the rules change.
"""

from __future__ import annotations

import difflib
import hashlib
import html
import re
import secrets
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs

import yaml
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from markupsafe import Markup, escape
from starlette.middleware.trustedhost import TrustedHostMiddleware

from pipeline import images, vetting
from pipeline.config import Paths
from pipeline.ids import PageId
from pipeline.initials import InitialsError, People, load_found
from pipeline.person import Person
from pipeline.redact import Redactor
from pipeline.transcription import split
from web import render
from web.app import SECURITY_HEADERS, TEMPLATES

SAMPLE = 20
VERDICTS = {"public": "public", "held-back": "held back"}  # as the form sends them
TOKEN_RE = re.compile(r"[^\W_]+|[^\w\s]|_")
TAG_RE = re.compile(r"(<[^>]*>)")


# --- The questionable words, highlighted in the public text ---


def _find(passage: str, text: str) -> list[tuple[int, int]]:
    """Everywhere the passage is in the text, whatever the case, spacing and punctuation."""
    words = re.findall(r"[^\W_]+", passage)
    if not words:
        return []
    pattern = r"(?<![^\W_])" + r"[\W_]*".join(map(re.escape, words)) + r"(?![^\W_])"
    return [m.span() for m in re.finditer(pattern, text, re.IGNORECASE)]


def highlight(original: str, rendered: str, passages: Iterable[str]) -> tuple[Markup, list[str]]:
    """`rendered` with the passages marked, and the passages that aren't in it.

    The passages are quoted from the original transcription, but the rendered public text
    has labels for names and our marks turned into HTML. So the two texts are lined up word
    by word, and where the original was replaced, what replaced it is marked."""
    parts = TAG_RE.split(rendered)  # text, tag, text, …
    texts = {i: html.unescape(p) for i, p in enumerate(parts) if i % 2 == 0}
    shown = [(i, *m.span(), m[0]) for i, t in texts.items() for m in TOKEN_RE.finditer(t)]
    written = [(*m.span(), m[0]) for m in TOKEN_RE.finditer(original)]
    changes = difflib.SequenceMatcher(
        None, [w[-1] for w in written], [s[-1] for s in shown], autojunk=False).get_opcodes()

    marks: dict[int, list[tuple[int, int]]] = {}
    missing = []
    for passage in passages:
        found = False
        for start, end in _find(passage, original):
            places = []
            inside = [n for n, w in enumerate(written) if w[0] < end and w[1] > start]
            for kind, i1, i2, j1, j2 in changes:
                first, last = max(inside[0], i1), min(inside[-1] + 1, i2)
                if first >= last or j1 == j2:
                    continue
                places += ([j1 + first - i1, j1 + last - i1 - 1] if kind == "equal" else [j1, j2 - 1])
            if not places:
                continue
            found = True
            a, b = shown[min(places)], shown[max(places)]
            for i in range(a[0], b[0] + 1, 2):
                marks.setdefault(i, []).append(
                    (a[1] if i == a[0] else 0, b[2] if i == b[0] else len(texts[i])))
        if not found:
            missing.append(passage)

    for i, spans in marks.items():
        text, out, pos = texts[i], "", 0
        for start, end in sorted(spans):
            start = max(start, pos)
            if text[start:end].strip():
                out += f"{escape(text[pos:start])}<mark>{escape(text[start:end])}</mark>"
                pos = end
        parts[i] = out + str(escape(text[pos:]))
    return Markup("".join(parts)), missing


# --- Saving ---


def save_decision(file: Path, pid: str, decision: dict) -> None:
    """Add or replace one page's decision. Only its own lines are touched, since the curator
    edits the file too and may have left notes in it."""
    before = file.read_text() if file.exists() else ""
    expected = {**vetting.load_decisions(file), pid: decision}
    line = f"{pid}: {{{', '.join(f'{k}: {v!r}' if k == 'page' else f'{k}: {v}' for k, v in decision.items())}}}\n"
    if before and not before.endswith("\n"):
        before += "\n"
    entry = re.compile(rf"^{re.escape(pid)}:.*\n(?:[ \t]+\S.*\n)*", re.MULTILINE)
    after, replaced = entry.subn(lambda m: line, before)
    if not replaced:
        after = before + line
    try:
        right = yaml.safe_load(after) == expected
    except yaml.YAMLError:
        right = False
    if not right:
        raise vetting.VettingError(f"couldn't add {pid} to {file.name}: add it by hand as {line.strip()}")
    tmp = file.with_name(f".{file.name}.tmp")
    tmp.write_text(after)
    tmp.replace(file)


def scan_problem(file: Path) -> str | None:
    """Why the scan can't be shown, or None. macOS can let a file on an external drive be
    seen but not opened, so this opens it."""
    try:
        with file.open("rb") as f:
            f.read(1)
    except FileNotFoundError:
        return "No scan found."
    except OSError as e:
        hint = (" macOS may be keeping this terminal off the drive: see “Decide the unsure pages” in "
                "docs/MANUAL.md." if isinstance(e, PermissionError) else "")
        return f"The scan can’t be opened ({e.strerror}).{hint}"
    return None


# --- What there is to decide ---


@dataclass
class Queue:
    unsure: list[str]
    sample: list[str]
    unvetted: int = 0  # pages with no result that counts, so not here
    results: dict[str, dict] = field(default_factory=dict)

    @property
    def ids(self) -> list[str]:
        return self.unsure + self.sample


def make_queue(paths: Paths, bundles: list[str], person: Person) -> Queue:
    """Decided pages stay in it, so that it is the same each time and they can be looked at again."""
    system = vetting.instructions(paths.rules_file, person)
    rules = vetting.rules_fingerprint(system)
    decisions = vetting.load_decisions(paths.decisions_file)
    queue = Queue([], [])
    public = []
    for bundle in bundles:
        results = vetting.load_results(paths.vetting, bundle)
        for page in vetting.load_pages(paths, [bundle]):
            result = results.get(page.id)
            found = vetting.verdict(page, result, system)
            if found is None:
                queue.unvetted += vetting.verdict(page, None, system, decisions.get(page.id)) is None
            elif found == "unsure":
                queue.unsure.append(page.id)
            elif found == "public":
                public.append(page.id)
            if found:
                queue.results[page.id] = result
    public.sort(key=lambda pid: hashlib.sha256(f"{rules} {pid}".encode()).digest())
    queue.sample = public[:SAMPLE]
    return queue


def create_app(paths: Paths, bundles: list[str], person: Person) -> FastAPI:
    if not paths.initials_file.exists():
        raise InitialsError(f"no {paths.initials_file.name} yet: run `archive initials` first")
    redactor = Redactor(People.load(paths.initials_file), load_found(paths.names_found), person)
    queue = make_queue(paths, bundles, person)
    ids = queue.ids
    places = {pid: n for n, pid in enumerate(ids)}
    form_token = secrets.token_hex(16)  # so that no other website can send a decision
    saving = threading.Lock()

    def file_of(pid: str) -> Path:
        return paths.transcriptions / pid.split("-")[0] / f"{pid}.md"

    def load(pid: str) -> vetting.Page | None:
        return vetting.load_page(file_of(pid), paths.scans) if file_of(pid).exists() else None

    def decided(pid: str, decisions: dict) -> str | None:
        """The decision that counts now. A page withheld meanwhile has nothing left to decide."""
        page = load(pid)
        return vetting.verdict(page, None, "", decisions.get(pid)) if page else "held back"

    def following(place: int) -> str:
        """The address of the first undecided page from this place on."""
        decisions = vetting.load_decisions(paths.decisions_file)
        left = (pid for pid in ids[place:] if decided(pid, decisions) is None)
        return f"/page/{pid}" if (pid := next(left, None)) else "/done"

    def show(template: str, status: int = 200, **values) -> HTMLResponse:
        return HTMLResponse(TEMPLATES.get_template(template).render(person=person, **values), status)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    # Only as this machine's own address, so no website can pose as it.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), "static")

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update({**SECURITY_HEADERS, "Cache-Control": "no-store"})
        return response

    @app.get("/")
    def start():
        return RedirectResponse(following(0), 303)

    @app.get("/page/{pid}")
    def page(pid: str, changed: bool = False):
        found = load(pid) if pid in places else None
        if found is None:
            return show("missing.html", 404)
        fm, text = split(file_of(pid).read_text())
        not_ready = redactor.ready(pid, fm, text)
        public = None if not_ready else redactor.page(pid, fm, text)
        shown = public.frontmatter if public else fm
        result = queue.results[pid]
        body, missing = highlight(
            text, render.transcription(public.text if public else text,
                                       None if fm.get("incidental") else fm.get("author"), person.name),
            result["passages"])
        place = places[pid]
        group = queue.unsure if place < len(queue.unsure) else queue.sample
        return show(
            "decide.html", id=pid, body=body, missing=missing, result=result, changed=changed,
            date=shown.get("date_estimate"), tags=shown.get("tags") or [], not_ready=not_ready,
            redacted=bool(public and public.redacted),
            show_scan=bool(public and public.frontmatter["show_scan"]),
            scan_problem=scan_problem(paths.scans / found.bundle / f"{pid}.jpg"),
            sample=group is queue.sample, number=group.index(pid) + 1, total=len(group),
            decided=decided(pid, vetting.load_decisions(paths.decisions_file)),
            before=ids[place - 1] if place else None, skip=following(place + 1),
            fingerprint=found.fingerprint(), token=form_token)

    @app.post("/page/{pid}")
    async def decide(request: Request, pid: str):
        form = {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}
        found = load(pid) if pid in places else None
        verdict = VERDICTS.get(form.get("verdict", ""))
        if found is None or verdict is None:
            return show("missing.html", 404)
        # Decided on other words than the page has now, or on a tab from before a restart.
        if form.get("page") != found.fingerprint() or form.get("token") != form_token:
            return RedirectResponse(f"/page/{pid}?changed=1", 303)
        with saving:
            if decided(pid, vetting.load_decisions(paths.decisions_file)) != verdict:
                new = {"verdict": verdict}
                if verdict == "public":
                    new["page"] = found.fingerprint()
                save_decision(paths.decisions_file, pid, new)
        return RedirectResponse(following(places[pid] + 1), 303)

    @app.get("/scan/{pid}.jpg")
    def scan(pid: str):
        found = load(pid) if pid in places else None
        file = paths.scans / found.bundle / f"{pid}.jpg" if found else None
        if file is None or scan_problem(file):
            return show("missing.html", 404)
        img = images.fit(images.rotate_clockwise(images.load(file), found.rotation))
        return Response(images.to_jpeg(img), media_type="image/jpeg")

    @app.get("/done")
    def done():
        decisions = vetting.load_decisions(paths.decisions_file)
        now = {pid: decided(pid, decisions) for pid in ids}
        return show("decided.html", unsure=[now[p] for p in queue.unsure],
                    sample=[now[p] for p in queue.sample], unvetted=queue.unvetted,
                    left=[p for p in queue.unsure if now[p] is None],
                    unchecked=[p for p in queue.sample if now[p] is None],
                    bad=[p for p in queue.sample if now[p] == "held back"])

    return app
