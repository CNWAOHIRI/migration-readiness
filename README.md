# Ores Tech IT Migration Readiness Agent

A local prototype that watches synthetic enterprise migration data and recommends a migration option when the evidence supports one. It also drafts a plan, records human sign-off against a specific assessment, and checks whether a cutover can go ahead. It is built with Python, SQLite, Docker Compose, and a local Ollama model (`qwen3.5:4b`).

## Main components

| File | Responsibility |
|---|---|
| `review.py` | Runs the Testing, Rollback, and Scheduling specialists. Qwen can send a plain-language request to just some of them. Each specialist has its own prompt and source documents. Python checks every file and line reference and copies the exact source text into the report. |
| `large_demo.py` | Generates a synthetic archive of 30,000 document revisions across 1,000 projects. Projects can be found by ID, or by searching the indexed title and city, with environment and month filters. If a search matches more than one project, it lists the candidates before any specialist runs. |
| `advisor.py` | Checks each supplied option against measured downtime and identity compatibility requirements, then ranks the eligible options by expected maintenance savings. Qwen can explain the assessment in the detailed JSON output, but Python makes the recommendation. |
| `pipeline.py`, `compose.yaml` | Run a synthetic publisher and a polling monitor. Four feeds supply inventory, policy, rehearsal results, and operations estimates. The monitor keeps the latest revisions and the decision history in SQLite. Replayed stale data cannot overwrite newer evidence. |
| `planning.py` | Drafts a database-first plan from the assessment history. Sign-off is tied to a specific assessment ID. New evidence can block the plan and invalidate the sign-off, but the sign-off record is kept. |
| `cutover.py` | Checks the signed draft, evidence scope, task owners, approved window, and rollback rehearsal. It also checks that the abort deadline leaves enough time to recover. |

Demo fixtures: `portal-demo.json`, `advisor-demo.json`, `cutover-demo.json`.

The SQLite databases are not committed. `large_demo.py` and `advisor.py` regenerate them, and the pipeline keeps its state in a Docker volume.

## Verified walkthrough

The Docker pipeline was run end to end. For `PORTAL-0428`, the recommendation changed as new rehearsal evidence arrived:

| Rehearsal revision | Evidence | Result |
|---|---|---|
| 1 | Rehearsal results pending | Keep the current setup |
| 2 | 22 minutes of downtime, identity test passed | Recommend moving the database to a managed service first, leaving the portal where it is |
| 3 | 45 minutes of downtime against a 30-minute limit | Withdraw the recommendation and block the draft |
| 4 | 24 minutes of downtime, identity test passed | Produce a fresh draft, signed off against assessment `4003` |

The pre-cutover check passed at **22:25** and returned `HOLD` at **22:26**. The demo assumes the interruption starts at 22:00. The 30-minute limit has to cover 3 minutes of measured rollback time plus a 2-minute buffer, so 22:25 is the latest safe abort deadline.

## Running the demo

Start the monitor from the project folder:

```sh
docker compose up -d --build monitor
```

Then inspect a project:

```sh
docker compose exec monitor python pipeline.py show PORTAL-0428 --history
docker compose exec monitor python pipeline.py plan PORTAL-0428
docker compose exec -T monitor python pipeline.py readiness PORTAL-0428 \
  --evidence - < cutover-demo.json
```
