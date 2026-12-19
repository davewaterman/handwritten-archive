from pathlib import Path

from pipeline.names import names_in, tally

CONTEXT = """# Context

## People
- **Tom Ashby**: his first son. (checked)
- **Ruthie / Ruth**: relationship unclear.
- **Kit**: a server.
- Names in his lists: Dot Finch (Farrow), C. / Casper, Mabel and Otto.

## Places
- **Lakeside**: not a person.
"""


def page(root: Path, pid: str, text: str, incidental: bool = False) -> None:
    bundle = pid.split("-")[0]
    (root / bundle).mkdir(parents=True, exist_ok=True)
    (root / bundle / f"{pid}.md").write_text(
        f"---\nid: {pid}\nincidental: {str(incidental).lower()}\n---\n{text}\n"
    )


def test_names_come_from_the_people_section_only() -> None:
    got = [(n.name, n.listed_only, n.checked) for n in names_in(CONTEXT)]
    assert got == [
        ("Tom Ashby", False, True),
        ("Ruthie", False, False),
        ("Ruth", False, False),
        ("Kit", False, False),
        ("Dot Finch", True, False),
        ("Casper", True, False),
        ("Mabel", True, False),
        ("Otto", True, False),
    ]


def test_tally_flags_names_the_pages_barely_support(tmp_path: Path) -> None:
    page(tmp_path, "X1-S1-P1", "Kit came by. Dot Finch, 555-1234.")
    page(tmp_path, "X1-S2-P1", "Saw Kit and [Ruthie?] today.")
    page(tmp_path, "X1-S3-P1", "Casper's ad", incidental=True)
    flags = {t.name.name: t.flag for t in tally(names_in(CONTEXT), tmp_path)}
    assert flags["Tom Ashby"] is None  # checked, though on no page
    assert flags["Kit"] is None
    assert flags["Dot Finch"] == "one page only, in a list"
    assert flags["Ruthie"] == "read uncertainly on 1 of 1 page(s)"
    assert flags["Casper"] == "not on any page as spelled"  # incidental pages don't count
