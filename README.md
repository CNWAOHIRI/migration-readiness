# Ores Tech IT Migration Readiness Agent

## Start here · Should the migration go ahead?

I designed and tested this prototype internally at Ores Tech for IT managers responsible for moving a service without exceeding its downtime allowance. I defined the evidence checks and tested how a recommendation changes when a rehearsal fails. All project records and approvals here are fictional.

**Read the demonstration without installing anything.** A team has 30 minutes to move a portal database. A 22-minute rehearsal supports planning. A later 45-minute rehearsal blocks it. After a successful 24-minute rehearsal, a reviewer can approve a fresh draft. The system never moves infrastructure.

- [Decision history and both deadline checks](replay.txt)
- [Separate local AI review](local-review.json) and [the records it cites](portal-demo.json). The pending identity test helps explain the HOLD recommendation.

**Where the model fits.** Qwen 3.5 runs locally through Ollama and reviews written evidence. Python checks references. The planning replay uses fixed rules and simulated approval, so anyone can reproduce the timing decision without downloading a model. Neither path calls Claude.

## Reproduce the examples

From the repository root with Python 3.12, run `python3 demo.py`. It creates temporary data, processes four updates, records fictional sign-off and checks both proposed deadlines. It removes its temporary database on exit.

For the separate language review, install and start Ollama, then run:

```sh
ollama pull qwen3.5:4b
python3 review.py portal-demo.json --workers 1
```

Compare the cited lines with the input records. Wording can vary between runs.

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

The proposed **22:25 rollback deadline** passes. Proposing **22:26** returns HOLD. Starting at 22:00 leaves 30 minutes, including three for rollback and two in reserve. Both checks run before the fictional window. The replay fixes the assessment date because the original window is historical. Live checks use the current clock.

## Optional Docker monitor

Use a fresh Compose project name for each independent run. The monitor reads shared files and runs offline. Run the Ollama review separately on the host.

```sh
export COMPOSE_PROJECT_NAME=review$(date +%s)
docker compose build monitor publisher
for stage in baseline rehearsal-passed rehearsal-regressed rehearsal-recovered
do
  docker compose run --rm publisher publish "$stage"
  docker compose run --rm monitor watch --once
done
docker compose run --rm monitor show PORTAL-0428 --history
docker compose run --rm monitor plan PORTAL-0428 --json
```

Review the plan before recording a fictional approval. For the clean example with assessment 4003:

```sh
docker compose run --rm monitor sign-off PORTAL-0428 --assessment-id 4003 --reviewer "Demo reviewer"
docker compose run --rm -T monitor readiness PORTAL-0428 --evidence - < cutover-demo.json
```

Expect HOLD when the fixture window has expired. Use the Python replay above to compare both deadlines at the original review time.
