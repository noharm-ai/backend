"""Tests: infection control intervention area. Infection control registers and
changes its interventions with the screening's intervention form (PUT
/intervention with origin 1), on a running antimicrobial or on the patient,
kept by infection control (intervencao.tp_origem), and lists the ones it
registered for an admission with what a new one can be registered on"""

import pytest
from sqlalchemy import text

from models.enums import FeatureEnum, InterventionAuditEnum, InterventionOriginEnum
from security.role import Role
from tests.conftest import session, session_commit
from tests.integration.infection_control.conftest import (
    _read_features,
    _write_features,
)
from tests.integration.infection_control.helpers import (
    ADULT_SEGMENT,
    ANTIMICROBIAL_DRUG,
    DEPARTMENT_BY_SEGMENT,
    OTHER_DRUG,
    REASON_IC,
    REASON_IC_INACTIVE,
    REASON_IC_SUBSTITUTION,
    REASON_IC_SUSPENSION,
    REASON_NOT_IC,
    UNAUTHORIZED_SEGMENT,
    _prescribe_today,
)
from tests.integration.infection_control.test_review_intervention import (
    SUBSTITUTE_DRUG,
    _as,
    _audits,
    _ic_intervention,
    _interventions,
    _outcome,
)
from utils import status

INFECTION_CONTROL_ORIGIN = InterventionOriginEnum.INFECTION_CONTROL.value


def _save(client, role=Role.INFECTION_CONTROLLER, **payload):
    """PUT /intervention as the infection control page sends it"""
    response = client.put(
        "/intervention",
        json={"origin": INFECTION_CONTROL_ORIGIN, "status": "s", **payload},
        headers=_as(client, role),
    )
    session_commit()
    return response


def _register(
    client,
    admission,
    role=Role.INFECTION_CONTROLLER,
    id_prescription_drug="0",
    id_prescription="0",
    reasons=(REASON_IC,),
    **payload,
):
    return _save(
        client,
        role=role,
        admissionNumber=admission,
        idPrescriptionDrug=id_prescription_drug,
        idPrescription=id_prescription,
        idInterventionReason=list(reasons),
        **payload,
    )


def _list(client, admission, role=Role.INFECTION_CONTROLLER):
    return client.get(
        f"/infection-control/admission/{admission}/interventions",
        headers=_as(client, role),
    )


def _screening_prescription(client, admission) -> str:
    return client.get(
        f"/infection-control/antimicrobial-timeline/{admission}",
        headers=_as(client, Role.INFECTION_CONTROLLER),
    ).get_json()["data"]["screeningPrescription"]["idPrescription"]


def _screening_intervention(client, admission, id_prescription) -> dict:
    """An intervention of the prescription screening on the drug"""
    response = client.put(
        "/intervention",
        json={
            "status": "s",
            "admissionNumber": admission,
            "idInterventionReason": [REASON_NOT_IC],
            "idPrescriptionDrug": f"{id_prescription}001",
            "observation": "triagem",
        },
        headers=_as(client, Role.PRESCRIPTION_ANALYST),
    )
    assert response.status_code == status.HTTP_200_OK, response.get_json()
    session_commit()
    (screening,) = response.get_json()["data"]
    return screening


def test_lists_the_targets(client, infection_control, admission, reasons):
    """A new intervention goes on the latest item of a running antimicrobial,
    with what the form shows of it, or on the screening prescription"""
    id_prescription = _prescribe_today(
        admission, drugs=(ANTIMICROBIAL_DRUG, OTHER_DRUG)
    )

    response = _list(client, admission)

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    data = response.get_json()["data"]
    assert data["interventions"] == []
    (drug,) = data["targets"]["drugs"]
    assert drug["idPrescriptionDrug"] == f"{id_prescription}001"
    assert drug["idPrescription"] == str(id_prescription)
    assert drug["idDrug"] == str(ANTIMICROBIAL_DRUG)
    assert drug["drug"]
    assert drug["idSegment"] == ADULT_SEGMENT
    assert {"dose", "measureUnit", "frequency", "route", "interval", "time"} <= (
        drug.keys()
    )
    assert data["targets"]["patient"] == {
        "idPrescription": _screening_prescription(client, admission),
        "idSegment": ADULT_SEGMENT,
    }


