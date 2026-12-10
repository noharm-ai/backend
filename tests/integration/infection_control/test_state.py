"""Tests: infection control follow-up, the admission state and the worklist"""

import json
from datetime import datetime, timedelta

from sqlalchemy import text

from models.enums import AntimicrobialEvaluationStatusEnum
from models.main import db
from services.infection_control import infection_control_service
from tests.conftest import session, session_commit
from tests.integration.infection_control.helpers import (
    ADULT_SEGMENT,
    ANTIMICROBIAL_DRUG,
    CLOSED,
    CPOE_SEGMENT,
    DEPARTMENT_BY_SEGMENT,
    NEVER_REVIEWED,
    NO_EVALUATION,
    OTHER_ADULT_DEPARTMENT,
    OTHER_DRUG,
    PATIENT_ID,
    PENDING,
    REVISED,
    SCHEDULED_DATE,
    _day,
    _evaluations,
    _prescalc,
    _prescribe,
    _prescribe_today,
    _review,
    _run_job,
    _set,
)
from utils import status


def test_state_requires_permission(client, viewer_headers, admission):
    """401 without READ_INFECTION_CONTROL, even with READ_PRESCRIPTION"""
    response = client.get(
        f"/infection-control/admission/{admission}", headers=viewer_headers
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_state_without_feature(client, infection_controller_headers, admission):
    """The page learns the feature is off"""
    response = client.get(
        f"/infection-control/admission/{admission}",
        headers=infection_controller_headers,
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.get_json()["data"]["enabled"] is False


def test_state_of_followed_admission(
    client, infection_controller_headers, infection_control, admission
):
    """Status, open reasons and the courses of a followed admission"""
    _prescribe_today(admission)

    response = client.get(
        f"/infection-control/admission/{admission}",
        headers=infection_controller_headers,
    )

    data = response.get_json()["data"]
    assert data["followed"] is True
    assert data["status"] == PENDING
    assert [p["type"] for p in data["pendings"]] == [NEVER_REVIEWED, NO_EVALUATION]
    assert data["courses"][0]["evaluation"] is None


def _view(client, headers, admission):
    """The infection control page of an admission: timeline and follow-up"""
    response = client.get(
        f"/infection-control/antimicrobial-timeline/{admission}", headers=headers
    )
    assert response.status_code == status.HTTP_200_OK
    return response.get_json()["data"]


def test_view_without_feature(client, infection_controller_headers, admission):
    """The page loads its timeline and learns the feature is off"""
    _prescribe_today(admission, job=False)

    data = _view(client, infection_controller_headers, admission)

    assert len(data["courses"]) == 1
    assert data["followUp"] == {"enabled": False, "admissionNumber": admission}


def test_view_brings_follow_up(
    client, infection_controller_headers, infection_control, admission
):
    """The timeline comes with the follow-up, both from the same courses"""
    _prescribe_today(admission)

    data = _view(client, infection_controller_headers, admission)

    follow_up = data["followUp"]
    assert follow_up["followed"] is True
    assert follow_up["status"] == PENDING
    # the page places each evaluation on the course with the same drug and start
    assert [(c["idDrug"], c["start"]) for c in follow_up["courses"]] == [
        (c["idDrug"], c["start"]) for c in data["courses"]
    ]


def test_view_survives_follow_up_failure(
    client, infection_controller_headers, infection_control, admission, monkeypatch
):
    """A failing follow-up (here a query error) still lets the timeline
    through, without the follow-up"""
    _prescribe_today(admission)

    def failing_state(**kwargs):
        db.session.execute(text("SELECT 1 / 0"))

    monkeypatch.setattr(infection_control_service, "_get_state", failing_state)

    data = _view(client, infection_controller_headers, admission)

    assert len(data["courses"]) == 1
    assert data["followUp"] is None


def test_worklist_requires_permission(
    client, viewer_headers, infection_control, admission
):
    """401 without READ_INFECTION_CONTROL, even with READ_PRESCRIPTION"""
    _prescribe_today(admission)

    response = client.post(
        "/infection-control/admissions",
        json={"status": [PENDING], "limit": 500},
        headers=viewer_headers,
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_worklist_lists_pending_admission(
    client, infection_controller_headers, infection_control, admission
):
    """The worklist brings the admission with its open reasons"""
    _prescribe_today(admission)

    response = client.post(
        "/infection-control/admissions",
        json={"status": [PENDING], "limit": 500},
        headers=infection_controller_headers,
    )

    assert response.status_code == status.HTTP_200_OK
    rows = [
        a
        for a in response.get_json()["data"]["admissions"]
        if a["admissionNumber"] == admission
    ]
    assert len(rows) == 1
    assert rows[0]["idPatient"] == str(PATIENT_ID)
    assert [p["type"] for p in rows[0]["pendings"]] == [NEVER_REVIEWED, NO_EVALUATION]


def _worklist(client, headers, admission, **filters):
    """The worklist narrowed to one admission, plus the given filters"""
    response = client.post(
        "/infection-control/admissions",
        json={"status": [PENDING], "admissionNumbers": [admission], **filters},
        headers=headers,
    )
    assert response.status_code == status.HTTP_200_OK
    return response.get_json()["data"]


def test_worklist_filters_by_department(
    client, infection_controller_headers, infection_control, admission
):
    """The department of the latest prescription narrows the worklist"""
    _prescribe_today(admission)

    def listed(**filters):
        data = _worklist(client, infection_controller_headers, admission, **filters)
        return [a["admissionNumber"] for a in data["admissions"]]

    assert listed(idDepartment=[DEPARTMENT_BY_SEGMENT[ADULT_SEGMENT]]) == [admission]
    assert listed(idDepartment=[DEPARTMENT_BY_SEGMENT[CPOE_SEGMENT]]) == []


def test_worklist_filters_by_segment(
    client, infection_controller_headers, infection_control, admission
):
    """The segment of the latest prescription narrows the worklist, along with
    the department"""
    _prescribe_today(admission)

    def listed(**filters):
        data = _worklist(client, infection_controller_headers, admission, **filters)
        return [a["admissionNumber"] for a in data["admissions"]]

    assert listed(idSegment=[ADULT_SEGMENT]) == [admission]
    assert listed(idSegment=[CPOE_SEGMENT]) == []
    assert listed(idSegment=[ADULT_SEGMENT, CPOE_SEGMENT]) == [admission]
    assert listed(
        idSegment=[ADULT_SEGMENT],
        idDepartment=[DEPARTMENT_BY_SEGMENT[ADULT_SEGMENT]],
    ) == [admission]
    assert (
        listed(
            idSegment=[CPOE_SEGMENT],
            idDepartment=[DEPARTMENT_BY_SEGMENT[ADULT_SEGMENT]],
        )
        == []
    )


def test_worklist_follows_patient_to_another_department(
    client, infection_controller_headers, infection_control, admission
):
    """The department filtered by and the bed and department shown are those
    of the latest prescription-day, as the patient moves"""
    _prescribe_today(admission)
    _prescalc(
        _prescribe(
            admission,
            _day(0),
            _day(1),
            drugs=(OTHER_DRUG,),
            id_department=OTHER_ADULT_DEPARTMENT,
            bed="202",
        )
    )
    # the move is a new prescription-day: the job points the record at it
    _run_job(admission)

    def listed(**filters):
        data = _worklist(client, infection_controller_headers, admission, **filters)
        return [a["admissionNumber"] for a in data["admissions"]]

    assert listed(idDepartment=[OTHER_ADULT_DEPARTMENT]) == [admission]
    assert listed(idDepartment=[DEPARTMENT_BY_SEGMENT[ADULT_SEGMENT]]) == []

    [row] = _worklist(client, infection_controller_headers, admission)["admissions"]
    assert row["bed"] == "202"
    assert row["department"] == "Setor Adulto 2"


def test_worklist_lists_record_not_pointed_yet(
    client, infection_controller_headers, infection_control, admission
):
    """A record not pointed at a prescription yet is listed, without bed and
    department, and left out by the department filter"""
    _prescribe_today(admission)
    _set("ci_atendimento", admission, fkprescricao_ultima=None)

    [row] = _worklist(client, infection_controller_headers, admission)["admissions"]
    assert row["admissionNumber"] == admission
    assert row["bed"] is None
    assert row["department"] is None

    data = _worklist(
        client,
        infection_controller_headers,
        admission,
        idDepartment=[DEPARTMENT_BY_SEGMENT[ADULT_SEGMENT]],
    )
    assert data["admissions"] == []


def test_worklist_filters_by_pending_type(
    client, infection_controller_headers, infection_control, admission
):
    """Only admissions with an open reason of the chosen types"""
    _prescribe_today(admission)

    def listed(**filters):
        data = _worklist(client, infection_controller_headers, admission, **filters)
        return [a["admissionNumber"] for a in data["admissions"]]

    assert listed(pendingTypes=[NO_EVALUATION]) == [admission]
    assert listed(pendingTypes=[SCHEDULED_DATE, NO_EVALUATION]) == [admission]
    assert listed(pendingTypes=[SCHEDULED_DATE]) == []


def test_worklist_counts_the_matching_admissions(
    client, infection_controller_headers, infection_control, admission
):
    """count is every admission matching the filters and statuses, beyond
    the limit"""
    _prescribe_today(admission)

    def worklist(statuses, limit=500):
        return client.post(
            "/infection-control/admissions",
            json={
                "status": statuses,
                "admissionNumbers": [admission],
                "limit": limit,
            },
            headers=infection_controller_headers,
        ).get_json()["data"]

    assert worklist([PENDING])["count"] == 1
    assert worklist([REVISED, CLOSED])["count"] == 0
    assert worklist([PENDING, REVISED])["count"] == 1

    # a page past the admissions still counts them all
    past = client.post(
        "/infection-control/admissions",
        json={"status": [PENDING], "admissionNumbers": [admission], "offset": 1},
        headers=infection_controller_headers,
    ).get_json()["data"]
    assert past["admissions"] == []
    assert past["count"] == 1


def test_worklist_counts_up_to_the_count_limit(
    client,
    infection_controller_headers,
    infection_control,
    admission,
    second_admission,
    monkeypatch,
):
    """Only a list cut by the limit counts its matches, up to COUNT_LIMIT, and
    says when more match"""
    _prescribe_today(admission)
    _prescribe_today(second_admission)

    def worklist(limit):
        return client.post(
            "/infection-control/admissions",
            json={
                "status": [PENDING],
                "admissionNumbers": [admission, second_admission],
                "limit": limit,
            },
            headers=infection_controller_headers,
        ).get_json()["data"]

    def fail(*args, **kwargs):
        raise RuntimeError("counted a list holding every match")

    with monkeypatch.context() as patch:
        patch.setattr(
            "repository.infection_control.infection_control_repository"
            ".count_admissions",
            fail,
        )
        data = worklist(limit=500)
    assert len(data["admissions"]) == 2
    assert data["count"] == 2
    assert data["countLimited"] is False

    data = worklist(limit=1)
    assert len(data["admissions"]) == 1
    assert data["count"] == 2
    assert data["countLimited"] is False

    monkeypatch.setattr(infection_control_service, "COUNT_LIMIT", 1)
    data = worklist(limit=1)
    assert data["count"] == 1
    assert data["countLimited"] is True


def test_worklist_filters_overdue_review(
    client, infection_controller_headers, infection_control, admission
):
    """Only admissions whose scheduled review date has passed"""
    _prescribe_today(admission)

    def listed():
        data = _worklist(
            client, infection_controller_headers, admission, overdueReview=True
        )
        return [a["admissionNumber"] for a in data["admissions"]]

    # no review scheduled
    assert listed() == []

    for offset, expected in ((1, []), (-1, [admission])):
        session.execute(
            text(
                "UPDATE demo.ci_atendimento SET dt_proxima_revisao = :date "
                "WHERE nratendimento = :admission"
            ),
            {"date": datetime.now() + timedelta(days=offset), "admission": admission},
        )
        session_commit()
        assert listed() == expected


def _close(admission_number, days_ago):
    """Close the admission record as of some days ago"""
    _set(
        "ci_atendimento",
        admission_number,
        tp_status=CLOSED,
        dt_status=datetime.now() - timedelta(days=days_ago),
    )


def test_worklist_lists_closed_within_closed_days(
    client, infection_controller_headers, infection_control, admission
):
    """Closed admissions are listed only within closedDays of closing (30 by
    default), unless asked by admission number"""
    _prescribe_today(admission)
    _close(admission, days_ago=40)

    def listed(**filters):
        response = client.post(
            "/infection-control/admissions",
            json={"status": [CLOSED], "limit": 500, **filters},
            headers=infection_controller_headers,
        )
        assert response.status_code == status.HTTP_200_OK
        return [
            a["admissionNumber"]
            for a in response.get_json()["data"]["admissions"]
            if a["admissionNumber"] == admission
        ]

    assert listed() == []
    assert listed(closedDays=60) == [admission]
    assert listed(admissionNumbers=[admission]) == [admission]


def test_worklist_leaves_closed_out_of_open_only_filters(
    client,
    infection_controller_headers,
    infection_control,
    admission,
    second_admission,
):
    """A closed record has nothing running, no open reason and no evaluation
    in force: the filters asking for them leave the closed ones out without
    looking at them, even when the record still keeps what it last saw"""
    _prescribe_today(admission)
    _prescribe_today(second_admission)
    # closed by hand, so its indicadores still have the running course
    _close(admission, days_ago=1)

    def listed(statuses, **filters):
        response = client.post(
            "/infection-control/admissions",
            json={
                "status": statuses,
                "admissionNumbers": [admission, second_admission],
                **filters,
            },
            headers=infection_controller_headers,
        )
        assert response.status_code == status.HTTP_200_OK
        return [a["admissionNumber"] for a in response.get_json()["data"]["admissions"]]

    assert listed([CLOSED]) == [admission]
    assert listed([CLOSED], antimicrobials=[{"idDrug": [ANTIMICROBIAL_DRUG]}]) == []
    assert listed([CLOSED], awareLevels=[1, 2, 3]) == []
    assert listed([CLOSED], pendingTypes=[NO_EVALUATION]) == []
    assert listed([CLOSED], nonConforming=True) == []
    # a criterion asking for nothing asks for nothing of the closed ones either
    assert listed([CLOSED], antimicrobials=[{"treatmentDayFrom": 1}]) == [admission]
    assert listed([PENDING, CLOSED], pendingTypes=[NO_EVALUATION]) == [second_admission]


def test_worklist_lists_open_first_and_latest_closed_first(
    client,
    infection_controller_headers,
    infection_control,
    admission,
    second_admission,
    third_admission,
):
    """The open admissions come first, longest in their status first, then the
    closed ones, latest closed first"""
    for admission_number in (admission, second_admission, third_admission):
        _prescribe_today(admission_number)
    _close(second_admission, days_ago=5)
    _close(third_admission, days_ago=1)

    response = client.post(
        "/infection-control/admissions",
        json={
            "status": [PENDING, REVISED, CLOSED],
            "admissionNumbers": [admission, second_admission, third_admission],
        },
        headers=infection_controller_headers,
    )

    assert response.status_code == status.HTTP_200_OK
    assert [
        a["admissionNumber"] for a in response.get_json()["data"]["admissions"]
    ] == [
        admission,
        third_admission,
        second_admission,
    ]

    # reversed: the open ones still first, then the earliest closed first
    response = client.post(
        "/infection-control/admissions",
        json={
            "status": [PENDING, REVISED, CLOSED],
            "admissionNumbers": [admission, second_admission, third_admission],
            "orderDirection": "asc",
        },
        headers=infection_controller_headers,
    )
    assert [
        a["admissionNumber"] for a in response.get_json()["data"]["admissions"]
    ] == [
        admission,
        second_admission,
        third_admission,
    ]


def _set_global_score(admission_number, score):
    """Give the prescription-day the record points at a global score, as
    prescalc keeps it on indicadores (None removes it)"""
    session.execute(
        text(
            "UPDATE demo.prescricao SET indicadores = CAST(:features AS json) "
            "WHERE fkprescricao = (SELECT fkprescricao_ultima "
            "FROM demo.ci_atendimento WHERE nratendimento = :admission)"
        ),
        {
            "features": "{}" if score is None else f'{{"globalScore": {score}}}',
            "admission": admission_number,
        },
    )
    session_commit()


def test_worklist_orders_by_global_score(
    client,
    infection_controller_headers,
    infection_control,
    admission,
    second_admission,
    third_admission,
):
    """Each admission brings the global score of its latest prescription-day;
    ordered by it, the highest comes first and one without it last, in the
    list the limit cuts"""
    for admission_number in (admission, second_admission, third_admission):
        _prescribe_today(admission_number)
    _set_global_score(admission, None)
    _set_global_score(second_admission, 12)
    _set_global_score(third_admission, 95)

    def listed(**params):
        response = client.post(
            "/infection-control/admissions",
            json={
                "status": [PENDING, REVISED],
                "admissionNumbers": [admission, second_admission, third_admission],
                **params,
            },
            headers=infection_controller_headers,
        )
        assert response.status_code == status.HTTP_200_OK, response.get_json()
        return [
            (a["admissionNumber"], a["globalScore"])
            for a in response.get_json()["data"]["admissions"]
        ]

    assert listed(orderBy="globalScore") == [
        (third_admission, 95),
        (second_admission, 12),
        (admission, None),
    ]
    assert listed(orderBy="globalScore", limit=1) == [(third_admission, 95)]
    # reversed: the lowest first, none still last
    assert listed(orderBy="globalScore", orderDirection="asc") == [
        (second_admission, 12),
        (third_admission, 95),
        (admission, None),
    ]
    # the default order is kept: longest in their status first
    assert [number for number, _ in listed()] == [
        admission,
        second_admission,
        third_admission,
    ]
    assert [number for number, _ in listed(orderDirection="asc")] == [
        third_admission,
        second_admission,
        admission,
    ]


def test_worklist_orders_by_global_score_open_first(
    client,
    infection_controller_headers,
    infection_control,
    admission,
    second_admission,
):
    """Ordered by global score, the open admissions still come first: a closed
    record keeps the score of its last day followed, stale. A score kept as
    "12.0" reads as 12"""
    for admission_number in (admission, second_admission):
        _prescribe_today(admission_number)
    _set_global_score(admission, 40)
    _set_global_score(second_admission, 95)
    _close(second_admission, days_ago=20)
    session.execute(
        text(
            "UPDATE demo.prescricao "
            "SET indicadores = CAST('{\"globalScore\": 12.0}' AS json) "
            "WHERE fkprescricao = (SELECT fkprescricao_ultima "
            "FROM demo.ci_atendimento WHERE nratendimento = :admission)"
        ),
        {"admission": admission},
    )
    session_commit()

    response = client.post(
        "/infection-control/admissions",
        json={
            "status": [PENDING, REVISED, CLOSED],
            "admissionNumbers": [admission, second_admission],
            "orderBy": "globalScore",
        },
        headers=infection_controller_headers,
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    assert [
        (a["admissionNumber"], a["globalScore"])
        for a in response.get_json()["data"]["admissions"]
    ] == [(admission, 12), (second_admission, 95)]


def _set_courses(admission_number, courses):
    """Keep running courses on the record as the rule does (indicadores), or
    none at all (None: a record the rule never ran on)"""
    session.execute(
        text(
            "UPDATE demo.ci_atendimento SET indicadores = CAST(:features AS jsonb) "
            "WHERE nratendimento = :admission"
        ),
        {
            "features": None if courses is None else json.dumps({"courses": courses}),
            "admission": admission_number,
        },
    )
    session_commit()


def _course(aware_level, end_days=None, **extra):
    """A running course as the rule keeps it: its AWaRe level and when its
    last order ends (days from now; None for an open-ended order)"""
    end = None if end_days is None else (datetime.now() + timedelta(days=end_days))
    return {
        "awareLevel": aware_level,
        "start": (datetime.now() - timedelta(days=3)).isoformat(),
        "end": None if end is None else end.isoformat(),
        **extra,
    }


def test_worklist_orders_by_aware_score(
    client,
    infection_controller_headers,
    infection_control,
    admission,
    second_admission,
    third_admission,
):
    """The AWaRe score sums the weight of each antimicrobial still prescribed
    by its group, whatever its treatment day: a course kept only for the gap
    tolerance doesn't count, one exempt from review does. Ordered by it, the
    highest comes first and a record the rule never ran on last"""
    for admission_number in (admission, second_admission, third_admission):
        _prescribe_today(admission_number)
    # Watch with Access (open-ended): 2 + 1
    _set_courses(admission, [_course(2, end_days=1), _course(1)])
    # Reserve, an unclassified one exempt from review, and an Access one that
    # already ended (kept for the gap tolerance): 3 + 1
    _set_courses(
        second_admission,
        [
            _course(3, end_days=1),
            _course(None, end_days=1, reviewRequired=False),
            _course(1, end_days=-1),
        ],
    )
    _set_courses(third_admission, None)

    def listed(**params):
        """The three admissions in the worklist's order, with their AWaRe score"""
        response = client.post(
            "/infection-control/admissions",
            json={
                "status": [PENDING, REVISED],
                "admissionNumbers": [admission, second_admission, third_admission],
                **params,
            },
            headers=infection_controller_headers,
        )
        assert response.status_code == status.HTTP_200_OK, response.get_json()
        return [
            (a["admissionNumber"], a["awareScore"])
            for a in response.get_json()["data"]["admissions"]
        ]

    assert listed(orderBy="awareScore") == [
        (second_admission, 4),
        (admission, 3),
        (third_admission, None),
    ]
    assert listed(orderBy="awareScore", limit=1) == [(second_admission, 4)]
    # reversed: the lowest first, none still last
    assert listed(orderBy="awareScore", orderDirection="asc") == [
        (admission, 3),
        (second_admission, 4),
        (third_admission, None),
    ]


def test_worklist_orders_by_aware_score_open_first(
    client,
    infection_controller_headers,
    infection_control,
    admission,
    second_admission,
):
    """Ordered by AWaRe score, the open admissions still come first; a record
    with nothing still prescribed scores 0"""
    for admission_number in (admission, second_admission):
        _prescribe_today(admission_number)
    _set_courses(admission, [_course(1, end_days=-1)])
    _set_courses(second_admission, [_course(3, end_days=1)])
    _close(second_admission, days_ago=20)

    response = client.post(
        "/infection-control/admissions",
        json={
            "status": [PENDING, REVISED, CLOSED],
            "admissionNumbers": [admission, second_admission],
            "orderBy": "awareScore",
        },
        headers=infection_controller_headers,
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    assert [
        (a["admissionNumber"], a["awareScore"])
        for a in response.get_json()["data"]["admissions"]
    ] == [(admission, 0), (second_admission, 3)]


def test_status_list_brings_aware_score(
    client, infection_controller_headers, infection_control, admission
):
    """The status refresh brings the AWaRe score too: a review saved in the
    patient tab runs the rule, which rewrites the running courses"""
    _prescribe_today(admission)
    _set_courses(admission, [_course(3, end_days=1), _course(2, end_days=-1)])

    response = _status_list(client, infection_controller_headers, [admission])

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    assert [
        (row["awareScore"], row["awareScoreLevel"])
        for row in response.get_json()["data"]
    ] == [(3, 3)]


def test_worklist_orders_by_several_keys(
    client,
    infection_controller_headers,
    infection_control,
    admission,
    second_admission,
    third_admission,
):
    """The worklist orders by each key in turn, the next breaking the ties of
    the one before; by default the highest AWaRe score first, then the
    longest in their status"""
    for admission_number in (admission, second_admission, third_admission):
        _prescribe_today(admission_number)
    # AWaRe 4 (Watch + Watch), 5 (Reserve + Watch), 4 (Reserve + Access)
    _set_courses(admission, [_course(2, end_days=1), _course(2)])
    _set_courses(second_admission, [_course(3, end_days=1), _course(2, end_days=1)])
    _set_courses(third_admission, [_course(3, end_days=1), _course(1, end_days=1)])
    _set_global_score(admission, 50)
    _set_global_score(second_admission, 50)
    _set_global_score(third_admission, 10)

    def listed(order=None):
        """The three admissions in the order asked for (none: the default)"""
        response = client.post(
            "/infection-control/admissions",
            json={
                "status": [PENDING, REVISED],
                "admissionNumbers": [admission, second_admission, third_admission],
                **({} if order is None else {"order": order}),
            },
            headers=infection_controller_headers,
        )
        assert response.status_code == status.HTTP_200_OK, response.get_json()
        return [a["admissionNumber"] for a in response.get_json()["data"]["admissions"]]

    # the first and the third tie on 4: the longest in their status first
    assert listed() == [second_admission, admission, third_admission]
    assert listed([{"by": "awareScore", "direction": "desc"}, {"by": "status"}]) == [
        second_admission,
        admission,
        third_admission,
    ]
    # the tie broken the other way: the shortest in their status first
    assert listed([{"by": "awareScore"}, {"by": "status", "direction": "asc"}]) == [
        second_admission,
        third_admission,
        admission,
    ]
    assert listed(
        [{"by": "globalScore"}, {"by": "awareScore", "direction": "asc"}]
    ) == [admission, second_admission, third_admission]
    # without "status", it still breaks the ties left
    assert listed([{"by": "globalScore"}]) == [
        admission,
        second_admission,
        third_admission,
    ]


def test_worklist_refuses_an_order_key_twice(
    client, infection_controller_headers, infection_control, admission
):
    """Each key of the order at most once, at most three"""
    for order in (
        [{"by": "status"}, {"by": "status", "direction": "asc"}],
        [{"by": "name"}],
        [{"by": "status", "direction": "up"}],
    ):
        response = client.post(
            "/infection-control/admissions",
            json={"status": [PENDING], "order": order},
            headers=infection_controller_headers,
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST, order


def test_worklist_refuses_an_unknown_order(
    client, infection_controller_headers, infection_control, admission
):
    """Only the orders the worklist offers are taken"""
    response = client.post(
        "/infection-control/admissions",
        json={"status": [PENDING], "orderBy": "name"},
        headers=infection_controller_headers,
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST

    response = client.post(
        "/infection-control/admissions",
        json={"status": [PENDING], "orderDirection": "up"},
        headers=infection_controller_headers,
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_worklist_asks_for_more_filters_when_too_slow(
    client, infection_controller_headers, infection_control, admission, monkeypatch
):
    """A worklist query that outlasts its timeout is stopped, and the user is
    asked for more filters instead of waiting for the request to time out"""
    _prescribe_today(admission)

    def slow(*args, **kwargs):
        db.session.execute(text("SELECT pg_sleep(1)"))

    monkeypatch.setattr(infection_control_service, "WORKLIST_STATEMENT_TIMEOUT_MS", 100)
    monkeypatch.setattr(
        "repository.infection_control.infection_control_repository.list_admissions",
        slow,
    )

    started = datetime.now()
    response = client.post(
        "/infection-control/admissions",
        json={"status": [PENDING], "admissionNumbers": [admission]},
        headers=infection_controller_headers,
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.get_json()["code"] == "errors.queryTimeout"
    assert datetime.now() - started < timedelta(seconds=1)


def _status_list(client, headers, admission_numbers):
    """The worklist's status refresh of the given admissions"""
    return client.post(
        "/infection-control/admissions/status",
        json={"admissionNumbers": admission_numbers},
        headers=headers,
    )


def test_status_list_requires_permission(
    client, viewer_headers, infection_control, admission
):
    """401 without READ_INFECTION_CONTROL, even with READ_PRESCRIPTION"""
    _prescribe_today(admission)

    response = _status_list(client, viewer_headers, [admission])

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_status_list_without_feature(client, infection_controller_headers, admission):
    """400 when the schema has no infection control"""
    response = _status_list(client, infection_controller_headers, [admission])

    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_status_list_follows_a_review(
    client, infection_controller_headers, infection_control, admission
):
    """A patient reviewed after the worklist loaded shows as reviewed in the
    refresh, without the worklist's filters; one not followed is left out"""
    _prescribe_today(admission)

    response = _status_list(client, infection_controller_headers, [admission])

    assert response.status_code == status.HTTP_200_OK
    rows = response.get_json()["data"]
    assert [row["admissionNumber"] for row in rows] == [admission]
    assert rows[0]["status"] == PENDING
    assert [p["type"] for p in rows[0]["pendings"]] == [NEVER_REVIEWED, NO_EVALUATION]

    valid_until = (datetime.now() + timedelta(days=7)).replace(microsecond=0)
    review = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_until=valid_until.isoformat(),
    )
    assert review.status_code == status.HTTP_200_OK, review.get_json()

    response = _status_list(
        client, infection_controller_headers, [admission, admission, 999999999]
    )

    assert response.status_code == status.HTTP_200_OK
    rows = response.get_json()["data"]
    assert [row["admissionNumber"] for row in rows] == [admission]
    assert rows[0]["status"] == REVISED
    assert rows[0]["pendings"] == []
    assert rows[0]["earliestValidUntil"] == valid_until.isoformat()


def test_earliest_validity_skips_one_over_after_its_course_stopped(
    client,
    infection_controller_headers,
    infection_control,
    second_antimicrobial,
    admission,
):
    """An evaluation recorded with a validity already over, of a course that
    stopped before it (kept only for the gap tolerance), stays in force but
    doesn't set the worklist's earliest validity"""
    now = datetime.now()
    # the drug stopped 2 hours ago: the course runs on for the gap tolerance
    _prescalc(
        _prescribe(
            admission,
            _day(-2),
            now - timedelta(hours=2),
            drugs=[ANTIMICROBIAL_DRUG],
        )
    )
    _prescalc(_prescribe(admission, _day(-1), _day(1), drugs=[OTHER_DRUG]))
    _run_job(admission)

    over = (now - timedelta(hours=1)).replace(microsecond=0)
    review = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=_day(-2).isoformat(),
        valid_until=over.isoformat(),
    )
    assert review.status_code == status.HTTP_200_OK, review.get_json()
    valid_until = (now + timedelta(days=3)).replace(microsecond=0)
    review = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[OTHER_DRUG],
        valid_until=valid_until.isoformat(),
    )
    assert review.status_code == status.HTTP_200_OK, review.get_json()

    # the evaluation of the stopped drug is still in force: the filter, not
    # the rule, leaves it out
    assert [
        e["tp_status"]
        for e in _evaluations(admission)
        if e["fkmedicamento"] == ANTIMICROBIAL_DRUG
    ] == [AntimicrobialEvaluationStatusEnum.ACTIVE.value]

    response = _status_list(client, infection_controller_headers, [admission])

    rows = response.get_json()["data"]
    assert rows[0]["status"] == REVISED
    assert rows[0]["earliestValidUntil"] == valid_until.isoformat()


def test_earliest_validity_keeps_one_over_while_the_drug_runs(
    client, infection_controller_headers, infection_control, admission
):
    """A validity over while the drug is still prescribed past it is the
    worklist's earliest validity"""
    _prescribe_today(admission)

    over = (datetime.now() - timedelta(hours=1)).replace(microsecond=0)
    review = _review(
        client,
        infection_controller_headers,
        admission,
        evaluations=[ANTIMICROBIAL_DRUG],
        valid_from=_day(-1).isoformat(),
        valid_until=over.isoformat(),
    )
    assert review.status_code == status.HTTP_200_OK, review.get_json()

    response = _status_list(client, infection_controller_headers, [admission])

    assert response.get_json()["data"][0]["earliestValidUntil"] == over.isoformat()


def test_status_list_refuses_more_than_the_worklist_holds(
    client, infection_controller_headers, infection_control
):
    """At most the worklist's limit of admissions"""
    response = _status_list(client, infection_controller_headers, list(range(1, 502)))

    assert response.status_code == status.HTTP_400_BAD_REQUEST

    response = _status_list(client, infection_controller_headers, [])

    assert response.status_code == status.HTTP_200_OK
    assert response.get_json()["data"] == []
