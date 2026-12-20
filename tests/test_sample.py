"""The invented archive runs the whole site with no private data, key or download."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from pipeline import overview, person
from pipeline.ids import PageId
from pipeline.sample import SAMPLE, StandInEmbedder, build_sample, draw_scan
from web import guide
from web.app import create_app
from web.invites import make_preview, make_token

SECRET = "sample"


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return build_sample(tmp_path_factory.mktemp("sample"))


@pytest.fixture
def client(site, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    # Plain http, as on someone's own machine: the sign-in has to stick there.
    c = TestClient(create_app(SECRET, StandInEmbedder(), site[0], secure_cookie=False), base_url="http://127.0.0.1")
    c.get(f"/i/{make_token('Visitor', SECRET)}")
    return c


def test_every_page_has_a_scan_and_opens(site, client):
    folder, report = site
    assert (report.bundles, report.pages, report.no_master) == (2, 11, [])
    ids = [r[0] for r in sqlite3.connect(folder / "site.sqlite").execute("SELECT id FROM pages")]
    for pid in ids:
        assert client.get(f"/p/{pid}").status_code == 200
        assert client.get(f"/img/{pid}.jpg").headers["content-type"] == "image/jpeg"


def test_the_homepage_a_bundle_and_search_work(client):
    home = client.get("/").text
    assert "Walter Ashby repaired boats" in home and "The skiff" in home and 'href="/b/B2"' in home
    assert "The garden is ahead of me again" in client.get("/b/B2").text
    found = client.get("/search?q=heron").text
    assert "/p/B2-S1-P1" in found and "/p/B2-S2-P1" in found
    assert "The guide isn’t ready yet" in client.get("/ask").text


def test_the_sample_is_walters_everywhere(client):
    for path in ["/", "/search?q=boat", "/ask", "/b/B1", "/p/B1-S2-P2"]:
        assert "Walter’s writings" in client.get(path).text, path
    client.cookies.clear()
    assert "Walter’s writings" in client.get("/").text  # the refusal page
    rules = guide.system_blocks("", person.load(SAMPLE / "person.yaml"))[0]["text"]
    assert "Walter Ashby (1931–2009)" in rules


def test_the_overview_cites_only_sample_pages():
    known = {p.stem for p in SAMPLE.glob("transcriptions/*/*.md") if PageId.try_parse(p.stem)}
    assert overview.check((SAMPLE / "overview.md").read_text(), known).unknown == []


def test_a_scan_is_drawn_the_same_every_time():
    text = "Dear Edith,\nthe ~~old~~ new [boat?] is [illegible]\n[margin: at last]"
    assert draw_scan("B9-S1-P1", "writing", text).tobytes() == \
        draw_scan("B9-S1-P1", "writing", text).tobytes()


def test_the_sample_has_a_public_version(client):
    client.get(f"/preview/{make_preview('Visitor', SECRET)}")
    letter = client.get("/p/B2-S1-P1").text
    assert "Dear [person A]" in letter and "Edith," not in letter and "<img" not in letter
    assert "<img" in client.get("/p/B2-S3-P1").text
    assert client.get("/p/B1-S3-P2").status_code == client.get("/p/B1-S2-P2").status_code == 404
