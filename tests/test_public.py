"""The public version holds approved, redacted pages and nothing else, and says nothing of the rest."""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from pipeline import cli, overview, public, public_overview, site, vetting
from pipeline import publish as publisher
from pipeline.initials import BundleFound, make_page
from pipeline.transcription import split
from tests.conftest import WALTER, make_capture
from tests.test_vetting import write
from tests.test_web import SECRET, FakeEmbedder
from web.app import create_app
from web.invites import make_preview, make_token, read_preview, read_token

HELD = "B1-S2-P1"
SECRET_WORD = "trombone"


def approve(paths, verdicts: dict[str, str]) -> None:
    """Every page read for names, and vetted public unless `verdicts` says otherwise."""
    system = vetting.instructions(paths.rules_file, WALTER)
    for folder in paths.transcriptions.iterdir():
        BundleFound(pages={f.stem: make_page(f.stem, *split(f.read_text())).fingerprint
                           for f in folder.glob("*.md")}).save(paths.names_found / f"{folder.name}.json")
        vetting.save_results(paths.vetting, folder.name, {
            p.id: {"reason": "", "check": "", "passages": [], "verdict": verdicts.get(p.id, "public"),
                   "page": p.fingerprint(), "rules": vetting.rules_fingerprint(system)}
            for p in vetting.load_pages(paths, [folder.name])})


@pytest.fixture
def archive(paths):
    paths.rules_file.write_text("Held back: the trombone.\n")
    paths.initials_file.write_text(
        "people:\n- name: Edith Ashby\n  also: [Edith]\n- name: Will Marsh\n  also: [Will]\n"
        "  only_on:\n    Will: [B1-S4-P1]\npublic: [Edith Piaf]\n")
    paths.bundles_file.write_text(
        "B1: {title: '2006 · Letters'}\nB2: {title: '2007 · All about Edith'}\nB3: {title: '2008 · Secrets'}\n")
    paths.publish_file.write_text("made_by: {name: Wren Quill, url: 'https://example.com/wren'}\n")
    paths.context_file.write_text("Edith is his sister.\n")
    write(paths, "B1-S1-P1", "The heron came back to the river.", tags=["birds"],
          date_estimate="2006 (after the trombone page)")
    write(paths, "B1-S1-P2", "Edith wrote from e@ash.by, 555-123-4567.", tags=["family", "Edith"])
    write(paths, HELD, f"The {SECRET_WORD} business.", tags=["brass"])
    write(paths, "B1-S3-P1", "[incidental: a flyer]", incidental=True, author="other")
    write(paths, "B1-S4-P1", "A person will ask Will.")
    write(paths, "B2-S1-P1", "Edith Piaf on the radio.")
    write(paths, "B3-S1-P1", f"More {SECRET_WORD}.")
    for md in paths.transcriptions.glob("*/*.md"):
        make_capture(paths.scans / md.parent.name / f"{md.stem}.jpg", dt.datetime(2026, 1, 1))
    approve(paths, {HELD: "held back", "B3-S1-P1": "unsure"})
    return paths


@pytest.fixture
def built(archive):
    site.build(archive, archive.site)
    public.build(archive, archive.public_site)
    return archive


def visitor(paths, link: str | None = None, **kw) -> TestClient:
    c = TestClient(create_app(SECRET, FakeEmbedder(), paths.site, **kw), base_url="https://testserver")
    if link:
        assert c.get(link, follow_redirects=False).status_code == 303
    return c


PREVIEW = f"/preview/{make_preview('Jo', SECRET)}"
INVITE = f"/i/{make_token('Jo', SECRET)}"


def rows(paths, sql):
    db = sqlite3.connect(paths.public_site / "site.sqlite")
    try:
        return db.execute(sql).fetchall()
    finally:
        db.close()


def change(paths, sql, *values):
    db = sqlite3.connect(paths.public_site / "site.sqlite")
    db.execute(sql, values)
    db.commit()
    db.close()


# What is built

def test_only_approved_pages_are_in_it(built):
    assert [r[0] for r in rows(built, "SELECT id FROM pages ORDER BY position")] == \
        ["B1-S1-P1", "B1-S1-P2", "B1-S4-P1", "B2-S1-P1"]
    assert public.check(built, built.public_site) == []


