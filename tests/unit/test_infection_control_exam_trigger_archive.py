"""Unit tests for the exam trigger baseline read from the DynamoDB archive
(services.infection_control.exam_trigger_service._latest_archived).

When the `exame` table has no result of an exam a review turned a rule on for,
the baseline is the latest archived result up to the review. The archive is
optional: any failure, or an item that can't be read, leaves the baseline out
instead of failing the review save.
"""

from datetime import datetime, timedelta, timezone

import pytest

from services.infection_control import exam_trigger_service as exam_triggers

UNTIL = datetime(2026, 10, 7, 14, 0)


@pytest.fixture
def archive(monkeypatch):
    """Fake the DynamoDB archive, recording how it was read"""
    calls = []
    items = []

    def get_exams_by_patient_from_dynamodb(schema, id_patient):
        calls.append({"schema": schema, "id_patient": id_patient})
        return items

    monkeypatch.setattr(
        exam_triggers.exams_repository,
        "get_exams_by_patient_from_dynamodb",
        get_exams_by_patient_from_dynamodb,
    )
    return type("Archive", (), {"calls": calls, "items": items})


def _latest(sources, until=UNTIL):
    """The archived baselines of the patient for these sources"""
    return exam_triggers._latest_archived(
        schema="demo", id_patient=7, sources=sources, until=until
    )


def test_reads_the_archive_of_the_patient(archive):
    """The archive is read once, by schema and patient"""
    _latest({"pcru": {"pcr"}})

    assert archive.calls == [{"schema": "demo", "id_patient": 7}]


def test_a_failing_archive_leaves_the_baseline_out(monkeypatch):
    """A DynamoDB error is logged and gives no baseline: the review is still
    saved"""

    def fail(schema, id_patient):
        raise RuntimeError("dynamodb unavailable")

    monkeypatch.setattr(
        exam_triggers.exams_repository, "get_exams_by_patient_from_dynamodb", fail
    )
    logged = []
    monkeypatch.setattr(
        exam_triggers.logger.backend_logger, "error", lambda msg: logged.append(msg)
    )

    assert _latest({"pcru": {"pcr"}}) == {}
    assert len(logged) == 1
    assert "schema demo" in logged[0]


def test_the_latest_result_up_to_the_review_is_the_baseline(archive):
    """Among the archived results of an exam, the latest not after `until`
    wins, whatever order the archive returns them in; its unit is kept"""
    archive.items.extend(
        [
            {"tpexame": "pcr", "dtexame": "2026-10-02T08:00:00", "resultado": "3"},
            {
                "tpexame": "pcr",
                "dtexame": "2026-10-05T08:00:00",
                "resultado": "9.5",
                "unidade": "mg/dL",
            },
            {"tpexame": "pcr", "dtexame": "2026-10-04T08:00:00", "resultado": "7"},
        ]
    )

    latest = _latest({"pcru": {"pcr"}})

    assert latest["pcru"] == exam_triggers.ExamResult(
        exam_type="pcr",
        date=datetime(2026, 10, 5, 8, 0),
        raw_value=9.5,
        unit="mg/dL",
    )


def test_results_after_the_review_are_no_baseline(archive):
    """A result dated after `until` is not one the reviewer could have seen"""
    archive.items.extend(
        [
            {"tpexame": "pcr", "dtexame": "2026-10-03T08:00:00", "resultado": "4"},
            {"tpexame": "pcr", "dtexame": "2026-10-07T14:00:01", "resultado": "40"},
        ]
    )

    latest = _latest({"pcru": {"pcr"}})

    assert latest["pcru"].raw_value == 4


def test_a_result_exactly_at_the_review_counts(archive):
    """`until` itself is included"""
    archive.items.append(
        {"tpexame": "pcr", "dtexame": UNTIL.isoformat(), "resultado": "4"}
    )

    assert _latest({"pcru": {"pcr"}})["pcru"].date == UNTIL


