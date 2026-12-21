"""The site: browse the bundles and read each page.

An invite link opens the family's full version, read from what `archive site` builds
(pipeline/site.py) in the folder SITE_DATA. A preview link opens the public version at the
same addresses, read from what `archive public` builds (pipeline/public.py) in its `public`
folder. `version_for` picks which a visitor gets, once for each request, and everything
shown comes from that version's folder. Anyone else is refused, until PUBLIC_SITE=open
gives them the public version.

Run locally with `uv run uvicorn web.app:app --reload`, with INVITE_SECRET and SITE_DATA set.
"""

from __future__ import annotations

import json
import os
from collections import deque
import resource
import sqlite3
import sys
import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable
from typing import Protocol

from fastapi import FastAPI, Request
from fastapi.responses import (
    FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader

from pipeline.ids import bundle_name, page_name
from pipeline.person import NOBODY, Person
from web import guide, home as homepage, render, search
from web.spend import DAILY_CAP, SPEND_NAME, Spend
from web.invites import REVOKED_NAME, YEAR, Revoked, read_preview, read_token
from web.visits import PUBLIC, VISITS_NAME, Visits

COOKIE = "invite"
PREVIEW_COOKIE = "preview"
VIEW_COOKIE = "view"  # "public" while someone with an invite looks at the public version
PUBLIC_FOLDER = "public"
DB_NAME = "site.sqlite"
PHOTO = "photo.webp"
TEMPLATES = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"), autoescape=True, trim_blocks=True
)
TEMPLATES.filters.update(bundle_name=bundle_name, page_name=page_name)
MODEL = "BAAI/bge-small-en-v1.5"
QUESTIONS_PER_HOUR = 40
PUBLIC_QUESTIONS_PER_HOUR = 5  # for each visitor
PUBLIC_KEY = "PUBLIC_ANTHROPIC_API_KEY"  # the public guide's own, never the family guide's
CAP_MESSAGE = ("The guide has answered all the questions it can for today. It opens again "
               "tomorrow. Meanwhile you can search his writings.")
MAX_ASK_BYTES = 64_000
MAX_SEARCH_CHARS = 300
# Every response: never framed by another site, never sniffed as another type, and no
# address (an invite link included) passed on to other sites.
SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
TEST_STRING = "He wrote this on the back of a page of sheet music."


class Embedder(Protocol):
    def embed(self, texts: list[str]): ...


@dataclass(frozen=True)
class Version:
    """Which site a visitor gets, and the only folder it may be read from."""

    data: Path | None
    name: str | None = None  # the relative's; nobody's in the public version
    viewer: str | None = None  # in the public version, the relative who switched to it

    @property
    def public(self) -> bool:
        return self.name is None

    @property
    def ready(self) -> bool:
        return self.data is not None and (self.data / DB_NAME).exists()

    def meta(self, key: str) -> str | None:
        if not self.ready:
            return None
        with _database(self.data) as db:
            found = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return found["value"] if found else None

    def person(self) -> Person:
        """Whose writings these are, from the index."""
        found = self.meta("person")
        return Person.from_json(found) if found else NOBODY


def rss_mb() -> float:
    """Resident memory now, in MB (falls back to the peak where /proc is missing)."""
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    return peak_rss_mb()


def peak_rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


def load_embedder() -> Embedder:
    from fastembed import TextEmbedding

    return TextEmbedding(MODEL, cache_dir=os.environ.get("FASTEMBED_CACHE"), threads=1)


def _render(person: Person, template: str, status: int = 200, **values) -> HTMLResponse:
    html = TEMPLATES.get_template(template).render(person=person, **values)
    # Private pages: never kept by a shared cache, and a withheld page goes at once.
    return HTMLResponse(html, status_code=status, headers={"Cache-Control": "private, no-cache"})


