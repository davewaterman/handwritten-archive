"""The guide: what it retrieves, what it sends Claude, and how the answer reaches the page."""

from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from pipeline.site import build, passages
from tests.conftest import FakeEmbed
from tests.test_drive import add_page, set_bundles
from tests.test_web import SECRET
from tests.conftest import WALTER
from web import app as web_app
from web import guide
from web.app import create_app
from web.invites import make_token


class QueryEmbedder:
    def embed(self, texts):
        return FakeEmbed()(list(texts))


@pytest.fixture
def archive(paths):
    set_bundles(paths, {"B1": {"title": "Letters"}})
    paths.context_file.parent.mkdir(parents=True, exist_ok=True)
    paths.context_file.write_text("Tom Ashby: his first son.")
    add_page(paths, "B1-S1-P1", "We took the canoe down the river and went fishing all morning.",
             tags=["travel"], date_estimate="2009 (dated)")
    add_page(paths, "B1-S1-P2", "[incidental: river fishing boats for sale]", incidental=True,
             author="other")
    add_page(paths, "B1-S2-P1", "[scratch: river fishing sums]", kind="scratch")
    add_page(paths, "B1-S3-P1", "river fishing account number", withheld=True)
    add_page(paths, "B1-S4-P1", "I wrote to Tom about the harbour and the storm.\n"
             "[other: Jane]\nFishing on the river is love\n[/other]", author="mixed")
    add_page(paths, "B1-S5-P1", "Music and my guitar, every morning.")
    build(paths, paths.site)
    return paths


@pytest.fixture
def db(archive):
    con = sqlite3.connect(archive.site / "site.sqlite")
    con.row_factory = sqlite3.Row
    return con


def retrieve(db, archive, q):
    return guide.retrieve(db, q, lambda t: FakeEmbed().vector(t), guide.Vectors(),
                          archive.site / "site.sqlite", WALTER)


def test_never_retrieves_incidental_scratch_or_withheld_pages(db, archive):
    found = [p.id for p in retrieve(db, archive, "river fishing boats sums account")]
    assert set(found) == {"B1-S1-P1", "B1-S4-P1", "B1-S5-P1"}  # every indexed page, no others
    assert set(found).isdisjoint({"B1-S1-P2", "B1-S2-P1", "B1-S3-P1"})
    stored = {r[0] for r in db.execute("SELECT DISTINCT page FROM passages")}
    assert stored == {"B1-S1-P1", "B1-S4-P1", "B1-S5-P1"}


def test_meaning_finds_pages_without_the_same_words(db, archive):
    # "guitar" shares no keyword with "what music did he play" but the embeddings agree.
    assert retrieve(db, archive, "what music did he play")[0].id == "B1-S5-P1"


def test_keywords_find_pages_too(db, archive):
    assert retrieve(db, archive, "the canoe")[0].id == "B1-S1-P1"


def test_unrelated_question_retrieves_little(db, archive):
    assert guide.keyword_query("What did Walter think about?", WALTER) is None


def test_claude_gets_whole_pages_with_authorship_and_the_rules(db, archive):
    prepared = guide.prepare(db, archive.site / "site.sqlite", "the harbour", [],
                             lambda t: FakeEmbed().vector(t), guide.Vectors(), WALTER)
    system = prepared.system[0]["text"]
    assert "Never speak as him" in system and "Cite only page IDs given to you" in system
    assert "Tom Ashby: his first son." in system
    last = prepared.messages[-1]["content"]
    assert '<page id="B1-S4-P1"' in last and 'author="mixed"' in last
    assert "[other: Jane]" in last and last.endswith("Question: the harbour")


def test_follow_ups_carry_earlier_turns(db, archive):
    history = [{"q": "What about the river?", "a": "He went fishing [B1-S1-P1]."}]
    msgs = guide.messages("And later?", history, [])
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert "No pages matched" in msgs[-1]["content"]
    assert guide.search_query("And later?", history) == "And later?\nWhat about the river?"


def test_passages_split_long_pages_at_paragraphs():
    text = "\n\n".join([" ".join(["word"] * 100)] * 3) + "\n\n" + " ".join(["long"] * 400)
    pieces = passages(text, words=150)
    assert all(len(p.split()) <= 150 for p in pieces)
    assert sum(len(p.split()) for p in pieces) == 700


def test_embeddings_are_reused_between_builds(archive):
    assert build(archive, archive.site).embedded == 0
    add_page(archive, "B1-S6-P1", "A new page about the harbour.")
    assert build(archive, archive.site).embedded == 1


