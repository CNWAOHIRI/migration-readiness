"""Generate and review a synthetic migration archive using SQLite and Ollama."""

import argparse
import json
import re
import sqlite3
import sys
from contextlib import closing
from datetime import date
from pathlib import Path

from review import DEFAULT_MODEL, SPECIALISTS, review, select_specialists


PROJECT_COUNT = 1000
BLOCKED_PROJECT = "PORTAL-0427"
DOCUMENT_TYPES = tuple(dict.fromkeys(
    filename for _, filenames in SPECIALISTS.values() for filename in filenames
))
PROJECT_TYPES = ("billing dashboard", "supplier workspace", "operations console",
                 "employee portal", "partner reporting", "customer portal")
CITIES = ("Prague", "Warsaw", "Bratislava", "Zagreb", "Ljubljana")
SEARCH_FILLER = frozenset(
    "a an the for of to in and on is find show me review readiness check "
    "project migration moving move cutover that will scheduled going live".split()
)


def catalog_details(number, environment):
    if number in (427, 428):
        city = "Budapest" if number == 427 else "Vienna"
        return "Customer portal", city, date(2026, 11, 28)
    if number == 429:
        return "Customer portal", "Budapest", date(2026, 12, 4)
    title = PROJECT_TYPES[number % len(PROJECT_TYPES)].title()
    city = CITIES[number % len(CITIES)]
    month = 10 if environment == "staging" else 12
    return title, city, date(2026, month, number % 25 + 1)


def documents(project, environment, blocked, cutover):
    """Create a coherent document set for one project snapshot."""
    heading = f"Project {project} | environment: {environment}"
    restore = (
        "Database restore procedure: not documented."
        if blocked
        else "Database restore procedure: restore approved backup and verify row counts."
    )
    test_status = "PENDING" if blocked else "PASS"
    calendar_date = date.fromordinal(cutover.toordinal() + int(blocked))
    rehearsal_date = date.fromordinal(cutover.toordinal() - 1)
    return {
        "migration-plan.md": (
            f"# {heading}\n"
            "In scope: customer portal and customer database.\n"
            f"Approved cutover: {cutover}.\n"
            "Reporting warehouse is outside this migration scope."
        ),
        "dependency-map.csv": (
            "project,environment,service,dependency,required_test\n"
            f"{project},{environment},portal,identity service,identity integration\n"
            f"{project},{environment},portal,portal service,portal smoke"
        ),
        "test-results.csv": (
            "project,environment,test,status\n"
            f"{project},{environment},portal smoke,PASS\n"
            f"{project},{environment},identity integration,{test_status}\n"
            f"{project},{environment},optional dashboard preview,SKIPPED"
        ),
        "rollback-runbook.md": (
            f"# {heading}\n"
            "Portal rollback: redeploy the last stable release.\n"
            f"{restore}\n"
            "Reporting warehouse restoration is outside this runbook."
        ),
        "cutover-calendar.csv": (
            "project,environment,event,date\n"
            f"{project},{environment},cutover rehearsal,{rehearsal_date}\n"
            f"{project},{environment},customer portal cutover,{calendar_date}"
        ),
    }


def archive_rows():
    for number in range(1, PROJECT_COUNT + 1):
        project = f"PORTAL-{number:04}"
        for environment in ("production", "staging"):
            _, _, cutover = catalog_details(number, environment)
            for revision, approval in ((1, "approved"), (2, "approved"), (3, "draft")):
                if project in (BLOCKED_PROJECT, "PORTAL-0428"):
                    # Only the authoritative production snapshot has its expected state.
                    blocked = (project == BLOCKED_PROJECT) == (
                        environment == "production" and revision == 2
                    )
                else:
                    blocked = (number + revision) % 7 == 0
                for filename, content in documents(project, environment, blocked, cutover).items():
                    yield project, environment, revision, approval, filename, content


def catalog_rows():
    for number in range(1, PROJECT_COUNT + 1):
        for environment in ("production", "staging"):
            title, city, cutover = catalog_details(number, environment)
            yield f"PORTAL-{number:04}", title, city, environment, cutover.isoformat()


def build_archive(path):
    if path.exists():
        raise ValueError(f"Archive already exists: {path}. Use it or choose another path.")
    with closing(sqlite3.connect(path)) as database, database:
        database.execute("BEGIN")
        database.execute("""
            CREATE TABLE documents (
                project TEXT NOT NULL, environment TEXT NOT NULL,
                revision INTEGER NOT NULL, approval TEXT NOT NULL,
                filename TEXT NOT NULL, content TEXT NOT NULL,
                PRIMARY KEY (project, environment, filename, revision)
            )
        """)
        database.execute("""
            CREATE INDEX approved_lookup
            ON documents(project, environment, filename, revision DESC)
            WHERE approval = 'approved'
        """)
        database.executemany("INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?)", archive_rows())
        database.execute("""
            CREATE VIRTUAL TABLE project_search USING fts5(
                project UNINDEXED, title, city, environment UNINDEXED, cutover UNINDEXED
            )
        """)
        database.executemany(
            "INSERT INTO project_search VALUES (?, ?, ?, ?, ?)", catalog_rows()
        )
    return PROJECT_COUNT * 2 * 3 * len(DOCUMENT_TYPES)


