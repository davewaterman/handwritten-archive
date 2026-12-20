from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from pipeline import initials, redact
from pipeline.config import Paths
from pipeline.initials import (BundleFound, Draft, DraftPerson, Found, FoundDetail, FoundName,
                               InitialsError, Listed, People)
from pipeline.redact import Redactor
from pipeline.transcription import split
from tests.conftest import WALTER

PEOPLE = People(
    people=[
        Listed("Edith Ashby", ["Edith", "Edie"]),
        Listed("Will Marsh", ["Will"], {"Will": ["B1-S1-P1"]}),
        Listed("Otto"),
        Listed("Tom Ashby", ["Tom"]),
        Listed("Tom Finch", ["Tom"], {"Tom": ["B1-S2-P1"]}),
    ],
    public=["Tom Waits", "Johnny Cash"],
)


def redactor(details: list[dict] | None = None) -> Redactor:
    return Redactor(PEOPLE, {"B1": BundleFound(details=details or [])}, WALTER)


@pytest.mark.parametrize("before, after", [
    ("Edith Ashby's boat, and Edie's", "[person A]'s boat, and [person A]'s"),
    ("EDITH called", "[person A] called"),
    ("Otto, Edith, Otto", "[person A], [person B], [person A]"),  # in order of appearance
    ("[Edith?] and ~~Edith~~", "[person A?] and ~~[person A]~~"),
    ("[other: Edith, email]\nHello Edith\n[/other]", "[other: person A, email]\nHello [person A]\n[/other]"),
    ("[margin: Edith, at [noon?]] Otto", "[margin: person A, at [noon?]] [person B]"),
    ("saw Edith\nAshby today", "saw [person A] today"),
    ("_Edith_", "_[person A]_"),
    ("Walter Ashby and the Ashby boat", "Walter Ashby and the Ashby boat"),
    ("Edith [Ashby?] and [Edith?] Ashby", "[person A] and [person A?]"),
    ("[Edith Ashby?], ~~Edith~~ Ashby, Edith ~~Ashby~~", "[person A?], ~~[person A]~~, ~~[person A]~~"),
    ("Edithson and Meredith", "Edithson and Meredith"),
    ("Walter Ashby, by Johnny Cash", "Walter Ashby, by Johnny Cash"),
    ("Tom played Tom Waits", "[person A] played Tom Waits"),  # the public figure keeps the name
])
def test_private_names_become_labels(before: str, after: str) -> None:
    assert redactor().redact(before) == after


def test_a_name_that_is_also_a_word_counts_only_where_it_was_found() -> None:
    assert redactor().redact("Will you ask Will?", "B1-S3-P1") == "Will you ask Will?"
    assert redactor().redact("Ask Will", "B1-S1-P1") == "Ask [person A]"


def test_a_shared_name_goes_to_the_person_found_on_that_page() -> None:
    both = "Tom Ashby, Tom Finch, Tom"
    assert redactor().redact(both, "B1-S2-P1") == "[person A], [person B], [person B]"
    assert redactor().redact(both, "B1-S9-P1") == "[person A], [person B], [person A]"


def test_a_longer_form_from_another_page_does_not_hide_a_shorter_one() -> None:
    people = People([Listed("Ned Finch", ["N."], {"N.": ["B1-S1-P1"]}),
                     Listed("Nora Marsh", ["N"], {"N": ["B1-S2-P1"]}),
                     Listed("Rose Orr", ["Rose and Ned"], {"Rose and Ned": ["B1-S1-P1"]}),
                     Listed("Ned Orr", ["Ned"])])
    r = Redactor(people, {}, WALTER)
    assert r.redact("That was N. Why?", "B1-S2-P1") == "That was [person A]. Why?"
    assert r.redact("Rose and Ned came", "B1-S2-P1") == "Rose and [person A] came"


