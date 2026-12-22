<<<<<<< HEAD
# ScheduleX

ScheduleX builds weekly college timetables around room capacity, teacher availability, lunch breaks and lab groups. Run it locally, inspect the result by class, teacher or room, then export a PDF or an Excel workbook.

[Watch the 31-second walkthrough](docs/schedulex-demo.mp4) · [Run locally](#run-locally) · [Compare the algorithms](#compare-the-algorithms) · [Run the tests](#run-the-tests)

![CSE-A timetable with colour-coded lectures, two-period lab blocks and daily lunch breaks](docs/timetable.png)

## Run locally

Use Python 3.12 and a terminal in the folder containing `requirements.txt`. The frontend runs directly in the browser.

**Windows PowerShell**

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe backend\app.py
```

**macOS or Linux**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python backend/app.py
```

On the first run, choose an administrator username and a password of at least 12 characters in the terminal. Type the password twice. The terminal hides the characters as you type. Open [ScheduleX](http://127.0.0.1:5000) and sign in with that account. Keep the terminal open while you work.

To stop the server, press **Ctrl+C**. To start it again, run the last command for your platform. To change the administrator password, stop the server and run that command with `--reset-password` at the end. Restart normally after the reset.

## Try the sample

1. Choose **Load sample data**. On a fresh installation, select **Replace data**. If you want to keep your existing records, select **Cancel** or press **Esc**.
2. Open **Who teaches what** to see the eight assignments. Under **Unavailable times & breaks**, check the daily lunch break.
3. Select **Create timetable** in the sidebar, then press **Create timetable**. Review the conflict count and penalty.
4. In **View timetables**, choose a class, teacher or room. Use **Download PDF** or **Download Excel**.
5. Open **Clash map** and hover over a dot to see its lesson details.

> **Replacing data is permanent.** The sample replaces teaching records, availability, breaks, timetables and run history. It keeps your administrator account. To back up your own data, stop the app and copy `backend/schedulex.db` outside the repository.

### Why 34 sessions occupy 46 periods

Each of two classes needs 11 theory periods. Each class also has three lab groups, and each group attends two double-period labs. The dashboard counts one double-period lab as one session.

| Activity | Sessions | Periods |
| --- | ---: | ---: |
| Theory across two classes | 22 | 22 |
| Labs across six groups | 12 | 24 |
| **Total** | **34** | **46** |

| [Dashboard](docs/dashboard.png) | [Clash map](docs/clash-map.png) |
| --- | --- |
| ![Dashboard with session count, penalty and teacher workloads](docs/dashboard.png) | ![Conflict graph with 34 sessions and 328 pairs that cannot overlap](docs/clash-map.png) |

## Compare the algorithms

The included example uses four teachers, four subjects, two classes and four rooms. Each class needs 23 of its 25 available periods. The table records one run on Python 3.12 with the default settings.

| Method | Result on the sample | Penalty |
| --- | --- | ---: |
| Backtracking with restarts | No complete timetable within 8 seconds | — |
| Genetic search with a backtracking decoder | 34 of 34 sessions placed | 54.14 |
| Same solution after simulated annealing | 34 of 34 placed, zero conflicts and zero class gaps | **24.43** |

Both searches had an eight-second limit. Refinement had up to four additional seconds. The last two rows show the same run before and after refinement. Timing and results can vary by machine. A timeout does not prove that a timetable is impossible.

Run the comparison against a temporary database. Your working timetable stays unchanged.

```powershell
.\.venv\Scripts\python.exe scripts\compare.py
```

On macOS or Linux, use `.venv/bin/python scripts/compare.py`.

### How the solver works

1. **Build sessions.** Expand each teaching assignment into individual lectures or consecutive lab blocks for each group.
2. **Check feasibility.** Reject obvious problems such as a class too large for every room or a teacher assigned more periods than their weekly limit.
3. **Find a timetable.** The baseline places highly connected sessions first. The genetic algorithm evolves different session orders and random seeds. Both use backtracking to place each session in a valid room and time slot.
4. **Improve the result.** Simulated annealing moves one session at a time. Early moves can temporarily increase the penalty to explore alternatives. The solver keeps the best valid result it finds.

The solver prevents teacher, class and room overlaps. It respects blocked periods, room type and capacity, daily class limits and weekly teaching loads. A class can have at most one theory session per subject each day. The graph connects sessions that share a teacher or class. Dot colours show days and rings mark labs.

A lower penalty means a better fit to the scheduling preferences. The score adds 10 points per class gap, 6 per excess consecutive teaching period, 4 times the sum of teachers' daily workload standard deviations and 0.01 per distinct room used.

## Run the tests

The suite covers scheduling constraints, single-session timetables, sample replacement and rollback, sign-in, schema migrations and exports. The included GitHub Actions workflow runs pytest on pushes and pull requests.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

On macOS or Linux, use `.venv/bin/python -m pytest -q`.

## Project layout

| Path | Purpose |
| --- | --- |
| [backend/algorithm.py](backend/algorithm.py) | Session expansion, constraint checks, search and scoring |
| [backend/app.py](backend/app.py) | Flask routes and local startup |
| [backend/auth.py](backend/auth.py) | Administrator setup, password hashing and sign-in |
| [backend/database.py](backend/database.py) | SQLite schema and migrations |
| [backend/sample_data.py](backend/sample_data.py) | Shared example for the app and comparison script |
| [backend/export.py](backend/export.py) | PDF and Excel generation with ReportLab and openpyxl |
| [frontend/](frontend/) | HTML, CSS and JavaScript dashboard |
| [tests/](tests/) | Automated tests using temporary databases |

## Scope and local data

- This version is intended for a local demo. Debug mode is off. The server listens on `127.0.0.1`. Changes require sign-in, while read-only API responses and exports remain accessible to anyone who can reach the server. Keep the app local when working with private records.
- A new installation has no preset account. If you reuse a database from an earlier version, reset its old administrator password before use.
- SQLite files and the local signing key in `backend/instance/` are ignored by Git. Keep these files out of public uploads.
- Lab groups meet sequentially with one teacher. Use weekly lab hours divisible by the block length because the solver rounds to whole blocks.
- The app stores the latest successful timetable. Regenerate after changing inputs. The search has a time limit and cannot guarantee an optimal solution.
=======
# ScheduliX-timtable-generation-system
ScheduleX is an intelligent college timetable generator that combines constraint satisfaction, genetic algorithms and simulated annealing to create conflict-free schedules while optimising faculty workload, room allocation and lab scheduling. Built with Python, Flask and SQLite.
>>>>>>> 8e166cd7ddaa258098d51b1409063e8a6e97440a
