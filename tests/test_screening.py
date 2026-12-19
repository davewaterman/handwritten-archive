import pytest

from pipeline.screening import SideFacts, decide


def side(handwriting="none", printed=False, blank=False) -> SideFacts:
    return SideFacts(rotation=0, blank=blank, handwriting=handwriting, printed=printed,
                     description="x")


AD = side(printed=True)
WRITING = side(handwriting="writing")
NOTE = side(handwriting="note")
BLANK = side(blank=True)
ANNOTATED_PRINT = side(handwriting="note", printed=True)
BILL = SideFacts(0, False, "none", True, "dental bill", routine=True)
NOTED_BILL = SideFacts(0, False, "note", True, "dental bill dated in his hand", routine=True)
LETTER_ON_BILL = SideFacts(0, False, "writing", True, "letter written on a bill", routine=True)


@pytest.mark.parametrize(
    "this,other,expected",
    [
        # Printed matter is incidental only when he wrote on the other side.
        (AD, WRITING, "incidental"),
        (AD, BLANK, "transcribe"),
        (AD, None, "transcribe"),
        (AD, AD, "transcribe"),
        (AD, NOTE, "transcribe"),
        (AD, ANNOTATED_PRINT, "transcribe"),
        # Anything with his handwriting is transcribed, whatever is on the back.
        (WRITING, AD, "transcribe"),
        (NOTE, AD, "transcribe"),
        (ANNOTATED_PRINT, WRITING, "transcribe"),
        (WRITING, WRITING, "transcribe"),
        # Routine paperwork is incidental whatever is on the back, even with a note on it.
        (BILL, None, "incidental"),
        (BILL, AD, "incidental"),
        (NOTED_BILL, BLANK, "incidental"),
        # ...but real writing on it makes it his page.
        (LETTER_ON_BILL, None, "transcribe"),
        # Blank sides are never transcribed.
        (BLANK, WRITING, "blank"),
        (BLANK, None, "blank"),
        # A blank-but-flagged-handwriting side still counts as blank.
        (side(handwriting="writing", blank=True), AD, "blank"),
    ],
)
def test_decide(this, other, expected) -> None:
    assert decide(this, other) == expected


def test_printed_side_is_incidental_only_against_real_writing_not_blank_writing() -> None:
    blank_flagged = side(handwriting="writing", blank=True)
    assert decide(AD, blank_flagged) == "transcribe"
