"""The homepage's content: the overview, the facts line, and the bundles with their years."""

from __future__ import annotations

import json
import re
from functools import partial
from urllib.parse import quote

from pipeline.ids import bundle_name
from pipeline.person import Person

# "2006, 2024–2025 · Job search, choir, …": the years before the dot, ranges expanded.
YEAR_RE = re.compile(r"\b((?:19|20)\d\d)(?:\s*[–-]\s*((?:19|20)\d\d))?\b")
UNDATED = "Undated"


def ask_link(question: str) -> str:
    return "/ask?q=" + quote(question)


def family_question(name: str, person: Person) -> str:
    return f"What did {person.name} write about {name}?"


def shape_bundle(row) -> dict:
    title = row["title"] or ""
    when, dot, topics = title.partition(" · ")
    if not dot:
        when, topics = "", title
    years = sorted({y for m in YEAR_RE.finditer(when)
                    for y in range(int(m[1]), int(m[2] or m[1]) + 1)})
    return {"id": row["id"], "name": bundle_name(row["id"]),
            "when": when.strip() if years else UNDATED, "topics": topics.strip(),
            "count": row["count"], "years": years}


def year_strip(bundles: list[dict]) -> list[dict]:
    """One column per year from the first to the last: about how many pages, and its height.

    A bundle's pages are shared evenly across its years, so this is a rough guide.
    """
    per_year: dict[int, float] = {}
    for b in bundles:
        for y in b["years"]:
            per_year[y] = per_year.get(y, 0) + b["count"] / len(b["years"])
    if not per_year:
        return []
    most = max(per_year.values())
    return [{"year": y, "pages": round(per_year.get(y, 0)), "height": per_year.get(y, 0) / most}
            for y in range(min(per_year), max(per_year) + 1)]


def context(rows, overview: str | None, person: Person) -> dict:
    bundles = [shape_bundle(r) for r in rows]
    years = sorted({y for b in bundles for y in b["years"]})
    copy = json.loads(overview) if overview else {}
    known = {b["id"] for b in bundles}
    topics = [{**t, "bundles": [b for b in t.get("bundles", []) if b in known]}
              for t in copy.get("topics", [])]
    return {
        "intro": copy.get("intro", []), "topics": topics,
        "family": copy.get("family") or {"text": "", "names": []},
        "bundles": bundles, "pages": sum(b["count"] for b in bundles),
        "first": years[0] if years else None, "last": years[-1] if years else None,
        "strip": year_strip(bundles), "undated": any(not b["years"] for b in bundles),
        "ask_link": ask_link, "family_question": partial(family_question, person=person),
    }
