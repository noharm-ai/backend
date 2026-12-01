"""Tests: infection control follow-up, the scheduled job's entry
(static.infection_control_sync), called by backend-private one admission at a
time"""

import json
from datetime import datetime, timedelta

from sqlalchemy import text

from models.main import db
from services.infection_control import infection_control_job_service
from static import infection_control_sync
from tests.conftest import session, session_commit
from tests.integration.infection_control.helpers import (
    CLOSED,
    INFECTION_CONTROL_QUEUE,
    NO_EVALUATION,
    PENDING,
    _hold_record,
    _open_pendings,
    _prescribe_today,
    _record,
    _suspend,
)
from utils.static_context import static_user_context


def _sync(admission_number, source=None):
    """Call the job entry for one admission, as backend-private does"""
    event = {"schema": "demo", "admission_number": admission_number}
    if source is not None:
        event["source"] = source
    response = json.loads(infection_control_sync(event, None))
    session_commit()

    assert response["status"] == "success", response
    return response["data"]


def test_job_applies_rule_to_followed_admission(infection_control, admission):
    """The entry runs the rule on the admission and commits it"""
    _prescribe_today(admission, job=False)
    assert NO_EVALUATION not in [p["tp_pendencia"] for p in _open_pendings(admission)]

    assert _sync(admission) == "processed"

    assert NO_EVALUATION in [p["tp_pendencia"] for p in _open_pendings(admission)]
    assert _record(admission)["tp_status"] == PENDING


def test_job_closes_admission_when_drug_stops(infection_control, admission):
    """A stopped drug closes the record, reported as a change"""
    id_prescription = _prescribe_today(admission)
    _suspend(id_prescription)

    assert _sync(admission) == "changed"

    assert _record(admission)["tp_status"] == CLOSED


def test_job_skips_admission_not_followed(infection_control, admission):
    """An admission without a record and nothing running is left alone"""
    assert _sync(admission) == "skipped"

    assert _record(admission) is None


def test_job_skips_admission_held_by_a_writer(infection_control, admission):
    """A record locked by a review save is skipped after the lock timeout, not waited for"""
    _prescribe_today(admission, job=False)

    _hold_record(admission)
    try:
        with static_user_context("demo") as user_context:
            outcome = infection_control_job_service.sync_followed_admission(
                schema="demo",
                admission_number=admission,
                user_context=user_context,
                lock_timeout_ms=100,
            )
            db.session.commit()
            db.session.remove()
    finally:
        session_commit()

    assert outcome == "skipped"
    assert NO_EVALUATION not in [p["tp_pendencia"] for p in _open_pendings(admission)]


def test_job_rejects_unknown_schema(infection_control, admission):
    """A schema that does not exist is refused before any query, as in prescalc"""
    response = json.loads(
        infection_control_sync(
            {"schema": "does_not_exist", "admission_number": admission}, None
        )
    )

    assert response["status"] == "error"
    assert response["message"] == "Schema Inexistente"


def _effect_logs(caplog, admission_number):
    """The effect events the job entry logged for the admission"""
    logs = []
    for record in caplog.records:
        try:
            data = json.loads(record.getMessage())
        except ValueError:
            continue
        if (
            isinstance(data, dict)
            and data.get("event") == "infection_control_rule_effect"
            and data.get("admissionNumber") == admission_number
        ):
            logs.append(data)
    return logs


def test_job_logs_what_the_rule_changed(infection_control, admission, caplog):
    """A call that opens a reason without changing the status is effective,
    though its outcome is only processed"""
    _prescribe_today(admission, job=False)

    with caplog.at_level("WARNING"):
        assert _sync(admission, source="full") == "processed"

    [log] = _effect_logs(caplog, admission)
    assert log["source"] == "full"
    assert log["mode"] == "FULL"
    assert log["outcome"] == "processed"
    assert log["effective"] is True
    assert log["ruleChanged"] is True
    assert log["opened"] == {"NO_EVALUATION": 1}
    assert log["statusBefore"] == PENDING
    assert log["statusAfter"] == PENDING
    assert log["summaryWritten"] is True
    assert log["durationMs"] >= 0


def test_job_logs_a_run_that_changes_nothing(infection_control, admission, caplog):
    """Running again on the same day writes nothing: not effective"""
    _prescribe_today(admission, job=False)
    _sync(admission)
    caplog.clear()

    with caplog.at_level("WARNING"):
        assert _sync(admission, source="full") == "processed"

    [log] = _effect_logs(caplog, admission)
    assert log["effective"] is False
    assert log["ruleChanged"] is False
    assert log["opened"] == {}
    assert log["resolved"] == {}
    assert log["summaryWritten"] is False
    assert log["coveredUntilMoved"] is False


