from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from PIL import Image

from pipeline import vetting
from pipeline.config import Paths
from pipeline.transcription import Transcription
from pipeline.vetting import Answer, settle
from tests.conftest import WALTER



def said(verdict: str, *passages: str) -> Answer:
    return Answer(verdict=verdict, reason="Because.", check="Is it?", passages=list(passages))


class FakeClient:
    """Answers "public" unless told what to say about a page."""

    def __init__(self, answers: dict | None = None):
        self.answers = answers or {}
        self.asked: list[str] = []
        self.requests: list[dict] = []
        self.messages = SimpleNamespace(parse=self._parse)

    def _parse(self, **kw):
        page = kw["messages"][0]["content"][-1]["text"].split('id="')[1].split('"')[0]
        self.asked.append(page)
        self.requests.append(kw)
        answer = self.answers.get(page, said("public"))
        if isinstance(answer, Exception):
            raise answer
        stop = answer if isinstance(answer, str) else "end_turn"
        return SimpleNamespace(
            parsed_output=None if isinstance(answer, str) else answer, stop_reason=stop,
            model=kw["model"],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=100,
                                  cache_read_input_tokens=0, cache_creation_input_tokens=0))


def write(paths: Paths, pid: str, text: str = "The garden was quiet.", **fm) -> Path:
    withheld = fm.pop("withheld", False)
    t = Transcription(**{"id": pid, "bundle": pid.split("-")[0], "author": "subject",
                         "kind": "writing", "incidental": False, "text": text, "model": "m", **fm})
    out = paths.transcriptions / t.bundle / f"{pid}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    rendered = t.render()
    if withheld:
        rendered = rendered.replace("\nreviewed:", "\nwithheld: true\nreviewed:", 1)
    out.write_text(rendered)
    return out


@pytest.fixture
def archive(paths: Paths) -> Paths:
    paths.rules_file.write_text("Held back: the missing trombone.\n")
    write(paths, "B1-S1-P1")
    write(paths, "B1-S2-P1", "Who took the trombone?")
    return paths


def vet(paths: Paths, client: FakeClient, **kw) -> vetting.Report:
    return vetting.run(paths, ["B1"], WALTER, client=client, **kw)


def current(paths: Paths, pid: str) -> str | None:
    """The verdict another part of the code would be given for a page."""
    page = next(p for p in vetting.load_pages(paths, ["B1"]) if p.id == pid)
    return vetting.verdict(page, vetting.load_results(paths.vetting, "B1").get(pid),
                           vetting.instructions(paths.rules_file, WALTER),
                           vetting.load_decisions(paths.decisions_file).get(pid))


def test_a_doubt_left_unsaid_is_unsure() -> None:
    assert settle(said("public")) == "public"
    assert settle(said("held back", "the trombone")) == "held back"
    assert settle(said("unsure")) == "unsure"
    assert settle(said("public", "the trombone")) == "unsure"


def test_an_incidental_page_is_held_back_unread(archive: Paths) -> None:
    write(archive, "B1-S1-P2", "[incidental: phone bill]", incidental=True, author="other")
    client = FakeClient()
    report = vet(archive, client)
    assert "B1-S1-P2" not in client.asked and report.remaining == 0
    assert current(archive, "B1-S1-P2") == "held back"


def test_an_incidental_page_called_public_before_is_held_back(archive: Paths) -> None:
    vet(archive, FakeClient())
    assert current(archive, "B1-S1-P1") == "public"
    page = next(p for p in vetting.load_pages(archive, ["B1"]) if p.id == "B1-S1-P1")
    result = vetting.load_results(archive.vetting, "B1")["B1-S1-P1"]
    system = vetting.instructions(archive.rules_file, WALTER)
    incidental = replace(page, kind="incidental")
    result["page"] = incidental.fingerprint()
    assert vetting.verdict(incidental, result, system) == "held back"


