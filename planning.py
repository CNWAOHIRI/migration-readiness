"""Draft an evidence-linked migration plan from the assessment history."""

import json
from datetime import datetime, timezone


PLAN_OPTION = "managed-database-first"


def draft_plan(database, project):
    """Read the planning and latest assessments from one database snapshot."""
    row = database.execute("""
        WITH latest AS (
            SELECT id, report FROM assessments WHERE project = ?
            ORDER BY id DESC LIMIT 1
        ), draft AS (
            SELECT id, report FROM assessments
            WHERE project = ? AND json_extract(report, '$.recommended_option') = ?
                AND json_extract(report, '$.decision') = 'RECOMMEND_FOR_PLANNING'
            ORDER BY id DESC LIMIT 1
        )
        SELECT latest.id, latest.report, draft.id, draft.report,
               signoffs.reviewer, signoffs.signed_at, signoffs.note
        FROM latest LEFT JOIN draft ON 1 = 1
        LEFT JOIN plan_signoffs AS signoffs
            ON signoffs.project = ? AND signoffs.assessment_id = draft.id
    """, (project, project, PLAN_OPTION, project)).fetchone()
    if row is None or row[2] is None:
        return {
            "project": project, "status": "NO_DRAFT",
            "reason": "No database-first recommendation is available in the assessment history.",
        }

    latest_id, latest_body, draft_id, draft_body, reviewer, signed_at, note = row
    latest, assessment = json.loads(latest_body), json.loads(draft_body)
    limit = assessment["max_downtime_minutes"]
    current_option = latest.get("options", {}).get(PLAN_OPTION, {})
    blockers = []
    if latest_id != draft_id:
        checks = current_option.get("constraints", {})
        if checks.get("downtime") == "FAIL":
            minutes = current_option["evidence"]["downtime_minutes"]["value"]
            latest_limit = latest["max_downtime_minutes"]
            blockers.append(f"Latest rehearsal measured {minutes} minutes of downtime "
                            f"against the {latest_limit}-minute limit.")
        if checks.get("identity_compatibility") == "FAIL":
            blockers.append("The latest identity compatibility test failed.")
        if current_option.get("evidence_to_verify"):
            metrics = ", ".join(current_option["evidence_to_verify"]).replace("_", " ")
            blockers.append(f"Evidence still to verify: {metrics}.")
        if not blockers:
            blockers.append(
                f"The latest assessment no longer selects this option ({latest['decision']})."
            )

    status = "BLOCKED" if blockers else ("DRAFT_SIGNED_OFF" if reviewer else "DRAFT")
    signoff = (
        {"reviewer": reviewer, "signed_at": signed_at, "note": note,
         "status": "INVALIDATED" if blockers else "CURRENT"}
        if reviewer else None
    )
    return {
        "project": project,
        "status": status,
        "signoff": signoff,
        "option": PLAN_OPTION,
        "scope": assessment["options"][PLAN_OPTION]["description"],
        "based_on": {"assessment_id": draft_id, "source_revisions": assessment["source_revisions"]},
        "latest": {"assessment_id": latest_id, "source_revisions": latest["source_revisions"]},
        "blockers": blockers,
        "max_downtime_minutes": limit,
        "measured_downtime_minutes": assessment["options"][PLAN_OPTION]["evidence"]["downtime_minutes"]["value"],
        "steps": [
            {"id": "prepare", "after": [],
             "action": "Confirm database and portal compatibility. Record the source backup and validation checks."},
            {"id": "rehearse", "after": ["prepare"],
             "action": "Rehearse data migration and restoration. Measure interruption and rollback duration."},
            {"id": "approve", "after": ["rehearse"],
             "action": f"Confirm rehearsal downtime is within {limit} minutes. Have the delivery lead approve "
                       "the window, assign owners, and set an abort deadline that reserves measured rollback "
                       "time and a buffer within the downtime limit."},
            {"id": "cutover", "after": ["approve"],
             "action": "Move the database in the approved window and switch the existing portal to the target database."},
            {"id": "validate", "after": ["cutover"],
             "action": "Verify portal sign-in, database reads and writes, and data reconciliation. "
                       "Accept the cutover after the agreed checks pass."},
        ],
        "rollback_triggers": [
            "The cutover reaches the approved abort deadline before validation passes.",
            "A required sign-in, read/write, or data reconciliation check fails.",
        ],
        "rollback_action": "Use the rehearsed recovery procedure to restore the prior service. "
                           "Reconcile any writes made after the cutover before reopening.",
        "approvals_pending": ["Delivery lead", "Cutover window", "Task owners", "Abort deadline"],
    }


def sign_off(database, project, assessment_id, reviewer, note):
    """Record sign-off only if the reviewed assessment is still current."""
    if not reviewer.strip():
        raise ValueError("Reviewer name is required")
    with database:
        # Serialize the check and write with the monitor's evidence ingestion.
        database.execute("BEGIN IMMEDIATE")
        plan = draft_plan(database, project)
        if plan["status"] not in ("DRAFT", "DRAFT_SIGNED_OFF"):
            raise ValueError(f"{project} plan is {plan['status']} and cannot be signed off")
        current_id = plan["based_on"]["assessment_id"]
        if assessment_id != current_id:
            raise ValueError(
                f"Assessment {assessment_id} is stale. Review assessment {current_id} first."
            )
        existing = plan["signoff"]
        if existing and (existing["reviewer"], existing["note"]) != (reviewer, note):
            raise ValueError(f"Assessment {assessment_id} already has a recorded sign-off")
        if not existing:
            signed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            database.execute(
                "INSERT INTO plan_signoffs VALUES (?, ?, ?, ?, ?)",
                (project, assessment_id, reviewer, signed_at, note),
            )


def format_plan(plan):
    lines = [f"{plan['project']} | Plan status: {plan['status']}"]
    if plan["status"] == "NO_DRAFT":
        return "\n".join([*lines, plan["reason"]])
    lines.append(plan["scope"])
    for label, key in (("Draft evidence", "based_on"), ("Latest evidence", "latest")):
        record = plan[key]
        revisions = ", ".join(f"{source} {rev}" for source, rev in sorted(record["source_revisions"].items()))
        lines.append(f"{label} — assessment {record['assessment_id']} ({revisions}).")
    lines.extend(f"Blocker — {reason}" for reason in plan["blockers"])
    if plan["signoff"]:
        signoff = plan["signoff"]
        lines.append(f"Draft sign-off — {signoff['status'].lower()} | "
                     f"{signoff['reviewer']} | {signoff['signed_at']}")
        if signoff["note"]:
            lines.append(f"Reviewer note — {signoff['note']}")
    lines.append("\nDraft steps")
    for number, step in enumerate(plan["steps"], 1):
        lines.append(f"{number}. {step['action']}")
    lines.append("\nRollback triggers")
    lines.extend(f"- {trigger}" for trigger in plan["rollback_triggers"])
    lines.append(plan["rollback_action"])
    lines.append(f"Pending — {', '.join(plan['approvals_pending'])}.")
    return "\n".join(lines)
