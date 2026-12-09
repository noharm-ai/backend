"""Unit tests for the worklist's earliest validity filter
(infection_control_service._validity_over_after_course): an evaluation whose
validity is over on a course that stopped before it is left out, judged by the
course end the rule kept in `indicadores`, trusted only when the rule ran
after the validity ended."""

from datetime import datetime

from services.infection_control.infection_control_service import (
    _validity_over_after_course,
)

DRUG = 1
COURSE_START = datetime(2026, 12, 7, 6, 50)
VALID_UNTIL = datetime(2026, 12, 8, 23, 59, 59)
NOW = datetime(2026, 12, 9, 14, 0)
RUN_AFTER = datetime(2026, 12, 9, 10, 59)
RUN_BEFORE = datetime(2026, 12, 8, 8, 0)


def _features(*courses):
    """`indicadores` holding the given courses"""
    return {"courses": list(courses)}


def _course(start=COURSE_START, end="2026-12-08T17:59:00", id_drug=DRUG):
    """One running course as the rule keeps it"""
    return {"idDrug": id_drug, "start": start.isoformat(), "end": end}


def _over(features, recalculated_at=RUN_AFTER, valid_until=VALID_UNTIL, now=NOW):
    """Whether the filter leaves the evaluation out"""
    return _validity_over_after_course(
        id_drug=DRUG,
        course_start=COURSE_START,
        valid_until=valid_until,
        features=features,
        recalculated_at=recalculated_at,
        now=now,
    )


def test_left_out_when_the_course_stopped_before_the_validity():
    """Stopped at 17:59, valid until 23:59, the rule ran the next day"""
    assert _over(_features(_course())) is True


def test_kept_while_the_validity_is_not_over():
    """A validity still ahead is shown, whatever the course end"""
    assert _over(_features(_course()), now=datetime(2026, 12, 8, 20, 0)) is False


def test_kept_when_the_drug_runs_past_the_validity():
    """A course prescribed beyond the validity: a real expiry"""
    assert _over(_features(_course(end="2026-12-09T17:59:00"))) is False


def test_kept_when_the_end_was_saved_before_the_validity_ended():
    """The end comes from a run before the validity was over: a renewal since
    (not queued by prescalc) may carry the drug past it"""
    assert _over(_features(_course()), recalculated_at=RUN_BEFORE) is False


def test_kept_without_a_run():
    """No run time: the end can't be trusted"""
    assert _over(_features(_course()), recalculated_at=None) is False


def test_kept_for_an_open_ended_course_or_none_found():
    """No `end` (an open-ended CPOE order), no course of the drug, no
    `indicadores`: counts as running"""
    assert _over(_features(_course(end=None))) is False
    assert _over(_features(_course(id_drug=99))) is False
    assert _over(None) is False


def test_kept_when_a_date_cant_be_read():
    """A malformed date or one with an offset counts as running, never an
    error that would break the worklist"""
    assert _over(_features(_course(end="not a date"))) is False
    assert _over(_features(_course(end="2026-12-08T17:59:00+00:00"))) is False
    assert _over(_features({"idDrug": DRUG, "start": 1, "end": None})) is False


def test_reads_the_latest_course_starting_by_the_evaluated_one():
    """With two courses of the drug, the one the evaluation belongs to is the
    latest starting by its course start, not the first listed"""
    earlier = _course(start=datetime(2026, 12, 1, 8, 0), end="2026-12-03T08:00:00")
    evaluated = _course(end="2026-12-09T17:59:00")
    later = _course(start=datetime(2026, 12, 9, 12, 0), end="2026-12-08T00:00:00")

    assert _over(_features(earlier, evaluated, later)) is False
    assert _over(_features(later, evaluated, earlier)) is False
