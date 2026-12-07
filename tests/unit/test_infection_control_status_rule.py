"""Unit tests for the infection control rule (services.infection_control.infection_control_status_service).

plan_rule decides, without the database, which evaluations close, which
pending reasons open or resolve and the admission status. The review save,
the backfill and the scheduled job all apply this one copy of the rule.
"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from models.enums import (
    AntimicrobialEvaluationClosingEnum,
    InfectionControlPendingTypeEnum,
    InfectionControlResolutionEnum,
    InfectionControlStatusEnum,
)
from models.infection_control_config import (
    ReviewExceptionsData,
    parse_review_exceptions,
)
from services.infection_control import antimicrobial_timeline_service as timeline
from services.infection_control import infection_control_status_service as rule
from services.infection_control import review_exception_service

NOW = datetime(2026, 10, 7, 14, 0)

PendingType = InfectionControlPendingTypeEnum
Resolution = InfectionControlResolutionEnum
Status = InfectionControlStatusEnum
Closing = AntimicrobialEvaluationClosingEnum

POSOLOGY = {
    "dose": 2.0,
    "doseconv": 2.0,
    "measureUnit": "g",
    "frequency": "8/8h",
    "dailyFrequency": 3.0,
    "route": "EV",
}
POSOLOGY_TRIGGER = [PendingType.POSOLOGY_CHANGED.value]
EXPIRED_TRIGGER = [PendingType.EXPIRED.value]


def _row(id_drug=1, date=None, expire=None, suspended_date=None, cpoe=False, **kwargs):
    """An antimicrobial row as returned by get_admission_antimicrobials"""
    return SimpleNamespace(
        id_prescription=kwargs.get("id_prescription", 10),
        id_prescription_drug=kwargs.get("id_prescription_drug", 100),
        id_drug=id_drug,
        drug=kwargs.get("drug", f"DRUG {id_drug}"),
        id_substance=kwargs.get("id_substance"),
        substance=None,
        atb_level=kwargs.get("atb_level"),
        date=date,
        expire=expire,
        suspended_date=suspended_date,
        cpoe=cpoe,
        dose=kwargs.get("dose", 2.0),
        doseconv=kwargs.get("doseconv", kwargs.get("dose", 2.0)),
        measure_unit=kwargs.get("measure_unit", "g"),
        frequency=kwargs.get("frequency", "8/8h"),
        daily_frequency=kwargs.get("daily_frequency", 3.0),
        route=kwargs.get("route", "EV"),
        period_total=None,
        id_measure_unit=kwargs.get("measure_unit", "g"),
        default_measure_unit=None,
        convert_factor=None,
        measure_unit_nh=None,
        default_measure_unit_nh=None,
        notes=None,
    )


def _courses(*rows):
    """Group rows into courses at NOW"""
    return timeline.group_courses([timeline.build_item(r, now=NOW) for r in rows])


def _evaluation(id_evaluation, id_drug, course_start, **kwargs):
    """An active evaluation row"""
    return SimpleNamespace(
        id=id_evaluation,
        id_drug=id_drug,
        course_start=course_start,
        valid_until=kwargs.get("valid_until", NOW + timedelta(days=7)),
        posology=kwargs.get("posology", POSOLOGY),
        triggers=kwargs.get("triggers", []),
    )


def _pending(id_pending, pending_type, id_drug=None, id_evaluation=None):
    """An open pending row"""
    return SimpleNamespace(
        id=id_pending,
        pending_type=pending_type,
        id_drug=id_drug,
        id_evaluation=id_evaluation,
    )


def _running(id_drug=1, start=None):
    """A running daily course of one drug"""
    (course,) = _courses(
        _row(
            id_drug=id_drug,
            date=start or NOW - timedelta(hours=6),
            expire=NOW + timedelta(hours=18),
        )
    )
    return course


def _plan(course, evaluation, **kwargs):
    """Plan a reviewed admission with one running course and its evaluation"""
    return rule.plan_rule(
        now=NOW,
        ongoing=[course],
        discharged=False,
        id_last_review=7,
        active_evaluations=[evaluation],
        open_pendings=kwargs.get("open_pendings", []),
        next_review_date=kwargs.get("next_review_date"),
    )


def _reasons(plan):
    """Pending types the plan opens"""
    return [p["pending_type"] for p in plan.open_pendings]


def _prescribed(*rows):
    """The single running course of the given rows (same drug)"""
    (course,) = _courses(*rows)
    return course


def _today(**kwargs):
    """A row of today's prescription, running"""
    return _row(
        date=NOW - timedelta(hours=6), expire=NOW + timedelta(hours=18), **kwargs
    )


def _yesterday(**kwargs):
    """A row of yesterday's prescription"""
    return _row(
        id_prescription=9,
        date=NOW - timedelta(hours=30),
        expire=NOW - timedelta(hours=6),
        **kwargs,
    )


