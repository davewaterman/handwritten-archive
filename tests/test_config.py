"""One setting says where the archive's data is, so the code can live apart from it."""

from __future__ import annotations

from pathlib import Path

import pytest

from pipeline import publish as pub
from pipeline.config import REPO_ROOT, Paths


def test_data_is_beside_the_code_unless_the_setting_says_otherwise(monkeypatch, tmp_path):
    monkeypatch.delenv("ARCHIVE_DATA", raising=False)
    assert Paths.from_env().data == REPO_ROOT / "data"
    monkeypatch.setenv("ARCHIVE_DATA", str(tmp_path))
    paths = Paths.from_env()
    for place in (paths.transcriptions, paths.bundles_file, paths.context_file, paths.overview_file,
                  paths.usage_file, paths.references, paths.publish_file):
        assert place.parent == tmp_path.resolve()


def test_publishing_goes_to_the_project_named_in_the_data_folder(monkeypatch, tmp_path):
    (tmp_path / "publish.yaml").write_text("project: my-project\nvolume: my-volume\n")
    monkeypatch.setenv("ARCHIVE_DATA", str(tmp_path))
    ran: list[list[str]] = []

    class Done:
        returncode, stdout, stderr = 0, '{"files": []}', ""

    monkeypatch.setattr(pub.subprocess, "run", lambda cmd, **kw: ran.append(cmd) or Done())
    assert pub.volume("list", "/") == {"files": []}
    assert ran[0][ran[0].index("--project") + 1] == "my-project"
    assert ran[0][ran[0].index("--volume") + 1] == "my-volume"


@pytest.mark.parametrize("text", [None, "", "project: only\n", "just words\n"])
def test_publishing_without_a_target_says_what_is_missing(tmp_path: Path, text):
    path = tmp_path / "publish.yaml"
    if text is not None:
        path.write_text(text)
    with pytest.raises(pub.PublishError, match="project"):
        pub.target(path)
