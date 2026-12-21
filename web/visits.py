"""Who uses the site: a count of what each relative does each day, and what they search and ask.

Kept in `visits.sqlite` on the site's volume, for good: nothing is ever removed. Each request from someone with an invite link
counts under their name, including while they look at the public version. Everyone else
counts together as "(public)", and the words of their searches and questions are never kept.

From the repo, with the Railway CLI signed in:

    railway run uv run python -m web.visits                   # each relative, all time
    railway run uv run python -m web.visits --days 7          # only the last 7 days
    railway run uv run python -m web.visits --asked           # their searches and questions
    railway run uv run python -m web.visits --asked "Aunt Jo" # one relative's
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

VISITS_NAME = "visits.sqlite"
PUBLIC = "(public)"  # everyone in the public version without an invite
KINDS = ("sign_in", "home", "bundle", "page", "search", "question")
MAX_TEXT = 500


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class Visits:
    """Counts and words, written as they happen. A failed write never stops a page."""

    def __init__(self, path: Path, now=_now) -> None:
        self.path, self._now = path, now
        # The default journal, not WAL, so the file alone is whole when downloaded.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS visits (day TEXT NOT NULL, who TEXT NOT NULL, "
                       "kind TEXT NOT NULL, count INTEGER NOT NULL, PRIMARY KEY (day, who, kind))")
            db.execute("CREATE TABLE IF NOT EXISTS asked (at TEXT NOT NULL, who TEXT NOT NULL, "
                       "kind TEXT NOT NULL, text TEXT NOT NULL)")

    def note(self, who: str, kind: str, text: str | None = None) -> None:
        """Count one `kind` for `who` today, and keep `text` unless `who` is the public."""
        now = self._now()
        try:
            with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
                db.execute(
                    "INSERT INTO visits (day, who, kind, count) VALUES (?, ?, ?, 1) "
                    "ON CONFLICT(day, who, kind) DO UPDATE SET count = count + 1",
                    (now.date().isoformat(), who, kind),
                )
                if text and who != PUBLIC:
                    db.execute("INSERT INTO asked (at, who, kind, text) VALUES (?, ?, ?, ?)",
                               (now.isoformat(timespec="seconds"), who, kind, text[:MAX_TEXT]))
        except sqlite3.Error as e:
            print(f"Couldn't count a visit: {e}", file=sys.stderr, flush=True)


def summary(db: sqlite3.Connection, since: str) -> list[dict]:
    """Each person since a day: days active, last seen, and a total of each kind."""
    people: dict[str, dict] = {}
    for day, who, kind, count in db.execute(
        "SELECT day, who, kind, count FROM visits WHERE day >= ? ORDER BY day", (since,)
    ):
        p = people.setdefault(who, {"who": who, "days": set(), "last": day, **dict.fromkeys(KINDS, 0)})
        p["days"].add(day)
        p["last"] = max(p["last"], day)
        p[kind] = p.get(kind, 0) + count
    rows = [{**p, "days": len(p["days"])} for p in people.values()]
    # The most recently seen relative first, and the public last.
    return sorted(rows, key=lambda p: (p["who"] != PUBLIC, p["last"]), reverse=True)


def asked(db: sqlite3.Connection, since: str, who: str | None = None) -> list[tuple]:
    """Searches and questions since a day, newest first."""
    query = "SELECT at, who, kind, text FROM asked WHERE at >= ?"
    values: list = [since]
    if who:
        query += " AND who = ?"
        values.append(who)
    return db.execute(query + " ORDER BY at DESC", values).fetchall()


COLUMNS = (("sign-ins", "sign_in"), ("homepage", "home"), ("bundles", "bundle"),
           ("pages", "page"), ("searches", "search"), ("questions", "question"))


def report(db: sqlite3.Connection, days: int | None, today: dt.date, show_asked: bool,
           who: str | None) -> str:
    """All time, or only the last `days` days."""
    since = "" if days is None else (today - dt.timedelta(days=days - 1)).isoformat()
    span = "ever" if days is None else f"in the last {days} days"
    if show_asked:
        rows = asked(db, since, who)
        if not rows:
            return f"No searches or questions {span}."
        return "\n".join(f"{at[:16].replace('T', ' ')}  {name}  {kind}: {text}"
                         for at, name, kind, text in rows)
    rows = summary(db, since)
    if not rows:
        return f"Nobody has visited {span}."
    heading = "All time" if days is None else f"The last {days} days"
    lines = [f"{heading} (UTC):",
             f"{'':20} {'last seen':>10} {'days':>5} " + " ".join(f"{h:>{len(h)}}" for h, _ in COLUMNS)]
    for p in rows:
        lines.append(f"{p['who'][:20]:20} {p['last']:>10} {p['days']:>5} "
                     + " ".join(f"{p[k]:>{len(h)}}" for h, k in COLUMNS))
    return "\n".join(lines)


def _download(local: Path) -> bool:
    from pipeline.publish import volume

    if not any(f["name"] == VISITS_NAME for f in volume("list", "/")["files"]):
        return False
    volume("download", f"/{VISITS_NAME}", str(local))
    return True


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    usage = ("usage: python -m web.visits [--days N]\n"
             '       python -m web.visits --asked ["Name"] [--days N]')
    days, show_asked, who = None, False, None
    try:
        if "--days" in args:
            i = args.index("--days")
            days = int(args[i + 1])
            del args[i:i + 2]
            if days < 1:
                raise ValueError
        if args[:1] == ["--asked"]:
            show_asked, args = True, args[1:]
            if len(args) == 1 and not args[0].startswith("-"):
                who, args = args[0], []
        if args:
            raise ValueError
    except (ValueError, IndexError):
        print(usage, file=sys.stderr)
        return 2

    from pipeline.publish import PublishError

    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / VISITS_NAME
        try:
            if not _download(local):
                print("Nothing counted yet: the site hasn't written visits.sqlite.")
                return 0
        except PublishError as e:
            print(f"Couldn't reach the site's volume: {e}", file=sys.stderr)
            return 1
        with closing(sqlite3.connect(local)) as db:
            print(report(db, days, _now().date(), show_asked, who))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
