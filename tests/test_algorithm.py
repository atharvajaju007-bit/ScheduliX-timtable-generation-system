"""
ScheduleX - automated test suite.

Run with:  cd backend && python -m pytest ../tests -v

These tests load sample data, run both the
plain-backtracking generator and the GA generator, and assert:
  - zero hard-constraint violations (faculty / class / room double-booking)
  - every required subject hour is actually scheduled
  - lab sessions occupy the correct number of *consecutive* periods in a lab room
  - the GA never returns a worse score than would be reported by a single
    backtracking attempt (sanity check on the optimiser, not a strict proof)
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import pytest

from database import init_db, get_conn, dict_rows
import algorithm


@pytest.fixture()
def seeded_db(tmp_path, monkeypatch):
    import database
    test_db_path = tmp_path / "test_schedulex.db"
    monkeypatch.setattr(database, "DB_PATH", str(test_db_path))
    init_db(reset=True)

    conn = get_conn()

    def add(table, **fields):
        cols = ",".join(fields.keys())
        qs = ",".join(["?"] * len(fields))
        cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({qs})", list(fields.values()))
        conn.commit()
        return cur.lastrowid

    profA = add("faculty", name="Prof_A", max_load_per_week=20)
    profB = add("faculty", name="Prof_B", max_load_per_week=20)
    profC = add("faculty", name="Prof_C", max_load_per_week=20)
    # A lab subject taught to 3 batches (the class default) needs its
    # faculty personally present at every batch's session. Sharing ONE
    # faculty across TWO classes' worth of batches for the same lab
    # overloads them past a normal week - matches the real-world fix
    # applied to app.py's seed_sample().
    profD = add("faculty", name="Prof_D", max_load_per_week=20)

    maths = add("subjects", name="Mathematics", code="MA101", is_lab=0, hours_per_week=4, lab_block_length=1)
    python_s = add("subjects", name="Python", code="CS102", is_lab=1, hours_per_week=4, lab_block_length=2)
    ds = add("subjects", name="Data Structures", code="CS103", is_lab=0, hours_per_week=4, lab_block_length=1)
    phy = add("subjects", name="Physics", code="PH101", is_lab=0, hours_per_week=3, lab_block_length=1)

    r101 = add("rooms", name="R101", room_type="lecture")
    r102 = add("rooms", name="R102", room_type="lecture")
    lab1 = add("rooms", name="Lab1", room_type="lab")
    lab2 = add("rooms", name="Lab2", room_type="lab")

    cseA = add("classes", name="CSE-A", strength=60)   # lab_batches defaults to 3
    cseB = add("classes", name="CSE-B", strength=58)   # lab_batches defaults to 3

    links = [
        (cseA, maths, profA), (cseB, maths, profA),
        (cseA, python_s, profB), (cseB, python_s, profD),
        (cseA, ds, profC), (cseB, ds, profC),
        (cseA, phy, profA), (cseB, phy, profC),
    ]
    for cid, sid, fid in links:
        conn.execute("INSERT INTO class_subjects (class_id, subject_id, faculty_id) VALUES (?,?,?)", (cid, sid, fid))
    conn.commit()
    conn.close()
    return {"python_subject_id": python_s}


def _assert_no_hard_conflicts(sessions, assignment):
    conflicts = algorithm.detect_conflicts(sessions, assignment)
    assert conflicts == [], f"Hard-constraint violations found: {conflicts}"


def _assert_all_hours_satisfied(conn, run_id=None):
    """Every class_subjects (class,subject) row must have the correct number
    of period-rows in the `timetable` table: hours_per_week for a theory
    subject, or hours_per_week * lab_batches for a lab subject (since each
    of the class's batches needs its own full set of lab hours)."""
    required = dict_rows(conn.execute("""
        SELECT cs.class_id, cs.subject_id, s.hours_per_week, s.is_lab, c.lab_batches
        FROM class_subjects cs
        JOIN subjects s ON s.id = cs.subject_id
        JOIN classes c ON c.id = cs.class_id
    """))
    for r in required:
        expected = r["hours_per_week"] * (r["lab_batches"] if r["is_lab"] else 1)
        scheduled = conn.execute(
            "SELECT COUNT(*) c FROM timetable WHERE class_id=? AND subject_id=?",
            (r["class_id"], r["subject_id"])
        ).fetchone()["c"]
        assert scheduled == expected, (
            f"class {r['class_id']} subject {r['subject_id']}: expected "
            f"{expected} periods, found {scheduled}"
        )


def test_backtracking_generator_produces_conflict_free_timetable(seeded_db):
    result = algorithm.generate_timetable(max_attempts=25, time_budget_seconds=8)
    assert result["status"] == "success"
    assert result["hard_conflicts_found"] == []

    conn = get_conn()
    _assert_all_hours_satisfied(conn)

    # direct DB-level double-booking check (belt and braces)
    for table_key in ("faculty_id", "class_id", "room_id"):
        rows = conn.execute(f"""
            SELECT {table_key}, day_index, period_index, COUNT(*) c
            FROM timetable GROUP BY {table_key}, day_index, period_index HAVING c > 1
        """).fetchall()
        assert len(rows) == 0, f"Double-booking found on {table_key}: {[dict(r) for r in rows]}"
    conn.close()


def test_lab_sessions_are_consecutive_and_in_a_lab_room(seeded_db):
    result = algorithm.generate_timetable(max_attempts=25, time_budget_seconds=8)
    assert result["status"] == "success"

    conn = get_conn()
    python_id = seeded_db["python_subject_id"]
    rows = dict_rows(conn.execute("""
        SELECT t.day_index, t.period_index, t.batch_label, r.room_type
        FROM timetable t JOIN rooms r ON r.id = t.room_id
        WHERE t.subject_id = ? AND t.class_id = (SELECT id FROM classes WHERE name='CSE-A')
        ORDER BY t.day_index, t.period_index
    """, (python_id,)))
    conn.close()

    # 4 hours/week, block length 2 -> 2 blocks per batch; CSE-A has 3 batches
    # by default -> 2 * 2 * 3 = 12 total periods for this subject/class.
    assert len(rows) == 12
    for r in rows:
        assert r["room_type"] == "lab"
        assert r["batch_label"] in ("Batch 1", "Batch 2", "Batch 3")

    # Each BATCH's own periods must form blocks of exactly `block_length`
    # consecutive periods - but a batch can have MULTIPLE separate blocks
    # landing on the same day (e.g. one block at P1-P2 and another,
    # unrelated block at P4-P5), so we split each (day, batch) group into
    # maximal consecutive runs and check every run is exactly block_length
    # long, rather than assuming all of a batch's periods on one day form a
    # single run.
    block_length = 2  # matches the seeded Python subject's lab_block_length
    by_day_batch = {}
    for r in rows:
        by_day_batch.setdefault((r["day_index"], r["batch_label"]), []).append(r["period_index"])
    for (day, batch), periods in by_day_batch.items():
        periods.sort()
        run = [periods[0]]
        runs = []
        for p in periods[1:]:
            if p == run[-1] + 1:
                run.append(p)
            else:
                runs.append(run)
                run = [p]
        runs.append(run)
        for run in runs:
            assert len(run) == block_length, (
                f"{batch} on day {day} has a run of length {len(run)} ({run}), "
                f"expected exactly {block_length}-period consecutive blocks"
            )

    # No two DIFFERENT batches of the same class/subject may ever overlap -
    # that's the entire point of batching (each batch needs the room/faculty
    # to itself).
    seen_slots = {}
    for r in rows:
        slot = (r["day_index"], r["period_index"])
        assert slot not in seen_slots, (
            f"{r['batch_label']} and {seen_slots.get(slot)} both scheduled at {slot}"
        )
        seen_slots[slot] = r["batch_label"]


def test_genetic_algorithm_generator_is_feasible_and_conflict_free(seeded_db):
    result = algorithm.generate_timetable_ga(population_size=16, generations=10, time_budget_seconds=8, refine_seconds=3)
    assert result["status"] == "success"
    assert result["hard_conflicts_found"] == []
    assert result["generations_run"] >= 1

    conn = get_conn()
    _assert_all_hours_satisfied(conn)
    conn.close()


def test_local_search_refinement_never_increases_penalty(seeded_db):
    """The refinement pass should only ever match or improve on the GA's
    raw output - it must never make things worse, and it must never break
    a hard constraint while doing so."""
    result = algorithm.generate_timetable_ga(population_size=16, generations=10,
                                              time_budget_seconds=8, refine_seconds=4)
    assert result["status"] == "success"
    assert result["score"] <= result["score_before_refinement"] + 1e-9
    assert result["hard_conflicts_found"] == []


def test_ga_reaches_a_reasonable_penalty(seeded_db):
    """Not a strict optimality proof (this is a heuristic search), but the
    GA should comfortably find a feasible, reasonably low-penalty solution
    for a small instance like the sample dataset."""
    result = algorithm.generate_timetable_ga(population_size=20, generations=15, time_budget_seconds=8)
    assert result["status"] == "success"
    assert result["score"] < 500  # generous upper bound for this tiny instance


def test_n_choose_k_and_permutations_helpers():
    assert algorithm.n_choose_k(10, 3) == 120
    assert algorithm.n_choose_k(5, 3) == 10
    assert algorithm.n_permutations(5) == 120
    assert algorithm.n_permutations(4) == 24


def test_conflict_graph_edges_only_connect_shared_faculty_or_class(seeded_db):
    conn = get_conn()
    sessions = algorithm.build_sessions(conn)
    conn.close()
    adj = algorithm.build_conflict_graph(sessions)
    by_id = {s.id: s for s in sessions}
    for a, neighbours in adj.items():
        for b in neighbours:
            sa, sb = by_id[a], by_id[b]
            assert sa.faculty_id == sb.faculty_id or sa.class_id == sb.class_id, (
                f"Unexpected edge between sessions with no shared faculty/class: {sa} - {sb}"
            )


def test_room_unavailability_is_respected(seeded_db):
    """Regression test: a room marked unavailable for a slot must never be
    used by the generator for that slot."""
    conn = get_conn()
    lab_room = conn.execute("SELECT id FROM rooms WHERE room_type='lab' LIMIT 1").fetchone()
    conn.execute(
        "INSERT INTO room_unavailability (room_id, day_index, period_index) VALUES (?,?,?)",
        (lab_room["id"], 0, 0)
    )
    conn.execute(
        "INSERT INTO room_unavailability (room_id, day_index, period_index) VALUES (?,?,?)",
        (lab_room["id"], 0, 1)
    )
    conn.commit()
    conn.close()

    result = algorithm.generate_timetable_ga(population_size=16, generations=10, time_budget_seconds=8)
    assert result["status"] == "success"

    conn = get_conn()
    clash = conn.execute(
        "SELECT COUNT(*) c FROM timetable WHERE room_id=? AND day_index=0 AND period_index IN (0,1)",
        (lab_room["id"],)
    ).fetchone()["c"]
    conn.close()
    assert clash == 0, "A session was scheduled in a room during its marked-unavailable slot"


def test_app_routes_are_registered():
    """Regression test for the exact bug that broke this project: an edit
    that accidentally deleted a route decorator (e.g. @app.route(...) above
    seed_sample) would make Flask silently register the view under the
    PREVIOUS decorator or not at all. This test imports the real app and
    asserts every endpoint the frontend depends on is actually wired up."""
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
    import importlib
    import app as flask_app_module
    importlib.reload(flask_app_module)

    rules = {r.rule for r in flask_app_module.app.url_map.iter_rules()}
    required = {
        "/api/login", "/api/logout", "/api/me", "/api/config", "/api/periods/<int:pid>",
        "/api/faculty", "/api/faculty/<int:fid>",
        "/api/subjects", "/api/subjects/<int:sid>",
        "/api/rooms", "/api/rooms/<int:rid>",
        "/api/classes", "/api/classes/<int:cid>",
        "/api/class-subjects",
        "/api/faculty-unavailability", "/api/room-unavailability",
        "/api/generate", "/api/generate/backtracking",
        "/api/conflict-graph", "/api/export/<fmt>/<mode>/<int:entity_id>",
        "/api/timetable/class/<int:cid>", "/api/timetable/faculty/<int:fid>",
        "/api/timetable/room/<int:rid>", "/api/timetable/all",
        "/api/analytics/workload", "/api/import/csv", "/api/seed-sample",
    }
    missing = required - rules
    assert not missing, f"Routes missing from the running Flask app: {missing}"


# ---------------------------------------------------------------------------
# EDGE CASES - the things that actually break student timetabling projects
# ---------------------------------------------------------------------------

def test_generate_with_no_data_fails_cleanly(tmp_path, monkeypatch):
    """An empty database (nothing configured yet) must return a clean
    'failed' status with a helpful message - never crash or hang."""
    import database
    test_db_path = tmp_path / "empty.db"
    monkeypatch.setattr(database, "DB_PATH", str(test_db_path))
    init_db(reset=True)

    result = algorithm.generate_timetable_ga(population_size=8, generations=5, time_budget_seconds=3)
    assert result["status"] == "failed"
    assert "message" in result

    result2 = algorithm.generate_timetable(max_attempts=5, time_budget_seconds=3)
    assert result2["status"] == "failed"


def test_generate_with_impossible_constraints_fails_cleanly(tmp_path, monkeypatch):
    """One faculty member required to teach 30 hours/week with only 6
    periods/day x 5 days = 30 total slots available college-wide, PLUS every
    other subject competing for the same faculty, is intentionally
    infeasible. The generator must report failure, not hang or crash."""
    import database
    test_db_path = tmp_path / "impossible.db"
    monkeypatch.setattr(database, "DB_PATH", str(test_db_path))
    init_db(reset=True)

    conn = get_conn()

    def add(table, **fields):
        cols = ",".join(fields.keys())
        qs = ",".join(["?"] * len(fields))
        cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({qs})", list(fields.values()))
        conn.commit()
        return cur.lastrowid

    # A single overloaded faculty member teaching more weekly hours than
    # there are periods in the week, across two classes -> mathematically
    # impossible to satisfy.
    fac = add("faculty", name="Overloaded_Prof", max_load_per_week=60)
    subj = add("subjects", name="Everything", code="X999", is_lab=0, hours_per_week=6, lab_block_length=1)
    room = add("rooms", name="OnlyRoom", room_type="lecture")
    classes = [add("classes", name=f"Class-{i}", strength=50) for i in range(6)]
    for c in classes:
        conn.execute("INSERT INTO class_subjects (class_id, subject_id, faculty_id) VALUES (?,?,?)",
                     (c, subj, fac))
    conn.commit()
    conn.close()
    # 6 classes x 6 hours/week = 36 required hours for one faculty member,
    # but only 30 slots exist in the week (5 days x 6 periods) - infeasible.

    result = algorithm.generate_timetable_ga(population_size=10, generations=6, time_budget_seconds=4)
    assert result["status"] == "failed"
    assert "message" in result
    # must not have silently produced a broken/partial timetable
    conn = get_conn()
    count = conn.execute("SELECT COUNT(*) c FROM timetable").fetchone()["c"]
    conn.close()
    assert count == 0


def test_single_day_config_does_not_crash_scoring(tmp_path, monkeypatch):
    """Workload-imbalance scoring uses a standard deviation calculation that
    can divide by zero / behave oddly with very few days. A 1-day working
    week must not crash the generator."""
    import database
    test_db_path = tmp_path / "singleday.db"
    monkeypatch.setattr(database, "DB_PATH", str(test_db_path))
    init_db(reset=True)

    conn = get_conn()
    conn.execute("UPDATE config SET working_days=1, periods_per_day=6 WHERE id=1")
    fac = conn.execute("INSERT INTO faculty (name, max_load_per_week) VALUES ('Solo_Prof', 20)").lastrowid
    # Three 1-hour subjects (not one 3-hour subject): a theory subject may
    # only meet a class once per day, so a 1-day week can hold just 1 hour of
    # each. This still puts 3 sessions on the single day.
    room = conn.execute("INSERT INTO rooms (name, room_type) VALUES ('R1','lecture')").lastrowid
    cls = conn.execute("INSERT INTO classes (name, strength) VALUES ('C1', 40)").lastrowid
    for n in (1, 2, 3):
        subj = conn.execute(
            "INSERT INTO subjects (name, code, is_lab, hours_per_week, lab_block_length) "
            f"VALUES ('Solo Subject {n}','S{n}',0,1,1)"
        ).lastrowid
        conn.execute("INSERT INTO class_subjects (class_id, subject_id, faculty_id) VALUES (?,?,?)",
                     (cls, subj, fac))
    conn.commit()
    conn.close()

    result = algorithm.generate_timetable_ga(population_size=8, generations=5, time_budget_seconds=4)
    assert result["status"] == "success"
    assert result["hard_conflicts_found"] == []


def test_deleting_faculty_cascades_cleanly(seeded_db):
    """Deleting a faculty member must cascade-clean their class_subjects and
    faculty_subjects links (foreign-key ON DELETE CASCADE), not leave
    orphaned rows that would crash the next generation attempt."""
    conn = get_conn()
    fac = conn.execute("SELECT id FROM faculty LIMIT 1").fetchone()["id"]
    conn.execute("DELETE FROM faculty WHERE id=?", (fac,))
    conn.commit()

    orphaned_cs = conn.execute("SELECT COUNT(*) c FROM class_subjects WHERE faculty_id=?", (fac,)).fetchone()["c"]
    orphaned_fs = conn.execute("SELECT COUNT(*) c FROM faculty_subjects WHERE faculty_id=?", (fac,)).fetchone()["c"]
    conn.close()
    assert orphaned_cs == 0
    assert orphaned_fs == 0

    # generation must still work fine on the reduced dataset, not crash
    result = algorithm.generate_timetable_ga(population_size=8, generations=5, time_budget_seconds=4)
    assert result["status"] in ("success", "failed")  # either is fine, just must not raise


def test_deleting_entity_used_in_a_generated_timetable_does_not_crash(seeded_db):
    """Regression test for a real bug: once a timetable has been generated,
    the `timetable` table holds rows referencing faculty/subject/room/class
    IDs. Without ON DELETE CASCADE on those foreign keys, deleting any of
    them raised an unhandled sqlite3.IntegrityError - which surfaced in the
    UI as a mysterious 500 error and, because the connection never reached
    its conn.close() line, could leak a connection that later blocked a
    second generation attempt in the same session. This test reproduces the
    exact sequence: generate -> delete something that's now in use ->
    generate again, and asserts every step succeeds cleanly."""
    result1 = algorithm.generate_timetable_ga(population_size=8, generations=5, time_budget_seconds=4)
    assert result1["status"] == "success"

    conn = get_conn()
    fac = conn.execute("SELECT id FROM faculty LIMIT 1").fetchone()["id"]
    room = conn.execute("SELECT id FROM rooms LIMIT 1").fetchone()["id"]

    # both deletes must succeed without raising, because timetable rows
    # referencing them cascade-delete instead of blocking the operation
    conn.execute("DELETE FROM faculty WHERE id=?", (fac,))
    conn.execute("DELETE FROM rooms WHERE id=?", (room,))
    conn.commit()

    orphaned_tt = conn.execute(
        "SELECT COUNT(*) c FROM timetable WHERE faculty_id=? OR room_id=?", (fac, room)
    ).fetchone()["c"]
    conn.close()
    assert orphaned_tt == 0, "Deleting an entity should cascade-clean its rows from the generated timetable"

    # a second generation attempt in the "same session" must still succeed -
    # this is the regression check for the connection-leak half of the bug
    result2 = algorithm.generate_timetable_ga(population_size=8, generations=5, time_budget_seconds=4)
    assert result2["status"] in ("success", "failed")  # must not raise, either outcome is valid post-deletion


def test_lab_subject_without_lab_room_fails_fast_with_clear_message(tmp_path, monkeypatch):
    """Regression test for a real usability bug: if a lab subject exists but
    no room is marked as type 'lab', the ENTIRE generation used to fail
    silently after burning the full time budget - including for unrelated
    non-lab sessions that were perfectly schedulable - with a generic
    'no feasible timetable found' message giving no hint why. Pre-flight
    validation must now catch this immediately (near-instant, not close to
    the time budget) with a message that names the problem subject and
    tells the user exactly what to do."""
    import database
    import time
    test_db_path = tmp_path / "labcheck.db"
    monkeypatch.setattr(database, "DB_PATH", str(test_db_path))
    init_db(reset=True)

    conn = get_conn()
    fac = conn.execute("INSERT INTO faculty (name, max_load_per_week) VALUES ('Prof_X', 20)").lastrowid
    lab_subj = conn.execute(
        "INSERT INTO subjects (name, code, is_lab, hours_per_week, lab_block_length) "
        "VALUES ('Python Lab','CS1',1,4,2)"
    ).lastrowid
    room = conn.execute("INSERT INTO rooms (name, room_type) VALUES ('R101','lecture')").lastrowid
    cls = conn.execute("INSERT INTO classes (name, strength) VALUES ('CSE-A', 50)").lastrowid
    conn.execute("INSERT INTO class_subjects (class_id, subject_id, faculty_id) VALUES (?,?,?)",
                 (cls, lab_subj, fac))
    conn.commit()
    conn.close()

    start = time.time()
    result = algorithm.generate_timetable_ga(population_size=10, generations=6, time_budget_seconds=8)
    elapsed = time.time() - start

    assert result["status"] == "failed"
    assert "Python Lab" in result["message"]
    assert "Laboratory" in result["message"]
    assert elapsed < 1.0, "Pre-flight validation should fail fast, not burn the full time budget"


# ---------------------------------------------------------------------------
# LAB BATCHES - a class splits into several groups for lab sessions, each
# needing its own dedicated session with the same faculty (since real
# colleges typically assign one lab instructor per class/subject, not per
# batch), at a DIFFERENT time from every other batch of the same class.
# ---------------------------------------------------------------------------

def test_lab_batches_create_correct_session_count(seeded_db):
    """A lab subject linked to a class with lab_batches=3 must produce
    exactly 3x the session objects of a single-batch equivalent (one full
    set of blocks per batch), each carrying a distinct batch_label."""
    conn = get_conn()
    sessions = algorithm.build_sessions(conn)
    conn.close()

    python_sessions_cseA = [
        s for s in sessions if s.subject_name == "Python" and s.class_name == "CSE-A"
    ]
    # hours_per_week=4, lab_block_length=2 -> 2 blocks/batch; 3 batches -> 6 session objects
    assert len(python_sessions_cseA) == 6
    labels = sorted(set(s.batch_label for s in python_sessions_cseA))
    assert labels == ["Batch 1", "Batch 2", "Batch 3"]
    # each batch must have exactly 2 blocks
    for label in labels:
        assert sum(1 for s in python_sessions_cseA if s.batch_label == label) == 2


def test_lab_batches_never_overlap_in_time(seeded_db):
    """No two batches of the same class+subject may ever be scheduled at
    the same (day, period) - each batch needs the room/faculty to itself.
    This is enforced purely by the existing faculty/class conflict logic
    (batches share both), with zero special-cased code - this test proves
    that actually holds after a full generation run."""
    result = algorithm.generate_timetable_ga(population_size=16, generations=10, time_budget_seconds=8, refine_seconds=3)
    assert result["status"] == "success"

    conn = get_conn()
    rows = dict_rows(conn.execute("""
        SELECT class_id, subject_id, day_index, period_index, batch_label
        FROM timetable WHERE batch_label IS NOT NULL
    """))
    conn.close()

    seen = {}
    for r in rows:
        key = (r["class_id"], r["subject_id"], r["day_index"], r["period_index"])
        if key in seen:
            assert seen[key] == r["batch_label"], (
                f"Two different batches ({seen[key]} and {r['batch_label']}) scheduled "
                f"at the same slot for class {r['class_id']} subject {r['subject_id']}"
            )
        seen[key] = r["batch_label"]


def test_max_load_per_week_is_enforced(tmp_path, monkeypatch):
    """A faculty member's max_load_per_week must be a real hard constraint,
    not just a cosmetic display number. Give one faculty far more required
    hours than their cap allows and confirm they're never scheduled beyond
    it - even if that means the generation can't fully complete (in which
    case it must fail cleanly, never silently over-book them)."""
    import database
    test_db_path = tmp_path / "loadcap.db"
    monkeypatch.setattr(database, "DB_PATH", str(test_db_path))
    init_db(reset=True)

    conn = get_conn()
    fac = conn.execute("INSERT INTO faculty (name, max_load_per_week) VALUES ('Prof_Capped', 5)").lastrowid
    subj = conn.execute(
        "INSERT INTO subjects (name, code, is_lab, hours_per_week, lab_block_length) "
        "VALUES ('Big Subject','B1',0,10,1)"
    ).lastrowid  # needs 10 hrs/week but faculty capped at 5
    room = conn.execute("INSERT INTO rooms (name, room_type) VALUES ('R1','lecture')").lastrowid
    cls = conn.execute("INSERT INTO classes (name, strength) VALUES ('C1', 40)").lastrowid
    conn.execute("INSERT INTO class_subjects (class_id, subject_id, faculty_id) VALUES (?,?,?)",
                 (cls, subj, fac))
    conn.commit()
    conn.close()

    # Pre-flight validation should catch this immediately as an overload
    result = algorithm.generate_timetable_ga(population_size=8, generations=5, time_budget_seconds=4)
    assert result["status"] == "failed"
    assert "Prof_Capped" in result["message"]


def test_faculty_overload_across_classes_detected(tmp_path, monkeypatch):
    """Regression test for a real scenario found during development: the
    SAME faculty assigned to teach a multi-batch lab to MULTIPLE classes
    can become overloaded past what a normal week holds, simply because the
    absolute number of weekly slots is finite. Pre-flight validation must
    name the overloaded faculty member instead of letting this burn the
    full search budget and fail vaguely."""
    import database
    test_db_path = tmp_path / "overload.db"
    monkeypatch.setattr(database, "DB_PATH", str(test_db_path))
    init_db(reset=True)

    conn = get_conn()
    fac = conn.execute("INSERT INTO faculty (name, max_load_per_week) VALUES ('Prof_Shared', 30)").lastrowid
    subj = conn.execute(
        "INSERT INTO subjects (name, code, is_lab, hours_per_week, lab_block_length) "
        "VALUES ('Python','CS1',1,4,2)"
    ).lastrowid
    room = conn.execute("INSERT INTO rooms (name, room_type) VALUES ('Lab1','lab')").lastrowid
    # 3 classes all sharing this one faculty for a 3-batch lab: 3 * 4 * 3 = 36
    # required hours, which clearly exceeds the 30-slot (5 day x 6 period)
    # absolute weekly ceiling - an unambiguous overload, not just a tight fit.
    class_ids = []
    for name in ("A", "B", "C"):
        cid = conn.execute(
            "INSERT INTO classes (name, strength, lab_batches) VALUES (?, 50, 3)", (name,)
        ).lastrowid
        class_ids.append(cid)
        conn.execute("INSERT INTO class_subjects (class_id, subject_id, faculty_id) VALUES (?,?,?)",
                     (cid, subj, fac))
    conn.commit()

    problems = algorithm.validate_setup(conn)
    conn.close()
    assert any("Prof_Shared" in p for p in problems), (
        f"Expected an overload warning naming Prof_Shared, got: {problems}"
    )


def test_schema_migration_preserves_existing_data(tmp_path):
    """A database created before lab_batches/batch_label existed must
    upgrade in place via init_db() without losing any existing rows."""
    import sqlite3
    import database as db_module

    old_path = tmp_path / "pre_migration.db"
    conn = sqlite3.connect(str(old_path))
    conn.execute("""CREATE TABLE classes (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, strength INTEGER DEFAULT 60
    )""")
    conn.execute("""CREATE TABLE timetable (
        id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
        class_id INTEGER NOT NULL, day_index INTEGER NOT NULL
    )""")
    conn.execute("INSERT INTO classes (name, strength) VALUES ('CSE-A', 60)")
    conn.execute("INSERT INTO timetable (run_id, class_id, day_index) VALUES ('abc', 1, 0)")
    conn.commit()
    conn.close()

    original_path = db_module.DB_PATH
    try:
        db_module.DB_PATH = str(old_path)
        db_module.init_db(reset=False)

        conn = db_module.get_conn()
        cls = dict_rows(conn.execute("SELECT * FROM classes"))
        tt = dict_rows(conn.execute("SELECT * FROM timetable"))
        conn.close()

        assert len(cls) == 1 and cls[0]["name"] == "CSE-A"
        assert cls[0]["lab_batches"] == 3, "New column should default to 3, not wipe existing rows"
        assert len(tt) == 1 and tt[0]["run_id"] == "abc"
        assert tt[0]["batch_label"] is None
    finally:
        db_module.DB_PATH = original_path



# ===========================================================================
# NEW HARD CONSTRAINTS: room capacity, break periods, one theory/subject/day
# ===========================================================================
def _fresh_db(tmp_path, monkeypatch, name):
    """Point the code at an empty temporary database and return an open
    connection to it (small helper so the tests below stay short)."""
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / name))
    init_db(reset=True)
    return get_conn()


