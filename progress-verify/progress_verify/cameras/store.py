"""What happened, kept in one small database file on this computer."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

WHEN = "%Y-%m-%d %H:%M:%S"
MINUTE = "%Y-%m-%d %H:%M"


class Store:
    def __init__(self, path: Path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        with self.lock, self.db:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, time TEXT, camera TEXT, rule TEXT,"
                            " kind TEXT, message TEXT, picture TEXT, boxes TEXT DEFAULT '', feedback TEXT DEFAULT '', sent TEXT DEFAULT '')")
            self.db.execute("CREATE INDEX IF NOT EXISTS events_time ON events (time)")
            self.db.execute("CREATE TABLE IF NOT EXISTS watched (camera TEXT, hour TEXT, seconds REAL, blind REAL,"
                            " PRIMARY KEY (camera, hour))")
            self.db.execute("CREATE TABLE IF NOT EXISTS movement (camera TEXT, rule TEXT, minute TEXT, value REAL,"
                            " PRIMARY KEY (camera, rule, minute))")

    def add(self, when: datetime, camera: str, rule: str, kind: str, message: str, picture: str = "", boxes: list = ()) -> int:
        """`boxes` are the sightings behind it, as [left, top, right, bottom, kind]."""
        with self.lock, self.db:
            return self.db.execute("INSERT INTO events (time, camera, rule, kind, message, picture, boxes) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                   (f"{when:{WHEN}}", camera, rule, kind, message, picture,
                                    json.dumps(list(boxes)) if boxes else "")).lastrowid

    def get(self, event: int) -> sqlite3.Row | None:
        with self.lock:
            return self.db.execute("SELECT * FROM events WHERE id = ?", (event,)).fetchone()

    def mark(self, event: int, column: str, value: str) -> None:
        assert column in ("feedback", "sent")
        with self.lock, self.db:
            self.db.execute(f"UPDATE events SET {column} = ? WHERE id = ?", (value, event))

    def events(self, camera: str = "", day: str = "", kinds: tuple = (), limit: int = 100) -> list[sqlite3.Row]:
        where, values = ["1"], []
        if camera:
            where.append("camera = ?")
            values.append(camera)
        if day:
            where.append("substr(time, 1, 10) = ?")
            values.append(day)
        if kinds:
            where.append(f"kind IN ({', '.join('?' * len(kinds))})")
            values += kinds
        with self.lock:
            return self.db.execute(f"SELECT * FROM events WHERE {' AND '.join(where)} ORDER BY time DESC, id DESC LIMIT ?",
                                   (*values, limit)).fetchall()

    def last(self, camera: str, rule: str, kind: str) -> datetime | None:
        with self.lock:
            row = self.db.execute("SELECT MAX(time) FROM events WHERE camera = ? AND rule = ? AND kind = ?",
                                  (camera, rule, kind)).fetchone()
        return datetime.strptime(row[0], WHEN) if row and row[0] else None

    def count(self, camera: str, when: datetime, seconds: float, blind: bool) -> None:
        """Add watching time. Blind time is when there was no picture that could be judged."""
        with self.lock, self.db:
            self.db.execute("INSERT INTO watched VALUES (?, ?, ?, ?) ON CONFLICT (camera, hour) DO UPDATE SET"
                            " seconds = seconds + excluded.seconds, blind = blind + excluded.blind",
                            (camera, f"{when:%Y-%m-%d %H}", 0 if blind else seconds, seconds if blind else 0))

    def watched(self, day: str) -> dict[str, tuple[float, float]]:
        """camera -> (hours watched, hours blind)."""
        with self.lock:
            rows = self.db.execute("SELECT camera, SUM(seconds), SUM(blind) FROM watched WHERE substr(hour, 1, 10) = ?"
                                   " GROUP BY camera", (day,)).fetchall()
        return {row[0]: (row[1] / 3600, row[2] / 3600) for row in rows}

    def notebook(self, camera: str, rule: str) -> "Notebook":
        return Notebook(self, camera, rule)

    def forget_movement(self, camera: str = "", before: datetime | None = None) -> None:
        """Of one camera, when it is removed or looks elsewhere; or of all, from long ago."""
        with self.lock, self.db:
            if camera:
                self.db.execute("DELETE FROM movement WHERE camera = ?", (camera,))
            if before:
                self.db.execute("DELETE FROM movement WHERE minute < ?", (f"{before:{MINUTE}}",))

    def purge(self, before: datetime) -> list[tuple[str, str]]:
        """Forget what is older; returns (camera, picture) of the pictures to delete."""
        limit = f"{before:{WHEN}}"
        with self.lock, self.db:
            old = self.db.execute("SELECT camera, picture FROM events WHERE time < ? AND picture != ''", (limit,)).fetchall()
            self.db.execute("DELETE FROM events WHERE time < ?", (limit,))
            self.db.execute("DELETE FROM watched WHERE hour < ?", (limit[:13],))
        return [(row[0], row[1]) for row in old]

    def close(self) -> None:
        with self.lock:
            self.db.close()


class Notebook:
    """What one rule saw move, minute by minute, kept so that a restart forgets nothing."""

    def __init__(self, store: Store, camera: str, rule: str):
        self.store, self.camera, self.rule = store, camera, rule

    def add(self, minute: datetime, value: float) -> None:
        with self.store.lock, self.store.db:
            self.store.db.execute("INSERT OR REPLACE INTO movement VALUES (?, ?, ?, ?)",
                                  (self.camera, self.rule, f"{minute:{MINUTE}}", value))

    def between(self, first: datetime, last: datetime) -> list[tuple[datetime, float]]:
        with self.store.lock:
            rows = self.store.db.execute("SELECT minute, value FROM movement WHERE camera = ? AND rule = ? AND minute >= ? AND minute <= ?"
                                         " ORDER BY minute", (self.camera, self.rule, f"{first:{MINUTE}}", f"{last:{MINUTE}}")).fetchall()
        return [(datetime.strptime(row[0], MINUTE), row[1]) for row in rows]