def test_the_curator_can_publish_an_incidental_page(archive: Paths) -> None:
    write(archive, "B1-S1-P2", "[incidental: a flyer]", incidental=True, author="other")
    page = next(p for p in vetting.load_pages(archive, ["B1"]) if p.id == "B1-S1-P2")
    archive.decisions_file.write_text(
        f"{page.id}: {{verdict: public, page: '{page.fingerprint()}'}}\n")
    assert current(archive, page.id) == "public"


def test_each_page_is_read_and_saved(archive: Paths) -> None:
    client = FakeClient({"B1-S2-P1": said("held back", "took the trombone")})
    report = vet(archive, client)
    assert sorted(client.asked) == ["B1-S1-P1", "B1-S2-P1"]
    assert report.vetted == {"B1-S1-P1": "public", "B1-S2-P1": "held back"}
    assert report.remaining == 0 and report.cost > 0
    saved = json.loads((archive.vetting / "B1.json").read_text())["B1-S2-P1"]
    assert (saved["verdict"], saved["reason"]) == ("held back", "Because.")
    assert saved["check"] == "Is it?" and saved["passages"] == ["took the trombone"]
    assert "B1-S1-P1\tvetting" in archive.usage_file.read_text()


def test_the_model_is_given_the_rules_and_the_name(archive: Paths) -> None:
    client = FakeClient()
    vet(archive, client, only=["B1-S1-P1"])
    system = client.requests[0]["system"][0]["text"]
    assert "missing trombone" in system and "Walter Ashby" in system


def test_holding_a_page_back_lasts_and_settles_only_that_page(archive: Paths) -> None:
    vet(archive, FakeClient())
    archive.decisions_file.write_text("B1-S1-P1: {verdict: held back, why: kindness}\n")
    assert current(archive, "B1-S1-P1") == "held back"
    assert current(archive, "B1-S2-P1") == "public"
    write(archive, "B1-S1-P1", "The garden was not quiet.")
    assert current(archive, "B1-S1-P1") == "held back"
    client = FakeClient()
    vet(archive, client)
    assert client.asked == []  # nothing left to ask about it


def test_publishing_a_page_lasts_until_it_changes(archive: Paths) -> None:
    page = vetting.load_pages(archive, ["B1"])[0]
    archive.decisions_file.write_text(
        f"{page.id}: {{verdict: public, page: '{page.fingerprint()}'}}\n")
    assert current(archive, page.id) == "public"
    write(archive, page.id, "The garden was not quiet.")
    assert current(archive, page.id) is None


@pytest.mark.parametrize("bad", ["{verdict: maybe}", "{verdict: public}"])
def test_a_decision_that_makes_no_sense_stops_the_run(archive: Paths, bad: str) -> None:
    archive.decisions_file.write_text(f"B1-S1-P1: {bad}\n")
    with pytest.raises(vetting.VettingError, match="B1-S1-P1"):
        vet(archive, FakeClient())


def test_a_rerun_reads_only_new_and_changed_pages(archive: Paths) -> None:
    vet(archive, FakeClient())
    again = FakeClient()
    vet(archive, again)
    assert again.asked == []

    write(archive, "B1-S2-P1", "Who took the trombone? Not me.")
    write(archive, "B1-S3-P1")
    vet(archive, again)
    assert set(again.asked) == {"B1-S2-P1", "B1-S3-P1"}


def test_a_page_with_no_current_result_is_not_public(archive: Paths) -> None:
    assert current(archive, "B1-S1-P1") is None
    vet(archive, FakeClient())
    assert current(archive, "B1-S1-P1") == "public"
    write(archive, "B1-S1-P1", "The garden was not quiet.")
    assert current(archive, "B1-S1-P1") is None
    vet(archive, FakeClient())
    archive.rules_file.write_text("Held back: gardens too.\n")
    assert current(archive, "B1-S1-P1") is None


