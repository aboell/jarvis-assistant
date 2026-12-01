"""Long-term memory (notes with local embeddings) and reminders, in SQLite."""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

EMBED_MODEL = "text-embedding-nomic-embed-text-v1.5"
RECALL_MIN = 0.5          # cosine similarity a note needs to count as found
RECALL_SPREAD = 0.08      # ... and no further than this below the best match

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    created TEXT NOT NULL,
    embedding TEXT
);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    due TEXT NOT NULL,          -- ISO 8601 local time with offset
    created TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0
);
"""


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _plain(text: str) -> str:
    """A note's text for duplicate checks: lower case, letters/digits only, single spaces."""
    import re

    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


class Memory:
    def __init__(self, db_path: Path, embed_client=None, embed_model: str = EMBED_MODEL):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
        self._client = embed_client
        self._embed_model = embed_model
        self.version = 0                     # goes up whenever a note is saved or deleted
        self.listeners: list[Callable[[], None]] = []      # fn() after a change (pronunciations, prompt)

    def _changed(self) -> None:
        self.version += 1
        for fn in list(self.listeners):
            try:
                fn()
            except Exception:
                log.exception("memory listener failed")

    # ---------- embeddings (local, via LM Studio) ----------
    def _embed(self, text: str, kind: str) -> list[float] | None:
        if self._client is None:
            return None
        try:
            r = self._client.embeddings.create(model=self._embed_model, input=[f"{kind}: {text}"])
            return r.data[0].embedding
        except Exception as e:
            log.warning("Embedding failed (%s); falling back to keyword search.", e)
            return None

    # ---------- notes ----------
    def remember(self, text: str) -> int:
        return self.remember_once(text)[0]

    def remember_once(self, text: str) -> tuple[int, bool]:
        """Save a note unless the same note is already saved. Returns (note id, newly saved).
        "Same" = identical ignoring case/punctuation, or near-identical meaning (embeddings)."""
        emb = self._embed(text, "search_document")
        key = _plain(text)
        with self._lock:
            for r in self._db.execute("SELECT id, text, embedding FROM notes").fetchall():
                if _plain(r["text"]) == key:
                    return r["id"], False
                if emb and r["embedding"] and _cosine(emb, json.loads(r["embedding"])) >= 0.97:
                    return r["id"], False
        return self._insert(text, emb), True

    def _insert(self, text: str, emb) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO notes (text, created, embedding) VALUES (?, ?, ?)",
                (text, datetime.now().astimezone().isoformat(timespec="seconds"),
                 json.dumps(emb) if emb else None),
            )
            self._db.commit()
            nid = cur.lastrowid
        self._changed()
        return nid

    def recall(self, query: str, limit: int = 5) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT id, text, created, embedding FROM notes").fetchall()
        if not rows:
            return []
        q = self._embed(query, "search_query")
        scored = []
        words = {w for w in query.lower().split() if len(w) > 2}
        for r in rows:
            if q and r["embedding"]:
                score = _cosine(q, json.loads(r["embedding"]))
            else:
                text = r["text"].lower()
                score = sum(1 for w in words if w in text) / (len(words) or 1)
            scored.append((score, r))
        scored.sort(key=lambda s: s[0], reverse=True)
        # By meaning: a real match scores 0.55+ here while unrelated notes sit around 0.45-0.5, so keep only
        # good scores close to the best one (no answer beats a wrong note). By words: a third of them must match.
        best = scored[0][0]
        if q:
            keep = lambda s: s >= RECALL_MIN and s >= best - RECALL_SPREAD   # noqa: E731
        else:
            keep = lambda s: s >= 0.34                                        # noqa: E731
        return [
            {"id": r["id"], "note": r["text"], "saved": r["created"][:10], "relevance": round(s, 2)}
            for s, r in scored[:limit] if keep(s)
        ]

    def all_notes(self) -> list[dict]:
        """Every note, oldest first: {id, note, saved}."""
        with self._lock:
            rows = self._db.execute("SELECT id, text, created FROM notes ORDER BY id").fetchall()
        return [{"id": r["id"], "note": r["text"], "saved": r["created"][:10]} for r in rows]

    def list_notes(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, text, created FROM notes ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [{"id": r["id"], "note": r["text"], "saved": r["created"][:10]} for r in rows]

    def forget(self, note_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            self._db.commit()
            gone = cur.rowcount > 0
        if gone:
            self._changed()
        return gone

    # ---------- reminders ----------
    def add_reminder(self, text: str, due: datetime) -> int:
        if due.tzinfo is None:
            due = due.astimezone()
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO reminders (text, due, created) VALUES (?, ?, ?)",
                (text, due.isoformat(timespec="seconds"),
                 datetime.now().astimezone().isoformat(timespec="seconds")),
            )
            self._db.commit()
            return cur.lastrowid

    def pending_reminders(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, text, due FROM reminders WHERE delivered = 0 ORDER BY due"
            ).fetchall()
        return [dict(r) for r in rows]

    def cancel_reminder(self, reminder_id: int) -> bool:
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM reminders WHERE id = ? AND delivered = 0", (reminder_id,)
            )
            self._db.commit()
            return cur.rowcount > 0

    def due_reminders(self) -> list[dict]:
        now = datetime.now().astimezone()
        due = [r for r in self.pending_reminders() if datetime.fromisoformat(r["due"]) <= now]
        if due:
            with self._lock:
                self._db.executemany(
                    "UPDATE reminders SET delivered = 1 WHERE id = ?", [(r["id"],) for r in due]
                )
                self._db.commit()
        return due


class ReminderWatcher(threading.Thread):
    """Background thread that fires a callback when reminders come due."""

    def __init__(self, memory: Memory, on_due: Callable[[dict], None], interval: float = 10.0):
        super().__init__(daemon=True, name="reminder-watcher")
        self.memory = memory
        self.on_due = on_due
        self.interval = interval
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                for r in self.memory.due_reminders():
                    self.on_due(r)
            except Exception:
                log.exception("Reminder check failed")
            self._stop.wait(self.interval)

    def stop(self) -> None:
        self._stop.set()
