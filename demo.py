"""Replay a fictional change review without touching the live monitor."""
import json
from datetime import datetime
from pathlib import Path
import subprocess
import sys
import tempfile

from cutover import check_readiness, format_readiness


def replay(folder):
    def run(*args):
        command = [sys.executable, "pipeline.py", "--inbox", str(folder / "inbox"),
                   "--database", str(folder / "demo.db"), *args]
        return subprocess.check_output(command, cwd=Path(__file__).parent, text=True)

    for stage in ("baseline", "rehearsal-passed", "rehearsal-regressed", "rehearsal-recovered"):
        run("publish", stage)
        run("watch", "--once")
        print(stage, run("plan").splitlines()[0])

    print(run("show", "PORTAL-0428", "--history"))
    evidence = json.loads(Path(__file__).with_name("cutover-demo.json").read_text())
    print(run("sign-off", evidence["project"], "--assessment-id", str(evidence["assessment_id"]),
              "--reviewer", "Simulated reviewer"))
    plan = json.loads(run("plan", "--json"))
    # Evaluate the historical fixture before its fictional maintenance window.
    review_time = datetime.fromisoformat("2026-11-28T21:00:00+01:00")
    for minute, expected in [(25, "READY_FOR_CUTOVER_DECISION"), (26, "HOLD")]:
        evidence["rollback"]["abort_deadline"] = f"2026-11-28T22:{minute}:00+01:00"
        result = check_readiness(plan, evidence, as_of=review_time)
        print(f"Proposed rollback deadline 22:{minute}")
        print(format_readiness(result))
        if result["status"] != expected:
            raise RuntimeError(f"Expected {expected}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        replay(Path(folder))