class TestIsOngoing:
    """When a course still counts as running"""

    def test_open_ended_cpoe_order_runs_until_now(self):
        """A CPOE order without expire date ends now, so it is running"""
        (course,) = _courses(_row(date=NOW - timedelta(days=4), cpoe=True))

        assert course.end == NOW
        assert rule.is_ongoing(course, NOW)

    def test_suspension_ends_the_item(self):
        """A suspension before the planned end ends the course at once"""
        suspended_at = NOW - timedelta(hours=1)
        (course,) = _courses(
            _row(
                date=NOW - timedelta(days=1),
                expire=NOW + timedelta(days=1),
                suspended_date=suspended_at,
            )
        )

        assert course.end == suspended_at
        assert course.last_item.suspended
        assert not rule.is_ongoing(course, NOW)

    def test_finished_course_runs_for_the_gap_tolerance(self):
        """A course that was not suspended is still running for 36h after its end"""
        (recent,) = _courses(
            _row(date=NOW - timedelta(days=2), expire=NOW - timedelta(hours=35))
        )
        (old,) = _courses(
            _row(date=NOW - timedelta(days=3), expire=NOW - timedelta(hours=37))
        )

        assert rule.is_ongoing(recent, NOW)
        assert not rule.is_ongoing(old, NOW)


class TestRule:
    """Reasons, evaluations closed and the status"""

    def test_rule_opens_never_reviewed_and_one_reason_per_drug(self):
        """A never reviewed admission gets its own reason plus one per running drug"""
        first, second = _running(1, NOW - timedelta(hours=8)), _running(2)

        plan = rule.plan_rule(
            now=NOW,
            ongoing=[first, second],
            discharged=False,
            id_last_review=None,
            active_evaluations=[],
            open_pendings=[_pending(1, PendingType.NEVER_REVIEWED)],
        )

        assert _reasons(plan) == [
            PendingType.NEVER_REVIEWED,
            PendingType.NO_EVALUATION,
            PendingType.NO_EVALUATION,
        ]
        assert [p.get("id_drug") for p in plan.open_pendings] == [None, 1, 2]
        assert plan.open_pendings[1]["details"] == {
            "drug": "DRUG 1",
            "courseStart": first.start.isoformat(),
        }
        assert plan.open_pendings[1]["id_prescription"] == 10
        assert plan.resolve_pendings == {}
        assert plan.status == Status.PENDING

    def test_rule_keeps_evaluated_course_revised(self):
        """A reviewed admission whose running course has an evaluation is revised"""
        course = _running(1)

        plan = _plan(course, _evaluation(50, 1, course.start))

        assert plan.open_pendings == []
        assert plan.close_evaluations == []
        assert plan.status == Status.REVISED

    def test_rule_new_drug_on_reviewed_admission_is_pending(self):
        """A new antimicrobial without an evaluation makes a revised admission pending"""
        evaluated, new = _running(1), _running(2)

        plan = rule.plan_rule(
            now=NOW,
            ongoing=[evaluated, new],
            discharged=False,
            id_last_review=7,
            active_evaluations=[_evaluation(50, 1, evaluated.start)],
            open_pendings=[],
        )

        assert [(p["pending_type"], p["id_drug"]) for p in plan.open_pendings] == [
            (PendingType.NO_EVALUATION, 2)
        ]
        assert plan.status == Status.PENDING

    def test_rule_evaluation_of_previous_course_is_closed(self):
        """An evaluation outside the running course closes as course ended and the
        drug needs a new one"""
        course = _running(1)

        plan = _plan(course, _evaluation(50, 1, course.start - timedelta(days=10)))

        assert plan.close_evaluations == [50]
        assert plan.closing_type == Closing.COURSE_ENDED
        assert [p["id_drug"] for p in plan.open_pendings] == [1]
        assert plan.status == Status.PENDING

    def test_rule_resolves_reasons_of_stopped_drug(self):
        """Reasons of a drug no longer running resolve while the others stay open"""
        course = _running(1)

        plan = _plan(
            course,
            _evaluation(50, 1, course.start),
            open_pendings=[
                _pending(1, PendingType.NO_EVALUATION, id_drug=2),
                # a reason without a drug is not tied to a course
                _pending(2, PendingType.SCHEDULED_DATE),
            ],
        )

        assert plan.resolve_pendings == {Resolution.DRUG_NO_LONGER_ACTIVE: [1]}
        assert plan.status == Status.PENDING

    def test_rule_closes_when_nothing_runs(self):
        """Without running courses every reason resolves as no longer active and
        the record closes"""
        plan = rule.plan_rule(
            now=NOW,
            ongoing=[],
            discharged=False,
            id_last_review=None,
            active_evaluations=[_evaluation(50, 1, NOW - timedelta(days=3))],
            open_pendings=[
                _pending(1, PendingType.NEVER_REVIEWED),
                _pending(2, PendingType.NO_EVALUATION, id_drug=1),
            ],
        )

        assert plan.open_pendings == []
        assert plan.close_evaluations == [50]
        assert plan.closing_type == Closing.COURSE_ENDED
        assert plan.resolve_pendings == {Resolution.DRUG_NO_LONGER_ACTIVE: [1, 2]}
        assert plan.status == Status.CLOSED

    def test_rule_closes_on_discharge(self):
        """Discharge closes evaluations and resolves reasons with the discharge type"""
        plan = rule.plan_rule(
            now=NOW,
            ongoing=[],
            discharged=True,
            id_last_review=7,
            active_evaluations=[_evaluation(50, 1, NOW - timedelta(days=3))],
            open_pendings=[_pending(2, PendingType.NO_EVALUATION, id_drug=1)],
        )

        assert plan.closing_type == Closing.DISCHARGE
        assert plan.resolve_pendings == {Resolution.DISCHARGE: [2]}
        assert plan.status == Status.CLOSED

    def test_rule_scheduled_review_date_is_pending_once_reached(self):
        """The scheduled review date makes the admission pending once it arrives"""
        course = _running(1)
        evaluation = _evaluation(50, 1, course.start)

        reached = _plan(course, evaluation, next_review_date=NOW - timedelta(minutes=1))
        ahead = _plan(course, evaluation, next_review_date=NOW + timedelta(days=1))

        assert _reasons(reached) == [PendingType.SCHEDULED_DATE]
        assert "id_drug" not in reached.open_pendings[0]
        assert reached.status == Status.PENDING
        assert ahead.open_pendings == []
        assert ahead.status == Status.REVISED

    def test_rule_restarted_course_drops_reasons_of_the_old_evaluation(self):
        """Reasons tied to an evaluation of a course that is over resolve, even with
        the drug running again"""
        course = _running(1)

        plan = _plan(
            course,
            _evaluation(50, 1, course.start - timedelta(days=10)),
            open_pendings=[
                _pending(1, PendingType.EXPIRED, id_drug=1, id_evaluation=50)
            ],
        )

        assert plan.close_evaluations == [50]
        assert plan.resolve_pendings == {Resolution.DRUG_NO_LONGER_ACTIVE: [1]}
        assert _reasons(plan) == [PendingType.NO_EVALUATION]
        assert plan.status == Status.PENDING