def test_nothing_private_is_anywhere_in_the_files(built):
    raw = (built.public_site / "site.sqlite").read_bytes()
    for word in (SECRET_WORD, "e@ash.by", "555-123", "Secrets", "All about", "his sister", "flyer", HELD):
        assert word.encode() not in raw, word
    assert re.findall(rb"Edith(?! Piaf)", raw) == []


def test_a_scan_is_copied_only_where_nothing_was_replaced(built):
    assert {f.name for f in (built.public_site / "images").iterdir()} == {"B1-S1-P1.jpg", "B2-S1-P1.jpg"}


def test_a_page_held_back_later_leaves_with_its_scan(built):
    built.decisions_file.write_text("B1-S1-P1: {verdict: held back}\n")
    assert "B1-S1-P1: isn't approved" in public.check(built, built.public_site)
    public.build(built, built.public_site)
    assert public.check(built, built.public_site) == []
    assert not (built.public_site / "images" / "B1-S1-P1.jpg").exists()


def test_a_changed_page_is_private_until_it_is_vetted_again(built):
    write(built, "B1-S1-P1", "The heron brought a trombone.")
    report = public.build(built, built.public_site)
    assert report.unvetted == 1 and ("B1-S1-P1",) not in rows(built, "SELECT id FROM pages")


def test_a_page_not_read_for_names_is_left_out(archive):
    (archive.names_found / "B2.json").unlink()
    report = public.build(archive, archive.public_site)
    assert list(report.not_ready) == ["B2-S1-P1"]
    assert [r[0] for r in rows(archive, "SELECT id FROM bundles")] == ["B1"]


def test_the_family_site_does_not_count_the_public_files(built):
    before = site.build(built, built.site).total_bytes
    (built.public_site / "extra").write_bytes(b"x" * 1000)
    assert site.build(built, built.site).total_bytes == before


# The check before publishing

@pytest.mark.parametrize("sql, complaint", [
    ("UPDATE pages SET text = 'Saw Edith today' WHERE id = 'B1-S1-P1'", "private name Edith"),
    ("UPDATE pages SET text = 'Saw EDITH today' WHERE id = 'B1-S1-P1'", "private name EDITH"),
    ("UPDATE pages SET text = 'Saw Edith\n~~Ashby~~' WHERE id = 'B1-S1-P1'", "private name Edith Ashby"),
    ("UPDATE pages SET text = 'Ask Will' WHERE id = 'B1-S4-P1'", "private name Will"),
    ("UPDATE pages SET text = 'to jo [at?] no, jo@x.org' WHERE id = 'B1-S1-P1'", "email address"),
    ("UPDATE pages SET text = 'to jo@x. com' WHERE id = 'B1-S1-P1'", "email address"),
    ("UPDATE pages SET text = 'ring (555) 123-4567' WHERE id = 'B1-S1-P1'", "phone number"),
    ("UPDATE pages SET text = 'ring 123-4567' WHERE id = 'B1-S1-P1'", "phone number"),
    ("UPDATE pages SET text = 'a trim' WHERE id = 'B1-S1-P1'", "shows more than its text"),
    ("UPDATE pages SET tags = '[\"edith\"]' WHERE id = 'B1-S1-P1'", "private name edith"),
    ("UPDATE pages SET date_estimate = 'when Edith left' WHERE id = 'B1-S1-P1'", "private name Edith"),
    ("UPDATE page_search SET text = 'Edith' WHERE id = 'B1-S1-P1'", "page_search: has the private name"),
    ("UPDATE page_search SET tags = 'edith' WHERE id = 'B1-S1-P1'", "page_search: has the private name"),
    ("UPDATE passages SET text = 'Edith' WHERE page = 'B1-S1-P1'", "passages: has the private name"),
    ("INSERT INTO page_search VALUES ('B1-S2-P1', 'x', '')", "page_search but isn't a page"),
    ("UPDATE bundles SET title = 'About edith' WHERE id = 'B1'", "private name edith"),
    ("INSERT INTO bundles VALUES ('B3', 9, 'x')", "no public page"),
    ("INSERT INTO meta VALUES ('context', 'Edith is his sister')", "isn't the text you approved"),
    ("INSERT INTO meta VALUES ('context', 'Edith is his sister')", "the context: has the private name Edith"),
    ("INSERT INTO meta VALUES ('overview', '{}')", "isn't the text you approved"),
    ("INSERT INTO meta VALUES ('notes', 'x')", "isn't for the public"),
])
def test_the_check_finds_what_should_not_be_there(built, sql, complaint):
    change(built, sql)
    assert any(complaint in line for line in public.check(built, built.public_site))