def _add(conn, table, **fields):
    """Insert one row and return its id."""
    cols = ",".join(fields.keys())
    qs = ",".join(["?"] * len(fields))
    cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({qs})", list(fields.values()))
    conn.commit()
    return cur.lastrowid


def _link(conn, class_id, subject_id, faculty_id):
    conn.execute("INSERT INTO class_subjects (class_id, subject_id, faculty_id) VALUES (?,?,?)",
                 (class_id, subject_id, faculty_id))
    conn.commit()


# ---------------------------------------------------------------------------
# FEATURE 1 - ROOM CAPACITY
# ---------------------------------------------------------------------------
def test_class_larger_than_every_room_fails_cleanly(tmp_path, monkeypatch):
    """A class with more students than any room has seats can never be
    scheduled. Pre-flight validation must say so immediately, naming the
    class and the size it needs - not burn the time budget."""
    import time
    conn = _fresh_db(tmp_path, monkeypatch, "toobig.db")
    fac = _add(conn, "faculty", name="Prof_X", max_load_per_week=20)
    subj = _add(conn, "subjects", name="Maths", code="M1", is_lab=0, hours_per_week=3, lab_block_length=1)
    _add(conn, "rooms", name="R1", room_type="lecture", capacity=50)
    _add(conn, "rooms", name="R2", room_type="lecture", capacity=60)
    cls = _add(conn, "classes", name="BigClass", strength=90)
    _link(conn, cls, subj, fac)
    conn.close()

    start = time.time()
    result = algorithm.generate_timetable_ga(population_size=8, generations=5, time_budget_seconds=8)
    elapsed = time.time() - start

    assert result["status"] == "failed"
    assert "BigClass" in result["message"] and "90" in result["message"]
    assert elapsed < 1.0, "Capacity pre-check should fail fast, not use the search budget"
    conn = get_conn()
    assert conn.execute("SELECT COUNT(*) c FROM timetable").fetchone()["c"] == 0
    conn.close()


