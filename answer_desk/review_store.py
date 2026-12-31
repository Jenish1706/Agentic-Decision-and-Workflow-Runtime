"""Drafts, approvals and send attempts in SQLite, so every state change is checked in one place."""

import hashlib
import json
import secrets
import sqlite3
import time
from pathlib import Path

import numpy as np

from answer_desk import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY, created_at REAL NOT NULL, question TEXT NOT NULL, answer TEXT NOT NULL,
    text TEXT NOT NULL, repository TEXT NOT NULL, issue INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'draft',
    fingerprint TEXT, index_version TEXT NOT NULL, vector BLOB);
CREATE TABLE IF NOT EXISTS reviews (
    draft_id TEXT NOT NULL, reviewer TEXT NOT NULL, action TEXT NOT NULL, fingerprint TEXT, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS posts (
    draft_id TEXT PRIMARY KEY, started_at REAL NOT NULL, url TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '');
"""
SELECT_DRAFTS = "SELECT drafts.*, posts.url, posts.error FROM drafts LEFT JOIN posts ON posts.draft_id = drafts.id"


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open the desk database and create its tables on first use."""
    path = path or settings.DATABASE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def fingerprint(text: str, repository: str, issue: int) -> str:
    """An approval is for exactly this text at exactly this target."""
    return hashlib.sha256(f"{text}\0{repository}\0{issue}".encode()).hexdigest()


def add_draft(
    db: sqlite3.Connection,
    question: str,
    answer: dict,
    text: str,
    repository: str,
    issue: int,
    index_version: str,
    vector: np.ndarray,
) -> str:
    """Save a new draft. Its id is random, so an old marker can never match it."""
    draft_id = secrets.token_hex(16)
    blob = np.asarray(vector, dtype=np.float32).tobytes()
    values = (draft_id, time.time(), question, json.dumps(answer), text, repository, issue, index_version, blob)
    with db:
        db.execute(
            "INSERT INTO drafts (id, created_at, question, answer, text, repository, issue, index_version, vector)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            values,
        )
    return draft_id


def as_draft(row: sqlite3.Row) -> dict:
    """Turn a stored row into plain values."""
    draft = dict(row)
    draft["answer"] = json.loads(draft["answer"])
    draft["vector"] = np.frombuffer(draft["vector"], dtype=np.float32)
    draft["url"], draft["error"] = draft["url"] or "", draft["error"] or ""
    return draft


def get_draft(db: sqlite3.Connection, draft_id: str) -> dict:
    """Read one draft, or fail if it does not exist."""
    row = db.execute(f"{SELECT_DRAFTS} WHERE drafts.id = ?", (draft_id,)).fetchone()
    if row is None:
        raise ValueError(f"there is no draft {draft_id!r}")
    return as_draft(row)


def list_drafts(db: sqlite3.Connection, *statuses: str) -> list[dict]:
    """Drafts in any of these states, newest first."""
    marks = ",".join("?" * len(statuses))
    query = f"{SELECT_DRAFTS} WHERE status IN ({marks}) ORDER BY created_at DESC, drafts.rowid DESC"
    return [as_draft(row) for row in db.execute(query, statuses)]


def edit_draft(db: sqlite3.Connection, draft_id: str, text: str, repository: str, issue: int) -> bool:
    """Change the text or target, which cancels an approval. False means that nothing changed."""
    with db:
        changed = db.execute(
            "UPDATE drafts SET text = ?, repository = ?, issue = ?, status = 'draft', fingerprint = NULL"
            " WHERE id = ? AND status IN ('draft', 'approved') AND (text != ? OR repository != ? OR issue != ?)",
            (text, repository, issue, draft_id, text, repository, issue),
        ).rowcount
    return changed == 1


def require_name(reviewer: str) -> str:
    """Every decision belongs to a named person."""
    if not reviewer.strip():
        raise ValueError("write your name first")
    return reviewer.strip()


def record(db: sqlite3.Connection, draft_id: str, reviewer: str, action: str, mark: str | None = None) -> None:
    """Keep who decided what."""
    db.execute("INSERT INTO reviews VALUES (?, ?, ?, ?, ?)", (draft_id, reviewer, action, mark, time.time()))


def approve(db: sqlite3.Connection, draft_id: str, reviewer: str, text: str, repository: str, issue: int) -> None:
    """draft -> approved, only if the stored text and target are the ones the person saw."""
    name = require_name(reviewer)
    if not text.strip() or not repository or issue < 1:
        raise ValueError("an approval needs a reply text, a repository and an issue number")
    mark = fingerprint(text, repository, issue)
    with db:
        changed = db.execute(
            "UPDATE drafts SET status = 'approved', fingerprint = ?"
            " WHERE id = ? AND status = 'draft' AND text = ? AND repository = ? AND issue = ?",
            (mark, draft_id, text, repository, issue),
        ).rowcount
        if not changed:
            raise ValueError("not approved: save your edit first, then approve what is saved")
        record(db, draft_id, name, "approved", mark)


def reject(db: sqlite3.Connection, draft_id: str, reviewer: str) -> None:
    """draft -> rejected."""
    name = require_name(reviewer)
    with db:
        if not db.execute(
            "UPDATE drafts SET status = 'rejected' WHERE id = ? AND status = 'draft'", (draft_id,)
        ).rowcount:
            raise ValueError("only a draft that is not approved or sent can be rejected")
        record(db, draft_id, name, "rejected")


def move(db: sqlite3.Connection, draft: dict, expected: str, new: str) -> bool:
    """One checked update: the state and the approved fingerprint must both still match."""
    query = "UPDATE drafts SET status = ? WHERE id = ? AND status = ? AND fingerprint = ?"
    return db.execute(query, (new, draft["id"], expected, draft["fingerprint"])).rowcount == 1


def start_sending(db: sqlite3.Connection, draft: dict, now: float | None = None) -> bool:
    """approved -> sending. False means do not send, for example on a second click."""
    if draft["fingerprint"] != fingerprint(draft["text"], draft["repository"], draft["issue"]):
        return False
    with db:
        if not move(db, draft, "approved", "sending"):
            return False
        db.execute(
            "INSERT INTO posts (draft_id, started_at) VALUES (?, ?) ON CONFLICT (draft_id)"
            " DO UPDATE SET started_at = excluded.started_at, url = '', error = ''",
            (draft["id"], time.time() if now is None else now),
        )
    return True


def finish_sending(db: sqlite3.Connection, draft: dict, status: str, url: str = "", error: str = "") -> None:
    """sending -> sent, approved (GitHub refused) or unknown (nobody knows)."""
    with db:
        if move(db, draft, "sending", status):
            db.execute("UPDATE posts SET url = ?, error = ? WHERE draft_id = ?", (url, error, draft["id"]))


def mark_stale_sends(db: sqlite3.Connection, now: float | None = None) -> None:
    """A send that is still open after the time limit means the program stopped, so the result is unknown."""
    limit = (time.time() if now is None else now) - settings.SENDING_TIMEOUT_SECONDS
    with db:
        db.execute(
            "UPDATE drafts SET status = 'unknown' WHERE status = 'sending'"
            " AND id IN (SELECT draft_id FROM posts WHERE started_at < ?)",
            (limit,),
        )


def confirm_sent(db: sqlite3.Connection, draft: dict, url: str) -> None:
    """unknown -> sent, after the marker was found on GitHub."""
    with db:
        if move(db, draft, "unknown", "sent"):
            db.execute("UPDATE posts SET url = ?, error = '' WHERE draft_id = ?", (url, draft["id"]))


def return_to_draft(db: sqlite3.Connection, draft: dict, reviewer: str) -> None:
    """unknown -> draft, when a person confirms that nothing was posted. A new approval is needed."""
    name = require_name(reviewer)
    with db:
        if not move(db, draft, "unknown", "draft"):
            raise ValueError("only a reply with an unknown result can go back to draft")
        db.execute("UPDATE drafts SET fingerprint = NULL WHERE id = ?", (draft["id"],))
        db.execute("UPDATE posts SET error = '' WHERE draft_id = ?", (draft["id"],))
        record(db, draft["id"], name, "returned")


def similar_approved_replies(
    question_vector: np.ndarray,
    db: sqlite3.Connection,
    index_version: str = settings.DOCS_COMMIT,
    exclude: str = "",
) -> list[dict]:
    """Earlier approved replies to similar questions, for the person only and never for the model."""
    wanted = np.asarray(question_vector, dtype=np.float32)
    rows = db.execute(
        "SELECT question, text, vector FROM drafts WHERE status IN ('approved', 'sending', 'sent', 'unknown')"
        " AND index_version = ? AND id != ?",
        (index_version, exclude),
    )
    scored = [(float(np.frombuffer(row["vector"], np.float32) @ wanted), row["question"], row["text"]) for row in rows]
    close = sorted((item for item in scored if item[0] >= settings.SIMILAR_REPLY_SCORE), reverse=True)
    return [{"score": s, "question": q, "text": t} for s, q, t in close[: settings.SIMILAR_REPLY_LIMIT]]
