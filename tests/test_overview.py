from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from pipeline import overview
from pipeline.overview import BundleMap, Card, Draft, MapPerson, MapTheme, Proposal, ProposedTopic
from pipeline.transcription import Transcription
from tests.conftest import WALTER

CONTEXT = """\
## People
- **Tom Ashby**: his first son. (checked)
- **Walter E. Ashby** and **Edith Ashby**: his parents. (checked)
- **Wren**: one of his best friends.
"""


def write_page(root: Path, pid: str, text: str = "Went to a meeting tonight.", **fm) -> None:
    bundle = pid.split("-")[0]
    t = Transcription(id=pid, bundle=bundle, author="subject", kind="writing",
                      incidental=fm.pop("incidental", False), text=text, model="m",
                      date_estimate=fm.pop("date", "2009"), tags=["aa"])
    md = t.render()
    if fm.get("withheld"):
        md = md.replace("---\n", "---\nwithheld: true\n", 1)
    (root / bundle).mkdir(parents=True, exist_ok=True)
    (root / bundle / f"{pid}.md").write_text(md)


class FakeClient:
    """Answers each step with what the test sets, and keeps the prompts."""

    def __init__(self, answers: dict):
        self.answers = answers
        self.prompts: list[tuple[str, str]] = []
        self.messages = SimpleNamespace(parse=self._parse)

    def _parse(self, *, model, max_tokens, messages, output_format):
        self.prompts.append((output_format.__name__, messages[0]["content"]))
        answer = self.answers[output_format.__name__]
        answer = answer(messages[0]["content"]) if callable(answer) else answer
        return SimpleNamespace(
            parsed_output=answer, stop_reason="end_turn", model=model,
            usage=SimpleNamespace(input_tokens=1000, output_tokens=100,
                                  cache_read_input_tokens=0, cache_creation_input_tokens=0),
        )


def bundle_map(prompt: str) -> BundleMap:
    b = "B2" if 'id="B2-' in prompt else "B1"
    return BundleMap(
        summary=f"{b} is journals.",
        themes=[MapTheme(name="Music and choir", summary="Rehearsals.",
                         pages=[f"{b}-S1-P1", f"{b}-S1-P2", f"{b}-S9-P1"]),  # S9 isn't a page
                MapTheme(name="Work", summary="Jobs.", pages=[f"{b}-S2-P1"])],
        people=[MapPerson(name="Tom Ashby", pages=[f"{b}-S1-P1"])],
        key_pages=[f"{b}-S1-P1"],
    )


PROPOSAL = Proposal(topics=[
    ProposedTopic(name="Work", about="His jobs.", themes=["B1.2", "B2.2"]),
    ProposedTopic(name="Music", about="The choir and its concerts.", themes=["B1.1", "B2.1", "B1.1"]),
    ProposedTopic(name="Nothing real", about="", themes=["B9.1"]),
])

DRAFT = Draft(
    intro=["Walter kept journals for years. [B1-S1-P1]", "He wrote about work. [B2-S2-P1]"],
    cards=[Card(topic="Music", text="He went to rehearsals. [B1-S1-P2, B2-S1-P1]",
                questions=["What did Walter write about the choir?", "Who did he meet there?"]),
           Card(topic="work", text="He looked for jobs. [B1-S2-P1]",
                questions=["What jobs did he want?"])],
    family="He wrote often about Tom. [B1-S1-P1]",
)


@pytest.fixture
def repo(tmp_path: Path) -> SimpleNamespace:
    tr = tmp_path / "data" / "transcriptions"
    for b in ("B1", "B2"):
        for pid in ("S1-P1", "S1-P2", "S2-P1"):
            write_page(tr, f"{b}-{pid}")
    write_page(tr, "B1-S3-P1", incidental=True)
    write_page(tr, "X1-S1-P1")  # samples are left out
    client = FakeClient({"BundleMap": bundle_map, "Proposal": PROPOSAL, "Draft": DRAFT})
    usage_file = tmp_path / "data" / "usage.tsv"
    lines: list[str] = []

    def run(**kw):
        return overview.run(tr, tmp_path / "data", CONTEXT, usage_file, WALTER, client=client,
                            say=lines.append, **kw)

    return SimpleNamespace(tr=tr, data=tmp_path / "data", files=overview.Files(tmp_path / "data"),
                           client=client, usage=usage_file, lines=lines, run=run)


