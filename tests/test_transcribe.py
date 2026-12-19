from __future__ import annotations

import datetime as dt

import pytest
from PIL import Image

from pipeline import usage
from pipeline.config import Paths
from pipeline.ingest import ingest
from pipeline.screening import SideFacts
from pipeline.transcribe import PageResult, TranscriptionError, transcribe_bundle
from pipeline.transcription import count_uncertain, read_frontmatter
from tests.conftest import make_capture

TEXT = "The tomatoes came in [early?] this year\n~~late~~ [illegible]"


def facts(kind: str, rotation: int = 0) -> SideFacts:
    return {
        "writing": SideFacts(rotation, False, "writing", False, "journal entry"),
        "ad": SideFacts(rotation, False, "none", True, "Inquirer subscription ad"),
        "blank": SideFacts(rotation, True, "none", False, "blank"),
    }[kind]


class FakeModel:
    """Screens each side by a lookup on its colour; records what it transcribed."""

    screen_model = "fake-screen-1"

    def __init__(self, by_color: dict[tuple, SideFacts], fail_on: str | None = None,
                 fail_screen: bool = False):
        self.by_color = by_color
        self.fail_on = fail_on
        self.fail_screen = fail_screen
        self.seen: dict[str, tuple[int, int]] = {}
        self.screened: list[int] = []
        self.previous: dict[str, str | None] = {}
        self.nearby: dict[str, list | None] = {}
        self._calls: list[usage.Call] = []

    def screen(self, sides: list[Image.Image]) -> list[SideFacts]:
        self._calls.append(usage.Call("screen", "claude-haiku-5-5", 8000, 200))
        if self.fail_screen:
            raise TranscriptionError("screening declined")
        self.screened.append(len(sides))
        # JPEG shifts colours slightly, so match the nearest red value.
        def nearest(img):
            red = img.getpixel((img.width // 2, img.height // 2))[0]
            return self.by_color[min(self.by_color, key=lambda k: abs(k[0] - red))]
        return [nearest(img) for img in sides]

    def transcribe(self, img: Image.Image, page_id: str, label: str | None,
                   previous: str | None = None, nearby_dates=None) -> PageResult:
        self.previous[page_id] = previous
        self.nearby[page_id] = nearby_dates
        self._calls.append(usage.Call("transcription", "claude-sonnet-5-5", 6000, 2000))
        if page_id == self.fail_on:
            raise TranscriptionError("model declined")
        self.seen[page_id] = img.size
        return PageResult("subject", "writing", TEXT, "2006 (from tab)", ["garden", "family"], "fake-1")

    def drain_usage(self):
        calls, self._calls = self._calls, []
        return calls


# Sides are told apart by colour: red channel 255 = writing, 0 = ad, 128 = blank.
WRITING, AD, BLANK = "rgb(255,0,0)", "rgb(0,0,255)", "rgb(128,128,128)"
SCREEN = {(255,): facts("writing", 90), (0,): facts("ad"), (128,): facts("blank", 180)}


def add_page(paths: Paths, pid: str, color: str, size=(60, 40)) -> None:
    make_capture(paths.scans / pid.split("-")[0] / f"{pid}.jpg",
                 dt.datetime(2026, 12, 2), source="photo", size=size, color=color)


@pytest.fixture
def duplex(paths: Paths) -> Paths:
    """X2: writing/ad, ad/writing, ad/blank, ad only, writing only."""
    for pid, color in [
        ("X2-S1-P1", WRITING), ("X2-S1-P2", AD),
        ("X2-S2-P1", AD), ("X2-S2-P2", WRITING),
        ("X2-S3-P1", AD), ("X2-S3-P2", BLANK),
        ("X2-S4-P1", AD),
        ("X2-S5-P1", WRITING),
    ]:
        add_page(paths, pid, color)
    ingest(paths, today=dt.date(2026, 12, 3))
    return paths


def run(paths: Paths, model: FakeModel, **kw):
    return transcribe_bundle(paths, "X2", model, log=lambda *_: None, **kw)


def fm(paths: Paths, pid: str) -> dict:
    return read_frontmatter(paths.transcriptions / "X2" / f"{pid}.md")


def body(paths: Paths, pid: str) -> str:
    return (paths.transcriptions / "X2" / f"{pid}.md").read_text().split("\n---\n", 1)[1]


def test_each_sheet_is_screened_once_with_both_sides(duplex: Paths) -> None:
    model = FakeModel(SCREEN)
    run(duplex, model)
    assert model.screened == [2, 2, 2, 1, 1]


def test_printed_side_is_incidental_only_when_he_wrote_on_the_back(duplex: Paths) -> None:
    report = run(duplex, FakeModel(SCREEN))
    assert report.decisions == {
        "X2-S1-P1": "transcribe", "X2-S1-P2": "incidental",
        "X2-S2-P1": "incidental", "X2-S2-P2": "transcribe",
        "X2-S3-P1": "transcribe", "X2-S3-P2": "blank",
        "X2-S4-P1": "transcribe",
        "X2-S5-P1": "transcribe",
    }


def test_incidental_page_gets_a_one_line_description_and_no_transcription_call(duplex: Paths) -> None:
    model = FakeModel(SCREEN)
    run(duplex, model)
    assert "X2-S1-P2" not in model.seen
    assert fm(duplex, "X2-S1-P2") == {
        "id": "X2-S1-P2", "bundle": "X2", "page_number": None, "date_estimate": None, "author": "other",
        "kind": "printed",
        "incidental": True, "tags": [], "uncertain_words": 0, "model": "fake-screen-1",
        "reviewed": False, "rotation": 0,
    }
    assert body(duplex, "X2-S1-P2") == "[incidental: Inquirer subscription ad]\n"


def test_blank_side_gets_no_file(duplex: Paths) -> None:
    run(duplex, FakeModel(SCREEN))
    assert not (duplex.transcriptions / "X2" / "X2-S3-P2.md").exists()
    assert (duplex.transcriptions / "X2" / "X2-S3-P1.md").exists()


def test_transcribed_page_has_plan_frontmatter_and_is_upright(duplex: Paths) -> None:
    model = FakeModel(SCREEN)
    run(duplex, model)
    assert model.seen["X2-S1-P1"] == (40, 60)  # 60×40 turned 90°
    assert fm(duplex, "X2-S1-P1") == {
        "id": "X2-S1-P1", "bundle": "X2", "page_number": None,
        "date_estimate": "2006 (from tab)",
        "author": "subject", "kind": "writing", "incidental": False, "tags": ["garden", "family"],
        "uncertain_words": 2, "model": "fake-1", "reviewed": False, "rotation": 90,
    }
    assert body(duplex, "X2-S1-P1") == TEXT + "\n"


def test_existing_transcriptions_are_kept_unless_forced(duplex: Paths) -> None:
    run(duplex, FakeModel(SCREEN))
    model = FakeModel(SCREEN)
    report = run(duplex, model)
    assert report.written == []
    # Only the sheet with a blank side is looked at again (blank sides have no file).
    assert model.screened == [2]
    assert len(run(duplex, FakeModel(SCREEN), force=True).written) == 7


def test_reviewed_transcriptions_are_never_overwritten(duplex: Paths) -> None:
    run(duplex, FakeModel(SCREEN))
    out = duplex.transcriptions / "X2" / "X2-S5-P1.md"
    reviewed = out.read_text().replace("reviewed: false", "reviewed: true")
    out.write_text(reviewed)
    report = run(duplex, FakeModel(SCREEN), force=True)
    assert "X2-S5-P1" in report.skipped
    assert out.read_text() == reviewed


def test_withheld_transcriptions_are_never_overwritten(duplex: Paths) -> None:
    # Redoing a withheld page would drop `withheld: true` and put it back on Drive.
    run(duplex, FakeModel(SCREEN))
    out = duplex.transcriptions / "X2" / "X2-S5-P1.md"
    withheld = out.read_text().replace("reviewed: false", "reviewed: false\nwithheld: true")
    out.write_text(withheld)
    report = run(duplex, FakeModel(SCREEN), force=True)
    assert "X2-S5-P1" in report.skipped
    assert out.read_text() == withheld


def test_one_page_can_be_redone_using_its_sheets_other_side(duplex: Paths) -> None:
    model = FakeModel(SCREEN)
    report = run(duplex, model, only=["X2-S2-P1"])
    assert report.decisions == {"X2-S2-P1": "incidental"}
    assert model.screened == [2]
    assert model.seen == {}


def test_failures_dont_stop_the_rest(duplex: Paths) -> None:
    report = run(duplex, FakeModel(SCREEN, fail_on="X2-S1-P1"))
    assert report.failed == [("X2-S1-P1", "model declined")]
    assert "X2-S1-P2" in report.written

    report = run(duplex, FakeModel(SCREEN, fail_screen=True), force=True)
    assert len(report.failed) == 8 and report.written == []


def test_unknown_page_or_bundle_is_refused(duplex: Paths) -> None:
    with pytest.raises(TranscriptionError, match="no such pages"):
        run(duplex, FakeModel(SCREEN), only=["X2-S9-P1"])
    with pytest.raises(TranscriptionError, match="ingest"):
        transcribe_bundle(duplex, "B7", FakeModel(SCREEN), log=lambda *_: None)


def test_every_call_is_logged_with_its_cost(duplex: Paths) -> None:
    report = run(duplex, FakeModel(SCREEN, fail_on="X2-S1-P1"))
    screen = (8000 * 0.10 + 200 * 0.50) / 1_000_000
    transcription = (6000 * 2 + 2000 * 10) / 1_000_000
    # 5 sheets screened; 5 pages sent for transcription (one failed, still billed).
    assert report.cost == pytest.approx(5 * screen + 5 * transcription)

    rows = [r.split("\t") for r in duplex.usage_file.read_text().splitlines()]
    assert tuple(rows[0]) == usage.COLUMNS
    assert [(r[1], r[2]) for r in rows[1:4]] == [
        ("X2-S1", "screen"), ("X2-S1-P1", "transcription"), ("X2-S2", "screen"),
    ]


def test_call_cost_uses_list_prices() -> None:
    call = usage.Call("transcription", "claude-sonnet-5-5", 1_000_000, 100_000, 1_000_000, 0)
    assert call.cost == pytest.approx(2.00 + 1.00 + 0.10)
    assert usage.Call("x", "unknown-model", 10, 10).cost is None


@pytest.mark.parametrize(
    "text,count",
    [
        ("plain words", 0),
        ("[early?] and [illegible] and [the?]", 3),
        ("[margin: call Bob?]", 0),
        ("[margin: call [Bob?]]", 1),
        ("[diagram: work → tired]", 0),
        ("[other: Jane Smith, email of 3 Jun 2009]\nSee you [Sunday?]\n[/other]", 1),
    ],
)
def test_uncertain_word_count(text: str, count: int) -> None:
    assert count_uncertain(text) == count


@pytest.mark.parametrize(
    "raw,tidied",
    [
        # Forms the model wrote on the X1/X2 samples instead of [word?].
        ("Edith Marlow[?]", "Edith [Marlow?]"),
        ("ve CAM [?]", "ve [CAM?]"),
        ("Course in Norbrook [?]", "Course in [Norbrook?]"),
        ("Wharfside [Wharfside?]", "[Wharfside?]"),
        ("12 Kestrel [Kestrel?]", "12 [Kestrel?]"),
        ("rect amp [rect amp?]", "[rect amp?]"),
        ("Ask your Spouse [?] what", "Ask your [Spouse?] what"),
        ("[?] prepared Otto", "[illegible] prepared Otto"),
        # Left alone: proper marks, and a guess that differs from the reading.
        ("[early?] and [illegible]", "[early?] and [illegible]"),
        ("Merlow [Marlow?]", "Merlow [Marlow?]"),
        ("Jane Doe(?).com", "Jane Doe(?).com"),
    ],
)
def test_stray_guess_marks_are_put_in_the_convention(raw: str, tidied: str) -> None:
    from pipeline.transcription import tidy

    assert tidy(raw) == tidied


def test_uncertain_count_includes_marks_tidied_into_the_convention() -> None:
    from pipeline.transcription import Transcription

    t = Transcription(
        id="X1-S1-P1", bundle="X1", author="subject", kind="writing", incidental=False,
        text="Nina[?]\nHarker [?]\n[?] went home", model="m",
    )
    assert t.frontmatter()["uncertain_words"] == 3


def test_each_page_is_sent_with_the_previous_pages_text(duplex: Paths) -> None:
    model = FakeModel(SCREEN)
    run(duplex, model)
    assert model.previous["X2-S1-P1"] is None
    # The back of sheet 2 follows its incidental front.
    assert model.previous["X2-S2-P2"] == "[incidental: Inquirer subscription ad]"
    # Sheet 4's front follows sheet 3's back... and S3-P2 (blank) has no file,
    # so S4-P1 gets S3-P1's text.
    assert model.previous["X2-S4-P1"] == TEXT


def test_printed_page_numbers_are_checked_after_each_run(duplex: Paths) -> None:
    model = FakeModel(SCREEN)
    numbers = {"X2-S1-P1": "10", "X2-S2-P2": "11", "X2-S4-P1": "14", "X2-S5-P1": "15"}
    original = model.transcribe

    def numbered(img, page_id, label, previous=None, nearby_dates=None):
        result = original(img, page_id, label, previous, nearby_dates)
        result.page_number = numbers.get(page_id)
        return result

    model.transcribe = numbered
    report = run(duplex, model)
    assert fm(duplex, "X2-S1-P1")["page_number"] == "10"
    # S4-P1 (14) follows S3-P1 (unnumbered), so only S4→S5 is compared: fine.
    assert report.sequence_warnings == []

    numbers["X2-S5-P1"] = "17"
    report = run(duplex, model, force=True, only=["X2-S5-P1"])
    assert report.sequence_warnings == ["X2-S4-P1 (p. 14) → X2-S5-P1 (p. 17): pp. 15–16 missing?"]


def test_nearby_pages_dates_are_sent_to_help_with_the_year(duplex: Paths) -> None:
    run(duplex, FakeModel(SCREEN))
    model = FakeModel(SCREEN)
    run(duplex, model, force=True, only=["X2-S2-P2"])
    # Transcribed neighbours on both sides, in box order; incidental and blank
    # pages have no date and are left out.
    assert model.nearby["X2-S2-P2"] == [
        ("X2-S1-P1", "2006 (from tab)"), ("X2-S3-P1", "2006 (from tab)"),
        ("X2-S4-P1", "2006 (from tab)"), ("X2-S5-P1", "2006 (from tab)"),
    ]


def test_weekday_am_pm_is_spelled_out() -> None:
    from pipeline.transcription import tidy

    assert tidy("Satpm 6Mar10 walk") == "Sat PM 6Mar10 walk"
    assert tidy("Satam, then Thurs pm") == "Sat AM, then Thurs PM"
    assert tidy("I sat on a Saturday") == "I sat on a Saturday"


def test_a_trial_run_writes_elsewhere_and_leaves_the_real_transcriptions_alone(duplex: Paths) -> None:
    import dataclasses

    trial = dataclasses.replace(duplex, transcriptions_dir=duplex.data / "trials" / "opus")
    report = run(trial, FakeModel(SCREEN))
    assert len(report.written) == 7
    assert (trial.transcriptions / "X2" / "X2-S1-P1.md").exists()
    assert not (duplex.transcriptions / "X2").exists()


@pytest.mark.parametrize(
    "text,flagged",
    [
        # B5-S5-P1: show-through on a blank back, read as a column of [illegible].
        ("[illegible]\n" * 20, True),
        # B5-S44-P1: a few words of the front's text show through too.
        ("[illegible]\n" * 12 + "[illegible] of the last [illegible]\n[illegible] I think [illegible]", True),
        # A hard page of real writing: some [illegible], mostly read.
        ("We drove to the lake early, " * 6 + "[illegible] " * 6, False),
        # A short page that is one unreadable word.
        ("[illegible]", False),
    ],
)
def test_mostly_illegible(text: str, flagged: bool) -> None:
    from pipeline.transcription import mostly_illegible

    assert mostly_illegible(text) is flagged


def test_mostly_illegible_pages_are_listed_after_the_run(duplex: Paths) -> None:
    model = FakeModel(SCREEN)
    original = model.transcribe

    def unreadable(img, page_id, label, previous=None, nearby_dates=None):
        result = original(img, page_id, label, previous, nearby_dates)
        if page_id == "X2-S2-P2":
            result.text = "[illegible]\n" * 15
        return result

    model.transcribe = unreadable
    report = run(duplex, model)
    assert report.illegible == ["X2-S2-P2"]
