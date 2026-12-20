from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from pipeline import vetting
from pipeline.config import Paths
from pipeline.initials import BundleFound, make_page
from pipeline.transcription import split
from tests.conftest import WALTER, make_capture
from tests.test_vetting import write
from web import decide, render
from web.decide import highlight, save_decision


def marked(original: str, public: str, *passages: str) -> tuple[list[str], list[str]]:
    html, missing = highlight(original, render.transcription(public, "subject", "Walter"), passages)
    return re.findall(r"<mark>(.*?)</mark>", html, re.DOTALL), missing


@pytest.mark.parametrize("original, public, passage, expected", [
    ("The boat sank.", "The boat sank.", "boat sank", ["boat sank"]),
    ("I told Edith she drinks.", "I told [person A] she drinks.", "Edith she drinks",
     ["[person A] she drinks"]),
    ("Then Edith left.", "Then [person A] left.", "Edith", ["[person A]"]),
    ("Write to e@ash.by now", "Write to [email removed] now", "e@ash.by", ["[email removed]"]),
    ("the old\nboat", "the old\nboat", "the old boat", ["the old\nboat"]),
    ("Salt & <b>tar</b>", "Salt & <b>tar</b>", "& <b>tar</b>", ["tar&lt;/b"]),
    ("boat, then a Boat", "boat, then a Boat", "boat", ["boat", "Boat"]),
    ("a boathouse", "a boathouse", "boat", []),
])
def test_the_words_are_marked_in_the_public_text(original, public, passage, expected) -> None:
    found, missing = marked(original, public, passage)
    if "<b>" in original:  # only that the text is still escaped
        assert "".join(found) and all("<" not in f for f in found)
    else:
        assert found == expected
        assert missing == ([] if expected else [passage])


def test_a_mark_over_other_markup_keeps_the_html_whole() -> None:
    text = "It was ~~his own~~ fault [other: Edith]\nNo\n[/other]"
    html, _ = highlight(text, render.transcription(text, "subject", "Walter"), ["was his own fault"])
    assert "<mark>was </mark><del><mark>his own</mark></del><mark> fault</mark>" in html
    assert re.sub(r"</?mark>", "", html) == render.transcription(text, "subject", "Walter")


def test_saving_keeps_the_rest_of_the_file(tmp_path: Path) -> None:
    file = tmp_path / "d.yaml"
    file.write_text("# My notes\nB1-S1-P1: {verdict: held back, why: hers}\n"
                    "B1-S1-P2:\n  verdict: held back\n  why: his\nB1-S2-P1: {verdict: held back}")
    save_decision(file, "B1-S1-P2", {"verdict": "public", "page": "0123456789012345"})
    save_decision(file, "B1-S3-P1", {"verdict": "held back"})
    text = file.read_text()
    assert text.startswith("# My notes\nB1-S1-P1: {verdict: held back, why: hers}\n")
    assert vetting.load_decisions(file) == {
        "B1-S1-P1": {"verdict": "held back", "why": "hers"},
        "B1-S1-P2": {"verdict": "public", "page": "0123456789012345"},
        "B1-S2-P1": {"verdict": "held back"}, "B1-S3-P1": {"verdict": "held back"}}


def test_a_file_that_cannot_take_the_line_is_left_alone(tmp_path: Path) -> None:
    file = tmp_path / "d.yaml"
    file.write_text("{B1-S1-P1: {verdict: held back}}\n")
    with pytest.raises(vetting.VettingError):
        save_decision(file, "B1-S3-P1", {"verdict": "held back"})
    assert file.read_text() == "{B1-S1-P1: {verdict: held back}}\n"


@pytest.fixture
def archive(paths: Paths) -> Paths:
    """Two unsure pages, 30 public ones and a held back one, all vetted."""
    paths.rules_file.write_text("Held back: the missing trombone.\n")
    paths.initials_file.write_text("people:\n- name: Edith Ashby\n  also: [Edith]\n")
    write(paths, "B1-S1-P1", "Edith took the trombone.")
    write(paths, "B1-S2-P1", "Who took it?")
    write(paths, "B1-S3-P1", "The trombone again.")
    for n in range(4, 34):
        write(paths, f"B1-S{n}-P1", f"Herons, day {n}.")
    make_capture(paths.scans / "B1" / "B1-S1-P1.jpg", dt.datetime(2026, 1, 1))
    vet(paths)
    return paths


def vet(paths: Paths) -> None:
    """As `archive vet` and `archive initials` would leave things."""
    system = vetting.instructions(paths.rules_file, WALTER)
    results, read = {}, {}
    for page in vetting.load_pages(paths, ["B1"]):
        sheet = int(page.id.split("-")[1][1:])
        verdict = {1: "unsure", 2: "unsure", 3: "held back"}.get(sheet, "public")
        results[page.id] = {
            "reason": "It may be the trombone.", "check": "Is it?" if sheet < 4 else "",
            "passages": ["Edith took"] if sheet == 1 else [], "verdict": verdict,
            "page": page.fingerprint(), "rules": vetting.rules_fingerprint(system)}
        fm, text = split((paths.transcriptions / "B1" / f"{page.id}.md").read_text())
        read[page.id] = make_page(page.id, fm, text).fingerprint
    vetting.save_results(paths.vetting, "B1", results)
    BundleFound(pages=read).save(paths.names_found / "B1.json")


def open_page(paths: Paths) -> TestClient:
    return TestClient(decide.create_app(paths, ["B1"], WALTER), base_url="http://127.0.0.1")


