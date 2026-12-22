"""
ScheduleX - Flask backend API
Run with: python app.py   (serves API on :5000 and the frontend static files)
"""

import argparse
import os
from pathlib import Path
import secrets
import sqlite3

from flask import Flask, request, jsonify, send_from_directory, session, send_file, g
from werkzeug.exceptions import HTTPException

from sample_data import load_sample_data
from database import get_conn, dict_rows, init_db
import algorithm
import auth
import export as exportmod

FRONTEND_DIR = os.path.join(os.path.dirname(__file__), "..", "frontend")

app = Flask(__name__, static_folder=FRONTEND_DIR, static_url_path="")

app.config.update(DEBUG=False, SESSION_COOKIE_SAMESITE="Lax")

# Store the signing key outside the public frontend. Never commit this file.
_SECRET_PATH = Path(app.instance_path) / "secret.key"
_SECRET_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
if not _SECRET_PATH.exists():
    _SECRET_PATH.touch(mode=0o600, exist_ok=False)
    _SECRET_PATH.write_text(secrets.token_hex(32), encoding="ascii")
app.secret_key = _SECRET_PATH.read_text(encoding="ascii").strip()
if not app.secret_key:
    raise RuntimeError("Empty signing key. Remove backend/instance/secret.key and restart.")

# Schema setup needs no credentials. Only the local CLI can create the first account.
init_db()


def get_db():
    """Reuse a single SQLite connection throughout the current request."""
    if "db" not in g:
        g.db = get_conn()
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.errorhandler(sqlite3.IntegrityError)
def handle_integrity_error(e):
    return jsonify({
        "error": "This action conflicts with existing data (for example, "
                 "deleting something that's referenced by the current "
                 "generated timetable). Try regenerating the timetable "
                 "first, or removing the dependent links before deleting."
    }), 409


@app.errorhandler(Exception)
def handle_unexpected_error(e):
    if isinstance(e, HTTPException):
        return jsonify(error=e.description), e.code
    app.logger.exception("Unhandled error")
    return jsonify(error="The server could not complete the request."), 500


def ok(data=None, **kw):
    payload = data if data is not None else {}
    payload.update(kw)
    return jsonify(payload)


PUBLIC_WRITE_PATHS = {"/api/login"}


@app.before_request
def guard_mutations():
    """Any state-changing API call needs an authenticated admin session.
    GET requests (including all of / and the static frontend files) stay
    public so the timetable views can be shared/read freely."""
    if not request.path.startswith("/api/"):
        return
    if request.path in PUBLIC_WRITE_PATHS:
        return
    if request.method in ("POST", "PUT", "DELETE") and not session.get("user"):
        return jsonify({"error": "authentication required"}), 401


# ---------------------------------------------------------------- static ---
@app.route("/")
def index():
    return send_from_directory(FRONTEND_DIR, "index.html")


# ------------------------------------------------------------------ auth ---
@app.route("/api/login", methods=["POST"])
def login():
    b = request.get_json(force=True)
    user = auth.verify_login(b.get("username", ""), b.get("password", ""))
    if not user:
        return jsonify({"error": "invalid credentials"}), 401
    session.clear()
    session["user"] = user
    return ok(user=user)


@app.route("/api/logout", methods=["POST"])
def logout():
    session.clear()
    return ok(status="logged_out")


@app.route("/api/me")
def me():
    return ok(user=auth.current_user())


# ---------------------------------------------------------------- config ---
@app.route("/api/config", methods=["GET", "PUT"])
def config():
    conn = get_db()
    if request.method == "PUT":
        body = request.get_json(force=True)
        conn.execute(
            "UPDATE config SET working_days=?, periods_per_day=?, "
            "max_lectures_per_day_per_class=?, max_consecutive_for_faculty=? WHERE id=1",
            (body["working_days"], body["periods_per_day"],
             body["max_lectures_per_day_per_class"], body["max_consecutive_for_faculty"])
        )
        conn.commit()
    cfg = dict_rows(conn.execute("SELECT * FROM config WHERE id=1"))[0]
    days = dict_rows(conn.execute("SELECT * FROM days ORDER BY day_index"))
    periods = dict_rows(conn.execute("SELECT * FROM periods ORDER BY period_index"))
    return ok(config=cfg, days=days, periods=periods)