class TestTriggers:
    """Optional reasons an evaluation opts into"""

    def test_rule_expired_evaluation_is_pending_when_watched(self):
        """A running course whose evaluation watches its expiry and is past its
        validity is pending again"""
        course = _running(1)
        expired = NOW - timedelta(hours=1)

        watched = _plan(
            course,
            _evaluation(
                50, 1, course.start, valid_until=expired, triggers=EXPIRED_TRIGGER
            ),
        )
        unwatched = _plan(course, _evaluation(50, 1, course.start, valid_until=expired))

        assert _reasons(watched) == [PendingType.EXPIRED]
        assert watched.open_pendings[0]["id_evaluation"] == 50
        assert watched.open_pendings[0]["id_drug"] == 1
        assert watched.close_evaluations == []
        assert watched.status == Status.PENDING
        assert unwatched.open_pendings == []
        assert unwatched.status == Status.REVISED

    def test_rule_expired_evaluation_covering_the_ended_course_is_not_pending(self):
        """A course whose last order ended is kept in the gap tolerance: an
        evaluation valid past the order's end has not expired for it"""
        (course,) = _courses(
            _row(
                date=NOW - timedelta(days=10),
                expire=NOW - timedelta(hours=12),
                cpoe=True,
            )
        )
        valid_until = NOW - timedelta(hours=1)

        plan = _plan(
            course,
            _evaluation(
                50, 1, course.start, valid_until=valid_until, triggers=EXPIRED_TRIGGER
            ),
        )

        assert rule.is_ongoing(course, NOW)
        assert plan.open_pendings == []
        assert plan.close_evaluations == []
        assert plan.status == Status.REVISED

    def test_rule_expired_evaluation_is_pending_when_the_course_runs_past_it(self):
        """A new order continuing the course past the validity expires it"""
        course = _prescribed(_yesterday(), _today())
        valid_until = NOW - timedelta(hours=8)

        plan = _plan(
            course,
            _evaluation(
                50, 1, course.start, valid_until=valid_until, triggers=EXPIRED_TRIGGER
            ),
        )

        assert _reasons(plan) == [PendingType.EXPIRED]
        assert plan.status == Status.PENDING

    def test_rule_posology_change_is_pending_when_watched(self):
        """A new dose opens a reason only for an evaluation that watches the posology"""
        course = _prescribed(_yesterday(), _today(dose=4.0))

        watched = _plan(
            course, _evaluation(50, 1, course.start, triggers=POSOLOGY_TRIGGER)
        )
        unwatched = _plan(course, _evaluation(50, 1, course.start))

        assert _reasons(watched) == [PendingType.POSOLOGY_CHANGED]
        details = watched.open_pendings[0]["details"]
        assert details["evaluated"]["dose"] == 2.0
        assert details["current"]["dose"] == 4.0
        assert watched.open_pendings[0]["id_evaluation"] == 50
        assert watched.status == Status.PENDING
        assert unwatched.open_pendings == []
        assert unwatched.status == Status.REVISED

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"route": "VO"},
            {"daily_frequency": 4.0, "frequency": "6/6h"},
            # without a conversion the dose is compared as written, unit included
            {"doseconv": None, "measure_unit": "mg"},
        ],
    )
    def test_rule_posology_change_of_route_frequency_or_unit(self, kwargs):
        """Route, doses per day and the written unit are part of the posology"""
        course = _prescribed(_today(**kwargs))
        evaluated = {**POSOLOGY, "doseconv": None} if "doseconv" in kwargs else POSOLOGY

        plan = _plan(
            course,
            _evaluation(
                50, 1, course.start, triggers=POSOLOGY_TRIGGER, posology=evaluated
            ),
        )

        assert _reasons(plan) == [PendingType.POSOLOGY_CHANGED]

    def test_rule_same_posology_written_another_way_is_not_a_change(self):
        """The same converted dose and doses per day, written differently, change
        nothing"""
        course = _prescribed(
            _today(dose=2000.0, doseconv=2.0, measure_unit="mg", frequency="3x/dia ")
        )

        plan = _plan(
            course, _evaluation(50, 1, course.start, triggers=POSOLOGY_TRIGGER)
        )

        assert plan.open_pendings == []

    def test_rule_any_line_of_the_latest_prescription_keeps_the_posology(self):
        """A drug written in two lines (e.g. a loading dose) doesn't count as a change"""
        course = _prescribed(
            _today(id_prescription_drug=100),
            _today(id_prescription_drug=101, dose=4.0),
        )

        plan = _plan(
            course, _evaluation(50, 1, course.start, triggers=POSOLOGY_TRIGGER)
        )

        assert plan.open_pendings == []


