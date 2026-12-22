"""Regression tests for first launch, sample replacement and session counts."""
from contextlib import closing
import secrets

import pytest

import auth
import database


@pytest.fixture()
def client():
    from app import app

    database.init_db()
    return app.test_client()


def set_up_user(monkeypatch, *, reset=False):
    password = secrets.token_urlsafe(20)
    monkeypatch.setattr("builtins.input", lambda _: "test-scheduler")
    monkeypatch.setattr(auth, "getpass", lambda _: password)
    auth.configure_admin(reset_password=reset)
    return {"username": "test-scheduler", "password": password}


@pytest.fixture()
def signed_in(client, monkeypatch):
    credentials = set_up_user(monkeypatch)
    assert client.post("/api/login", json=credentials).status_code == 200
    return client


def test_first_launch_and_password_change(client, monkeypatch):
    assert not client.application.debug
    with closing(database.get_conn()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    first = set_up_user(monkeypatch)
    set_up_user(monkeypatch)  # restart must not overwrite the existing password
    assert client.post("/api/login", json=first).status_code == 200
    client.post("/api/logout")
    second = set_up_user(monkeypatch, reset=True)
    assert client.post("/api/login", json=first).status_code == 401
    assert client.post("/api/login", json=second).status_code == 200
    with closing(database.get_conn()) as conn:
        rows = conn.execute("SELECT password_hash FROM users").fetchall()
        assert len(rows) == 1 and rows[0][0] != second["password"]


def test_sample_requires_sign_in(client):
    response = client.post("/api/seed-sample", json={"confirm_replace": True})
    assert response.status_code == 401


def test_sample_requires_explicit_confirmation(signed_in):
    signed_in.post("/api/classes", json={"name": "Keep me"})
    for body in (None, {}, {"confirm_replace": False}, {"confirm_replace": "true"}):
        response = signed_in.post("/api/seed-sample", json=body)
        assert response.status_code == 409
    assert [c["name"] for c in signed_in.get("/api/classes").json["classes"]] == ["Keep me"]


def test_sample_failure_rolls_back(signed_in):
    signed_in.post("/api/classes", json={"name": "Original"})
    with closing(database.get_conn()) as conn:
        conn.execute("""CREATE TRIGGER stop_sample BEFORE INSERT ON subjects
                        BEGIN SELECT RAISE(ABORT, 'cancel import'); END""")
    response = signed_in.post("/api/seed-sample", json={"confirm_replace": True})
    assert response.status_code == 409
    assert signed_in.get("/api/classes").json["classes"][0]["name"] == "Original"
    assert signed_in.get("/api/faculty").json["faculty"] == []


def test_sample_counts_match_solver(signed_in):
    assert signed_in.get("/api/class-subjects").json["session_count"] == 0
    assert signed_in.post("/api/seed-sample", json={"confirm_replace": True}).status_code == 200
    data = signed_in.get("/api/class-subjects").json
    assert data["session_count"] == 34
    assert data["period_count"] == 46
    with closing(database.get_conn()) as conn:
        import algorithm
        sessions = algorithm.build_sessions(conn)
        assert len(sessions) == data["session_count"]
        assert sum(s.block_length for s in sessions) == data["period_count"]
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1


@pytest.mark.parametrize("is_lab, length", [(False, 1), (True, 2)])
def test_one_session_can_be_generated(signed_in, is_lab, length):
    def add(endpoint, **data):
        response = signed_in.post("/api/" + endpoint, json=data)
        assert response.status_code == 200
        return response.json["id"]

    teacher = add("faculty", name="Teacher")
    group = add("classes", name="A", lab_batches=1)
    subject = add("subjects", name="Physics", is_lab=is_lab,
                  hours_per_week=length, lab_block_length=length)
    add("rooms", name="R1", room_type="lab" if is_lab else "lecture")
    signed_in.post("/api/class-subjects", json={
        "class_id": group, "subject_id": subject, "faculty_id": teacher,
    })
    assert signed_in.get("/api/class-subjects").json["session_count"] == 1
    response = signed_in.post("/api/generate", json={})
    assert response.status_code == 200
    assert response.json["status"] == "success"
    assert response.json["sessions_scheduled"] == 1
    assert response.json["hard_conflicts_found"] == []
    assert len(signed_in.get("/api/timetable/all").json["timetable"]) == length
    graph = signed_in.get("/api/conflict-graph").json
    assert len(graph["nodes"]) == 1 and graph["edges"] == []
