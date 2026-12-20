"""Invite links: a signed token naming one relative, good for a year, revocable per relative.

A link is the relative's name and the moment it was made, signed with INVITE_SECRET, so
nothing needs recording when one is made. Revoking a relative writes the moment of revoking
into `revoked.json` on the site's volume: every link for that name made at or before then
stops working, including the one in their browser's cookie, on their next page. Other
relatives are untouched, and a new link made afterwards works again.

From the repo, with the Railway CLI signed in (Railway supplies INVITE_SECRET):

    railway run uv run python -m web.invites "Aunt Jo" "Uncle Al"   # one link each
    railway run uv run python -m web.invites --preview "Aunt Jo"    # to the public version
    railway run uv run python -m web.invites --revoke "Aunt Jo"      # both kinds
    railway run uv run python -m web.invites --revoked               # who is revoked

SITE_URL, in `.env`, is the address the links open.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
from pathlib import Path

YEAR = 365 * 86400
REVOKED_NAME = "revoked.json"


def _sign(payload: str, secret: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_token(name: str, secret: str, issued_at: float | None = None) -> str:
    issued = round(time.time() if issued_at is None else issued_at, 3)
    body = json.dumps({"n": name, "t": issued})
    payload = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
    return f"{payload}.{_sign(payload, secret)}"


def read_token(token: str, secret: str, now: float | None = None,
               revoked: dict[str, float] | None = None) -> str | None:
    """The relative's name if the token is genuine, under a year old and not revoked."""
    payload, _, sig = token.partition(".")
    if not sig or not hmac.compare_digest(sig, _sign(payload, secret)):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        name, issued = str(data["n"]), float(data["t"])
    except (ValueError, KeyError, TypeError):
        return None
    if (time.time() if now is None else now) - issued > YEAR:
        return None
    if revoked and name in revoked and issued <= revoked[name]:
        return None
    return name


def make_preview(name: str, secret: str, issued_at: float | None = None) -> str:
    """A link to the public version. Signed with a key of its own, so that it can never be
    used as an invite, nor an invite as one of these."""
    return make_token(name, _preview_key(secret), issued_at)


def read_preview(token: str, secret: str, now: float | None = None,
                 revoked: dict[str, float] | None = None) -> str | None:
    return read_token(token, _preview_key(secret), now, revoked)


def _preview_key(secret: str) -> str:
    return _sign("preview", secret)


def parse_revoked(text: str) -> dict[str, float]:
    """`revoked.json`: each revoked relative's name and when they were revoked."""
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("revoked.json should be an object of name: time")
    return {str(name): float(at) for name, at in data.items()}


class Revoked:
    """The revocations on the volume, reread whenever the file changes."""

    def __init__(self, path: Path | None):
        self.path = path
        self._seen: tuple[float, int] | None = None
        self._names: dict[str, float] = {}

    def get(self) -> dict[str, float]:
        if self.path is None:
            return {}
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            self._seen, self._names = None, {}
            return {}
        if (stat.st_mtime, stat.st_size) != self._seen:
            # A broken file would sign everyone in again, so let the error show instead.
            self._names = parse_revoked(self.path.read_text())
            self._seen = (stat.st_mtime, stat.st_size)
        return self._names


def _live_revoked() -> dict[str, float]:
    from pipeline.publish import volume

    if not any(f["name"] == REVOKED_NAME for f in volume("list", "/")["files"]):
        return {}
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / REVOKED_NAME
        volume("download", f"/{REVOKED_NAME}", str(local))
        return parse_revoked(local.read_text())


def _upload_revoked(revoked: dict[str, float]) -> None:
    from pipeline.publish import volume

    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / REVOKED_NAME
        local.write_text(json.dumps(revoked, indent=1, sort_keys=True) + "\n")
        volume("upload", str(local), f"/{REVOKED_NAME}", "--overwrite")


def _when(at: float) -> str:
    return dt.datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    usage = ('usage: python -m web.invites "Name" ["Name" ...]\n'
             '       python -m web.invites --preview "Name" ["Name" ...]\n'
             '       python -m web.invites --revoke "Name"\n'
             '       python -m web.invites --revoked')
    if args and args[0] in ("--revoke", "--revoked"):
        from pipeline.publish import PublishError

        try:
            return _manage(args, usage)
        except PublishError as e:
            print(f"Couldn't reach the site's volume: {e}", file=sys.stderr)
            return 1
    preview = args[:1] == ["--preview"]
    if preview:
        args = args[1:]
    if not args or any(a.startswith("-") for a in args):
        print(usage, file=sys.stderr)
        return 2
    secret = os.environ.get("INVITE_SECRET")
    if not secret:
        print("Set INVITE_SECRET to the value the site uses.", file=sys.stderr)
        return 1
    site = os.environ.get("SITE_URL", "").rstrip("/")
    if not site:
        print("Set SITE_URL in .env to the site's address.", file=sys.stderr)
        return 1
    for name in args:
        print(f"{name}: {site}/preview/{make_preview(name, secret)}" if preview else
              f"{name}: {site}/i/{make_token(name, secret)}")
    return 0


def _manage(args: list[str], usage: str) -> int:
    if args == ["--revoked"]:
        revoked = _live_revoked()
        for name, at in sorted(revoked.items()):
            print(f"{name}: revoked {_when(at)}")
        if not revoked:
            print("Nobody is revoked.")
        return 0
    if len(args) == 2 and args[0] == "--revoke":
        name = args[1]
        revoked = _live_revoked()
        revoked[name] = time.time()
        _upload_revoked(revoked)
        print(f"Revoked every link for {name} made before {_when(revoked[name])}. "
              f"They are signed out on their next page. A new link for them works again.")
        return 0
    print(usage, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