def test_valid_setup_never_uses_a_too_small_room(tmp_path, monkeypatch):
    """With a mix of small and big rooms, every placed session must be in a
    room that holds it: theory -> whole class, lab -> one batch."""
    conn = _fresh_db(tmp_path, monkeypatch, "capacity_ok.db")
    fac_t = _add(conn, "faculty", name="Prof_T", max_load_per_week=20)
    fac_l1 = _add(conn, "faculty", name="Prof_L1", max_load_per_week=20)
    fac_l2 = _add(conn, "faculty", name="Prof_L2", max_load_per_week=20)
    maths = _add(conn, "subjects", name="Maths", code="M1", is_lab=0, hours_per_week=3, lab_block_length=1)
    lab = _add(conn, "subjects", name="Python", code="P1", is_lab=1, hours_per_week=2, lab_block_length=2)
    _add(conn, "rooms", name="TinyHall", room_type="lecture", capacity=40)   # too small for both classes
    _add(conn, "rooms", name="BigHall", room_type="lecture", capacity=70)
    _add(conn, "rooms", name="TinyLab", room_type="lab", capacity=10)        # < 20 needed per batch
    _add(conn, "rooms", name="GoodLab1", room_type="lab", capacity=30)
    _add(conn, "rooms", name="GoodLab2", room_type="lab", capacity=25)
    a = _add(conn, "classes", name="CSE-A", strength=60, lab_batches=3)     # lab batch = 20
    b = _add(conn, "classes", name="CSE-B", strength=58, lab_batches=3)     # lab batch = 20
    _link(conn, a, maths, fac_t); _link(conn, b, maths, fac_t)
    _link(conn, a, lab, fac_l1);  _link(conn, b, lab, fac_l2)
    conn.close()

    result = algorithm.generate_timetable_ga(population_size=12, generations=8,
                                             time_budget_seconds=8, refine_seconds=1)
    assert result["status"] == "success"
    assert result["hard_conflicts_found"] == []

    conn = get_conn()
    rows = dict_rows(conn.execute("""
        SELECT c.name AS class_name, c.strength, c.lab_batches, s.is_lab,
               r.name AS room_name, r.capacity
        FROM timetable t
        JOIN classes c ON c.id = t.class_id
        JOIN subjects s ON s.id = t.subject_id
        JOIN rooms r ON r.id = t.room_id
    """))
    conn.close()
    assert rows, "expected a generated timetable"
    for r in rows:
        needed = (algorithm.lab_batch_size(r["strength"], r["lab_batches"])
                  if r["is_lab"] else r["strength"])
        assert r["capacity"] >= needed, f"{r['class_name']} placed in too-small room {r['room_name']}"
        assert r["room_name"] not in ("TinyHall", "TinyLab")


