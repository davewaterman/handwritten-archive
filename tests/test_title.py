from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from pipeline import bundles as bundles_file
from pipeline import title
from pipeline.drive import display_name
from pipeline.transcription import Transcription
from tests.conftest import WALTER


def reply(text: str, stop: str = "end_turn"):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        stop_reason=stop,
        model="claude-haiku-5-5",
        usage=SimpleNamespace(input_tokens=2000, output_tokens=10,
                              cache_read_input_tokens=0, cache_creation_input_tokens=0),
    )


class FakeClient:
    def __init__(self, text: str = "Harbor job search, choir", stop: str = "end_turn"):
        self.prompts: list[str] = []
        self.messages = SimpleNamespace(create=self._create)
        self._reply = reply(text, stop)

    def _create(self, **kwargs):
        self.prompts.append(kwargs["messages"][0]["content"])
        return self._reply


def write(root: Path, pid: str, text: str = "Job leads in Springfield", date: str | None = "2006",
          **fm) -> None:
    t = Transcription(id=pid, bundle=pid.split("-")[0], author="subject", kind="writing",
                      incidental=fm.pop("incidental", False), text=text, model="m",
                      date_estimate=date, tags=["job search"])
    out = root / t.bundle / f"{pid}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    rendered = t.render()
    if fm.get("withheld"):
        rendered = rendered.replace("\nreviewed:", "\nwithheld: true\nreviewed:", 1)
    out.write_text(rendered)


@pytest.mark.parametrize(
    "dates,span",
    [
        (["2006 (1 Aug 06 on the page)", "2006-11-29 (dated)", None], "2006"),
        (["2009 (nearby)", "2011 (Fri 3 June 11)", "2010"], "2009–2011"),
        ([None, "unknown"], None),
        # One stray year among many is a likely misreading, so it's left out.
        (["2011"] * 12 + ["1998 (a reprint dated 1998)"], "2011"),
        # ...but with few dated pages every year counts.
        (["2011", "1998"], "1998, 2011"),
        # Separate stretches are listed apart; more than three become one span.
        (["2006"] * 5 + ["2007"] * 2 + ["2024"] * 2 + ["2025"] * 8, "2006–2007, 2024–2025"),
        (["1990", "1995", "2000", "2005"], "1990–2005"),
    ],
)
def test_years_span_the_dated_pages(dates, span) -> None:
    assert title.years(dates) == span


def test_title_is_years_then_theme(tmp_path: Path) -> None:
    tr = tmp_path / "transcriptions"
    write(tr, "B2-S1-P1", date="2006 (1 Aug 06)")
    write(tr, "B2-S2-P1", date="2007 (Jan 07)")
    client = FakeClient('"Harbor job search, choir."')
    text, cost = title.make(tr, "B2", None, tmp_path / "usage.tsv", WALTER, client)
    assert text == "2006–2007 · Harbor job search, choir"
    assert cost is not None
    assert "B2\ttitle" in (tmp_path / "usage.tsv").read_text()


def test_only_pages_worth_reading_are_sent(tmp_path: Path) -> None:
    tr = tmp_path / "transcriptions"
    write(tr, "B2-S1-P1", text="Dear Anna, the job hunt goes on")
    write(tr, "B2-S1-P2", text="[incidental: Inquirer ad]", incidental=True)
    write(tr, "B2-S2-P1", text="[illegible]\n" * 20, withheld=True)
    client = FakeClient()
    title.make(tr, "B2", "2006", tmp_path / "usage.tsv", WALTER, client)
    prompt = client.prompts[0]
    assert "Dear Anna" in prompt
    assert "Inquirer" not in prompt and "[illegible]" not in prompt
    assert "'2006'" in prompt  # the bundle's own note, as a hint


def test_no_pages_or_a_refusal_is_an_error(tmp_path: Path) -> None:
    tr = tmp_path / "transcriptions"
    with pytest.raises(title.TitleError, match="no transcribed pages"):
        title.make(tr, "B9", None, tmp_path / "usage.tsv", WALTER, FakeClient())
    write(tr, "B2-S1-P1")
    with pytest.raises(title.TitleError, match="refusal"):
        title.make(tr, "B2", None, tmp_path / "usage.tsv", WALTER, FakeClient(stop="refusal"))


def registry(tmp_path: Path, **details) -> Path:
    path = tmp_path / "bundles.yaml"
    bundles_file.save(path, {"B2": {"label": "2006", "sheets": 3, **details}})
    return path


def test_title_is_saved_beside_the_label_and_remade_until_edited(tmp_path: Path) -> None:
    tr = tmp_path / "transcriptions"
    write(tr, "B2-S1-P1")
    path = registry(tmp_path)
    usage_file = tmp_path / "usage.tsv"

    new, _ = title.update(path, tr, "B2", usage_file, WALTER, FakeClient("Job search"))
    saved = yaml.safe_load(path.read_text())["B2"]
    assert new == "2006 · Job search"
    assert saved["title"] == "2006 · Job search"
    assert saved["label"] == "2006" and saved["sheets"] == 3  # the rest is untouched

    # Untouched titles are remade as the bundle changes.
    new, _ = title.update(path, tr, "B2", usage_file, WALTER, FakeClient("Job search, choir"))
    assert new == "2006 · Job search, choir"

    # An edited title is kept, and no call is made.
    saved = bundles_file.load(path)
    saved["B2"]["title"] = "2006 · Looking for work in Harbor"
    bundles_file.save(path, saved)
    client = FakeClient("Something else")
    assert title.update(path, tr, "B2", usage_file, WALTER, client) == (None, None)
    assert client.prompts == []
    assert bundles_file.load(path)["B2"]["title"] == "2006 · Looking for work in Harbor"


def test_drive_names_bundles_by_title_then_label() -> None:
    assert display_name({"label": "2006", "title": "2006 · Job search"}) == "2006 · Job search"
    assert display_name({"label": "2006"}) == "2006"
    assert display_name({}) is None