@app.route("/api/periods/<int:pid>", methods=["PUT"])
def period_update(pid):
    """Mark one period as a break (e.g. lunch) or turn it back into a normal
    period. Body: {"is_break": true/false}. A break period is the same period
    number on every day, and the generator never schedules anything in it."""
    conn = get_db()
    b = request.get_json(force=True)
    conn.execute("UPDATE periods SET is_break=? WHERE id=?", (int(bool(b.get("is_break"))), pid))
    conn.commit()
    return ok(updated=pid)


# --------------------------------------------------------------- faculty ---
@app.route("/api/faculty", methods=["GET", "POST"])
def faculty_list():
    conn = get_db()
    if request.method == "POST":
        b = request.get_json(force=True)
        cur = conn.execute("INSERT INTO faculty (name, max_load_per_week) VALUES (?,?)",
                            (b["name"], b.get("max_load_per_week", 20)))
        conn.commit()
        fid = cur.lastrowid
        return ok({"id": fid})
    # LEFT JOIN against the most recently generated timetable so the UI can
    # show each faculty member's ACTUAL assigned hours next to their weekly
    # cap, instead of the cap alone with no context for what it means.
    rows = dict_rows(conn.execute("""
        SELECT f.*, COALESCE(t.assigned_hours, 0) AS assigned_hours
        FROM faculty f
        LEFT JOIN (
            SELECT faculty_id, COUNT(*) AS assigned_hours FROM timetable GROUP BY faculty_id
        ) t ON t.faculty_id = f.id
        ORDER BY f.name
    """))
    return ok(faculty=rows)


@app.route("/api/faculty/<int:fid>", methods=["DELETE"])
def faculty_delete(fid):
    conn = get_db()
    conn.execute("DELETE FROM faculty WHERE id=?", (fid,))
    conn.commit()
    return ok(deleted=fid)


# --------------------------------------------------------------- subjects --
@app.route("/api/subjects", methods=["GET", "POST"])
def subjects_list():
    conn = get_db()
    if request.method == "POST":
        b = request.get_json(force=True)
        cur = conn.execute(
            "INSERT INTO subjects (name, code, is_lab, hours_per_week, lab_block_length) "
            "VALUES (?,?,?,?,?)",
            (b["name"], b.get("code", ""), int(bool(b.get("is_lab"))),
             b.get("hours_per_week", 3), b.get("lab_block_length", 2))
        )
        conn.commit()
        sid = cur.lastrowid
        return ok({"id": sid})
    rows = dict_rows(conn.execute("""
        SELECT s.*, COALESCE(t.scheduled_count, 0) AS scheduled_periods
        FROM subjects s
        LEFT JOIN (
            SELECT subject_id, COUNT(*) AS scheduled_count FROM timetable GROUP BY subject_id
        ) t ON t.subject_id = s.id
        ORDER BY s.name
    """))
    return ok(subjects=rows)


@app.route("/api/subjects/<int:sid>", methods=["DELETE"])
def subjects_delete(sid):
    conn = get_db()
    conn.execute("DELETE FROM subjects WHERE id=?", (sid,))
    conn.commit()
    return ok(deleted=sid)


# ---------------------------------------------------------------- rooms ---
@app.route("/api/rooms", methods=["GET", "POST"])
def rooms_list():
    conn = get_db()
    if request.method == "POST":
        b = request.get_json(force=True)
        cur = conn.execute("INSERT INTO rooms (name, room_type, capacity) VALUES (?,?,?)",
                            (b["name"], b.get("room_type", "lecture"),
                             int(b.get("capacity") or 60)))
        conn.commit()
        rid = cur.lastrowid
        return ok({"id": rid})
    rows = dict_rows(conn.execute("SELECT * FROM rooms ORDER BY name"))
    return ok(rooms=rows)


@app.route("/api/rooms/<int:rid>", methods=["DELETE"])
def rooms_delete(rid):
    conn = get_db()
    conn.execute("DELETE FROM rooms WHERE id=?", (rid,))
    conn.commit()
    return ok(deleted=rid)


