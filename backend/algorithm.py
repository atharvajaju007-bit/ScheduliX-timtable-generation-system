"""Schedule classes, rooms and faculty using a backtracking constraint solver.

The baseline orders sessions by conflict degree. The genetic search evolves
session orders and decoder seeds, then simulated annealing refines a feasible
timetable. All methods use the same placement constraints and scoring rules.
"""

import itertools
import math
import random
import statistics
import time
import uuid
from collections import defaultdict

from database import get_conn, dict_rows

# ---------------------------------------------------------------------------
# Combinatorics helpers for estimating the search space.
def n_choose_k(n, k):
    if k < 0 or k > n:
        return 0
    return math.comb(n, k)


def n_permutations(n, r=None):
    if r is None:
        r = n
    if r < 0 or r > n:
        return 0
    return math.perm(n, r)


# ---------------------------------------------------------------------------
# Session (CSP variable) construction
# ---------------------------------------------------------------------------
class Session:
    __slots__ = ("id", "class_id", "class_name", "subject_id", "subject_name",
                 "faculty_id", "faculty_name", "is_lab", "block_length", "batch_label",
                 "required_capacity")

    def __init__(self, sid, class_id, class_name, subject_id, subject_name,
                 faculty_id, faculty_name, is_lab, block_length, batch_label=None,
                 required_capacity=0):
        self.id = sid
        self.class_id = class_id
        self.class_name = class_name
        self.subject_id = subject_id
        self.subject_name = subject_name
        self.faculty_id = faculty_id
        self.faculty_name = faculty_name
        self.is_lab = is_lab
        self.block_length = block_length
        self.batch_label = batch_label   # e.g. "Batch 1"; None for theory sessions
        self.required_capacity = required_capacity  # seats the room must have (see
                                                    # lab_batch_size / build_sessions)

    def __repr__(self):
        tag = f"/{self.batch_label}" if self.batch_label else ""
        return f"<Session {self.class_name}/{self.subject_name}{tag} lab={self.is_lab}>"


# ---------------------------------------------------------------------------
# Room capacity helpers (hard constraint: the room must be big enough)
# ---------------------------------------------------------------------------
def lab_batch_size(strength, lab_batches):
    """A lab room holds ONE batch at a time, so a lab session needs
    ceil(strength / batches) seats, e.g. 58 students, 3 batches -> 20."""
    return math.ceil((strength or 0) / max(1, lab_batches or 1))


def rooms_that_fit(lecture_rooms, lab_rooms, is_lab, needed):
    """The rooms a session may use: the right TYPE of room (labs for lab
    sessions, lecture rooms for theory - falling back to labs only if no
    lecture room exists at all) AND with capacity >= needed seats.
    The search and validate_setup() both call this, so they always agree."""
    pool = lab_rooms if is_lab else (lecture_rooms or lab_rooms)
    return [r for r in pool if r["capacity"] >= needed]


