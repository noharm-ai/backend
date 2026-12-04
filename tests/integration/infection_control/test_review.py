"""Tests: infection control follow-up, the review save: permissions, evaluations,
superseding, backdating and validation"""

import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from models.enums import (
    AntimicrobialEvaluationClosingEnum,
    AntimicrobialEvaluationStatusEnum,
    AntimicrobialTreatmentTypeEnum,
    InfectionControlResolutionEnum,
    InfectionFocusEnum,
)
from tests.conftest import session
from tests.integration.infection_control.helpers import (
    ANTIMICROBIAL_DRUG,
    CLOSED,
    EXPIRED,
    NEVER_REVIEWED,
    NO_EVALUATION,
    OTHER_DRUG,
    PENDING,
    REVISED,
    _day,
    _evaluations,
    _last_prescription_day,
    _open_pendings,
    _pendings,
    _prescalc,
    _prescribe,
    _prescribe_today,
    _record,
    _review,
    _run_job,
    _set,
    _suspend,
)
from utils import status


def test_review_requires_permission(
    client, analyst_headers, infection_control, admission
):
    """401 without WRITE_INFECTION_CONTROL"""
    _prescribe_today(admission)

    response = _review(
        client, analyst_headers, admission, evaluations=[ANTIMICROBIAL_DRUG]
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_review_requires_token(client, infection_control, admission):
    """401 without a token"""
    response = client.post(
        "/infection-control/review", json={"admissionNumber": admission}
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_review_requires_feature(client, infection_controller_headers, admission):
    """400 when the schema does not have the feature"""
    _prescribe_today(admission)

    response = _review(client, infection_controller_headers, admission)

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.get_json()["code"] == "errors.businessRules"


def test_review_records_its_prescription_day(
    client, infection_controller_headers, infection_control, admission
):
    """The review keeps the prescription-day the record points at (where the
    worklist shows the patient), not a later one it doesn't point at"""
    _prescribe_today(admission)
    review_day = _last_prescription_day(admission)
    _prescalc(_prescribe(admission, _day(1), _day(2)))
    assert _last_prescription_day(admission) != review_day
    # the record still on the earlier day, as after a later one without
    # antimicrobials, which prescalc leaves to the rule
    _set("ci_atendimento", admission, fkprescricao_ultima=review_day)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
    )

    assert response.status_code == status.HTTP_200_OK
    reviews = session.execute(
        text("SELECT fkprescricao FROM demo.ci_revisao WHERE nratendimento = :a"),
        {"a": admission},
    ).all()
    assert [r.fkprescricao for r in reviews] == [review_day]


def test_full_review_revises_admission(
    client, infection_controller_headers, infection_control, admission
):
    """Evaluating every running drug settles every reason"""
    _prescribe_today(admission)
    next_review = (datetime.now() + timedelta(days=3)).replace(microsecond=0)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        notes="Paciente estável",
        next_review_date=next_review.isoformat(),
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    data = response.get_json()["data"]
    assert data["status"] == REVISED
    assert data["pendings"] == []
    assert data["nextReviewDate"] == next_review.isoformat()
    assert data["reviews"][0]["notes"] == "Paciente estável"

    course = data["courses"][0]
    assert course["idDrug"] == ANTIMICROBIAL_DRUG
    assert course["ongoing"] is True
    assert course["evaluation"]["conforming"] is True
    assert course["evaluation"]["posology"]["dose"] == 2.0
    assert course["evaluation"]["posology"]["dailyFrequency"] is not None

    resolutions = {p["tp_pendencia"]: p["tp_resolucao"] for p in _pendings(admission)}
    assert resolutions == {
        NEVER_REVIEWED: InfectionControlResolutionEnum.REVIEW_SAVED.value,
        NO_EVALUATION: InfectionControlResolutionEnum.EVALUATED.value,
    }


def test_partial_review_keeps_admission_pending(
    client, infection_controller_headers, infection_control, admission
):
    """A review that evaluates nothing settles only 'never reviewed'"""
    _prescribe_today(admission)

    response = _review(client, infection_controller_headers, admission)

    assert response.status_code == status.HTTP_200_OK
    data = response.get_json()["data"]
    assert data["status"] == PENDING
    assert [p["type"] for p in data["pendings"]] == [NO_EVALUATION]


def test_reevaluation_supersedes_previous(
    client, infection_controller_headers, infection_control, admission
):
    """Evaluating the same course again supersedes the evaluation in force"""
    _prescribe_today(admission)
    _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
    )
    _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
    )

    first, second = _evaluations(admission)
    assert first["tp_status"] == AntimicrobialEvaluationStatusEnum.SUPERSEDED.value
    assert (
        first["tp_encerramento"] == AntimicrobialEvaluationClosingEnum.SUPERSEDED.value
    )
    assert first["fkci_avaliacao_atm_substituta"] == second["idci_avaliacao_atm"]
    assert second["tp_status"] == AntimicrobialEvaluationStatusEnum.ACTIVE.value
    assert _record(admission)["tp_status"] == REVISED