def test_exam_types_match_ignoring_case_and_others_are_ignored(archive):
    """The archive's tpexame is matched in lower case; an exam no rule reads,
    or an item without a type, is skipped"""
    archive.items.extend(
        [
            {"tpexame": "PCR", "dtexame": "2026-10-03T08:00:00", "resultado": "4"},
            {"tpexame": "hb", "dtexame": "2026-10-03T08:00:00", "resultado": "12"},
            {"tpexame": None, "dtexame": "2026-10-03T08:00:00", "resultado": "1"},
            {"dtexame": "2026-10-03T08:00:00", "resultado": "1"},
        ]
    )

    latest = _latest({"pcru": {"pcr"}})

    assert set(latest) == {"pcru"}
    assert latest["pcru"].exam_type == "pcr"


def test_items_without_a_result_or_a_readable_date_are_skipped(archive):
    """No result, an unparseable date, no date or a date that is not a
    datetime: none of them is a baseline"""
    archive.items.extend(
        [
            {"tpexame": "pcr", "dtexame": "2026-10-06T08:00:00", "resultado": None},
            {"tpexame": "pcr", "dtexame": "2026-10-06T08:00:00"},
            {"tpexame": "pcr", "dtexame": "not a date", "resultado": "5"},
            {"tpexame": "pcr", "dtexame": None, "resultado": "5"},
            {"tpexame": "pcr", "dtexame": 20261006, "resultado": "5"},
            {"tpexame": "pcr", "dtexame": "2026-10-01T08:00:00", "resultado": "2"},
        ]
    )

    latest = _latest({"pcru": {"pcr"}})

    assert latest["pcru"].raw_value == 2
    assert latest["pcru"].date == datetime(2026, 10, 1, 8, 0)


def test_dates_with_an_offset_are_compared_as_local_time(archive):
    """The archive may keep dates with an offset: the rule compares the exams
    in local time, so the offset is dropped (not converted)"""
    archive.items.append(
        {
            "tpexame": "pcr",
            "dtexame": "2026-10-07T13:00:00-03:00",
            "resultado": "6",
        }
    )

    latest = _latest({"pcru": {"pcr"}})

    assert latest["pcru"].date == datetime(2026, 10, 7, 13, 0)
    assert latest["pcru"].date.tzinfo is None


def test_datetime_values_are_read_as_they_are(archive):
    """An item whose date already is a datetime is used without parsing"""
    archive.items.append(
        {
            "tpexame": "pcr",
            "dtexame": datetime(
                2026, 10, 6, 10, 0, tzinfo=timezone(timedelta(hours=-3))
            ),
            "resultado": 8,
        }
    )

    latest = _latest({"pcru": {"pcr"}})

    assert latest["pcru"].date == datetime(2026, 10, 6, 10, 0)
    assert latest["pcru"].raw_value == 8.0


def test_one_exam_feeds_every_reference_that_reads_it(archive):
    """The creatinine is the source of both CKD references: one archived
    result is the baseline of each"""
    archive.items.append(
        {"tpexame": "creat", "dtexame": "2026-10-06T08:00:00", "resultado": "1.2"}
    )

    latest = _latest({"ckd": {"creat"}, "ckd21": {"creat"}})

    assert set(latest) == {"ckd", "ckd21"}
    assert latest["ckd"].raw_value == latest["ckd21"].raw_value == 1.2


def test_a_reference_read_from_several_exam_types_keeps_the_latest(archive):
    """A reference mapped from more than one tpexame takes the latest result
    among them"""
    archive.items.extend(
        [
            {"tpexame": "tax", "dtexame": "2026-10-06T08:00:00", "resultado": "37.5"},
            {"tpexame": "temp", "dtexame": "2026-10-06T20:00:00", "resultado": "38.2"},
            {"tpexame": "tax", "dtexame": "2026-10-05T08:00:00", "resultado": "36.8"},
        ]
    )

    latest = _latest({"temp": {"tax", "temp"}})

    assert latest["temp"].exam_type == "temp"
    assert latest["temp"].raw_value == 38.2


def test_an_empty_archive_gives_no_baseline(archive):
    """No archived results: no baseline"""
    assert _latest({"pcru": {"pcr"}}) == {}
