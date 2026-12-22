"""The two-class example shared by the web app and benchmark."""


def load_sample_data(conn):
    """Replace scheduling data in one transaction, preserving user accounts."""
    # Do not use executescript here. It can implicitly commit pending changes.
    for table in ("timetable", "generation_log", "conflict_graph_cache",
                  "conflict_graph_edges", "class_subjects", "faculty_subjects",
                  "faculty_unavailability", "room_unavailability", "faculty",
                  "subjects", "rooms", "classes"):
        conn.execute(f"DELETE FROM {table}")

    def add(table, **fields):
        cols = ",".join(fields.keys())
        qs = ",".join(["?"] * len(fields))
        cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({qs})", list(fields.values()))
        return cur.lastrowid

    profA = add("faculty", name="Prof_A", max_load_per_week=20)
    profB = add("faculty", name="Prof_B", max_load_per_week=20)
    profC = add("faculty", name="Prof_C", max_load_per_week=20)
    # A lab subject taught to 3 batches per class needs its supervising
    # faculty member personally present at every single batch's session -
    # sharing ONE faculty across TWO classes' worth of batches for the same
    # lab overloads them well past what a normal week can hold. Real
    # colleges assign a separate lab instructor per class/section for this
    # exact reason, so the sample data mirrors that instead of demoing an
    # artificially broken setup.
    profD = add("faculty", name="Prof_D", max_load_per_week=20)

    maths = add("subjects", name="Mathematics", code="MA101", is_lab=0, hours_per_week=4, lab_block_length=1)
    python_s = add("subjects", name="Python", code="CS102", is_lab=1, hours_per_week=4, lab_block_length=2)
    ds = add("subjects", name="Data Structures", code="CS103", is_lab=0, hours_per_week=4, lab_block_length=1)
    phy = add("subjects", name="Physics", code="PH101", is_lab=0, hours_per_week=3, lab_block_length=1)

    add("rooms", name="R101", room_type="lecture", capacity=70)
    add("rooms", name="R102", room_type="lecture", capacity=60)
    add("rooms", name="Lab1", room_type="lab", capacity=30)
    add("rooms", name="Lab2", room_type="lab", capacity=30)

    cseA = add("classes", name="CSE-A", strength=60)   # lab_batches defaults to 3
    cseB = add("classes", name="CSE-B", strength=58)   # lab_batches defaults to 3

    links = [
        (cseA, maths, profA), (cseB, maths, profA),
        (cseA, python_s, profB), (cseB, python_s, profD),
        (cseA, ds, profC), (cseB, ds, profC),
        (cseA, phy, profA), (cseB, phy, profC),
    ]
    for cid, sid, fid in links:
        conn.execute("INSERT OR REPLACE INTO class_subjects (class_id, subject_id, faculty_id) VALUES (?,?,?)",
                     (cid, sid, fid))
        conn.execute("INSERT OR IGNORE INTO faculty_subjects (faculty_id, subject_id) VALUES (?,?)",
                     (fid, sid))
    # One lunch break: period index 4 (12:00 - 13:00) on every day. Nothing is
    # ever scheduled in it, and it does not count as a gap for any class.
    conn.execute("UPDATE periods SET is_break = CASE WHEN period_index = 4 THEN 1 ELSE 0 END")
