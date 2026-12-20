"""What the public guide has spent today, kept in a file so a restart doesn't reset it.

One row a day (UTC) holds the dollars spent across all visitors. A question first
reserves a worst-case cost, so questions answered at the same moment can't together pass
the cap, then replaces the reservation with what the model call really cost.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from contextlib import closing
import threading
from pathlib import Path

SPEND_NAME = "public-guide-spend.sqlite"
DAILY_CAP = 1.00  # dollars, across every visitor
RESERVE = 0.10  # dollars: more than one question costs (about 25k tokens in, a page out)


class Spend:
    def __init__(self, path: Path, cap: float = DAILY_CAP, reserve: float = RESERVE,
                 today=lambda: dt.datetime.now(dt.timezone.utc).date().isoformat()) -> None:
        self.path, self.cap, self.reserve_each, self._today = path, cap, reserve, today
        self._lock = threading.Lock()
        self._held = 0.0  # reservations for questions being answered now
        with closing(self._connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS spend (day TEXT PRIMARY KEY, usd REAL NOT NULL)")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA journal_mode = WAL")
        return db

    def today(self) -> float:
        with closing(self._connect()) as db:
            row = db.execute("SELECT usd FROM spend WHERE day = ?", (self._today(),)).fetchone()
        return row[0] if row else 0.0

    def reserve(self) -> bool:
        """Hold the cost of one question, unless that could take today past the cap."""
        with self._lock:
            if self.today() + self._held + self.reserve_each > self.cap:
                return False
            self._held += self.reserve_each
            return True

    def release(self) -> None:
        with self._lock:
            self._held = max(self._held - self.reserve_each, 0.0)

    def add(self, usd: float) -> None:
        """Count what a model call cost, whoever asked."""
        with self._lock, closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO spend (day, usd) VALUES (?, ?) "
                "ON CONFLICT(day) DO UPDATE SET usd = usd + excluded.usd",
                (self._today(), usd),
            )