@pytest.mark.parametrize("before, after", [
    ("write to edith.ashby@example.com.", "write to [email removed]."),
    ("From: edith@example.comHide", "From: [email removed]Hide"),
    ("[edith?]@example.com", "[email removed]"),
    ("call 215.555.0142 or (215) 555-0142", "call [phone removed] or [phone removed]"),
    ("215.5550142 and 555-\n0142", "[phone removed] and [phone removed]"),
    ("1-800-555-0142, 555-0142", "[phone removed], [phone removed]"),
    ("at 12 Harbour St., Apt 4, then", "at [address removed], then"),
    ("100 N. Old Mill Road", "[address removed]"),
    ("PO Box 12", "[address removed]"),
    ("mtg @ 7.30 on 11-29-06, $1,200.5000", "mtg @ 7.30 on 11-29-06, $1,200.5000"),
    ("2003-06-02 and 1998-1999 and 19460-1234", "2003-06-02 and 1998-1999 and 19460-1234"),
])
def test_contact_details_are_removed(before: str, after: str) -> None:
    assert redactor().redact(before) == after


def test_an_address_found_on_one_page_is_removed_from_all() -> None:
    r = redactor([{"text": "The Old Mill, no. 4", "kind": "address", "page": "B1-S1-P1"},
                  {"text": "Mill End", "kind": "address", "page": "B1-S1-P1"}])
    assert r.redact("The Old\nMill, no. 4", "B1-S8-P1") == "[address removed]"
    assert r.redact("Mill End", "B1-S1-P1") == "[address removed]"
    assert r.redact("Mill End", "B1-S8-P1") == "Mill End"  # no number: too vague to remove everywhere


def test_a_username_with_a_private_name_in_it_is_removed() -> None:
    r = redactor([{"text": "mredith77@example.com", "kind": "email", "page": "B1-S1-P1"},
                  {"text": "newsletter@example.com", "kind": "email", "page": "B1-S1-P1"}])
    assert r.redact("from mredith77 and the newsletter") == "from [email removed] and the newsletter"


def test_a_page_records_whether_it_was_redacted() -> None:
    r = redactor()
    plain = r.page("B1-S1-P1", {"tags": ["boats"], "kind": "writing"}, "A boat.\n")
    assert (plain.frontmatter["redacted"], plain.frontmatter["show_scan"]) == (False, True)
    tag = r.page("B1-S1-P1", {"tags": ["edith", "boats"]}, "A boat.\n")
    assert tag.frontmatter["tags"] == ["boats"]
    assert (tag.redacted, tag.frontmatter["show_scan"]) == (True, False)
    date = r.page("B1-S1-P1", {"date_estimate": "1998 (from Edith's letter)"}, "A boat.\n")
    assert date.frontmatter["date_estimate"] == "1998 (from [person A]'s letter)" and date.redacted


def test_a_described_page_never_shows_its_scan() -> None:
    page = redactor().page("B1-S1-P1", {"incidental": True}, "[incidental: a phone bill]\n")
    assert (page.redacted, page.frontmatter["show_scan"]) == (False, False)


def test_letters_start_again_on_each_page() -> None:
    r = redactor()
    assert r.page("B1-S1-P1", {}, "Edith and Otto").text == "[person A] and [person B]"
    assert r.page("B1-S2-P1", {}, "Otto").text == "[person A]"


def test_a_page_uses_the_same_letters_in_its_date() -> None:
    page = redactor().page("B1-S1-P1", {"date_estimate": "1998 (Otto's note)"}, "Edith and Otto")
    assert page.frontmatter["date_estimate"] == "1998 ([person B]'s note)"


def test_initials_he_wrote_are_replaced_and_the_scan_left_off() -> None:
    r = Redactor(People([Listed("Edith Ashby", ["EA"], {"EA": ["B1-S1-P1"]})]), {}, WALTER)
    page = r.page("B1-S1-P1", {}, "Lunch with EA")
    assert page.text == "Lunch with [person A]" and not page.frontmatter["show_scan"]


def test_letters_go_on_past_z() -> None:
    labels = redact.Labels()
    marks = [labels.mark(i)[1:-1] for i in range(28)]
    assert marks[0] == "A" and marks[25:] == ["Z", "AA", "AB"]


def test_a_title_that_names_someone_needs_a_public_one() -> None:
    r = redactor()
    assert r.title({"title": "Letters to Edith"}) is None
    assert r.title({"title": "Letters to Edith", "public_title": "Letters"}) == "Letters"
    assert r.title({"title": "Letters", "public_title": "To Edith"}) is None
    assert r.title({"title": "Boats"}) == "Boats"