class TestSamePosology:
    """Fallbacks of the posology comparison when converted values are missing"""

    def test_both_doses_missing_is_the_same_dose(self):
        """Two posologies without any dose don't differ on the dose"""
        evaluated = {**POSOLOGY, "dose": None, "doseconv": None}

        assert rule.same_posology(evaluated, dict(evaluated))

    def test_one_dose_missing_is_a_change(self):
        """A dose that appears or disappears is a change"""
        evaluated = {**POSOLOGY, "dose": None, "doseconv": None}

        assert not rule.same_posology(evaluated, POSOLOGY)

    @pytest.mark.parametrize(
        "current_frequency, same",
        [(" 8/8H ", True), ("12/12h", False)],
    )
    def test_frequency_as_written_without_doses_per_day(self, current_frequency, same):
        """Without doses per day the frequency is compared as written, ignoring
        case and spaces"""
        evaluated = {**POSOLOGY, "dailyFrequency": None}
        current = {**evaluated, "frequency": current_frequency}

        assert rule.same_posology(evaluated, current) is same


class TestAdmissionFeatures:
    """What the rule keeps on the record for the worklist filters"""

    def test_running_antimicrobials(self):
        """Drug, substance, AWaRe level and start of each running course"""
        first = _courses(
            _row(
                id_drug=1,
                id_substance=500,
                atb_level=2,
                date=NOW - timedelta(days=3),
                expire=NOW + timedelta(hours=18),
            )
        )
        second = _courses(
            _row(id_drug=4, id_substance=None, atb_level=None, **_today_dates())
        )

        features = rule.admission_features(ongoing=first + second, evaluations=[])

        assert features == {
            "courses": [
                {
                    "idDrug": 1,
                    "idSubstance": 500,
                    "awareLevel": 2,
                    "start": (NOW - timedelta(days=3)).isoformat(),
                    "end": (NOW + timedelta(hours=18)).isoformat(),
                    "reviewRequired": True,
                },
                {
                    "idDrug": 4,
                    "idSubstance": None,
                    "awareLevel": None,
                    "start": (NOW - timedelta(hours=6)).isoformat(),
                    "end": (NOW + timedelta(hours=18)).isoformat(),
                    "reviewRequired": True,
                },
            ],
            "nonConforming": False,
            "reviewRequired": True,
        }

    def test_nothing_running(self):
        """A closed record runs nothing"""
        features = rule.admission_features(ongoing=[], evaluations=[])

        assert features == {
            "courses": [],
            "nonConforming": False,
            "reviewRequired": True,
        }

    def test_course_in_the_gap_tolerance_keeps_when_it_ended(self):
        """A course whose last order ended is still running for the gap
        tolerance; its end tells the worklist it is no longer prescribed"""
        ended = NOW - timedelta(hours=10)
        (course,) = _courses(_row(date=NOW - timedelta(days=2), expire=ended))
        assert rule.is_ongoing(course, NOW)

        (features,) = rule.admission_features(ongoing=[course], evaluations=[])[
            "courses"
        ]

        assert features["end"] == ended.isoformat()

    def test_suspended_course_keeps_the_suspension(self):
        """A course suspended ahead ends at the suspension"""
        suspended_at = NOW + timedelta(hours=2)
        (course,) = _courses(
            _row(
                date=NOW - timedelta(hours=6),
                expire=NOW + timedelta(hours=18),
                suspended_date=suspended_at,
            )
        )

        (features,) = rule.admission_features(ongoing=[course], evaluations=[])[
            "courses"
        ]

        assert features["end"] == suspended_at.isoformat()

    def test_open_ended_cpoe_order_has_no_end(self):
        """An open-ended CPOE order runs until suspended: no end, even next to
        a dated order of the same drug that ends later than the run"""
        (open_ended,) = _courses(_row(date=NOW - timedelta(days=4), cpoe=True))
        (mixed,) = _courses(
            _row(date=NOW - timedelta(days=4), cpoe=True),
            _row(
                id_prescription=11,
                date=NOW - timedelta(hours=6),
                expire=NOW + timedelta(hours=18),
            ),
        )

        features = rule.admission_features(
            ongoing=[open_ended, mixed], evaluations=[]
        )["courses"]

        assert [f["end"] for f in features] == [None, None]

    def test_cpoe_order_suspended_ahead_ends_at_the_suspension(self):
        """An open-ended CPOE order suspended ahead of the run is not suspended
        yet, but is prescribed only until its suspension"""
        suspended_at = NOW + timedelta(hours=3)
        (course,) = _courses(
            _row(date=NOW - timedelta(days=4), cpoe=True, suspended_date=suspended_at)
        )
        assert not course.last_item.suspended

        assert rule.course_active_until(course) == suspended_at.isoformat()

    def test_suspended_cpoe_order_ends_at_the_suspension(self):
        """A suspended CPOE order is no longer open-ended"""
        suspended_at = NOW - timedelta(hours=1)
        (course,) = _courses(
            _row(date=NOW - timedelta(days=4), cpoe=True, suspended_date=suspended_at)
        )

        assert rule.course_active_until(course) == suspended_at.isoformat()

    @pytest.mark.parametrize(
        "verdicts, expected", [([True], False), ([True, False], True)]
    )
    def test_non_conforming(self, verdicts, expected):
        """Any evaluation in force judged non conforming marks the record"""
        evaluations = [
            SimpleNamespace(
                id=index,
                conforming=conforming,
                id_drug=None,
                course_start=None,
                posology=None,
                triggers=[],
            )
            for index, conforming in enumerate(verdicts)
        ]

        features = rule.admission_features(
            ongoing=[_running()], evaluations=evaluations
        )

        assert features["nonConforming"] is expected

    def test_course_watching_posology_keeps_the_evaluated_posology(self):
        """A course whose evaluation watches its posology keeps the posology it
        was evaluated with, for prescalc to compare"""
        course = _running()
        evaluation = _evaluation(
            1, id_drug=1, course_start=course.start, triggers=POSOLOGY_TRIGGER
        )
        evaluation.conforming = True

        (features,) = rule.admission_features(
            ongoing=[course], evaluations=[evaluation]
        )["courses"]

        assert features["evaluatedPosology"] == POSOLOGY

    @pytest.mark.parametrize(
        "triggers, posology_pending_drugs",
        [(EXPIRED_TRIGGER, set()), (POSOLOGY_TRIGGER, {1})],
    )
    def test_course_not_watching_posology_keeps_none(
        self, triggers, posology_pending_drugs
    ):
        """No posology is kept when the evaluation doesn't watch it, nor while
        a posology reason of the drug is open"""
        course = _running()
        evaluation = _evaluation(1, id_drug=1, course_start=course.start, triggers=triggers)
        evaluation.conforming = True

        (features,) = rule.admission_features(
            ongoing=[course],
            evaluations=[evaluation],
            posology_pending_drugs=posology_pending_drugs,
        )["courses"]

        assert "evaluatedPosology" not in features

    def test_course_watching_its_expiry_keeps_it(self):
        """A course whose evaluation watches its expiry keeps when it expires,
        for prescalc to compare"""
        course = _running()
        evaluation = _evaluation(
            1, id_drug=1, course_start=course.start, triggers=EXPIRED_TRIGGER
        )
        evaluation.conforming = True

        (features,) = rule.admission_features(
            ongoing=[course], evaluations=[evaluation]
        )["courses"]

        assert features["validUntil"] == evaluation.valid_until.isoformat()

    @pytest.mark.parametrize(
        "triggers, expired_pending_drugs",
        [(POSOLOGY_TRIGGER, set()), (EXPIRED_TRIGGER, {1})],
    )
    def test_course_not_watching_its_expiry_keeps_none(
        self, triggers, expired_pending_drugs
    ):
        """No expiry is kept when the evaluation doesn't watch it, nor while an
        expired reason of the drug is open"""
        course = _running()
        evaluation = _evaluation(1, id_drug=1, course_start=course.start, triggers=triggers)
        evaluation.conforming = True

        (features,) = rule.admission_features(
            ongoing=[course],
            evaluations=[evaluation],
            expired_pending_drugs=expired_pending_drugs,
        )["courses"]

        assert "validUntil" not in features