# -------------------------------------------------------------- classes ---
@app.route("/api/classes", methods=["GET", "POST"])
def classes_list():
    conn = get_db()
    if request.method == "POST":
        b = request.get_json(force=True)
        cur = conn.execute("INSERT INTO classes (name, strength, lab_batches) VALUES (?,?,?)",
                            (b["name"], b.get("strength", 60), b.get("lab_batches", 3)))
        conn.commit()
        cid = cur.lastrowid
        return ok({"id": cid})
    rows = dict_rows(conn.execute("SELECT * FROM classes ORDER BY name"))
    return ok(classes=rows)


@app.route("/api/classes/<int:cid>", methods=["DELETE"])
def classes_delete(cid):
    conn = get_db()
    conn.execute("DELETE FROM classes WHERE id=?", (cid,))
    conn.commit()
    return ok(deleted=cid)


# --------------------------------------------------- class-subject-faculty -
@app.route("/api/class-subjects", methods=["GET", "POST"])
def class_subjects():
    conn = get_db()
    if request.method == "POST":
        b = request.get_json(force=True)
        conn.execute(
            "INSERT OR REPLACE INTO class_subjects (class_id, subject_id, faculty_id) VALUES (?,?,?)",
            (b["class_id"], b["subject_id"], b["faculty_id"])
        )
        conn.execute(
            "INSERT OR IGNORE INTO faculty_subjects (faculty_id, subject_id) VALUES (?,?)",
            (b["faculty_id"], b["subject_id"])
        )
        conn.commit()
        return ok(status="added")
    rows = dict_rows(conn.execute("""
        SELECT cs.class_id, c.name AS class_name, cs.subject_id, s.name AS subject_name,
               s.is_lab, s.hours_per_week, s.lab_block_length, c.lab_batches,
               cs.faculty_id, f.name AS faculty_name
        FROM class_subjects cs
        JOIN classes c ON c.id = cs.class_id
        JOIN subjects s ON s.id = cs.subject_id
        JOIN faculty f ON f.id = cs.faculty_id
        ORDER BY c.name, s.name
    """))
    # The dashboard and solver must agree on what counts as one session.
    for row in rows:
        batches, blocks, length = algorithm.session_layout(row)
        row["session_count"] = batches * blocks
        row["period_count"] = row["session_count"] * length
    return ok(class_subjects=rows,
              session_count=sum(r["session_count"] for r in rows),
              period_count=sum(r["period_count"] for r in rows))


@app.route("/api/class-subjects", methods=["DELETE"])
def class_subjects_delete():
    b = request.get_json(force=True)
    conn = get_db()
    conn.execute("DELETE FROM class_subjects WHERE class_id=? AND subject_id=?",
                 (b["class_id"], b["subject_id"]))
    conn.commit()
    return ok(status="deleted")


# ---------------------------------------------------------- availability ---
@app.route("/api/faculty-unavailability", methods=["GET", "POST", "DELETE"])
def faculty_unavailability():
    conn = get_db()
    if request.method == "POST":
        b = request.get_json(force=True)
        conn.execute(
            "INSERT INTO faculty_unavailability (faculty_id, day_index, period_index) VALUES (?,?,?)",
            (b["faculty_id"], b["day_index"], b["period_index"])
        )
        conn.commit()
        return ok(status="added")
    if request.method == "DELETE":
        b = request.get_json(force=True)
        conn.execute(
            "DELETE FROM faculty_unavailability WHERE faculty_id=? AND day_index=? AND period_index=?",
            (b["faculty_id"], b["day_index"], b["period_index"])
        )
        conn.commit()
        return ok(status="deleted")
    rows = dict_rows(conn.execute("""
        SELECT fu.*, f.name AS faculty_name FROM faculty_unavailability fu
        JOIN faculty f ON f.id = fu.faculty_id
    """))
    return ok(unavailability=rows)


@app.route("/api/room-unavailability", methods=["GET", "POST", "DELETE"])
def room_unavailability():
    conn = get_db()
    if request.method == "POST":
        b = request.get_json(force=True)
        conn.execute(
            "INSERT INTO room_unavailability (room_id, day_index, period_index) VALUES (?,?,?)",
            (b["room_id"], b["day_index"], b["period_index"])
        )
        conn.commit()
        return ok(status="added")
    if request.method == "DELETE":
        b = request.get_json(force=True)
        conn.execute(
            "DELETE FROM room_unavailability WHERE room_id=? AND day_index=? AND period_index=?",
            (b["room_id"], b["day_index"], b["period_index"])
        )
        conn.commit()
        return ok(status="deleted")
    rows = dict_rows(conn.execute("""
        SELECT ru.*, r.name AS room_name FROM room_unavailability ru
        JOIN rooms r ON r.id = ru.room_id
    """))
    return ok(unavailability=rows)