# ---- the two commands, with a stand-in model ----

def write(paths: Paths, pid: str, text: str, **fm) -> None:
    f = paths.transcriptions / pid.split("-")[0] / f"{pid}.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    head = yaml.safe_dump({"id": pid, "kind": "writing", "tags": [], **fm})
    f.write_text(f"---\n{head}---\n{text}\n")


class FakeClient:
    def __init__(self, **answers):
        self.answers, self.prompts = answers, []
        self.messages = SimpleNamespace(stream=self._stream)

    def _stream(self, *, model, max_tokens, messages, output_format):
        prompt = messages[0]["content"]
        self.prompts.append((output_format.__name__, prompt))
        answer = self.answers[output_format.__name__]
        response = SimpleNamespace(
            parsed_output=answer(prompt) if callable(answer) else answer,
            stop_reason="end_turn", model=model,
            usage=SimpleNamespace(input_tokens=1, output_tokens=1,
                                  cache_read_input_tokens=0, cache_creation_input_tokens=0))

        class Stream:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def get_final_message(self): return response
        return Stream()


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    p = Paths(files_root=tmp_path / "files", data=tmp_path / "data")
    write(p, "B1-S1-P1", "Edith and Will came. I will row. 555-0142")
    write(p, "B1-S2-P1", "Nothing but herons.")
    write(p, "B1-S3-P1", "A secret about Edith.", withheld=True)
    write(p, "X1-S1-P1", "Edith")
    p.person_file.write_text("name: Walter\nsurname: Ashby\nyears: 1931–2009\n")
    p.bundles_file.write_text("B1:\n  title: 1998 · Letters to Edith\nX1:\n  sample: true\n")
    return p


FOUND = Found(
    names=[FoundName(text="Edith", who="Edith Ashby", public=False, pages=["B1-S1-P1", "B1-S2-P1"]),
           FoundName(text="Will", who="Will", public=False, pages=["B1-S1-P1"])],
    details=[FoundDetail(text="555-0142", kind="phone", page="B1-S1-P1")])


def find(paths: Paths, client: FakeClient) -> list[str]:
    said: list[str] = []
    initials.find(paths.transcriptions, paths.names_found, "", WALTER, paths.usage_file, client,
                  say=said.append)
    return said


def draft(paths: Paths, client: FakeClient) -> People:
    people = People.load(paths.initials_file)
    initials.draft(initials.load_found(paths.names_found), people, paths.transcriptions, "", WALTER,
                   paths.usage_file, client)
    initials.save(people, paths.initials_file)
    return People.load(paths.initials_file)


def test_only_new_and_changed_pages_are_read_again(paths: Paths) -> None:
    client = FakeClient(Found=FOUND)
    said = find(paths, client)
    assert "  B1-S2-P1: Edith" in said  # the model named a page she isn't on
    assert len(client.prompts) == 2  # one for each model
    assert "secret" not in client.prompts[0][1]
    find(paths, client)
    assert len(client.prompts) == 2
    write(paths, "B1-S2-P1", "Nothing but gulls.")
    find(paths, client)
    assert len(client.prompts) == 4 and "gulls" in client.prompts[2][1]
    assert "Edith and Will" not in client.prompts[2][1]


def test_the_draft_adds_to_the_list_and_keeps_edits(paths: Paths) -> None:
    answer = Draft(people=[DraftPerson(name="Edith Ashby", items=[1], public=False)])  # Will skipped
    client = FakeClient(Found=FOUND, Draft=answer)
    find(paths, client)
    people = {p.name: p for p in draft(paths, client).people}
    assert people["Edith Ashby"].also == ["Edith"]
    assert people["Will"].only_on == {"Will": ["B1-S1-P1"]}  # "will" is a word too

    paths.initials_file.write_text(paths.initials_file.read_text().replace("- Edith\n", "- Edith\n  - Edie\n"))
    asked = len(client.prompts)
    assert {p.name: p.also for p in draft(paths, client).people}["Edith Ashby"] == ["Edith", "Edie"]
    assert len(client.prompts) == asked  # nothing new to ask about