@pytest.mark.parametrize("text", [
    "gravel, 1 yd @ $23. yd", "Otto @ noon. Must go", "sale-[phone removed]@craigslist.org",
    "room 12, 2006-2007", "[person A] and Edith Piaf", "the Will Plimsoll show", "A person will call",
])
def test_the_check_leaves_harmless_words_alone(built, text):
    people = built.initials_file.read_text()
    built.initials_file.write_text(people.replace("[Edith Piaf]", "[Edith Piaf, Will Plimsoll]"))
    change(built, "UPDATE pages SET text = ? WHERE id = 'B1-S4-P1'", text)
    assert public.check(built, built.public_site) == []


def test_the_check_finds_a_stray_scan(built):
    (built.public_site / "images" / f"{HELD}.jpg").write_bytes(b"x")
    assert public.check(built, built.public_site) == [f"images/{HELD}.jpg: is there but no page shows it"]


def test_nothing_is_published_while_the_check_complains(built, monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(publisher, "publish", lambda *a: sent.append(a) or (1, 0))
    args = SimpleNamespace(publish=True)
    assert cli.cmd_public(args, built) == 0 and sent == [(built.public_site, "/public")]

    monkeypatch.setattr(public, "check", lambda *a: ["B1-S1-P1: has an email address"])
    assert cli.cmd_public(args, built) == 1 and len(sent) == 1
    assert "can't be published" in capsys.readouterr().err


# The overview and the guide's background

OVERVIEW = '''## Intro

Walter watched the river. [B1-S1-P1]

## Birds

He wrote about herons. [B1-S1-P1]

Questions:
- What did he write about herons?

Most in: Bundle 1, Bundle 3
'''


@pytest.fixture
def written(archive):
    archive.data.joinpath("public-overview.md").write_text(OVERVIEW)
    archive.data.joinpath("public-context.md").write_text("- He liked herons. [B1-S1-P1]\n")
    archive.site.mkdir(parents=True, exist_ok=True)
    (archive.site / "photo.webp").write_bytes(b"photo")
    archive.overview_file.write_text("## Intro\n\nThe family's own words.\n")
    return archive


def test_the_texts_wait_for_the_curator_and_again_when_they_change(written):
    report = public.build(written, written.public_site)
    assert report.waiting == ["overview", "context"] and "Birds" not in visitor(written, PREVIEW).get("/").text

    public_overview.approve(written)
    assert public.build(written, written.public_site).waiting == []
    assert public.check(written, written.public_site) == []
    assert dict(rows(written, "SELECT key, value FROM meta"))["context"] == "- He liked herons."

    written.data.joinpath("public-context.md").write_text("- He liked Edith. [B1-S1-P1]\n")
    assert any("isn't the text you approved" in w for w in public.check(written, written.public_site))
    assert public.build(written, written.public_site).waiting == ["context"]


def test_the_homepage_has_the_topics_the_photo_and_no_family(written):
    public_overview.approve(written)
    public.build(written, written.public_site)
    c = visitor(written, PREVIEW)
    home = c.get("/").text
    assert "Walter watched the river." in home and "He wrote about herons." in home and "B1-S1-P1" not in home
    assert 'href="/b/B1"' in home and 'href="/b/B3"' not in home
    assert "family" not in home.lower() and "/ask" not in home
    assert c.get("/photo.webp").content == b"photo"


@pytest.mark.parametrize("text, complaint", [
    ("He missed Edith. [B1-S1-P1]", "private name Edith"),
    ("He missed person A. [B1-S1-P1]", "uses a label"),
    (f"He played. [{HELD}]", f"{HELD}: is cited"),
])
def test_an_approved_text_is_still_checked(written, text, complaint):
    written.data.joinpath("public-overview.md").write_text(f"## Intro\n\n{text}\n")
    public_overview.approve(written)
    public.build(written, written.public_site)
    assert any(complaint in w for w in public.check(written, written.public_site))


def test_the_overview_is_written_from_public_pages_only(written):
    prompts = []

    def parse(*, model, max_tokens, messages, output_format):
        prompts.append(messages[0]["content"])
        answer = {
            "BundleMap": lambda: overview.BundleMap(summary="Notes.", people=[], themes=[
                overview.MapTheme(name="Herons", summary="Birds.", pages=["B1-S1-P1", HELD])]),
            "Proposal": lambda: overview.Proposal(topics=[
                overview.ProposedTopic(name="Birds", about="Herons.", themes=["B1.1"])]),
            "PublicDraft": lambda: public_overview.PublicDraft(
                intro=["He watched. [B1-S1-P1]"], background="- He watched. [B1-S1-P1]",
                cards=[overview.Card(topic="Birds", text="Herons. [B1-S1-P1]", questions=["Which?"])]),
        }[output_format.__name__]()
        return SimpleNamespace(parsed_output=answer, stop_reason="end_turn", model=model, usage=SimpleNamespace(
            input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0))

    for name in ("public-overview.md", "public-context.md"):
        written.data.joinpath(name).unlink()
    overview.save_topics(overview.Files(written.data), [{"name": "Birds", "about": "Edith's herons."}], True)
    public.build(written, written.public_site)
    client = SimpleNamespace(messages=SimpleNamespace(parse=parse))
    said = []
    assert public_overview.run(written, WALTER, client, said.append) == 0

    sent = "\n".join(prompts)
    for private in (SECRET_WORD, "Edith wrote", "Edith's", "his sister.", "family's own words", "e@ash.by", HELD):
        assert private not in sent, private
    assert "- Birds" in sent and "[person A] wrote from [email removed]" in sent
    assert not any("isn't a public page" in s or "label" in s for s in said)
    public_overview.approve(written)
    public.build(written, written.public_site)
    assert public.check(written, written.public_site) == []

    # Nothing has changed, so only the writing is asked for again, and hand edits are kept.
    file = written.data / "public-overview.md"
    file.write_text(file.read_text().replace("He watched.", "He sat and watched."))
    prompts.clear()
    public_overview.run(written, WALTER, client, said.append)
    assert len(prompts) == 1 and "He sat and watched." in file.read_text()


# What a visitor sees

def test_without_a_link_everything_is_refused_until_it_is_open(built):
    c = visitor(built)
    for path in ("/", "/b/B1", "/p/B1-S1-P1", "/search?q=heron", "/img/B1-S1-P1.jpg", "/photo.webp", "/ask"):
        assert c.get(path).status_code == 401, path
    c = visitor(built, public_open=True)
    assert c.get("/p/B1-S1-P1").status_code == 200
    assert c.get(f"/p/{HELD}").status_code == 404


@pytest.mark.parametrize("held", [HELD, "B1-S3-P1", "B3-S1-P1"])
def test_a_held_back_page_gives_a_visitor_nothing(built, held):
    c = visitor(built, PREVIEW)
    never = "B9-S9-P1"
    for path in ("/p/{}", "/img/{}.jpg"):
        a, b = c.get(path.format(held)), c.get(path.format(never))
        assert (a.status_code, a.content) == (404, b.content)
    everywhere = "".join(c.get(p).text for p in (
        "/", "/b/B1", "/b/B2", "/p/B1-S1-P1", "/p/B1-S1-P2", "/p/B1-S4-P1", "/search", "/search?bundle=B1",
        "/search?tag=family", f"/search?q={held}"))
    assert f"/p/{held}" not in everywhere and "brass" not in everywhere
    for q in (SECRET_WORD, "brass", "flyer", "Secrets"):
        assert "No pages match" in c.get(f"/search?q={q}").text
    assert c.get("/b/B3").content == c.get("/b/B9").content
    assert c.get("/b/B3").status_code == 404


def test_an_invite_still_opens_everything(built):
    c = visitor(built, INVITE)
    assert "Hello, Jo" in c.get("/").text
    page = c.get(f"/p/{HELD}").text
    assert SECRET_WORD in page and "Made by" not in page and "protect people" not in page
    assert "Edith wrote from e@ash.by" in c.get("/p/B1-S1-P2").text


def test_the_last_link_opened_decides(built):
    c = visitor(built, INVITE)
    c.get(PREVIEW)
    assert c.get(f"/p/{HELD}").status_code == 404
    c.get(INVITE)
    assert c.get(f"/p/{HELD}").status_code == 200


def test_a_preview_link_is_not_an_invite_nor_an_invite_a_preview_link(built):
    preview, invite = make_preview("Jo", SECRET), make_token("Jo", SECRET)
    assert read_token(preview, SECRET) is None and read_preview(invite, SECRET) is None
    c = visitor(built)
    assert c.get(f"/i/{preview}").status_code == c.get(f"/preview/{invite}").status_code == 401
    c.cookies.set("invite", preview)
    assert c.get("/").status_code == 401


def test_revoking_ends_a_preview_too(built):
    c = visitor(built, PREVIEW)
    (built.site / "revoked.json").write_text('{"Jo": 99999999999}')
    assert c.get("/").status_code == 401


def test_a_redacted_page_has_its_text_and_a_line_where_the_scan_would_be(built):
    c = visitor(built, PREVIEW)
    page = c.get("/p/B1-S1-P2").text
    assert "[person A] wrote from [email removed], [phone removed]." in page
    assert "The scan of this page isn’t shown, to protect people’s privacy." in page
    assert "<img" not in page and "/search?tag=Edith" not in page
    assert c.get("/img/B1-S1-P2.jpg").status_code == 404
    whole = c.get("/p/B1-S1-P1").text
    assert "<img" in whole and "protect people" not in whole


def test_a_label_is_not_found_by_the_word_person(built):
    c = visitor(built, PREVIEW)
    found = c.get("/search?q=person").text
    assert "/p/B1-S4-P1" in found and "/p/B1-S1-P2" not in found
    assert "[person A] <mark>wrote</mark>" in c.get("/search?q=wrote").text


def test_the_guide_is_not_open_to_visitors(built):
    c = visitor(built, PREVIEW)
    assert c.get("/ask").status_code == 404
    assert c.post("/ask", json={"question": "Who is Edith?"}).status_code == 401
    assert c.get("/embed-check").status_code == 401
    assert "/ask" not in c.get("/").text + c.get("/p/B1-S1-P1").text


def test_the_footer_says_who_made_it(built):
    c = visitor(built, PREVIEW)
    for path in ("/", "/b/B1", "/p/B1-S1-P1", "/search", "/p/none"):
        assert '<a href="https://example.com/wren">Wren Quill</a>' in c.get(path).text, path


def test_search_engines_may_list_only_the_homepage_once_it_is_open(built):
    def listed(c, path):
        r = c.get(path)
        tag, header = 'name="robots" content="noindex"' in r.text, r.headers.get("x-robots-tag") == "noindex"
        assert header is True or not tag
        return not header

    c = visitor(built, public_open=True)
    assert listed(c, "/")
    for path in ("/b/B1", "/p/B1-S1-P1", "/search", "/p/none", "/img/B1-S1-P1.jpg"):
        assert not listed(c, path), path
    for c in (visitor(built), visitor(built, PREVIEW), visitor(built, INVITE, public_open=True)):
        assert not listed(c, "/")


def test_an_old_invite_link_points_to_the_public_version_once_it_is_open(built):
    assert "read the public version" in visitor(built, public_open=True).get("/i/old").text
    assert "read the public version" not in visitor(built).get("/i/old").text


def test_the_public_version_before_anything_is_published(archive):
    site.build(archive, archive.site)
    c = visitor(archive, PREVIEW)
    assert c.get("/").status_code == 200 and "Letters" not in c.get("/").text
    assert c.get("/p/B1-S1-P1").status_code == 404