def test_overlapping_backdated_evaluation_supersedes_previous(
    client, infection_controller_headers, infection_control, admission
):
    """A backdated evaluation whose period reaches the one in force replaces
    it"""
    _prescribe_today(admission)
    _review(client, infection_controller_headers, admission, [ANTIMICROBIAL_DRUG])
    _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=_day(-1).isoformat(),
    )

    first, second = _evaluations(admission)
    assert first["tp_status"] == AntimicrobialEvaluationStatusEnum.SUPERSEDED.value
    assert first["fkci_avaliacao_atm_substituta"] == second["idci_avaliacao_atm"]
    assert second["tp_status"] == AntimicrobialEvaluationStatusEnum.ACTIVE.value


def test_evaluation_over_before_the_one_in_force_goes_to_history(
    client, infection_controller_headers, infection_control, admission
):
    """A period over before the evaluation in force starts is recorded as
    history: the evaluation in force and its reasons stay as they are"""
    _prescribe_today(admission)
    _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        triggers=[EXPIRED],
    )
    # the evaluation in force expired: the admission is pending for it
    _set(
        "ci_avaliacao_atm", admission, dt_validade=datetime.now() - timedelta(minutes=1)
    )
    _run_job(admission)
    assert _record(admission)["tp_status"] == PENDING

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=_day(-1).isoformat(),
        valid_until=(_day(-1) + timedelta(hours=2)).isoformat(),
        triggers=[EXPIRED],
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    in_force, past = _evaluations(admission)
    assert in_force["tp_status"] == AntimicrobialEvaluationStatusEnum.ACTIVE.value
    assert in_force["fkci_avaliacao_atm_substituta"] is None
    assert past["tp_status"] == AntimicrobialEvaluationStatusEnum.CLOSED.value
    assert (
        past["tp_encerramento"] == AntimicrobialEvaluationClosingEnum.RETROACTIVE.value
    )
    # the expired one in force still keeps the admission pending
    assert _record(admission)["tp_status"] == PENDING
    (pending,) = _open_pendings(admission)
    assert pending["tp_pendencia"] == EXPIRED
    assert pending["fkci_avaliacao_atm"] == in_force["idci_avaliacao_atm"]

    course = response.get_json()["data"]["courses"][0]
    assert course["evaluation"]["id"] == str(in_force["idci_avaliacao_atm"])
    assert [e["id"] for e in course["history"]] == [
        str(past["idci_avaliacao_atm"]),
        str(in_force["idci_avaliacao_atm"]),
    ]