# ---------------------------------------------------------------------------
# Pre-flight validation
# ---------------------------------------------------------------------------
# Certain setup mistakes make the problem IMPOSSIBLE before the search even
# starts (e.g. a lab subject exists but no room is marked as a laboratory).
# Previously these caused the ENTIRE generation to fail silently after
# burning the full time budget, with a generic "no feasible timetable
# found" message that gave no hint why - including for the non-lab
# sessions, which were perfectly schedulable on their own. This check runs
# first and fails fast with a specific, actionable message instead.
def validate_setup(conn):
    problems = []

    lab_subjects = dict_rows(conn.execute("SELECT id, name FROM subjects WHERE is_lab=1"))
    if lab_subjects:
        lab_rooms = conn.execute("SELECT COUNT(*) c FROM rooms WHERE room_type='lab'").fetchone()["c"]
        if lab_rooms == 0:
            names = ", ".join(s["name"] for s in lab_subjects)
            problems.append(
                f"You have laboratory subject(s) ({names}) but no room is marked as a "
                f"'Laboratory'. Go to Rooms, add a room, and set its type to Laboratory."
            )

    n_faculty = conn.execute("SELECT COUNT(*) c FROM faculty").fetchone()["c"]
    n_subjects = conn.execute("SELECT COUNT(*) c FROM subjects").fetchone()["c"]
    n_classes = conn.execute("SELECT COUNT(*) c FROM classes").fetchone()["c"]
    n_rooms = conn.execute("SELECT COUNT(*) c FROM rooms").fetchone()["c"]
    n_links = conn.execute("SELECT COUNT(*) c FROM class_subjects").fetchone()["c"]
    if n_faculty == 0:
        problems.append("No faculty have been added yet. Go to Faculty and add at least one.")
    if n_subjects == 0:
        problems.append("No subjects have been added yet. Go to Subjects and add at least one.")
    if n_classes == 0:
        problems.append("No classes have been added yet. Go to Classes and add at least one.")
    if n_rooms == 0:
        problems.append("No rooms have been added yet. Go to Rooms and add at least one.")
    if n_faculty and n_subjects and n_classes and n_links == 0:
        problems.append(
            "No class has been linked to a subject and faculty yet. "
            "Go to Assign Subjects and link at least one class \u2194 subject \u2194 faculty."
        )

    # Room capacity check: every class needs at least one room that can hold
    # it - the whole class for theory, one batch at a time for labs. Fails
    # fast with the class name and the size it needs, instead of letting the
    # search run out of time on a setup that can never work. (If there are no
    # rooms of the needed type at all, the checks above already reported that.)
    room_rows = dict_rows(conn.execute("SELECT id, name, room_type, capacity FROM rooms"))
    lecture_rooms = [r for r in room_rows if r["room_type"] != "lab"]
    lab_rooms = [r for r in room_rows if r["room_type"] == "lab"]
    class_needs = dict_rows(conn.execute("""
        SELECT DISTINCT c.name AS class_name, c.strength, c.lab_batches, s.is_lab
        FROM class_subjects cs
        JOIN classes c ON c.id = cs.class_id
        JOIN subjects s ON s.id = cs.subject_id
    """))
    for r in class_needs:
        if r["is_lab"]:
            needed = lab_batch_size(r["strength"], r["lab_batches"])
            pool = lab_rooms
        else:
            needed = r["strength"] or 0
            pool = lecture_rooms or lab_rooms
        if pool and not rooms_that_fit(lecture_rooms, lab_rooms, r["is_lab"], needed):
            biggest = max(room["capacity"] for room in pool)
            if r["is_lab"]:
                problems.append(
                    f"Class {r['class_name']} has {r['strength']} students in "
                    f"{max(1, r['lab_batches'] or 1)} lab batch(es), so each lab session needs a "
                    f"laboratory with capacity of at least {needed}, but the largest laboratory "
                    f"holds only {biggest}. Add a bigger laboratory in Rooms, or increase this "
                    f"class's number of lab batches."
                )
            else:
                problems.append(
                    f"Class {r['class_name']} has {needed} students, so its lectures need a room "
                    f"with capacity of at least {needed}, but the largest available room holds "
                    f"only {biggest}. Add a bigger room in Rooms, or reduce the class strength."
                )

    # Faculty overload check: a lab subject with multiple batches needs its
    # faculty member personally present at EVERY batch's session. Summing
    # this across all of a faculty's assignments and comparing to both their
    # own weekly cap and the absolute ceiling (every slot in the week) turns
    # a slow, confusing timeout into an instant, specific diagnosis - this
    # is the single most common way real class-subject-faculty setups turn
    # out to be accidentally infeasible.
    if n_links:
        cfg_row = conn.execute("SELECT working_days, periods_per_day FROM config WHERE id=1").fetchone()
        # One theory session per subject per day: a theory subject that needs
        # more lectures a week than there are working days can never fit.
        theory_links = dict_rows(conn.execute("""
            SELECT c.name AS class_name, s.name AS subject_name, s.hours_per_week
            FROM class_subjects cs
            JOIN classes c ON c.id = cs.class_id
            JOIN subjects s ON s.id = cs.subject_id
            WHERE s.is_lab = 0
        """))
        for r in theory_links:
            if r["hours_per_week"] > cfg_row["working_days"]:
                problems.append(
                    f"Subject {r['subject_name']} for class {r['class_name']} needs "
                    f"{r['hours_per_week']} lectures a week, but a subject can meet a class at "
                    f"most once per day and there are only {cfg_row['working_days']} working days. "
                    f"Reduce its hours per week to {cfg_row['working_days']} or fewer."
                )

        # Break periods can hold nothing, so they don't count as real slots.
        n_breaks = conn.execute(
            "SELECT COUNT(*) c FROM periods WHERE is_break=1 AND period_index < ?",
            (cfg_row["periods_per_day"],)).fetchone()["c"]
        absolute_ceiling = cfg_row["working_days"] * (cfg_row["periods_per_day"] - n_breaks)

        links = dict_rows(conn.execute("""
            SELECT cs.faculty_id, f.name AS faculty_name, f.max_load_per_week,
                   s.is_lab, s.hours_per_week, s.lab_block_length, c.lab_batches
            FROM class_subjects cs
            JOIN faculty f ON f.id = cs.faculty_id
            JOIN subjects s ON s.id = cs.subject_id
            JOIN classes c ON c.id = cs.class_id
        """))
        required_by_faculty = defaultdict(int)
        name_by_faculty = {}
        for r in links:
            name_by_faculty[r["faculty_id"]] = r["faculty_name"]
            batches, blocks, length = session_layout(r)
            required_by_faculty[r["faculty_id"]] += batches * blocks * length

        for fid, required in required_by_faculty.items():
            cap = next((r["max_load_per_week"] for r in links if r["faculty_id"] == fid), None)
            hard_limit = min(cap, absolute_ceiling) if cap else absolute_ceiling
            if required > hard_limit:
                reason = (f"their own weekly cap of {cap} hours" if cap and cap < absolute_ceiling
                          else f"the {absolute_ceiling} slots that exist in the week")
                problems.append(
                    f"{name_by_faculty[fid]} needs {required} teaching hours/week across their "
                    f"assignments, but that's more than {reason}. This usually happens when the "
                    f"same faculty teaches a multi-batch lab to more than one class - assign a "
                    f"different faculty member per class for that lab, raise their weekly hour "
                    f"cap, or reduce the number of batches for the affected class(es)."
                )

    return problems


def session_layout(row):
    """Return (batches, blocks per batch, periods per block) for one assignment."""
    if not row["is_lab"]:
        return 1, row["hours_per_week"], 1
    block = max(1, row["lab_block_length"])
    return max(1, row["lab_batches"] or 1), max(1, round(row["hours_per_week"] / block)), block


