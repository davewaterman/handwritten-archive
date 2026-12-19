import pytest

from pipeline.sequence import check, parse


@pytest.mark.parametrize("raw,n", [("258", 258), ("p. 12", 12), ("3 of 5", 3), ("iv", None), (None, None), ("", None)])
def test_parse(raw, n) -> None:
    assert parse(raw) == n


def test_consecutive_numbers_are_fine() -> None:
    assert check([("X3-S1-P1", "256"), ("X3-S2-P1", "257"), ("X3-S3-P1", "258")]) == []


def test_gap_names_the_missing_pages() -> None:
    assert check([("X3-S1-P1", "256"), ("X3-S2-P1", "258")]) == [
        "X3-S1-P1 (p. 256) → X3-S2-P1 (p. 258): p. 257 missing?"
    ]
    assert check([("B1-S1-P1", "4"), ("B1-S1-P2", "8")]) == [
        "B1-S1-P1 (p. 4) → B1-S1-P2 (p. 8): pp. 5–7 missing?"
    ]


def test_repeats_and_reversals() -> None:
    assert "same page number twice" in check([("a", "5"), ("b", "5")])[0]
    assert "backwards" in check([("a", "6"), ("b", "5")])[0]


def test_unnumbered_pages_break_the_chain_without_warnings() -> None:
    assert check([("a", "5"), ("b", None), ("c", "9"), ("d", "iv")]) == []