@pytest.fixture
def asked():
    return []


@pytest.fixture
def client(archive, asked):
    def ask(system, messages):
        asked.append((system, messages))
        yield "He went fishing on the river "
        yield "[B1-S1-P1] and made up [B9-S9-P9]."

    c = TestClient(create_app(SECRET, QueryEmbedder(), archive.site, ask=ask),
                   base_url="https://testserver")
    c.get(f"/i/{make_token('Jo', SECRET)}")
    return c


def events(r):
    return [json.loads(line) for line in r.text.splitlines() if line]


def test_answer_streams_pages_then_text(client, asked):
    r = client.post("/ask", json={"question": "Did he go fishing on the river?"})
    assert r.status_code == 200
    ev = events(r)
    ids = [p["id"] for p in ev[0]["pages"]]
    assert ids[0] == "B1-S1-P1" and "B1-S1-P2" not in ids
    assert ev[0]["pages"][0]["name"] == "Bundle 1, sheet 1, front"  # link text for citations
    assert "".join(e.get("text", "") for e in ev).startswith("He went fishing")
    assert ev[-1] == {"done": True}
    assert len(asked) == 1


def test_errors_reach_the_page_in_plain_words(archive):
    def ask(system, messages):
        raise guide.GuideError("The guide is busy.")
        yield  # pragma: no cover

    c = TestClient(create_app(SECRET, QueryEmbedder(), archive.site, ask=ask),
                   base_url="https://testserver")
    c.get(f"/i/{make_token('Jo', SECRET)}")
    assert events(c.post("/ask", json={"question": "river"}))[-1] == {"error": "The guide is busy."}


def test_ask_needs_an_invite(client, asked):
    client.cookies.clear()
    assert client.post("/ask", json={"question": "river"}).status_code == 401
    assert client.get("/ask").status_code == 401
    assert asked == []


def test_bad_questions_are_refused(client, asked):
    assert client.post("/ask", json={"question": "  "}).status_code == 400
    assert client.post("/ask", json={"question": "x" * 2000}).status_code == 400
    assert client.post("/ask", content=b"nope").status_code == 400
    assert asked == []


def test_questions_are_limited_per_person(client, monkeypatch):
    monkeypatch.setattr(web_app, "QUESTIONS_PER_HOUR", 2)
    assert client.post("/ask", json={"question": "river"}).status_code == 200
    assert client.post("/ask", json={"question": "river"}).status_code == 200
    assert client.post("/ask", json={"question": "river"}).status_code == 429


def test_without_a_key_the_guide_says_it_isnt_ready(archive, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    c = TestClient(create_app(SECRET, QueryEmbedder(), archive.site), base_url="https://testserver")
    c.get(f"/i/{make_token('Jo', SECRET)}")
    assert "isn’t ready yet" in c.get("/ask").text
    assert c.post("/ask", json={"question": "river"}).status_code == 503


def test_ask_page_links_only_pages_the_guide_was_given(client):
    html = client.get("/ask").text
    assert "known.has(id)" in html


def test_oversized_or_malformed_requests_are_refused(client, asked):
    big = {"question": "river", "history": [{"q": "x" * 1000, "a": "y" * 1000}] * 100}
    assert client.post("/ask", json=big).status_code == 413
    assert client.post("/ask", json={"question": "river", "history": "nope"}).status_code == 200
    assert client.post("/ask", json=["a list"]).status_code == 400
    assert len(asked) == 1


def test_every_response_carries_security_headers(client):
    for r in (client.get("/ask"), client.get("/search?q=river"), client.get("/health")):
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["referrer-policy"] == "no-referrer"
        assert r.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("evil", ["'; DROP TABLE pages; --", '" OR 1=1 --', "NEAR(a b)",
                                  "x' UNION SELECT text FROM pages --", "<script>x</script>"])
def test_hostile_input_is_only_ever_data(client, archive, evil):
    for params in ({"q": evil}, {"bundle": evil, "q": "river"}, {"tag": evil},
                   {"q": "river", "year_from": evil, "start": evil}):
        r = client.get("/search", params=params)
        assert r.status_code == 200 and "<script>x" not in r.text
    for path in (f"/p/{evil}", f"/b/{evil}", f"/img/{evil}.jpg"):
        assert client.get(path).status_code == 404
    assert client.post("/ask", json={"question": evil}).status_code == 200
    db = sqlite3.connect(archive.site / "site.sqlite")
    assert db.execute("SELECT COUNT(*) FROM pages").fetchone()[0] == 5