def _antimicrobial(id_drug=1, **posology):
    """An antimicrobial item prescalc processed"""
    return rule.PrescribedAntimicrobial(id_drug=id_drug, posology={**POSOLOGY, **posology})


class TestPrescalcNeedsRule:
    """Whether what prescalc processed can open a reason on a followed record"""

    def test_record_the_rule_never_ran_on_needs_it(self):
        """Without courses yet, every antimicrobial counts"""
        assert rule.prescalc_needs_rule(None, [_antimicrobial()])

    def test_drug_not_running_needs_it(self):
        """A new drug, or one restarting, opens a reason"""
        features = {"courses": [{"idDrug": 4}]}

        assert rule.prescalc_needs_rule(features, [_antimicrobial(id_drug=1)])

    def test_running_drug_needs_nothing(self):
        """The daily repeat of a running drug changes nothing"""
        features = {"courses": [{"idDrug": 1}]}

        assert not rule.prescalc_needs_rule(features, [_antimicrobial(dose=4.0)])

    @pytest.mark.parametrize(
        "valid_until, needs",
        [
            (NOW - timedelta(hours=1), True),
            (NOW, True),
            (NOW + timedelta(hours=1), False),
        ],
    )
    def test_expired_evaluation(self, valid_until, needs):
        """A course whose evaluation watches its expiry needs the rule once it
        expired: the daily prescription carries the course past it"""
        features = {"courses": [{"idDrug": 1, "validUntil": valid_until.isoformat()}]}

        assert (
            rule.prescalc_needs_rule(features, [_antimicrobial()], now=NOW) is needs
        )

    @pytest.mark.parametrize(
        "posologies, needs",
        [
            ([{}], False),
            ([{"dose": 4.0, "doseconv": 4.0}], True),
            ([{"dailyFrequency": 2.0}], True),
            ([{"route": "VO"}], True),
            # a drug written in two lines: one matching is enough
            ([{"dose": 1.0, "doseconv": 1.0}, {}], False),
        ],
    )
    def test_watched_posology(self, posologies, needs):
        """A course watching its posology needs the rule when none of the
        drug's items is prescribed as evaluated (same_posology)"""
        features = {"courses": [{"idDrug": 1, "evaluatedPosology": POSOLOGY}]}

        antimicrobials = [_antimicrobial(**posology) for posology in posologies]

        assert rule.prescalc_needs_rule(features, antimicrobials) is needs

    def test_record_without_evaluated_posology_waits_for_full_run(self):
        """A course kept before the posology was stored doesn't trigger a
        posology change"""
        features = {"courses": [{"idDrug": 1, "idSubstance": None}]}

        assert not rule.prescalc_needs_rule(
            features, [_antimicrobial(dose=4.0, doseconv=4.0)]
        )