@contextmanager
def _database(data: Path):
    """The index, read-only. Opened per request, so a new upload is picked up at once."""
    db = sqlite3.connect(f"{(data / DB_NAME).absolute().as_uri()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        yield db
    finally:
        db.close()


def create_app(secret: str, embedder: Embedder | None = None, data: Path | None = None,
               ask: guide.Ask | None = None, secure_cookie: bool = True,
               public_open: bool = False, public_ask: guide.Ask | None = None,
               spend: Spend | None = None, visits: Visits | None = None) -> FastAPI:
    """`secure_cookie=False` is only for a copy opened over plain http on this machine.
    `public_open` shows the public version to everyone without an invite. `public_ask` is
    the public guide's own Claude (by default one made from PUBLIC_ANTHROPIC_API_KEY, and
    only if that key isn't the family guide's); `spend` counts what it costs each day.
    `visits` counts what each relative does, and keeps what they search and ask."""
    public_version = Version(data / PUBLIC_FOLDER if data is not None else None)

    def _page(version: Version, template: str, status: int = 200, **values) -> HTMLResponse:
        maker = version.meta("maker") if version.public else None
        return _render(version.person(), template, status, public=version.public,
                       guide_on=not version.public or public_guide_on(),
                       maker=json.loads(maker) if maker else None, public_open=public_open,
                       viewer=version.viewer, can_switch=not version.public and public_version.ready,
                       **values)

    state: dict = {"embedder": embedder, "ask": ask}
    vectors, public_vectors = guide.Vectors(), guide.Vectors()
    asked: dict[str, deque] = {}
    spent = spend if spend is not None else (
        Spend(data / SPEND_NAME, cap=_cap()) if data is not None and data.is_dir() else None)

    def public_claude() -> Callable[[Callable], guide.Ask] | None:
        """Makes the public guide's Ask for one question, given what to do with its cost."""
        if public_ask is not None:
            return lambda on_cost: public_ask
        key = os.environ.get(PUBLIC_KEY)
        if not key or key == os.environ.get("ANTHROPIC_API_KEY"):
            return None
        import anthropic

        client = state.setdefault("public_client", anthropic.Anthropic(api_key=key))
        return lambda on_cost: guide.claude_ask(client, on_cost)

    counted = visits if visits is not None else (
        Visits(data / VISITS_NAME) if data is not None and data.is_dir() else None)

    def note(version: Version, kind: str, text: str | None = None) -> None:
        if counted is not None:
            counted.note(version.name or version.viewer or PUBLIC, kind, text)

    def public_guide_on() -> bool:
        return spent is not None and public_claude() is not None
    revoked = Revoked(data / REVOKED_NAME if data is not None else None)

    def guide_ask() -> guide.Ask | None:
        if state["ask"] is None and os.environ.get("ANTHROPIC_API_KEY"):
            import anthropic

            state["ask"] = guide.claude_ask(anthropic.Anthropic())
        return state["ask"]

    def embed_query(text: str):
        model = state["embedder"]
        embed = getattr(model, "query_embed", None) or model.embed
        return list(embed([text]))[0]

    def too_many(name: str, limit: int | None = None) -> bool:
        times = asked.setdefault(name, deque())
        now = time.time()
        while times and now - times[0] > 3600:
            times.popleft()
        if len(times) >= (QUESTIONS_PER_HOUR if limit is None else limit):
            return True
        times.append(now)
        return False

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if state["embedder"] is None:
            before = rss_mb()
            started = time.perf_counter()
            state["embedder"] = load_embedder()
            state["load_seconds"] = round(time.perf_counter() - started, 2)
            state["rss_before_model_mb"] = round(before, 1)
            state["rss_after_model_mb"] = round(rss_mb(), 1)
            dims = len(list(state["embedder"].embed([TEST_STRING]))[0])
            print(
                f"Loaded {MODEL} in {state['load_seconds']}s; test string -> {dims} dims; "
                f"memory {state['rss_before_model_mb']} MB before, "
                f"{round(rss_mb(), 1)} MB after embedding.",
                flush=True,
            )
        yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    # Stylesheets and scripts only: none of the writings, so no invite needed.
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), "static")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            # Keep a copy but check it's current, so a deploy shows on the next page load.
            response.headers["Cache-Control"] = "no-cache"
        response.headers.update(SECURITY_HEADERS)
        if not getattr(request.state, "listed", False):
            response.headers["X-Robots-Tag"] = "noindex"
        return response

    def version_for(request: Request) -> Version | None:
        """The last link opened counts: opening an invite link ends a preview."""
        names = revoked.get()
        token = request.cookies.get(PREVIEW_COOKIE)
        if token and read_preview(token, secret, revoked=names):
            return public_version
        token = request.cookies.get(COOKIE)
        name = read_token(token, secret, revoked=names) if token else None
        if name is not None:
            if request.cookies.get(VIEW_COOKIE) == "public":
                return Version(public_version.data, viewer=name)
            return Version(data, name)
        return public_version if public_open else None

    def refused(status: int = 401) -> HTMLResponse:
        # Says whose writings these are, and nothing else from the family's index.
        return _render(Version(data, "").person(), "refused.html", status, public_open=public_open)

    def missing(version: Version) -> HTMLResponse:
        # The same for a page held back as for one that never was.
        return _page(version, "missing.html", 404)

    def sign_in_with(cookie: str, token: str) -> RedirectResponse:
        response = RedirectResponse("/", status_code=303)
        if cookie != PREVIEW_COOKIE:
            response.delete_cookie(PREVIEW_COOKIE, secure=secure_cookie, httponly=True, samesite="lax")
        response.delete_cookie(VIEW_COOKIE, secure=secure_cookie, httponly=True, samesite="lax")
        response.set_cookie(
            cookie, token, max_age=YEAR, httponly=True, secure=secure_cookie, samesite="lax"
        )
        return response

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/i/{token}")
    def sign_in(token: str):
        name = read_token(token, secret, revoked=revoked.get())
        if name is None:
            return refused()
        if counted is not None:
            counted.note(name, "sign_in")
        return sign_in_with(COOKIE, token)

    @app.get("/preview/{token}")
    def preview(token: str):
        if read_preview(token, secret, revoked=revoked.get()) is None:
            return refused()
        return sign_in_with(PREVIEW_COOKIE, token)

    def back_to(page: str) -> str:
        """Where a switch lands: the same page if one is named, else the homepage."""
        return f"/p/{page}" if guide.PAGE_ID_RE.fullmatch(page) else "/"

    def on_public_site(page_id: str) -> bool:
        if not public_version.ready:
            return False
        with _database(public_version.data) as db:
            return db.execute("SELECT 1 FROM pages WHERE id = ?", (page_id,)).fetchone() is not None

    @app.get("/public")
    def switch_to_public(request: Request, page: str = ""):
        """Someone with an invite looks at the public version, as strangers will see it."""
        token = request.cookies.get(COOKIE)
        if not token or read_token(token, secret, revoked=revoked.get()) is None:
            return refused()
        response = RedirectResponse(back_to(page), status_code=303)
        response.delete_cookie(PREVIEW_COOKIE, secure=secure_cookie, httponly=True, samesite="lax")
        response.set_cookie(VIEW_COOKIE, "public", max_age=YEAR, httponly=True,
                            secure=secure_cookie, samesite="lax")
        return response

    @app.get("/full")
    def switch_to_full(request: Request, page: str = ""):
        """Back from the public version to the family's."""
        response = RedirectResponse(back_to(page), status_code=303)
        response.delete_cookie(VIEW_COOKIE, secure=secure_cookie, httponly=True, samesite="lax")
        return response

    @app.get("/")
    def home(request: Request):
        version = version_for(request)
        if version is None:
            return refused()
        rows = []
        if version.ready:
            with _database(version.data) as db:
                rows = db.execute(
                    "SELECT b.id, b.title, COUNT(*) AS count FROM bundles b "
                    "JOIN pages p ON p.bundle = b.id GROUP BY b.id ORDER BY b.position"
                ).fetchall()
        # The only page search engines may list, and only once it's open to everyone.
        request.state.listed = listed = version.public and public_open
        note(version, "home")
        return _page(version, "home.html", name=version.name, listed=listed,
                     photo=(version.data / PHOTO).exists() if version.data else False,
                     **homepage.context(rows, version.meta("overview"), version.person()))

    @app.get("/photo.webp")
    def photo(request: Request):
        version = version_for(request)
        if version is None:
            return refused()
        path = version.data / PHOTO if version.data is not None else None
        if path is None or not path.exists():
            return missing(version)
        return FileResponse(
            path, media_type="image/webp", headers={"Cache-Control": "private, max-age=86400"}
        )

    @app.get("/b/{bundle_id}")
    def bundle(request: Request, bundle_id: str):
        version = version_for(request)
        if version is None:
            return refused()
        if not version.ready:
            return missing(version)
        with _database(version.data) as db:
            found = db.execute("SELECT * FROM bundles WHERE id = ?", (bundle_id,)).fetchone()
            if found is None:
                return missing(version)
            rows = db.execute(
                "SELECT * FROM pages WHERE bundle = ? ORDER BY position", (bundle_id,)
            ).fetchall()
        pages = [{**r, "start": render.first_words(r["text"])} for r in map(dict, rows)]
        note(version, "bundle")
        return _page(version, "bundle.html", bundle=found, pages=pages)

    @app.get("/p/{page_id}")
    def page(request: Request, page_id: str):
        version = version_for(request)
        if version is None:
            return refused()
        if not version.ready:
            return missing(version)
        with _database(version.data) as db:
            found = db.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()
            if found is None:
                return missing(version)
            note(version, "page")

            def one(where: str, *values) -> str | None:
                row = db.execute(
                    f"SELECT id FROM pages WHERE bundle = ? AND {where} LIMIT 1",
                    (found["bundle"], *values),
                ).fetchone()
                return row["id"] if row else None

            other_side = one("sheet = ? AND side != ?", found["sheet"], found["side"])
            before = one("position < ? ORDER BY position DESC", found["position"])
            after = one("position > ? ORDER BY position", found["position"])
            in_bundle = db.execute(
                "SELECT * FROM bundles WHERE id = ?", (found["bundle"],)
            ).fetchone()
        return _page(
            version, "page.html", page=found, bundle=in_bundle, tags=json.loads(found["tags"]),
            other_side=other_side, before=before, after=after,
            on_public=not version.public and on_public_site(found["id"]),
            # An incidental page's one line is our description, not anyone's words.
            body=render.transcription(
                found["text"], None if found["incidental"] else found["author"], version.person().name
            ),
        )

    @app.get("/search")
    def find(request: Request, q: str = "", bundle: str = "", tag: str = "",
             year_from: str = "", year_to: str = "", start: str = ""):
        version = version_for(request)
        if version is None:
            return refused()
        if not version.ready:
            return missing(version)
        filters = search.Filters(
            bundle=bundle.strip() or None, tag=tag.strip() or None,
            year_from=_year(year_from), year_to=_year(year_to),
        )
        q = q[:MAX_SEARCH_CHARS]
        offset = min(max(_int(start) or 0, 0), 100_000)
        with _database(version.data) as db:
            results = search.search(db, q, filters, offset)
            choices = {"bundles": search.bundles(db), "tags": search.tags(db)}
        asked = bool(q.strip()) or filters.any()
        if asked and not offset:  # a search once, not again for each page of results
            note(version, "search", _search_text(q, filters))
        params = {k: v for k, v in (("q", q), ("bundle", bundle), ("tag", tag),
                                    ("year_from", year_from), ("year_to", year_to)) if v}
        more = offset + len(results.hits) < results.total
        return _page(
            version, "search.html", q=q, filters=filters, results=results, asked=asked, offset=offset,
            next_start=offset + search.PER_PAGE if more else None,
            prev_start=max(offset - search.PER_PAGE, 0) if offset else None,
            params=params, **choices,
        )

    @app.get("/ask")
    def ask_page(request: Request, q: str = ""):
        version = version_for(request)
        if version is None:
            return refused()
        # A suggested question from the homepage: put in the box, never sent on its own.
        ready = version.ready and (public_guide_on() if version.public else guide_ask() is not None)
        return _page(version, "ask.html", ready=ready, q=q.strip()[:guide.MAX_QUESTION_CHARS])

    def visitor_id(request: Request) -> str:
        """Who is asking, as the host's proxy saw them: the last address it appended."""
        forwarded = request.headers.get("x-forwarded-for", "")
        last = forwarded.rsplit(",", 1)[-1].strip()
        return last or (request.client.host if request.client else "unknown")

    @app.post("/ask")
    async def ask_question(request: Request):
        version = version_for(request)
        if version is None:
            return JSONResponse({"error": "invite link needed"}, status_code=401)
        ready = public_guide_on() if version.public else guide_ask() is not None
        if not version.ready or not ready:
            return JSONResponse({"error": "The guide isn't set up yet."}, status_code=503)
        if int(request.headers.get("content-length") or 0) > MAX_ASK_BYTES:
            return JSONResponse({"error": "bad request"}, status_code=413)
        raw = await request.body()
        if len(raw) > MAX_ASK_BYTES:
            return JSONResponse({"error": "bad request"}, status_code=413)
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "bad request"}, status_code=400)
        question = str(body.get("question") or "").strip()
        history = body.get("history") or []
        history = [t for t in history if isinstance(t, dict)] if isinstance(history, list) else []
        if not question:
            return JSONResponse({"error": "Ask a question."}, status_code=400)
        if len(question) > guide.MAX_QUESTION_CHARS:
            return JSONResponse({"error": "That question is too long."}, status_code=400)
        note(version, "question", question)
        if version.public:
            return public_answer(request, version, question, history)
        if too_many(version.name):
            return JSONResponse(
                {"error": "That's a lot of questions for one hour. Please try again later."},
                status_code=429,
            )
        with _database(version.data) as db:
            prepared = guide.prepare(db, version.data / DB_NAME, question, history, embed_query, vectors,
                                     version.person())

        def lines():
            for event in guide.events(prepared, state["ask"]):
                yield json.dumps(event) + "\n"

        return StreamingResponse(
            lines(), media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    def public_answer(request: Request, version: Version, question: str, history: list):
        """A visitor's question: held to the day's spending cap and to their own hourly limit."""
        if guide.asks_who_a_label_is(question):
            return StreamingResponse(
                (json.dumps(e) + "\n" for e in guide.label_answer(version.person())),
                media_type="application/x-ndjson", headers={"Cache-Control": "no-store"},
            )
        if not spent.reserve():  # the cap is the same for everyone, so it comes first
            return JSONResponse({"error": CAP_MESSAGE}, status_code=503)
        if too_many(f"public:{visitor_id(request)}", PUBLIC_QUESTIONS_PER_HOUR):
            spent.release()
            return JSONResponse(
                {"error": "That's all the questions for this hour. Please come back later, "
                          "or search his writings in the meantime."},
                status_code=429,
            )
        try:
            with _database(version.data) as db:
                prepared = guide.prepare(db, version.data / DB_NAME, question, history, embed_query,
                                         public_vectors, version.person(), public=True)
        except BaseException:
            spent.release()
            raise
        counted = []

        def count(cost: float | None) -> None:
            # A model with no known price is charged as the worst case.
            counted.append(spent.reserve_each if cost is None else cost)
            spent.add(counted[-1])

        answer = public_claude()(count)

        def lines():
            streamed = False
            try:
                for event in guide.events(prepared, answer):
                    streamed = streamed or "text" in event
                    yield json.dumps(event) + "\n"
            finally:
                # An answer cut off part-way was still paid for, though its cost never arrived.
                if streamed and not counted:
                    spent.add(spent.reserve_each)
                spent.release()

        return StreamingResponse(
            lines(), media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/img/{page_id}.jpg")
    def image(request: Request, page_id: str):
        version = version_for(request)
        if version is None:
            return refused()
        if not version.ready:
            return missing(version)
        # Only a page in the index is ever served, so a withheld page's image can't be,
        # and the file name is never taken from the address.
        with _database(version.data) as db:
            found = db.execute(
                "SELECT id FROM pages WHERE id = ? AND image != 0", (page_id,)
            ).fetchone()
        path = version.data / "images" / f"{found['id']}.jpg" if found else None
        if path is None or not path.exists():
            return missing(version)
        return FileResponse(
            path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"}
        )

    @app.get("/embed-check")
    def embed_check(request: Request):
        version = version_for(request)
        if version is None or version.public:
            return JSONResponse({"error": "invite link needed"}, status_code=401)
        started = time.perf_counter()
        vectors = list(state["embedder"].embed([TEST_STRING]))
        return {
            "model": MODEL,
            "dimensions": len(vectors[0]),
            "embed_seconds": round(time.perf_counter() - started, 3),
            "load_seconds": state.get("load_seconds"),
            "rss_before_model_mb": state.get("rss_before_model_mb"),
            "rss_after_model_mb": state.get("rss_after_model_mb"),
            "rss_mb": round(rss_mb(), 1),
            "peak_rss_mb": round(peak_rss_mb(), 1),
        }

    return app


def _cap() -> float:
    """The public guide's daily cap in dollars: $1, unless PUBLIC_GUIDE_DAILY_CAP lowers or raises it."""
    try:
        return float(os.environ.get("PUBLIC_GUIDE_DAILY_CAP", ""))
    except ValueError:
        return DAILY_CAP


def _search_text(q: str, filters: search.Filters) -> str:
    """A search as one line: its words, then any filters."""
    parts = [q.strip()] if q.strip() else []
    parts += [f"{k}={v}" for k, v in (("bundle", filters.bundle), ("tag", filters.tag),
                                       ("from", filters.year_from), ("to", filters.year_to)) if v]
    return " ".join(parts)


def _int(value: str) -> int | None:
    try:
        return int(value.strip())
    except ValueError:
        return None


def _year(value: str) -> int | None:
    year = _int(value)
    return year if year is not None and 1900 <= year <= 2100 else None


def _app_from_env() -> FastAPI:
    secret = os.environ.get("INVITE_SECRET")
    if not secret:
        raise RuntimeError("INVITE_SECRET is not set")
    data = os.environ.get("SITE_DATA")
    return create_app(secret, data=Path(data) if data else None,
                      public_open=os.environ.get("PUBLIC_SITE") == "open")


def __getattr__(name: str):
    # `uvicorn web.app:app` builds the real app on first access, so tests can import
    # this module without INVITE_SECRET or the model.
    if name == "app":
        return _app_from_env()
    raise AttributeError(name)