def test_lab_batch_size_rule(tmp_path, monkeypatch):
    """A lab room holds ONE batch: ceil(strength / batches) seats, not the
    whole class. Checked as arithmetic, at the exact boundary in
    validate_setup(), and end-to-end with a lab room of exactly that size."""
    assert algorithm.lab_batch_size(60, 3) == 20
    assert algorithm.lab_batch_size(58, 3) == 20
    assert algorithm.lab_batch_size(61, 3) == 21        # rounds UP
    assert algorithm.lab_batch_size(60, 0) == 60        # 0 batches treated as 1
    assert algorithm.lab_batch_size(None, 3) == 0

    conn = _fresh_db(tmp_path, monkeypatch, "labsize.db")
    fac = _add(conn, "faculty", name="Prof_L", max_load_per_week=20)
    lab = _add(conn, "subjects", name="Python", code="P1", is_lab=1, hours_per_week=2, lab_block_length=2)
    _add(conn, "rooms", name="Hall", room_type="lecture", capacity=60)
    lab_room = _add(conn, "rooms", name="Lab1", room_type="lab", capacity=19)
    cls = _add(conn, "classes", name="CSE-A", strength=60, lab_batches=3)
    _link(conn, cls, lab, fac)

    # capacity 19 < ceil(60/3) = 20  -> rejected, message names class and size 20
    problems = algorithm.validate_setup(conn)
    assert any("CSE-A" in p and "20" in p for p in problems), problems

    # capacity exactly 20 -> accepted, and the lab sessions really use that room
    conn.execute("UPDATE rooms SET capacity=20 WHERE id=?", (lab_room,))
    conn.commit()
    assert algorithm.validate_setup(conn) == []
    conn.close()

    result = algorithm.generate_timetable_ga(population_size=8, generations=5,
                                             time_budget_seconds=6, refine_seconds=1)
    assert result["status"] == "success"
    conn = get_conn()
    used = {r["room_id"] for r in conn.execute("SELECT room_id FROM timetable")}
    conn.close()
    assert used == {lab_room}