def retrieve(database, project, environment, filenames):
    """Find the latest approved version of each requested document."""
    dossier, sources = {}, {}
    for filename in filenames:
        row = database.execute("""
            SELECT revision, content FROM documents
            WHERE project = ? AND environment = ? AND filename = ?
                AND approval = 'approved'
            ORDER BY revision DESC LIMIT 1
        """, (project, environment, filename)).fetchone()
        if row is not None:
            revision, content = row
            dossier[filename] = content
            sources[filename] = revision
    return dossier, sources


def discover_project(database, description, explicit_environment, as_of):
    """Find project candidates with an indexed title-and-location search."""
    query = description.casefold()
    environments = set(re.findall(r"\b(?:production|staging)\b", query))
    if len(environments) > 1 or (
        explicit_environment and environments - {explicit_environment}
    ):
        raise ValueError("Specify one environment per search")
    environment = explicit_environment or next(iter(environments), "production")
    query = re.sub(r"\b(?:production|staging)\b", " ", query)

    period = ""
    if re.search(r"\bthis month\b", query):
        period = as_of.strftime("%Y-%m")
        query = re.sub(r"\bthis month\b", " ", query)

    words = set(re.findall(r"[^\W_]+", query)) - SEARCH_FILLER
    if not words:
        raise ValueError("Describe the project by its title or city")
    expression = " AND ".join(f'"{word}"' for word in sorted(words))
    matches = database.execute("""
        SELECT project, title, city, environment, cutover
        FROM project_search
        WHERE project_search MATCH ? AND environment = ? AND cutover LIKE ?
        ORDER BY project LIMIT 11
    """, (expression, environment, period + "%")).fetchall()
    columns = ("project", "title", "city", "environment", "catalog_cutover")
    return {
        "query": description,
        "environment": environment,
        "month": period or None,
        "matches": [dict(zip(columns, row)) for row in matches[:10]],
        "more_matches": len(matches) > 10,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("build", "run"))
    parser.add_argument("--database", type=Path, default=Path("migration-archive.sqlite3"))
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--project", help=f"Project ID (default: {BLOCKED_PROJECT})")
    target.add_argument("--find", help="Find a project by its title, city, and optional 'this month'")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today(),
                        help="Date for interpreting 'this month' (YYYY-MM-DD; defaults to today)")
    parser.add_argument("--environment", choices=("production", "staging"),
                        help="Environment (defaults to production)")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--task", help="Route to specialists based on this request")
    parser.add_argument("--retrieval-only", action="store_true", help="Search without calling Ollama")
    args = parser.parse_args()

    try:
        if args.command == "build":
            count = build_archive(args.database)
            print(f"Created {args.database} with {count:,} synthetic document revisions.")
            return

        project = args.project or BLOCKED_PROJECT
        environment = args.environment or "production"
        discovery = None
        uri = args.database.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as database:
            total = database.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            if args.find is not None:
                catalog = database.execute("""
                    SELECT 1 FROM sqlite_master WHERE name = 'project_search'
                """).fetchone()
                if catalog is None:
                    parser.error("This archive has no project search index. Build a new archive.")
                discovery = discover_project(database, args.find, args.environment, args.as_of)
                matches = discovery["matches"]
                if len(matches) != 1:
                    discovery["status"] = "AMBIGUOUS_PROJECT" if matches else "PROJECT_NOT_FOUND"
                    print(json.dumps({"discovery": discovery}, indent=2))
                    return
                project, environment = matches[0]["project"], matches[0]["environment"]
                discovery["status"] = "PROJECT_FOUND"
                print(f"Matched {project}: {matches[0]['title']} in {matches[0]['city']}.",
                      file=sys.stderr, flush=True)
            roles = tuple(SPECIALISTS)
            if args.task is not None:
                if args.retrieval_only:
                    parser.error("--retrieval-only searches all document types without task routing")
                roles = select_specialists(args.model, args.task)
            filenames = tuple(dict.fromkeys(
                name for role in roles for name in SPECIALISTS[role][1]
            ))
            dossier, sources = retrieve(database, project, environment, filenames)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))

    print(f"Retrieved {len(sources)} approved sources from {total:,} document revisions.",
          file=sys.stderr, flush=True)
    report = {
        "retrieval": {
            "archive_records": total,
            "project": project,
            "environment": environment,
            "approved_revisions": sources,
            "missing_sources": sorted(set(filenames) - sources.keys()),
        },
    }
    if discovery is not None:
        report["discovery"] = discovery
    if not args.retrieval_only:
        report.update(review(args.model, dossier, args.workers, roles=roles))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
