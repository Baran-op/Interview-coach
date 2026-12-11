"""SQLite helpers. The database lives in data/interview.db (git-ignored)."""

from __future__ import annotations

import json
import shutil
import statistics
import sqlite3
import time
import uuid
from pathlib import Path

from . import brief as brief_mod
from . import materials as mat
from .categories import resolve_category

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DB_PATH = DATA_DIR / "interview.db"
ANSWERS_DIR = DATA_DIR / "answers"  # <session_id>/<turn_idx>.wav, one per spoken answer

SCHEMA = """
CREATE TABLE IF NOT EXISTS packs (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    role TEXT,
    company TEXT,
    jd TEXT,
    profile TEXT,
    company_notes TEXT,
    options_json TEXT,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    pack_id TEXT NOT NULL REFERENCES packs(id),
    started_at INTEGER NOT NULL,
    ended_at INTEGER,
    recording_path TEXT,
    overall_score REAL
);
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    idx INTEGER NOT NULL,
    speaker TEXT NOT NULL,          -- 'interviewer' | 'candidate'
    text TEXT NOT NULL,
    expressions_json TEXT,
    t_start_ms INTEGER,
    t_end_ms INTEGER
);
CREATE TABLE IF NOT EXISTS reports (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id),
    report_json TEXT,
    report_md TEXT
);
CREATE TABLE IF NOT EXISTS attempts (
    id TEXT PRIMARY KEY,
    pack_id TEXT NOT NULL REFERENCES packs(id),
    question_key TEXT NOT NULL,
    question TEXT NOT NULL,
    category TEXT,
    answer_text TEXT NOT NULL,
    seconds REAL,               -- first word to end of answer
    audio_path TEXT,            -- data/answers/drill/<id>.wav
    result_json TEXT,           -- scores, average, tips, improved, better_answer, delivery
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS prep (
    pack_id TEXT PRIMARY KEY REFERENCES packs(id),
    source_hash TEXT,           -- SHA-1 of JD, CV and company notes when the sheet was written
    prep_json TEXT,
    created_at INTEGER
);
CREATE TABLE IF NOT EXISTS plain_questions (
    pack_id TEXT PRIMARY KEY REFERENCES packs(id),
    source_hash TEXT NOT NULL,  -- plain.source_hash: the materials when the questions were written
    questions_json TEXT NOT NULL,  -- [{question, topic, category}], "Explain it simply" questions for Drill
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS materials (
    id TEXT PRIMARY KEY,
    pack_id TEXT NOT NULL REFERENCES packs(id),
    position INTEGER NOT NULL,
    name TEXT NOT NULL,          -- "Job advert", "CV", "Mark scheme"...
    kind TEXT NOT NULL,          -- job | candidate | organisation | format | other
    source TEXT NOT NULL,        -- paste | pdf | text_file | research
    text TEXT NOT NULL,          -- only the extracted text, never the uploaded file
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS briefs (
    pack_id TEXT PRIMARY KEY REFERENCES packs(id),
    brief_json TEXT NOT NULL,
    source_hash TEXT NOT NULL,     -- materials hash when last generated
    criteria_hash TEXT NOT NULL,
    origin TEXT NOT NULL,          -- generated | edited
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS assistant_changes (
    id TEXT PRIMARY KEY,
    pack_id TEXT NOT NULL,
    kind TEXT NOT NULL,            -- pack | brief
    summary TEXT NOT NULL,
    diff_json TEXT NOT NULL,       -- [{field, before, after}] for the UI
    before_json TEXT,              -- the pack snapshot / brief before (null: no brief)
    after_json TEXT NOT NULL,
    status TEXT NOT NULL,          -- proposed | applied | discarded | undone
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS practice_attempts (
    id TEXT PRIMARY KEY,
    topic TEXT NOT NULL,          -- the prompt shown, or your own; '' when none
    transcript TEXT NOT NULL,
    seconds REAL,                 -- start to stop on the clock
    audio_path TEXT,              -- data/answers/practice/<id>.wav
    stats_json TEXT,              -- practice.build_stats: length, wpm, fillers, hedges, jargon, voice, face
    tips_json TEXT,               -- 2-3 tips, only once asked for (one Claude request)
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS practice_attempts_by_time ON practice_attempts (created_at);
CREATE INDEX IF NOT EXISTS assistant_changes_by_pack ON assistant_changes (pack_id, created_at);
CREATE INDEX IF NOT EXISTS materials_by_pack ON materials (pack_id, position);
CREATE INDEX IF NOT EXISTS attempts_by_question ON attempts (pack_id, question_key, created_at);
"""