class TestDrugListPosology:
    """The posology of a drug list item, as the rule describes it"""

    def test_maps_the_drug_list_fields(self):
        """The same fields as item_posology, from the prescription view"""
        item = {
            "dose": 2.0,
            "doseconv": 2.0,
            "measureUnit": {"value": "1", "label": "g"},
            "frequency": {"value": "3", "label": "8/8h"},
            "dayFrequency": 3.0,
            "route": "EV",
        }

        assert rule.drug_list_posology(item) == POSOLOGY


def _today_dates():
    """The dates of a row of today's prescription, running"""
    return {"date": NOW - timedelta(hours=6), "expire": NOW + timedelta(hours=18)}


# --- review exceptions ---


def _exempt(drugs=(), substances=()):
    """Review exceptions of the given drugs and substances"""
    return review_exception_service.ReviewExceptions(
        drugs=frozenset(drugs), substances=frozenset(substances)
    )


def _running_with_substance(id_drug, id_substance):
    """A running daily course of a drug with a substance"""
    (course,) = _courses(
        _row(
            id_drug=id_drug,
            id_substance=id_substance,
            date=NOW - timedelta(hours=6),
            expire=NOW + timedelta(hours=18),
        )
    )
    return course


def _plan_exceptions(ongoing, exceptions, **kwargs):
    """Plan an admission with the given running courses and exceptions"""
    return rule.plan_rule(
        now=NOW,
        ongoing=ongoing,
        discharged=False,
        id_last_review=kwargs.get("id_last_review"),
        active_evaluations=kwargs.get("active_evaluations", []),
        open_pendings=kwargs.get("open_pendings", []),
        next_review_date=kwargs.get("next_review_date"),
        exceptions=exceptions,
    )