def test_keep_carries_verdicts_over_to_new_rules_without_the_model(archive: Paths) -> None:
    vet(archive, FakeClient({"B1-S2-P1": said("held back")}))
    archive.rules_file.write_text("Held back: gardens too.\n")
    write(archive, "B1-S2-P1", "Who took the trombone? Not me.")
    assert vetting.keep(archive, ["B1"], WALTER) == 1
    assert current(archive, "B1-S1-P1") == "public" and current(archive, "B1-S2-P1") is None
    kept = vetting.load_results(archive.vetting, "B1")["B1-S1-P1"]
    assert kept["kept_from"] and kept["kept_from"] != kept["rules"]
    again = FakeClient()
    vet(archive, again)
    assert again.asked == ["B1-S2-P1"]
    assert vetting.keep(archive, ["B1"], WALTER) == 0


def test_keep_never_overrides_a_decision(archive: Paths) -> None:
    vet(archive, FakeClient())
    archive.decisions_file.write_text("B1-S1-P1: {verdict: held back}\n")
    archive.rules_file.write_text("Held back: gardens too.\n")
    vetting.keep(archive, ["B1"], WALTER)
    assert current(archive, "B1-S1-P1") == "held back"


def test_changed_tags_and_author_count_as_a_change(archive: Paths) -> None:
    vet(archive, FakeClient())
    write(archive, "B1-S1-P1", tags=["trombone"])
    write(archive, "B1-S2-P1", "Who took the trombone?", author="other")
    assert current(archive, "B1-S1-P1") is None and current(archive, "B1-S2-P1") is None


def test_a_failed_page_stays_private_and_is_tried_again(archive: Paths) -> None:
    down = anthropic.APIConnectionError(request=httpx.Request("POST", "https://example.com"))
    report = vet(archive, FakeClient({"B1-S1-P1": down}))
    assert list(report.failed) == ["B1-S1-P1"] and report.remaining == 1
    assert current(archive, "B1-S1-P1") is None
    retry = FakeClient()
    vet(archive, retry)
    assert set(retry.asked) == {"B1-S1-P1"}


def test_a_page_the_model_declines_is_left_to_the_curator(archive: Paths) -> None:
    blocked = anthropic.BadRequestError(
        "Output blocked by content filtering policy", body=None,
        response=httpx.Response(400, request=httpx.Request("POST", "https://example.com")))
    report = vet(archive, FakeClient({"B1-S1-P1": "refusal", "B1-S2-P1": blocked}))
    assert report.vetted == {"B1-S1-P1": "unsure", "B1-S2-P1": "unsure"}
    assert not report.failed


def test_a_cut_short_answer_is_a_failure(archive: Paths) -> None:
    report = vet(archive, FakeClient({"B1-S1-P1": "max_tokens"}))
    assert list(report.failed) == ["B1-S1-P1"]


def test_the_scan_is_sent_where_the_text_only_describes_it(archive: Paths) -> None:
    write(archive, "B1-S1-P2", "[drawing: a heron]", kind="drawing")
    scan = archive.scans / "B1" / "B1-S1-P2.jpg"
    missing = vet(archive, FakeClient())
    assert list(missing.failed) == ["B1-S1-P2"]  # no scan to look at, so no verdict

    scan.parent.mkdir(parents=True)
    Image.new("RGB", (200, 260), "white").save(scan)
    client = FakeClient()
    vet(archive, client)
    assert [c["type"] for c in client.requests[0]["messages"][0]["content"]] == ["image", "text"]
    assert current(archive, "B1-S1-P2") == "public"
    Image.new("RGB", (400, 520), "white").save(scan)  # rescanned
    assert current(archive, "B1-S1-P2") is None


def test_withheld_pages_are_never_sent(archive: Paths) -> None:
    write(archive, "B1-S1-P1", withheld=True)
    client = FakeClient()
    vet(archive, client)
    assert set(client.asked) == {"B1-S2-P1"}
    with pytest.raises(vetting.VettingError, match="B1-S1-P1"):
        vet(archive, client, only=["B1-S1-P1"])


def test_a_sample_reports_what_is_left(archive: Paths) -> None:
    report = vet(archive, FakeClient(), sample=1)
    assert len(report.vetted) == 1 and report.remaining == 1


def test_there_must_be_rules(archive: Paths) -> None:
    archive.rules_file.unlink()
    with pytest.raises(vetting.VettingError, match="public-rules.md"):
        vet(archive, FakeClient())