def build_sessions(conn):
    """
    Variables of the CSP: one Session object per required lecture hour
    (or per lab block for laboratory subjects).

    Lab batching: a class typically splits into several smaller batches for
    lab sessions (limited seats/equipment), even though the whole class
    attends theory lectures together. For a lab subject linked to a class,
    this creates one full set of session blocks PER BATCH - all sharing the
    same class_id and faculty_id. That single fact is enough for the
    EXISTING hard-constraint logic (a faculty/class can't be double-booked)
    to automatically keep every batch's lab session at a distinct time slot
    with no further changes needed to the search itself: batches of the
    same class, same subject, are already fully connected in the conflict
    graph because they share both a class and a faculty member.
    """
    rows = dict_rows(conn.execute("""
        SELECT cs.class_id, c.name AS class_name, c.lab_batches, c.strength,
               cs.subject_id, s.name AS subject_name, s.is_lab, s.hours_per_week,
               s.lab_block_length,
               cs.faculty_id, f.name AS faculty_name
        FROM class_subjects cs
        JOIN classes c ON c.id = cs.class_id
        JOIN subjects s ON s.id = cs.subject_id
        JOIN faculty f ON f.id = cs.faculty_id
    """))

    sessions = []
    for row in rows:
        batches, blocks, length = session_layout(row)
        is_lab = bool(row["is_lab"])
        seats = lab_batch_size(row["strength"], batches) if is_lab else row["strength"] or 0
        for batch in range(1, batches + 1):
            label = f"Batch {batch}" if batches > 1 else None
            for _ in range(blocks):
                sessions.append(Session(
                    len(sessions), row["class_id"], row["class_name"],
                    row["subject_id"], row["subject_name"],
                    row["faculty_id"], row["faculty_name"],
                    is_lab, length, label, seats,
                ))
    return sessions


# ---------------------------------------------------------------------------
# Graph theory: conflict graph + degree-based ordering (Welsh-Powell style)
# ---------------------------------------------------------------------------
def build_conflict_graph(sessions):
    """
    Vertices = sessions. Edge (u, v) iff u and v can NEVER occupy the same
    (day, period) slot, i.e. they share a faculty member or a class.
    Returns adjacency dict: session_id -> set(session_id).
    """
    adj = defaultdict(set)
    by_faculty = defaultdict(list)
    by_class = defaultdict(list)
    for s in sessions:
        by_faculty[s.faculty_id].append(s.id)
        by_class[s.class_id].append(s.id)

    for group in list(by_faculty.values()) + list(by_class.values()):
        for a, b in itertools.combinations(group, 2):
            adj[a].add(b)
            adj[b].add(a)
    return adj


def order_by_degree(sessions, adj, shuffle_seed=None):
    """
    Welsh-Powell heuristic: sort vertices by degree (descending). Ties are
    broken by putting lab sessions first (they have the tightest domains:
    consecutive periods + a lab room), then randomly (for restart diversity).
    """
    rnd = random.Random(shuffle_seed)
    ordered = list(sessions)
    rnd.shuffle(ordered)
    ordered.sort(key=lambda s: (-len(adj[s.id]), not s.is_lab))
    return ordered


# ---------------------------------------------------------------------------
# Domains: Cartesian product D x T (x R), pruned by room type & availability
# ---------------------------------------------------------------------------
def build_static_domains(conn, working_days, periods_per_day):
    faculty_unavail = defaultdict(set)  # faculty_id -> {(day, period)}
    for r in conn.execute("SELECT faculty_id, day_index, period_index FROM faculty_unavailability"):
        faculty_unavail[r["faculty_id"]].add((r["day_index"], r["period_index"]))

    room_unavail = defaultdict(set)  # room_id -> {(day, period)}
    for r in conn.execute("SELECT room_id, day_index, period_index FROM room_unavailability"):
        room_unavail[r["room_id"]].add((r["day_index"], r["period_index"]))

    rooms = dict_rows(conn.execute("SELECT id, name, room_type, capacity FROM rooms"))
    lecture_rooms = [r for r in rooms if r["room_type"] != "lab"]
    lab_rooms = [r for r in rooms if r["room_type"] == "lab"]

    # Break / lunch periods (periods.is_break = 1). A break is a period INDEX,
    # so it applies to every day. Only indices inside the working day count.
    break_periods = {r["period_index"] for r in
                     conn.execute("SELECT period_index FROM periods WHERE is_break=1")
                     if r["period_index"] < periods_per_day}

    faculty_max_load = {}
    for r in conn.execute("SELECT id, max_load_per_week FROM faculty"):
        faculty_max_load[r["id"]] = r["max_load_per_week"]

    return {
        "faculty_unavail": faculty_unavail,
        "room_unavail": room_unavail,
        "lecture_rooms": lecture_rooms,
        "lab_rooms": lab_rooms,
        "room_capacity": {r["id"]: r["capacity"] for r in rooms},   # room_id -> seats
        "break_periods": break_periods,                             # {period_index, ...}
        "faculty_max_load": faculty_max_load,
    }


def candidate_slots(session, working_days, periods_per_day, break_periods=()):
    """
    The Cartesian-product slice C x S x F x R x D x T is restricted here to
    the D x T part relevant to one session: every (day, start_period) such
    that the whole block fits inside the day AND none of its periods is a
    break (so a multi-period lab block can never straddle a break).
    """
    slots = []
    for d in range(working_days):
        for p in range(periods_per_day - session.block_length + 1):
            if any((p + k) in break_periods for k in range(session.block_length)):
                continue
            slots.append((d, p))
    return slots


