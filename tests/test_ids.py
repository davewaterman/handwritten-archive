import pytest

from pipeline.ids import PageId, is_bundle_id


def test_round_trip() -> None:
    pid = PageId.parse("B3-S17-P2")
    assert (pid.bundle, pid.sheet, pid.page) == ("B3", 17, 2)
    assert str(pid) == "B3-S17-P2"


@pytest.mark.parametrize("bad", ["B03-S1-P1", "B3-S01-P1", "B3-S1-P3", "B0-S1-P1", "C3-S1-P1"])
def test_rejects_padded_or_malformed(bad: str) -> None:
    assert PageId.try_parse(bad) is None


def test_sorts_by_sheet_number_not_text() -> None:
    ids = [PageId.parse(s) for s in ["X1-S10-P1", "X1-S2-P1", "X1-S1-P2", "X1-S1-P1"]]
    assert [str(p) for p in sorted(ids)] == ["X1-S1-P1", "X1-S1-P2", "X1-S2-P1", "X1-S10-P1"]


def test_bundle_ids() -> None:
    assert is_bundle_id("B12") and is_bundle_id("X1")
    assert not is_bundle_id("B0") and not is_bundle_id("B01") and not is_bundle_id("inbox")


def test_codes_read_as_plain_words():
    from pipeline.ids import bundle_name, page_name

    assert bundle_name("B3") == "Bundle 3"
    assert bundle_name("X2") == "Sample bundle 2"
    assert page_name("B3-S17-P2") == "Bundle 3, sheet 17, back"
    assert page_name("B3-S17-P1") == "Bundle 3, sheet 17, front"
    assert page_name("B12-S4-P1", with_bundle=False) == "Sheet 4, front"
    assert bundle_name("nonsense") == "nonsense" and page_name("B3-S0-P1") == "B3-S0-P1"