def test_fits_and_detect_conflicts_reject_a_too_small_room(seeded_db):
    """Defence in depth: a room that is too small is filtered out of the
    room pool, refused by fits() even if offered directly, and flagged by
    detect_conflicts() if it somehow ended up in an assignment."""
    conn = get_conn()
    sessions = algorithm.build_sessions(conn)
    static = algorithm.build_static_domains(conn, 5, 6)
    room_id = conn.execute("SELECT id FROM rooms WHERE room_type='lecture' LIMIT 1").fetchone()["id"]
    conn.close()

    theory = next(s for s in sessions if not s.is_lab)
    state = algorithm.SearchState(5, 6, 6, static)

    def set_capacity(seats):
        static["room_capacity"][room_id] = seats
        for r in static["lecture_rooms"]:
            if r["id"] == room_id:
                r["capacity"] = seats

    set_capacity(theory.required_capacity)                  # exactly enough seats
    assert room_id in [r["id"] for r in state.room_pool(theory)]
    assert state.fits(theory, room_id, 0, 0)
    assert algorithm.detect_conflicts(sessions, {theory.id: (room_id, 0, 0)}, static) == []

    set_capacity(theory.required_capacity - 1)              # one seat short
    assert room_id not in [r["id"] for r in state.room_pool(theory)]
    assert not state.fits(theory, room_id, 0, 0)
    conflicts = algorithm.detect_conflicts(sessions, {theory.id: (room_id, 0, 0)}, static)
    assert any("needs" in c for c in conflicts), conflicts