# ---------------------------------------------------------------------------
# CSP Backtracking search (this doubles as the graph-colouring step: each
# (day,period) pair is a "colour"; adjacent vertices in the conflict graph
# must never receive overlapping colours).
# ---------------------------------------------------------------------------
class SearchState:
    def __init__(self, working_days, periods_per_day, max_per_day, static):
        self.working_days = working_days
        self.periods_per_day = periods_per_day
        self.max_per_day = max_per_day
        self.static = static
        self.faculty_busy = defaultdict(set)   # faculty_id -> {(d,p)}
        self.class_busy = defaultdict(set)     # class_id -> {(d,p)}
        self.room_busy = defaultdict(set)      # room_id -> {(d,p)}
        self.class_day_count = defaultdict(int)  # (class_id, day) -> count
        self.faculty_week_count = defaultdict(int)  # faculty_id -> total periods this week
        self.theory_subject_day = set()        # {(class_id, subject_id, day)} - theory only
        self.assignment = {}                   # session_id -> (room_id, day, start_period)

    def room_pool(self, session):
        # Only rooms of the right type that are also big enough for this
        # session, so the search never even TRIES a too-small room.
        return rooms_that_fit(self.static["lecture_rooms"], self.static["lab_rooms"],
                              session.is_lab, session.required_capacity)

    def periods_of(self, session, day, start):
        return [(day, start + k) for k in range(session.block_length)]

    def fits(self, session, room_id, day, start):
        cells = self.periods_of(session, day, start)
        # Hard constraint: room capacity (defence in depth - room_pool() has
        # already filtered, but fits() is the single gatekeeper for every move)
        if self.static["room_capacity"].get(room_id, 0) < session.required_capacity:
            return False
        # Hard constraint: a class gets each THEORY subject at most once a day.
        # Labs are exempt - several batches / blocks on one day are legitimate.
        if (not session.is_lab
                and (session.class_id, session.subject_id, day) in self.theory_subject_day):
            return False
        if (self.class_day_count[(session.class_id, day)] + session.block_length
                > self.max_per_day):
            return False
        faculty_cap = self.static["faculty_max_load"].get(session.faculty_id)
        if faculty_cap is not None and (
                self.faculty_week_count[session.faculty_id] + session.block_length > faculty_cap):
            return False
        for cell in cells:
            if cell[1] in self.static["break_periods"]:      # nothing is taught in a break
                return False
            if cell in self.static["faculty_unavail"].get(session.faculty_id, ()):
                return False
            if cell in self.static["room_unavail"].get(room_id, ()):
                return False
            if cell in self.faculty_busy[session.faculty_id]:
                return False
            if cell in self.class_busy[session.class_id]:
                return False
            if cell in self.room_busy[room_id]:
                return False
        return True

    def place(self, session, room_id, day, start):
        cells = self.periods_of(session, day, start)
        for cell in cells:
            self.faculty_busy[session.faculty_id].add(cell)
            self.class_busy[session.class_id].add(cell)
            self.room_busy[room_id].add(cell)
        self.class_day_count[(session.class_id, day)] += session.block_length
        self.faculty_week_count[session.faculty_id] += session.block_length
        if not session.is_lab:
            self.theory_subject_day.add((session.class_id, session.subject_id, day))
        self.assignment[session.id] = (room_id, day, start)

    def unplace(self, session, room_id, day, start):
        cells = self.periods_of(session, day, start)
        for cell in cells:
            self.faculty_busy[session.faculty_id].discard(cell)
            self.class_busy[session.class_id].discard(cell)
            self.room_busy[room_id].discard(cell)
        self.class_day_count[(session.class_id, day)] -= session.block_length
        self.faculty_week_count[session.faculty_id] -= session.block_length
        if not session.is_lab:
            self.theory_subject_day.discard((session.class_id, session.subject_id, day))
        del self.assignment[session.id]


def backtracking_search(sessions_ordered, state, rnd, deadline):
    """
    Depth-first backtracking with randomised (least-constraining-ish) value
    ordering. Returns True if every session was placed.
    """
    if not sessions_ordered:
        return True
    if time.time() > deadline:
        return False

    session = sessions_ordered[0]
    rest = sessions_ordered[1:]

    slots = candidate_slots(session, state.working_days, state.periods_per_day,
                            state.static["break_periods"])
    rnd.shuffle(slots)
    rooms = list(state.room_pool(session))
    rnd.shuffle(rooms)

    for day, start in slots:
        for room in rooms:
            if state.fits(session, room["id"], day, start):
                state.place(session, room["id"], day, start)
                if backtracking_search(rest, state, rnd, deadline):
                    return True
                state.unplace(session, room["id"], day, start)
        if time.time() > deadline:
            return False
    return False


# ---------------------------------------------------------------------------
# Soft-constraint scoring: Total Penalty = W1*Gaps + W2*Consecutive
#                           + W3*Imbalance + W4*RoomInefficiency
# ---------------------------------------------------------------------------
W1_GAPS = 10
W2_CONSECUTIVE = 6
W3_IMBALANCE = 4
W4_ROOM_SPREAD = 1


