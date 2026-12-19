"""The bundles list, `data/bundles.yaml`: bundle ID → label text, notes, counts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from pipeline.ids import bundle_number


def load(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text()) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a mapping of bundle ID to details")
    return data


def save(path: Path, bundles: dict[str, dict[str, Any]]) -> None:
    def key(b: str) -> tuple[int, int]:
        # Samples (X) after real bundles (B), each in number order.
        return (0 if b.startswith("B") else 1, bundle_number(b))

    ordered = {b: bundles[b] for b in sorted(bundles, key=key)}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# Bundle ID → label text and notes. Written by `archive ingest`;\n"
        "# label text and notes may be edited by hand. IDs are permanent.\n"
        "# title is made by `archive title` from the transcriptions; edit it and\n"
        "# it is kept as you wrote it.\n"
        + yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True)
    )