def test_lists_no_target_without_prescription(client, infection_control, admission):
    response = _list(client, admission)

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    assert response.get_json()["data"]["targets"] == {"drugs": [], "patient": None}


def test_registers_on_running_antimicrobial(
    client, infection_control, admission, reasons, interventions
):
    """The intervention lands on the latest item of the running drug, pending,
    kept by infection control, and is audited"""
    id_prescription = _prescribe_today(admission)

    response = _register(
        client,
        admission,
        id_prescription_drug=f"{id_prescription}001",
        reasons=[REASON_IC_SUSPENSION, REASON_IC],
        observation="Descalonar conforme cultura",
        error=True,
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    (intervention,) = _interventions(admission)
    assert intervention["fkpresmed"] == int(f"{id_prescription}001")
    assert intervention["fkprescricao"] == 0
    assert intervention["tp_origem"] == INFECTION_CONTROL_ORIGIN
    assert intervention["fkci_avaliacao_atm"] is None
    assert sorted(intervention["idmotivointervencao"]) == [
        REASON_IC,
        REASON_IC_SUSPENSION,
    ]
    assert intervention["observacao"] == "Descalonar conforme cultura"
    assert intervention["erro"] is True
    assert intervention["status"] == "s"
    assert intervention["fksetor"] == DEPARTMENT_BY_SEGMENT[ADULT_SEGMENT]

    (audit,) = _audits(intervention["idintervencao"])
    assert audit["tp_audit"] == InterventionAuditEnum.CREATE.value

    (served,) = response.get_json()["data"]
    assert served["idIntervention"] == str(intervention["idintervencao"])
    assert served["infectionControl"] is True
    assert served["idInfectionControlEvaluation"] is None


def test_registers_on_patient(
    client, infection_control, admission, reasons, interventions
):
    """With no drug, the intervention lands on the prescription the screening
    shows for the patient"""
    _prescribe_today(admission)
    id_prescription = _screening_prescription(client, admission)

    response = _register(client, admission, id_prescription=id_prescription)

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    (intervention,) = _interventions(admission)
    assert intervention["fkpresmed"] == 0
    assert str(intervention["fkprescricao"]) == id_prescription
    assert intervention["tp_origem"] == INFECTION_CONTROL_ORIGIN

    (served,) = response.get_json()["data"]
    assert served["id"] == "0"
    assert served["infectionControl"] is True


def test_keeps_the_drug_segment(
    client,
    infection_control,
    admission,
    reasons,
    interventions,
    unauthorized_segment_antimicrobial,
):
    """401 on a running drug in a segment the user is not authorized on; nothing
    is written"""
    id_prescription = _prescribe_today(admission)
    session.execute(
        text("UPDATE demo.presmed SET idsegmento = :segment WHERE fkprescricao = :id"),
        {"segment": UNAUTHORIZED_SEGMENT, "id": id_prescription},
    )
    session_commit()

    response = _register(
        client, admission, id_prescription_drug=f"{id_prescription}001"
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert "segmento" in response.get_json()["message"]
    assert _interventions(admission) == []


def test_keeps_the_patient_segment(
    client, infection_control, admission, reasons, interventions
):
    """401 on the patient when the prescription the screening shows is in a
    segment the user is not authorized on; nothing is written"""
    _prescribe_today(admission)
    id_prescription = _screening_prescription(client, admission)
    # an UPDATE, since the insert trigger sets the segment from the department
    session.execute(
        text(
            "UPDATE demo.prescricao SET idsegmento = :segment "
            "WHERE nratendimento = :admission"
        ),
        {"segment": UNAUTHORIZED_SEGMENT, "admission": admission},
    )
    session_commit()

    response = _register(client, admission, id_prescription=id_prescription)

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert "segmento" in response.get_json()["message"]
    assert _interventions(admission) == []


def test_rejects_drug_not_running(
    client, infection_control, admission, reasons, interventions
):
    """400 for a drug that is not a running antimicrobial; nothing is written"""
    id_prescription = _prescribe_today(
        admission, drugs=(ANTIMICROBIAL_DRUG, OTHER_DRUG)
    )

    response = _register(
        client, admission, id_prescription_drug=f"{id_prescription}002"
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _interventions(admission) == []


def test_rejects_other_prescription_for_patient(
    client, infection_control, admission, reasons, interventions
):
    """400 on the patient on a prescription other than the screening's"""
    id_prescription = _prescribe_today(admission)
    screening = _screening_prescription(client, admission)
    other = str(id_prescription) if str(id_prescription) != screening else "1"

    response = _register(client, admission, id_prescription=other)

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _interventions(admission) == []


def test_patient_needs_a_prescription(
    client, infection_control, admission, reasons, interventions
):
    """400 on the patient of an admission with no prescription"""
    response = _register(client, admission, id_prescription="1")

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _interventions(admission) == []


@pytest.mark.parametrize(
    "intervention_reasons", [[], [REASON_NOT_IC], [REASON_IC, REASON_IC_INACTIVE]]
)
def test_reasons_are_active_and_for_infection_control(
    client, infection_control, admission, reasons, interventions, intervention_reasons
):
    """400 without a reason, or with one that is inactive or not flagged for
    infection control"""
    id_prescription = _prescribe_today(admission)

    response = _register(
        client,
        admission,
        id_prescription_drug=f"{id_prescription}001",
        reasons=intervention_reasons,
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _interventions(admission) == []


def test_relates_other_drugs(
    client, infection_control, admission, reasons, interventions
):
    """The drugs a reason relates the intervention to go to its interactions"""
    id_prescription = _prescribe_today(admission)

    response = _register(
        client,
        admission,
        id_prescription_drug=f"{id_prescription}001",
        reasons=[REASON_IC_SUBSTITUTION],
        interactions=[SUBSTITUTE_DRUG],
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    (intervention,) = _interventions(admission)
    assert intervention["interacoes"] == [SUBSTITUTE_DRUG]


@pytest.mark.parametrize(
    "payload",
    [
        {"origin": 2},
        {"idPrescriptionDrugList": ["1"]},
    ],
)
def test_rejects_other_origins_and_multiple_items(
    client, infection_control, admission, reasons, interventions, payload
):
    """400 for an unknown origin, or for infection control on several items"""
    id_prescription = _prescribe_today(admission)

    response = _register(
        client, admission, id_prescription_drug=f"{id_prescription}001", **payload
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _interventions(admission) == []


def test_requires_the_feature(client, admission, reasons, interventions):
    """400 to list or register without the infection control follow-up"""
    id_prescription = _prescribe_today(admission, job=False)

    response = _register(
        client, admission, id_prescription_drug=f"{id_prescription}001"
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _list(client, admission).status_code == status.HTTP_400_BAD_REQUEST
    assert _interventions(admission) == []


@pytest.mark.parametrize("role", [Role.VIEWER, Role.PRESCRIPTION_ANALYST])
def test_requires_infection_control_permissions(
    client, infection_control, admission, reasons, interventions, role
):
    """401 to register as infection control without WRITE_INFECTION_CONTROL,
    and to list without READ_INFECTION_CONTROL"""
    id_prescription = _prescribe_today(admission)

    response = _register(
        client, admission, role=role, id_prescription_drug=f"{id_prescription}001"
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert _list(client, admission, role=Role.VIEWER).status_code == (
        status.HTTP_401_UNAUTHORIZED
    )
    assert _interventions(admission) == []


def test_infection_control_registers_only_its_own(
    client, infection_control, admission, reasons, interventions
):
    """Without WRITE_PRESCRIPTION, an intervention with no origin is the
    screening's: 401"""
    id_prescription = _prescribe_today(admission)

    response = client.put(
        "/intervention",
        json={
            "status": "s",
            "admissionNumber": admission,
            "idInterventionReason": [REASON_IC],
            "idPrescriptionDrug": f"{id_prescription}001",
        },
        headers=_as(client, Role.INFECTION_CONTROLLER),
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert _interventions(admission) == []


def test_lists_only_infection_control_interventions(
    client, infection_control, admission, reasons, interventions
):
    """The list holds the ones registered by a review and by the area, not the
    screening's"""
    id_review_intervention = _ic_intervention(client, admission)
    response = _register(
        client, admission, id_prescription=_screening_prescription(client, admission)
    )
    assert response.status_code == status.HTTP_200_OK, response.get_json()

    (review_intervention,) = [
        i
        for i in _interventions(admission)
        if str(i["idintervencao"]) == id_review_intervention
    ]
    # a review marks its intervention with the origin too
    assert review_intervention["tp_origem"] == INFECTION_CONTROL_ORIGIN

    screening = _screening_intervention(client, admission, _prescribe_today(admission))
    assert screening["infectionControl"] is False

    response = _list(client, admission)

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    listed = response.get_json()["data"]["interventions"]
    assert len(listed) == 2
    assert screening["idIntervention"] not in {i["idIntervention"] for i in listed}
    assert all(i["infectionControl"] for i in listed)


def _registered(client, admission, id_prescription, **payload) -> str:
    """Register an intervention on the running antimicrobial; return its id"""
    response = _register(
        client, admission, id_prescription_drug=f"{id_prescription}001", **payload
    )
    assert response.status_code == status.HTTP_200_OK, response.get_json()
    (served,) = response.get_json()["data"]
    return served["idIntervention"]


def _update(client, admission, id_intervention, role=Role.INFECTION_CONTROLLER, **kw):
    """Change an intervention as the form sends it: its drug comes along"""
    (intervention,) = [
        i
        for i in _interventions(admission)
        if str(i["idintervencao"]) == str(id_intervention)
    ]
    return _save(
        client,
        role=role,
        idIntervention=id_intervention,
        admissionNumber=admission,
        idPrescriptionDrug=str(intervention["fkpresmed"]),
        idPrescription=str(intervention["fkprescricao"]),
        **kw,
    )


def test_infection_control_sets_the_outcome(
    client, infection_control, admission, reasons, interventions
):
    """The intervention is open to infection control, which sets its outcome"""
    id_prescription = _prescribe_today(admission)
    id_intervention = _registered(client, admission, id_prescription)

    response = client.get(
        f"/intervention/outcome-data?idIntervention={id_intervention}",
        headers=_as(client, Role.INFECTION_CONTROLLER),
    )
    assert response.status_code == status.HTTP_200_OK, response.get_json()
    header = response.get_json()["data"]["header"]
    assert header["infectionControl"] is True
    assert header["locked"] is False

    response = client.post(
        "/intervention/set-outcome",
        json=_outcome(id_intervention),
        headers=_as(client, Role.INFECTION_CONTROLLER),
    )
    assert response.status_code == status.HTTP_200_OK, response.get_json()
    session_commit()

    (intervention,) = _interventions(admission)
    assert intervention["status"] == "a"
    (listed,) = _list(client, admission).get_json()["data"]["interventions"]
    assert listed["status"] == "a"


def test_updates_a_pending_intervention(
    client, infection_control, admission, reasons, interventions
):
    """The reasons, the related drugs and the notes change; the drug stays,
    and the change is audited"""
    id_prescription = _prescribe_today(admission)
    id_intervention = _registered(
        client, admission, id_prescription, observation="Primeira nota"
    )

    response = _update(
        client,
        admission,
        id_intervention,
        idInterventionReason=[REASON_IC_SUBSTITUTION, REASON_IC],
        interactions=[SUBSTITUTE_DRUG],
        observation="Trocar conforme cultura",
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    (intervention,) = _interventions(admission)
    assert intervention["fkpresmed"] == int(f"{id_prescription}001")
    assert sorted(intervention["idmotivointervencao"]) == [
        REASON_IC,
        REASON_IC_SUBSTITUTION,
    ]
    assert intervention["interacoes"] == [SUBSTITUTE_DRUG]
    assert intervention["observacao"] == "Trocar conforme cultura"
    assert intervention["status"] == "s"
    assert intervention["tp_origem"] == INFECTION_CONTROL_ORIGIN
    assert [a["tp_audit"] for a in _audits(intervention["idintervencao"])] == [
        InterventionAuditEnum.CREATE.value,
        InterventionAuditEnum.UPDATE.value,
    ]

    (served,) = response.get_json()["data"]
    assert served["observation"] == "Trocar conforme cultura"


def test_updates_a_review_intervention(
    client, infection_control, admission, reasons, interventions
):
    """An intervention a review recorded changes too, keeping its link"""
    id_intervention = _ic_intervention(client, admission)

    response = _update(client, admission, id_intervention, observation="Ajustado")

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    (intervention,) = _interventions(admission)
    assert intervention["observacao"] == "Ajustado"
    assert intervention["fkci_avaliacao_atm"] is not None


def test_update_validates_the_reasons(
    client, infection_control, admission, reasons, interventions
):
    """400 with a reason not for infection control, with or without the
    origin; nothing changes"""
    id_prescription = _prescribe_today(admission)
    id_intervention = _registered(client, admission, id_prescription)

    response = _update(
        client, admission, id_intervention, idInterventionReason=[REASON_NOT_IC]
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST

    # the screening's call, by a user who only has infection control
    response = client.put(
        "/intervention",
        json={
            "idIntervention": id_intervention,
            "status": "s",
            "admissionNumber": admission,
            "idInterventionReason": [REASON_NOT_IC],
            "idPrescriptionDrug": f"{id_prescription}001",
        },
        headers=_as(client, Role.INFECTION_CONTROLLER),
    )
    session_commit()
    assert response.status_code == status.HTTP_400_BAD_REQUEST

    (intervention,) = _interventions(admission)
    assert intervention["idmotivointervencao"] == [REASON_IC]


def test_update_refuses_an_intervention_with_outcome(
    client, infection_control, admission, reasons, interventions
):
    """400 once the intervention has an outcome: it is undone first"""
    id_prescription = _prescribe_today(admission)
    id_intervention = _registered(client, admission, id_prescription)
    response = client.post(
        "/intervention/set-outcome",
        json=_outcome(id_intervention),
        headers=_as(client, Role.INFECTION_CONTROLLER),
    )
    assert response.status_code == status.HTTP_200_OK, response.get_json()
    session_commit()

    response = _update(
        client, admission, id_intervention, observation="Depois do desfecho"
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    (intervention,) = _interventions(admission)
    assert intervention["observacao"] is None
    assert intervention["status"] == "a"


def _screening_update(client, admission, id_intervention, **payload):
    """PUT /intervention without the origin (the screening's call), by a user
    who only has infection control"""
    response = client.put(
        "/intervention",
        json={
            "idIntervention": id_intervention,
            "admissionNumber": admission,
            **payload,
        },
        headers=_as(client, Role.INFECTION_CONTROLLER),
    )
    session_commit()
    return response


def test_update_without_origin_refuses_an_intervention_with_outcome(
    client, infection_control, admission, reasons, interventions
):
    """Without WRITE_PRESCRIPTION, leaving out the origin doesn't change an
    intervention with an outcome either: 400, nothing changes"""
    id_prescription = _prescribe_today(admission)
    id_intervention = _registered(client, admission, id_prescription)
    response = client.post(
        "/intervention/set-outcome",
        json=_outcome(id_intervention),
        headers=_as(client, Role.INFECTION_CONTROLLER),
    )
    assert response.status_code == status.HTTP_200_OK, response.get_json()
    session_commit()

    response = _screening_update(
        client,
        admission,
        id_intervention,
        status="s",
        idPrescriptionDrug=f"{id_prescription}001",
        idInterventionReason=[REASON_IC_SUSPENSION],
        observation="Sem origem",
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    (intervention,) = _interventions(admission)
    assert intervention["status"] == "a"
    assert intervention["idmotivointervencao"] == [REASON_IC]
    assert intervention["observacao"] is None


def test_update_without_origin_requires_the_feature(
    client, infection_control, admission, reasons, interventions
):
    """Without WRITE_PRESCRIPTION, leaving out the origin doesn't skip the
    infection control feature: 400 once it is off, nothing changes"""
    id_prescription = _prescribe_today(admission)
    id_intervention = _registered(client, admission, id_prescription)
    _write_features(
        [f for f in _read_features() if f != FeatureEnum.INFECTION_CONTROL.value]
    )

    response = _screening_update(
        client,
        admission,
        id_intervention,
        status="s",
        idPrescriptionDrug=f"{id_prescription}001",
        observation="Sem a funcionalidade",
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    (intervention,) = _interventions(admission)
    assert intervention["observacao"] is None


def test_update_refuses_screening_interventions(
    client, infection_control, admission, reasons, interventions
):
    """400 for an intervention of the prescription screening"""
    id_prescription = _prescribe_today(admission)
    screening = _screening_intervention(client, admission, id_prescription)

    response = _update(
        client, admission, screening["idIntervention"], observation="Outra"
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    (intervention,) = _interventions(admission)
    assert intervention["observacao"] == "triagem"


def test_update_requires_write_permission(
    client, infection_control, admission, reasons, interventions
):
    """401 without WRITE_INFECTION_CONTROL"""
    id_prescription = _prescribe_today(admission)
    id_intervention = _registered(client, admission, id_prescription)

    response = _update(
        client, admission, id_intervention, role=Role.VIEWER, observation="Leitor"
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    (intervention,) = _interventions(admission)
    assert intervention["observacao"] is None


def test_undoes_an_intervention(
    client, infection_control, admission, reasons, interventions
):
    """The form's undo takes the intervention out of the list"""
    id_prescription = _prescribe_today(admission)
    id_intervention = _registered(client, admission, id_prescription)

    response = _save(client, idIntervention=id_intervention, status="0")

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    (intervention,) = _interventions(admission)
    assert intervention["status"] == "0"
    assert _list(client, admission).get_json()["data"]["interventions"] == []


def test_updates_a_patient_intervention(
    client, infection_control, admission, reasons, interventions
):
    """An intervention on the patient changes on its prescription"""
    _prescribe_today(admission)
    id_prescription = _screening_prescription(client, admission)
    response = _register(client, admission, id_prescription=id_prescription)
    assert response.status_code == status.HTTP_200_OK, response.get_json()
    (served,) = response.get_json()["data"]

    response = _update(
        client,
        admission,
        served["idIntervention"],
        idInterventionReason=[REASON_IC_SUSPENSION],
        observation="Reavaliar foco",
    )

    assert response.status_code == status.HTTP_200_OK, response.get_json()
    (intervention,) = _interventions(admission)
    assert intervention["fkpresmed"] == 0
    assert str(intervention["fkprescricao"]) == id_prescription
    assert intervention["idmotivointervencao"] == [REASON_IC_SUSPENSION]
    assert intervention["observacao"] == "Reavaliar foco"
