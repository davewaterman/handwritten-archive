"""Where things live (docs/how-it-works.md, "Data layout").

The code holds nothing private. Two folders hold an archive, each set in `.env`:
`ARCHIVE_DATA` (default `data/` beside the code) has the transcriptions and everything
else written about it, and `ARCHIVE_FILES` (default `files/`) the scans and the built site.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Paths:
    files_root: Path
    data: Path
    # Where transcriptions go instead of <data>/transcriptions (trial runs).
    transcriptions_dir: Path | None = None

    @property
    def inbox(self) -> Path:
        return self.files_root / "inbox"

    @property
    def scans(self) -> Path:
        return self.files_root / "scans"

    @property
    def site(self) -> Path:
        """The built site data: the index and web copies, as uploaded to Railway."""
        return self.files_root / "site"

    @property
    def public_site(self) -> Path:
        """The public version's own index and web copies, in a folder of the site's data."""
        return self.site / "public"

    @property
    def bundles_file(self) -> Path:
        return self.data / "bundles.yaml"

    @property
    def person_file(self) -> Path:
        return self.data / "person.yaml"

    @property
    def context_file(self) -> Path:
        return self.data / "context.md"

    @property
    def overview_file(self) -> Path:
        return self.data / "overview.md"

    @property
    def context_suggested_file(self) -> Path:
        return self.data / "context.suggested.md"

    @property
    def references(self) -> Path:
        return self.data / "references"

    @property
    def initials_file(self) -> Path:
        """The private people named, whose names are replaced in the public version."""
        return self.data / "initials.yaml"

    @property
    def names_found(self) -> Path:
        return self.data / "names-found"

    @property
    def redacted(self) -> Path:
        """Every page's public text, rebuilt by `archive redact`."""
        return self.files_root / "redacted"

    @property
    def publish_file(self) -> Path:
        """Which Railway project and volume the site is published to."""
        return self.data / "publish.yaml"

    @property
    def usage_file(self) -> Path:
        return self.data / "usage.tsv"

    @property
    def rules_file(self) -> Path:
        """What may be shown to the public, in the curator's words."""
        return self.data / "public-rules.md"

    @property
    def decisions_file(self) -> Path:
        """The curator's own verdicts on single pages."""
        return self.data / "public-decisions.yaml"

    @property
    def vetting(self) -> Path:
        return self.data / "vetting"

    @property
    def transcriptions(self) -> Path:
        return self.transcriptions_dir or self.data / "transcriptions"

    @classmethod
    def from_env(cls) -> Paths:
        files, data = os.environ.get("ARCHIVE_FILES"), os.environ.get("ARCHIVE_DATA")
        return cls(
            files_root=Path(files).expanduser() if files else REPO_ROOT / "files",
            data=Path(data).expanduser().resolve() if data else REPO_ROOT / "data",
        )
