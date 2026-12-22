"""Local administrator setup and password verification for ScheduleX."""

from contextlib import closing
from getpass import getpass

from flask import session
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_conn


def current_user():
    return session.get("user")


def verify_login(username, password):
    if not isinstance(username, str) or not isinstance(password, str):
        return None
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username=?", (username.strip(),)
        ).fetchone()
    if row and check_password_hash(row["password_hash"], password):
        return {"id": row["id"], "username": row["username"], "role": row["role"]}
    return None


def configure_admin(*, reset_password=False):
    """Set up the first account locally. Never collect setup credentials over HTTP."""
    with closing(get_conn()) as conn:
        has_admin = conn.execute("SELECT 1 FROM users WHERE role='admin' LIMIT 1").fetchone()
        if has_admin and not reset_password:
            return

        if reset_password:
            print("Change the password for an existing administrator.")
        else:
            print("First run — create your ScheduleX administrator account.")
        username = input("Username: ").strip()
        if not username:
            raise SystemExit("Enter a username and try again.")
        if reset_password and not conn.execute(
            "SELECT 1 FROM users WHERE username=? AND role='admin'", (username,)
        ).fetchone():
            raise SystemExit("No administrator with that username. No changes made.")

        while True:
            password = getpass("New password (at least 12 characters): ")
            if len(password.strip()) < 12:
                print("Use at least 12 characters. Try a longer passphrase.")
                continue
            if password == getpass("Confirm password: "):
                break
            print("Passwords did not match. Try again.")

        password_hash = generate_password_hash(password)
        with conn:
            if reset_password:
                conn.execute(
                    "UPDATE users SET password_hash=? WHERE username=? AND role='admin'",
                    (password_hash, username),
                )
            else:
                conn.execute(
                    "INSERT INTO users (username, password_hash, role) VALUES (?, ?, 'admin')",
                    (username, password_hash),
                )
        print("Password updated." if reset_password else "Administrator created.")