def score_assignment(sessions, assignment, working_days, periods_per_day, max_consecutive,
                     break_periods=()):
    by_class_day = defaultdict(list)     # (class,day) -> [period,...]
    by_faculty_day = defaultdict(list)   # (faculty,day) -> [period,...]
    by_faculty_day_count = defaultdict(int)
    rooms_used = set()

    sess_by_id = {s.id: s for s in sessions}
    for sid, (room_id, day, start) in assignment.items():
        s = sess_by_id[sid]
        for k in range(s.block_length):
            by_class_day[(s.class_id, day)].append(start + k)
            by_faculty_day[(s.faculty_id, day)].append(start + k)
        by_faculty_day_count[(s.faculty_id, day)] += s.block_length
        rooms_used.add(room_id)

    # Gap penalty: free periods strictly between the first and last lecture
    # of a class on a given day. A break period is not a "free" period - a
    # class with lectures before and after lunch has no gap because of lunch.
    gap_penalty = 0
    for (_cid, _day), periods in by_class_day.items():
        occupied = set(periods)
        if len(occupied) < 2:
            continue
        for p in range(min(occupied), max(occupied) + 1):
            if p not in occupied and p not in break_periods:
                gap_penalty += 1

    # Consecutive-lecture penalty for faculty: runs longer than max_consecutive
    consecutive_penalty = 0
    for (_fid, _day), periods in by_faculty_day.items():
        periods = sorted(set(periods))
        run = 1
        for i in range(1, len(periods)):
            if periods[i] == periods[i - 1] + 1:
                run += 1
            else:
                if run > max_consecutive:
                    consecutive_penalty += (run - max_consecutive)
                run = 1
        if run > max_consecutive:
            consecutive_penalty += (run - max_consecutive)

    # Faculty workload imbalance: stdev of daily lecture counts per faculty
    imbalance_penalty = 0
    per_faculty = defaultdict(list)
    for (fid, day), cnt in by_faculty_day_count.items():
        per_faculty[fid].append(cnt)
    for fid, counts in per_faculty.items():
        full = counts + [0] * (working_days - len(counts))
        if len(full) > 1:
            imbalance_penalty += statistics.pstdev(full)

    # Room-usage spread (mild bonus for using fewer distinct rooms per day
    # is NOT desired; instead we lightly penalise leaving rooms unused a lot
    # -- kept simple: penalise the *count* of distinct rooms touched, as a
    # crude proxy for fragmentation).
    room_penalty = len(rooms_used) * 0.01

    total = (W1_GAPS * gap_penalty + W2_CONSECUTIVE * consecutive_penalty
             + W3_IMBALANCE * imbalance_penalty + W4_ROOM_SPREAD * room_penalty)

    breakdown = {
        "gap_penalty": gap_penalty,
        "consecutive_penalty": consecutive_penalty,
        "imbalance_penalty": round(imbalance_penalty, 2),
        "room_penalty": round(room_penalty, 3),
        "total_penalty": round(total, 2),
    }
    return total, breakdown


# ---------------------------------------------------------------------------
# Conflict-detection / validation algorithm (independent check, used both
# after generation and as a standalone "verify timetable" utility).
# ---------------------------------------------------------------------------
def detect_conflicts(sessions, assignment, static=None):
    """Returns a list of human-readable conflict descriptions (should be empty).
    `static` (from build_static_domains) is optional; when given, the check
    also verifies every room is big enough for its session."""
    conflicts = []
    seen_faculty = {}
    seen_class = {}
    seen_room = {}
    seen_theory = set()    # (class_id, subject_id, day) of theory sessions
    sess_by_id = {s.id: s for s in sessions}
    for sid, (room_id, day, start) in assignment.items():
        s = sess_by_id[sid]
        if not s.is_lab:
            theory_key = (s.class_id, s.subject_id, day)
            if theory_key in seen_theory:
                conflicts.append(f"Class {s.class_name} has {s.subject_name} more than once on day {day}")
            seen_theory.add(theory_key)
        if static is not None:
            seats = static["room_capacity"].get(room_id, 0)
            if seats < s.required_capacity:
                conflicts.append(
                    f"Room {room_id} holds {seats} but {s.class_name}/{s.subject_name} "
                    f"needs {s.required_capacity}")
        for k in range(s.block_length):
            cell = (day, start + k)
            if static is not None and (start + k) in static["break_periods"]:
                conflicts.append(f"{s.class_name}/{s.subject_name} placed in a break period "
                                 f"at day {day} period {start+k}")
            fkey = (s.faculty_id, cell)
            ckey = (s.class_id, cell)
            rkey = (room_id, cell)
            if fkey in seen_faculty:
                conflicts.append(f"Faculty {s.faculty_name} double-booked at day {day} period {start+k}")
            seen_faculty[fkey] = sid
            if ckey in seen_class:
                conflicts.append(f"Class {s.class_name} double-booked at day {day} period {start+k}")
            seen_class[ckey] = sid
            if rkey in seen_room:
                conflicts.append(f"Room {room_id} double-booked at day {day} period {start+k}")
            seen_room[rkey] = sid
    return conflicts


# ---------------------------------------------------------------------------
# GENETIC ALGORITHM optimiser
# ---------------------------------------------------------------------------
# A pure random-restart search (try a fresh shuffle, keep the best) wastes
# every attempt that isn't the winner - it never *learns* from good partial
# orderings. A Genetic Algorithm instead evolves a POPULATION of session
# orderings across generations:
#
#   Chromosome  = a permutation of session ids (the order in which the CSP
#                 backtracking decoder places them) + an integer seed that
#                 controls the decoder's domain-shuffle (which day/period/
#                 room it tries first for each session).
#   Decode      = run the existing CSP backtracking search using that
#                 ordering + seed -> a complete, HARD-CONSTRAINT-SAFE
#                 timetable (or a failure).
#   Fitness     = -(soft-constraint penalty) of the decoded timetable,
#                 with a heavy additional penalty for any undecoded/failed
#                 chromosome so the search is pushed toward full feasibility
#                 first, and toward low gaps/imbalance second.
#   Selection   = tournament selection (pick k random individuals, keep the
#                 fittest) - simple and keeps enough diversity to escape
#                 local optima.
#   Crossover   = ORDER CROSSOVER (OX): a classic operator for permutation
#                 chromosomes. A contiguous slice of parent A's ordering is
#                 copied verbatim into the child; the remaining sessions are
#                 filled in the order they appear in parent B. This preserves
#                 relative ordering information from both parents without
#                 producing an invalid (non-permutation) chromosome.
#   Mutation    = swap-mutation: with small probability, swap two positions
#                 in the ordering (and/or re-roll the decode seed) to inject
#                 new structure the crossover alone couldn't reach.
#   Elitism     = the best chromosome of each generation is always carried
#                 into the next, so fitness never regresses.
# ---------------------------------------------------------------------------

