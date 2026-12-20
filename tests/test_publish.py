"""Publishing sends only what changed, the index after the images, and removes withheld pages."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from pipeline import publish as pub


class FakeVolume:
    def __init__(self, images: dict[str, int], drop: bool = False):
        self.images, self.drop, self.calls, self.root = images, drop, [], {}

    def __call__(self, *args):
        self.calls.append(args)
        if args[0] == "list":
            names = {"images": 1, **self.root} if args[1] == "/" else self.images
            return {"files": [{"name": n, "size": s, "modifiedAt": "2030-01-01T00:00:00Z"}
                              for n, s in names.items()]}
        if args[0] == "upload" and args[2] == "/" and not self.drop:
            self.images |= {f.name: f.stat().st_size for f in Path(args[1]).iterdir()}
        return {}


@pytest.fixture
def site(tmp_path):
    (tmp_path / "images").mkdir()
    for n in ("B1-S1-P1", "B1-S1-P2"):
        (tmp_path / "images" / f"{n}.jpg").write_bytes(b"12345")
    (tmp_path / "site.sqlite").write_bytes(b"db")
    return tmp_path


def test_sends_changes_then_the_index_then_removes_withheld(site, monkeypatch):
    v = FakeVolume({"B1-S1-P1.jpg": 5, "B1-S9-P1.jpg": 5, "lost+found": 1})
    monkeypatch.setattr(pub, "volume", v)
    assert pub.publish(site) == (2, 1)
    acts = [(c[0], Path(c[2] if c[0] == "upload" else c[1]).name)
            for c in v.calls if c[0] != "list"]
    assert acts == [("upload", ""), ("upload", "site.sqlite"), ("delete", "B1-S9-P1.jpg")]
    assert set(v.images) >= {"B1-S1-P1.jpg", "B1-S1-P2.jpg"}


def test_index_is_not_sent_if_images_did_not_arrive(site, monkeypatch):
    v = FakeVolume({}, drop=True)
    monkeypatch.setattr(pub, "volume", v)
    with pytest.raises(pub.PublishError):
        pub.publish(site)
    assert not any("site.sqlite" in str(c) for c in v.calls)


def test_a_remade_image_of_the_same_size_is_resent(site):
    f = site / "images" / "B1-S1-P1.jpg"
    live = {"size": 5, "modifiedAt": "2020-01-01T00:00:00Z"}
    assert pub.changed(f, live)
    os.utime(f, (0, 0))
    assert not pub.changed(f, live)


def test_the_photo_is_sent_before_the_index_only_when_it_changed(site, monkeypatch):
    (site / "photo.webp").write_bytes(b"photo")
    v = FakeVolume({"B1-S1-P1.jpg": 5, "B1-S1-P2.jpg": 5})
    monkeypatch.setattr(pub, "volume", v)
    pub.publish(site)
    sent = [Path(c[2]).name for c in v.calls if c[0] == "upload"]
    assert sent == ["photo.webp", "site.sqlite"]

    os.utime(site / "photo.webp", (0, 0))
    v.calls.clear()
    v.root = {"photo.webp": 5}
    pub.publish(site)
    assert [Path(c[2]).name for c in v.calls if c[0] == "upload"] == ["site.sqlite"]


def test_the_public_version_goes_in_its_own_folder(site, monkeypatch):
    live: set[str] = {"images/B1-S1-P1.jpg", "site.sqlite"}  # the family's, which must not change
    family = set(live)

    def volume(*args):
        if args[0] == "list":
            under = args[1].strip("/")
            names = {p[len(under):].strip("/").split("/")[0] for p in live
                     if not under or p.startswith(under + "/")}
            return {"files": [{"name": n, "size": 5, "modifiedAt": "2030-01-01T00:00:00Z"} for n in names]}
        if args[0] == "upload":
            local, remote = Path(args[1]), args[2].strip("/")
            if local.is_dir():
                live.update("/".join(filter(None, [remote, local.name, str(f.relative_to(local))]))
                            for f in local.rglob("*") if f.is_file())
            else:
                live.add(remote)
        if args[0] == "delete":
            live.remove(args[1].strip("/"))
        return {}

    monkeypatch.setattr(pub, "volume", volume)
    assert pub.publish(site, "/public") == (3, 0)
    sent = {"public/images/B1-S1-P1.jpg", "public/images/B1-S1-P2.jpg", "public/site.sqlite"}
    assert live == family | sent

    (site / "images" / "B1-S1-P1.jpg").unlink()  # held back since
    (site / "images" / "B1-S5-P1.jpg").write_bytes(b"12345")
    assert pub.publish(site, "/public") == (2, 1)
    assert live == family | sent - {"public/images/B1-S1-P1.jpg"} | {"public/images/B1-S5-P1.jpg"}
