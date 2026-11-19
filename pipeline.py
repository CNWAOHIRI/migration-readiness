"""Watch synthetic company data feeds and update migration recommendations."""

import argparse
import json
import sqlite3
import sys
import time
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from advisor import HARD_METRICS, evaluate_options, format_recommendation
from cutover import check_readiness, format_readiness
from planning import draft_plan, format_plan, sign_off


FEEDS = ("inventory", "policy", "rehearsal", "operations")
DEMO_PROJECT = "PORTAL-0428"
DEMO_FIXTURE = Path(__file__).with_name("advisor-demo.json")


def feed_payloads(scenario):
    return {
        "inventory": {
            "environment": scenario["environment"], "current": scenario["current"],
            "options": [
                {"id": option["id"], "description": option["description"]}
                for option in scenario["options"]
            ],
        },
        "policy": scenario["constraints"],
        "rehearsal": {
            option["id"]: {metric: option["evidence"][metric] for metric in HARD_METRICS}
            for option in scenario["options"]
        },
        "operations": {
            option["id"]: option["evidence"]["maintenance_hours_per_week"]
            for option in scenario["options"]
        },
    }


def publish(inbox, stage, projects, source):
    """Publish immutable batches from independent simulated sources."""
    inbox.mkdir(parents=True, exist_ok=True)
    fixture = json.loads(DEMO_FIXTURE.read_text(encoding="utf-8"))
    if stage == "baseline":
        identifiers = [DEMO_PROJECT, *(f"FLEET-{number:05}" for number in range(1, projects))]
        revision = 1
    else:
        identifiers = [DEMO_PROJECT]
        source = "rehearsal"
        revision = {"rehearsal-passed": 2, "rehearsal-regressed": 3, "rehearsal-recovered": 4}[stage]

    batches = {feed: [] for feed in ((source,) if source else FEEDS)}
    for index, project in enumerate(identifiers):
        scenario = deepcopy(fixture)
        measurement = scenario["options"][1]["evidence"]
        if stage == "baseline" and project == DEMO_PROJECT:
            for metric in HARD_METRICS:
                measurement[metric] = {
                    "value": None, "kind": "missing", "source": "Rehearsal results pending."
                }
        elif stage == "rehearsal-regressed":
            measurement["downtime_minutes"].update(
                value=45, source="Synthetic follow-up rehearsal: interruption lasted 45 minutes."
            )
        elif stage == "rehearsal-recovered":
            measurement["downtime_minutes"].update(
                value=24, source="Synthetic recovery rehearsal: interruption lasted 24 minutes."
            )
        elif project != DEMO_PROJECT:
            scenario["constraints"]["max_downtime_minutes"] = (20, 30, 45)[index % 3]
            measurement["downtime_minutes"]["value"] = 14 + index % 35
            measurement["identity_compatible"]["value"] = index % 11 != 0
        payloads = feed_payloads(scenario)
        for feed, batch in batches.items():
            batch.append({"project": project, "revision": revision,
                          "payload": payloads[feed]})

    for feed, records in batches.items():
        path = inbox / f"{feed}-{uuid4().hex}.json"
        temporary = path.with_suffix(".partial")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump({"source": feed, "records": records}, stream)
        temporary.replace(path)
        print(f"Published {len(records):,} {feed} records at revision {revision}.", flush=True)


def initialize(database):
    database.executescript("""
        CREATE TABLE IF NOT EXISTS batches (
            filename TEXT PRIMARY KEY, error TEXT
        );
        CREATE TABLE IF NOT EXISTS snapshots (
            project TEXT, source TEXT, revision INTEGER, payload TEXT,
            PRIMARY KEY (project, source)
        );
        CREATE TABLE IF NOT EXISTS assessments (
            id INTEGER PRIMARY KEY, project TEXT, created_at TEXT,
            report TEXT
        );
        CREATE INDEX IF NOT EXISTS project_history ON assessments(project, id DESC);
        CREATE TABLE IF NOT EXISTS plan_signoffs (
            project TEXT NOT NULL, assessment_id INTEGER NOT NULL, reviewer TEXT NOT NULL,
            signed_at TEXT NOT NULL, note TEXT NOT NULL,
            PRIMARY KEY (project, assessment_id)
        );
    """)


