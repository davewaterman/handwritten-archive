"""The site's index, and reading it: what's in, what's left out, and what each page shows."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from pipeline.site import build
from tests.test_drive import add_page, page_md, set_bundles
from tests.test_web import SECRET, FakeEmbedder
from web import render
from web.app import create_app
from web.invites import make_token


@pytest.fixture
def archive(paths):
    set_bundles(paths, {"B1": {"title": "Letters <home>"}, "B2": {"label": "2006"}, "X1": {}})
    add_page(paths, "B1-S1-P1", "Dear Tom", tags=["family"], date_estimate="2009 (dated)")
    add_page(paths, "B1-S1-P2", "[incidental: an ad]", incidental=True, author="other")
    add_page(paths, "B1-S2-P1", "my account number")
    add_page(paths, "B1-S2-P2", "the back of it")
    add_page(paths, "B1-S10-P1", "[scratch: sums]", kind="scratch")
    add_page(paths, "B2-S1-P1", "Ours\n[other: Jane <j@x.org>]\nSee you Sunday\n[/other]\nMine",
             author="mixed")
    add_page(paths, "X1-S1-P1", "a sample")
    withhold(paths, "B1-S2-P1")
    return paths


def withhold(paths, pid):
    (paths.transcriptions / pid.split("-")[0] / f"{pid}.md").write_text(
        page_md(pid, "my account number", withheld=True))


def ids(paths, table):
    db = sqlite3.connect(paths.site / "site.sqlite")
    return [r[0] for r in db.execute(f"SELECT id FROM {table} ORDER BY position")]


@pytest.fixture
def client(archive):
    build(archive, archive.site)
    c = TestClient(create_app(SECRET, FakeEmbedder(), archive.site), base_url="https://testserver")
    c.get(f"/i/{make_token('Jo', SECRET)}")
    return c


def test_only_indexed_pages_are_indexed(archive):
    build(archive, archive.site)
    assert ids(archive, "indexed_pages") == ["B1-S1-P1", "B1-S2-P2", "B2-S1-P1"]


def test_the_site_takes_the_name_from_the_data_folder(archive):
    from pipeline.person import PersonError

    archive.person_file.write_text("name: Edith\nsurname: Ashby\nyears: 1928–2011\n")
    build(archive, archive.site)
    c = TestClient(create_app(SECRET, FakeEmbedder(), archive.site), base_url="https://testserver")
    assert "Edith’s writings" in c.get("/").text  # the refusal page
    archive.person_file.unlink()
    with pytest.raises(PersonError, match="person.yaml"):
        build(archive, archive.site)


def test_every_page_but_withheld_ones_and_samples_can_be_read_in_box_order(archive):
    build(archive, archive.site)
    assert ids(archive, "pages") == ["B1-S1-P1", "B1-S1-P2", "B1-S2-P2", "B1-S10-P1", "B2-S1-P1"]
    assert not (archive.site / "images" / "B1-S2-P1.jpg").exists()


def test_the_guide_s_background_leaves_out_review_marks(archive):
    archive.context_file.parent.mkdir(parents=True, exist_ok=True)
    archive.context_file.write_text("- **Tom Ashby**: his first son. (checked)\n")
    build(archive, archive.site)
    db = sqlite3.connect(archive.site / "site.sqlite")
    (stored,) = db.execute("SELECT value FROM meta WHERE key = 'context'").fetchone()
    assert stored == "- **Tom Ashby**: his first son.\n"


def test_withholding_a_page_later_removes_its_web_copy(archive):
    build(archive, archive.site)
    withhold(archive, "B1-S2-P2")
    report = build(archive, archive.site)
    assert report.images_removed == ["B1-S2-P2"]
    assert "B1-S2-P2" not in ids(archive, "pages")


def test_only_changed_web_copies_are_remade(archive):
    build(archive, archive.site)
    assert build(archive, archive.site).images_written == []
    add_page(archive, "B1-S1-P1", "Dear Tom", rotation=90)
    assert build(archive, archive.site).images_written == ["B1-S1-P1"]


def test_browse_lists_bundles_by_title_then_their_pages(client):
    home = client.get("/").text
    assert "Letters &lt;home&gt;" in home and "2006" in home and "X1" not in home
    listing = client.get("/b/B1").text
    assert "Dear Tom" in listing and "B1-S1-P2" in listing and "B1-S2-P1" not in listing


def test_page_reader_shows_scan_text_date_tags_and_other_side(client):
    html = client.get("/p/B1-S1-P1").text
    for part in ("/img/B1-S1-P1.jpg", "Dear Tom", "2009 (dated)", "family", 'href="/p/B1-S1-P2"'):
        assert part in html
    assert client.get("/img/B1-S1-P1.jpg").headers["content-type"] == "image/jpeg"


def test_incidental_and_scratch_pages_can_be_read(client):
    back = client.get("/p/B1-S1-P2")
    assert back.status_code == 200 and "an ad" in back.text and 'href="/p/B1-S1-P1"' in back.text
    assert client.get("/p/B1-S10-P1").status_code == 200


def test_withheld_page_is_nowhere_even_if_its_image_was_left_behind(client, archive):
    (archive.site / "images" / "B1-S2-P1.jpg").write_bytes(b"left behind")
    assert client.get("/p/B1-S2-P1").status_code == 404
    assert client.get("/img/B1-S2-P1.jpg").status_code == 404
    assert "B1-S2-P1" not in client.get("/p/B1-S2-P2").text


@pytest.mark.parametrize("path", ["/b/B1", "/p/B1-S1-P1", "/img/B1-S1-P1.jpg"])
def test_everything_needs_an_invite(client, path):
    client.cookies.clear()
    r = client.get(path)
    assert r.status_code == 401 and "Dear Tom" not in r.text


def test_other_peoples_words_are_labelled(client):
    html = client.get("/p/B2-S1-P1").text
    assert "Not Walter’s words: Jane &lt;j@x.org&gt;" in html
    assert "[other" not in html
    assert "Not Walter’s words" in render.transcription("a psalm", "other", "Walter")


def test_text_is_escaped_and_marks_are_shown():
    html = render.transcription("<script> ~~gone~~ [word?] [margin: up] [drawing: a boat]", "subject", "Walter")
    assert "<script>" not in html
    assert "<del>gone</del>" in html
    assert '<span class="guess">[word?]</span>' in html
    assert '<span class="note">[drawing: a boat]</span>' in html
    assert "[margin: up] <span" in html  # his own words, so not set apart


def test_passage_of_unknown_authorship_is_not_flatly_denied_to_him():
    html = render.transcription("[other: unclear who, typed draft]\na draft\n[/other]", "mixed", "Walter")
    assert "Perhaps not Walter’s words" in html


def test_marked_passages_on_someone_elses_page_hide_the_markers():
    html = render.transcription("[other: a draft]\nwords\n[/other]\n[handwritten: his note]", "other", "Walter")
    assert "[other" not in html and "[/other]" not in html
    assert "Not Walter’s words: a draft" in html


OVERVIEW = """# Overview