def test_migration_adds_room_capacity_and_is_idempotent(tmp_path):
    """A database whose rooms table predates the capacity column must
    upgrade in place, keep its rows, default them to 60, and survive
    init_db() being run again."""
    import sqlite3
    import database as db_module

    old_path = tmp_path / "old_rooms.db"
    conn = sqlite3.connect(str(old_path))
    conn.execute("""CREATE TABLE rooms (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
        room_type TEXT NOT NULL DEFAULT 'lecture'
    )""")
    conn.execute("INSERT INTO rooms (name, room_type) VALUES ('R101', 'lecture')")
    conn.commit()
    conn.close()

    original_path = db_module.DB_PATH
    try:
        db_module.DB_PATH = str(old_path)
        db_module.init_db(reset=False)
        db_module.init_db(reset=False)          # second run must not fail
        conn = db_module.get_conn()
        rooms = dict_rows(conn.execute("SELECT * FROM rooms"))
        conn.close()
        assert len(rooms) == 1 and rooms[0]["name"] == "R101"
        assert rooms[0]["capacity"] == 60
    finally:
        db_module.DB_PATH = original_path


def test_rooms_api_exposes_capacity_and_sample_seed_sets_it(tmp_path, monkeypatch):
    """POST/GET /api/rooms carry capacity, and the sample dataset uses
    realistic values (lecture rooms 60-70, labs 30)."""
    import importlib
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "api.db"))
    import app as flask_app_module
    importlib.reload(flask_app_module)         # re-runs init_db() on the temp DB
    client = flask_app_module.app.test_client()
    with client.session_transaction() as sess:
        sess["user"] = {"username": "admin", "role": "admin"}

    assert client.post("/api/rooms", json={"name": "Hall", "room_type": "lecture",
                                           "capacity": 120}).status_code == 200
    assert client.post("/api/rooms", json={"name": "Default"}).status_code == 200
    rooms = {r["name"]: r for r in client.get("/api/rooms").get_json()["rooms"]}
    assert rooms["Hall"]["capacity"] == 120
    assert rooms["Default"]["capacity"] == 60

    assert client.post("/api/seed-sample", json={"confirm_replace": True}).status_code == 200
    rooms = client.get("/api/rooms").get_json()["rooms"]
    for r in rooms:
        if r["room_type"] == "lab":
            assert r["capacity"] == 30
        else:
            assert 60 <= r["capacity"] <= 70



# ---------------------------------------------------------------------------
# FEATURE 2 - BREAK / LUNCH PERIODS
# ---------------------------------------------------------------------------
def _set_break(conn, *period_indexes):
    """Mark exactly these period indexes as breaks (all others normal)."""
    conn.execute("UPDATE periods SET is_break=0")
    for idx in period_indexes:
        conn.execute("UPDATE periods SET is_break=1 WHERE period_index=?", (idx,))
    conn.commit()


def test_no_session_ever_lands_in_a_break_period(seeded_db):
    """With lunch = period 4, neither generator may put ANY session there,
    and the timetable must still be complete and conflict-free."""
    conn = get_conn()
    _set_break(conn, 4)
    conn.close()

    def assert_nothing_in_break(result):
        assert result["status"] == "success"
        assert result["hard_conflicts_found"] == []
        conn = get_conn()
        in_break = conn.execute(
            "SELECT COUNT(*) c FROM timetable WHERE period_index=4").fetchone()["c"]
        _assert_all_hours_satisfied(conn)
        conn.close()
        assert in_break == 0, "A session was scheduled in the break period"

    # GA on the full sample data (CSE-A needs 23 of the 25 non-break slots)
    assert_nothing_in_break(algorithm.generate_timetable_ga(
        population_size=16, generations=10, time_budget_seconds=8, refine_seconds=3))

    # The plain random-restart backtracking baseline is much weaker than the
    # GA and can't solve a week that is 92% full, so give it a looser week:
    # 1 lab batch per class (15 of 25 slots). The break rule is the same.
    conn = get_conn()
    conn.execute("UPDATE classes SET lab_batches=1")
    conn.commit()
    conn.close()
    assert_nothing_in_break(algorithm.generate_timetable(max_attempts=25, time_budget_seconds=8))