def assess(database, project):
    rows = database.execute(
        "SELECT source, revision, payload FROM snapshots WHERE project = ?", (project,)
    )
    snapshots, versions = {}, {}
    for source, revision, payload in rows:
        snapshots[source] = json.loads(payload)
        versions[source] = revision
    missing = sorted(set(FEEDS) - snapshots.keys())
    if missing:
        return {"decision": "WAITING_FOR_FEEDS", "missing_feeds": missing,
                "source_revisions": versions}

    inventory = snapshots["inventory"]
    options = [
        {
            **option, "evidence": {
                **snapshots["rehearsal"][option["id"]],
                "maintenance_hours_per_week": snapshots["operations"][option["id"]],
            },
        }
        for option in inventory["options"]
    ]
    report = evaluate_options({
        "current": inventory["current"], "constraints": snapshots["policy"], "options": options,
    })
    report["environment"] = inventory["environment"]
    report["source_revisions"] = versions
    return report


def ingest(database, path):
    envelope = json.loads(path.read_text(encoding="utf-8"))
    source, records = envelope["source"], envelope["records"]
    if source not in FEEDS or not isinstance(records, list):
        raise ValueError("Expected a known feed and an array of source records")
    changed = set()
    with database:
        for record in records:
            project, revision, payload = record["project"], record["revision"], record["payload"]
            if (not isinstance(project, str) or not project.strip()
                    or type(revision) is not int or revision < 1 or not isinstance(payload, dict)):
                raise ValueError("Invalid project, revision, or payload")
            encoded = json.dumps(payload, sort_keys=True)
            previous = database.execute(
                "SELECT revision, payload FROM snapshots WHERE project = ? AND source = ?",
                (project, source),
            ).fetchone()
            if previous and previous[0] == revision and previous[1] != encoded:
                raise ValueError(f"{project}: conflicting {source} payloads at revision {revision}")
            updated = database.execute("""
                INSERT INTO snapshots VALUES (?, ?, ?, ?)
                ON CONFLICT(project, source) DO UPDATE
                SET revision = excluded.revision, payload = excluded.payload
                WHERE excluded.revision > snapshots.revision
            """, (project, source, revision, encoded))
            if updated.rowcount:
                changed.add(project)

        timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for project in sorted(changed):
            report = assess(database, project)
            database.execute("INSERT INTO assessments(project, created_at, report) VALUES (?, ?, ?)",
                             (project, timestamp, json.dumps(report)))
        database.execute("INSERT INTO batches(filename) VALUES (?)", (path.name,))
    return len(changed)


def poll(database, inbox):
    seen = {name for (name,) in database.execute("SELECT filename FROM batches")}
    for path in sorted(inbox.glob("*.json"), key=lambda item: (item.stat().st_mtime_ns, item.name)):
        if path.name in seen:
            continue
        try:
            changed = ingest(database, path)
        except (OSError, KeyError, TypeError, ValueError) as error:
            with database:
                database.execute("INSERT INTO batches VALUES (?, ?)", (path.name, str(error)))
            print(f"Rejected batch {path.name}: {error}", file=sys.stderr, flush=True)
        else:
            print(f"{path.name}: refreshed {changed:,} project assessments.", flush=True)


