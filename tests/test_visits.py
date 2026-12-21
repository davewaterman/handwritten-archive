"""Who uses the site: each relative's counts, and the words of their searches and questions."""

from __future__ import annotations

import datetime as dt
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from pipeline.site import build
from tests.test_site import archive  # noqa: F401  (the fixture)
from tests.test_web import SECRET, FakeEmbedder
from web import visits as visits_module
from web.app import create_app
from web.invites import make_token
from web.visits import PUBLIC, VISITS_NAME, Visits, report

DAY = dt.datetime(2026, 12, 21, 15, 30, tzinfo=dt.timezone.utc)


def rows(path, query):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(query).fetchall()


def counts(path) -> dict:
    return {(who, kind): n for who, kind, n in rows(path, "SELECT who, kind, count FROM visits")}


def test_counts_add_up_by_day_person_and_kind(tmp_path):
    v = Visits(tmp_path / VISITS_NAME, now=lambda: DAY)
    v.note("Jo", "page")
    v.note("Jo", "page")
    v.note("Al", "page")
    assert counts(tmp_path / VISITS_NAME) == {("Jo", "page"): 2, ("Al", "page"): 1}


def test_the_publics_words_are_never_kept(tmp_path):
    v = Visits(tmp_path / VISITS_NAME, now=lambda: DAY)
    v.note("Jo", "search", "heron")
    v.note(PUBLIC, "question", "who wrote this?")
    assert rows(tmp_path / VISITS_NAME, "SELECT who, kind, text FROM asked") == [("Jo", "search", "heron")]
    assert counts(tmp_path / VISITS_NAME)[(PUBLIC, "question")] == 1


def test_a_failed_write_never_stops_a_page(tmp_path, capsys):
    path = tmp_path / VISITS_NAME
    v = Visits(path)
    path.unlink()
    path.mkdir()  # can't be opened as a database
    v.note("Jo", "page")
    assert "Couldn't count a visit" in capsys.readouterr().err


def test_the_report_lists_each_relative_then_the_public(tmp_path):
    v = Visits(tmp_path / VISITS_NAME, now=lambda: DAY)
    for who, kind in [("Jo", "page"), ("Jo", "search"), (PUBLIC, "page"), ("Al", "question")]:
        v.note(who, kind, "a heron" if kind != "page" else None)
    old = Visits(tmp_path / VISITS_NAME, now=lambda: DAY - dt.timedelta(days=40))
    old.note("Bea", "page")
    with closing(sqlite3.connect(tmp_path / VISITS_NAME)) as db:
        text = report(db, 30, DAY.date(), False, None)
        names = [line.split()[0] for line in text.splitlines()[2:]]
        assert names[-1] == PUBLIC and set(names) == {"Jo", "Al", PUBLIC}  # Bea is too long ago
        asked = report(db, 30, DAY.date(), True, "Jo")
        assert asked == "2026-12-21 15:30  Jo  search: a heron"
        everyone = report(db, None, DAY.date(), False, None)
        assert "All time" in everyone and "Bea" in everyone  # kept for good
        assert "sign-ins" in everyone and "homepage" in everyone


def test_the_site_counts_what_a_relative_does_and_keeps_their_words(archive, tmp_path):  # noqa: F811
    build(archive, archive.site)
    v = Visits(tmp_path / VISITS_NAME)

    def ask(system, messages):
        yield "Her brother."

    c = TestClient(create_app(SECRET, FakeEmbedder(), archive.site, visits=v, ask=ask),
                   base_url="https://testserver")
    c.get(f"/i/{make_token('Jo', SECRET)}")  # and on to the homepage
    c.get("/b/B1")
    c.get("/p/B1-S1-P1")
    c.get("/search", params={"q": "Tom", "tag": "family"})
    c.get("/search", params={"q": "Tom", "tag": "family", "start": "20"})  # a later page: not again
    c.post("/ask", json={"question": "Who is Tom?"})
    assert counts(v.path) == {("Jo", k): 1 for k in
                              ("sign_in", "home", "bundle", "page", "search", "question")}
    assert rows(v.path, "SELECT kind, text FROM asked ORDER BY rowid") == [
        ("search", "Tom tag=family"), ("question", "Who is Tom?")]


def test_nobody_is_counted_on_a_refused_page(archive, tmp_path):  # noqa: F811
    build(archive, archive.site)
    v = Visits(tmp_path / VISITS_NAME)
    c = TestClient(create_app(SECRET, FakeEmbedder(), archive.site, visits=v),
                   base_url="https://testserver")
    assert c.get("/p/B1-S1-P1").status_code == 401
    assert c.get("/i/not-a-token").status_code == 401
    assert counts(v.path) == {}


def test_the_site_writes_the_file_beside_its_index_by_default(archive):  # noqa: F811
    build(archive, archive.site)
    c = TestClient(create_app(SECRET, FakeEmbedder(), archive.site), base_url="https://testserver")
    c.get(f"/i/{make_token('Jo', SECRET)}")
    assert (archive.site / VISITS_NAME).exists()


@pytest.mark.parametrize("args", [["--days"], ["--days", "0"], ["--nope"], ["--asked", "Jo", "Al"]])
def test_the_command_refuses_what_it_doesnt_understand(args):
    assert visits_module.main(args) == 2
