"""Tests: where an admission stands in the infection control, outside its page

The screening reads the status and the last review of the admission
(``GET /infection-control/admission/<n>/summary``), open to READ_PRESCRIPTION
as well as READ_INFECTION_CONTROL; the patient prioritization brings the
status of each admission (``infectionControlStatus``, None when not followed).
Both only with INFECTION_CONTROL on.
"""

from datetime import datetime, timedelta

from models.enums import InfectionControlPendingTypeEnum
from tests.integration.infection_control.helpers import (
    ANTIMICROBIAL_DRUG,
    OTHER_DRUG,
    PENDING,
    REVISED,
    _prescribe,
    _prescalc,
    _prescribe_today,
    _review,
)
from utils import status


def _summary_url(admission_number):
    return f"/infection-control/admission/{admission_number}/summary"


def _summary(client, headers, admission_number):
    response = client.get(_summary_url(admission_number), headers=headers)
    assert response.status_code == status.HTTP_200_OK
    return response.get_json()["data"]


def test_admission_not_followed(client, viewer_headers, infection_control, admission):
    """An admission the infection control doesn't follow has no status"""
    summary = _summary(client, viewer_headers, admission)

    assert summary["enabled"] is True
    assert summary["followed"] is False
    assert summary["status"] is None
    assert summary["pendings"] == []
    assert summary["lastReview"] is None


def test_admission_never_reviewed(client, viewer_headers, infection_control, admission):
    """Followed and pending, with the reasons that keep it so and no review"""
    _prescribe_today(admission)

    summary = _summary(client, viewer_headers, admission)

    assert summary["followed"] is True
    assert summary["status"] == PENDING
    assert summary["statusDate"] is not None
    assert InfectionControlPendingTypeEnum.NEVER_REVIEWED.value in [
        p["type"] for p in summary["pendings"]
    ]
    assert summary["lastReview"] is None


def test_last_review(
    client, viewer_headers, infection_controller_headers, infection_control, admission
):
    """The latest review, with the evaluations it recorded and the drug names"""
    _prescribe_today(admission)
    next_review = (datetime.now() + timedelta(days=3)).replace(microsecond=0)
    first = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        notes="Primeira revisão",
    )
    assert first.status_code == status.HTTP_200_OK
    last = _review(
        client,
        infection_controller_headers,
        admission,
        notes="Revisão de teste",
        next_review_date=next_review.isoformat(),
    )
    assert last.status_code == status.HTTP_200_OK

    summary = _summary(client, viewer_headers, admission)

    assert summary["status"] == REVISED
    review = summary["lastReview"]
    # the latest one only, even when it evaluated no drug
    assert review["notes"] == "Revisão de teste"
    assert review["evaluations"] == []
    assert review["createdBy"]
    assert review["nextReviewDate"].startswith(next_review.date().isoformat())


def test_last_review_evaluations(
    client, viewer_headers, infection_controller_headers, infection_control, admission
):
    """Each evaluation of the last review, its drug named"""
    _prescribe_today(admission)
    response = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        notes="Revisão de teste",
        evaluation_notes="Manter",
    )
    assert response.status_code == status.HTTP_200_OK

    summary = _summary(client, viewer_headers, admission)

    evaluations = summary["lastReview"]["evaluations"]
    assert [(e["idDrug"], e["conforming"], e["notes"]) for e in evaluations] == [
        (ANTIMICROBIAL_DRUG, True, "Manter")
    ]
    assert summary["drugNames"][str(ANTIMICROBIAL_DRUG)]
    assert summary["pendings"] == []


def test_readers(
    client, viewer_headers, user_manager_headers, infection_control, admission
):
    """READ_PRESCRIPTION reads the summary but not the page; neither: 401"""
    _prescribe_today(admission)

    assert (
        client.get(_summary_url(admission), headers=viewer_headers).status_code
        == status.HTTP_200_OK
    )
    assert (
        client.get(
            f"/infection-control/admission/{admission}", headers=viewer_headers
        ).status_code
        == status.HTTP_401_UNAUTHORIZED
    )
    assert (
        client.get(_summary_url(admission), headers=user_manager_headers).status_code
        == status.HTTP_401_UNAUTHORIZED
    )


def test_feature_off(client, viewer_headers, admission):
    """Without INFECTION_CONTROL there is nothing to show"""
    assert _summary(client, viewer_headers, admission) == {
        "enabled": False,
        "admissionNumber": admission,
    }


def _prioritization(client, headers, agg=True, **filters):
    """The prioritization rows of the last two days, by admission"""
    response = client.post(
        "/prescriptions",
        json={
            "startDate": (datetime.now() - timedelta(days=1)).date().isoformat(),
            "endDate": datetime.now().date().isoformat(),
            "agg": 1 if agg else 0,
            **filters,
        },
        headers=headers,
    )
    assert response.status_code == status.HTTP_200_OK
    return {row["admissionNumber"]: row for row in response.get_json()["data"]}


def test_prioritization_status(
    client, analyst_headers, infection_control, admission, second_admission
):
    """The patient prioritization brings the status, None when not followed"""
    _prescribe_today(admission)
    # no antimicrobial: not followed
    _prescalc(
        _prescribe(
            second_admission,
            datetime.now() - timedelta(days=1),
            datetime.now() + timedelta(days=1),
            drugs=(OTHER_DRUG,),
        )
    )

    rows = _prioritization(client, analyst_headers)

    assert rows[admission]["infectionControlStatus"] == PENDING
    assert "infectionControlStatus" in rows[second_admission]
    assert rows[second_admission]["infectionControlStatus"] is None


def test_prioritization_status_only_for_patients(
    client, analyst_headers, infection_control, admission
):
    """The prescription prioritization doesn't bring it"""
    _prescribe_today(admission)

    rows = _prioritization(client, analyst_headers, agg=False)

    assert "infectionControlStatus" not in rows[admission]


def test_prioritization_status_feature_off(client, analyst_headers, admission):
    """Without INFECTION_CONTROL the patient prioritization doesn't bring it"""
    _prescalc(
        _prescribe(
            admission,
            datetime.now() - timedelta(days=1),
            datetime.now() + timedelta(days=1),
        )
    )

    rows = _prioritization(client, analyst_headers)

    assert "infectionControlStatus" not in rows[admission]


def _followed_and_not(admission, second_admission):
    """The first admission followed (pending), the second not followed"""
    _prescribe_today(admission)
    _prescalc(
        _prescribe(
            second_admission,
            datetime.now() - timedelta(days=1),
            datetime.now() + timedelta(days=1),
            drugs=(OTHER_DRUG,),
        )
    )


def test_prioritization_filter(
    client, analyst_headers, infection_control, admission, second_admission
):
    """Filter by status; 0 is not followed, and several statuses add up"""
    _followed_and_not(admission, second_admission)
    ours = {admission, second_admission}

    def admissions(statuses):
        rows = _prioritization(
            client, analyst_headers, infectionControlStatus=statuses
        )
        return set(rows) & ours

    assert admissions([PENDING]) == {admission}
    assert admissions([0]) == {second_admission}
    assert admissions([PENDING, 0]) == ours
    assert admissions([REVISED]) == set()
    assert admissions([]) == ours


def test_prioritization_filter_feature_off(
    client, analyst_headers, admission, second_admission
):
    """Without INFECTION_CONTROL the filter is ignored"""
    _followed_and_not(admission, second_admission)

    rows = _prioritization(client, analyst_headers, infectionControlStatus=[0])

    assert {admission, second_admission} <= set(rows)