class Chromosome:
    __slots__ = ("order", "seed")

    def __init__(self, order, seed):
        self.order = order      # list of session ids, a permutation
        self.seed = seed        # int, drives decoder's domain shuffling


def _random_chromosome(session_ids, rnd):
    order = list(session_ids)
    rnd.shuffle(order)
    return Chromosome(order, rnd.randrange(10 ** 9))


def _order_crossover(parent_a, parent_b, rnd):
    """OX: classic permutation crossover."""
    n = len(parent_a.order)
    if n < 2:
        # A single lecture or lab block has only one possible ordering.
        return Chromosome(list(parent_a.order), parent_a.seed)
    i, j = sorted(rnd.sample(range(n), 2))
    child_order = [None] * n
    child_order[i:j] = parent_a.order[i:j]
    taken = set(child_order[i:j])
    fill_values = [g for g in parent_b.order if g not in taken]
    fi = 0
    for pos in range(n):
        if child_order[pos] is None:
            child_order[pos] = fill_values[fi]
            fi += 1
    child_seed = rnd.choice([parent_a.seed, parent_b.seed]) ^ rnd.randrange(10 ** 6)
    return Chromosome(child_order, child_seed)


def _swap_mutate(chromo, rnd, rate=0.15):
    order = list(chromo.order)
    if rnd.random() < rate and len(order) >= 2:
        i, j = rnd.sample(range(len(order)), 2)
        order[i], order[j] = order[j], order[i]
    seed = chromo.seed
    if rnd.random() < rate:
        seed = rnd.randrange(10 ** 9)
    return Chromosome(order, seed)


def _decode(chromosome, sessions_by_id, working_days, periods_per_day, max_per_day,
            static, deadline):
    """Turn a chromosome into a concrete (possibly incomplete) assignment via
    the CSP backtracking decoder, using the chromosome's own ordering."""
    rnd = random.Random(chromosome.seed)
    ordered_sessions = [sessions_by_id[sid] for sid in chromosome.order]
    state = SearchState(working_days, periods_per_day, max_per_day, static)
    complete = backtracking_search(ordered_sessions, state, rnd, deadline)
    return state.assignment, complete


def genetic_algorithm_search(sessions, working_days, periods_per_day, max_per_day,
                              max_consecutive, static, population_size=24,
                              generations=18, tournament_k=3, elitism=2,
                              time_budget_seconds=8, log=None):
    sessions_by_id = {s.id: s for s in sessions}
    session_ids = [s.id for s in sessions]
    rnd = random.Random(1234567)
    deadline = time.time() + time_budget_seconds

    population = [_random_chromosome(session_ids, rnd) for _ in range(population_size)]

    best_assignment = None
    best_score = None
    best_breakdown = None
    generations_run = 0
    decode_calls = 0

    for gen in range(generations):
        if time.time() > deadline:
            break
        generations_run += 1

        evaluated = []  # (fitness_desc, score, breakdown, assignment, chromosome, complete)
        per_decode_deadline = min(deadline, time.time() +
                                   max(0.05, time_budget_seconds / (generations * population_size / 4)))
        for chromo in population:
            if time.time() > deadline:
                break
            assignment, complete = _decode(chromo, sessions_by_id, working_days, periods_per_day,
                                            max_per_day, static, per_decode_deadline)
            decode_calls += 1
            missing = len(sessions) - len(assignment)
            score, breakdown = score_assignment(sessions, assignment, working_days,
                                                 periods_per_day, max_consecutive,
                                                 static["break_periods"])
            # Infeasible/partial chromosomes are pushed far behind feasible ones.
            fitness_penalty = score + missing * 100000
            evaluated.append((fitness_penalty, score, breakdown, assignment, chromo, complete))

        if not evaluated:
            break

        evaluated.sort(key=lambda t: t[0])
        gen_best = evaluated[0]
        if gen_best[5] and (best_score is None or gen_best[1] < best_score):
            best_assignment = dict(gen_best[3])
            best_score = gen_best[1]
            best_breakdown = gen_best[2]

        if log is not None:
            log.append({
                "generation": gen,
                "best_fitness_penalty": round(gen_best[0], 2),
                "best_feasible_score": (round(best_score, 2) if best_score is not None else None),
                "population_size": len(evaluated),
            })

        if time.time() > deadline:
            break

        # ---- next generation: elitism + tournament selection + OX + mutation
        elites = [t[4] for t in evaluated[:elitism]]
        new_population = list(elites)
        while len(new_population) < population_size:
            pa = min(rnd.sample(evaluated, min(tournament_k, len(evaluated))), key=lambda t: t[0])[4]
            pb = min(rnd.sample(evaluated, min(tournament_k, len(evaluated))), key=lambda t: t[0])[4]
            child = _order_crossover(pa, pb, rnd)
            child = _swap_mutate(child, rnd)
            new_population.append(child)
        population = new_population

    return {
        "best_assignment": best_assignment,
        "best_score": best_score,
        "best_breakdown": best_breakdown,
        "generations_run": generations_run,
        "decode_calls": decode_calls,
    }