def press(client: TestClient, pid: str, verdict: str, **changed):
    fields = dict(re.findall(r'type="hidden" name="(\w+)" value="(\w+)"', client.get(f"/page/{pid}").text))
    return client.post(f"/page/{pid}", data={**fields, "verdict": verdict, **changed},
                       follow_redirects=False)


def verdict_now(paths: Paths, pid: str) -> str | None:
    page = next(p for p in vetting.load_pages(paths, ["B1"]) if p.id == pid)
    return vetting.verdict(page, vetting.load_results(paths.vetting, "B1")[pid],
                           vetting.instructions(paths.rules_file, WALTER),
                           vetting.load_decisions(paths.decisions_file).get(pid))


def test_a_page_shows_the_public_text_the_question_and_the_scan(archive: Paths) -> None:
    client = open_page(archive)
    shown = client.get("/").text
    assert "Bundle 1, sheet 1, front" in shown and "Unsure pages: 1 of 2" in shown
    assert "<mark>[person A] took</mark> the trombone." in shown
    assert "Edith" not in shown
    assert "Is it?" in shown and "It may be the trombone." in shown
    assert client.get("/scan/B1-S1-P1.jpg").headers["content-type"] == "image/jpeg"


def test_it_goes_through_the_unsure_pages_then_a_sample_and_resumes(archive: Paths) -> None:
    client = open_page(archive)
    assert press(client, "B1-S1-P1", "held-back").headers["location"] == "/page/B1-S2-P1"
    assert verdict_now(archive, "B1-S1-P1") == "held back"

    client = open_page(archive)  # stopped and started again
    assert client.get("/", follow_redirects=False).headers["location"] == "/page/B1-S2-P1"
    next_page = press(client, "B1-S2-P1", "public").headers["location"]
    assert verdict_now(archive, "B1-S2-P1") == "public"
    seen = []
    while next_page != "/done":
        seen.append(next_page.split("/")[-1])
        next_page = press(client, seen[-1], "held-back" if len(seen) == 1 else "public").headers["location"]
    assert len(set(seen)) == 20 and not {"B1-S1-P1", "B1-S2-P1", "B1-S3-P1"} & set(seen)
    done = client.get("/done").text
    assert "All decided" in done and "1 public, 1 held back, 0 not decided" in done
    assert "tighten the public rules" in done
    assert open_page(archive).get("/", follow_redirects=False).headers["location"] == "/done"


def test_a_skipped_page_stays_private_and_is_listed(archive: Paths) -> None:
    client = open_page(archive)
    assert 'data-key="s" href="/page/B1-S2-P1"' in client.get("/page/B1-S1-P1").text
    assert not archive.decisions_file.exists()
    assert 'href="/page/B1-S1-P1"' in client.get("/done").text


def test_a_sample_page_not_checked_is_not_called_private(archive: Paths) -> None:
    client = open_page(archive)
    pid = decide.make_queue(archive, ["B1"], WALTER).sample[0]
    assert "Not decided, so private" in client.get("/page/B1-S1-P1").text
    assert "Vetted as public" in client.get(f"/page/{pid}").text
    unsure, sample = client.get("/done").text.split("Not checked")
    assert "B1-S1-P1" in unsure and pid not in unsure and pid in sample


def test_new_rules_bring_a_new_sample(archive: Paths) -> None:
    first = decide.make_queue(archive, ["B1"], WALTER)
    assert decide.make_queue(archive, ["B1"], WALTER).sample == first.sample
    archive.rules_file.write_text("Held back: trombones and tubas.\n")
    stale = decide.make_queue(archive, ["B1"], WALTER)
    assert stale.ids == [] and stale.unvetted == 33
    vet(archive)
    assert set(decide.make_queue(archive, ["B1"], WALTER).sample) != set(first.sample)


def test_a_decision_on_other_words_or_from_elsewhere_is_not_saved(archive: Paths) -> None:
    client = open_page(archive)
    for changed in ({"page": "0" * 16}, {"token": "guess"}):
        assert "changed=1" in press(client, "B1-S1-P1", "public", **changed).headers["location"]
    assert press(client, "B1-S3-P1", "public").status_code == 404  # not one of the pages to decide
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400
    assert not archive.decisions_file.exists()


def test_a_mind_can_be_changed(archive: Paths) -> None:
    client = open_page(archive)
    press(client, "B1-S1-P1", "public")
    assert "You decided: public" in client.get("/page/B1-S1-P1").text
    press(client, "B1-S1-P1", "held-back")
    assert yaml.safe_load(archive.decisions_file.read_text()) == {"B1-S1-P1": {"verdict": "held back"}}


def test_a_page_with_no_public_text_says_so(archive: Paths) -> None:
    (archive.names_found / "B1.json").unlink()
    assert "This is the original text" in open_page(archive).get("/page/B1-S1-P1").text


def test_a_scan_that_cannot_be_opened_says_why(archive: Paths) -> None:
    scan = archive.scans / "B1" / "B1-S1-P1.jpg"
    scan.chmod(0)
    client = open_page(archive)
    shown = client.get("/page/B1-S1-P1").text
    assert "The scan can’t be opened (Permission denied)" in shown and "<img" not in shown
    assert client.get("/scan/B1-S1-P1.jpg").status_code == 404
    scan.unlink()
    assert "No scan found." in client.get("/page/B1-S1-P1").text


def test_it_is_never_part_of_the_site() -> None:
    root = Path(decide.__file__).parent
    ignored = (root.parent / ".dockerignore").read_text().split()
    for f in (p for p in root.rglob("decide*") if "__pycache__" not in p.parts):
        assert str(f.relative_to(root.parent)) in ignored
    assert "decide" not in (root / "app.py").read_text()