def test_suspended_drug_is_settled_on_save(
    client, infection_controller_headers, infection_control, admission
):
    """A drug suspended before being evaluated stops keeping the patient pending"""
    _suspend(_prescribe_today(admission))

    response = _review(client, infection_controller_headers, admission)

    assert response.status_code == status.HTTP_200_OK
    assert response.get_json()["data"]["status"] == CLOSED
    no_evaluation = next(
        p for p in _pendings(admission) if p["tp_pendencia"] == NO_EVALUATION
    )
    assert (
        no_evaluation["tp_resolucao"]
        == InfectionControlResolutionEnum.DRUG_NO_LONGER_ACTIVE.value
    )


# dates are built when the test runs, not at collection: the process clock can
# switch from UTC to America/Sao_Paulo mid-run, and a past date taken before
# the switch would be in the future for the endpoint
@pytest.mark.parametrize(
    "kwargs",
    [
        # validity over before the evaluation starts
        lambda: {"valid_until": (datetime.now() - timedelta(hours=1)).isoformat()},
        lambda: {
            "valid_from": _day(-1).isoformat(),
            "valid_until": (_day(-1) - timedelta(hours=1)).isoformat(),
        },
        lambda: {"next_review_date": (datetime.now() - timedelta(hours=1)).isoformat()},
    ],
)
def test_review_rejects_invalid_dates(
    client, infection_controller_headers, infection_control, admission, kwargs
):
    """Validity ends after the evaluation starts; the next review is ahead"""
    _prescribe_today(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        **kwargs(),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.get_json()["code"] == "errors.invalidParams"
    assert _evaluations(admission) == []


def test_retroactive_evaluation_is_recorded_already_expired(
    client, infection_controller_headers, infection_control, admission
):
    """A backdated evaluation may have its validity over already: watching its
    expiry, it sends the admission straight back to pending"""
    _prescribe_today(admission)
    valid_until = datetime.now() - timedelta(hours=1)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=_day(-1).isoformat(),
        valid_until=valid_until.isoformat(),
        triggers=[EXPIRED],
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    (evaluation,) = _evaluations(admission)
    assert evaluation["dt_validade"] == valid_until
    assert _record(admission)["tp_status"] == PENDING
    (pending,) = _open_pendings(admission)
    assert pending["tp_pendencia"] == EXPIRED
    assert pending["fkci_avaliacao_atm"] == evaluation["idci_avaliacao_atm"]


def test_retroactive_evaluation_without_expiry_trigger_revises(
    client, infection_controller_headers, infection_control, admission
):
    """Without watching its expiry, a retroactive evaluation settles the drug"""
    _prescribe_today(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=_day(-1).isoformat(),
        valid_until=(datetime.now() - timedelta(hours=1)).isoformat(),
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    assert _record(admission)["tp_status"] == REVISED
    assert _open_pendings(admission) == []


def test_evaluation_applies_from_the_review_by_default(
    client, infection_controller_headers, infection_control, admission
):
    """Without a start, the evaluation applies from the moment it is saved"""
    _prescribe_today(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    evaluation = response.get_json()["data"]["courses"][0]["evaluation"]
    assert evaluation["validFrom"] == evaluation["createdAt"]
    row = _evaluations(admission)[0]
    assert row["dt_inicio_validade"] == row["created_at"]


def test_evaluation_can_be_backdated_to_the_course_start(
    client, infection_controller_headers, infection_control, admission
):
    """The infectologist may date the verdict back to the start of the course"""
    _prescribe_today(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=_day(-1).isoformat(),
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    course = response.get_json()["data"]["courses"][0]
    assert course["evaluation"]["validFrom"] == course["start"]
    assert course["evaluation"]["validFrom"] == _day(-1).isoformat()
    assert _evaluations(admission)[0]["dt_inicio_validade"] == _day(-1)


def test_evaluation_starting_at_a_course_start_with_fractional_seconds(
    client, infection_controller_headers, infection_control, admission
):
    """The course start keeps the fractional seconds of its prescription date,
    but clients send the start at second precision: starting at the course
    start (as the form formats it) is accepted and recorded at the course start"""
    course_start = _day(-1).replace(microsecond=654321)
    id_prescription = _prescribe(admission, course_start, _day(1))
    _prescalc(id_prescription)
    _run_job(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=course_start.replace(microsecond=0).isoformat(),
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    assert _evaluations(admission)[0]["dt_inicio_validade"] == course_start


def test_evaluation_ending_within_the_second_of_the_course_start_is_not_inverted(
    client, infection_controller_headers, infection_control, admission
):
    """The start sent at the second of a course start with fractional seconds
    is the course start, so a validity ending at that second still ends
    before the evaluation starts and is rejected"""
    course_start = _day(-1).replace(microsecond=654321)
    id_prescription = _prescribe(admission, course_start, _day(1))
    _prescalc(id_prescription)
    _run_job(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=course_start.replace(microsecond=0).isoformat(),
        valid_until=course_start.replace(microsecond=0).isoformat(),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _evaluations(admission) == []


@pytest.mark.parametrize(
    "valid_from",
    [
        # in the future
        lambda: datetime.now() + timedelta(hours=1),
    ],
)
def test_review_rejects_start_outside_the_course_until_now(
    client, infection_controller_headers, infection_control, admission, valid_from
):
    """An evaluation starts between its course start and now"""
    _prescribe_today(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=valid_from().isoformat(),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.get_json()["code"] == "errors.invalidParams"
    assert _evaluations(admission) == []


def test_review_rejects_drug_not_running(
    client, infection_controller_headers, infection_control, admission
):
    """Only running antimicrobials can be evaluated"""
    _prescribe_today(admission)

    response = _review(
        client, infection_controller_headers, admission, evaluations=[OTHER_DRUG]
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _evaluations(admission) == []


def test_review_rejects_admission_not_followed(
    client, infection_controller_headers, infection_control, admission
):
    """An admission is reviewed only once it is followed"""
    _prescribe(admission, _day(-1), _day(1))

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.get_json()["code"] == "errors.invalidRecord"
    assert _record(admission) is None


@pytest.mark.parametrize(
    "treatment_type",
    [
        AntimicrobialTreatmentTypeEnum.CULTURE_GUIDED.value,
        AntimicrobialTreatmentTypeEnum.DIRECTED.value,
    ],
)
def test_evaluation_records_treatment_type_and_focus(
    client, infection_controller_headers, infection_control, admission, treatment_type
):
    """Each evaluated drug keeps why it is given and its infection foci, sorted
    and without repeats"""
    _prescribe_today(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        treatment_type=treatment_type,
        infection_foci=[
            InfectionFocusEnum.URINARY.value,
            InfectionFocusEnum.ABDOMINAL.value,
            InfectionFocusEnum.URINARY.value,
        ],
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    evaluation = response.get_json()["data"]["courses"][0]["evaluation"]
    assert evaluation["treatmentType"] == treatment_type
    foci = [InfectionFocusEnum.URINARY.value, InfectionFocusEnum.ABDOMINAL.value]
    assert evaluation["infectionFoci"] == foci

    [record] = _evaluations(admission)
    assert record["tp_tratamento"] == treatment_type
    assert record["tp_focos_infeccao"] == foci


@pytest.mark.parametrize(
    "treatment_type",
    [
        AntimicrobialTreatmentTypeEnum.SURGICAL_PROPHYLAXIS.value,
        AntimicrobialTreatmentTypeEnum.MEDICAL_PROPHYLAXIS.value,
    ],
)
def test_prophylaxis_needs_no_focus(
    client, infection_controller_headers, infection_control, admission, treatment_type
):
    """A drug that prevents an infection may be evaluated without a focus"""
    _prescribe_today(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        treatment_type=treatment_type,
        infection_foci=[],
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    [record] = _evaluations(admission)
    assert record["tp_tratamento"] == treatment_type
    assert record["tp_focos_infeccao"] is None
    assert (
        response.get_json()["data"]["courses"][0]["evaluation"]["infectionFoci"] == []
    )


@pytest.mark.parametrize(
    "indication",
    [
        # no treatment type
        {"treatment_type": None},
        {"treatment_type": 99},
        # a treatment needs its focus
        {
            "treatment_type": AntimicrobialTreatmentTypeEnum.EMPIRICAL.value,
            "infection_foci": [],
        },
        {
            "treatment_type": AntimicrobialTreatmentTypeEnum.CULTURE_GUIDED.value,
            "infection_foci": [],
        },
        {
            "treatment_type": AntimicrobialTreatmentTypeEnum.DIRECTED.value,
            "infection_foci": [],
        },
        # every focus must be known
        {"infection_foci": [99]},
        {"infection_foci": [InfectionFocusEnum.URINARY.value, 99]},
    ],
)
def test_review_rejects_invalid_treatment_type_or_focus(
    client, infection_controller_headers, infection_control, admission, indication
):
    """400 without a valid treatment type, or a treatment without its focus"""
    _prescribe_today(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        **indication,
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.get_json()["code"] == "errors.invalidParams"
    assert _evaluations(admission) == []


def test_review_accepts_start_at_the_start_of_a_course_not_started_yet(
    client, infection_controller_headers, infection_control, admission
):
    """A prescription dated ahead (a clock or an order scheduled for later) makes
    a running course whose start is still in the future: the form's default
    start, the course start, must be accepted and recorded as sent"""
    course_start = (datetime.now() + timedelta(hours=1)).replace(microsecond=654321)
    id_prescription = _prescribe(admission, course_start, _day(2))
    _prescalc(id_prescription)
    _run_job(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=course_start.replace(microsecond=0).isoformat(),
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    assert _evaluations(admission)[0]["dt_inicio_validade"] == course_start


def test_review_rejects_start_after_a_course_not_started_yet(
    client, infection_controller_headers, infection_control, admission
):
    """A course not started yet still can't be evaluated from after its start"""
    course_start = datetime.now() + timedelta(hours=1)
    id_prescription = _prescribe(admission, course_start, _day(2))
    _prescalc(id_prescription)
    _run_job(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=(course_start + timedelta(minutes=30)).isoformat(),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _evaluations(admission) == []


def test_review_moves_a_start_before_the_live_course_start_to_it(
    client, infection_controller_headers, infection_control, admission
):
    """The form may hold a course start older than the live one (the course
    was rebuilt after the form loaded, e.g. its first prescriptions archived):
    the evaluation starts at the live course start, never before the course"""
    course_start = _day(-1).replace(microsecond=654321)
    id_prescription = _prescribe(admission, course_start, _day(1))
    _prescalc(id_prescription)
    _run_job(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=(course_start - timedelta(hours=5))
        .replace(microsecond=0)
        .isoformat(),
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    assert _evaluations(admission)[0]["dt_inicio_validade"] == course_start


def test_review_start_rejection_is_logged_with_the_bound_and_seconds(
    client, infection_controller_headers, infection_control, admission, caplog
):
    """The log tells which bound failed and by how many seconds, ids only"""
    course_start = datetime.now() + timedelta(hours=1)
    id_prescription = _prescribe(admission, course_start, _day(2))
    _prescalc(id_prescription)
    _run_job(admission)

    with caplog.at_level("WARNING"):
        response = _review(
            client,
            infection_controller_headers,
            admission,
            evaluations=[ANTIMICROBIAL_DRUG],
            valid_from=(course_start + timedelta(minutes=30)).isoformat(),
        )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    logged = [
        json.loads(r.getMessage())
        for r in caplog.records
        if "infection_control_review_start" in r.getMessage()
    ]
    assert len(logged) == 1
    assert logged[0]["bound"] == "after_limit"
    assert 1799 <= logged[0]["seconds"] <= 1801
    assert logged[0]["id_drug"] == ANTIMICROBIAL_DRUG
    assert logged[0]["course_starts_after_now"] is True


def _future_course(admission, hours=1):
    """A running course that starts `hours` from now (fractional seconds)"""
    course_start = (datetime.now() + timedelta(hours=hours)).replace(microsecond=654321)
    id_prescription = _prescribe(admission, course_start, _day(2))
    _prescalc(id_prescription)
    _run_job(admission)
    return course_start


def test_review_without_start_on_a_course_not_started_yet_starts_at_the_course(
    client, infection_controller_headers, infection_control, admission
):
    """An empty start is the latest of now and the course start: an evaluation
    never covers time before its course"""
    course_start = _future_course(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    assert _evaluations(admission)[0]["dt_inicio_validade"] == course_start


def test_second_review_of_a_course_not_started_yet_supersedes_the_first(
    client, infection_controller_headers, infection_control, admission
):
    """An evaluation starting in the future is in force: the next review
    replaces it instead of being closed as retroactive"""
    course_start = _future_course(admission)
    first = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=course_start.replace(microsecond=0).isoformat(),
    )
    assert first.status_code == status.HTTP_200_OK, first.get_json()

    second = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_until=(course_start + timedelta(minutes=5)).isoformat(),
    )

    assert second.status_code == status.HTTP_200_OK, second.get_json()
    statuses = sorted(e["tp_status"] for e in _evaluations(admission))
    assert statuses == sorted(
        [
            AntimicrobialEvaluationStatusEnum.SUPERSEDED.value,
            AntimicrobialEvaluationStatusEnum.ACTIVE.value,
        ]
    )


def test_review_rejects_start_far_before_the_course_start(
    client, infection_controller_headers, infection_control, admission
):
    """Only a start near the live course start is taken as a stale form: one
    far back (a mistyped date) is rejected, not silently moved"""
    course_start = _day(-1)
    id_prescription = _prescribe(admission, course_start, _day(1))
    _prescalc(id_prescription)
    _run_job(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=(course_start - timedelta(days=30)).isoformat(),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _evaluations(admission) == []


def test_review_ending_before_the_course_start_says_so(
    client, infection_controller_headers, infection_control, admission
):
    """A stale form's start and end, both before the live course start, is
    answered with a message about the course start, not the start/end order"""
    course_start = _day(-1)
    id_prescription = _prescribe(admission, course_start, _day(1))
    _prescalc(id_prescription)
    _run_job(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=(course_start - timedelta(hours=5)).isoformat(),
        valid_until=(course_start - timedelta(hours=2)).isoformat(),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "início do tratamento" in response.get_json()["message"]
    assert _evaluations(admission) == []


def test_review_start_log_has_schema_and_user(
    client, infection_controller_headers, infection_control, admission, caplog
):
    """The start log can be traced to a schema and a user"""
    course_start = _day(-1)
    id_prescription = _prescribe(admission, course_start, _day(1))
    _prescalc(id_prescription)
    _run_job(admission)

    with caplog.at_level("WARNING"):
        _review(
            client,
            infection_controller_headers,
            admission,
            evaluations=[ANTIMICROBIAL_DRUG],
            valid_from=(course_start - timedelta(hours=5)).isoformat(),
        )

    logged = [
        json.loads(r.getMessage())
        for r in caplog.records
        if "infection_control_review_start" in r.getMessage()
    ]
    assert len(logged) == 1
    assert logged[0]["bound"] == "before_course_start"
    assert logged[0]["rejected"] is False
    assert logged[0]["schema"] and logged[0]["user"]


def test_review_ending_before_a_course_not_started_yet_does_not_ask_to_reload(
    client, infection_controller_headers, infection_control, admission
):
    """With the start not moved, reloading would give the same form: the
    message names the validity, not a reload"""
    course_start = _future_course(admission)

    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_until=(course_start - timedelta(minutes=10)).isoformat(),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "recarregue" not in response.get_json()["message"]
    assert _evaluations(admission) == []