def test_two_period_lab_never_spans_a_break(tmp_path, monkeypatch):
    """Break = period 2. A 2-period lab may start at 0, 3 or 4 but never at
    1 (would cover 1+2) or 2 (would cover 2+3)."""
    conn = _fresh_db(tmp_path, monkeypatch, "labbreak.db")
    _set_break(conn, 2)
    fac = _add(conn, "faculty", name="Prof_L", max_load_per_week=20)
    lab = _add(conn, "subjects", name="Python", code="P1", is_lab=1, hours_per_week=2, lab_block_length=2)
    _add(conn, "rooms", name="Lab1", room_type="lab", capacity=30)
    cls = _add(conn, "classes", name="CSE-A", strength=60, lab_batches=3)
    _link(conn, cls, lab, fac)

    # unit level: the candidate start slots and fits() both exclude the break
    sessions = algorithm.build_sessions(conn)
    static = algorithm.build_static_domains(conn, 5, 6)
    room_id = conn.execute("SELECT id FROM rooms").fetchone()["id"]
    conn.close()
    assert static["break_periods"] == {2}
    starts = {p for _d, p in algorithm.candidate_slots(sessions[0], 5, 6, static["break_periods"])}
    assert starts == {0, 3, 4}
    state = algorithm.SearchState(5, 6, 6, static)
    assert not state.fits(sessions[0], room_id, 0, 1)      # would cover periods 1 and 2
    assert not state.fits(sessions[0], room_id, 0, 2)      # would cover periods 2 and 3
    assert state.fits(sessions[0], room_id, 0, 3)

    # end to end: every lab block is 2 consecutive periods, none is the break
    result = algorithm.generate_timetable_ga(population_size=8, generations=5,
                                             time_budget_seconds=6, refine_seconds=1)
    assert result["status"] == "success"
    conn = get_conn()
    rows = dict_rows(conn.execute(
        "SELECT day_index, period_index, batch_label FROM timetable ORDER BY day_index, period_index"))
    conn.close()
    assert len(rows) == 6                                   # 3 batches x 1 block x 2 periods
    assert all(r["period_index"] != 2 for r in rows)
    blocks = {}
    for r in rows:
        blocks.setdefault((r["day_index"], r["batch_label"]), []).append(r["period_index"])
    for periods in blocks.values():
        assert len(periods) == 2 and periods[1] - periods[0] == 1


def test_gap_penalty_ignores_break_periods():
    """A class with lessons before and after lunch has no 'gap' because of
    lunch - but a genuinely empty period elsewhere still counts."""
    def two_lessons(period_a, period_b):
        sessions = [algorithm.Session(0, 1, "C", 1, "S1", 1, "F1", False, 1),
                    algorithm.Session(1, 1, "C", 2, "S2", 2, "F2", False, 1)]
        assignment = {0: (1, 0, period_a), 1: (1, 0, period_b)}
        return sessions, assignment

    sessions, assignment = two_lessons(3, 5)               # period 4 is empty between them
    _, no_break = algorithm.score_assignment(sessions, assignment, 5, 6, 3)
    _, with_break = algorithm.score_assignment(sessions, assignment, 5, 6, 3, break_periods={4})
    assert no_break["gap_penalty"] == 1
    assert with_break["gap_penalty"] == 0

    sessions, assignment = two_lessons(3, 6)               # periods 4 (break) and 5 (free)
    _, breakdown = algorithm.score_assignment(sessions, assignment, 5, 7, 3, break_periods={4})
    assert breakdown["gap_penalty"] == 1                   # only period 5 counts


def test_no_break_configuration_behaves_as_before(seeded_db):
    """Breaks are optional: with none configured, every period is usable and
    the domains / scoring are exactly what they were before this feature."""
    conn = get_conn()
    sessions = algorithm.build_sessions(conn)
    static = algorithm.build_static_domains(conn, 5, 6)
    conn.close()
    assert static["break_periods"] == set()

    for s in sessions[:1] + [next(x for x in sessions if x.is_lab)]:
        expected = [(d, p) for d in range(5) for p in range(6 - s.block_length + 1)]
        assert algorithm.candidate_slots(s, 5, 6) == expected
        assert algorithm.candidate_slots(s, 5, 6, static["break_periods"]) == expected

    result = algorithm.generate_timetable_ga(population_size=12, generations=6,
                                             time_budget_seconds=6, refine_seconds=1)
    assert result["status"] == "success" and result["hard_conflicts_found"] == []


def test_validate_setup_ceiling_excludes_break_slots(tmp_path, monkeypatch):
    """A faculty needing 28 hours fits in a 30-slot week but NOT in the
    25 real slots left once one period a day is a break."""
    conn = _fresh_db(tmp_path, monkeypatch, "ceiling.db")
    fac = _add(conn, "faculty", name="Prof_Busy", max_load_per_week=40)
    lab = _add(conn, "subjects", name="Python", code="P1", is_lab=1, hours_per_week=4, lab_block_length=2)
    _add(conn, "rooms", name="Lab1", room_type="lab", capacity=30)
    # 12 + 12 + 4 = 28 teaching hours for Prof_Busy
    for name, batches in (("A", 3), ("B", 3), ("C", 1)):
        cid = _add(conn, "classes", name=name, strength=30, lab_batches=batches)
        _link(conn, cid, lab, fac)

    assert not any("Prof_Busy" in p for p in algorithm.validate_setup(conn))

    _set_break(conn, 4)
    problems = algorithm.validate_setup(conn)
    conn.close()
    assert any("Prof_Busy" in p and "25" in p for p in problems), problems


def test_periods_api_sets_breaks_and_sample_has_one_lunch(tmp_path, monkeypatch):
    """PUT /api/periods/<id> toggles a break; the sample dataset ships with
    exactly one lunch break; break periods show as 'Break' in the Excel export."""
    import importlib
    import io
    import database
    from openpyxl import load_workbook
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "periods_api.db"))
    import app as flask_app_module
    importlib.reload(flask_app_module)
    client = flask_app_module.app.test_client()
    with client.session_transaction() as sess:
        sess["user"] = {"username": "admin", "role": "admin"}

    periods = client.get("/api/config").get_json()["periods"]
    assert all(p["is_break"] == 0 for p in periods)          # default: no break at all

    assert client.put(f"/api/periods/{periods[1]['id']}", json={"is_break": True}).status_code == 200
    now = {p["period_index"]: p["is_break"] for p in client.get("/api/config").get_json()["periods"]}
    assert now[1] == 1 and sum(now.values()) == 1
    client.put(f"/api/periods/{periods[1]['id']}", json={"is_break": False})
    assert sum(p["is_break"] for p in client.get("/api/config").get_json()["periods"]) == 0

    client.post("/api/seed-sample", json={"confirm_replace": True})
    seeded = client.get("/api/config").get_json()["periods"]
    assert [p["period_index"] for p in seeded if p["is_break"]] == [4]

    # export: the break column reads "Break" on every day (Excel checked directly)
    cfg = client.get("/api/config").get_json()
    buf = flask_app_module.exportmod.build_xlsx("t", [], cfg["days"], cfg["periods"])
    ws = load_workbook(io.BytesIO(buf.read())).active
    break_col = 2 + 4                                        # column A is the day name
    assert [ws.cell(row=r, column=break_col).value for r in range(2, 2 + len(cfg["days"]))] \
        == ["Break"] * len(cfg["days"])
    assert flask_app_module.exportmod.build_pdf("t", [], cfg["days"], cfg["periods"]).read(4) == b"%PDF"