def _now_ms() -> int:
    return int(time.time() * 1000)


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# Columns added after Milestone 1 (ALTER TABLE for existing databases).
_EXTRA_COLUMNS = {
    "reports": {
        "status": "TEXT",          # 'pending' | 'ready' | 'error'
        "error": "TEXT",
        "created_at": "INTEGER",
    },
    "sessions": {
        "brief_json": "TEXT",      # the brief the session ran with (null: the default brief)
    },
    "turns": {
        "t_listen_ms": "INTEGER",  # when the mic opened for this answer
        "face_json": "TEXT",       # per-answer face stats from the browser (numbers only)
        "words_json": "TEXT",      # word offsets in the answer WAV, filled in by the report step
        "segments_json": "TEXT",   # session-clock start/end of each kept speech segment (maps WAV offsets to the recording)
        "station": "TEXT",         # the station key the turn belongs to (stations briefs only)
        "mine": "INTEGER",         # interviewer turns: the 1-based options.my_questions item it asked ([mine N])
    },
}


def init() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        for table, cols in _EXTRA_COLUMNS.items():
            have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            for name, decl in cols.items():
                if name not in have:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        # A report still 'pending' at startup was interrupted by a restart.
        conn.execute(
            "UPDATE reports SET status = 'error', error = 'Interrupted by a server restart' "
            "WHERE status = 'pending'"
        )


# ---------------------------------------------------------------- packs ---- #

def _pack_row(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["options"] = json.loads(d.pop("options_json") or "{}")
    return d


def create_pack(data: dict) -> dict:
    pack_id = uuid.uuid4().hex[:12]
    if data.get("materials") is not None:  # the materials replace the three legacy text fields
        data = {**data, "jd": None, "profile": None, "company_notes": None}
    with connect() as conn:
        conn.execute(
            "INSERT INTO packs (id, title, role, company, jd, profile, company_notes, options_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                pack_id, data["title"], data.get("role"), data.get("company"), data.get("jd"),
                data.get("profile"), data.get("company_notes"),
                json.dumps(data.get("options") or {}), _now_ms(),
            ),
        )
        if data.get("materials") is not None:
            _write_materials(conn, pack_id, data["materials"])
    return get_pack(pack_id)


def list_packs() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM packs ORDER BY created_at DESC").fetchall()
    return [_pack_row(r) for r in rows]


def get_pack(pack_id: str) -> dict | None:
    """The pack with its stored `materials` attached ([] for a legacy pack: see pack_materials)."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM packs WHERE id = ?", (pack_id,)).fetchone()
        if not row:
            return None
        pack = _pack_row(row)
        pack["materials"] = [dict(r) for r in conn.execute(
            "SELECT id, position, name, kind, source, text FROM materials WHERE pack_id = ? ORDER BY position",
            (pack_id,))]
    return pack


def pack_materials(pack: dict) -> list[dict]:
    """Stored materials if there are any, else the legacy pack's synthetic ones (`synthetic: true`)."""
    return mat.of_pack(pack)


def _write_materials(conn: sqlite3.Connection, pack_id: str, items: list[dict]) -> None:
    conn.execute("DELETE FROM materials WHERE pack_id = ?", (pack_id,))
    now = _now_ms()
    conn.executemany(
        "INSERT INTO materials (id, pack_id, position, name, kind, source, text, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [(uuid.uuid4().hex[:12], pack_id, i, m["name"], m["kind"], m["source"], m["text"], now)
         for i, m in enumerate(items)],
    )


# ------------------------------------------------------------- sessions ---- #

def create_session(pack_id: str, brief: dict | None = None) -> str:
    """`brief` is the pack's brief at session start, snapshotted so later edits never re-score the session
    (None: the default brief)."""
    session_id = uuid.uuid4().hex[:12]
    with connect() as conn:
        conn.execute(
            "INSERT INTO sessions (id, pack_id, started_at, brief_json) VALUES (?, ?, ?, ?)",
            (session_id, pack_id, _now_ms(), json.dumps(brief) if brief else None),
        )
    return session_id


def end_session(session_id: str) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE sessions SET ended_at = ? WHERE id = ? AND ended_at IS NULL",
            (_now_ms(), session_id),
        )