# ---------------------------------------------------------------------------
# Top-level orchestration
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# LOCAL SEARCH REFINEMENT (simulated annealing over single-session moves)
# ---------------------------------------------------------------------------
# The GA is good at finding a decent global structure quickly, but its
#"moves" are entire re-decodes driven by ordering changes - a blunt
# instrument for fine-tuning. Once we have a feasible timetable, a much
# cheaper and more precise move is available: relocate ONE session at a
# time to a different (day, period, room) and see if the penalty drops.
#
# This is simulated annealing: we always accept an improving move, and
# *sometimes* accept a slightly worse move (probability shrinking as the
# "temperature" cools) so the search can escape local optima instead of
# getting stuck the moment it finds the first thing it can't improve on.
# Every candidate move is validated against the SAME hard-constraint checks
# as the CSP decoder, so the timetable can never become infeasible partway
# through refinement - only its soft-constraint quality changes.
# ---------------------------------------------------------------------------
def local_search_refine(sessions, assignment, working_days, periods_per_day,
                         max_per_day, static, max_consecutive,
                         time_budget_seconds=4, seed=42):
    sess_by_id = {s.id: s for s in sessions}

    state = SearchState(working_days, periods_per_day, max_per_day, static)
    for sid, (room_id, day, start) in assignment.items():
        state.place(sess_by_id[sid], room_id, day, start)

    rnd = random.Random(seed)
    current_score, _ = score_assignment(sessions, state.assignment, working_days,
                                         periods_per_day, max_consecutive,
                                         static["break_periods"])
    best_assignment = dict(state.assignment)
    best_score = current_score

    deadline = time.time() + time_budget_seconds
    session_ids = list(sess_by_id.keys())
    if not session_ids:
        return best_assignment, best_score

    iterations = 0
    max_iterations = max(200, 60 * len(session_ids))
    initial_temp = max(1.0, current_score * 0.1)

    while time.time() < deadline and iterations < max_iterations:
        iterations += 1
        progress = iterations / max_iterations
        temperature = initial_temp * (1 - progress) + 0.01

        sid = rnd.choice(session_ids)
        session = sess_by_id[sid]
        old_room, old_day, old_start = state.assignment[sid]
        state.unplace(session, old_room, old_day, old_start)

        slots = candidate_slots(session, working_days, periods_per_day,
                                static["break_periods"])
        rnd.shuffle(slots)
        rooms = list(state.room_pool(session))
        rnd.shuffle(rooms)

        moved = False
        for day, start in slots[:12]:          # cap the neighbourhood size per step
            for room in rooms[:4]:
                if state.fits(session, room["id"], day, start):
                    state.place(session, room["id"], day, start)
                    new_score, _ = score_assignment(sessions, state.assignment, working_days,
                                                      periods_per_day, max_consecutive,
                                                      static["break_periods"])
                    delta = new_score - current_score
                    if delta <= 0 or rnd.random() < math.exp(-delta / temperature):
                        current_score = new_score
                        moved = True
                        if new_score < best_score:
                            best_score = new_score
                            best_assignment = dict(state.assignment)
                    else:
                        state.unplace(session, room["id"], day, start)
                    break
            if moved:
                break

        if not moved:
            # revert to the original slot - the move was rejected
            state.place(session, old_room, old_day, old_start)

    return best_assignment, best_score


def generate_timetable_ga(population_size=24, generations=18, time_budget_seconds=8,
                           refine_seconds=4):
    """Genetic-algorithm-driven generation with a local-search refinement
    pass at the end (recommended default, best overall quality)."""
    conn = get_conn()

    problems = validate_setup(conn)
    if problems:
        conn.close()
        return {"status": "failed", "message": " ".join(problems), "setup_problems": problems}

    cfg = dict_rows(conn.execute("SELECT * FROM config WHERE id=1"))[0]
    working_days = cfg["working_days"]
    periods_per_day = cfg["periods_per_day"]
    max_per_day = cfg["max_lectures_per_day_per_class"]
    max_consecutive = cfg["max_consecutive_for_faculty"]

    sessions = build_sessions(conn)
    if not sessions:
        conn.close()
        return {"status": "failed", "message": "No class-subject-faculty assignments defined yet."}

    static = build_static_domains(conn, working_days, periods_per_day)

    ga_log = []
    result = genetic_algorithm_search(
        sessions, working_days, periods_per_day, max_per_day, max_consecutive, static,
        population_size=population_size, generations=generations,
        time_budget_seconds=time_budget_seconds, log=ga_log,
    )

    run_id = uuid.uuid4().hex[:12]
    best = result["best_assignment"]

    if best is None:
        conn.execute(
            "INSERT INTO generation_log (run_id, created_at, status, score, penalty_breakdown, message) "
            "VALUES (?, datetime('now'), 'failed', NULL, NULL, ?)",
            (run_id, f"GA ran {result['generations_run']} generations ({result['decode_calls']} decodes) "
                     f"without finding a fully feasible timetable. Constraints may be over-tight.")
        )
        conn.commit()
        conn.close()
        return {"status": "failed", "generations_run": result["generations_run"],
                "message": "No feasible timetable found within the time budget. "
                           "Try relaxing constraints or increasing the time budget."}

    score_before_refine = result["best_score"]
    if refine_seconds > 0:
        best, refined_score = local_search_refine(
            sessions, best, working_days, periods_per_day, max_per_day,
            static, max_consecutive, time_budget_seconds=refine_seconds,
        )
    else:
        refined_score = score_before_refine

    conflicts = detect_conflicts(sessions, best, static)
    final_score, final_breakdown = score_assignment(sessions, best, working_days,
                                                      periods_per_day, max_consecutive,
                                                      static["break_periods"])

    conn.execute("DELETE FROM timetable")
    sess_by_id = {s.id: s for s in sessions}
    for sid, (room_id, day, start) in best.items():
        s = sess_by_id[sid]
        for k in range(s.block_length):
            conn.execute(
                "INSERT INTO timetable (run_id, class_id, subject_id, faculty_id, room_id, day_index, period_index, batch_label) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (run_id, s.class_id, s.subject_id, s.faculty_id, room_id, day, start + k, s.batch_label)
            )

    # persist the conflict graph + colouring for the visualisation endpoint
    conn.execute("DELETE FROM conflict_graph_cache")
    adj = build_conflict_graph(sessions)
    for s in sessions:
        room_id, day, start = best[s.id]
        colour = day * periods_per_day + start
        conn.execute(
            "INSERT INTO conflict_graph_cache (run_id, session_key, class_name, subject_name, "
            "faculty_name, is_lab, degree, colour, day_index, period_index, batch_label) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, s.id, s.class_name, s.subject_name, s.faculty_name, int(s.is_lab),
             len(adj[s.id]), colour, day, start, s.batch_label)
        )
    edges_seen = set()
    for s in sessions:
        for nbr in adj[s.id]:
            key = tuple(sorted((s.id, nbr)))
            if key in edges_seen:
                continue
            edges_seen.add(key)
            conn.execute(
                "INSERT INTO conflict_graph_edges (run_id, a, b) VALUES (?,?,?)",
                (run_id, key[0], key[1])
            )

    import json
    conn.execute(
        "INSERT INTO generation_log (run_id, created_at, status, score, penalty_breakdown, message) "
        "VALUES (?, datetime('now'), 'success', ?, ?, ?)",
        (run_id, final_score, json.dumps(final_breakdown),
         f"GA: {result['generations_run']} generations, {result['decode_calls']} decode calls. "
         f"Local-search refinement: {round(score_before_refine, 2)} \u2192 {round(final_score, 2)}. "
         f"Conflicts detected on re-validation: {len(conflicts)}.")
    )
    conn.commit()
    conn.close()

    return {
        "status": "success",
        "run_id": run_id,
        "method": "genetic_algorithm_plus_local_search",
        "generations_run": result["generations_run"],
        "decode_calls": result["decode_calls"],
        "score": final_score,
        "score_before_refinement": score_before_refine,
        "penalty_breakdown": final_breakdown,
        "hard_conflicts_found": conflicts,
        "sessions_scheduled": len(best),
        "generation_log": ga_log,
    }


