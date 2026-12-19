"""Whose writings the archive holds: `person.yaml` in the data folder.

    name: Walter              # as the site calls him: "What did Walter write about…"
    surname: Ashby
    full_name: Walter Ashby   # under the homepage photo; default: name and surname
    years: 1931–2009
    photo_alt: Walter at the workbench   # describes the photo, if there is one

The build copies it into the site's index, so the site needs no other file.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml


class PersonError(Exception):
    pass


@dataclass(frozen=True)
class Person:
    name: str
    surname: str
    full_name: str
    years: str
    photo_alt: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> Person:
        return cls(**json.loads(text))


# What the site says before it has an index to read the name from.
NOBODY = Person("Family", "", "", "")


def load(path: Path) -> Person:
    if not path.exists():
        raise PersonError(f"{path} isn't there. Create it to say whose writings these are, "
                          "with name, surname and years (see docs/MANUAL.md).")
    found = yaml.safe_load(path.read_text())
    if not isinstance(found, dict):
        found = {}
    missing = [k for k in ("name", "surname", "years") if not found.get(k)]
    if missing:
        raise PersonError(f"{path} needs {', '.join(missing)}")
    name, surname = str(found["name"]), str(found["surname"])
    return Person(name, surname, str(found.get("full_name") or f"{name} {surname}"),
                  str(found["years"]), str(found.get("photo_alt") or ""))