class TestReviewExceptions:
    """Courses of drugs the schema exempted from review open no reason"""

    def test_exempt_by_drug_or_by_substance(self):
        """A drug is exempt by its own id or by its substance's"""
        exceptions = _exempt(drugs=[1], substances=[500])

        assert exceptions.is_exempt(1, None)
        assert exceptions.is_exempt(2, 500)
        assert not exceptions.is_exempt(2, 501)
        assert not exceptions.is_exempt(2, None)
        assert not review_exception_service.NO_EXCEPTIONS.is_exempt(1, 500)

    def test_only_exempt_courses_open_nothing_and_are_revised(self):
        """Neither the drug's reason nor the admission's own ones (never
        reviewed, scheduled date) open; the record stays followed, revised"""
        plan = _plan_exceptions(
            [_running_with_substance(1, 500)],
            _exempt(substances=[500]),
            next_review_date=NOW - timedelta(hours=1),
        )

        assert plan.open_pendings == []
        assert plan.status == Status.REVISED

    def test_reviewable_course_is_reviewed_as_before(self):
        """Next to an exempt course, the other one opens its reasons"""
        plan = _plan_exceptions([_running(1), _running(2)], _exempt(drugs=[2]))

        assert [(p["pending_type"], p.get("id_drug")) for p in plan.open_pendings] == [
            (PendingType.NEVER_REVIEWED, None),
            (PendingType.NO_EVALUATION, 1),
        ]
        assert plan.status == Status.PENDING

    def test_evaluation_of_an_exempt_course_opens_no_trigger(self):
        """An evaluation in force stays, but its triggers open nothing while
        the drug is exempt"""
        course = _running(1)
        evaluation = _evaluation(
            1,
            id_drug=1,
            course_start=course.start,
            valid_until=NOW - timedelta(hours=1),
            triggers=EXPIRED_TRIGGER,
        )

        plan = _plan_exceptions(
            [course], _exempt(drugs=[1]), id_last_review=7, active_evaluations=[evaluation]
        )

        assert plan.open_pendings == []
        assert plan.close_evaluations == []

    def test_open_reasons_of_an_exempted_drug_are_not_required(self):
        """The drug's reasons, and the admission's own ones once nothing to
        review runs, are settled as not required"""
        plan = _plan_exceptions(
            [_running(1)],
            _exempt(drugs=[1]),
            open_pendings=[
                _pending(1, PendingType.NEVER_REVIEWED.value),
                _pending(2, PendingType.NO_EVALUATION.value, id_drug=1),
            ],
        )

        assert plan.resolve_pendings == {Resolution.NOT_REQUIRED: [1, 2]}
        assert plan.status == Status.REVISED

    def test_admission_reasons_stay_while_a_drug_needs_review(self):
        """The never reviewed reason stays open next to a reviewable drug"""
        plan = _plan_exceptions(
            [_running(1), _running(2)],
            _exempt(drugs=[2]),
            open_pendings=[
                _pending(1, PendingType.NEVER_REVIEWED.value),
                _pending(2, PendingType.NO_EVALUATION.value, id_drug=2),
            ],
        )

        assert plan.resolve_pendings == {Resolution.NOT_REQUIRED: [2]}
        assert plan.status == Status.PENDING

    def test_features_tell_what_needs_review(self):
        """Each course and the record say whether they need review; an exempt
        course keeps no posology for prescalc to compare"""
        course = _running(1)
        evaluation = _evaluation(
            1, id_drug=1, course_start=course.start, triggers=POSOLOGY_TRIGGER
        )
        evaluation.conforming = True

        features = rule.admission_features(
            ongoing=[course], evaluations=[evaluation], exceptions=_exempt(drugs=[1])
        )

        assert features["reviewRequired"] is False
        (course_features,) = features["courses"]
        assert course_features["reviewRequired"] is False
        assert "evaluatedPosology" not in course_features

    @pytest.mark.parametrize("exempt, expected", [([1], False), ([2], True)])
    def test_closed_record_judged_by_all_its_courses(self, exempt, expected):
        """With nothing running, the record keeps whether any of its courses
        needed review"""
        features = rule.admission_features(
            ongoing=[],
            evaluations=[],
            exceptions=_exempt(drugs=exempt),
            courses=[_running(1)],
        )

        assert features["reviewRequired"] is expected


class TestParseReviewExceptions:
    """The kept list never breaks the rule"""

    @pytest.mark.parametrize("value", [None, "x", {"drugs": "x"}, [1, 2]])
    def test_unreadable_reviews_everything(self, value):
        """An unreadable record (or none) exempts nothing"""
        assert parse_review_exceptions(value) == ReviewExceptionsData()

    def test_reads_the_lists(self):
        """Substances and drugs, unknown keys ignored"""
        data = parse_review_exceptions({"substances": [5], "drugs": [1], "x": 1})

        assert data.substances == [5]
        assert data.drugs == [1]


class TestRuleEffect:
    """What a run changed, as the scheduled job logs it"""

    def test_nothing_changed_is_not_effective(self):
        """Same status, nothing opened, resolved or written"""
        effect = rule.RuleEffect(status_before=2, status_after=2)

        assert not effect.rule_changed
        assert not effect.effective
        assert effect.to_log()["effective"] is False

    def test_status_change_is_a_rule_change(self):
        """A status change counts even with no reason touched"""
        effect = rule.RuleEffect(status_before=1, status_after=3)

        assert effect.rule_changed
        assert effect.effective

    @pytest.mark.parametrize(
        "changes",
        [
            {"opened": {"NO_EVALUATION": 1}},
            {"refreshed": 1},
            {"resolved": {"REVIEW_SAVED": 2}},
            {"closed_evaluations": 1},
        ],
    )
    def test_reasons_and_evaluations_are_rule_changes(self, changes):
        """Opening, refreshing or resolving a reason, or closing an evaluation"""
        effect = rule.RuleEffect(status_before=1, status_after=1, **changes)

        assert effect.rule_changed
        assert effect.effective

    @pytest.mark.parametrize(
        "changes",
        [
            {"summary_written": True},
            {"pointer_moved": True},
            {"features_changed": True},
        ],
    )
    def test_writes_outside_the_rule_are_effective(self, changes):
        """The summary, the worklist's pointer or filters: effective, not a rule change"""
        effect = rule.RuleEffect(status_before=2, status_after=2, **changes)

        assert not effect.rule_changed
        assert effect.effective

    def test_latest_covered_day(self):
        """The latest coveredUntil of the summary's courses, None without any"""
        summary = {
            "courses": [
                {"coveredUntil": "2026-11-28"},
                {"coveredUntil": "2026-11-30"},
                {"coveredUntil": None},
            ]
        }

        assert rule.latest_covered_day(summary) == "2026-11-30"
        assert rule.latest_covered_day({"courses": []}) is None
        assert rule.latest_covered_day(None) is None


