"""Compare the two solvers on the demo dataset in an isolated temporary DB."""

from contextlib import closing
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import algorithm
import database
from sample_data import load_sample_data


def main():
    original_path = database.DB_PATH
    with TemporaryDirectory() as temp:
        try:
            database.DB_PATH = str(Path(temp) / "example.db")
            database.init_db()
            with closing(database.get_conn()) as conn, conn:
                load_sample_data(conn)
                sessions = algorithm.build_sessions(conn)
                print(f"{len(sessions)} sessions, {sum(s.block_length for s in sessions)} periods")
            # Both methods receive the same search budget. Report the optional
            # refinement separately using the very same GA solution.
            for label, solve in [("Backtracking", algorithm.generate_timetable),
                                 ("Genetic search", algorithm.generate_timetable_ga)]:
                start = perf_counter()
                result = solve(time_budget_seconds=8)
                elapsed = perf_counter() - start
                print(f"\n{label} ({elapsed:.2f} s including any refinement)")
                if result["status"] != "success":
                    print(result["message"])
                    continue
                if "score_before_refinement" in result:
                    print(f"Penalty before refinement: {result['score_before_refinement']:.2f}")
                print(f"Final penalty: {result['score']:.2f}")
                print(f"Sessions placed: {result['sessions_scheduled']}")
                print(f"Conflicts: {len(result['hard_conflicts_found'])}")
        finally:
            database.DB_PATH = original_path


if __name__ == "__main__":
    main()
