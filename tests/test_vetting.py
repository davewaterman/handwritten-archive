from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from PIL import Image

from pipeline import vetting
from pipeline.config import Paths
from pipeline.transcription import Transcription
from pipeline.vetting import Pass, combine
from tests.conftest import WALTER

FIRST, SECOND = 0, 1  # the two readings


def said(verdict: str, *passages: str) -> Pass:
    return Pass(verdict=verdict, reason="Because.", check="", passages=list(passages))


class FakeClient:
    """Answers "public" unless told what a reading says about a page."""

    def __init__(self, answers: dict | None = None):
        self.answers = answers or {}
        self.asked: list[tuple[str, int]] = []
        self.requests: list[dict] = []
        self.messages = SimpleNamespace(parse=self._parse)

    def _parse(self, **kw):
        page = kw["messages"][0]["content"][-1]["text"].split('id="')[1].split('"')[0]
        reading = int(kw["system"][0]["text"].endswith(vetting.READINGS[1]))
        self.asked.append((page, reading))
        self.requests.append(kw)
        answer = self.answers.get((page, reading), said("public"))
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
                           vetting.instructions(paths.rules_file, WALTER))


@pytest.mark.parametrize("first,second,verdict", [
    ("public", "public", "public"),
    ("held back", "held back", "held back"),
    ("public", "held back", "unsure"),
    ("public", "unsure", "unsure"),
    ("held back", "unsure", "unsure"),
    ("unsure", "unsure", "unsure"),
])
def test_only_agreement_settles_a_page(first, second, verdict) -> None:
    assert combine([said(first), said(second)]) == verdict
    assert combine([said(second), said(first)]) == verdict


def test_one_pass_is_never_enough() -> None:
    assert combine([said("public")]) == "unsure"
    assert combine([]) == "unsure"


def test_quoting_a_page_called_public_is_a_doubt() -> None:
    assert combine([said("public", "the trombone"), said("public")]) == "unsure"


def test_a_doubtful_incidental_page_is_held_back() -> None:
    assert combine([said("public"), said("unsure")], incidental=True) == "held back"
    assert combine([said("public"), said("public")], incidental=True) == "public"


def test_each_page_is_read_twice_and_saved(archive: Paths) -> None:
    client = FakeClient({("B1-S2-P1", m): said("held back", "took the trombone")
                         for m in (FIRST, SECOND)})
    report = vet(archive, client)
    assert sorted(client.asked) == sorted((p, m) for p in ("B1-S1-P1", "B1-S2-P1")
                                          for m in (FIRST, SECOND))
    assert report.vetted == {"B1-S1-P1": "public", "B1-S2-P1": "held back"}
    assert report.remaining == 0 and report.cost > 0
    saved = json.loads((archive.vetting / "B1.json").read_text())["B1-S2-P1"]
    assert len(saved["passes"]) == 2
    assert saved["passes"][0]["reason"] == "Because."
    assert saved["passes"][0]["passages"] == ["took the trombone"]
    assert "B1-S1-P1\tvetting" in archive.usage_file.read_text()


def test_neither_reading_sees_the_others_answer(archive: Paths) -> None:
    client = FakeClient()
    vet(archive, client, only=["B1-S1-P1"])
    first, second = client.requests
    assert first["messages"] == second["messages"]
    assert "missing trombone" in first["system"][0]["text"]
    assert "Walter Ashby" in first["system"][0]["text"]


def test_a_rerun_reads_only_new_and_changed_pages(archive: Paths) -> None:
    vet(archive, FakeClient())
    again = FakeClient()
    vet(archive, again)
    assert again.asked == []

    write(archive, "B1-S2-P1", "Who took the trombone? Not me.")
    write(archive, "B1-S3-P1")
    vet(archive, again)
    assert {p for p, _ in again.asked} == {"B1-S2-P1", "B1-S3-P1"}


def test_a_page_with_no_current_result_is_not_public(archive: Paths) -> None:
    assert current(archive, "B1-S1-P1") is None
    vet(archive, FakeClient())
    assert current(archive, "B1-S1-P1") == "public"
    write(archive, "B1-S1-P1", "The garden was not quiet.")
    assert current(archive, "B1-S1-P1") is None
    vet(archive, FakeClient())
    archive.rules_file.write_text("Held back: gardens too.\n")
    assert current(archive, "B1-S1-P1") is None


def test_changed_tags_and_author_count_as_a_change(archive: Paths) -> None:
    vet(archive, FakeClient())
    write(archive, "B1-S1-P1", tags=["trombone"])
    write(archive, "B1-S2-P1", "Who took the trombone?", author="other")
    assert current(archive, "B1-S1-P1") is None and current(archive, "B1-S2-P1") is None


def test_a_failed_page_stays_private_and_is_tried_again(archive: Paths) -> None:
    down = anthropic.APIConnectionError(request=httpx.Request("POST", "https://example.com"))
    report = vet(archive, FakeClient({("B1-S1-P1", SECOND): down}))
    assert list(report.failed) == ["B1-S1-P1"] and report.remaining == 1
    assert current(archive, "B1-S1-P1") is None
    assert f"B1-S1-P1\tvetting\t{vetting.MODEL}" in archive.usage_file.read_text()  # it still cost something
    retry = FakeClient()
    vet(archive, retry)
    assert {p for p, _ in retry.asked} == {"B1-S1-P1"}


def test_a_page_the_model_declines_is_left_to_the_curator(archive: Paths) -> None:
    blocked = anthropic.BadRequestError(
        "Output blocked by content filtering policy", body=None,
        response=httpx.Response(400, request=httpx.Request("POST", "https://example.com")))
    report = vet(archive, FakeClient({("B1-S1-P1", FIRST): "refusal", ("B1-S2-P1", FIRST): blocked}))
    assert report.vetted == {"B1-S1-P1": "unsure", "B1-S2-P1": "unsure"}
    assert not report.failed


def test_a_cut_short_answer_is_a_failure(archive: Paths) -> None:
    report = vet(archive, FakeClient({("B1-S1-P1", FIRST): "max_tokens"}))
    assert list(report.failed) == ["B1-S1-P1"]


def test_the_scan_is_sent_where_the_text_only_describes_it(archive: Paths) -> None:
    write(archive, "B1-S1-P2", "[incidental: phone bill]", incidental=True, author="other")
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
    assert {p for p, _ in client.asked} == {"B1-S2-P1"}
    with pytest.raises(vetting.VettingError, match="B1-S1-P1"):
        vet(archive, client, only=["B1-S1-P1"])


def test_a_sample_reports_what_is_left(archive: Paths) -> None:
    report = vet(archive, FakeClient(), sample=1)
    assert len(report.vetted) == 1 and report.remaining == 1


def test_there_must_be_rules(archive: Paths) -> None:
    archive.rules_file.unlink()
    with pytest.raises(vetting.VettingError, match="public-rules.md"):
        vet(archive, FakeClient())