def show(database, project, history):
    rows = database.execute("""
        SELECT created_at, report FROM assessments WHERE project = ? ORDER BY id DESC
    """, (project,))
    if history:
        for timestamp, body in rows:
            report = json.loads(body)
            option = report.get("recommended_option") or ""
            print(f"{timestamp}  {report['decision']}  {option}  {json.dumps(report['source_revisions'])}")
        return
    newest = rows.fetchone()
    if newest is None:
        print(f"No feed records processed yet for {project}.")
        return
    timestamp, body = newest
    report = json.loads(body)
    print(f"{project} | {timestamp} | source revisions {json.dumps(report['source_revisions'])}")
    if report["decision"] == "WAITING_FOR_FEEDS":
        print(f"Waiting for {', '.join(report['missing_feeds'])}.")
    else:
        print(format_recommendation(report))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, default=Path("/inbox"))
    parser.add_argument("--database", type=Path, default=Path("/state/pipeline.sqlite3"))
    commands = parser.add_subparsers(dest="command", required=True)
    sender = commands.add_parser("publish")
    sender.add_argument("stage", choices=(
        "baseline", "rehearsal-passed", "rehearsal-regressed", "rehearsal-recovered",
    ))
    sender.add_argument("--projects", type=int, default=1000)
    sender.add_argument("--source", choices=FEEDS, help="Publish only this baseline feed")
    watcher = commands.add_parser("watch")
    watcher.add_argument("--once", action="store_true", help="Process available batches and exit")
    reader = commands.add_parser("show")
    reader.add_argument("project", nargs="?", default=DEMO_PROJECT)
    reader.add_argument("--history", action="store_true")
    planner = commands.add_parser("plan", help="Show a draft plan and its current evidence status")
    planner.add_argument("project", nargs="?", default=DEMO_PROJECT)
    planner.add_argument("--json", action="store_true")
    approval = commands.add_parser("sign-off", help="Record a human sign-off on a reviewed draft")
    approval.add_argument("project")
    approval.add_argument("--assessment-id", type=int, required=True)
    approval.add_argument("--reviewer", required=True)
    approval.add_argument("--note", default="")
    readiness = commands.add_parser("readiness", help="Check submitted evidence against a signed draft")
    readiness.add_argument("project", nargs="?", default=DEMO_PROJECT)
    readiness.add_argument("--evidence", required=True, help="JSON file path or '-' for standard input")
    readiness.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.command == "publish":
        if not 1 <= args.projects <= 10000:
            parser.error("--projects must be between 1 and 10000")
        if args.source and args.stage != "baseline":
            parser.error("--source applies to baseline batches")
        publish(args.inbox, args.stage, args.projects, args.source)
        return

    if args.command == "readiness":
        try:
            body = sys.stdin.read() if args.evidence == "-" else Path(args.evidence).read_text(encoding="utf-8")
            evidence = json.loads(body)
            if not isinstance(evidence, dict):
                raise ValueError("Evidence must be a JSON object")
        except (OSError, ValueError) as error:
            parser.error(str(error))

    args.database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(args.database)) as database:
        if args.command == "sign-off":
            initialize(database)
            try:
                sign_off(database, args.project, args.assessment_id, args.reviewer.strip(), args.note)
            except ValueError as error:
                parser.error(str(error))
            print(f"Draft sign-off recorded for {args.project}, assessment {args.assessment_id}.")
            return
        if args.command in ("show", "plan", "readiness"):
            if database.execute("SELECT 1 FROM sqlite_master WHERE name = 'assessments'").fetchone():
                if args.command == "show":
                    show(database, args.project, args.history)
                else:
                    initialize(database)
                    plan = draft_plan(database, args.project)
                    if args.command == "readiness":
                        report = check_readiness(plan, evidence)
                        print(json.dumps(report, indent=2) if args.json else format_readiness(report))
                    else:
                        print(json.dumps(plan, indent=2) if args.json else format_plan(plan))
            else:
                print("The monitor has not initialized its database yet.")
            return
        initialize(database)
        print(f"Watching {args.inbox} for source batches.", flush=True)
        while True:
            poll(database, args.inbox)
            if args.once:
                break
            time.sleep(2)


if __name__ == "__main__":
    main()