def generate_timetable(max_attempts=25, time_budget_seconds=8):
    conn = get_conn()

    problems = validate_setup(conn)
    if problems:
        conn.close()
        return {"status": "failed", "message": " ".join(problems), "setup_problems": problems}

    cfg = dict_rows(conn.execute("SELECT * FROM config WHERE id=1"))[0]
    working_days = cfg["working_days"]
    periods_per_day = cfg["periods_per_day"]
    max_per_day = cfg["max_lectures_per_day_per_class"]
    max_consecutive = cfg["max_consecutive_for_faculty"]

    sessions = build_sessions(conn)
    if not sessions:
        conn.close()
        return {"status": "failed", "message": "No class-subject-faculty assignments defined yet."}

    adj = build_conflict_graph(sessions)
    static = build_static_domains(conn, working_days, periods_per_day)

    best = None
    best_score = None
    best_breakdown = None
    attempts_used = 0
    deadline_global = time.time() + time_budget_seconds

    for attempt in range(max_attempts):
        if time.time() > deadline_global:
            break
        attempts_used += 1
        rnd = random.Random(attempt * 7919 + 13)
        ordered = order_by_degree(sessions, adj, shuffle_seed=attempt)
        state = SearchState(working_days, periods_per_day, max_per_day, static)
        per_attempt_deadline = min(deadline_global, time.time() + max(0.3, time_budget_seconds / max_attempts * 3))
        ok = backtracking_search(ordered, state, rnd, per_attempt_deadline)
        if not ok:
            continue
        score, breakdown = score_assignment(sessions, state.assignment, working_days,
                                             periods_per_day, max_consecutive,
                                             static["break_periods"])
        if best_score is None or score < best_score:
            best = dict(state.assignment)
            best_score = score
            best_breakdown = breakdown

    run_id = uuid.uuid4().hex[:12]

    if best is None:
        conn.execute(
            "INSERT INTO generation_log (run_id, created_at, status, score, penalty_breakdown, message) "
            "VALUES (?, datetime('now'), 'failed', NULL, NULL, ?)",
            (run_id, f"No feasible timetable found in {attempts_used} attempts. "
                     f"Try relaxing constraints (fewer required hours, more rooms/faculty availability).")
        )
        conn.commit()
        conn.close()
        return {"status": "failed", "attempts": attempts_used,
                "message": "No feasible timetable found. Constraints may be over-tight for the given data."}

    conflicts = detect_conflicts(sessions, best, static)

    conn.execute("DELETE FROM timetable")  # keep only latest run for simplicity
    sess_by_id = {s.id: s for s in sessions}
    for sid, (room_id, day, start) in best.items():
        s = sess_by_id[sid]
        for k in range(s.block_length):
            conn.execute(
                "INSERT INTO timetable (run_id, class_id, subject_id, faculty_id, room_id, day_index, period_index, batch_label) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (run_id, s.class_id, s.subject_id, s.faculty_id, room_id, day, start + k, s.batch_label)
            )

    import json
    conn.execute(
        "INSERT INTO generation_log (run_id, created_at, status, score, penalty_breakdown, message) "
        "VALUES (?, datetime('now'), 'success', ?, ?, ?)",
        (run_id, best_score, json.dumps(best_breakdown),
         f"Best of {attempts_used} attempts. Conflicts detected: {len(conflicts)}")
    )
    conn.commit()
    conn.close()

    return {
        "status": "success",
        "run_id": run_id,
        "attempts": attempts_used,
        "score": best_score,
        "penalty_breakdown": best_breakdown,
        "hard_conflicts_found": conflicts,
        "sessions_scheduled": len(best),
    }
