"""Unit tests for the days of the infection control report summary
(services.infection_control.infection_control_summary_service.summarize_days).

The report (long-running-tasks) reads `days` from the summary to know the
department and segment of each day an antimicrobial ran: one entry per day,
from the first course start up to the latest coveredUntil, the latest
prescription-day of a day winning.
"""

from datetime import datetime
from types import SimpleNamespace

import pytest

from services.infection_control import infection_control_summary_service as summary


def _course(start: str, covered_until: str) -> dict:
    """A summarized course with only what summarize_days reads"""
    return {"start": start, "coveredUntil": covered_until}


def _day(date: datetime, id_department: int, id_segment: int = 1):
    """A prescription-day row as get_prescription_days returns it"""
    return SimpleNamespace(
        date=date, id_department=id_department, id_segment=id_segment
    )


@pytest.fixture
def prescription_days(monkeypatch):
    """Fake the prescription-days read, recording how it was called"""
    calls = []
    rows = []

    def get_prescription_days(admission_number, since):
        calls.append({"admission_number": admission_number, "since": since})
        return rows

    monkeypatch.setattr(
        summary.infection_control_repository,
        "get_prescription_days",
        get_prescription_days,
    )
    return SimpleNamespace(calls=calls, rows=rows)


def test_no_courses_reads_nothing(prescription_days):
    """An admission without courses has no days, and the prescriptions are not
    read"""
    assert summary.summarize_days(admission_number=10, courses=[]) == []
    assert prescription_days.calls == []


def test_reads_from_midnight_of_the_earliest_course_start(prescription_days):
    """The days are read from the start of the day of the earliest course, so
    a prescription-day made earlier that day is included"""
    summary.summarize_days(
        admission_number=10,
        courses=[
            _course("2026-10-05T14:30:00", "2026-10-07"),
            _course("2026-10-03T09:15:00", "2026-10-04"),
        ],
    )

    assert prescription_days.calls == [
        {"admission_number": 10, "since": datetime(2026, 10, 3, 0, 0)}
    ]


def test_one_entry_per_day_the_latest_prescription_of_the_day_wins(
    prescription_days,
):
    """Two prescription-days on the same day (a transfer) keep the department
    and segment of the latest one; days come in date order"""
    prescription_days.rows.extend(
        [
            _day(datetime(2026, 10, 3, 8, 0), id_department=100, id_segment=1),
            _day(datetime(2026, 10, 4, 8, 0), id_department=100, id_segment=1),
            _day(datetime(2026, 10, 4, 19, 0), id_department=200, id_segment=2),
            _day(datetime(2026, 10, 5, 8, 0), id_department=200, id_segment=2),
        ]
    )

    days = summary.summarize_days(
        admission_number=10,
        courses=[_course("2026-10-03T08:00:00", "2026-10-05")],
    )

    assert days == [
        {"date": "2026-10-03", "idDepartment": 100, "idSegment": 1},
        {"date": "2026-10-04", "idDepartment": 200, "idSegment": 2},
        {"date": "2026-10-05", "idDepartment": 200, "idSegment": 2},
    ]


def test_stops_after_the_latest_covered_day(prescription_days):
    """Prescription-days after the last day any course covered are left out:
    the patient stayed, but no antimicrobial ran"""
    prescription_days.rows.extend(
        [
            _day(datetime(2026, 10, 3, 8, 0), id_department=100),
            _day(datetime(2026, 10, 4, 8, 0), id_department=100),
            _day(datetime(2026, 10, 5, 8, 0), id_department=300),
            _day(datetime(2026, 10, 6, 8, 0), id_department=300),
        ]
    )

    days = summary.summarize_days(
        admission_number=10,
        courses=[
            _course("2026-10-03T08:00:00", "2026-10-03"),
            _course("2026-10-03T20:00:00", "2026-10-04"),
        ],
    )

    assert [d["date"] for d in days] == ["2026-10-03", "2026-10-04"]


def test_days_between_courses_are_kept(prescription_days):
    """A day between two courses (no antimicrobial running) is still listed:
    the range goes from the first start to the latest covered day"""
    prescription_days.rows.extend(
        [
            _day(datetime(2026, 10, 1, 8, 0), id_department=100),
            _day(datetime(2026, 10, 2, 8, 0), id_department=100),
            _day(datetime(2026, 10, 3, 8, 0), id_department=100),
        ]
    )

    days = summary.summarize_days(
        admission_number=10,
        courses=[
            _course("2026-10-01T08:00:00", "2026-10-01"),
            _course("2026-10-03T08:00:00", "2026-10-03"),
        ],
    )

    assert [d["date"] for d in days] == ["2026-10-01", "2026-10-02", "2026-10-03"]


def test_no_prescription_days_gives_no_days(prescription_days):
    """Courses whose prescriptions are gone (archived) give an empty list"""
    days = summary.summarize_days(
        admission_number=10,
        courses=[_course("2026-10-03T08:00:00", "2026-10-05")],
    )

    assert days == []


@pytest.mark.parametrize(
    "value, expected",
    [
        ("2026-10-03T08:15:00", datetime(2026, 10, 3, 8, 15)),
        ("2026-10-03", datetime(2026, 10, 3)),
        (None, None),
        ("not a date", None),
        (20261003, None),
    ],
)
def test_parse_reads_iso_text_and_nothing_else(value, expected):
    """A summary date is ISO text; anything else reads as no date"""
    assert summary._parse(value) == expected
