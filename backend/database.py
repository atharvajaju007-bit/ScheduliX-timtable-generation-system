"""
ScheduleX - Database layer
Sets up SQLite schema and provides simple data-access helpers.

Discrete-math mapping (see algorithm.py for full explanation):
  D = days, T = periods            -> tables `days`, `periods`
  S = subjects, F = faculty        -> tables `subjects`, `faculty`
  C = classes/divisions, R = rooms -> tables `classes`, `rooms`
  Teaches  \u2286 F x S              -> table `faculty_subjects`
  Available \u2286 F x D x T          -> table `faculty_availability`
  Assignment \u2286 S x F x C x R x D x T -> table `timetable`
"""

import sqlite3
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "schedulex.db")

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    working_days INTEGER NOT NULL DEFAULT 5,
    periods_per_day INTEGER NOT NULL DEFAULT 6,
    max_lectures_per_day_per_class INTEGER NOT NULL DEFAULT 6,
    max_consecutive_for_faculty INTEGER NOT NULL DEFAULT 3
);

CREATE TABLE IF NOT EXISTS days (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    day_index INTEGER NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS periods (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL UNIQUE,
    period_index INTEGER NOT NULL UNIQUE,
    is_break INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS faculty (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    max_load_per_week INTEGER DEFAULT 20
);

CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    room_type TEXT NOT NULL DEFAULT 'lecture',  -- 'lecture' or 'lab'
    capacity INTEGER NOT NULL DEFAULT 60        -- seats; a session's room must hold
                                                -- the class (or the lab batch)
);

CREATE TABLE IF NOT EXISTS classes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,        -- e.g. CSE-A
    strength INTEGER DEFAULT 60,
    lab_batches INTEGER NOT NULL DEFAULT 3   -- a class splits into this many
                                              -- parallel batches for lab
                                              -- sessions (e.g. B1/B2/B3);
                                              -- theory lectures are unaffected
                                              -- and are attended by the whole class
);

CREATE TABLE IF NOT EXISTS subjects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    code TEXT,
    is_lab INTEGER NOT NULL DEFAULT 0,
    hours_per_week INTEGER NOT NULL DEFAULT 3,
    lab_block_length INTEGER NOT NULL DEFAULT 2   -- consecutive periods if is_lab
);

-- Relation: Teaches \u2286 F x S
CREATE TABLE IF NOT EXISTS faculty_subjects (
    faculty_id INTEGER NOT NULL REFERENCES faculty(id) ON DELETE CASCADE,
    subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    PRIMARY KEY (faculty_id, subject_id)
);

-- Relation: class studies subject, taught to that class
CREATE TABLE IF NOT EXISTS class_subjects (
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    faculty_id INTEGER NOT NULL REFERENCES faculty(id) ON DELETE CASCADE,
    PRIMARY KEY (class_id, subject_id)
);

-- Relation: Available \u2286 F x D x T  (rows present = UNAVAILABLE, simpler for admins to enter exceptions)
CREATE TABLE IF NOT EXISTS faculty_unavailability (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    faculty_id INTEGER NOT NULL REFERENCES faculty(id) ON DELETE CASCADE,
    day_index INTEGER NOT NULL,
    period_index INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS room_unavailability (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    day_index INTEGER NOT NULL,
    period_index INTEGER NOT NULL
);

-- Assignment \u2286 S x F x C x R x D x T   (the generated timetable)
-- ON DELETE CASCADE: deleting a faculty/subject/room/class that has already
-- been scheduled clears its rows from the CURRENT generated timetable
-- automatically, instead of SQLite refusing the delete outright (which
-- previously surfaced as an unhandled 500 error in the UI).
CREATE TABLE IF NOT EXISTS timetable (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    faculty_id INTEGER NOT NULL REFERENCES faculty(id) ON DELETE CASCADE,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    day_index INTEGER NOT NULL,
    period_index INTEGER NOT NULL,
    batch_label TEXT   -- e.g. 'Batch 1' for a lab session; NULL for theory
                        -- (theory lectures are attended by the whole class)
);

CREATE TABLE IF NOT EXISTS generation_log (
    run_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,        -- 'success' | 'partial' | 'failed'
    score REAL,
    penalty_breakdown TEXT,
    message TEXT
);

-- Cached conflict-graph vertices/edges + the colour (slot) each vertex was
-- assigned in the winning run, so the frontend can render an actual
-- graph-colouring visualisation without recomputing anything.
CREATE TABLE IF NOT EXISTS conflict_graph_cache (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    session_key INTEGER NOT NULL,
    class_name TEXT NOT NULL,
    subject_name TEXT NOT NULL,
    faculty_name TEXT NOT NULL,
    is_lab INTEGER NOT NULL,
    degree INTEGER NOT NULL,
    colour INTEGER NOT NULL,
    day_index INTEGER NOT NULL,
    period_index INTEGER NOT NULL,
    batch_label TEXT
);

CREATE TABLE IF NOT EXISTS conflict_graph_edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    a INTEGER NOT NULL,
    b INTEGER NOT NULL
);

-- Admin authentication
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'admin',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def _column_exists(conn, table, column):
    cols = [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]
    return column in cols


def _migrate_schema(conn):
    """Add columns introduced after a database was first created, so
    existing installs upgrade in place instead of needing a manual delete
    of schedulex.db. CREATE TABLE IF NOT EXISTS (used above) only creates
    missing TABLES, it does not add missing COLUMNS to a table that already
    exists - this function covers that gap."""
    if not _column_exists(conn, "classes", "lab_batches"):
        conn.execute("ALTER TABLE classes ADD COLUMN lab_batches INTEGER NOT NULL DEFAULT 3")
    if not _column_exists(conn, "timetable", "batch_label"):
        conn.execute("ALTER TABLE timetable ADD COLUMN batch_label TEXT")
    if not _column_exists(conn, "conflict_graph_cache", "batch_label"):
        conn.execute("ALTER TABLE conflict_graph_cache ADD COLUMN batch_label TEXT")
    if not _column_exists(conn, "rooms", "capacity"):
        conn.execute("ALTER TABLE rooms ADD COLUMN capacity INTEGER NOT NULL DEFAULT 60")
    conn.commit()


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(reset=False):
    if reset and os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    conn = get_conn()
    conn.executescript(SCHEMA)
    _migrate_schema(conn)
    cur = conn.execute("SELECT COUNT(*) c FROM config")
    if cur.fetchone()["c"] == 0:
        conn.execute(
            "INSERT INTO config (id, working_days, periods_per_day, "
            "max_lectures_per_day_per_class, max_consecutive_for_faculty) "
            "VALUES (1, 5, 6, 6, 3)"
        )
    cur = conn.execute("SELECT COUNT(*) c FROM days")
    if cur.fetchone()["c"] == 0:
        for i, name in enumerate(["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]):
            conn.execute("INSERT INTO days (name, day_index) VALUES (?,?)", (name, i))
    cur = conn.execute("SELECT COUNT(*) c FROM periods")
    if cur.fetchone()["c"] == 0:
        labels = ["08:00 - 09:00", "09:00 - 10:00", "10:00 - 11:00", "11:00 - 12:00", "12:00 - 13:00", "13:00 - 14:00"]
        for i, lab in enumerate(labels):
            conn.execute(
                "INSERT INTO periods (label, period_index, is_break) VALUES (?,?,0)",
                (lab, i),
            )
    conn.commit()
    conn.close()


def dict_rows(rows):
    return [dict(r) for r in rows]


if __name__ == "__main__":
    init_db()
    print("Database initialized at", DB_PATH)