def test_a_word_rarely_used_as_a_name_counts_only_where_it_is_one(paths: Paths) -> None:
    for n, text in enumerate(["Rosa and Mom and Nan called.", "Off to Santa Rosa. nan@example.com", "Santa Rosa. nan@example.com"], 5):
        write(paths, f"B1-S{n}-P1", text)
    client = FakeClient(
        Found=Found(names=[FoundName(text="Rosa", who="Rosa", public=False, pages=["B1-S5-P1"]),
                           FoundName(text="Nan", who="Nan", public=False, pages=["B1-S5-P1"]),
                           FoundName(text="Mom", who="Mom", public=False, pages=["B1-S5-P1"])], details=[]),
        Draft=Draft(people=[]))
    find(paths, client)
    people = {p.name: p.only_on for p in draft(paths, client).people}
    # "Mom" isn't a name, and Nan's email address doesn't make "Nan" a word.
    assert people == {"Rosa": {"Rosa": ["B1-S5-P1"]}, "Nan": {}}


def test_redacted_pages_are_written_and_unready_ones_are_not(paths: Paths) -> None:
    client = FakeClient(Found=FOUND, Draft=Draft(
        people=[DraftPerson(name="Edith Ashby", items=[1], public=False)]))
    find(paths, client)
    draft(paths, client)
    write(paths, "B1-S4-P1", "A new page about Edith.")
    report = redact.build(paths)
    assert (report.pages, report.redacted, list(report.not_ready)) == (2, 1, ["B1-S4-P1"])
    out = paths.redacted / "transcriptions" / "B1"
    assert sorted(f.name for f in out.iterdir()) == ["B1-S1-P1.md", "B1-S2-P1.md"]
    fm, text = split((out / "B1-S1-P1.md").read_text())
    assert text == "[person A] and [person B] came. I will row. [phone removed]\n"
    assert fm["redacted"] is True and fm["show_scan"] is False
    assert yaml.safe_load((paths.redacted / "bundles.yaml").read_text()) == {
        "B1": {"title": None}}
    assert report.untitled == ["B1"]


def test_a_bare_name_only_seen_with_a_title_counts_nowhere(paths: Paths) -> None:
    write(paths, "B1-S5-P1", "Saw Dr. T and Dr. Young. T-shirts for the young. Young at heart.")
    client = FakeClient(
        Found=Found(names=[FoundName(text="Dr. T", who="T", public=False, pages=["B1-S5-P1"]),
                           FoundName(text="Dr. Young", who="Young", public=False, pages=["B1-S5-P1"])],
                    details=[]),
        Draft=Draft(people=[DraftPerson(name="T", items=[1], public=False),
                            DraftPerson(name="Young", items=[2], public=False)]))
    find(paths, client)
    draft(paths, client)
    redact.build(paths)
    _, text = split((paths.redacted / "transcriptions" / "B1" / "B1-S5-P1.md").read_text())
    assert text == "Saw [person A] and [person B]. T-shirts for the young. Young at heart.\n"


def test_a_name_listed_for_other_pages_only_holds_the_page_back(paths: Paths) -> None:
    find(paths, FakeClient(Found=FOUND))
    initials.save(People([Listed("Edith"), Listed("Will", only_on={"Will": ["B1-S9-P1"]})]),
                  paths.initials_file)
    assert redact.build(paths).not_ready == {"B1-S1-P1": "add this page to `only_on` for: Will"}


def test_a_name_missing_from_the_list_holds_the_page_back(paths: Paths) -> None:
    find(paths, FakeClient(Found=FOUND))
    initials.save(People([Listed("Edith")]), paths.initials_file)
    assert redact.build(paths).not_ready == {"B1-S1-P1": "not on the list: Will"}


def test_the_list_is_needed_and_every_entry_has_a_name(paths: Paths) -> None:
    paths.initials_file.write_text("people:\n- also: [Nan]\n")
    with pytest.raises(InitialsError, match="no name"):
        People.load(paths.initials_file)
    paths.initials_file.unlink()
    with pytest.raises(InitialsError, match="archive initials"):
        redact.build(paths)