def test_job_logs_resolved_reasons_and_closed_status(
    infection_control, admission, caplog
):
    """A stopped drug resolves its reasons and closes the record"""
    id_prescription = _prescribe_today(admission)
    _suspend(id_prescription)

    with caplog.at_level("WARNING"):
        assert _sync(admission) == "changed"

    [log] = _effect_logs(caplog, admission)
    assert log["source"] is None
    assert log["statusBefore"] == PENDING
    assert log["statusAfter"] == CLOSED
    assert sum(log["resolved"].values()) >= 1
    assert log["effective"] is True


def test_job_logs_what_queued_the_admission(infection_control, admission, caplog):
    """A queued admission logs the queue's reasons and how long it waited
    since first queued"""
    _prescribe_today(admission, job=False)
    first_queued = datetime.now() - timedelta(minutes=10)
    session.execute(
        text("DELETE FROM demo.fila_atendimento WHERE nratendimento = :admission"),
        {"admission": admission},
    )
    session.execute(
        text(
            "INSERT INTO demo.fila_atendimento "
            "(tp_fila, nratendimento, dt_fila, motivos, created_at) "
            "VALUES (:queue, :admission, :queued_at, :reasons, :created_at)"
        ),
        {
            "queue": INFECTION_CONTROL_QUEUE,
            "admission": admission,
            "queued_at": datetime.now(),
            "reasons": ["prescalc", "exams_cache"],
            "created_at": first_queued,
        },
    )
    session_commit()

    with caplog.at_level("WARNING"):
        _sync(admission, source="queue")

    [log] = _effect_logs(caplog, admission)
    assert log["source"] == "queue"
    assert log["queueReasons"] == ["prescalc", "exams_cache"]
    assert log["queueWaitSeconds"] >= 600


def test_job_logs_a_skipped_admission(infection_control, admission, caplog):
    """An admission not followed logs why it was skipped, and a source that
    is not text is left out"""
    with caplog.at_level("WARNING"):
        assert _sync(admission, source=123) == "skipped"

    [log] = _effect_logs(caplog, admission)
    assert log["outcome"] == "skipped"
    assert log["skippedBy"] == "not_followed"
    assert log["source"] is None
    assert "effective" not in log


def test_job_logs_a_call_that_raises(infection_control, admission, caplog, monkeypatch):
    """A rule that raises still logs the call, as an error with its type"""
    _prescribe_today(admission, job=False)

    def fail(**kwargs):
        """Stand in for a rule that raises"""
        raise ValueError("boom")

    monkeypatch.setattr(
        infection_control_job_service.rule, "sync_admission_with_effect", fail
    )

    with caplog.at_level("WARNING"):
        response = json.loads(
            infection_control_sync(
                {"schema": "demo", "admission_number": admission, "source": "full"},
                None,
            )
        )
    session_commit()

    assert response["status"] != "success"
    [log] = _effect_logs(caplog, admission)
    assert log["outcome"] == "error"
    assert log["errorType"] == "ValueError"
    assert log["source"] == "full"


def test_job_writes_when_the_rule_is_due_next(infection_control, admission, caplog):
    """A run keeps when the rule next needs to run (the course stopping, at
    the latest) and logs it"""
    _prescribe_today(admission, job=False)

    with caplog.at_level("WARNING"):
        _sync(admission)

    due = _record(admission)["dt_proximo_recalculo"]
    assert due is not None and due > datetime.now()
    [log] = _effect_logs(caplog, admission)
    assert log["dueBefore"] is None
    assert log["dueAfter"] == due.isoformat()
    assert log["dueLatenessSeconds"] is None


def test_job_logs_how_late_a_due_run_came(infection_control, admission, caplog):
    """A run after the due moment logs how late it came"""
    _prescribe_today(admission, job=False)
    _sync(admission)
    session.execute(
        text(
            "UPDATE demo.ci_atendimento SET dt_proximo_recalculo = :due "
            "WHERE nratendimento = :admission"
        ),
        {"due": datetime.now() - timedelta(hours=1), "admission": admission},
    )
    session_commit()
    caplog.clear()

    with caplog.at_level("WARNING"):
        _sync(admission)

    [log] = _effect_logs(caplog, admission)
    assert log["dueLatenessSeconds"] >= 3600
    assert log["dueAfter"] > log["dueBefore"]
