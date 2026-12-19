from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from pipeline import initials, redact
from pipeline.config import Paths
from pipeline.initials import (BundleFound, Draft, DraftPerson, Found, FoundDetail, FoundName,
                               InitialsError, Listed, People, initials_of)
from pipeline.redact import Redactor
from pipeline.transcription import split
from tests.conftest import WALTER

PEOPLE = People(
    people=[
        Listed("Edith Ashby", "EA", ["Edith", "Edie"]),
        Listed("Will Marsh", "WM", ["Will"], {"Will": ["B1-S1-P1"]}),
        Listed("Otto"),
        Listed("Tom Ashby", "TA", ["Tom"]),
        Listed("Tom Finch", "TF", ["Tom"], {"Tom": ["B1-S2-P1"]}),
    ],
    public=["Tom Waits", "Johnny Cash"],
)


def redactor(details: list[dict] | None = None) -> Redactor:
    return Redactor(PEOPLE, {"B1": BundleFound(details=details or [])}, WALTER)


@pytest.mark.parametrize("before, after", [
    ("Edith Ashby's boat, and Edie's", "EA's boat, and EA's"),
    ("EDITH called", "EA called"),
    ("[Edith?] and ~~Edith~~", "[EA?] and ~~EA~~"),
    ("[other: Edith, email]\nHello\n[/other]", "[other: EA, email]\nHello\n[/other]"),
    ("saw Edith\nAshby today", "saw EA today"),
    ("_Edith_", "_EA_"),
    ("Walter Ashby and the Ashby boat", "Walter Ashby and the Ashby boat"),
    ("Edith [Ashby?] and [Edith?] Ashby", "EA and [EA?]"),
    ("[Edith Ashby?], ~~Edith~~ Ashby, Edith ~~Ashby~~", "[EA?], ~~EA~~, ~~EA~~"),
    ("Otto came", "O came"),  # initials not known yet
    ("Edithson and Meredith", "Edithson and Meredith"),
    ("Walter Ashby, by Johnny Cash", "Walter Ashby, by Johnny Cash"),
    ("Tom played Tom Waits", "TA played Tom Waits"),  # the public figure keeps the name
])
def test_private_names_become_initials(before: str, after: str) -> None:
    assert redactor().redact(before) == after


def test_a_name_that_is_also_a_word_counts_only_where_it_was_found() -> None:
    assert redactor().redact("Will you ask Will?", "B1-S3-P1") == "Will you ask Will?"
    assert redactor().redact("Ask Will", "B1-S1-P1") == "Ask WM"


def test_a_shared_name_goes_to_the_person_found_on_that_page() -> None:
    assert redactor().redact("Tom", "B1-S2-P1") == "TF"
    assert redactor().redact("Tom", "B1-S9-P1") == "TA"


def test_a_longer_form_from_another_page_does_not_hide_a_shorter_one() -> None:
    people = People([Listed("Ned Finch", "NF", ["N."], {"N.": ["B1-S1-P1"]}),
                     Listed("Nora Marsh", "NM", ["N"], {"N": ["B1-S2-P1"]}),
                     Listed("Rose Orr", "RO", ["Rose and Ned"], {"Rose and Ned": ["B1-S1-P1"]}),
                     Listed("Ned Orr", "NO", ["Ned"])])
    r = Redactor(people, {}, WALTER)
    assert r.redact("That was N. Why?", "B1-S2-P1") == "That was NM. Why?"
    assert r.redact("Rose and Ned came", "B1-S2-P1") == "Rose and NO came"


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
    assert tag.frontmatter["tags"] == ["EA", "boats"]
    assert (tag.redacted, tag.frontmatter["show_scan"]) == (True, False)
    date = r.page("B1-S1-P1", {"date_estimate": "1998 (from Edith's letter)"}, "A boat.\n")
    assert date.frontmatter["date_estimate"] == "1998 (from EA's letter)" and date.redacted


def test_a_described_page_never_shows_its_scan() -> None:
    page = redactor().page("B1-S1-P1", {"incidental": True}, "[incidental: a phone bill]\n")
    assert (page.redacted, page.frontmatter["show_scan"]) == (False, False)


@pytest.mark.parametrize("name, expected", [
    ("Jane Doe", "JD"), ("Dr. Jane Q. Doe", "JD"), ("Dr. Doe", None), ("Edith", None),
    ("Edith (the neighbour)", None), ("Tom F.", None),
])
def test_initials_need_a_first_name_and_a_surname(name: str, expected: str | None) -> None:
    assert initials_of(name) == expected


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
    assert (people["Edith Ashby"].initials, people["Edith Ashby"].also) == ("EA", ["Edith"])
    assert people["Will"].initials is None
    assert people["Will"].only_on == {"Will": ["B1-S1-P1"]}  # "will" is a word too

    paths.initials_file.write_text(paths.initials_file.read_text().replace("EA", "EB"))
    asked = len(client.prompts)
    assert {p.name: p.initials for p in draft(paths, client).people}["Edith Ashby"] == "EB"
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
    assert text == "EA and W came. I will row. [phone removed]\n"
    assert fm["redacted"] is True and fm["show_scan"] is False
    assert yaml.safe_load((paths.redacted / "bundles.yaml").read_text()) == {
        "B1": {"title": "1998 · Letters to EA"}}


def test_a_name_missing_from_the_list_holds_the_page_back(paths: Paths) -> None:
    find(paths, FakeClient(Found=FOUND))
    initials.save(People([Listed("Edith", "EA")]), paths.initials_file)
    assert redact.build(paths).not_ready == {"B1-S1-P1": "not on the list: Will"}


def test_initials_yaml_mistakes_are_refused(paths: Paths) -> None:
    paths.initials_file.write_text("people:\n- name: Nan Orr\n  initials: NO\n")
    with pytest.raises(InitialsError, match="quotes"):
        People.load(paths.initials_file)
    paths.initials_file.unlink()
    with pytest.raises(InitialsError, match="archive initials"):
        redact.build(paths)