def get_session(session_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    return dict(row) if row else None


def next_turn_idx(session_id: str) -> int:
    """Index the next added turn will get (the current turn count)."""
    with connect() as conn:
        (idx,) = conn.execute("SELECT COUNT(*) FROM turns WHERE session_id = ?", (session_id,)).fetchone()
    return idx


def add_turn(session_id: str, speaker: str, text: str, expressions: list | None = None,
             station: str | None = None, mine: int | None = None) -> int:
    """Append a turn and return its index within the session. `station`: its station key, if any.
    `mine`: the 1-based `my_questions` item an interviewer turn asked."""
    with connect() as conn:
        (idx,) = conn.execute(
            "SELECT COUNT(*) FROM turns WHERE session_id = ?", (session_id,)
        ).fetchone()
        conn.execute(
            "INSERT INTO turns (session_id, idx, speaker, text, expressions_json, station, mine) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (session_id, idx, speaker, text, json.dumps(expressions) if expressions is not None else None, station, mine),
        )
    return idx


def set_turn_segments(session_id: str, idx: int, segments: list | None) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE turns SET segments_json = ? WHERE session_id = ? AND idx = ?",
            (json.dumps(segments) if segments else None, session_id, idx),
        )


def set_turn_words(session_id: str, idx: int, words: list | None) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE turns SET words_json = ? WHERE session_id = ? AND idx = ?",
            (json.dumps(words) if words is not None else None, session_id, idx),
        )


def set_turn_face(session_id: str, idx: int, face: dict | None) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE turns SET face_json = ? WHERE session_id = ? AND idx = ?",
            (json.dumps(face) if face else None, session_id, idx),
        )


def set_turn_times(session_id: str, timeline: list[dict]) -> None:
    """timeline: [{turn_idx, t_start_ms, t_end_ms, t_listen_ms?}], times relative to the recording start."""
    with connect() as conn:
        conn.executemany(
            "UPDATE turns SET t_start_ms = ?, t_end_ms = ?, t_listen_ms = ? WHERE session_id = ? AND idx = ?",
            [(t.get("t_start_ms"), t.get("t_end_ms"), t.get("t_listen_ms"), session_id, t["turn_idx"]) for t in timeline],
        )


def set_recording(session_id: str, path: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE sessions SET recording_path = ? WHERE id = ?", (path, session_id))


def set_overall_score(session_id: str, score: float | None) -> None:
    with connect() as conn:
        conn.execute("UPDATE sessions SET overall_score = ? WHERE id = ?", (score, session_id))


def list_sessions(limit: int = 20, pack_id: str | None = None) -> list[dict]:
    sql = (
        "SELECT s.*, p.title AS pack_title, p.role, p.company, r.status AS report_status "
        "FROM sessions s JOIN packs p ON p.id = s.pack_id "
        "LEFT JOIN reports r ON r.session_id = s.id "
    )
    args: list = []
    if pack_id:
        sql += "WHERE s.pack_id = ? "
        args.append(pack_id)
    sql += "ORDER BY s.started_at DESC LIMIT ?"
    args.append(limit)
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


# -------------------------------------------------------------- reports ---- #

def set_report_pending(session_id: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO reports (session_id, status, error, created_at) VALUES (?, 'pending', NULL, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET status = 'pending', error = NULL",
            (session_id, _now_ms()),
        )


def save_report(session_id: str, report: dict, report_md: str) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE reports SET report_json = ?, report_md = ?, status = 'ready', error = NULL, created_at = ? "
            "WHERE session_id = ?",
            (json.dumps(report), report_md, _now_ms(), session_id),
        )


def set_report_error(session_id: str, error: str) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE reports SET status = 'error', error = ? WHERE session_id = ?", (error, session_id)
        )


