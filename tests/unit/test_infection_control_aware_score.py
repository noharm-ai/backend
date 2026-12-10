"""Tests: the AWaRe score of a worklist row and its color
(infection_control_service._aware_score, _aware_score_level)"""

from datetime import datetime, timedelta

from services.infection_control.infection_control_service import (
    _aware_score,
    _aware_score_level,
)

NOW = datetime(2026, 12, 10, 12, 0)


def _course(level, end):
    """A running course as the rule keeps it on indicadores"""
    return {"awareLevel": level, "end": None if end is None else end.isoformat()}


def test_sums_the_weights_of_the_courses_still_prescribed():
    """Access 1, Watch 2, Reserve 4, Not recommended 4, no level 1; a course
    whose last order ended doesn't count, an open-ended one does"""
    later = NOW + timedelta(hours=6)
    courses = [
        _course(1, later),
        _course(2, None),
        _course(3, later),
        _course(4, later),
        _course(None, later),
        _course(3, NOW - timedelta(hours=1)),
        _course(3, NOW),
    ]

    assert _aware_score({"courses": courses}, NOW) == 1 + 2 + 4 + 4 + 1


def test_nothing_still_prescribed_scores_zero():
    """A record whose courses all ended, or a closed one, scores 0"""
    assert _aware_score({"courses": []}, NOW) == 0
    assert _aware_score({"courses": [_course(3, NOW - timedelta(days=1))]}, NOW) == 0


def test_no_courses_kept_has_no_score():
    """A record the rule never ran on has no score"""
    assert _aware_score(None, NOW) is None
    assert _aware_score({}, NOW) is None
    assert _aware_score({"nonConforming": False}, NOW) is None


def test_an_end_that_cannot_be_read_counts_as_running():
    """As the earliest validity reads it: a course with an end that can't be
    read counts"""
    assert _aware_score({"courses": [{"awareLevel": 2, "end": "x"}]}, NOW) == 2


def test_level_is_the_highest_group_still_prescribed():
    """The score's color: the highest AWaRe group of the courses still
    prescribed, an ended or unclassified course left out"""
    later = NOW + timedelta(hours=6)
    earlier = NOW - timedelta(hours=1)

    assert (
        _aware_score_level(
            {"courses": [_course(1, later), _course(2, None), _course(3, earlier)]}, NOW
        )
        == 2
    )
    assert (
        _aware_score_level({"courses": [_course(3, later), _course(4, later)]}, NOW)
        == 4
    )
    assert _aware_score_level({"courses": [_course(None, later)]}, NOW) is None
    assert _aware_score_level({"courses": [_course(3, earlier)]}, NOW) is None
    assert _aware_score_level(None, NOW) is None
