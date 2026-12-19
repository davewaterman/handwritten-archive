"""Search: indexed pages only, highlighted matches, and the bundle, tag and year filters."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from pipeline.site import build, years
from tests.test_drive import add_page, set_bundles
from tests.test_web import SECRET, FakeEmbedder
from web import search
from web.app import create_app
from web.invites import make_token


@pytest.fixture
def archive(paths):
    set_bundles(paths, {"B1": {"title": "Letters"}, "B2": {"label": "2010"}})
    add_page(paths, "B1-S1-P1", "Dear Tom, the river was high and we went fishing.",
             tags=["family", "Travel"], date_estimate="2009 (dated on the page)")
    add_page(paths, "B1-S1-P2", "[incidental: an ad for fishing boats]", incidental=True,
             author="other")
    add_page(paths, "B1-S2-P1", "[scratch: fishing sums]", kind="scratch")
    add_page(paths, "B1-S3-P1", "Fishing <again> with the [handwritten: rowing group]",
             tags=["rowing"], date_estimate="2010s (typed)")
    add_page(paths, "B2-S1-P1", "Mine\n[other: Jane]\nGone fishing on Sunday\n[/other]",
             author="mixed", tags=["family"], date_estimate="after 2012")
    add_page(paths, "B2-S2-P1", "A quiet morning by the river.", tags=["meditation"])
    add_page(paths, "B2-S3-P1", "fishing secret", withheld=True)
    build(paths, paths.site)
    return paths


@pytest.fixture
def db(archive):
    con = sqlite3.connect(archive.site / "site.sqlite")
    con.row_factory = sqlite3.Row
    return con


@pytest.fixture
def client(archive):
    c = TestClient(create_app(SECRET, FakeEmbedder(), archive.site), base_url="https://testserver")
    c.get(f"/i/{make_token('Jo', SECRET)}")
    return c


def found(db, q="", **filters):
    return [h["id"] for h in search.search(db, q, search.Filters(**filters)).hits]


def test_only_indexed_pages_are_found(db):
    assert sorted(found(db, "fishing")) == ["B1-S1-P1", "B1-S3-P1", "B2-S1-P1"]


def test_words_match_their_other_forms_and_all_must_be_there(db):
    assert found(db, "fished") == found(db, "fishing")
    assert found(db, "river fishing") == ["B1-S1-P1"]
    assert found(db, '"river was high"') == ["B1-S1-P1"]
    assert found(db, '"high river"') == []


def test_our_markup_is_not_searchable(db):
    assert found(db, "handwritten") == []
    assert found(db, "other") == []
    assert found(db, "rowing group") == ["B1-S3-P1"]


def test_typed_syntax_is_taken_as_words(db):
    for q in ['fish*', 'NOT river', 'text:river', '"', "(", "river AND"]:
        search.search(db, q, search.Filters())  # never raises
    assert found(db, "river (") == found(db, "river")


def test_matches_are_highlighted_and_escaped(db):
    hit = search.search(db, "again", search.Filters()).hits[0]
    assert hit["id"] == "B1-S3-P1"
    assert "<mark>again</mark>" in hit["snippet"]
    assert "&lt;" in hit["snippet"] and "<again>" not in hit["snippet"]


def test_filters_on_bundle_tag_and_year(db):
    assert found(db, "fishing", bundle="B2") == ["B2-S1-P1"]
    assert sorted(found(db, tag="family")) == ["B1-S1-P1", "B2-S1-P1"]
    assert found(db, tag="travel") == ["B1-S1-P1"]
    assert sorted(found(db, "fishing", year_from=2011)) == ["B1-S3-P1", "B2-S1-P1"]
    assert found(db, "fishing", year_to=2009) == ["B1-S1-P1"]
    assert found(db, "river", year_from=2000) == ["B1-S1-P1"]  # undated pages drop out


def test_nothing_asked_finds_nothing(db):
    assert search.search(db, "", search.Filters()).total == 0


@pytest.mark.parametrize("estimate, expected", [
    ("2009 (dated)", (2009, 2009)),
    ("2010s (typed draft; cites 2013 sources)", (2010, 2019)),
    ("after 2007 (cites 2007 sources)", (2007, None)),
    ("Tue 14 Nov 2006 (dated at top)", (2006, 2006)),
    ("2007-06-05 (Tues 5 June 07)", (2007, 2007)),
    ("2009 or 2010", (2009, 2010)),
    ("undated (nearby pages are from 2011)", (2011, 2011)),
    ("unknown", (None, None)),
    (None, (None, None)),
])
def test_years_from_a_date_estimate(estimate, expected):
    assert years(estimate) == expected


def test_search_page(client):
    html = client.get("/search", params={"q": "fishing", "tag": "family"}).text
    assert "2 pages" in html
    assert 'href="/p/B1-S1-P1"' in html and "<mark>fishing</mark>" in html
    assert "B1-S1-P2" not in html and "B2-S3-P1" not in html
    assert "partly others’ words" in html
    assert "Bundle 1, sheet 1, front" in html  # plain words, not the code


def test_pages_name_bundles_and_sheets_in_plain_words(client):
    home = client.get("/").text
    assert "<h3>Bundle 2</h3>" in home and "Each sheet has a front and a back" in home
    bundle = client.get("/b/B1").text
    assert "Bundle 1 · " in bundle and "Sheet 1, front" in bundle
    page = client.get("/p/B1-S1-P1").text
    assert "<h1>Bundle 1, sheet 1, front</h1>" in page
    assert ">B1-S1-P1</span>" in page  # the code stays, small, for citing
    assert 'href="/p/B1-S1-P2"' in page  # and in URLs


def test_search_page_needs_an_invite(client):
    client.cookies.clear()
    r = client.get("/search", params={"q": "fishing"})
    assert r.status_code == 401 and "fishing" not in r.text


def test_search_page_pages_through_results(client, monkeypatch):
    monkeypatch.setattr(search, "PER_PAGE", 2)
    html = client.get("/search", params={"q": "fishing"}).text
    assert "showing 1–2" in html and "start=2" in html
    assert "showing 3–3" in client.get("/search", params={"q": "fishing", "start": "2"}).text


def test_bad_filter_values_are_ignored(client):
    assert client.get("/search", params={"q": "river", "year_from": "soon", "start": "x"}).status_code == 200