def get_report(session_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM reports WHERE session_id = ?", (session_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["report"] = json.loads(d.pop("report_json")) if d.get("report_json") else None
    allowed = _category_keys(d["report"])
    for a in (d["report"] or {}).get("answers") or []:  # older reports have no category
        a["category"] = resolve_category(a.get("category"), a.get("question", ""), allowed)
        a.setdefault("competency", "")
    return d


def list_turns(session_id: str) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM turns WHERE session_id = ? ORDER BY idx", (session_id,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["expressions"] = json.loads(d.pop("expressions_json") or "[]")
        d["face"] = json.loads(d.pop("face_json") or "null")
        d["words"] = json.loads(d.pop("words_json") or "null")
        d["segments"] = json.loads(d.pop("segments_json") or "null")
        out.append(d)
    return out


# ----------------------------------------------------- packs: edit/delete --- #

def update_pack(pack_id: str, data: dict) -> dict | None:
    """Update a pack. With `materials` (a list) they replace the pack's materials and the old text
    columns are left untouched; without (an old client) the columns are written as before."""
    with connect() as conn:
        if data.get("materials") is not None:
            conn.execute(
                "UPDATE packs SET title = ?, role = ?, company = ?, options_json = ? WHERE id = ?",
                (data["title"], data.get("role"), data.get("company"), json.dumps(data.get("options") or {}), pack_id),
            )
            _write_materials(conn, pack_id, data["materials"])
        else:
            conn.execute(
                "UPDATE packs SET title = ?, role = ?, company = ?, jd = ?, profile = ?, company_notes = ?, "
                "options_json = ? WHERE id = ?",
                (
                    data["title"], data.get("role"), data.get("company"), data.get("jd"), data.get("profile"),
                    data.get("company_notes"), json.dumps(data.get("options") or {}), pack_id,
                ),
            )
    return get_pack(pack_id)


def delete_session(session_id: str) -> str | None:
    """Delete a session with its turns and report. Returns its recording path."""
    with connect() as conn:
        row = conn.execute("SELECT recording_path FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM reports WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM turns WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    shutil.rmtree(ANSWERS_DIR / session_id, ignore_errors=True)
    return row["recording_path"]


def delete_pack(pack_id: str) -> list[str]:
    """Delete a pack and all its sessions. Returns the recording paths to remove."""
    with connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM sessions WHERE pack_id = ?", (pack_id,))]
    paths = [p for p in (delete_session(i) for i in ids) if p]
    with connect() as conn:
        paths += [r["audio_path"] for r in conn.execute(
            "SELECT audio_path FROM attempts WHERE pack_id = ? AND audio_path IS NOT NULL", (pack_id,))]
        conn.execute("DELETE FROM attempts WHERE pack_id = ?", (pack_id,))
        conn.execute("DELETE FROM prep WHERE pack_id = ?", (pack_id,))
        conn.execute("DELETE FROM plain_questions WHERE pack_id = ?", (pack_id,))
        conn.execute("DELETE FROM materials WHERE pack_id = ?", (pack_id,))
        conn.execute("DELETE FROM briefs WHERE pack_id = ?", (pack_id,))
        conn.execute("DELETE FROM packs WHERE id = ?", (pack_id,))
    return paths


# ----------------------------------------------------- assistant changes --- #

def _change_row(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["diff"] = json.loads(d.pop("diff_json"))
    d["before"] = json.loads(d.pop("before_json")) if d["before_json"] else None
    d["after"] = json.loads(d.pop("after_json"))
    return d


def add_assistant_change(change_id: str, pack_id: str, kind: str, summary: str, diff: list, before: dict | None,
                         after: dict) -> dict:
    now = _now_ms()
    with connect() as conn:
        conn.execute(
            "INSERT INTO assistant_changes (id, pack_id, kind, summary, diff_json, before_json, after_json, status,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'proposed', ?, ?)",
            (change_id, pack_id, kind, summary, json.dumps(diff), json.dumps(before) if before is not None else None,
             json.dumps(after), now, now),
        )
    return get_assistant_change(change_id)


def get_assistant_change(change_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM assistant_changes WHERE id = ?", (change_id,)).fetchone()
    return _change_row(row) if row else None


def set_assistant_change_status(change_id: str, status: str) -> dict:
    with connect() as conn:
        conn.execute("UPDATE assistant_changes SET status = ?, updated_at = ? WHERE id = ?",
                     (status, _now_ms(), change_id))
    return get_assistant_change(change_id)


def list_assistant_changes(pack_id: str | None = None, limit: int = 20) -> list[dict]:
    sql, args = "SELECT * FROM assistant_changes", []
    if pack_id:
        sql, args = sql + " WHERE pack_id = ?", [pack_id]
    with connect() as conn:
        rows = conn.execute(sql + " ORDER BY created_at DESC LIMIT ?", (*args, limit)).fetchall()
    return [_change_row(r) for r in rows]


# ------------------------------------------------------------------ prep --- #

def get_prep(pack_id: str) -> dict | None:
    """The pack's prep sheet: {sheet, source_hash, created_at}, or None."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM prep WHERE pack_id = ?", (pack_id,)).fetchone()
    if not row or not row["prep_json"]:
        return None
    return {"sheet": json.loads(row["prep_json"]), "source_hash": row["source_hash"],
            "created_at": row["created_at"]}


def save_prep(pack_id: str, source_hash: str, sheet: dict) -> dict:
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO prep (pack_id, source_hash, prep_json, created_at) VALUES (?, ?, ?, ?)",
            (pack_id, source_hash, json.dumps(sheet), _now_ms()),
        )
    return get_prep(pack_id)


# ------------------------------------------------------- plain questions --- #

def get_plain(pack_id: str) -> dict | None:
    """The pack's "Explain it simply" questions: {questions, source_hash, created_at}, or None."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM plain_questions WHERE pack_id = ?", (pack_id,)).fetchone()
    if not row:
        return None
    return {"questions": json.loads(row["questions_json"]), "source_hash": row["source_hash"],
            "created_at": row["created_at"]}


def save_plain(pack_id: str, source_hash: str, questions: list[dict]) -> dict:
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO plain_questions (pack_id, source_hash, questions_json, created_at) VALUES (?, ?, ?, ?)",
            (pack_id, source_hash, json.dumps(questions), _now_ms()),
        )
    return get_plain(pack_id)


# ---------------------------------------------------------------- briefs --- #

def get_brief(pack_id: str) -> dict | None:
    """The pack's saved brief: {brief, source_hash, criteria_hash, origin, created_at, updated_at}, or None."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM briefs WHERE pack_id = ?", (pack_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["brief"] = json.loads(d.pop("brief_json"))
    return d


def save_brief(pack_id: str, brief: dict, source_hash: str, origin: str) -> dict:
    now = _now_ms()
    with connect() as conn:
        conn.execute(
            "INSERT INTO briefs (pack_id, brief_json, source_hash, criteria_hash, origin, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(pack_id) DO UPDATE SET brief_json = excluded.brief_json,"
            " source_hash = excluded.source_hash, criteria_hash = excluded.criteria_hash, origin = excluded.origin,"
            " updated_at = excluded.updated_at",
            (pack_id, json.dumps(brief), source_hash, brief_mod.criteria_hash(brief["criteria"]), origin, now, now),
        )
    return get_brief(pack_id)


def delete_brief(pack_id: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM briefs WHERE pack_id = ?", (pack_id,))


def scored_sessions(pack_id: str) -> int:
    with connect() as conn:
        (n,) = conn.execute(
            "SELECT COUNT(*) FROM sessions s JOIN reports r ON r.session_id = s.id "
            "WHERE s.pack_id = ? AND r.status = 'ready'", (pack_id,)).fetchone()
    return n


def frozen_rubric(pack_id: str) -> dict | None:
    """The rubric scoring is frozen to, once the pack has a ready report: the one the latest scored
    session ran with (its brief snapshot), or the default rubric. None while nothing is scored."""
    with connect() as conn:
        row = conn.execute(
            "SELECT s.brief_json FROM sessions s JOIN reports r ON r.session_id = s.id "
            "WHERE s.pack_id = ? AND r.status = 'ready' ORDER BY s.started_at DESC LIMIT 1", (pack_id,)).fetchone()
    if not row:
        return None
    snap = json.loads(row["brief_json"]) if row["brief_json"] else brief_mod.default_brief()
    return brief_mod.rubric_of(snap)


# -------------------------------------------------------------- attempts --- #

DRILL_DIR = ANSWERS_DIR / "drill"


def _attempt_row(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["result"] = json.loads(d.pop("result_json")) if d.get("result_json") else None
    return d


def new_attempt_id() -> str:
    return uuid.uuid4().hex[:12]


def add_attempt(attempt_id: str, pack_id: str, key: str, question: str, category: str | None,
                answer_text: str, seconds: float | None, audio_path: str | None, result: dict) -> dict:
    with connect() as conn:
        conn.execute(
            "INSERT INTO attempts (id, pack_id, question_key, question, category, answer_text, seconds,"
            " audio_path, result_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (attempt_id, pack_id, key, question, category, answer_text, seconds, audio_path,
             json.dumps(result), _now_ms()),
        )
        row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    return _attempt_row(row)


def list_attempts(pack_id: str, key: str | None = None) -> list[dict]:
    """A pack's attempts, oldest first, optionally for one question key."""
    sql, args = "SELECT * FROM attempts WHERE pack_id = ?", [pack_id]
    if key:
        sql += " AND question_key = ?"
        args.append(key)
    with connect() as conn:
        rows = conn.execute(sql + " ORDER BY created_at, rowid", args).fetchall()
    return [_attempt_row(r) for r in rows]


def list_attempts_all() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM attempts ORDER BY created_at, rowid").fetchall()
    return [_attempt_row(r) for r in rows]


def update_attempt_result(attempt_id: str, result: dict) -> None:
    with connect() as conn:
        conn.execute("UPDATE attempts SET result_json = ? WHERE id = ?", (json.dumps(result), attempt_id))


def update_report_content(session_id: str, report: dict, report_md: str) -> None:
    """Rewrite a stored report's JSON and Markdown without touching its status or timestamp."""
    with connect() as conn:
        conn.execute("UPDATE reports SET report_json = ?, report_md = ? WHERE session_id = ?",
                     (json.dumps(report), report_md, session_id))


# ------------------------------------------------------ quick practice --- #
# Kept apart from packs: never read by History, pack scores or the voice / face baselines.

PRACTICE_DIR = ANSWERS_DIR / "practice"


def _practice_row(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["stats"] = json.loads(d.pop("stats_json")) if d.get("stats_json") else None
    d["tips"] = json.loads(d.pop("tips_json")) if d.get("tips_json") else None
    return d


def add_practice(attempt_id: str, topic: str, transcript: str, seconds: float | None,
                 audio_path: str | None, stats: dict) -> dict:
    with connect() as conn:
        conn.execute(
            "INSERT INTO practice_attempts (id, topic, transcript, seconds, audio_path, stats_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (attempt_id, topic, transcript, seconds, audio_path, json.dumps(stats), _now_ms()),
        )
    return get_practice(attempt_id)


def get_practice(attempt_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM practice_attempts WHERE id = ?", (attempt_id,)).fetchone()
    return _practice_row(row) if row else None


def list_practice(limit: int = 200) -> list[dict]:
    """Newest ``limit`` attempts, oldest first."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM (SELECT *, rowid AS r FROM practice_attempts ORDER BY created_at DESC, rowid DESC LIMIT ?)"
            " ORDER BY created_at, r", (limit,)).fetchall()
    return [{k: v for k, v in _practice_row(r).items() if k != "r"} for r in rows]


def set_practice_tips(attempt_id: str, tips: list[str]) -> None:
    with connect() as conn:
        conn.execute("UPDATE practice_attempts SET tips_json = ? WHERE id = ?", (json.dumps(tips), attempt_id))


def update_practice_stats(attempt_id: str, stats: dict) -> None:
    with connect() as conn:
        conn.execute("UPDATE practice_attempts SET stats_json = ? WHERE id = ?", (json.dumps(stats), attempt_id))


def delete_practice(attempt_id: str) -> str | None | bool:
    """Delete one attempt. Returns its audio path (None if it had none), False if there was no such attempt."""
    with connect() as conn:
        row = conn.execute("SELECT audio_path FROM practice_attempts WHERE id = ?", (attempt_id,)).fetchone()
        if not row:
            return False
        conn.execute("DELETE FROM practice_attempts WHERE id = ?", (attempt_id,))
    return row["audio_path"]


VOICE_BASELINE_MIN = 10


def voice_baseline(limit: int = 40, exclude_session: str | None = None, exclude_attempt: str | None = None) -> dict | None:
    """Median of each voice number over your newest ``limit`` answers that have voice stats.

    Draws on report answers and drill attempts, leaving out the session (or attempt) being scored.
    None below 10 answers. Medians skip missing values.
    """
    items: list[tuple[int, dict]] = []
    with connect() as conn:
        reports = conn.execute(
            "SELECT session_id, report_json, COALESCE(created_at, 0) AS ts FROM reports "
            "WHERE status = 'ready' AND report_json IS NOT NULL ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        attempts = conn.execute(
            "SELECT id, result_json, created_at AS ts FROM attempts WHERE result_json IS NOT NULL "
            "ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    for r in reports:
        if r["session_id"] == exclude_session:
            continue
        for a in (json.loads(r["report_json"]).get("answers") or []):
            v = (a.get("delivery") or {}).get("voice")
            if v:
                items.append((r["ts"], v))
    for r in attempts:
        if r["id"] == exclude_attempt:
            continue
        v = (json.loads(r["result_json"]).get("delivery") or {}).get("voice")
        if v:
            items.append((r["ts"], v))
    items.sort(key=lambda it: it[0], reverse=True)
    voices = [v for _, v in items[:limit]]
    if len(voices) < VOICE_BASELINE_MIN:
        return None
    out = {}
    for k in ("pitch_range_st", "loudness_range_db", "trail_off_pct", "center_hz", "p10_st", "p90_st", "window_range_st"):
        vals = [v[k] for v in voices if v.get(k) is not None]  # older reports lack the V5 keys: skipped
        out[k] = round(statistics.median(vals), 2) if vals else None
    return out


def face_baseline(limit: int = 40, exclude_session: str | None = None) -> dict | None:
    """Your usual expressiveness: the median over your newest ``limit`` report answers that have it.

    Eye contact has an absolute meaning, so only ``expressiveness`` gets a baseline. None below 10 answers.
    """
    items: list[tuple[int, float]] = []
    with connect() as conn:
        reports = conn.execute(
            "SELECT session_id, report_json, COALESCE(created_at, 0) AS ts FROM reports "
            "WHERE status = 'ready' AND report_json IS NOT NULL ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    for r in reports:
        if r["session_id"] == exclude_session:
            continue
        for a in (json.loads(r["report_json"]).get("answers") or []):
            v = ((a.get("delivery") or {}).get("face") or {}).get("expressiveness")
            if v is not None:
                items.append((r["ts"], v))
    items.sort(key=lambda it: it[0], reverse=True)
    vals = [v for _, v in items[:limit]]
    if len(vals) < VOICE_BASELINE_MIN:
        return None
    return {"expressiveness": round(statistics.median(vals), 2)}


# --------------------------------------------------------------- history --- #

CRITERIA = ("relevance", "structure", "specificity", "evidence")

# A session with fewer scored answers than this is "partial": shown in History but left out of trends.
MIN_SCORED_ANSWERS = 3


def is_partial(scored_answers: int | None, expected: int | None = None) -> bool:
    """True when a report scored too few answers to be comparable. Unscored sessions are not partial.

    `expected`: the number of stations a stations session planned (see `expected_answers`), so a
    complete 1- or 2-station interview isn't partial; None for every other format."""
    threshold = min(MIN_SCORED_ANSWERS, expected) if expected else MIN_SCORED_ANSWERS
    return scored_answers is not None and scored_answers < threshold


def expected_answers(brief_json: str | dict | None) -> int | None:
    """The number of stations in a session's brief snapshot when its format is stations, else None."""
    if not brief_json:
        return None
    try:
        snap = json.loads(brief_json) if isinstance(brief_json, str) else brief_json
    except ValueError:
        return None
    fmt = snap.get("format") if isinstance(snap, dict) else None
    if not isinstance(fmt, dict) or fmt.get("kind") != "stations":
        return None
    return len(fmt.get("stations") or []) or None


def scored_count(answers: list[dict]) -> int:
    """The answers that count towards `is_partial`: the non-custom ones (answers to your own questions don't count)."""
    return len(non_custom(answers))


def non_custom(answers: list[dict]) -> list[dict]:
    """Report entries that count: answers to the candidate's own questions (`custom`) are left out."""
    return [a for a in answers if not a.get("custom")]


def counted_answers(answers: list[dict]) -> list[dict]:
    """The entries behind a session's scores and trends: the non-custom ones, or all when every one is custom
    (such a session is partial: `is_partial(len(non_custom(answers)))`)."""
    return non_custom(answers) or list(answers)


def _category_keys(report: dict | None) -> tuple[str, ...]:
    return tuple(c["key"] for c in brief_mod.report_rubric(report)["categories"])


def category_averages(answers: list[dict], allowed=None) -> dict[str, dict]:
    """Per category: {average, answers}. Older reports without a category fall back on the question text."""
    allowed = allowed or _category_keys(None)
    groups: dict[str, list[float]] = {}
    for a in answers:
        avg = a.get("average")
        if avg is None:
            avg = sum(a["scores"].values()) / len(a["scores"])
        groups.setdefault(resolve_category(a.get("category"), a.get("question", ""), allowed), []).append(avg)
    return {c: {"average": round(sum(v) / len(v), 2), "answers": len(v)} for c, v in groups.items()}


def _session_summary(row: sqlite3.Row) -> dict:
    d = dict(row)
    report = json.loads(d.pop("report_json")) if d.get("report_json") else None
    brief_json = d.pop("brief_json", None)
    d["criteria"] = None
    d["criteria_hash"] = None
    d["criteria_names"] = None
    d["category_labels"] = {}
    d["filler_count"] = None
    d["avg_answer_seconds"] = None
    d["answers"] = None
    d["partial"] = False
    d["by_category"] = {}
    d["delivery_trend"] = None
    if report and report.get("answers"):
        answers = report["answers"]
        rubric = brief_mod.report_rubric(report)  # the report's own criteria, not a fixed list
        d["criteria"] = {}
        counted = counted_answers(answers)
        for c in rubric["criteria"]:
            vals = [a["scores"][c["key"]] for a in counted if c["key"] in (a.get("scores") or {})]
            d["criteria"][c["key"]] = round(sum(vals) / len(vals), 2) if vals else None
        d["criteria_hash"] = rubric["criteria_hash"]
        d["criteria_names"] = {c["key"]: c["name"] for c in rubric["criteria"]}
        d["category_labels"] = {c["key"]: c["label"] for c in rubric["categories"]}
        d["filler_count"] = (report.get("filler_words") or {}).get("count")
        d["avg_answer_seconds"] = report.get("avg_answer_seconds")
        d["answers"] = len(answers)
        d["partial"] = is_partial(scored_count(answers), expected_answers(brief_json))
        d["by_category"] = category_averages(counted, _category_keys(report))
        from .delivery import session_delivery  # late: delivery imports feedback, which imports db

        d["delivery_trend"] = session_delivery(answers)
    return d


def pack_history(pack_id: str) -> list[dict]:
    """A pack's finished sessions, oldest first, with score breakdowns."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT s.id, s.pack_id, s.started_at, s.ended_at, s.overall_score, "
            "s.recording_path IS NOT NULL AS has_recording, s.brief_json, r.status AS report_status, r.report_json "
            "FROM sessions s LEFT JOIN reports r ON r.session_id = s.id "
            "WHERE s.pack_id = ? AND s.ended_at IS NOT NULL ORDER BY s.started_at",
            (pack_id,),
        ).fetchall()
    return [_session_summary(r) for r in rows]


def history() -> list[dict]:
    """Every pack (most recently used first) with its session history."""
    out = []
    for pack in list_packs():
        sessions = pack_history(pack["id"])
        last = max([s["started_at"] for s in sessions], default=pack["created_at"])
        out.append({"pack": pack, "sessions": sessions, "last_used": last})
    out.sort(key=lambda x: -x["last_used"])
    return out


def pack_report_history(pack_id: str, limit: int = 3, before: int | None = None) -> list[dict]:
    """The latest scored, non-partial sessions of a pack, newest first.

    Each item is {started_at, answers: [{question, category, average}], top_fixes}.
    `before` (a started_at in ms) keeps only sessions that started earlier, so a
    regenerated report only sees the sessions that preceded it.
    """
    sql = (
        "SELECT s.started_at, s.brief_json, r.report_json FROM sessions s JOIN reports r ON r.session_id = s.id "
        "WHERE s.pack_id = ? AND r.status = 'ready' AND r.report_json IS NOT NULL "
    )
    args: list = [pack_id]
    if before is not None:
        sql += "AND s.started_at < ? "
        args.append(before)
    sql += "ORDER BY s.started_at DESC"
    out: list[dict] = []
    with connect() as conn:
        rows = conn.execute(sql, args).fetchall()
    for row in rows:
        report = json.loads(row["report_json"])
        answers = non_custom(report.get("answers") or [])
        if not answers or is_partial(len(answers), expected_answers(row["brief_json"])):
            continue
        allowed = _category_keys(report)
        out.append({
            "started_at": row["started_at"],
            "answers": [
                {
                    "question": a.get("question", ""),
                    "category": resolve_category(a.get("category"), a.get("question", ""), allowed),
                    "average": a.get("average") if a.get("average") is not None
                    else round(sum(a["scores"].values()) / len(a["scores"]), 1),
                }
                for a in answers
            ],
            "top_fixes": [str(f) for f in report.get("top_fixes") or []],
        })
        if len(out) >= limit:
            break
    return out