class TestNextDueAt:
    """When the rule next needs to run with no new data (dt_proximo_recalculo)"""

    def test_a_daily_course_is_due_when_it_would_stop_running(self):
        """Its expire plus the gap tolerance, when is_ongoing turns false"""
        course = _running()

        due = rule.next_due_at(
            ongoing=[course], evaluations=[], next_review_date=None, now=NOW
        )

        assert due == course.end + timeline.GAP_TOLERANCE
        assert rule.is_ongoing(course, due - timedelta(seconds=1))
        assert not rule.is_ongoing(course, due)

    def test_a_suspension_dated_ahead_is_due_at_the_suspension(self):
        """A suspended course stops at its end, without tolerance"""
        course = _prescribed(
            _row(
                date=NOW - timedelta(hours=6),
                expire=NOW + timedelta(hours=18),
                suspended_date=NOW + timedelta(hours=2),
            )
        )

        due = rule.next_due_at(
            ongoing=[course], evaluations=[], next_review_date=None, now=NOW
        )

        assert due == NOW + timedelta(hours=2)

    def test_an_open_ended_order_is_never_due(self):
        """An open-ended CPOE order runs until someone suspends it"""
        course = _prescribed(_row(date=NOW - timedelta(days=2), cpoe=True))

        assert (
            rule.next_due_at(
                ongoing=[course], evaluations=[], next_review_date=None, now=NOW
            )
            is None
        )

    def test_the_earliest_moment_wins(self):
        """An expiry and a scheduled review before the course stops"""
        course = _running()
        evaluation = _evaluation(
            1,
            1,
            course.start,
            valid_until=NOW + timedelta(hours=3),
            triggers=EXPIRED_TRIGGER,
        )

        assert (
            rule.next_due_at(
                ongoing=[course],
                evaluations=[evaluation],
                next_review_date=NOW + timedelta(hours=5),
                now=NOW,
            )
            == NOW + timedelta(hours=3)
        )
        assert (
            rule.next_due_at(
                ongoing=[course],
                evaluations=[],
                next_review_date=NOW + timedelta(hours=5),
                now=NOW,
            )
            == NOW + timedelta(hours=5)
        )

    def test_an_evaluation_without_the_expired_trigger_is_not_due(self):
        """Its validity opens nothing, so it is not a moment to run"""
        course = _running()
        evaluation = _evaluation(
            1, 1, course.start, valid_until=NOW + timedelta(hours=3), triggers=[]
        )

        assert rule.next_due_at(
            ongoing=[course], evaluations=[evaluation], next_review_date=None, now=NOW
        ) == course.end + timeline.GAP_TOLERANCE

    def test_past_moments_are_left_out(self):
        """An expiry or review date already past was judged by this run"""
        course = _running()
        evaluation = _evaluation(
            1,
            1,
            course.start,
            valid_until=NOW - timedelta(hours=1),
            triggers=EXPIRED_TRIGGER,
        )

        assert rule.next_due_at(
            ongoing=[course],
            evaluations=[evaluation],
            next_review_date=NOW - timedelta(days=1),
            now=NOW,
        ) == course.end + timeline.GAP_TOLERANCE

    def test_exempt_courses_have_no_review_moments(self):
        """An exempt course still stops, but its expiry and the review date open nothing"""
        course = _running(id_drug=1)
        evaluation = _evaluation(
            1,
            1,
            course.start,
            valid_until=NOW + timedelta(hours=3),
            triggers=EXPIRED_TRIGGER,
        )
        exceptions = _exempt(drugs=[1])

        assert rule.next_due_at(
            ongoing=[course],
            evaluations=[evaluation],
            next_review_date=NOW + timedelta(hours=5),
            now=NOW,
            exceptions=exceptions,
        ) == course.end + timeline.GAP_TOLERANCE

    def test_a_discharge_dated_ahead_is_due(self):
        """Even with nothing running"""
        assert (
            rule.next_due_at(
                ongoing=[],
                evaluations=[],
                next_review_date=None,
                now=NOW,
                discharge_date=NOW + timedelta(hours=1),
            )
            == NOW + timedelta(hours=1)
        )

    def test_nothing_running_is_never_due(self):
        """A closed record waits for prescalc to reopen it"""
        assert (
            rule.next_due_at(
                ongoing=[], evaluations=[], next_review_date=NOW, now=NOW
            )
            is None
        )

    def test_lite_mode_is_never_due(self):
        """Its nightly run is enough"""
        assert (
            rule.next_due_at(
                ongoing=[_running()],
                evaluations=[],
                next_review_date=None,
                now=NOW,
                review=False,
            )
            is None
        )