# ------------------------------------------------------------- generate ---
@app.route("/api/generate", methods=["POST"])
def generate():
    """Genetic-algorithm-driven generation with local-search refinement
    (default, recommended - best overall quality)."""
    body = request.get_json(silent=True) or {}
    population_size = int(body.get("population_size", 24))
    generations = int(body.get("generations", 18))
    time_budget = float(body.get("time_budget_seconds", 8))
    refine_seconds = float(body.get("refine_seconds", 4))
    result = algorithm.generate_timetable_ga(
        population_size=population_size, generations=generations,
        time_budget_seconds=time_budget, refine_seconds=refine_seconds)
    return ok(result)


@app.route("/api/generate/backtracking", methods=["POST"])
def generate_backtracking():
    """Run the backtracking baseline with a bounded number of restarts."""
    body = request.get_json(silent=True) or {}
    max_attempts = int(body.get("max_attempts", 25))
    time_budget = float(body.get("time_budget_seconds", 8))
    result = algorithm.generate_timetable(max_attempts=max_attempts, time_budget_seconds=time_budget)
    return ok(result)


@app.route("/api/conflict-graph")
def conflict_graph():
    conn = get_db()
    nodes = dict_rows(conn.execute("""
        SELECT * FROM conflict_graph_cache
        WHERE run_id = (SELECT run_id FROM generation_log WHERE status='success' ORDER BY created_at DESC LIMIT 1)
    """))
    edges = dict_rows(conn.execute("""
        SELECT a, b FROM conflict_graph_edges
        WHERE run_id = (SELECT run_id FROM generation_log WHERE status='success' ORDER BY created_at DESC LIMIT 1)
    """))
    return ok(nodes=nodes, edges=edges)


# --------------------------------------------------------------- export ---
@app.route("/api/export/<fmt>/<mode>/<int:entity_id>")
def export_timetable(fmt, mode, entity_id):
    conn = get_db()
    cfg = dict_rows(conn.execute("SELECT * FROM config WHERE id=1"))[0]
    days = dict_rows(conn.execute("SELECT * FROM days ORDER BY day_index"))
    periods = dict_rows(conn.execute("SELECT * FROM periods ORDER BY period_index"))

    if mode == "class":
        entity = conn.execute("SELECT name FROM classes WHERE id=?", (entity_id,)).fetchone()
        rows = dict_rows(conn.execute("""
            SELECT t.day_index, t.period_index, t.batch_label,
                   CASE WHEN s.code IS NOT NULL AND s.code != '' THEN s.code || ' - ' || s.name ELSE s.name END AS subject_name,
                   s.is_lab,
                   f.name || ' - ' || r.name || CASE WHEN t.batch_label IS NOT NULL THEN ' (' || t.batch_label || ')' ELSE '' END AS label
            FROM timetable t JOIN subjects s ON s.id=t.subject_id
            JOIN faculty f ON f.id=t.faculty_id JOIN rooms r ON r.id=t.room_id
            WHERE t.class_id=?""", (entity_id,)))
    elif mode == "faculty":
        entity = conn.execute("SELECT name FROM faculty WHERE id=?", (entity_id,)).fetchone()
        rows = dict_rows(conn.execute("""
            SELECT t.day_index, t.period_index, t.batch_label,
                   CASE WHEN s.code IS NOT NULL AND s.code != '' THEN s.code || ' - ' || s.name ELSE s.name END AS subject_name,
                   s.is_lab,
                   c.name || ' - ' || r.name || CASE WHEN t.batch_label IS NOT NULL THEN ' (' || t.batch_label || ')' ELSE '' END AS label
            FROM timetable t JOIN subjects s ON s.id=t.subject_id
            JOIN classes c ON c.id=t.class_id JOIN rooms r ON r.id=t.room_id
            WHERE t.faculty_id=?""", (entity_id,)))
    else:
        entity = conn.execute("SELECT name FROM rooms WHERE id=?", (entity_id,)).fetchone()
        rows = dict_rows(conn.execute("""
            SELECT t.day_index, t.period_index, t.batch_label,
                   CASE WHEN s.code IS NOT NULL AND s.code != '' THEN s.code || ' - ' || s.name ELSE s.name END AS subject_name,
                   s.is_lab,
                   c.name || ' - ' || f.name || CASE WHEN t.batch_label IS NOT NULL THEN ' (' || t.batch_label || ')' ELSE '' END AS label
            FROM timetable t JOIN subjects s ON s.id=t.subject_id
            JOIN classes c ON c.id=t.class_id JOIN faculty f ON f.id=t.faculty_id
            WHERE t.room_id=?""", (entity_id,)))

    title = f"{mode.capitalize()} timetable - {entity['name'] if entity else entity_id}"
    if fmt == "pdf":
        buf = exportmod.build_pdf(title, rows, days, periods)
        return send_file(buf, mimetype="application/pdf", as_attachment=True,
                          download_name=f"schedulex_{mode}_{entity_id}.pdf")
    elif fmt == "xlsx":
        buf = exportmod.build_xlsx(title, rows, days, periods)
        return send_file(buf, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                          as_attachment=True, download_name=f"schedulex_{mode}_{entity_id}.xlsx")
    return jsonify({"error": "unsupported format"}), 400