def approve(repo, edit=None, guidance="") -> None:
    data = yaml.safe_load(repo.files.topics.read_text())
    data["approved"] = True
    data["guidance"] = guidance
    if edit:
        edit(data["topics"])
    repo.files.topics.write_text(yaml.safe_dump(data, sort_keys=False))


def test_first_run_maps_bundles_and_stops_at_the_proposal(repo):
    assert repo.run() == 0

    maps = sorted(p.name for p in repo.files.maps.glob("*.json"))
    assert maps == ["B1.json", "B2.json"]
    b1 = json.loads((repo.files.maps / "B1.json").read_text())
    assert b1["pages"] == 3  # the incidental page isn't read
    assert b1["themes"][0]["pages"] == ["B1-S1-P1", "B1-S1-P2"]  # B1-S9-P1 isn't a page
    assert 'id="B1-S3-P1"' not in repo.client.prompts[0][1]

    data = yaml.safe_load(repo.files.topics.read_text())
    assert data["approved"] is False
    assert [t["name"] for t in data["topics"]] == ["Music", "Work"]  # by pages; B9.1 dropped
    assert data["topics"][0]["pages"] == 4
    assert data["topics"][0]["themes"] == ["B1.1", "B2.1"]
    assert not repo.files.overview.exists()
    steps = [line.split("\t")[2] for line in repo.usage.read_text().splitlines()[1:]]
    assert steps == ["overview-map", "overview-map", "overview-propose"]


def test_unchanged_bundles_are_not_read_again(repo):
    repo.run()
    repo.client.prompts.clear()
    repo.run()
    assert [k for k, _ in repo.client.prompts] == []  # waiting for approval, nothing read

    write_page(repo.tr, "B2-S4-P1", text="New page.")
    repo.run()
    assert [k for k, _ in repo.client.prompts] == ["BundleMap"]
    assert 'id="B2-S4-P1"' in repo.client.prompts[0][1]


def test_dave_s_starting_topics_go_to_the_proposal(repo):
    repo.run(propose_again=True, start=["Faith", "Family"])
    prompt = [p for k, p in repo.client.prompts if k == "Proposal"][0]
    assert "- Faith\n- Family" in prompt


def test_approved_topics_are_written_with_page_ids(repo):
    repo.run()
    def edit(topics):
        topics[1]["name"] = "Jobs and money"
        topics.reverse()  # the order set by hand is kept, not re-sorted by pages

    approve(repo, edit, guidance="Give his sons more weight.")
    DRAFT.cards[1].topic = "Jobs and money"
    try:
        assert repo.run() == 0
    finally:
        DRAFT.cards[1].topic = "work"

    text = repo.files.overview.read_text()
    assert [h for h, _ in overview.sections(text)] == [
        "Intro", "Jobs and money", "Music", "Family and friends"]
    assert "He went to rehearsals. [B1-S1-P2, B2-S1-P1]" in text
    assert "- What did Walter write about the choir?" in text
    assert "Most in: Bundle 1, Bundle 2" in text
    assert "Names: Tom Ashby, Walter E. Ashby, Edith Ashby" in text
    assert "Wren" not in text.split("Names:")[1]
    write_prompt = [p for k, p in repo.client.prompts if k == "Draft"][0]
    assert "Jobs and money" in write_prompt and "discreet" in write_prompt
    assert "checked" not in write_prompt
    assert "<family_request>\nGive his sons more weight.\n</family_request>" in write_prompt
    assert not [line for line in repo.lines if "isn't indexed" in line or "No page IDs" in line]


