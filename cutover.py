"""Evaluate submitted cutover evidence against a signed draft."""

from datetime import datetime, timedelta, timezone


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("Expected a timestamp with a UTC offset")
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Timestamps must include a UTC offset")
    return parsed


def named(value):
    return isinstance(value, str) and bool(value.strip())


def check_readiness(plan, evidence, *, as_of=None):
    now = as_of or datetime.now(timezone.utc)
    checks = {}

    def record(name, passed, detail):
        checks[name] = {"status": "PASS" if passed else "BLOCKED", "detail": detail}

    def result():
        ready = all(check["status"] == "PASS" for check in checks.values())
        return {
            "project": plan["project"],
            "assessment_id": plan.get("based_on", {}).get("assessment_id"),
            "status": "READY_FOR_CUTOVER_DECISION" if ready else "HOLD",
            "checks": checks,
        }

    signed = plan["status"] == "DRAFT_SIGNED_OFF"
    detail = "The latest draft has a current human sign-off." if signed else (
        f"Plan status is {plan['status']}. A current signed draft is required."
    )
    record("draft sign-off", signed, detail)
    if not signed:
        return result()

    assessment_id = plan["based_on"]["assessment_id"]
    revision = plan["based_on"]["source_revisions"].get("rehearsal")
    bound = (
        evidence.get("project") == plan["project"]
        and type(evidence.get("assessment_id")) is int
        and evidence["assessment_id"] == assessment_id
    )
    record("evidence scope", bound, f"Evidence must identify {plan['project']} and assessment {assessment_id}."
           if not bound else f"Evidence identifies assessment {assessment_id}.")
    if not bound:
        return result()

    owners = evidence.get("owners") or {}
    if not isinstance(owners, dict):
        owners = {}
    owner_roles = [step["id"] for step in plan["steps"]] + ["rollback"]
    missing = [role for role in owner_roles if not named(owners.get(role))]
    record("task owners", not missing, f"Assign owners for {', '.join(missing)}."
           if missing else "Every cutover and rollback task has a named owner.")

    window = evidence.get("window") or {}
    start = end = None
    try:
        start, end = timestamp(window["start"]), timestamp(window["end"])
        if end <= start or start <= now:
            raise ValueError("The approved window must start in the future and end after its start")
        if not named(window.get("approved_by")) or not named(window.get("approval_reference")):
            raise ValueError("Provide the window approver and approval reference")
    except (TypeError, KeyError, ValueError) as error:
        record("approved window", False, f"Invalid or missing cutover window. {error}.")
    else:
        record("approved window", True, f"{window['approved_by']} approved the window in {window['approval_reference']}.")

    rollback = evidence.get("rollback") or {}
    if not isinstance(rollback, dict):
        rollback = {}
    duration, buffer = rollback.get("duration_minutes"), rollback.get("buffer_minutes")
    measured = (
        rollback.get("passed") is True
        and type(rollback.get("rehearsal_revision")) is int
        and rollback["rehearsal_revision"] == revision
        and type(duration) is int and duration > 0
        and named(rollback.get("evidence_reference"))
    )
    record("rollback rehearsal", measured, f"Rollback passed at rehearsal revision {revision} "
           f"and took {duration} minutes." if measured
           else f"Provide a passing rollback rehearsal record for revision {revision} with measured duration.")

    if checks["approved window"]["status"] != "PASS" or not measured:
        record("abort deadline", False, "An approved window and measured rollback duration are required.")
        return result()
    try:
        abort = timestamp(rollback.get("abort_deadline"))
        if type(buffer) is not int or buffer < 0:
            raise ValueError("Provide a nonnegative recovery buffer in whole minutes")
        allowed_minutes = plan["max_downtime_minutes"]
        finish_limit = min(end, start + timedelta(minutes=allowed_minutes))
        last_safe_abort = finish_limit - timedelta(minutes=duration + buffer)
        expected_finish = start + timedelta(minutes=plan["measured_downtime_minutes"])
        if abort < expected_finish:
            raise ValueError(f"Abort deadline is earlier than the measured cutover finish at {expected_finish.isoformat()}")
        if abort > last_safe_abort:
            raise ValueError(f"Abort deadline is too late. The latest safe deadline is {last_safe_abort.isoformat()}")
    except (OverflowError, ValueError) as error:
        record("abort deadline", False, str(error))
    else:
        record("abort deadline", True, f"The deadline reserves {duration} minutes for rollback plus "
               f"a {buffer}-minute buffer within the {allowed_minutes}-minute limit and approved window.")
    return result()


def format_readiness(report):
    lines = [f"{report['project']} | Cutover readiness: {report['status']}"]
    for name, check in report["checks"].items():
        lines.append(f"- {check['status']} — {name}. {check['detail']}")
    return "\n".join(lines)