@app.route("/api/timetable/class/<int:cid>")
def timetable_class(cid):
    conn = get_db()
    rows = dict_rows(conn.execute("""
        SELECT t.*, s.name AS subject_name, s.code AS subject_code, s.is_lab,
               f.name AS faculty_name, r.name AS room_name
        FROM timetable t
        JOIN subjects s ON s.id = t.subject_id
        JOIN faculty f ON f.id = t.faculty_id
        JOIN rooms r ON r.id = t.room_id
        WHERE t.class_id = ?
        ORDER BY t.day_index, t.period_index
    """, (cid,)))
    return ok(timetable=rows)


@app.route("/api/timetable/faculty/<int:fid>")
def timetable_faculty(fid):
    conn = get_db()
    rows = dict_rows(conn.execute("""
        SELECT t.*, s.name AS subject_name, s.code AS subject_code, s.is_lab,
               c.name AS class_name, r.name AS room_name
        FROM timetable t
        JOIN subjects s ON s.id = t.subject_id
        JOIN classes c ON c.id = t.class_id
        JOIN rooms r ON r.id = t.room_id
        WHERE t.faculty_id = ?
        ORDER BY t.day_index, t.period_index
    """, (fid,)))
    return ok(timetable=rows)


@app.route("/api/timetable/room/<int:rid>")
def timetable_room(rid):
    conn = get_db()
    rows = dict_rows(conn.execute("""
        SELECT t.*, s.name AS subject_name, s.code AS subject_code, s.is_lab,
               c.name AS class_name, f.name AS faculty_name
        FROM timetable t
        JOIN subjects s ON s.id = t.subject_id
        JOIN classes c ON c.id = t.class_id
        JOIN faculty f ON f.id = t.faculty_id
        WHERE t.room_id = ?
        ORDER BY t.day_index, t.period_index
    """, (rid,)))
    return ok(timetable=rows)


@app.route("/api/timetable/all")
def timetable_all():
    conn = get_db()
    rows = dict_rows(conn.execute("""
        SELECT t.*, s.name AS subject_name, s.code AS subject_code, s.is_lab,
               c.name AS class_name, f.name AS faculty_name, r.name AS room_name
        FROM timetable t
        JOIN subjects s ON s.id = t.subject_id
        JOIN classes c ON c.id = t.class_id
        JOIN faculty f ON f.id = t.faculty_id
        JOIN rooms r ON r.id = t.room_id
        ORDER BY c.name, t.day_index, t.period_index
    """))
    log = dict_rows(conn.execute("SELECT * FROM generation_log ORDER BY created_at DESC LIMIT 1"))
    return ok(timetable=rows, last_run=(log[0] if log else None))


