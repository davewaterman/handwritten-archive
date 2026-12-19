from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from pipeline import context
from pipeline.claude import SYSTEM_PROMPT, Claude, system_blocks
from pipeline.transcription import Transcription
from tests.conftest import WALTER


def response(text: str = "", parsed=None, stop: str = "end_turn"):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        parsed_output=parsed,
        stop_reason=stop,
        model="claude-sonnet-5-5",
        usage=SimpleNamespace(input_tokens=1000, output_tokens=500,
                              cache_read_input_tokens=0, cache_creation_input_tokens=0),
    )


class FakeMessages:
    def __init__(self, reply):
        self.reply = reply
        self.kwargs: dict = {}

    def create(self, **kwargs):
        self.kwargs = kwargs
        return self.reply

    parse = create


def fake_client(reply):
    return SimpleNamespace(messages=FakeMessages(reply))


def write(root: Path, pid: str, text: str, **fm) -> None:
    t = Transcription(id=pid, bundle=pid.split("-")[0], author=fm.get("author", "subject"),
                      kind="writing", incidental=fm.get("incidental", False), text=text,
                      model="m")
    out = root / t.bundle / f"{pid}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(t.render())


def test_system_prompt_is_cached_with_or_without_context() -> None:
    plain = system_blocks(None, WALTER)
    assert plain == [{"type": "text", "text": SYSTEM_PROMPT.format(name="Walter"), "cache_control": {"type": "ephemeral"}}]

    with_ctx = system_blocks("## People\n- **Anna Ashby** — his sister", WALTER)
    assert with_ctx[0] == {"type": "text", "text": SYSTEM_PROMPT.format(name="Walter")}
    assert "Anna Ashby" in with_ctx[1]["text"]
    assert "[Anna?]" in with_ctx[1]["text"]  # the don't-force-names rule
    assert with_ctx[1]["cache_control"] == {"type": "ephemeral"}


def test_transcription_call_carries_the_context() -> None:
    parsed = SimpleNamespace(author="subject", kind="writing", date_estimate=None,
                             page_number=None, tags=[], text="hello")
    client = fake_client(response(parsed=parsed))
    Claude(WALTER, client=client, context="## People\n- **Claude Merrow**").transcribe(
        Image.new("RGB", (20, 30), "white"), "X1-S1-P1", None
    )
    system = client.messages.kwargs["system"]
    assert "Claude Merrow" in system[-1]["text"]


def test_gather_skips_incidental_pages(tmp_path: Path) -> None:
    write(tmp_path, "X1-S1-P1", "Dear Anna,")
    write(tmp_path, "X1-S2-P1", "[incidental: an ad]", incidental=True, author="other")
    gathered = context.gather(tmp_path)
    assert 'id="X1-S1-P1" author="subject"' in gathered
    assert "Dear Anna" in gathered
    assert "an ad" not in gathered


def test_suggest_sends_pages_and_existing_context_and_logs_cost(tmp_path: Path) -> None:
    write(tmp_path / "t", "X1-S1-P1", "Dear Anna,")
    client = fake_client(response(text="# Context for transcription\n..."))
    text, call = context.suggest(tmp_path / "t", "## People\n- **Anna** (checked)",
                                 tmp_path / "usage.tsv", WALTER, client=client)
    prompt = client.messages.kwargs["messages"][0]["content"]
    assert "Dear Anna" in prompt and "(checked)" in prompt
    assert text.startswith("# Context for transcription")
    assert call.cost == pytest.approx((1000 * 2 + 500 * 10) / 1_000_000)
    assert "\tcontext\tcontext\t" in (tmp_path / "usage.tsv").read_text()


def test_suggest_needs_transcriptions(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        context.suggest(tmp_path, None, tmp_path / "usage.tsv", WALTER, client=fake_client(response()))


def test_name_spellings_are_corrected_as_whole_words() -> None:
    from pipeline.context import correct, spellings

    ctx = "## People\n- **X**: y\n\n## Name spellings\nIntro line.\n- Lindgen → Lindgren\n- Grahame -> Graham\n"
    fixes = spellings(ctx)
    assert fixes == {"Lindgen": "Lindgren", "Grahame": "Graham"}
    assert correct("Nina Lindgen and Grahame, not Grahamesque", fixes) == (
        "Nina Lindgren and Graham, not Grahamesque"
    )
