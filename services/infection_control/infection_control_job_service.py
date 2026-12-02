"""Service: infection control job, one admission of the scheduled sync

The scheduled job in backend-private lists the admissions of each schema (the
full run every followed one, the light run the ones queued for it in
fila_atendimento, see admission_queue_service) and calls
static.infection_control_sync for one admission at a time, waiting for each, so
a single backend invocation (and database session) per run is at work at once.
The rule itself lives only in this repository.

Either run dequeues the admission it applied the rule to, unless prescalc
queued it again meanwhile: that change may have come after the rule read the
prescriptions, so it stays for the next run.

The schema's mode decides which rule runs (infection_control_mode_service):
the full rule with INFECTION_CONTROL, the lite one (only the report's DOT/LOT,
run by the nightly lite run of backend-private) with INFECTION_CONTROL_LITE
alone. A schema with neither is skipped.

Each call logs what the rule changed (infection_control_rule_effect: ids,
counts and times only), with why it was called (`source`, sent by
backend-private: full, lite, queue, ...) and what queued it, to measure how
much of the job's work is useful. It is logged before the call's transaction
commits, so `effective` tells what the rule wrote in it; a call that raises
logs outcome "error" (and its error type) instead, and the commit failing
after the log shows up as the call's own error in backend-private.
"""

import json
import time
from datetime import datetime

from sqlalchemy.exc import OperationalError

from decorators.has_permission_decorator import Permission, has_permission
from models.enums import (
    AdmissionQueueEnum,
    InfectionControlModeEnum,
    InfectionControlOriginEnum,
)
from models.main import User, db
from repository import admission_queue_repository
from services.infection_control import infection_control_mode_service
from services.infection_control import infection_control_status_service as rule
from utils import db_utils, logger

JOB_USER_ID = 0
# a review save holding the record must not hold the job up
JOB_LOCK_TIMEOUT_MS = 2000
# postgres lock_not_available, raised when lock_timeout runs out
LOCK_NOT_AVAILABLE = "55P03"
# the longest call source logged, as sent by backend-private
SOURCE_MAX_LENGTH = 50


@has_permission(Permission.READ_STATIC)
def sync_followed_admission(
    schema: str,
    admission_number: int,
    user_context: User,
    lock_timeout_ms: int = JOB_LOCK_TIMEOUT_MS,
    source: str | None = None,
) -> str:
    """Apply the rule of the schema's mode to one followed admission, returning
    "processed", "changed" or "skipped" (not followed, held by a writer: the
    next run tries again, or a schema with neither mode), dequeue it and log
    what it changed"""
    db_utils.set_schema(schema)
    start = time.monotonic()
    log = {
        "event": "infection_control_rule_effect",
        "schema": schema,
        "admissionNumber": admission_number,
        "source": source[:SOURCE_MAX_LENGTH] if isinstance(source, str) else None,
    }

    mode = infection_control_mode_service.get_mode()
    if mode is None:
        return _logged("skipped", log, start, skippedBy="no_mode")
    log["mode"] = mode.name

    now = datetime.now()
    # read before the rule reads the prescriptions: queued again after this,
    # it stays queued
    entry = admission_queue_repository.get_queue_entry(
        queue=AdmissionQueueEnum.INFECTION_CONTROL, admission_number=admission_number
    )
    queued_at = entry.queued_at if entry is not None else None
    if entry is not None:
        log["queueReasons"] = list(entry.reasons or [])
        # since it was first queued: how long the change waited for the rule
        log["queueWaitSeconds"] = round((now - entry.created_at).total_seconds())

    try:
        admission, effect = rule.sync_admission_with_effect(
            admission_number=admission_number,
            schema=schema,
            origin=InfectionControlOriginEnum.JOB,
            user_id=JOB_USER_ID,
            now=now,
            lock_timeout_ms=lock_timeout_ms,
            lite=mode == InfectionControlModeEnum.LITE,
        )
    except OperationalError as e:
        if getattr(e.orig, "pgcode", None) != LOCK_NOT_AVAILABLE:
            _logged("error", log, start, errorType=type(e).__name__)
            raise

        # held by a writer: it stays queued
        db.session.rollback()
        return _logged("skipped", log, start, skippedBy="locked")
    except Exception as e:
        # failed calls stay in the measurement
        _logged("error", log, start, errorType=type(e).__name__)
        raise

    if queued_at is not None:
        admission_queue_repository.dequeue(
            queue=AdmissionQueueEnum.INFECTION_CONTROL,
            admission_number=admission_number,
            queued_at=queued_at,
        )

    # not followed: dequeued too, there is nothing to run until prescalc
    # follows it again
    if admission is None:
        return _logged("skipped", log, start, skippedBy="not_followed")

    log.update(effect.to_log())
    # apply_rule moves status_date only when the status changes
    outcome = "changed" if admission.status_date == now else "processed"
    return _logged(outcome, log, start)


def _logged(outcome: str, log: dict, start: float, **fields) -> str:
    """Log the call's effect event with its outcome and duration, returning the outcome"""
    # warning: production keeps only warnings of this logger (logging_config)
    logger.backend_logger.warning(
        json.dumps(
            {
                **log,
                **fields,
                "outcome": outcome,
                "durationMs": round((time.monotonic() - start) * 1000),
            }
        )
    )
    return outcome
