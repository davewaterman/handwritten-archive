from __future__ import annotations

from pipeline.score import Score, score, score_dirs, words

FM = "---\nid: B1-S1-P1\n---\n"


def test_words_reads_markup():
    ws = words(FM + "The [village?] ~~ahead~~ is [illegible]\n[margin: smiled.]")
    assert [(w.text, w.uncertain, w.struck) for w in ws] == [
        ("the", False, False),
        ("village", True, False),
        ("ahead", False, True),
        ("is", False, False),
        ("", True, False),
        ("smiled", False, False),
    ]


def test_perfect_page():
    assert score("the old man sat", "The old man, sat.") == Score(words=4)


def test_marked_wrong_word_is_caught():
    s = score("the old man sat", "the [cold?] man sat")
    assert (s.wrong, s.unmarked) == (1, 0)


def test_unmarked_wrong_word_is_never_caught():
    s = score("the old man sat", "the cold man sat")
    assert (s.wrong, s.unmarked) == (1, 1)


def test_dropped_and_added_words_count_as_wrong_and_unmarked():
    assert score("the old man sat", "the man sat").unmarked == 1
    assert score("the old man sat", "the old old man sat").unmarked == 1


def test_illegible_covers_a_missing_word():
    s = score("the old man sat", "the [illegible] man sat")
    assert (s.wrong, s.unmarked) == (1, 0)


def test_overmarked_counts_correct_guesses():
    assert score("the old man sat", "the [old?] man sat").overmarked == 1


def test_strikes():
    s = score("the ~~same~~ the same", "~~the same~~ the same")
    assert (s.false_strikes, s.missed_strikes, s.wrong) == (1, 0, 0)
    s = score("the ~~same~~ the same", "the same the same")
    assert (s.false_strikes, s.missed_strikes) == (0, 1)


def test_unpaired_strike_ends_with_its_line():
    ws = words("dreams ~~\nseveral ~~times~~ a night")
    assert [w.struck for w in ws] == [False, False, True, False, False]


def test_score_dirs_pairs_pages(tmp_path):
    (tmp_path / "ref/B1").mkdir(parents=True)
    (tmp_path / "cand/B1").mkdir(parents=True)
    (tmp_path / "ref/B1/B1-S1-P1.md").write_text(FM + "the old man")
    (tmp_path / "ref/B1/B1-S2-P1.md").write_text(FM + "not transcribed")
    (tmp_path / "cand/B1/B1-S1-P1.md").write_text(FM + "the cold man")
    [page] = score_dirs(tmp_path / "ref", tmp_path / "cand")
    assert page.page == "B1-S1-P1"
    assert page.score.unmarked == 1


def test_page_costs_keeps_latest_run(tmp_path):
    from pipeline.score import page_costs

    usage = tmp_path / "usage.tsv"
    usage.write_text(
        "time\tpage\tstep\tmodel\tin\tout\tcr\tcw\tcost_usd\n"
        "2026-12-05T10:00:00\tB1-S1-P1\ttranscription\tm\t0\t0\t0\t0\t0.50\n"
        "2026-12-05T11:00:00\tB1-S1-P1\torientation\tm\t0\t0\t0\t0\t0.01\n"
        "2026-12-05T11:00:00\tB1-S1-P1\ttranscription\tm\t0\t0\t0\t0\t0.02\n"
        "2026-12-05T11:00:00\tB1-S1\tscreen\th\t0\t0\t0\t0\t0.001\n"
        "2026-12-05T11:00:00\tB1-S2-P1\ttranscription\tother\t0\t0\t0\t0\t0.09\n"
    )
    assert page_costs(usage, "m") == {"B1-S1-P1": 0.03}