## Intro

Walter worked at the harbour [B1-S1-P1].

## Boats and the harbour

He wrote about the Lighthouse [B1-S1-P1].

Questions:
- What did Walter write about the Lighthouse?

Most in: Bundle 2, Bundle 9

## Family and friends

His sons appear throughout [B1-S1-P1].

Names: Tom Ashby
"""


@pytest.fixture
def home(archive):
    archive.overview_file.parent.mkdir(parents=True, exist_ok=True)
    archive.overview_file.write_text(OVERVIEW)
    set_bundles(archive, {"B1": {"title": "Letters <home>"},
                          "B2": {"title": "2006, 2008–2009 · Journals"}, "X1": {}})
    build(archive, archive.site)
    (archive.site / "photo.webp").write_bytes(b"RIFF photo")
    c = TestClient(create_app(SECRET, FakeEmbedder(), archive.site), base_url="https://testserver")
    c.get(f"/i/{make_token('Jo', SECRET)}")
    return c


def test_homepage_shows_the_overview_without_page_ids(home):
    html = home.get("/").text
    assert "Walter worked at the harbour." in html and "B1-S1-P1" not in html
    assert "Boats and the harbour" in html and "His sons appear throughout." in html
    # Suggested questions and family chips go to the guide; "Most in" to a bundle that exists.
    assert 'href="/ask?q=What%20did%20Walter%20write%20about%20the%20Lighthouse%3F"' in html
    assert 'href="/ask?q=What%20did%20Walter%20write%20about%20Tom%20Ashby%3F"' in html
    assert 'href="/b/B2">Bundle 2</a>' in html and "/b/B9" not in html


def test_homepage_facts_and_bundle_years_come_from_the_data(home):
    html = home.get("/").text
    assert "<dd>2</dd>" in html and "<dd>5</dd>" in html and "<dd>2006–2009</dd>" in html
    assert 'data-tab="2006, 2008–2009" data-years="2006 2008 2009"' in html
    assert 'data-tab="Undated" data-years=""' in html
    assert html.index('folder" href="/b/B1"') < html.index('folder" href="/b/B2"')  # box order
    assert 'data-year="2007"' in html and 'data-year="undated"' in html


def test_photo_is_behind_the_invite(home):
    assert 'src="/photo.webp"' in home.get("/").text
    r = home.get("/photo.webp")
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    home.cookies.clear()
    assert home.get("/photo.webp").status_code == 401


def test_homepage_without_a_photo_or_overview_still_lists_the_box(client):
    html = client.get("/").text
    assert "/photo.webp" not in html and "Browse the box" in html
    assert client.get("/photo.webp").status_code == 404


def test_an_ask_link_fills_the_box_and_sends_nothing(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unused")  # the box shows only when the guide is on
    html = client.get("/ask?q=What did he write about <Tom>?").text
    assert "autofocus>What did he write about &lt;Tom&gt;?</textarea>" in html
    assert "autofocus" not in client.get("/ask").text
