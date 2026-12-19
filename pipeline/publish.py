"""`archive site --publish`: bring the site's Railway volume up to date with the build.

Only what changed is sent. Web copies and the homepage photo go first and the index
last, so the site never lists a page whose image hasn't arrived; then web copies no
longer wanted (a page newly withheld) are removed. Needs the Railway CLI signed in,
and this Mac's SSH key registered with it. `publish.yaml` in the data folder names the
Railway project and volume.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml
from dotenv import find_dotenv, load_dotenv

from pipeline.config import Paths
from pipeline.site import DB_NAME

PHOTO = "photo.webp"  # the homepage photo, in the site folder and at the volume's root

PAGE_RE = re.compile(r"^B[1-9]\d*-S[1-9]\d*-P[12]\.jpg$")


class PublishError(Exception):
    pass


def target(path: Path) -> tuple[str, str]:
    """The Railway project and volume IDs, from the data folder's `publish.yaml`."""
    try:
        found = yaml.safe_load(path.read_text()) or {}
        return str(found["project"]), str(found["volume"])
    except FileNotFoundError:
        raise PublishError(f"{path} isn't there. It names the Railway `project` and `volume`.") from None
    except (KeyError, TypeError, yaml.YAMLError):
        raise PublishError(f"{path} needs a `project` and a `volume`") from None


def volume(*args: str) -> dict:
    load_dotenv(find_dotenv(usecwd=True))  # ARCHIVE_DATA, when run from web.invites
    project, name = target(Paths.from_env().publish_file)
    cmd = ["railway", "volume", "--project", project, "--environment", "production",
           "files", "--volume", name, *args, "--json"]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise PublishError("the Railway CLI isn't installed") from None
    start = done.stdout.find("{")
    if done.returncode or start < 0:
        raise PublishError(f"railway: {(done.stderr or done.stdout).strip()}")
    return json.loads(done.stdout[start:])


def live_images() -> dict[str, dict]:
    if not any(f["name"] == "images" for f in volume("list", "/")["files"]):
        return {}
    return {f["name"]: f for f in volume("list", "/images")["files"] if PAGE_RE.match(f["name"])}


def changed(local: Path, live: dict | None) -> bool:
    if live is None or live["size"] != local.stat().st_size:
        return True
    uploaded = dt.datetime.fromisoformat(live["modifiedAt"]).timestamp()
    return local.stat().st_mtime > uploaded


def publish(site: Path) -> tuple[int, int]:
    """Upload what changed and remove what's gone; how many of each."""
    wanted = {f.name: f for f in (site / "images").iterdir() if PAGE_RE.match(f.name)}
    live = live_images()
    send = [f for name, f in wanted.items() if changed(f, live.get(name))]
    with tempfile.TemporaryDirectory() as tmp:
        # The CLI copies a folder in under its own name, so this lands in /images.
        folder = Path(tmp) / "images"
        folder.mkdir()
        for f in send:
            shutil.copy2(f, folder / f.name)
        if send:
            volume("upload", str(folder), "/", "--overwrite")
    photo = site / PHOTO
    if photo.exists():
        live_root = {f["name"]: f for f in volume("list", "/")["files"]}
        if changed(photo, live_root.get(PHOTO)):
            volume("upload", str(photo), f"/{PHOTO}", "--overwrite")
            send.append(photo)
    missing = sorted(set(wanted) - set(live_images()))
    if missing:
        raise PublishError(f"{len(missing)} web copies didn't arrive, so the index wasn't "
                           f"updated. Run it again. First missing: {missing[0]}")
    volume("upload", str(site / DB_NAME), f"/{DB_NAME}", "--overwrite")
    gone = sorted(set(live) - set(wanted))
    for name in gone:
        volume("delete", f"/images/{name}", "--yes")
    return len(send) + 1, len(gone)