@app.route("/api/analytics/workload")
def analytics_workload():
    """Per-faculty lecture count per day for the latest generated timetable
    - powers the workload balance chart on the dashboard."""
    conn = get_db()
    rows = dict_rows(conn.execute("""
        SELECT f.id AS faculty_id, f.name AS faculty_name, t.day_index, COUNT(*) AS lecture_count
        FROM timetable t JOIN faculty f ON f.id = t.faculty_id
        GROUP BY f.id, t.day_index
        ORDER BY f.name, t.day_index
    """))
    days = dict_rows(conn.execute("SELECT * FROM days ORDER BY day_index"))
    return ok(workload=rows, days=days)


@app.route("/api/import/csv", methods=["POST"])
def import_csv():
    """
    Bulk-import faculty / subjects / rooms / classes from CSV text.
    Body: { "entity": "faculty"|"subjects"|"rooms"|"classes", "csv": "<raw csv text>" }
    Expected headers per entity:
      faculty : name,max_load_per_week
      subjects: name,code,is_lab,hours_per_week,lab_block_length
      rooms   : name,room_type,capacity
      classes : name,strength
    Blank/missing optional columns fall back to sensible defaults. Returns a
    per-row report so partial failures (e.g. a duplicate name) are visible
    instead of silently dropped.
    """
    import csv
    import io as _io

    body = request.get_json(force=True)
    entity = body.get("entity")
    raw = body.get("csv", "")
    if entity not in ("faculty", "subjects", "rooms", "classes"):
        return jsonify({"error": "entity must be one of faculty, subjects, rooms, classes"}), 400

    reader = csv.DictReader(_io.StringIO(raw))
    conn = get_db()
    inserted, errors = 0, []

    for i, row in enumerate(reader, start=2):  # row 1 is the header
        row = {k.strip(): (v.strip() if v else v) for k, v in row.items() if k}
        try:
            if entity == "faculty":
                if not row.get("name"):
                    raise ValueError("missing name")
                conn.execute("INSERT INTO faculty (name, max_load_per_week) VALUES (?,?)",
                             (row["name"], int(row.get("max_load_per_week") or 20)))
            elif entity == "subjects":
                if not row.get("name"):
                    raise ValueError("missing name")
                is_lab = str(row.get("is_lab", "")).strip().lower() in ("1", "true", "yes", "y")
                conn.execute(
                    "INSERT INTO subjects (name, code, is_lab, hours_per_week, lab_block_length) VALUES (?,?,?,?,?)",
                    (row["name"], row.get("code", ""), int(is_lab),
                     int(row.get("hours_per_week") or 3), int(row.get("lab_block_length") or 2))
                )
            elif entity == "rooms":
                if not row.get("name"):
                    raise ValueError("missing name")
                room_type = row.get("room_type", "lecture") or "lecture"
                if room_type not in ("lecture", "lab"):
                    room_type = "lecture"
                conn.execute("INSERT INTO rooms (name, room_type, capacity) VALUES (?,?,?)",
                             (row["name"], room_type, int(row.get("capacity") or 60)))
            elif entity == "classes":
                if not row.get("name"):
                    raise ValueError("missing name")
                conn.execute("INSERT INTO classes (name, strength) VALUES (?,?)",
                             (row["name"], int(row.get("strength") or 60)))
            inserted += 1
        except Exception as e:
            errors.append({"row": i, "data": row, "error": str(e)})

    conn.commit()
    return ok(inserted=inserted, failed=len(errors), errors=errors)


@app.route("/api/seed-sample", methods=["POST"])
def seed_sample():
    """Require explicit consent even if the request originates outside the UI."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or body.get("confirm_replace") is not True:
        return jsonify(error="Confirm replacement of the current data first."), 409
    with get_db() as conn:
        load_sample_data(conn)
    return ok(status="seeded")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run ScheduleX locally.")
    parser.add_argument("--reset-password", action="store_true",
                        help="Change an administrator password and exit.")
    args = parser.parse_args()
    try:
        auth.configure_admin(reset_password=args.reset_password)
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("Setup cancelled. Run this command in an interactive terminal.")
    if args.reset_password:
        # Invalidate existing signed cookies on the next launch.
        _SECRET_PATH.write_text(secrets.token_hex(32), encoding="ascii")
    else:
        app.run(host="127.0.0.1", port=5000, debug=False)