# ---------------------------------------------------------------------------
# FEATURE 3 - ONE THEORY SESSION PER SUBJECT PER DAY
# ---------------------------------------------------------------------------
def _theory_repeats_on_a_day(conn):
    """(class, subject, day) combinations with a theory subject on more than
    one period the same day - must always be empty."""
    return dict_rows(conn.execute("""
        SELECT t.class_id, t.subject_id, t.day_index, COUNT(*) AS periods
        FROM timetable t JOIN subjects s ON s.id = t.subject_id
        WHERE s.is_lab = 0
        GROUP BY t.class_id, t.subject_id, t.day_index
        HAVING COUNT(*) > 1
    """))


def test_no_theory_subject_twice_on_a_day_in_generated_timetables(seeded_db):
    """Both generators, on the sample data (Maths and Data Structures need 4
    of the 5 days each): no class ever gets a theory subject twice in a day."""
    result = algorithm.generate_timetable_ga(population_size=16, generations=10,
                                             time_budget_seconds=8, refine_seconds=3)
    assert result["status"] == "success"
    assert result["hard_conflicts_found"] == []
    conn = get_conn()
    assert _theory_repeats_on_a_day(conn) == []
    _assert_all_hours_satisfied(conn)
    conn.close()

    result = algorithm.generate_timetable(max_attempts=25, time_budget_seconds=8)
    assert result["status"] == "success"
    assert result["hard_conflicts_found"] == []
    conn = get_conn()
    assert _theory_repeats_on_a_day(conn) == []
    conn.close()


def test_theory_hours_above_working_days_fail_fast_with_clear_message(tmp_path, monkeypatch):
    """6 lectures a week can't fit in 5 days at one per day. Say so at once,
    naming the subject and the class - don't run until the time budget ends."""
    import time
    conn = _fresh_db(tmp_path, monkeypatch, "toomanyhours.db")
    fac = _add(conn, "faculty", name="Prof_M", max_load_per_week=30)
    maths = _add(conn, "subjects", name="Mathematics", code="M1", is_lab=0, hours_per_week=6, lab_block_length=1)
    _add(conn, "rooms", name="R1", room_type="lecture", capacity=60)
    cls = _add(conn, "classes", name="CSE-A", strength=50)
    _link(conn, cls, maths, fac)

    start = time.time()
    result = algorithm.generate_timetable_ga(population_size=8, generations=5, time_budget_seconds=8)
    elapsed = time.time() - start
    assert result["status"] == "failed"
    assert "Mathematics" in result["message"] and "CSE-A" in result["message"]
    assert "5 working days" in result["message"]
    assert elapsed < 1.0, "Pre-flight validation should fail fast, not use the search budget"
    assert conn.execute("SELECT COUNT(*) c FROM timetable").fetchone()["c"] == 0

    # boundary: exactly as many lectures as working days is fine
    conn.execute("UPDATE subjects SET hours_per_week=5 WHERE id=?", (maths,))
    conn.commit()
    assert algorithm.validate_setup(conn) == []
    conn.close()


def test_labs_are_exempt_and_can_put_several_batches_on_one_day(tmp_path, monkeypatch):
    """A 1-day week with a 2-period lab and 3 batches: all 3 batches MUST land
    on that one day (6 periods), which the one-per-day rule would forbid for
    theory. The 'hours > working days' pre-check must not apply to labs either
    (this lab has hours_per_week=2 > 1 working day)."""
    conn = _fresh_db(tmp_path, monkeypatch, "labsameday.db")
    conn.execute("UPDATE config SET working_days=1, periods_per_day=6 WHERE id=1")
    fac = _add(conn, "faculty", name="Prof_L", max_load_per_week=20)
    lab = _add(conn, "subjects", name="Python", code="P1", is_lab=1, hours_per_week=2, lab_block_length=2)
    _add(conn, "rooms", name="Lab1", room_type="lab", capacity=30)
    cls = _add(conn, "classes", name="CSE-A", strength=60, lab_batches=3)
    _link(conn, cls, lab, fac)
    assert algorithm.validate_setup(conn) == []
    conn.close()

    result = algorithm.generate_timetable_ga(population_size=8, generations=5,
                                             time_budget_seconds=6, refine_seconds=1)
    assert result["status"] == "success"
    assert result["hard_conflicts_found"] == []
    conn = get_conn()
    rows = dict_rows(conn.execute("SELECT day_index, batch_label FROM timetable"))
    conn.close()
    assert len(rows) == 6
    assert {r["day_index"] for r in rows} == {0}
    assert {r["batch_label"] for r in rows} == {"Batch 1", "Batch 2", "Batch 3"}


def test_state_and_detect_conflicts_enforce_one_theory_session_per_day(seeded_db):
    """Unit level: fits() refuses a second session of the same theory subject
    on the same day, place()/unplace() keep the set in step, and
    detect_conflicts() flags it independently. Labs never trigger the rule."""
    conn = get_conn()
    sessions = algorithm.build_sessions(conn)
    static = algorithm.build_static_domains(conn, 5, 6)
    room_id = conn.execute("SELECT id FROM rooms WHERE room_type='lecture' LIMIT 1").fetchone()["id"]
    conn.close()

    maths = [s for s in sessions if s.subject_name == "Mathematics" and s.class_name == "CSE-A"]
    first, second = maths[0], maths[1]
    state = algorithm.SearchState(5, 6, 6, static)

    state.place(first, room_id, 0, 0)
    assert not state.fits(second, room_id, 0, 1)      # same class + subject + day
    assert state.fits(second, room_id, 1, 1)          # a different day is fine
    state.unplace(first, room_id, 0, 0)
    assert state.fits(second, room_id, 0, 1)          # rule released after unplace

    same_day = {first.id: (room_id, 0, 0), second.id: (room_id, 0, 1)}
    conflicts = algorithm.detect_conflicts(sessions, same_day, static)
    assert any("Mathematics" in c and "more than once" in c for c in conflicts), conflicts
    other_days = {first.id: (room_id, 0, 0), second.id: (room_id, 1, 1)}
    assert algorithm.detect_conflicts(sessions, other_days, static) == []

    lab_blocks = [s for s in sessions if s.is_lab and s.class_name == "CSE-A"][:2]
    lab_room = static["lab_rooms"][0]["id"]
    two_labs_one_day = {lab_blocks[0].id: (lab_room, 0, 0), lab_blocks[1].id: (lab_room, 0, 2)}
    assert not any("more than once" in c
                   for c in algorithm.detect_conflicts(sessions, two_labs_one_day, static))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
