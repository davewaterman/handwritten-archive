"""The site: browse the bundles and read each page, behind an invite link.

It reads what `archive site` builds (pipeline/site.py) from the folder SITE_DATA.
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
from pathlib import Path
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
from web.invites import REVOKED_NAME, YEAR, Revoked, read_token

COOKIE = "invite"
DB_NAME = "site.sqlite"
PHOTO = "photo.webp"
TEMPLATES = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"), autoescape=True, trim_blocks=True
)
TEMPLATES.filters.update(bundle_name=bundle_name, page_name=page_name)
MODEL = "BAAI/bge-small-en-v1.5"
QUESTIONS_PER_HOUR = 40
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
               ask: guide.Ask | None = None, secure_cookie: bool = True) -> FastAPI:
    """`secure_cookie=False` is only for a copy opened over plain http on this machine."""

    def person() -> Person:
        """Whose writings these are, from the index."""
        if not ready():
            return NOBODY
        with _database(data) as db:
            found = db.execute("SELECT value FROM meta WHERE key = 'person'").fetchone()
        return Person.from_json(found["value"]) if found else NOBODY

    def _page(template: str, status: int = 200, **values) -> HTMLResponse:
        return _render(person(), template, status, **values)

    state: dict = {"embedder": embedder, "ask": ask}
    vectors = guide.Vectors()
    asked: dict[str, deque] = {}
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

    def too_many(name: str) -> bool:
        times = asked.setdefault(name, deque())
        now = time.time()
        while times and now - times[0] > 3600:
            times.popleft()
        if len(times) >= QUESTIONS_PER_HOUR:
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
        return response

    def relative(request: Request) -> str | None:
        token = request.cookies.get(COOKIE)
        return read_token(token, secret, revoked=revoked.get()) if token else None

    def refused(status: int = 401) -> HTMLResponse:
        return _page("refused.html", status)

    def missing() -> HTMLResponse:
        return _page("missing.html", 404)

    def ready() -> bool:
        return data is not None and (data / DB_NAME).exists()

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/i/{token}")
    def sign_in(token: str):
        if read_token(token, secret, revoked=revoked.get()) is None:
            return refused()
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            COOKIE, token, max_age=YEAR, httponly=True, secure=secure_cookie, samesite="lax"
        )
        return response

    @app.get("/")
    def home(request: Request):
        name = relative(request)
        if name is None:
            return refused()
        rows, overview = [], None
        if ready():
            with _database(data) as db:
                rows = db.execute(
                    "SELECT b.id, b.title, COUNT(*) AS count FROM bundles b "
                    "JOIN pages p ON p.bundle = b.id GROUP BY b.id ORDER BY b.position"
                ).fetchall()
                found = db.execute("SELECT value FROM meta WHERE key = 'overview'").fetchone()
                overview = found["value"] if found else None
        return _page("home.html", name=name, photo=(data / PHOTO).exists() if data else False,
                     **homepage.context(rows, overview, person()))

    @app.get("/photo.webp")
    def photo(request: Request):
        if relative(request) is None:
            return refused()
        path = data / PHOTO if data is not None else None
        if path is None or not path.exists():
            return missing()
        return FileResponse(
            path, media_type="image/webp", headers={"Cache-Control": "private, max-age=86400"}
        )

    @app.get("/b/{bundle_id}")
    def bundle(request: Request, bundle_id: str):
        if relative(request) is None:
            return refused()
        if not ready():
            return missing()
        with _database(data) as db:
            found = db.execute("SELECT * FROM bundles WHERE id = ?", (bundle_id,)).fetchone()
            if found is None:
                return missing()
            rows = db.execute(
                "SELECT * FROM pages WHERE bundle = ? ORDER BY position", (bundle_id,)
            ).fetchall()
        pages = [{**r, "start": render.first_words(r["text"])} for r in map(dict, rows)]
        return _page("bundle.html", bundle=found, pages=pages)

    @app.get("/p/{page_id}")
    def page(request: Request, page_id: str):
        if relative(request) is None:
            return refused()
        if not ready():
            return missing()
        with _database(data) as db:
            found = db.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()
            if found is None:
                return missing()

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
            "page.html", page=found, bundle=in_bundle, tags=json.loads(found["tags"]),
            other_side=other_side, before=before, after=after,
            # An incidental page's one line is our description, not anyone's words.
            body=render.transcription(
                found["text"], None if found["incidental"] else found["author"], person().name
            ),
        )

    @app.get("/search")
    def find(request: Request, q: str = "", bundle: str = "", tag: str = "",
             year_from: str = "", year_to: str = "", start: str = ""):
        if relative(request) is None:
            return refused()
        if not ready():
            return missing()
        filters = search.Filters(
            bundle=bundle.strip() or None, tag=tag.strip() or None,
            year_from=_year(year_from), year_to=_year(year_to),
        )
        q = q[:MAX_SEARCH_CHARS]
        offset = min(max(_int(start) or 0, 0), 100_000)
        with _database(data) as db:
            results = search.search(db, q, filters, offset)
            choices = {"bundles": search.bundles(db), "tags": search.tags(db)}
        asked = bool(q.strip()) or filters.any()
        params = {k: v for k, v in (("q", q), ("bundle", bundle), ("tag", tag),
                                    ("year_from", year_from), ("year_to", year_to)) if v}
        more = offset + len(results.hits) < results.total
        return _page(
            "search.html", q=q, filters=filters, results=results, asked=asked, offset=offset,
            next_start=offset + search.PER_PAGE if more else None,
            prev_start=max(offset - search.PER_PAGE, 0) if offset else None,
            params=params, **choices,
        )

    @app.get("/ask")
    def ask_page(request: Request, q: str = ""):
        if relative(request) is None:
            return refused()
        # A suggested question from the homepage: put in the box, never sent on its own.
        return _page("ask.html", ready=ready() and guide_ask() is not None,
                     q=q.strip()[:guide.MAX_QUESTION_CHARS])

    @app.post("/ask")
    async def ask_question(request: Request):
        name = relative(request)
        if name is None:
            return JSONResponse({"error": "invite link needed"}, status_code=401)
        if not ready() or guide_ask() is None:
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
        if too_many(name):
            return JSONResponse(
                {"error": "That's a lot of questions for one hour. Please try again later."},
                status_code=429,
            )
        with _database(data) as db:
            prepared = guide.prepare(db, data / DB_NAME, question, history, embed_query, vectors,
                                     person())

        def lines():
            for event in guide.events(prepared, state["ask"]):
                yield json.dumps(event) + "\n"

        return StreamingResponse(
            lines(), media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/img/{page_id}.jpg")
    def image(request: Request, page_id: str):
        if relative(request) is None:
            return refused()
        if not ready():
            return missing()
        # Only a page in the index is ever served, so a withheld page's image can't be,
        # and the file name is never taken from the address.
        with _database(data) as db:
            found = db.execute(
                "SELECT id FROM pages WHERE id = ? AND image != 0", (page_id,)
            ).fetchone()
        path = data / "images" / f"{found['id']}.jpg" if found else None
        if path is None or not path.exists():
            return missing()
        return FileResponse(
            path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"}
        )

    @app.get("/embed-check")
    def embed_check(request: Request):
        if relative(request) is None:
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
    return create_app(secret, data=Path(data) if data else None)


def __getattr__(name: str):
    # `uvicorn web.app:app` builds the real app on first access, so tests can import
    # this module without INVITE_SECRET or the model.
    if name == "app":
        return _app_from_env()
    raise AttributeError(name)