def test_hand_edits_are_kept_section_by_section(repo):
    repo.run()
    approve(repo)
    repo.run()
    text = repo.files.overview.read_text()
    edited = text.replace("He went to rehearsals.", "He went to rehearsals most weeks.")
    repo.files.overview.write_text(edited)

    DRAFT.intro[0] = "Walter kept journals all his life. [B1-S1-P1]"
    try:
        repo.run()
    finally:
        DRAFT.intro[0] = "Walter kept journals for years. [B1-S1-P1]"

    text = repo.files.overview.read_text()
    assert "He went to rehearsals most weeks." in text  # the edit is kept
    assert "Walter kept journals all his life." in text  # untouched section rewritten
    assert any("Kept as you edited them: Music" in line for line in repo.lines)


def test_an_edited_section_whose_topic_is_gone_is_kept_at_the_end():
    last = "# Overview\n\n## Intro\n\nA\n\n## Old topic\n\nB\n"
    current = "# Overview\n\n## Intro\n\nA\n\n## Old topic\n\nB, edited\n"
    new = "# Overview\n\n## Intro\n\nA2\n\n## New topic\n\nC\n"
    text, kept = overview.merge(new, current, last)
    assert [h for h, _ in overview.sections(text)] == ["Intro", "New topic", "Old topic"]
    assert "A2" in text and "B, edited" in text
    assert kept == ["Old topic"]


def test_check_flags_unknown_and_missing_ids():
    text = ("# Overview\n\n## Intro\n\nOne. [B1-S1-P1]\n\nTwo, no ids.\n\n"
            "## Work\n\nThree. [B1-S1-P1, B7-S1-P1]\n\nQuestions:\n- Why?\n\nMost in: Bundle 1\n")
    found = overview.check(text, {"B1-S1-P1"})
    assert found.unknown == ["B7-S1-P1"]
    assert found.uncited == ["Intro: Two, no ids.…"]


def test_strip_ids():
    assert overview.strip_ids("He wrote. [B1-S1-P1, B12-S40-P2] Then more.") == "He wrote. Then more."
    assert overview.strip_ids("Brackets [like this] stay.") == "Brackets [like this] stay."


def test_long_bundles_are_read_in_parts():
    pages = [overview.Page(f"B1-S{i}-P1", None, "subject", "x" * 400) for i in range(1, 6)]
    runs = overview.parts(pages, limit=1000)
    assert [len(r) for r in runs] == [2, 2, 1]


def test_family_reads_checked_bold_names():
    assert overview.family(CONTEXT) == ["Tom Ashby", "Walter E. Ashby", "Edith Ashby"]
    assert overview.family("- **Ruthie / Ruth Calder**: wife. (checked)") == ["Ruth Calder"]


def test_homepage_reads_the_overview_without_page_ids():
    text = """# Overview

## Intro

He worked at the harbour [B28-S2-P1].

He wrote journals [B14-S36-P2, B27-S1-P1].

## Boats and the harbour

He wrote about the skiff [B28-S2-P1].

Questions:
- What did Walter write about the Lighthouse?
- How did he build the skiff?

Most in: Bundle 2, Bundle 14

## Family and friends

His sons appear throughout [B1-S4-P2].

Names: Tom Ashby, June
"""
    page = overview.homepage(text)
    assert page["intro"] == ["He worked at the harbour.", "He wrote journals."]
    assert page["topics"] == [{
        "title": "Boats and the harbour", "text": "He wrote about the skiff.",
        "questions": ["What did Walter write about the Lighthouse?", "How did he build the skiff?"],
        "bundles": ["B2", "B14"],
    }]
    assert page["family"] == {"text": "His sons appear throughout.",
                              "names": ["Tom Ashby", "June"]}


def test_homepage_skips_a_topic_the_model_left_out():
    text = "## Intro\n\nHello [B1-S1-P1].\n\n## Faith\n\n(Not written: the model left this topic out.)\n"
    assert overview.homepage(text)["topics"] == []
